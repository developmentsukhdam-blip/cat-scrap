<?php
/**
 * Password-protected Admin Dashboard for /hostinger.
 * Manage search_targets, view qualified leads, and inspect conversation threads.
 */

declare(strict_types=1);

session_start();
require_once __DIR__ . '/db.php';

$loginError = '';

if (isset($_GET['logout'])) {
    $_SESSION = [];
    session_destroy();
    header('Location: index.php');
    exit;
}

if ($_SERVER['REQUEST_METHOD'] === 'POST' && isset($_POST['admin_password'])) {
    if (hash_equals(ADMIN_PASSWORD, (string) $_POST['admin_password'])) {
        $_SESSION['authed'] = true;
        header('Location: index.php');
        exit;
    }
    $loginError = 'Invalid password.';
}

$isAuthed = !empty($_SESSION['authed']);
$pdo = get_db();

if ($isAuthed && $_SERVER['REQUEST_METHOD'] === 'POST' && ($_POST['action'] ?? '') === 'reset_db') {
    $pdo->exec('DELETE FROM messages; DELETE FROM leads; DELETE FROM search_targets;');
    $pdo->exec('DELETE FROM sqlite_sequence WHERE name IN ("messages", "leads", "search_targets");');
    header('Location: index.php');
    exit;
}

if ($isAuthed && $_SERVER['REQUEST_METHOD'] === 'POST' && ($_POST['action'] ?? '') === 'add_target') {
    $city = trim((string) ($_POST['city'] ?? ''));
    $state = trim((string) ($_POST['state'] ?? ''));
    $keyword = trim((string) ($_POST['keyword'] ?? ''));
    if ($city !== '' && $keyword !== '') {
        $pdo->prepare('INSERT INTO search_targets (city, state, keyword) VALUES (?, ?, ?)')
            ->execute([$city, $state, $keyword]);
    }
    header('Location: index.php');
    exit;
}

