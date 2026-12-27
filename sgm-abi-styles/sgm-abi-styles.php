<?php

/**
 * Plugin Name: SGM ABI Custom Styles
 * Description: Zentrale CSS-Stile und kleine Helfer für sgm-abi.de (theme-unabhängig).
 * Version: 1.0
 */

if (! defined('ABSPATH')) {
    exit;
}

add_action('wp_enqueue_scripts', function () {
    $css_file = plugin_dir_path(__FILE__) . 'abi-custom.css';

    if (file_exists($css_file)) {
        wp_enqueue_style(
            'sgm-abi-custom-styles',
            plugin_dir_url(__FILE__) . 'abi-custom.css',
            array(),
            filemtime($css_file) // Automatisches Cache-Busting bei jeder Änderung
        );
    }
}, 20); // Priorität 20: lädt nach dem Theme-CSS