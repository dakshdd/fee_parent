DAKSH D ERP - SGN_PARENT CONSOLIDATED UPDATE
20 December 2026
Source: SGN_PARENT(1).rar (the separate Parent Portal project).

This ZIP is an overlay/update, not a standalone reinstall. Only changed and
new application files are included, with this README. No .env, Git history,
student photos, DB backups, generated secrets, caches or test folder included.
Do NOT copy these files into SGN_SCHOOL or SGN_MOBILE. The original archive
and the SGN_SCHOOL update remain unchanged.

INSTALL ON WINDOWS
1. Stop the Parent Portal. Back up D:\SGN-ONLINE\SGN_PARENT (or your actual
   SGN_PARENT directory) and securely back up the existing database.
2. Extract this ZIP to a temporary folder.
3. Copy the CONTENTS of the extracted SGN_PARENT folder into your EXISTING
   SGN_PARENT folder. Select Replace for matching files; do not delete the
   existing project. Copy the hidden .gitignore file too.
4. Keep the existing .env, Render configuration, school database credentials
   and static files. No change to requirements.txt or the normal start command.
   If dependencies are not already installed: pip install -r requirements.txt
   Local start: python parent_login.py
   Existing Render start command (typically gunicorn parent_login:app) stays.
5. Log out and log in again on web AND mobile. The existing 21 endpoint URLs,
   HTTP methods, JSON field names, Bearer token transport, and paise amounts
   are unchanged. Old tokens intentionally require re-login once because they
   were not bound to the student record/school/session/password revision.
   A password reset or academic session change now invalidates earlier login.
6. Test locally using a test DB and separate Razorpay test credentials before
   Git push. Do not run payment tests against live student fee data.

FIXES
- Previous Session Dues can be selected and paid even if no current-year
  month has a balance; earlier dues still automatically included. The existing
  API period 'Previous Pending' is now selectable whenever it has a balance.
- Fully failed Razorpay orders (including provider 'attempted' state with all
  attempts failed) no longer permanently lock another month/changed total.
  Identical unpaid order is reusable. Superseded orders remain stored for audit.
  Unconfirmed/authorised/captured-but-unallocated payments are not treated
  as failed, and may require school reconciliation, not another payment.
- Captured-payment recovery on dashboard/native fees refresh. New signed
  server-to-server webhook /razorpay/webhook with exact amount, INR,
  provider order/payment identifiers and captured/unrefunded-state validation.
  Shared fee_payments token + fee_version protects against duplicate POSTING;
  a repeated verified callback returns the same receipt. Order/fee snapshot
  inconsistencies and session changes go to needs_review rather than posting.
- Short per-student Mongo lease reduces simultaneous checkout creation.
  Identical recent UPI QR is reused. An overlapping recent QR blocks another
  overlapping Razorpay checkout for 15 minutes; an overlapping submitted UTR
  must be verified or reconciled. A recent unattempted online order also
  pauses switching to UPI for 15 minutes. Verify payment first; do not pay twice.
  This is a deliberate safety change: already issued external QR/orders cannot
  be revoked by this app, and manually paying again can still double-debit.
  The application never uses UTR entry alone as proof of bank credit.
- Original UPI UTR submission/account snapshot and Admin bank verification
  remain. Clear allocations flag possible duplicate payments, allowing later
  unrelated dues; the references are retained for school reconciliation.
- Mobile/API and web identity are bound to the current record, school, session
  and password revision. All existing mobile fee/homework/attendance/report/
  communication/checkout routes retained. Existing school-group routing,
  receipts and transport helpers are unchanged and match SGN_SCHOOL.
- Login CSRF, cookie hardening, per-admission 12 attempts per 15-minute window,
  no public fallback secret, private response caching and authentication
  for old static uploads. Existing mobile 'mongodb:' photo protocol retained;
  old local photos are served by the existing authenticated photo endpoint
  when the file exists. No private files or Mongo records are deleted.
- Missing or invalid marks and explicitly configured but missing subjects
  return INCOMPLETE instead of misleading FAIL. Complete pass/fail grading
  thresholds remain the same. JSON field names and types remain unchanged.
- Lazy Mongo connection handles allow startup during a temporary database
  outage, with controlled error responses. No destructive setup/migration.
  Unused historical templates remain in the existing project, not activated
  or removed; this avoids disrupting old custom integrations.

RENDER / RAZORPAY CONFIGURATION (IMPORTANT)
Keep your current MONGO_URI and SCHOOL_DB; the Parent and School must use
the same intended database. Keep the existing configured RAZORPAY_KEY_ID and
RAZORPAY_KEY_SECRET. Check they are the intended test/live environment.
FLASK_SECRET_KEY: retain the existing strong private secret if already set.
If no private secret or a known default was used, generate a random value:
    python -c "import secrets; print(secrets.token_hex(32))"
