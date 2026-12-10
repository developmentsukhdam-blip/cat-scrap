<?php
/**
 * Password-protected B2B Lead Viewer Dashboard (Hostinger Shared Hosting).
 */

declare(strict_types=1);

session_start();

require_once __DIR__ . '/db.php';

$allowedStatuses = ['New', 'Contacted', 'Interested', 'Rejected'];
$loginError = '';

// Handle Logout
if (isset($_GET['logout'])) {
    $_SESSION = [];
    session_destroy();
    header('Location: index.php');
    exit;
}

// Handle Login
if ($_SERVER['REQUEST_METHOD'] === 'POST' && isset($_POST['password'])) {
    $pw = (string) $_POST['password'];
    if (hash_equals(ADMIN_PASSWORD, $pw)) {
        $_SESSION['authenticated'] = true;
        header('Location: index.php');
        exit;
    }
    $loginError = 'Invalid password.';
}

// Handle Inline Status Update (AJAX)
if ($_SERVER['REQUEST_METHOD'] === 'POST' && ($_POST['action'] ?? '') === 'update_status') {
    header('Content-Type: application/json; charset=utf-8');
    if (empty($_SESSION['authenticated'])) {
        http_response_code(401);
        echo json_encode(['ok' => false, 'error' => 'Unauthorized']);
        exit;
    }

    $id = (int) ($_POST['id'] ?? 0);
    $newStatus = (string) ($_POST['status'] ?? '');
    if ($id <= 0 || !in_array($newStatus, $allowedStatuses, true)) {
        http_response_code(400);
        echo json_encode(['ok' => false, 'error' => 'Invalid input']);
        exit;
    }

    $pdo = get_db();
    $stmt = $pdo->prepare('UPDATE leads SET status = :status, updated_at = CURRENT_TIMESTAMP WHERE id = :id');
    $stmt->execute([':status' => $newStatus, ':id' => $id]);
    echo json_encode(['ok' => true]);
    exit;
}

$isAuthed = !empty($_SESSION['authenticated']);

