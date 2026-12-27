#!/usr/bin/env python
# coding: utf-8

import os
import re
import requests
import time
from urllib.parse import urlparse, parse_qs, unquote_plus
from bs4 import BeautifulSoup
import pandas as pd
import datetime
from zoneinfo import ZoneInfo
import paramiko

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "de-DE,de;q=0.9",
}
SAISON = "2627"
HTML_PARSER = "html.parser"
ABI_TEAM = "ABI"
ABI_TEAM_REGEX = r"SGM.*ABI.*"

# SFTP-Konfiguration – Werte kommen aus Umgebungsvariablen (GitHub Secrets)
SFTP_HOST = os.environ.get("SFTP_HOST", "home680099039.1and1-data.host")
SFTP_PORT = int(os.environ.get("SFTP_PORT", "22"))
SFTP_USER = os.environ.get("SFTP_USER", "u89169696")
SFTP_PASS = os.environ.get("SFTP_PASS", "")
SFTP_REMOTE_DIR = os.environ.get("SFTP_REMOTE_DIR", "/abi-widgets/")

# Verzeichnis für generierte HTML-Dateien (versioniert im Repo unter htmls/)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_DIR = os.path.join(SCRIPT_DIR, "..", "htmls")
os.makedirs(HTML_DIR, exist_ok=True)


def sftp_upload(local_files: list, kw_current: int):
    """Lädt HTML-Dateien per SFTP hoch und setzt KW-basierte Aliase.

    Ablauf:
      1. Normale Dateien hochladen (current_week, next_week, last_week, etc.)
      2. spiele_KW{kw_current}.html hochladen (echte Kalenderwoche, nicht Rolling-Window)
      3. last_week.html mit der vorherigen KW und bereits gespielten Partien
         der aktuellen KW befüllen
      4. spiele_KW{kw_current-2}.html löschen (älter als 2 Wochen)
    """
    if not SFTP_PASS:
        print("⚠️  SFTP_PASS nicht gesetzt – Upload übersprungen")
        return
    import io
    remote = SFTP_REMOTE_DIR.rstrip("/")
    print(f"\n📤 SFTP-Upload nach {SFTP_HOST}{remote}/ …")
    transport = paramiko.Transport((SFTP_HOST, SFTP_PORT))
    try:
        transport.connect(username=SFTP_USER, password=SFTP_PASS)
        sftp = paramiko.SFTPClient.from_transport(transport)
        try:
            sftp.mkdir(remote)
        except Exception:
            pass  # Ordner existiert bereits

        # 1. Normale Dateien hochladen
        for local_path in local_files:
            if not os.path.exists(local_path):
                print(f"  ⚠️  Datei nicht gefunden: {local_path}")
                continue
            filename = os.path.basename(local_path)
            sftp.put(local_path, f"{remote}/{filename}")
            print(f"  ✅ {filename} → {remote}/{filename}")

        # 2. KW-Archivdateien hochladen (alle lokal vorhandenen spiele_KW*.html)
        for delta in range(3):
            ref_tag   = heute + datetime.timedelta(weeks=delta)
            kw_n      = ref_tag.isocalendar()[1]
            kw_n_file = f"spiele_KW{kw_n}.html"
            kw_n_path = os.path.join(HTML_DIR, kw_n_file)
            if os.path.exists(kw_n_path):
                sftp.put(kw_n_path, f"{remote}/{kw_n_file}")
                print(f"  ✅ {kw_n_file} → {remote}/{kw_n_file}")

        # 3. Alte KW-Datei auf SFTP löschen (älter als 2 Wochen)
        kw_old_file = f"spiele_KW{kw_current - 2}.html"
        try:
            sftp.remove(f"{remote}/{kw_old_file}")
            print(f"  🗑️  {kw_old_file} vom Server gelöscht")
        except Exception:
            pass  # existiert nicht – kein Problem

        sftp.close()
    finally:
        transport.close()
    print("📤 Upload abgeschlossen\n")


def get_team_platz(soup, team_url):
    """Tabellenplatz, Spiele, Tore und Punkte abrufen.
    Gibt (platz, spiele, tore, punkte) zurück oder ('','','','') wenn nicht gefunden."""
    try:
        liga_link = soup.find("a", href=re.compile(r"/spieltagsuebersicht/"))
        if not liga_link:
            return "", "", "", ""
        staffel_match = re.search(r"/staffel/([^/\"?#]+)", liga_link["href"])
        if not staffel_match:
            return "", "", "", ""
        staffel_id = staffel_match.group(1)

        team_id_match = re.search(r"team-id/([^/&#!]+)", team_url)
        if not team_id_match:
            return "", "", "", ""
        team_id = team_id_match.group(1)

        table_url = (
            f"https://www.fussball.de/ajax.team.table/-/saison/{SAISON}"
            f"/staffel/{staffel_id}/team-id/{team_id}"
        )
        resp = requests.get(table_url, headers=HEADERS, timeout=10)
        table_soup = BeautifulSoup(resp.text, HTML_PARSER)
        tbl = table_soup.find("table")
        if not tbl:
            return "", "", "", ""
        for row in tbl.find_all("tr")[1:]:
            cells = row.find_all("td")
            if len(cells) >= 10 and "ABI" in cells[2].get_text():
                platz = cells[1].get_text(strip=True).rstrip(".")
                spiele = cells[3].get_text(strip=True)
                tore = cells[7].get_text(strip=True)
                punkte = cells[9].get_text(strip=True)
                return platz, spiele, tore, punkte
    except Exception:
        pass
    return "", "", "", ""