Set it as FLASK_SECRET_KEY in Render Environment. Never commit it or share it.
Local fallback uses private .sgn_parent_session_key; do not commit that file.
Web and mobile must sign in once again after this update.

To ENABLE asynchronous Razorpay payment recovery when the user closes the app:
1. Generate a separate secret (same Python command) for RAZORPAY_WEBHOOK_SECRET.
2. Set RAZORPAY_WEBHOOK_SECRET in the Parent service's Render Environment.
3. In the appropriate Razorpay Dashboard test/live mode, add a webhook URL
   for your actual Parent deployment:
       https://parent.dakshd.in/razorpay/webhook
   Use the identical webhook secret (NOT the Razorpay API key secret).
   Subscribe to payment.captured and, optionally, order.paid.
4. Deploy the Parent service with the new route. Check delivery in test mode
   and the receipt on the TEST database. Official docs:
   https://razorpay.com/docs/webhooks/
   https://razorpay.com/docs/payments/orders/
Without webhook configuration the old checkout callback works and fee-page
refresh attempts recovery; background delivery while the parent app is closed
is not enabled. No webhook was configured or no provider action was performed
by this update ZIP. The webhook uses the raw-body HMAC and fetches payment
details from Razorpay; unknown/mismatched payments are never blindly posted.
Captured payments for archived/changed sessions or allocation conflicts need
operator bank/provider reconciliation. Do not manually mark an uncertain order
successful, auto-refund, or ask a parent to pay again. Direct UPI bank auto-
confirmation requires a genuine bank/provider integration; not part of this ZIP.

The new parent_login_attempts and parent_payment_locks collections are created
automatically when used. The login-attempt TTL index is created when permitted.
Razorpay order records may include superseded, next_check_at and reconciliation
metadata. All existing school, fees, receipt counters and student data remain.
The .gitignore prevents new private files being staged; it does NOT untrack
already tracked uploads or secrets. Securely back up and migrate private files
before removing tracked files; do not delete them from your installation.

TEST RESULTS (OFFLINE)
- 11 root Python modules parse; 5 existing HTML/Jinja templates parse.
- All 21 original routes, methods and names in the web/mobile interface retained;
  one additional POST /razorpay/webhook route.
- Actual Jinja fee dashboard rendered under all 4 gateway-enable combinations;
  JavaScript syntax verified; previous-only checkbox and older date rendering.
- Synthetic ledger parity with SGN_SCHOOL (discount, previous dues, partial and
  cancelled payment, zero-transport June); shared group helpers byte-identical.
- Synthetic fully failed provider order, new selection, order reuse, in-flight
  payment, capture recovery, UPI overlap and cleared fee allocation.
- Synthetic Mongo lease concurrence; idempotent fee posting, signed webhook
  capture, invalid signature, mismatched amount and malformed order snapshot.
- Synthetic identity revision/school/session binding and session-secret fallback;
  report card incomplete/complete pass/fail.
No actual Flask/PyMongo/Razorpay end-to-end runtime or Android APK test could be
performed in the offline environment (dependencies/live service unavailable).
The standalone mobile source/APK was not supplied and was not modified. A
mobile client which honors the existing API 'selectable' flag supports the
previous-only period; if a specific older APK hardcodes month names/grade
values, verify the Previous Pending checkbox and INCOMPLETE display locally.
No guarantee of zero production regressions without the following checks.

LOCAL / TEST MODE REGRESSION CHECKLIST
[ ] Parent WEB and Android login with correct and incorrect password.
[ ] Logout/login after deployment; password reset invalidates earlier token.
[ ] Fee dashboard and mobile Fee History, past session history, photo.
[ ] Previous-only dues; current month; several months; transport; discount.
[ ] Test Razorpay captured, failed, closed checkout; failed order different month.
[ ] Verify same test payment twice -> one receipt/ledger entry.
[ ] Close app after successful TEST capture; webhook delivers and posts once.
[ ] Two test tabs/app devices -> common quote/lease; avoid real duplicate debit.
[ ] Direct UPI junior/senior and School Group QR, reference submission; Admin
    verifies only after real bank credit; use isolated test data for simulation.
[ ] Cleared earlier UPI allocation -> next month not blocked.
[ ] Attendance, homework, report card, notice board, circular, chat in app.
[ ] School Group receipt prefix and displayed branding same in both projects.
[ ] Mobile app old cached token prompts re-login; native checkout and WebView.
[ ] Inspect git status; no .env, real photos or backups staged.
Only then commit/deploy using your existing Render workflow.

ROLLBACK: Restore replaced source files from the backup. Keep database/payment
records and original credentials. Never roll back production DB to an older
snapshot after receiving real payments. Disable the newly created webhook
if rolling back to a version without its route and reconcile captured payments.
