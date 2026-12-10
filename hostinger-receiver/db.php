<?php
/**
 * SQLite PDO connection & auto-migration for Hostinger shared hosting.
 */

declare(strict_types=1);

require_once __DIR__ . '/config.php';

function get_db(): PDO
{
    static $pdo = null;
    if ($pdo instanceof PDO) {
        return $pdo;
    }

    $dataDir = dirname(DB_PATH);
    if (!is_dir($dataDir)) {
        mkdir($dataDir, 0755, true);
    }

    // Defense-in-depth: ensure /data/ cannot be listed or downloaded directly
    $dataHtaccess = $dataDir . '/.htaccess';
    if (!file_exists($dataHtaccess)) {
        @file_put_contents($dataHtaccess, "Require all denied\nDeny from all\n");
    }

    $pdo = new PDO('sqlite:' . DB_PATH, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);

    $pdo->exec('PRAGMA journal_mode = WAL;');
    $pdo->exec('PRAGMA synchronous = NORMAL;');
    $pdo->exec('PRAGMA busy_timeout = 5000;');

    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            place_id TEXT UNIQUE NOT NULL,
            business_name TEXT NOT NULL,
            category TEXT,
            city TEXT,
            query_used TEXT,
            phone TEXT,
            website TEXT,
            email TEXT,
            gst_number TEXT,
            address TEXT,
            rating REAL,
            reviews_count INTEGER,
            is_distributor_match INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT "New",
            notes TEXT DEFAULT "",
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );'
    );

    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_leads_city ON leads(city);');
    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_leads_match ON leads(is_distributor_match);');
    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);');

    // Safe migration if upgrading an existing leads.sqlite without gst_number
    $cols = $pdo->query('PRAGMA table_info(leads)')->fetchAll();
    $hasGst = false;
    foreach ($cols as $col) {
        if (($col['name'] ?? '') === 'gst_number') {
            $hasGst = true;
            break;
        }
    }
    if (!$hasGst) {
        $pdo->exec('ALTER TABLE leads ADD COLUMN gst_number TEXT;');
    }

    return $pdo;
}