def get_full_table_rows(staffel_id, team_id):
    """Volle Ligatabelle als HTML-Tabellenzeilen abrufen. ABI-Zeile wird hervorgehoben."""
    try:
        table_url = (
            f"https://www.fussball.de/ajax.team.table/-/saison/{SAISON}"
            f"/staffel/{staffel_id}/team-id/{team_id}"
        )
        resp = requests.get(table_url, headers=HEADERS, timeout=10)
        tbl_soup = BeautifulSoup(resp.text, HTML_PARSER)
        tbl = tbl_soup.find("table")
        if not tbl:
            return "", ""
        rows_html = ""
        for row in tbl.find_all("tr")[1:]:
            cells = row.find_all("td")
            if len(cells) < 10:
                continue
            is_abi = "ABI" in cells[2].get_text()
            tr_style = ' style="background-color:#e8f1fb;font-weight:bold"' if is_abi else ""
            platz = cells[1].get_text(strip=True).rstrip(".")
            mannschaft = re.sub(ABI_TEAM_REGEX, ABI_TEAM, cells[2].get_text(strip=True))
            sp = cells[3].get_text(strip=True)
            tore = cells[7].get_text(strip=True)
            pkt = cells[9].get_text(strip=True)
            rows_html += f"""    <tr{tr_style}>
      <td style="padding:5px 7px;text-align:center;border-bottom:1px solid #e0e0e0">{platz}</td>
      <td style="padding:5px 7px;border-bottom:1px solid #e0e0e0">{mannschaft}</td>
      <td style="padding:5px 7px;text-align:center;border-bottom:1px solid #e0e0e0">{sp}</td>
      <td style="padding:5px 7px;text-align:center;border-bottom:1px solid #e0e0e0">{tore}</td>
      <td style="padding:5px 7px;text-align:center;border-bottom:1px solid #e0e0e0"><strong>{pkt}</strong></td>
    </tr>\n"""
        return rows_html
    except Exception:
        return "", ""


team_urls = pd.read_csv(os.path.join(SCRIPT_DIR, "Spiele_Links.csv"))
outfile = os.path.join(SCRIPT_DIR, "All_games_from_fussball_de.csv")
numOfGames = 0
print(len(team_urls))

file_created = False  # Fix: CSV-Append-Logik mit Flag
plaetze = {}        # {team: platz}
spiele_dict = {}    # {team: anzahl_spiele}
tore_dict = {}      # {team: tore}
punkte_dict = {}    # {team: punkte}
teams_mit_daten = set()  # Teams mit aktuellen Spieldaten
staffel_ids = {}   # {team: staffel_id}
team_ids_map = {}  # {team: team_id}

for idx in range(0, len(team_urls)):
    # Inaktive Teams überspringen
    if str(team_urls.get("aktiv", {}).get(idx, 1)) == "0":
        continue

    # load url
    url = team_urls["url"][idx]
    response = requests.get(url, headers=HEADERS)
    df = pd.DataFrame()

    # BeautifulSoup HTML-Dokument aus dem Quelltext parsen
    soup = BeautifulSoup(response.text, HTML_PARSER)

    # Tabelle mit den Spielen aus dem HTML-Dokument extrahieren
    table = soup.find("div", {"id": "id-team-matchplan-table"})

    # extract id of team i.e. B1, C2,...
    team = team_urls["team"][idx]
    print(team)

    # Staffel-ID und Team-ID für spätere Ligatabellen-Abfrage speichern
    liga_link_main = soup.find("a", href=re.compile(r"/spieltagsuebersicht/"))
    if liga_link_main:
        sm = re.search(r"/staffel/([^/\"?#]+)", liga_link_main["href"])
        if sm:
            staffel_ids[team] = sm.group(1)
    tm = re.search(r"team-id/([^/&#!]+)", url)
    if tm:
        team_ids_map[team] = tm.group(1)

    # Tabellenplatz und Spielanzahl abrufen (nutzt bereits geladene soup)
    platz, spiele, tore, punkte = get_team_platz(soup, url)
    if platz:
        print(f"  → Platz {platz} ({spiele} Sp., {tore} Tore, {punkte} Pkt.)")
        plaetze[team] = platz
        spiele_dict[team] = spiele
        tore_dict[team] = tore
        punkte_dict[team] = punkte

    try:
        # Datum und Liga auslesen (befindet sich in jeder 3. Zeile ab 2. Zeile)
        for data in table.find_all("tbody"):
            rows = data.find_all("tr")
            dates = []
            times = []
            teams = []
            kw = []
            club1 = []
            club2 = []
            logos_home = []
            logos_guest = []

            prev_date = None  # Fix: prev_date initialisieren

            for i in range(1, len(rows), 3):
                # Datum + Zeit auslesen
                date_cell = rows[i].find(
                    "td", class_="column-date"
                )  # Fix: kein shadowing mehr
                cleanString = date_cell.text.replace(" |", ",").replace(" ", "")
                splitted = cleanString.split(",")

                if len(splitted) == 3:
                    date_split = splitted[1].split(".")
                    datum = datetime.date(
                        int(date_split[2]) + 2000,
                        int(date_split[1]),
                        int(date_split[0]),
                    )
                    kw.append(datum.isocalendar()[1])
                    dates.append(splitted[1])
                    times.append(splitted[2].encode("utf-8").decode("utf-8"))
                    prev_date = splitted  # Fix: nur setzen wenn vollständig
                elif prev_date is not None:  # Fix: Guard gegen undefined prev_date
                    date_split = prev_date[1].split(".")
                    datum = datetime.date(
                        int(date_split[2]) + 2000,
                        int(date_split[1]),
                        int(date_split[0]),
                    )
                    kw.append(datum.isocalendar()[1])
                    dates.append(prev_date[1])
                    times.append(splitted[0].encode("utf-8").decode("utf-8"))
                else:
                    # Erste Zeile ohne vollständiges Datum – überspringen
                    continue

                teams.append(team)  # Fix: nur einmal anhängen (war doppelt)

                # Gegner auslesen aus der nächsten Zeile (i+1)
                j = i + 1
                if j < len(rows):
                    removedSpace = (
                        rows[j]
                        .text.replace("\n", "")
                        .replace("\t", "")
                        .replace(":", ";")
                    )
                    splitted_clubs = removedSpace.split(";")
                    club1.append(re.sub(ABI_TEAM_REGEX, ABI_TEAM, splitted_clubs[0]))
                    club2.append(re.sub(ABI_TEAM_REGEX, ABI_TEAM, splitted_clubs[1][0:-1]))

                    # Logos auslesen
                    logo = rows[j].find_all("div", class_="club-logo")
                    logo_link = re.findall(r"//(\S+)\">", str(logo))
                    logos_home.append(logo_link[0])
                    logos_guest.append(logo_link[1])

            # Listen mit Datum, Uhrzeit und Team-ID werden in einer Tabelle gespeichert
            df = pd.DataFrame(
                list(zip(dates, times, teams)), columns=["Datum", "Zeit", "Team"]
            )
            df.insert(len(df.columns), "KW", kw)

            if df.shape[0] > 0:
                df.insert(len(df.columns), "Heim", club1)
                df.insert(len(df.columns), "Gast", club2)
                df.insert(len(df.columns), "Logo Heim", logos_home)
                df.insert(len(df.columns), "Logo Gast", logos_guest)

                # Alle Links zum Spiel und zu den Mannschaften auf fussball.de auslesen
                links = table.find_all("a")
                homeLinks = []
                guestLinks = []
                spielLinks = []
                for i in range(2, len(links), 6):
                    homeLinks.append(links[i].get("href"))
                    guestLinks.append(links[i + 1].get("href"))
                    spielLinks.append(links[i + 2].get("href"))

                df.insert(len(df.columns), "home_link", homeLinks)
                df.insert(len(df.columns), "guest_link", guestLinks)
                df.insert(len(df.columns), "Spiel", spielLinks)

            numOfGames += df.shape[0]

            # Fix: CSV-Append-Logik mit Flag statt idx == 0
            if not file_created:
                df.to_csv(outfile, index=False)
                file_created = True
            else:
                df.to_csv(outfile, mode="a", index=False, header=False)

        if df.shape[0] > 0:
            teams_mit_daten.add(team)

    except Exception as e:  # Fix: kein nackter except mehr
        print(f"no data for {team}: {e}")

