<?php
declare(strict_types=1);

$quoteSent = false;
$quoteError = '';

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $name = trim((string) ($_POST['name'] ?? ''));
    $company = trim((string) ($_POST['company'] ?? ''));
    $phone = trim((string) ($_POST['phone'] ?? ''));
    $email = trim((string) ($_POST['email'] ?? ''));
    $qty = trim((string) ($_POST['qty'] ?? ''));
    $city = trim((string) ($_POST['city'] ?? ''));
    $notes = trim((string) ($_POST['notes'] ?? ''));

    if ($name === '' || $phone === '' || $qty === '') {
        $quoteError = 'Please fill in your Name, Phone/WhatsApp, and Quantity.';
    } else {
        $dbSaved = false;
        try {
            require_once __DIR__ . '/../db.php';
            $pdo = get_db();
            $findStmt = $pdo->prepare(
                'SELECT id FROM leads
                 WHERE (:phone != "" AND phone = :phone)
                    OR (:email != "" AND LOWER(email) = LOWER(:email))
                 LIMIT 1'
            );
            $findStmt->execute([':phone' => $phone, ':email' => $email]);
            $leadId = (int) $findStmt->fetchColumn();

            if ($leadId > 0) {
                $pdo->prepare(
                    'UPDATE leads
                     SET status = "replied",
                         next_followup_at = NULL,
                         contact_name = CASE WHEN contact_name = "" THEN :contact_name ELSE contact_name END,
                         phone = CASE WHEN phone = "" THEN :phone ELSE phone END,
                         email = CASE WHEN email = "" THEN :email ELSE email END
                     WHERE id = :id'
                )->execute([
                    ':contact_name' => $name,
                    ':phone' => $phone,
                    ':email' => $email,
                    ':id' => $leadId,
                ]);
            } else {
                $pdo->prepare(
                    'INSERT INTO leads (
                        company_name, contact_name, phone, email, city,
                        ai_score, buyer_type, custom_hook, status
                    ) VALUES (
                        :company_name, :contact_name, :phone, :email, :city,
                        10, "inbound", :custom_hook, "replied"
                    )'
                )->execute([
                    ':company_name' => $company !== '' ? $company : $name,
                    ':contact_name' => $name,
                    ':phone' => $phone,
                    ':email' => $email,
                    ':city' => $city,
                    ':custom_hook' => "Inbound quote request: {$qty} pcs",
                ]);
                $leadId = (int) $pdo->lastInsertId();
            }

            if ($leadId > 0) {
                $msgText = "Inbound Quote Request ({$qty} pcs)\n"
                         . "Name: {$name}\n"
                         . "Company: {$company}\n"
                         . "Phone: {$phone}\n"
                         . "Email: {$email}\n"
                         . "Delivery: {$city}\n"
                         . "Notes: {$notes}";
                $pdo->prepare(
                    'INSERT INTO messages (lead_id, channel, direction, content)
                     VALUES (:lead_id, "webform", "inbound", :content)'
                )->execute([
                    ':lead_id' => $leadId,
                    ':content' => $msgText,
                ]);
                $dbSaved = true;
            }
        } catch (Throwable $e) {
            // Do not block email notification if SQLite logging fails
        }

        $to = 'merichair.com@gmail.com';
        $subject = "New B2B Quotation Request: {$qty} pcs - Height Adjustable Table ({$name})";
        $body = "New Quotation Request from Allways Creative Product Page\n\n"
              . "Name: {$name}\n"
              . "Company: {$company}\n"
              . "Phone / WhatsApp: {$phone}\n"
              . "Email: {$email}\n"
              . "Quantity: {$qty} pcs\n"
              . "Delivery Address: {$city}\n"
              . "Notes: {$notes}\n";

        $headers = "From: Allways Creative <allways@fonestand.com>\r\n";
        if ($email !== '' && filter_var($email, FILTER_VALIDATE_EMAIL)) {
            $headers .= "Reply-To: {$email}\r\n";
        }
        $headers .= "Content-Type: text/plain; charset=UTF-8\r\n";

        if (@mail($to, $subject, $body, $headers) || $dbSaved) {
            $quoteSent = true;
        } else {
            $quoteError = 'Could not send email automatically. Please email merichair.com@gmail.com directly.';
        }
    }
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Height Adjustable Table — Allways Creative</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-50 text-slate-900 antialiased">
  <header class="bg-white border-b border-slate-200 sticky top-0 z-20">
    <div class="max-w-6xl mx-auto px-4 py-3.5 flex items-center justify-between">
      <span class="font-bold text-lg text-slate-900">Allways Creative</span>
      <a href="#quote-form" class="px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 text-white text-xs sm:text-sm font-semibold transition">
        Request Quotation
      </a>
    </div>
  </header>

  <main class="max-w-6xl mx-auto px-4 py-10 space-y-12">
    <section class="grid grid-cols-1 lg:grid-cols-2 gap-10 items-start">
      <!-- Image Gallery -->
      <div class="space-y-3">
        <div class="bg-white border border-slate-200 rounded-2xl overflow-hidden shadow-sm">
          <img id="mainImg" src="images/table-1.jpg" alt="Height Adjustable Table" class="w-full h-80 sm:h-96 object-cover" />
        </div>
        <div class="grid grid-cols-3 gap-3">
          <button type="button" onclick="document.getElementById('mainImg').src='images/table-1.jpg'"
            class="border-2 border-red-500 rounded-xl overflow-hidden bg-white focus:outline-none">
            <img src="images/table-1.jpg" alt="View 1" class="w-full h-24 object-cover" />
          </button>
          <button type="button" onclick="document.getElementById('mainImg').src='images/table-2.jpg'"
            class="border border-slate-200 hover:border-red-400 rounded-xl overflow-hidden bg-white focus:outline-none">
            <img src="images/table-2.jpg" alt="View 2" class="w-full h-24 object-cover" />
          </button>
          <button type="button" onclick="document.getElementById('mainImg').src='images/table-3.jpg'"
            class="border border-slate-200 hover:border-red-400 rounded-xl overflow-hidden bg-white focus:outline-none">
            <img src="images/table-3.jpg" alt="View 3" class="w-full h-24 object-cover" />
          </button>
        </div>
      </div>

      <!-- Product Info & Pricing -->
      <div class="space-y-6">
        <div>
          <span class="inline-block px-3 py-1 rounded-full text-xs font-semibold bg-red-50 text-red-700 border border-red-200">
            Factory-Direct B2B &bull; Pan-India Dispatch
          </span>
          <h1 class="text-3xl sm:text-4xl font-extrabold text-slate-900 mt-3">
            Heavy-Duty Scissor-Lift Height Adjustable Table
          </h1>
          <p class="text-slate-600 text-sm sm:text-base mt-2">
            Molded high-impact polymer top paired with a powder-coated steel scissor-lift frame and anti-slip feet. Ideal for homes, offices, clinics, schools, and dealers.
          </p>
        </div>

        <!-- B2B Pricing -->
        <div class="bg-white border border-slate-200 rounded-2xl p-5 shadow-sm flex items-center justify-between">
          <div>
            <div class="text-xs font-bold uppercase tracking-wider text-slate-500">Factory Price (+ 18% GST)</div>
            <div class="text-3xl font-extrabold text-slate-900 mt-1">&#8377;1,599 <span class="text-sm font-normal text-slate-500">/ unit</span></div>
          </div>
          <div class="px-4 py-2 rounded-xl bg-red-50 border border-red-200 text-center">
            <div class="text-[11px] text-red-600 font-semibold uppercase">MOQ</div>
            <div class="text-lg font-extrabold text-red-700">5 pcs</div>
          </div>
        </div>

        <!-- Quotation Form -->
        <div id="quote-form" class="bg-white border border-slate-200 rounded-2xl p-6 shadow-sm space-y-4">
          <h2 class="text-lg font-bold text-slate-900">Request Official Quotation</h2>
          <?php if ($quoteSent): ?>
            <div class="p-4 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-sm">
              Thank you! Your quotation request has been sent to <strong>merichair.com@gmail.com</strong>. We will contact you shortly.
            </div>
          <?php elseif ($quoteError !== ''): ?>
            <div class="p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-xs">
              <?= htmlspecialchars($quoteError, ENT_QUOTES, 'UTF-8') ?>
            </div>
          <?php endif; ?>

          <form method="POST" class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <input type="text" name="name" placeholder="Your Name *" required
              class="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500" />
            <input type="text" name="company" placeholder="Company / Shop Name"
              class="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500" />
            <input type="text" name="phone" placeholder="Phone / WhatsApp *" required
              class="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500" />
            <input type="email" name="email" placeholder="Email Address"
              class="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500" />
            <input type="number" name="qty" placeholder="Quantity (MOQ 5) *" min="5" value="5" required
              class="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500" />
            <input type="text" name="city" placeholder="Delivery Address *" required
              class="rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500" />
            <textarea name="notes" rows="2" placeholder="Custom color, GST details, or message..."
              class="sm:col-span-2 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:border-red-500"></textarea>
            <button type="submit"
              class="sm:col-span-2 py-2.5 rounded-xl bg-red-600 hover:bg-red-700 text-white font-semibold text-sm transition">
              Send Quotation Request
            </button>
          </form>
        </div>
      </div>
    </section>
  </main>
</body>
</html>
