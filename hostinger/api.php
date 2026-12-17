<?php
/**
 * Hostinger REST API Gateway (?action=...)
 */

declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');

require_once __DIR__ . '/db.php';

$action = trim((string) ($_GET['action'] ?? ''));
$pdo = get_db();

function read_json_body(): array
{
    $raw = file_get_contents('php://input');
    $data = json_decode($raw ?: '', true);
    return is_array($data) ? $data : [];
}

switch ($action) {
    case '':
        echo json_encode([
            'ok' => true,
            'status' => 'ready',
            'actions' => ['get_next_target', 'push_leads', 'get_pending_leads', 'update_lead', 'log_inbound', 'send_email', 'get_stats', 'search_web'],
        ]);
        break;

    case 'get_next_target':
        $stmt = $pdo->query(
            'SELECT id, city, state, keyword, last_scraped_at
             FROM search_targets
             WHERE status = "active"
             ORDER BY last_scraped_at IS NOT NULL ASC, last_scraped_at ASC, id ASC
             LIMIT 1'
        );
        $target = $stmt->fetch();
        if (!$target) {
            echo json_encode(['ok' => true, 'target' => null]);
            exit;
        }
        $upd = $pdo->prepare('UPDATE search_targets SET last_scraped_at = CURRENT_TIMESTAMP WHERE id = :id');
        $upd->execute([':id' => $target['id']]);
        echo json_encode(['ok' => true, 'target' => $target]);
        break;

    case 'push_leads':
        $body = read_json_body();
        $leads = isset($body['leads']) && is_array($body['leads']) ? $body['leads'] : $body;
        if (!is_array($leads)) {
            http_response_code(400);
            echo json_encode(['ok' => false, 'error' => 'Expected JSON array of leads']);
            exit;
        }

        $dupStmt = $pdo->prepare(
            'SELECT id FROM leads
             WHERE (:phone != "" AND phone = :phone)
                OR (:email != "" AND LOWER(email) = LOWER(:email))
                OR (:website != "" AND LOWER(website) = LOWER(:website))
             LIMIT 1'
        );
        $insStmt = $pdo->prepare(
            'INSERT INTO leads (
                company_name, contact_name, phone, email, website,
                city, state, raw_scrape_text, status
            ) VALUES (
                :company_name, :contact_name, :phone, :email, :website,
                :city, :state, :raw_scrape_text, "new"
            )'
        );

        $inserted = 0;
        $skipped = 0;

        $pdo->beginTransaction();
        try {
            foreach ($leads as $item) {
                if (!is_array($item)) {
                    continue;
                }
                $company = trim((string) ($item['company_name'] ?? ''));
                if ($company === '') {
                    continue;
                }
                $phone = trim((string) ($item['phone'] ?? ''));
                $email = trim((string) ($item['email'] ?? ''));
                $website = trim((string) ($item['website'] ?? ''));

                if ($phone !== '' || $email !== '' || $website !== '') {
                    $dupStmt->execute([
                        ':phone' => $phone,
                        ':email' => $email,
                        ':website' => $website,
                    ]);
                    if ($dupStmt->fetchColumn() !== false) {
                        $skipped++;
                        continue;
                    }
                }

                $insStmt->execute([
                    ':company_name' => $company,
                    ':contact_name' => trim((string) ($item['contact_name'] ?? '')),
                    ':phone' => $phone,
                    ':email' => $email,
                    ':website' => $website,
                    ':city' => trim((string) ($item['city'] ?? '')),
                    ':state' => trim((string) ($item['state'] ?? '')),
                    ':raw_scrape_text' => trim((string) ($item['raw_scrape_text'] ?? '')),
                ]);
                $inserted++;
            }
            $pdo->commit();
        } catch (Throwable $e) {
            if ($pdo->inTransaction()) {
                $pdo->rollBack();
            }
            http_response_code(500);
            echo json_encode(['ok' => false, 'error' => $e->getMessage()]);
            exit;
        }

        echo json_encode(['ok' => true, 'inserted' => $inserted, 'skipped' => $skipped]);
        break;

    case 'get_pending_leads':
        $mode = trim((string) ($_GET['mode'] ?? 'qualify'));
        if ($mode === 'outreach') {
            $stmt = $pdo->query(
                'SELECT * FROM leads
                 WHERE status = "qualified"
                   AND email != ""
                   AND LOWER(email) NOT IN (
                       SELECT LOWER(email) FROM leads
                       WHERE status IN ("contacted", "replied", "closed") AND email != ""
                   )
                 ORDER BY id ASC
                 LIMIT 5'
            );
        } else {
            $stmt = $pdo->query(
                'SELECT * FROM leads
                 WHERE status = "new"
                 ORDER BY id ASC
                 LIMIT 5'
            );
        }
        echo json_encode(['ok' => true, 'leads' => $stmt->fetchAll()]);
        break;

    case 'update_lead':
        $body = read_json_body();
        $leadId = (int) ($body['id'] ?? 0);
        if ($leadId <= 0) {
            http_response_code(400);
            echo json_encode(['ok' => false, 'error' => 'Missing lead id']);
            exit;
        }

        $fields = [];
        $params = [':id' => $leadId];
        $allowedCols = ['ai_score', 'buyer_type', 'custom_hook', 'status', 'followup_step', 'next_followup_at', 'raw_scrape_text'];

        foreach ($allowedCols as $col) {
            if (array_key_exists($col, $body)) {
                $fields[] = "{$col} = :{$col}";
                $params[":{$col}"] = $body[$col];
            }
        }

        if ($fields) {
            $sql = 'UPDATE leads SET ' . implode(', ', $fields) . ' WHERE id = :id';
            $pdo->prepare($sql)->execute($params);
        }

        if (!empty($body['message']) && is_array($body['message'])) {
            $msg = $body['message'];
            $msgStmt = $pdo->prepare(
                'INSERT INTO messages (lead_id, channel, direction, content)
                 VALUES (:lead_id, :channel, :direction, :content)'
            );
            $msgStmt->execute([
                ':lead_id' => $leadId,
                ':channel' => (string) ($msg['channel'] ?? 'email'),
                ':direction' => (string) ($msg['direction'] ?? 'outbound'),
                ':content' => (string) ($msg['content'] ?? ''),
            ]);
        }

        echo json_encode(['ok' => true]);
        break;

    case 'log_inbound':
        $body = read_json_body();
        $leadId = (int) ($body['lead_id'] ?? 0);
        $email = trim((string) ($body['email'] ?? ''));
        $phone = trim((string) ($body['phone'] ?? ''));
        $channel = trim((string) ($body['channel'] ?? 'email'));
        $content = trim((string) ($body['content'] ?? ''));

        if ($leadId <= 0) {
            $findStmt = $pdo->prepare(
                'SELECT id FROM leads
                 WHERE (:email != "" AND LOWER(email) = LOWER(:email))
                    OR (:phone != "" AND phone = :phone)
                 LIMIT 1'
            );
            $findStmt->execute([':email' => $email, ':phone' => $phone]);
            $leadId = (int) $findStmt->fetchColumn();
        }

        if ($leadId <= 0 || $content === '') {
            http_response_code(404);
            echo json_encode(['ok' => false, 'error' => 'Lead not found or empty content']);
            exit;
        }

        // Stop-on-reply rule: clear next_followup_at and mark status = replied
        $pdo->prepare(
            'UPDATE leads SET status = "replied", next_followup_at = NULL WHERE id = :id'
        )->execute([':id' => $leadId]);

        $pdo->prepare(
            'INSERT INTO messages (lead_id, channel, direction, content)
             VALUES (:lead_id, :channel, "inbound", :content)'
        )->execute([
            ':lead_id' => $leadId,
            ':channel' => $channel,
            ':content' => $content,
        ]);

        $leadRow = $pdo->prepare('SELECT * FROM leads WHERE id = :id LIMIT 1');
        $leadRow->execute([':id' => $leadId]);
        $lead = $leadRow->fetch();

        $histStmt = $pdo->prepare(
            'SELECT channel, direction, content, created_at FROM messages WHERE lead_id = :id ORDER BY id ASC'
        );
        $histStmt->execute([':id' => $leadId]);

        echo json_encode([
            'ok' => true,
            'lead' => $lead,
            'history' => $histStmt->fetchAll(),
        ]);
        break;

    case 'send_email':
        $body = read_json_body();
        $to = trim((string) ($body['to'] ?? ''));
        $subject = trim((string) ($body['subject'] ?? ''));
        $textBody = (string) ($body['body'] ?? '');
        $htmlBody = (string) ($body['html_body'] ?? '');

        if ($to === '' || !filter_var($to, FILTER_VALIDATE_EMAIL) || $subject === '') {
            http_response_code(400);
            echo json_encode(['ok' => false, 'error' => 'Invalid recipient or subject']);
            exit;
        }

        $boundary = md5((string) microtime(true));
        $headers = "From: Allways Creative <" . SMTP_USER . ">\r\n"
                 . "To: <{$to}>\r\n"
                 . "Subject: {$subject}\r\n"
                 . "Reply-To: " . SMTP_USER . "\r\n"
                 . "MIME-Version: 1.0\r\n";

        if ($htmlBody !== '') {
            $headers .= "Content-Type: multipart/alternative; boundary=\"{$boundary}\"\r\n";
            $message = "--{$boundary}\r\n"
                     . "Content-Type: text/plain; charset=UTF-8\r\n\r\n"
                     . $textBody . "\r\n\r\n"
                     . "--{$boundary}\r\n"
                     . "Content-Type: text/html; charset=UTF-8\r\n\r\n"
                     . $htmlBody . "\r\n\r\n"
                     . "--{$boundary}--";
        } else {
            $headers .= "Content-Type: text/plain; charset=UTF-8\r\n";
            $message = $textBody;
        }

        $rawEmail = $headers . "\r\n" . $message;
        $smtpOk = false;
        $sock = @stream_socket_client('ssl://' . SMTP_HOST . ':' . SMTP_PORT, $errno, $errstr, 12);
        if ($sock) {
            $read = static function () use ($sock): string {
                $out = '';
                while ($line = fgets($sock, 515)) {
                    $out .= $line;
                    if (substr($line, 3, 1) === ' ') {
                        break;
                    }
                }
                return $out;
            };
            $cmd = static function (string $c) use ($sock, $read): string {
                fwrite($sock, $c . "\r\n");
                return $read();
            };
            $read(); // greeting
            $cmd('EHLO ' . ($_SERVER['HTTP_HOST'] ?? 'localhost'));
            $cmd('AUTH LOGIN');
            $cmd(base64_encode(SMTP_USER));
            $authRes = $cmd(base64_encode(SMTP_PASS));
            if (strpos($authRes, '235') === 0) {
                $cmd('MAIL FROM:<' . SMTP_USER . '>');
                $cmd('RCPT TO:<' . $to . '>');
                $cmd('DATA');
                fwrite($sock, str_replace("\n.", "\n..", $rawEmail) . "\r\n.\r\n");
                $dataRes = $read();
                $smtpOk = strpos($dataRes, '250') === 0;
            }
            $cmd('QUIT');
            fclose($sock);
        }

        echo json_encode(['ok' => $smtpOk]);
        break;

    case 'get_stats':
        $statsRow = $pdo->query(
            'SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status IN ("qualified", "contacted", "replied", "closed") THEN 1 ELSE 0 END) AS qualified,
                SUM(CASE WHEN status IN ("contacted", "replied", "closed") THEN 1 ELSE 0 END) AS sent,
                SUM(CASE WHEN status IN ("replied", "closed") THEN 1 ELSE 0 END) AS replied
             FROM leads'
        )->fetch();
        echo json_encode([
            'ok' => true,
            'total' => (int) ($statsRow['total'] ?? 0),
            'qualified' => (int) ($statsRow['qualified'] ?? 0),
            'sent' => (int) ($statsRow['sent'] ?? 0),
            'replied' => (int) ($statsRow['replied'] ?? 0),
        ]);
        break;

    case 'search_web':
        $body = read_json_body();
        $query = trim((string) ($_GET['q'] ?? $body['q'] ?? ''));
        if ($query === '') {
            http_response_code(400);
            echo json_encode(['ok' => false, 'error' => 'Missing q']);
            exit;
        }
        $ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
        $httpFetch = static function (string $url, ?array $postFields = null) use ($ua): array {
            if (function_exists('curl_init')) {
                $ch = curl_init($url);
                curl_setopt_array($ch, [
                    CURLOPT_RETURNTRANSFER => true,
                    CURLOPT_FOLLOWLOCATION => true,
                    CURLOPT_TIMEOUT => 12,
                    CURLOPT_HTTPHEADER => ['Accept-Language: en-IN,en;q=0.9'],
                    CURLOPT_USERAGENT => $ua,
                ]);
                if ($postFields !== null) {
                    curl_setopt($ch, CURLOPT_POST, true);
                    curl_setopt($ch, CURLOPT_POSTFIELDS, http_build_query($postFields));
                }
                $html = (string) curl_exec($ch);
                $code = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
                curl_close($ch);
                return ['status' => $code, 'html' => substr($html, 0, 524288)];
            }
            $opts = [
                'http' => [
                    'method' => $postFields !== null ? 'POST' : 'GET',
                    'header' => "User-Agent: {$ua}\r\nAccept-Language: en-IN,en;q=0.9\r\n"
                              . ($postFields !== null ? "Content-Type: application/x-www-form-urlencoded\r\n" : ''),
                    'content' => $postFields !== null ? http_build_query($postFields) : '',
                    'timeout' => 12,
                    'ignore_errors' => true,
                ],
            ];
            $html = (string) @file_get_contents($url, false, stream_context_create($opts));
            return ['status' => $html !== '' ? 200 : 0, 'html' => substr($html, 0, 524288)];
        };

        $res = $httpFetch('https://lite.duckduckgo.com/lite/', ['q' => $query, 'kl' => 'in-en']);
        $engine = 'ddg_lite';
        if ($res['status'] !== 200 || strpos($res['html'], 'result-link') === false) {
            $braveUrl = 'https://search.brave.com/search?q=' . rawurlencode($query);
            $res = $httpFetch($braveUrl);
            $engine = 'brave';
        }
        echo json_encode([
            'ok' => $res['status'] === 200,
            'engine' => $engine,
            'status' => $res['status'],
            'html' => $res['html'],
        ], JSON_INVALID_UTF8_IGNORE);
        break;

    case 'send_email':
        $data = readJsonBody();
        $to = trim((string) ($data['to'] ?? ''));
        $subject = trim((string) ($data['subject'] ?? ''));
        $body = (string) ($data['body'] ?? '');
        $htmlBody = (string) ($data['html_body'] ?? '');
        if ($to === '' || $subject === '' || ($body === '' && $htmlBody === '')) {
            http_response_code(400);
            echo json_encode(['ok' => false, 'error' => 'to, subject, and body/html_body are required']);
            break;
        }
        $smtpHost = defined('SMTP_HOST') ? (string) SMTP_HOST : '';
        $smtpPort = defined('SMTP_PORT') ? (int) SMTP_PORT : 465;
        $smtpUser = defined('SMTP_USER') ? (string) SMTP_USER : '';
        $smtpPass = defined('SMTP_PASS') ? (string) SMTP_PASS : '';
        if ($smtpHost === '' || $smtpUser === '' || $smtpPass === '') {
            http_response_code(500);
            echo json_encode(['ok' => false, 'error' => 'SMTP credentials not configured in config.php']);
            break;
        }
        $proto = $smtpPort === 465 ? 'ssl://' : '';
        $sock = @stream_socket_client("{$proto}{$smtpHost}:{$smtpPort}", $errno, $errstr, 15);
        if (!$sock) {
            http_response_code(500);
            echo json_encode(['ok' => false, 'error' => "SMTP connect failed: {$errstr} ({$errno})"]);
            break;
        }
        $readResp = static function () use ($sock): string {
            $resp = '';
            while (($line = fgets($sock, 515)) !== false) {
                $resp .= $line;
                if (isset($line[3]) && $line[3] === ' ') {
                    break;
                }
            }
            return $resp;
        };
        $sendCmd = static function (string $cmd) use ($sock, $readResp): string {
            fwrite($sock, $cmd . "\r\n");
            return $readResp();
        };
        $readResp();
        $sendCmd('EHLO ' . ($_SERVER['HTTP_HOST'] ?? 'localhost'));
        if ($smtpPort === 587) {
            $sendCmd('STARTTLS');
            stream_socket_enable_crypto($sock, true, STREAM_CRYPTO_METHOD_TLS_CLIENT);
            $sendCmd('EHLO ' . ($_SERVER['HTTP_HOST'] ?? 'localhost'));
        }
        $sendCmd('AUTH LOGIN');
        $sendCmd(base64_encode($smtpUser));
        $authResp = $sendCmd(base64_encode($smtpPass));
        if (strpos($authResp, '235') !== 0) {
            fclose($sock);
            http_response_code(500);
            echo json_encode(['ok' => false, 'error' => 'SMTP auth failed: ' . trim($authResp)]);
            break;
        }
        $sendCmd("MAIL FROM:<{$smtpUser}>");
        $sendCmd("RCPT TO:<{$to}>");
        $sendCmd('DATA');
        $boundary = 'bnd_' . bin2hex(random_bytes(8));
        $headers = "From: {$smtpUser}\r\nTo: {$to}\r\nSubject: =?UTF-8?B?" . base64_encode($subject) . "?=\r\nMIME-Version: 1.0\r\n";
        if ($htmlBody !== '') {
            $headers .= "Content-Type: multipart/alternative; boundary=\"{$boundary}\"\r\n\r\n";
            $payload = "--{$boundary}\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n{$body}\r\n"
                     . "--{$boundary}\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n{$htmlBody}\r\n"
                     . "--{$boundary}--";
        } else {
            $headers .= "Content-Type: text/plain; charset=UTF-8\r\n\r\n";
            $payload = $body;
        }
        $dataResp = $sendCmd($headers . str_replace("\n.", "\n..", $payload) . "\r\n.");
        $sendCmd('QUIT');
        fclose($sock);
        echo json_encode(['ok' => strpos($dataResp, '250') === 0, 'smtp_response' => trim($dataResp)]);
        break;

    default:
        http_response_code(400);
        echo json_encode(['ok' => false, 'error' => 'Unknown action']);
        break;
}
