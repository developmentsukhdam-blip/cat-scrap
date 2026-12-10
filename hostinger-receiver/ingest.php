<?php
/**
 * Lead Ingestion Endpoint (POST JSON)
 *
 * Accepts a single lead object or {"leads": [...]} batch.
 * Validates X-API-Key header against API_KEY in config.php.
 */

declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');

require_once __DIR__ . '/db.php';

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    echo json_encode(['status' => 'error', 'message' => 'Method Not Allowed']);
    exit;
}

$providedKey = $_SERVER['HTTP_X_API_KEY'] ?? '';
if (!is_string($providedKey) || !hash_equals(API_KEY, $providedKey)) {
    http_response_code(401);
    echo json_encode(['status' => 'error', 'message' => 'Unauthorized']);
    exit;
}

$rawBody = file_get_contents('php://input');
$payload = json_decode($rawBody ?: '', true);

if (!is_array($payload)) {
    http_response_code(400);
    echo json_encode(['status' => 'error', 'message' => 'Invalid JSON payload']);
    exit;
}

$leads = isset($payload['leads']) && is_array($payload['leads'])
    ? $payload['leads']
    : [$payload];

$pdo = get_db();

$checkStmt = $pdo->prepare(
    'SELECT place_id FROM leads
     WHERE place_id = :place_id
        OR (LOWER(TRIM(business_name)) = LOWER(TRIM(:business_name)) AND LOWER(TRIM(COALESCE(city, ""))) = LOWER(TRIM(:city)))
     LIMIT 1'
);

$upsertStmt = $pdo->prepare(
    'INSERT INTO leads (
        place_id, business_name, category, city, query_used,
        phone, website, email, gst_number, address, rating, reviews_count,
        is_distributor_match
    ) VALUES (
        :place_id, :business_name, :category, :city, :query_used,
        :phone, :website, :email, :gst_number, :address, :rating, :reviews_count,
        :is_distributor_match
    )
    ON CONFLICT(place_id) DO UPDATE SET
        business_name = COALESCE(NULLIF(excluded.business_name, ""), leads.business_name),
        category = COALESCE(NULLIF(excluded.category, ""), leads.category),
        phone = COALESCE(NULLIF(excluded.phone, ""), leads.phone),
        website = COALESCE(NULLIF(excluded.website, ""), leads.website),
        email = COALESCE(NULLIF(excluded.email, ""), leads.email),
        gst_number = COALESCE(NULLIF(excluded.gst_number, ""), leads.gst_number),
        address = COALESCE(NULLIF(excluded.address, ""), leads.address),
        rating = COALESCE(excluded.rating, leads.rating),
        reviews_count = COALESCE(excluded.reviews_count, leads.reviews_count),
        is_distributor_match = MAX(leads.is_distributor_match, excluded.is_distributor_match),
        updated_at = CURRENT_TIMESTAMP;'
);

$inserted = 0;
$updated = 0;

$pdo->beginTransaction();
try {
    foreach ($leads as $item) {
        if (!is_array($item)) {
            continue;
        }
        $placeId = trim((string) ($item['place_id'] ?? ''));
        $businessName = trim((string) ($item['business_name'] ?? ''));
        if ($placeId === '' || $businessName === '') {
            continue;
        }

        $cityVal = trim((string) ($item['city'] ?? ''));
        $checkStmt->execute([
            ':place_id' => $placeId,
            ':business_name' => $businessName,
            ':city' => $cityVal,
        ]);
        $existingPlaceId = $checkStmt->fetchColumn();
        $exists = $existingPlaceId !== false;
        $targetPlaceId = $exists ? (string) $existingPlaceId : $placeId;

        $upsertStmt->execute([
            ':place_id' => $targetPlaceId,
            ':business_name' => $businessName,
            ':category' => $item['category'] ?? null,
            ':city' => $item['city'] ?? null,
            ':query_used' => $item['query_used'] ?? null,
            ':phone' => $item['phone'] ?? null,
            ':website' => $item['website'] ?? null,
            ':email' => $item['email'] ?? null,
            ':gst_number' => $item['gst_number'] ?? null,
            ':address' => $item['address'] ?? null,
            ':rating' => isset($item['rating']) && is_numeric($item['rating']) ? (float) $item['rating'] : null,
            ':reviews_count' => isset($item['reviews_count']) && is_numeric($item['reviews_count']) ? (int) $item['reviews_count'] : null,
            ':is_distributor_match' => !empty($item['is_distributor_match']) ? 1 : 0,
        ]);

        if ($exists) {
            $updated++;
        } else {
            $inserted++;
        }
    }
    $pdo->commit();
} catch (Throwable $e) {
    if ($pdo->inTransaction()) {
        $pdo->rollBack();
    }
    http_response_code(500);
    echo json_encode(['status' => 'error', 'message' => 'Database error: ' . $e->getMessage()]);
    exit;
}

echo json_encode([
    'status' => 'ok',
    'inserted' => $inserted,
    'updated' => $updated,
]);
