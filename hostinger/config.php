<?php
/**
 * Hostinger AI Sales Agent Configuration
 *
 * Change API_KEY and ADMIN_PASSWORD before uploading to Hostinger.
 */

declare(strict_types=1);

define('API_KEY', 'replace-with-a-strong-random-secret');
define('ADMIN_PASSWORD', 'change-this-admin-password');
define('DB_PATH', __DIR__ . '/database.sqlite');

// Authenticated Hostinger SMTP (prevents Spam)
define('SMTP_HOST', 'smtp.hostinger.com');
define('SMTP_PORT', 465);
define('SMTP_USER', 'allways@fonestand.com');
define('SMTP_PASS', '7A?i8$xkkAQEFKm=');
