<?php
/**
 * Hostinger Lead Receiver Configuration
 *
 * IMPORTANT:
 * 1. Change API_KEY to match HOSTINGER_API_KEY in your Render .env / environment.
 * 2. Change ADMIN_PASSWORD before uploading to Hostinger.
 */

declare(strict_types=1);

define('API_KEY', 'replace-with-a-strong-random-secret');
define('ADMIN_PASSWORD', 'change-this-admin-password');
define('DB_PATH', __DIR__ . '/data/leads.sqlite');