if ($isAuthed) {
    $pdo = get_db();

    // Aggregate stats
    $stats = $pdo->query(
        'SELECT
            COUNT(*) AS total_leads,
            COALESCE(SUM(CASE WHEN is_distributor_match = 1 THEN 1 ELSE 0 END), 0) AS qualified_leads,
            COALESCE(SUM(CASE WHEN email IS NOT NULL AND email != "" THEN 1 ELSE 0 END), 0) AS with_email
         FROM leads'
    )->fetch();

    $cityBreakdown = $pdo->query(
        'SELECT city, COUNT(*) AS cnt
         FROM leads
         WHERE city IS NOT NULL AND city != ""
         GROUP BY city
         ORDER BY cnt DESC, city ASC'
    )->fetchAll();

    // Filters
    $search = trim((string) ($_GET['search'] ?? ''));
    $city = trim((string) ($_GET['city'] ?? ''));
    $match = trim((string) ($_GET['match'] ?? '1'));
    $statusFilter = trim((string) ($_GET['status'] ?? ''));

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
    if ($statusFilter !== '' && in_array($statusFilter, $allowedStatuses, true)) {
        $where[] = 'status = :status';
        $params[':status'] = $statusFilter;
    }
    if ($search !== '') {
        $where[] = '(business_name LIKE :q OR email LIKE :q OR phone LIKE :q OR address LIKE :q OR category LIKE :q)';
        $params[':q'] = '%' . $search . '%';
    }

    $whereSql = $where ? ('WHERE ' . implode(' AND ', $where)) : '';
    $stmt = $pdo->prepare("SELECT * FROM leads {$whereSql} ORDER BY id DESC LIMIT 300");
    $stmt->execute($params);
    $leads = $stmt->fetchAll();

    $exportQuery = http_build_query([
        'search' => $search,
        'city' => $city,
        'match' => $match,
        'status' => $statusFilter,
    ]);
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>B2B Lead Vault — Hostinger</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen antialiased">
<?php if (!$isAuthed): ?>
  <div class="min-h-screen flex items-center justify-center px-4">
    <form method="POST" class="w-full max-w-sm bg-slate-900 border border-slate-800 rounded-2xl p-6 space-y-4 shadow-xl">
      <h1 class="text-xl font-bold text-white">Lead Vault Login</h1>
      <p class="text-xs text-slate-400">Enter your Hostinger receiver admin password.</p>
      <?php if ($loginError !== ''): ?>
        <div class="text-xs text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded-lg px-3 py-2">
          <?= htmlspecialchars($loginError, ENT_QUOTES, 'UTF-8') ?>
        </div>
      <?php endif; ?>
      <input type="password" name="password" placeholder="Admin Password" required autofocus
        class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-white focus:outline-none focus:border-sky-500" />
      <button type="submit"
        class="w-full py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-sm font-semibold text-white transition">
        Sign In
      </button>
    </form>
  </div>
<?php else: ?>
  <div class="max-w-7xl mx-auto px-4 py-6 space-y-6">
    <header class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-xl sm:text-2xl font-bold text-white">MedEquip B2B Lead Vault</h1>
        <p class="text-xs sm:text-sm text-slate-400">Permanent SQLite Storage on Hostinger</p>
      </div>
      <div class="flex items-center gap-2">
        <a href="export.php?<?= htmlspecialchars($exportQuery, ENT_QUOTES, 'UTF-8') ?>"
          class="px-3 py-2 text-xs sm:text-sm font-medium rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white transition">
          Export CSV
        </a>
        <a href="?logout=1"
          class="px-3 py-2 text-xs sm:text-sm font-medium rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition">
          Logout
        </a>
      </div>
    </header>

    <!-- Summary Cards -->
    <section class="grid grid-cols-1 sm:grid-cols-3 gap-4">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Total Stored Leads</span>
        <p class="text-2xl font-bold text-white mt-1"><?= (int) $stats['total_leads'] ?></p>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Qualified B2B Distributors</span>
        <p class="text-2xl font-bold text-emerald-400 mt-1"><?= (int) $stats['qualified_leads'] ?></p>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Leads With Email</span>
        <p class="text-2xl font-bold text-sky-400 mt-1"><?= (int) $stats['with_email'] ?></p>
      </div>
    </section>

    <!-- City Breakdown -->
    <?php if (!empty($cityBreakdown)): ?>
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4">
      <h2 class="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">City Breakdown</h2>
      <div class="flex flex-wrap gap-2">
        <?php foreach ($cityBreakdown as $cb): ?>
          <a href="?city=<?= urlencode((string) $cb['city']) ?>&match=<?= urlencode($match) ?>"
            class="px-2.5 py-1 rounded-full text-xs bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700">
            <?= htmlspecialchars((string) $cb['city'], ENT_QUOTES, 'UTF-8') ?>:
            <span class="font-semibold text-sky-400"><?= (int) $cb['cnt'] ?></span>
          </a>
        <?php endforeach; ?>
      </div>
    </section>
    <?php endif; ?>

    <!-- Filters -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-4">
      <form method="GET" class="flex flex-wrap items-center gap-2">
        <input type="text" name="search" value="<?= htmlspecialchars($search, ENT_QUOTES, 'UTF-8') ?>"
          placeholder="Search name, email, phone..."
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white w-full sm:w-56 focus:outline-none focus:border-sky-500" />
        <select name="city"
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white">
          <option value="">All Cities</option>
          <?php foreach ($cityBreakdown as $cb): ?>
            <?php $cName = (string) $cb['city']; ?>
            <option value="<?= htmlspecialchars($cName, ENT_QUOTES, 'UTF-8') ?>" <?= strcasecmp($city, $cName) === 0 ? 'selected' : '' ?>>
              <?= htmlspecialchars($cName, ENT_QUOTES, 'UTF-8') ?>
            </option>
          <?php endforeach; ?>
        </select>
        <select name="match"
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white">
          <option value="1" <?= $match === '1' ? 'selected' : '' ?>>Distributors Only</option>
          <option value="" <?= $match === '' ? 'selected' : '' ?>>All Leads</option>
          <option value="0" <?= $match === '0' ? 'selected' : '' ?>>Non-Distributors</option>
        </select>
        <select name="status"
          class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-white">
          <option value="">All Statuses</option>
          <?php foreach ($allowedStatuses as $st): ?>
            <option value="<?= $st ?>" <?= $statusFilter === $st ? 'selected' : '' ?>><?= $st ?></option>
          <?php endforeach; ?>
        </select>
        <button type="submit"
          class="px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-sm font-medium text-white">
          Filter
        </button>
        <a href="index.php" class="px-3 py-1.5 rounded-lg bg-slate-800 text-xs text-slate-300 hover:bg-slate-700">
          Reset
        </a>
      </form>

      <!-- Leads Table -->
      <div class="overflow-x-auto">
        <table class="w-full text-left border-collapse text-xs sm:text-sm">
          <thead>
            <tr class="border-b border-slate-800 text-slate-400">
              <th class="py-2 pr-3 font-medium">Business</th>
              <th class="py-2 pr-3 font-medium">City</th>
              <th class="py-2 pr-3 font-medium">Phone</th>
              <th class="py-2 pr-3 font-medium">Email</th>
              <th class="py-2 pr-3 font-medium">Website</th>
              <th class="py-2 pr-3 font-medium">Match</th>
              <th class="py-2 font-medium">Status</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-800/70">
            <?php if (empty($leads)): ?>
              <tr>
                <td colspan="7" class="py-6 text-center text-slate-500">No leads found.</td>
              </tr>
            <?php else: ?>
              <?php foreach ($leads as $row): ?>
                <tr class="hover:bg-slate-800/40">
                  <td class="py-2.5 pr-3">
                    <div class="font-medium text-white"><?= htmlspecialchars((string) $row['business_name'], ENT_QUOTES, 'UTF-8') ?></div>
                    <?php if (!empty($row['category'])): ?>
                      <div class="text-[11px] text-slate-400 truncate max-w-xs"><?= htmlspecialchars((string) $row['category'], ENT_QUOTES, 'UTF-8') ?></div>
                    <?php endif; ?>
                    <?php if (!empty($row['address'])): ?>
                      <div class="text-[11px] text-slate-500 truncate max-w-xs" title="<?= htmlspecialchars((string) $row['address'], ENT_QUOTES, 'UTF-8') ?>">
                        <?= htmlspecialchars((string) $row['address'], ENT_QUOTES, 'UTF-8') ?>
                      </div>
                    <?php endif; ?>
                  </td>
                  <td class="py-2.5 pr-3 text-slate-300"><?= htmlspecialchars((string) ($row['city'] ?? ''), ENT_QUOTES, 'UTF-8') ?></td>
                  <td class="py-2.5 pr-3 font-mono text-xs text-slate-300">
                    <div><?= htmlspecialchars((string) ($row['phone'] ?: '—'), ENT_QUOTES, 'UTF-8') ?></div>
                    <?php if (!empty($row['gst_number'])): ?>
                      <div class="text-[10px] text-amber-300 mt-0.5">GST: <?= htmlspecialchars((string) $row['gst_number'], ENT_QUOTES, 'UTF-8') ?></div>
                    <?php endif; ?>
                  </td>
                  <td class="py-2.5 pr-3 text-xs text-sky-300"><?= htmlspecialchars((string) ($row['email'] ?: '—'), ENT_QUOTES, 'UTF-8') ?></td>
                  <td class="py-2.5 pr-3">
                    <?php if (!empty($row['website'])): ?>
                      <a href="<?= htmlspecialchars((string) $row['website'], ENT_QUOTES, 'UTF-8') ?>" target="_blank" rel="noopener"
                         class="text-sky-400 hover:underline">Visit</a>
                    <?php else: ?>
                      <span class="text-slate-600">—</span>
                    <?php endif; ?>
                  </td>
                  <td class="py-2.5 pr-3">
                    <?php if ((int) $row['is_distributor_match'] === 1): ?>
                      <span class="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-300 text-[11px]">B2B</span>
                    <?php else: ?>
                      <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-400 text-[11px]">Skip</span>
                    <?php endif; ?>
                  </td>
                  <td class="py-2.5">
                    <select data-lead-id="<?= (int) $row['id'] ?>"
                            onchange="updateLeadStatus(this)"
                            class="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-100">
                      <?php foreach ($allowedStatuses as $st): ?>
                        <option value="<?= $st ?>" <?= $row['status'] === $st ? 'selected' : '' ?>><?= $st ?></option>
                      <?php endforeach; ?>
                    </select>
                  </td>
                </tr>
              <?php endforeach; ?>
            <?php endif; ?>
          </tbody>
        </table>
      </div>
    </section>
  </div>

  <script>
    async function updateLeadStatus(selectEl) {
      const id = selectEl.getAttribute('data-lead-id');
      const status = selectEl.value;
      selectEl.disabled = true;
      try {
        const body = new URLSearchParams({ action: 'update_status', id, status });
        const res = await fetch('index.php', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: body.toString(),
        });
        if (!res.ok) alert('Failed to update status');
      } catch (err) {
        alert('Network error updating status');
      } finally {
        selectEl.disabled = false;
      }
    }
  </script>
<?php endif; ?>
</body>
</html>
