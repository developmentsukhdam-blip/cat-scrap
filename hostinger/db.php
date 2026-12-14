<?php
/**
 * SQLite PDO connection & auto-migration for /hostinger.
 * Uses WAL journal mode and 5000ms busy_timeout to prevent file locking.
 */

declare(strict_types=1);

require_once __DIR__ . '/config.php';

function get_db(): PDO
{
    static $pdo = null;
    if ($pdo instanceof PDO) {
        return $pdo;
    }

    $pdo = new PDO('sqlite:' . DB_PATH, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);

    $pdo->exec('PRAGMA journal_mode=WAL;');
    $pdo->exec('PRAGMA synchronous=NORMAL;');
    $pdo->exec('PRAGMA busy_timeout=5000;');
    $pdo->exec('PRAGMA foreign_keys=ON;');

    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS search_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT NOT NULL,
            state TEXT DEFAULT "",
            keyword TEXT NOT NULL,
            last_scraped_at DATETIME DEFAULT NULL,
            status TEXT NOT NULL DEFAULT "active"
        );'
    );

    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_name TEXT NOT NULL,
            contact_name TEXT DEFAULT "",
            phone TEXT DEFAULT "",
            email TEXT DEFAULT "",
            website TEXT DEFAULT "",
            city TEXT DEFAULT "",
            state TEXT DEFAULT "",
            raw_scrape_text TEXT DEFAULT "",
            ai_score INTEGER DEFAULT NULL,
            buyer_type TEXT DEFAULT NULL,
            custom_hook TEXT DEFAULT "",
            status TEXT NOT NULL DEFAULT "new",
            followup_step INTEGER NOT NULL DEFAULT 0,
            next_followup_at DATETIME DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );'
    );

    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER NOT NULL,
            channel TEXT NOT NULL DEFAULT "email",
            direction TEXT NOT NULL DEFAULT "outbound",
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (lead_id) REFERENCES leads(id) ON DELETE CASCADE
        );'
    );

    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);');
    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_leads_followup ON leads(status, next_followup_at);');
    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_messages_lead ON messages(lead_id, id);');

    // Seed default Indian furniture retail store search targets (with pincodes) if table is empty
    $count = (int) $pdo->query('SELECT COUNT(*) FROM search_targets')->fetchColumn();
    if ($count === 0) {
        $defaults = [
            ['Mumbai 400001', 'Maharashtra', 'furniture store'],
            ['Delhi 110001', 'Delhi', 'office furniture dealer'],
            ['Bengaluru 560001', 'Karnataka', 'furniture showroom'],
            ['Pune 411001', 'Maharashtra', 'study table dealer'],
            ['Ahmedabad 380001', 'Gujarat', 'furniture shop'],
            ['Hyderabad 500001', 'Telangana', 'furniture store'],
            ['Chennai 600001', 'Tamil Nadu', 'office furniture dealer'],
            ['Kolkata 700001', 'West Bengal', 'furniture showroom'],
            ['Jaipur 302001', 'Rajasthan', 'furniture store'],
            ['Surat 395001', 'Gujarat', 'furniture dealer'],
            ['Lucknow 226001', 'Uttar Pradesh', 'furniture showroom'],
            ['Indore 452001', 'Madhya Pradesh', 'furniture store'],
            ['Chandigarh 160001', 'Chandigarh', 'office furniture dealer'],
            ['Nagpur 440001', 'Maharashtra', 'furniture shop'],
            ['Kochi 682001', 'Kerala', 'furniture store'],
        ];
        $stmt = $pdo->prepare('INSERT INTO search_targets (city, state, keyword) VALUES (?, ?, ?)');
        foreach ($defaults as $row) {
            $stmt->execute($row);
        }
    }

    return $pdo;
}