if ($isAuthed) {
    $statusFilter = trim((string) ($_GET['status'] ?? 'actioned'));
    $viewLeadId = (int) ($_GET['lead_id'] ?? 0);

    $targets = $pdo->query('SELECT * FROM search_targets ORDER BY id DESC LIMIT 50')->fetchAll();

    if ($statusFilter === 'actioned') {
        $leads = $pdo->query('SELECT * FROM leads WHERE status IN ("replied", "closed") ORDER BY id DESC LIMIT 100')->fetchAll();
    } elseif ($statusFilter !== '' && $statusFilter !== 'all') {
        $stmt = $pdo->prepare('SELECT * FROM leads WHERE status = ? ORDER BY id DESC LIMIT 100');
        $stmt->execute([$statusFilter]);
        $leads = $stmt->fetchAll();
    } else {
        $leads = $pdo->query('SELECT * FROM leads ORDER BY id DESC LIMIT 100')->fetchAll();
    }

    $threadLead = null;
    $threadMessages = [];
    if ($viewLeadId > 0) {
        $lStmt = $pdo->prepare('SELECT * FROM leads WHERE id = ? LIMIT 1');
        $lStmt->execute([$viewLeadId]);
        $threadLead = $lStmt->fetch();
        if ($threadLead) {
            $mStmt = $pdo->prepare('SELECT * FROM messages WHERE lead_id = ? ORDER BY id ASC');
            $mStmt->execute([$viewLeadId]);
            $threadMessages = $mStmt->fetchAll();
        }
    }
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Outbound AI Sales Agent — Hostinger</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen antialiased">
<?php if (!$isAuthed): ?>
  <div class="min-h-screen flex items-center justify-center px-4">
    <form method="POST" class="w-full max-w-sm bg-slate-900 border border-slate-800 rounded-2xl p-6 space-y-4">
      <h1 class="text-xl font-bold text-white">AI Sales Agent Login</h1>
      <?php if ($loginError !== ''): ?>
        <div class="text-xs text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded px-3 py-2">
          <?= htmlspecialchars($loginError, ENT_QUOTES, 'UTF-8') ?>
        </div>
      <?php endif; ?>
      <input type="password" name="admin_password" placeholder="Admin Password" required autofocus
        class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-white" />
      <button type="submit" class="w-full py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-sm font-semibold text-white">
        Sign In
      </button>
    </form>
  </div>
<?php else: ?>
  <div class="max-w-7xl mx-auto px-4 py-6 space-y-6">
    <header class="flex items-center justify-between border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-xl font-bold text-white">Outbound AI Sales Agent</h1>
        <p class="text-xs text-slate-400">Hostinger SQLite Storage &amp; Conversation Viewer</p>
      </div>
      <div class="flex items-center gap-2">
        <form method="POST" onsubmit="return confirm('Delete all leads, messages, and targets?');">
          <input type="hidden" name="action" value="reset_db" />
          <button type="submit" class="px-3 py-1.5 rounded-lg bg-rose-700 hover:bg-rose-600 text-xs text-white">Reset Data</button>
        </form>
        <a href="?logout=1" class="px-3 py-1.5 rounded-lg bg-slate-800 text-xs text-slate-300 hover:bg-slate-700">Logout</a>
      </div>
    </header>

    <!-- Add Search Target -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-3">
      <h2 class="text-sm font-semibold text-white">Add Indian City &amp; Keyword Target</h2>
      <form method="POST" class="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <input type="hidden" name="action" value="add_target" />
        <input type="text" name="city" placeholder="City (e.g. Surat)" required
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white" />
        <input type="text" name="state" placeholder="State (e.g. Gujarat)"
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white" />
        <input type="text" name="keyword" placeholder="Keyword (e.g. surgical distributor)" required
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white" />
        <button type="submit" class="rounded-lg bg-emerald-600 hover:bg-emerald-500 px-3 py-1.5 text-sm font-medium text-white">
          Add Target
        </button>
      </form>
      <div class="flex flex-wrap gap-2 pt-1">
        <?php foreach ($targets as $t): ?>
          <span class="px-2.5 py-1 rounded-full text-xs bg-slate-800 text-slate-300 border border-slate-700">
            <?= htmlspecialchars($t['city'] . ' — ' . $t['keyword'], ENT_QUOTES, 'UTF-8') ?>
            <span class="text-slate-500">(<?= $t['last_scraped_at'] ? 'scraped' : 'pending' ?>)</span>
          </span>
        <?php endforeach; ?>
      </div>
    </section>

    <?php if ($threadLead): ?>
    <!-- Conversation Thread -->
    <section class="bg-slate-900 border border-sky-700/60 rounded-xl p-4 space-y-3">
      <div class="flex items-center justify-between">
        <div>
          <h2 class="text-base font-semibold text-white">
            Conversation: <?= htmlspecialchars($threadLead['company_name'], ENT_QUOTES, 'UTF-8') ?>
          </h2>
          <p class="text-xs text-slate-400">
            <?= htmlspecialchars($threadLead['city'] . ' • ' . $threadLead['email'] . ' • ' . $threadLead['phone'], ENT_QUOTES, 'UTF-8') ?>
          </p>
        </div>
        <a href="index.php" class="text-xs text-slate-400 hover:text-white">Close</a>
      </div>
      <div class="space-y-2 max-h-80 overflow-y-auto">
        <?php if (empty($threadMessages)): ?>
          <p class="text-xs text-slate-500">No messages yet.</p>
        <?php else: ?>
          <?php foreach ($threadMessages as $m): ?>
            <div class="p-3 rounded-lg text-xs <?= $m['direction'] === 'inbound' ? 'bg-emerald-950/60 border border-emerald-800/60' : 'bg-slate-800' ?>">
              <div class="text-[10px] text-slate-400 mb-1">
                <?= strtoupper(htmlspecialchars($m['direction'], ENT_QUOTES, 'UTF-8')) ?> via <?= htmlspecialchars($m['channel'], ENT_QUOTES, 'UTF-8') ?> • <?= htmlspecialchars($m['created_at'], ENT_QUOTES, 'UTF-8') ?>
              </div>
              <div class="whitespace-pre-wrap text-slate-200"><?= htmlspecialchars($m['content'], ENT_QUOTES, 'UTF-8') ?></div>
            </div>
          <?php endforeach; ?>
        <?php endif; ?>
      </div>
    </section>
    <?php endif; ?>

    <!-- Leads Table -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-base font-semibold text-white">Leads (<?= count($leads) ?>)</h2>
        <div class="flex flex-wrap gap-1.5 text-xs">
          <?php foreach (['actioned' => 'Replied / Actioned', 'all' => 'All', 'new' => 'New', 'qualified' => 'Qualified', 'contacted' => 'Contacted', 'replied' => 'Replied', 'closed' => 'Closed', 'disqualified' => 'Disqualified'] as $stKey => $stLabel): ?>
            <a href="?status=<?= urlencode($stKey) ?>"
               class="px-2.5 py-1 rounded-lg <?= $statusFilter === $stKey ? 'bg-sky-600 text-white' : 'bg-slate-800 text-slate-300' ?>">
              <?= htmlspecialchars($stLabel, ENT_QUOTES, 'UTF-8') ?>
            </a>
          <?php endforeach; ?>
        </div>
      </div>

      <div class="overflow-x-auto">
        <table class="w-full text-left border-collapse text-xs">
          <thead>
            <tr class="border-b border-slate-800 text-slate-400">
              <th class="py-2 pr-3">Company</th>
              <th class="py-2 pr-3">City</th>
              <th class="py-2 pr-3">Contact</th>
              <th class="py-2 pr-3">AI Score / Type</th>
              <th class="py-2 pr-3">Status / Step</th>
              <th class="py-2">Actions</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-800/70">
            <?php foreach ($leads as $row): ?>
              <?php
                $digits = preg_replace('/\D+/', '', (string) ($row['phone'] ?? ''));
                $waNumber = strlen($digits) >= 10 ? '91' . substr($digits, -10) : '';
              ?>
              <tr class="hover:bg-slate-800/40">
                <td class="py-2 pr-3">
                  <div class="font-medium text-white"><?= htmlspecialchars($row['company_name'], ENT_QUOTES, 'UTF-8') ?></div>
                  <div class="text-[11px] text-slate-400 truncate max-w-xs"><?= htmlspecialchars($row['custom_hook'] ?: $row['website'], ENT_QUOTES, 'UTF-8') ?></div>
                </td>
                <td class="py-2 pr-3 text-slate-300"><?= htmlspecialchars($row['city'], ENT_QUOTES, 'UTF-8') ?></td>
                <td class="py-2 pr-3">
                  <div class="font-mono text-slate-300"><?= htmlspecialchars($row['phone'] ?: '—', ENT_QUOTES, 'UTF-8') ?></div>
                  <div class="text-sky-300"><?= htmlspecialchars($row['email'] ?: '—', ENT_QUOTES, 'UTF-8') ?></div>
                </td>
                <td class="py-2 pr-3">
                  <span class="font-semibold text-emerald-400"><?= $row['ai_score'] !== null ? (int)$row['ai_score'] . '/10' : '—' ?></span>
                  <span class="text-slate-400"><?= htmlspecialchars((string)($row['buyer_type'] ?? ''), ENT_QUOTES, 'UTF-8') ?></span>
                </td>
                <td class="py-2 pr-3">
                  <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-200"><?= htmlspecialchars($row['status'], ENT_QUOTES, 'UTF-8') ?></span>
                  <span class="text-slate-500 ml-1">step <?= (int)$row['followup_step'] ?></span>
                </td>
                <td class="py-2">
                  <div class="flex items-center gap-2">
                    <a href="?lead_id=<?= (int)$row['id'] ?>" class="text-sky-400 hover:underline">Thread</a>
                    <?php if ($waNumber !== ''): ?>
                      <a href="https://wa.me/<?= htmlspecialchars($waNumber, ENT_QUOTES, 'UTF-8') ?>" target="_blank" rel="noopener"
                         class="px-2 py-0.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-[11px] font-medium">
                        Quick Chat
                      </a>
                    <?php endif; ?>
                  </div>
                </td>
              </tr>
            <?php endforeach; ?>
          </tbody>
        </table>
      </div>
    </section>
  </div>
<?php endif; ?>
</body>
</html>
