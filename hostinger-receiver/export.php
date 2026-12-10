<?php
/**
 * Password-protected CSV Export Endpoint.
 * Streams filtered leads from SQLite as UTF-8 CSV without buffering all rows.
 */

declare(strict_types=1);

session_start();

require_once __DIR__ . '/db.php';

if (empty($_SESSION['authenticated'])) {
    http_response_code(401);
    header('Content-Type: text/plain; charset=utf-8');
    echo 'Unauthorized. Please log in at index.php first.';
    exit;
}

$search = trim((string) ($_GET['search'] ?? ''));
$city = trim((string) ($_GET['city'] ?? ''));
$match = trim((string) ($_GET['match'] ?? ''));
$status = trim((string) ($_GET['status'] ?? ''));

$where = [];
$params = [];

if ($city !== '') {
    $where[] = 'LOWER(city) = LOWER(:city)';
    $params[':city'] = $city;
}
if ($match === '1') {
    $where[] = 'is_distributor_match = 1';
} elseif ($match === '0') {
    $where[] = 'is_distributor_match = 0';
}
if ($status !== '') {
    $where[] = 'status = :status';
    $params[':status'] = $status;
}
if ($search !== '') {
    $where[] = '(business_name LIKE :q OR email LIKE :q OR phone LIKE :q OR address LIKE :q OR category LIKE :q)';
    $params[':q'] = '%' . $search . '%';
}

$whereSql = $where ? ('WHERE ' . implode(' AND ', $where)) : '';

$pdo = get_db();
$stmt = $pdo->prepare(
    "SELECT id, place_id, business_name, category, city, query_used,
            phone, website, email, gst_number, address, rating, reviews_count,
            is_distributor_match, status, notes, created_at, updated_at
     FROM leads
     {$whereSql}
     ORDER BY id DESC"
);
$stmt->execute($params);

$filename = 'b2b_leads_' . date('Ymd_His') . '.csv';
header('Content-Type: text/csv; charset=utf-8');
header('Content-Disposition: attachment; filename="' . $filename . '"');
header('Pragma: no-cache');
header('Expires: 0');

$out = fopen('php://output', 'w');
// UTF-8 BOM for Excel compatibility
fwrite($out, "\xEF\xBB\xBF");

fputcsv($out, [
    'ID',
    'Place ID',
    'Business Name',
    'Category',
    'City',
    'Query Used',
    'Phone',
    'Website',
    'Email',
    'GST Number',
    'Address',
    'Rating',
    'Reviews',
    'Distributor Match',
    'Status',
    'Notes',
    'Created At',
    'Updated At',
]);

while ($row = $stmt->fetch(PDO::FETCH_ASSOC)) {
    fputcsv($out, [
        $row['id'],
        $row['place_id'],
        $row['business_name'],
        $row['category'],
        $row['city'],
        $row['query_used'],
        $row['phone'],
        $row['website'],
        $row['email'],
        $row['gst_number'] ?? '',
        $row['address'],
        $row['rating'],
        $row['reviews_count'],
        $row['is_distributor_match'],
        $row['status'],
        $row['notes'],
        $row['created_at'],
        $row['updated_at'],
    ]);
}

fclose($out);