print("number of games: " + str(numOfGames))

# Tabellenplätze und Spielanzahl in Spiele_Links.csv speichern
team_urls["Platz"] = team_urls["team"].map(plaetze).fillna("")
team_urls["Spiele"] = team_urls["team"].map(spiele_dict).fillna("")
team_urls["Tore"] = team_urls["team"].map(tore_dict).fillna("")
team_urls["Punkte"] = team_urls["team"].map(punkte_dict).fillna("")
# Staffel wird NICHT überschrieben – manuell in Spiele_Links.csv pflegen
team_urls.to_csv(os.path.join(SCRIPT_DIR, "Spiele_Links.csv"), index=False)

# Gesamtübersicht aller ABI-Teams gruppiert nach Kategorie (A/B/C/D × Junioren/Juniorinnen)
def team_gruppe(name):
    buchstabe = name[0]
    return f"{buchstabe}-Juniorinnen" if "J-innen" in name else f"{buchstabe}-Junioren"

gruppen = {}         # {gruppe: [(team_name, platz, spiele, staffel), ...]}
gruppen_url = {}     # {gruppe: fussball_url}
ad_teams = team_urls[
    team_urls["team"].str[0].isin(list("ABCD")) &
    (team_urls.get("aktiv", pd.Series(1, index=team_urls.index)).astype(str) != "0")
]
for _, row in ad_teams.iterrows():
    team_name = row["team"]
    gruppe = team_gruppe(team_name)
    platz = str(row.get("Platz", "")).strip()
    sp = str(row.get("Spiele", "")).strip()
    stfl = str(row.get("Staffel", "")).strip()
    gruppen.setdefault(gruppe, []).append((team_name, platz, sp, stfl))
    fussball_url = str(row.get("url", "")).strip().rstrip("#!/")
    if fussball_url and gruppe not in gruppen_url:
        gruppen_url[gruppe] = fussball_url

rows_html = ""
for _, row in ad_teams.iterrows():
    tname = row["team"]
    p = str(row.get("Platz", "")).strip()
    sp = str(row.get("Spiele", "")).strip()
    pkt = str(row.get("Punkte", "")).strip()
    keine_spiele = sp in ("", "0")
    platz_text = f'<span class="abi-platz-badge">{p}</span>' if (p and not keine_spiele) else "–"
    spiele_text = sp if sp else "–"
    pkt_text = f"<strong>{pkt}</strong>" if (pkt and not keine_spiele) else "–"
    fussball_url = str(row.get("url", "")).strip().rstrip("#!/")
    buchstabe = tname[0].lower()
    kategorie = "juniorinnen" if "J-innen" in tname else "junioren"
    sgm_url = f"https://sgm-abi.de/teams/{buchstabe}-{kategorie}"
    anzeigename = f"{tname.split('-')[0]}-{kategorie.capitalize()}"
    team_cell = (f'<a href="{sgm_url}">{anzeigename}</a>'
                 f', <a href="{fussball_url}" target="_blank" rel="noopener" '
                 f'style="color:#aaa;font-size:11px">fussball.de</a>')
    tr_style = " style='color:#bbb'" if keine_spiele else ""
    rows_html += (
        f"\t<tr{tr_style}>\n\t\t<td>{team_cell}</td>\n"
        f"\t\t<td style='text-align:center'>{spiele_text}</td>\n"
        f"\t\t<td style='text-align:center'>{pkt_text}</td>\n"
        f"\t\t<td style='text-align:center'>{platz_text}</td>\n\t</tr>\n"
    )

stand_alle = datetime.datetime.now(tz=ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y, %H:%M Uhr")
alle_teams_html = f"""<style>
.at-widget {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0.8em 0; }}
.at-titel {{ font-size: 14px; font-weight: 700; color: #1159af; margin-bottom: 6px; padding-bottom: 4px; border-bottom: 2px solid #1159af; }}
.at-table {{ width: 100%; border-collapse: collapse; font-size: 14px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
.at-table thead tr {{ background-color: #1159af; color: #fff; }}
.at-table thead th {{ padding: 7px 9px; text-align: left; font-weight: 600; font-size: 14px; }}
.at-table tbody tr {{ border-bottom: 1px solid #e0e0e0; }}
.at-table tbody tr:nth-child(even) {{ background-color: #f7f7f7; }}
.at-table tbody td {{ padding: 6px 9px; font-size: 14px; }}
.at-platz-badge {{ display: inline-block; min-width: 24px; text-align: center; padding: 2px 5px; border-radius: 4px; font-size: 13px; font-weight: bold; background: #1159af; color: #fff; }}
.at-quelle {{ font-size: 12px; color: #aaa; margin-top: 5px; text-align: right; }}
</style>
<div class="at-widget">
  <div class="at-titel">📊 Tabellenplätze ABI-Teams</div>
  <table class="at-table">
    <thead><tr><th>Team</th><th style="text-align:center">Sp</th><th style="text-align:center">Pkt</th><th style="text-align:center">Platz</th></tr></thead>
    <tbody>
{rows_html}    </tbody>
  </table>
  <p style="font-size:12px;color:#aaa;margin-top:5px;text-align:right"><a href="https://www.fussball.de" target="_blank" rel="noopener">fussball.de</a> &nbsp;|&nbsp; Stand: {stand_alle}</p>
</div>"""

generated_html_files = []

alle_teams_path = os.path.join(HTML_DIR, "alle_teams.html")
with open(alle_teams_path, "w", encoding="utf-8") as f:
    f.write(alle_teams_html)
print("alle_teams.html gespeichert")
generated_html_files.append(alle_teams_path)

termine_path = os.path.join(SCRIPT_DIR, "abi_termine.csv")
termine_df = pd.read_csv(termine_path) if os.path.exists(termine_path) else pd.DataFrame(columns=["Datum", "Zeit", "Titel", "Team", "Link"])

termin_heute = datetime.datetime.now(tz=ZoneInfo("Europe/Berlin")).date()

def termin_ist_aktuell(datum_str):
    try:
        d, m, y = str(datum_str).split(".")
        return datetime.date(int(y) + 2000, int(m), int(d)) >= termin_heute
    except (TypeError, ValueError):
        return True

if not termine_df.empty:
    termine_df = termine_df[termine_df["Datum"].apply(termin_ist_aktuell)].copy()

if os.path.exists(outfile):
    df = pd.read_csv(outfile, sep=",")
    df["Typ"] = "Spiel"
else:
    if termine_df.empty:
        print("Keine Spiele und keine Termine – lade Tabelle hoch und beende.")
        sftp_upload([alle_teams_path], kw_current=kw_current)
        raise SystemExit(0)
    df = pd.DataFrame(columns=["Datum", "Zeit", "Team", "KW", "Heim", "Gast",
                                "Logo Heim", "Logo Gast", "home_link", "guest_link",
                                "Spiel", "Spielort", "Spielort_URL", "Typ"])

if not termine_df.empty:
    def datum_zu_kw(datum_str):
        try:
            d, m, y = datum_str.split(".")
            return datetime.date(int(y) + 2000, int(m), int(d)).isocalendar()[1]
        except Exception:
            return 0

    termin_rows = pd.DataFrame({
        "Datum": termine_df["Datum"].astype(str),
        "Zeit": termine_df["Zeit"].astype(str),
        "Team": termine_df.get("Team", pd.Series(["Alle"] * len(termine_df))).fillna("Alle"),
        "KW": termine_df["Datum"].astype(str).apply(datum_zu_kw),
        "Heim": termine_df["Titel"].astype(str),
        "Gast": "",
        "Logo Heim": "", "Logo Gast": "",
        "home_link": "", "guest_link": "",
        "Spiel": termine_df.get("Link", pd.Series([""] * len(termine_df))).fillna(""),
        "Spielort": "", "Spielort_URL": "",
        "Typ": "Termin",
    })
    df = pd.concat([df, termin_rows], ignore_index=True)

# Spielort für Auswärtsspiele der Teams A–D von der Detailseite abrufen
def get_spielort(spiel_url):
    """Gibt (ort, maps_url) zurück, z.B. ('Löchgau', 'https://...')."""
    try:
        resp = requests.get(spiel_url)
        soup_spiel = BeautifulSoup(resp.text, HTML_PARSER)
        maps_link = soup_spiel.find("a", href=re.compile(r"google\.(de|com)/maps"))
        if maps_link:
            maps_url = maps_link["href"]
            params = parse_qs(urlparse(maps_url).query)
            adresse = re.sub(r",?\s*\d{5}\s*", ", ", unquote_plus(params.get("q", [""])[0])).strip(", ")
            ort = adresse.rsplit(",", 1)[-1].strip()
            return ort, maps_url
    except Exception:
        pass
    return "", ""


def get_ergebnis(spiel_url):
    """Endstand + Halbzeitstand von der fussball.de Spielseite.
    Gibt 'X:Y (A:B)' oder '' zurück."""
    try:
        resp = requests.get(spiel_url, headers=HEADERS, timeout=10)
        soup_spiel = BeautifulSoup(resp.text, HTML_PARSER)
        hr = soup_spiel.find(class_="half-result")
        if not hr:
            return ""
        goals_divs = soup_spiel.find_all(class_="goals")
        if len(goals_divs) >= 2:
            home = len(re.findall(r"\d+'", goals_divs[0].get_text()))
            away = len(re.findall(r"\d+'", goals_divs[1].get_text()))
            hz_m = re.search(r"(\d{1,2})\s*:\s*(\d{1,2})", hr.get_text())
            hz = f" ({hz_m.group(1)}:{hz_m.group(2)})" if hz_m else ""
            return f"{home}:{away}{hz}"
    except Exception:
        pass
    return ""

# Datum parsen
jetzt = datetime.datetime.now(tz=ZoneInfo("Europe/Berlin"))
heute = jetzt.date()
jetzt_str = jetzt.strftime("%d.%m.%Y, %H:%M Uhr")

def parse_datum(datum_str):
    try:
        d, m, y = datum_str.split(".")
        return datetime.date(int(y) + 2000, int(m), int(d))
    except Exception:
        return None

def in_zeitfenster(datum_str, von, bis):
    d = parse_datum(datum_str)
    return d is not None and von <= d <= bis

# Rollierende Fenster für Spielortabfrage und Per-Team-Widgets
lw_von = heute - datetime.timedelta(days=7)   # letzte Woche: vor 7 Tagen
lw_bis = heute - datetime.timedelta(days=1)   # letzte Woche: gestern
cw_von = heute                                 # von heute bis +7 Tage
cw_bis = heute + datetime.timedelta(days=7)
nw_von = heute + datetime.timedelta(days=8)   # +8 bis +14 Tage
nw_bis = heute + datetime.timedelta(days=14)

spielorte_text = []
spielorte_url = []
for idx in df.index:
    team = df.loc[idx, "Team"]
    heim = str(df.loc[idx, "Heim"])
    is_spiel = df.loc[idx, "Typ"] == "Spiel" if "Typ" in df.columns else True
    is_ad_team = team[0] in "ABCD" and is_spiel
    # Spielort für die kommenden 14 Tage abrufen
    in_naechste_kw = in_zeitfenster(str(df.loc[idx, "Datum"]), cw_von, nw_bis)
    if is_ad_team and in_naechste_kw:
        print(f"Lade Spielort für {team}: {df.loc[idx, 'Spiel']}")
        adresse, maps_url = get_spielort(df.loc[idx, "Spiel"])
        spielorte_text.append(adresse)
        spielorte_url.append(maps_url)
        time.sleep(0.5)
    else:
        spielorte_text.append("")
        spielorte_url.append("")

df["Spielort"] = spielorte_text
df["Spielort_URL"] = spielorte_url
df.to_csv(outfile, index=False)

# Inline-Style-Konstanten für WordPress-Kompatibilität
S_TABLE = 'style="width:100%;border-collapse:collapse;font-size:14px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;text-align:left"'
S_THEAD_TR = 'style="background-color:#1159af!important;color:#fff!important"'
S_TH = 'style="padding:7px 9px;text-align:left!important;font-weight:600;background-color:#1159af!important;color:#fff!important;white-space:nowrap"'
S_TD = 'style="padding:6px 9px;vertical-align:middle;border-bottom:1px solid #e0e0e0"'
S_TD_DATE = 'style="padding:6px 9px;vertical-align:middle;border-bottom:1px solid #e0e0e0;white-space:nowrap"'
# Auswärts-Badge entfällt bewusst (mehr Platz für Ortsnamen); Heim-Badge orange als Komplementärfarbe zu Blau
S_BADGE_HEIM = 'class="abi-badge-heim" style="display:inline-block;padding:1px 6px;border-radius:3px;font-size:0.75em;font-weight:bold;background:#1159af;color:#fff"'
S_TITEL = 'style="font-size:14px;font-weight:700;color:#1159af;margin-bottom:6px;padding-bottom:4px;border-bottom:2px solid #1159af"'
S_QUELLE = 'style="font-size:12px;color:#aaa;margin-top:5px;text-align:right"'

def build_spiele_html(data, von, bis, titel, leer_text="Keine Spiele im Zeitraum",
                      alle_termine=False, only_upcoming=False):
    """Erzeugt eine mobile-first Spielübersicht für den gegebenen Zeitraum."""
    if alle_termine and "Typ" in data.columns:
        spiele = data[data["Typ"] != "Termin"]
        termine = data[data["Typ"] == "Termin"]
        filtered_spiele = spiele[spiele["Datum"].apply(lambda d: in_zeitfenster(d, von, bis))]
        filtered_termine = termine[termine["Datum"].apply(lambda d: in_zeitfenster(d, von, bis))]
        filtered = pd.concat([filtered_spiele, filtered_termine]).copy()
    else:
        filtered = data[data["Datum"].apply(lambda d: in_zeitfenster(d, von, bis))].copy()

    if only_upcoming and not filtered.empty:
        now = datetime.datetime.now(tz=ZoneInfo("Europe/Berlin"))

        def kickoff_is_upcoming(row):
            if row.get("Typ") == "Termin":
                event_date = parse_datum(str(row["Datum"]))
                return event_date is not None and event_date >= now.date()
            match_date = parse_datum(str(row["Datum"]))
            try:
                match_time = datetime.datetime.strptime(str(row["Zeit"]).strip(), "%H:%M").time()
            except ValueError:
                print(f"⚠️ Anstoßzeit unbekannt – Spiel wird nicht als ausstehend angezeigt: {row.get('Spiel', '')}")
                return False
            if match_date is None:
                return False
            kickoff = datetime.datetime.combine(match_date, match_time, tzinfo=now.tzinfo)
            return kickoff > now

        filtered = filtered[filtered.apply(kickoff_is_upcoming, axis=1)].copy()

    if not filtered.empty:
        filtered["_sort_datetime"] = pd.to_datetime(
            filtered["Datum"] + " " + filtered["Zeit"],
            format="%d.%m.%y %H:%M"
        )
        filtered = filtered.sort_values(by="_sort_datetime")
        filtered["Heim"] = filtered["Heim"].replace(ABI_TEAM_REGEX, ABI_TEAM, regex=True)
        filtered["Gast"] = filtered["Gast"].replace(ABI_TEAM_REGEX, ABI_TEAM, regex=True)

    rows_html = ""
    for row_num, ind in enumerate(filtered.index):
        typ = filtered["Typ"][ind] if "Typ" in filtered.columns else "Spiel"
        datum_str = filtered["Datum"][ind]
        zeit = str(filtered["Zeit"][ind]).strip()

        if typ == "Termin":
            termin_titel = str(filtered["Heim"][ind])
            team_str = str(filtered["Team"][ind])
            termin_link = str(filtered["Spiel"][ind]).strip() if "Spiel" in filtered.columns else ""
            if termin_link and termin_link.lower() != "nan":
                termin_titel = f'<a href="{termin_link}" target="_blank">{termin_titel}</a>'
            rows_html += f"""    <div style="padding:8px 0;border-bottom:1px solid #e0e0e0;background-color:#fff8e1;border-left:3px solid #f59e0b">
      <div style="padding:0 9px;font-weight:600;color:#555">{datum_str} | {zeit} · {team_str} · 📅 Termin</div>
      <div style="padding:2px 9px 0"><strong>{termin_titel}</strong></div>
    </div>\n"""
            continue

        heim = filtered["Heim"][ind].replace("\u200b", "")
        gast = filtered["Gast"][ind].replace("\u200b", "")
        textwidth = 20
        is_heimspiel = heim == ABI_TEAM
        badge = f'<span {S_BADGE_HEIM}>Heim</span>' if is_heimspiel else ""
        team_name = filtered["Team"][ind]
        if is_heimspiel:
            heim_text = f"{heim} {team_name}"
            gast_text = gast if len(gast) < textwidth else f"{gast[:textwidth]}..."
        else:
            heim_text = heim if len(heim) < textwidth else f"{heim[:textwidth]}..."
            gast_text = f"{gast} {team_name}"
        spiellink = filtered["Spiel"][ind]
        datum_str = filtered["Datum"][ind]
        zeit = filtered["Zeit"][ind].strip()
        # Team-Kürzel voranstellen, damit die Mannschaft beim Überfliegen sofort erkennbar ist
        spiel_text = f'<strong style="color:#1159af">{team_name}:</strong> <a href="{spiellink}" target="_blank">{heim_text} vs. {gast_text}</a>'
        ergebnis = str(filtered["Ergebnis"][ind]).strip() if "Ergebnis" in filtered.columns else ""
        spielort_text = str(filtered["Spielort"][ind]).strip()
        spielort_url = filtered["Spielort_URL"][ind]
        zusatz_teile = [t for t in (
            badge,
            f'📍 <a href="{spielort_url}" target="_blank">{spielort_text}</a>' if isinstance(spielort_url, str) and spielort_url and spielort_text else "",
        ) if t]
        zusatz_html = " · " + " · ".join(zusatz_teile) if zusatz_teile else ""
        if ergebnis:
            spiel_text += f'<br><small style="font-weight:bold;color:#1159af">Endstand: {ergebnis}</small>'
        tr_bg = "background-color:#f0f4fb;" if row_num % 2 == 1 else ""
        rows_html += f"""    <div style="padding:8px 0;border-bottom:1px solid #e0e0e0;{tr_bg}">
      <div style="padding:0 9px;font-weight:600;color:#555">{datum_str} | {zeit}{zusatz_html}</div>
      <div style="padding:2px 9px 0">{spiel_text}</div>
    </div>\n"""

    if not rows_html:
        rows_html = f'    <div style="padding:8px;color:#aaa;text-align:center">{leer_text} ({von.strftime("%d.%m.")} – {bis.strftime("%d.%m.")})</div>\n'

    return f"""<!-- ABI Spiele -->
<div class="aktuelle" style="margin:1em 0;text-align:left;font-size:14px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif">
  <div {S_TITEL}>{titel}</div>
    <div>{rows_html}  </div>
  <p {S_QUELLE}>Stand: {jetzt_str}</p>
</div>"""


def build_last_week_html():
    """Vorherige KW plus bereits gespielte Partien der aktuellen KW anzeigen."""
    rows_html = ""
    row_num = 0

    for kw_n, nur_mit_ergebnis in ((kw_prev, False), (kw_current, True)):
        kw_path = os.path.join(HTML_DIR, f"spiele_KW{kw_n}.html")
        if not os.path.exists(kw_path):
            continue

        with open(kw_path, encoding="utf-8") as f:
            kw_soup = BeautifulSoup(f.read(), HTML_PARSER)

        for spiel in kw_soup.select(".aktuelle > div:nth-of-type(2) > div"):
            details = spiel.find_all("div", recursive=False)
            if len(details) < 2:
                continue
            link = details[1].find("a", href=re.compile(r"/spiel/"))
            if not link:
                continue

            spiel_url = link.get("href", "")
            print(f"Lade Ergebnis ({details[0].get_text(' ', strip=True)}): {spiel_url}")
            ergebnis = get_ergebnis(spiel_url)
            time.sleep(0.5)
            if nur_mit_ergebnis and not ergebnis:
                continue

            spiel_content = details[1].decode_contents().strip()
            if ergebnis:
                is_heim = "abi-badge-heim" in details[0].decode_contents()
                score_m = re.match(r"(\d+):(\d+)", ergebnis)
                pokal = ""
                if score_m:
                    home_g, away_g = int(score_m.group(1)), int(score_m.group(2))
                    abi_g = home_g if is_heim else away_g
                    opp_g = away_g if is_heim else home_g
                    if abi_g > opp_g:
                        pokal = "🏆 "
                spiel_content += f'<br><small style="font-weight:bold;color:#1159af">{pokal}Endstand: {ergebnis}</small>'
            tr_bg = "background-color:#f0f4fb;" if row_num % 2 == 1 else ""
            rows_html += f"""    <div style="padding:8px 0;border-bottom:1px solid #e0e0e0;{tr_bg}">
            <div style="padding:0 9px;font-weight:600;color:#555">{details[0].decode_contents().strip()}</div>
            <div style="padding:2px 9px 0">{spiel_content}</div>
        </div>\n"""
            row_num += 1

    if not rows_html:
        rows_html = f'    <div style="padding:8px;color:#aaa;text-align:center">Keine Spiele in KW{kw_prev} und noch keine Ergebnisse in KW{kw_current}</div>\n'
    titel = f"⚽ KW{kw_prev} + Ergebnisse KW{kw_current}"
    return f"""<!-- ABI Spiele -->
<div class="aktuelle" style="margin:1em 0;text-align:left;font-size:14px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif">
  <div {S_TITEL}>{titel}</div>
    <div>{rows_html}  </div>
  <p {S_QUELLE}>Stand: {jetzt_str}</p>
</div>"""


# KW-Nummern und ISO-KW-Grenzen
kw_current = heute.isocalendar()[1]
kw_prev    = (heute - datetime.timedelta(weeks=1)).isocalendar()[1]
kw_start   = heute - datetime.timedelta(days=heute.weekday())  # dieser Montag
kw_end = kw_start + datetime.timedelta(days=6)
kw_next_start = kw_start + datetime.timedelta(days=7)
kw_next_end = kw_next_start + datetime.timedelta(days=6)
kw_next = kw_next_start.isocalendar()[1]

# KW-Archivdateien für aktuelle + nächste 2 Wochen generieren
# Regel: Hat die KW bereits begonnen UND die Datei existiert schon → einfrieren
kw_filename = f"spiele_KW{kw_current}.html"  # wird unten für SFTP benötigt

for delta in range(3):  # KW+0, KW+1, KW+2
    ref_tag    = heute + datetime.timedelta(weeks=delta)
    kw_n       = ref_tag.isocalendar()[1]
    kw_n_start = ref_tag - datetime.timedelta(days=ref_tag.weekday())
    kw_n_end   = kw_n_start + datetime.timedelta(days=6)
    kw_n_file  = f"spiele_KW{kw_n}.html"
    kw_n_path  = os.path.join(HTML_DIR, kw_n_file)

    woche_hat_begonnen = kw_n_start <= heute

    if woche_hat_begonnen and os.path.exists(kw_n_path):
        print(f"  ❄️  {kw_n_file} eingefroren – KW{kw_n} läuft bereits, wird nicht überschrieben")
        continue

    print(f"  📝 Generiere {kw_n_file} ({kw_n_start} – {kw_n_end})")
    html = build_spiele_html(
        df, kw_n_start, kw_n_end,
        titel=f"⚽ KW{kw_n} ({kw_n_start.strftime('%d.%m.')} – {kw_n_end.strftime('%d.%m.%y')})",
        leer_text=f"Keine Spiele in KW{kw_n}"
    )
    with open(kw_n_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  ✅ {kw_n_file} gespeichert")

# Diese Woche: aktuelle ISO-KW, nur Spiele mit zukünftigem Anstoß
print(f"Generiere current_week.html (KW{kw_current}: {kw_start} – {kw_end})")
current_week_html = build_spiele_html(
    df, kw_start, kw_end,
    titel=f"⚽ KW{kw_current} ({kw_start.strftime('%d.%m.')} – {kw_end.strftime('%d.%m.%y')})",
    leer_text=f"Keine Spiele in KW{kw_current}",
    alle_termine=True,
    only_upcoming=True,
)
winterpause_highlight = termine_df[
    termine_df["Titel"].astype(str).str.contains("DFB-Basis-Coach", na=False)
]
if not winterpause_highlight.empty:
    highlight_row = winterpause_highlight.iloc[0]
    highlight_title = str(highlight_row["Titel"]).strip()
    highlight_link = str(highlight_row["Link"]).strip()
    highlight_html = f"""
<div style="margin:1em 0;text-align:left;font-size:14px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif">
  <div {S_TITEL}>Nächste Highlights nach der Winterpause</div>
  <div style="display:flex;justify-content:space-between;gap:12px;padding:8px 9px;border-bottom:1px solid #e0e0e0">
    <div style="flex:0 0 auto;font-weight:600;color:#555">Januar 2027</div>
    <div style="text-align:right"><strong><a href="{highlight_link}" target="_blank" rel="noopener">{highlight_title}</a></strong></div>
  </div>
</div>"""
    current_week_html += "\n" + highlight_html
current_week_path = os.path.join(HTML_DIR, "current_week.html")
with open(current_week_path, "w", encoding="utf-8") as f:
    f.write(current_week_html)
print("current_week.html gespeichert")
generated_html_files.append(current_week_path)

# Nächste Woche: exakt die nächste ISO-KW
print(f"Generiere next_week.html (KW{kw_next}: {kw_next_start} – {kw_next_end})")
next_week_html = build_spiele_html(
    df, kw_next_start, kw_next_end,
    titel=f"⚽ KW{kw_next} ({kw_next_start.strftime('%d.%m.')} – {kw_next_end.strftime('%d.%m.%y')})",
    leer_text=f"Keine Spiele in KW{kw_next}"
)
next_week_path = os.path.join(HTML_DIR, "next_week.html")
with open(next_week_path, "w", encoding="utf-8") as f:
    f.write(next_week_html)
print("next_week.html gespeichert")
generated_html_files.append(next_week_path)

# Letzte Woche (mit Ergebnissen, aus gefrorenen KW-Dateien)
print("Generiere last_week.html …")
last_week_html = build_last_week_html()
last_week_path = os.path.join(HTML_DIR, "last_week.html")
with open(last_week_path, "w", encoding="utf-8") as f:
    f.write(last_week_html)
print("last_week.html gespeichert")
generated_html_files.append(last_week_path)

# Rollierendes 7-Tage-Fenster für Per-Team-Widgets
kw_data = df[df["Datum"].apply(lambda d: in_zeitfenster(d, cw_von, cw_bis))].copy()
if not kw_data.empty:
    kw_data["_sort_datetime"] = pd.to_datetime(
        kw_data["Datum"] + " " + kw_data["Zeit"],
        format="%d.%m.%y %H:%M"
    )
    kw_data = kw_data.sort_values(by="_sort_datetime")
    kw_data["Heim"] = kw_data["Heim"].replace(ABI_TEAM_REGEX, ABI_TEAM, regex=True)
    kw_data["Gast"] = kw_data["Gast"].replace(ABI_TEAM_REGEX, ABI_TEAM, regex=True)

aktuelle_spiele_html = current_week_html

with open(os.path.join(HTML_DIR, "komplett_abi.html"), "w", encoding="utf-8") as f:
    f.write(aktuelle_spiele_html + "\n\n" + alle_teams_html)
print("komplett_abi.html gespeichert")

# Per-Team komplett HTML generieren (Spiele + Ligatabelle)
S_TH_LIG = 'style="padding:6px 7px;text-align:left;font-weight:600;background-color:#1159af!important;color:#fff!important;font-size:13px"'
S_TH_LIG_C = 'style="padding:6px 7px;text-align:center;font-weight:600;background-color:#1159af!important;color:#fff!important;font-size:13px"'

for _, row in ad_teams.iterrows():
    tname = row["team"]
    if tname not in staffel_ids or tname not in team_ids_map:
        continue

    # Gefilterte Spiele für dieses Team
    team_spiele = kw_data[kw_data["Team"] == tname]
    team_rows_html = ""
    for row_num, ind in enumerate(team_spiele.index):
        heim = team_spiele["Heim"][ind].replace("\u200b", "")
        gast = team_spiele["Gast"][ind].replace("\u200b", "")
        is_heimspiel = heim == ABI_TEAM
        badge = f'<span {S_BADGE_HEIM}>Heim</span>' if is_heimspiel else ""
        if is_heimspiel:
            heim_text = f"{heim} {tname}"
        else:
            heim_text = heim if len(heim) < 44 else f"{heim[:45]}..."
        if is_heimspiel:
            gast_text = gast if len(gast) < 44 else f"{gast[:45]}..."
        else:
            gast_text = f"{gast} {tname}"
        spiellink = team_spiele["Spiel"][ind]
        datum = team_spiele["Datum"][ind]
        zeit = team_spiele["Zeit"][ind].strip()
        spiel_text = f'<a href="{spiellink}" target="_blank">{heim_text} vs. {gast_text}</a>'
        spielort_text = team_spiele["Spielort"][ind]
        spielort_url = team_spiele["Spielort_URL"][ind]
        if isinstance(spielort_url, str) and spielort_url:
            spiel_text += f'<br><small>📍 <a href="{spielort_url}" target="_blank">{spielort_text}</a></small>'
        tr_bg = ' style="background-color:#f0f4fb"' if row_num % 2 == 1 else ""
        badge_html = f"<br>{badge}" if badge else ""
        team_rows_html += f"""    <tr{tr_bg}>
      <td {S_TD_DATE}>{datum} | {zeit}{badge_html}</td>
      <td {S_TD}>{spiel_text}</td>
    </tr>\n"""

    if not team_rows_html:
        team_rows_html = '    <tr><td colspan="2" style="padding:8px;color:#aaa;text-align:center">Keine Spiele in den nächsten 7 Tagen</td></tr>\n'

    spiele_html = f"""<!-- Spiele {tname} -->
<div style="margin:0.8em 0;overflow-x:auto;text-align:left">
  <div {S_TITEL}>⚽ Nächste Spiele – {tname}</div>
  <table {S_TABLE}>
    <thead>
      <tr {S_THEAD_TR}>
        <th {S_TH}>Datum</th>
        <th {S_TH}>Begegnung</th>
      </tr>
    </thead>
    <tbody>
{team_rows_html}    </tbody>
  </table>
  <p {S_QUELLE}>Stand: {jetzt_str}</p>
</div>"""

    # Volle Ligatabelle
    liga_rows = get_full_table_rows(staffel_ids[tname], team_ids_map[tname])
    liga_html = ""
    if liga_rows:
        liga_html = f"""
<!-- Ligatabelle {tname} -->
<div style="margin:0.8em 0;overflow-x:auto;text-align:left">
  <div {S_TITEL}>📊 Ligatabelle – {tname}</div>
  <table style="width:100%;border-collapse:collapse;font-size:13px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif">
    <thead>
      <tr style="background-color:#1159af!important;color:#fff!important">
        <th {S_TH_LIG_C}>Pl.</th>
        <th {S_TH_LIG}>Mannschaft</th>
        <th {S_TH_LIG_C}>Sp</th>
        <th {S_TH_LIG_C}>Tore</th>
        <th {S_TH_LIG_C}>Pkt</th>
      </tr>
    </thead>
    <tbody>
{liga_rows}    </tbody>
  </table>
  <p {S_QUELLE}><a href="https://www.fussball.de" target="_blank">fussball.de</a> &nbsp;|&nbsp; Stand: {jetzt_str}</p>
</div>"""

    filename = f"komplett_{tname.replace('/', '-').replace(' ', '_')}.html"
    filepath = os.path.join(HTML_DIR, filename)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(spiele_html + liga_html)
    print(f"{filename} gespeichert")

sftp_upload(generated_html_files, kw_current=kw_current)
