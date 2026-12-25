# Blue Quire

Formerly Copera. Existing installation identifiers (the Python package, Compose service/volume, database, session keys, and backup format) are intentionally preserved so the rebrand does not invalidate existing orders, printer pairing, or recoverable data. Blue Quire is the product name, not a claim of a registered legal entity or domain.

**Upload, order and collect prints without waiting at the counter.**

Blue Quire is a QR-first print ordering and shop operations platform. Customers upload documents and place orders without creating an account. Owners and staff manage review, pricing, payment, refunds, print approval and the physical collection workflow in a responsive dashboard. A separate, optional Print Agent can send approved work to the shop's local printer.

This repository supports a controlled, single-instance self-hosted pilot. It does not by itself prove that a particular deployment is production-ready, legally compliant, or capable of processing a given volume of live orders. Follow the [deployment guide](docs/deployment.md), [operations and launch checklist](docs/operations.md), and [legal launch review](docs/legal-launch-review.md).

## What is included

- Shop-specific QR order pages, upload limits, per-document print options, server-side INR quotes, collection ticket, and a private tracking link.
- Staff review when page counts or pricing require confirmation. Configure actual per-shop rates before accepting orders.
- Shop sign-up at `/signup`. A platform administrator approves each new shop before customers can send it files, and the free month starts at approval.
- UPI paid straight to the shop's own UPI ID. The customer can say they paid, but only shop staff can mark the order paid after checking their UPI app.
- Counter payments and an optional Razorpay checkout flow with signed callback/webhook verification, payment records, duplicate protection, and refund records. Online payment is gated to one approved merchant shop in a production pilot; multi-seller settlements are not implemented.
- Manual printing or a paired Linux/CUPS or Windows/SumatraPDF Print Agent. Spooler acceptance does **not** prove the physical print completed; authorized shop staff confirms that outcome.
- One-use password links (24 hours), optional two-step sign-in with recovery codes, a setup checklist, a printable counter poster, and on-screen and sound alerts for new orders.
- Customers can cancel an unpaid order from their private tracking page.
- Shop-scoped owner/staff accounts, permission checks, platform administration, audit and notifications, dashboards and CSV reporting.
- Document lifecycle cleanup, including expired drafts, eligible old finished-order files, and configured abandoned unpaid-order expiration subject to eligibility checks. Business records are retained.
- Print layout controls (one, two, or four PDF pages per sheet), live grayscale/color preview, sheet-based quotes and a shared composed print PDF for new orders.
- Public legal-information pages, restrictive production configuration requirements, non-root container, persistent private data volume, isolated CI verification and coordinated backup/restore operations.

## Local development

Requirements:

- Python 3.13 (the container uses an exactly pinned 3.13.18 base image). Install the pinned layout dependencies with `python -m pip install -r requirements.txt`; install Poppler (pdfinfo/pdftoppm) and Ghostscript for print-layout rendering.
- Install the maintained Poppler `pdfinfo` utility (`poppler-utils` on Debian/Ubuntu) for reliable PDF page-count inspection. Without a trustworthy count, the affected order needs staff review before confirmed pricing/payment.
- The print agent separately uses CUPS on supported Linux workstations or SumatraPDF on Windows.
- LibreOffice is not installed in the default container. DOC/DOCX conversion is optional on separately configured hosts; only enable it after reviewing dependency security and isolating untrusted conversion. PDF/JPEG/PNG are the default formats.

```sh
umask 077
cp .env.example .env
chmod 600 .env
python3 manage.py setup
python3 app.py
```

Use a local development environment and synthetic files only. Setup prompts for a shop name, public URL slug, owner details and a password (hidden input; use an interactive terminal). Open [http://127.0.0.1:8080/admin](http://127.0.0.1:8080/admin), sign in, then configure the shop profile and prices before distributing the customer link/QR. New shops start with no price table.

Useful commands:

```sh
# Local operator, only if a separate platform admin is needed:
python3 manage.py create-super-admin

# Existing automated suite:
python3 -m unittest discover -s tests -v

# Local load test with invented data (never point it at a live site):
python3 tests/load.py --seconds 3

# Complete coordinated DB + file backup, only with all writers stopped:
python3 manage.py backup-bundle --output /secure/backups/copera-unique --service-stopped
python3 manage.py verify-backup --input /secure/backups/copera-unique

# Isolated restore; creates a NEW directory and never replaces active data:
python3 manage.py restore-bundle --input /secure/backups/copera-unique --output /secure/drills/copera-unique

# Legacy DB-only snapshot; private document bytes are NOT included:
python3 manage.py backup --output /secure/backups/copera-db.sqlite3

# Offline local-operator account recovery, only with the service stopped:
python3 manage.py reset-password --service-stopped
```

Local SQLite and private files default to `data/xerox.sqlite3` and `data/private-documents`. Keep them private and paired in backups. `SMX_DATABASE` and `SMX_STORAGE` may point to other paths. The recovery command uses a hidden interactive password prompt, atomically revokes the selected account's sessions, and does not change its roles or enable suspended users.

## Container pilot

The Compose service is non-root, has a read-only application filesystem, bounded local logs and resource caps, a health endpoint and persistent named data volume. It only exposes port 8080 to localhost.

Local-only:

```sh
cp .env.example .env
chmod 600 .env
docker compose config -q
docker compose up -d --build
docker compose exec smart-xerox python manage.py setup
```

The default settings are **not for public traffic**. For public installation, configure the actual HTTPS origin, secure cookies, `SMX_ENV=production`, real legal/support information and reviewed launch policy, exact trusted proxy settings, rate/storage limits and host TLS proxy as described in [docs/deployment.md](docs/deployment.md). The included application server is not a TLS terminator.

SQLite is intended for a **single application instance on a durable local filesystem**. Do not run multiple replicas sharing the same DB, use ephemeral serverless storage, or claim horizontal scaling without a separate storage/database design.

The [operations runbook](docs/operations.md) contains complete backup, off-host encryption/retention, isolated restore drill, recovery and payment/print reconciliation procedures. Never restore directly over live state. A database-only backup cannot recover uploaded documents.

## Online payment configuration (optional)

Start with pay-at-counter where the shop permits it. Before online checkout, identify the approved merchant of record/recipient, verify provider KYC, settlement/refund responsibilities and the full provider test-mode workflow. The production code supports **one explicitly approved shop initiating checkout** per configured Razorpay account, not a multi-merchant payout system.

Configure these securely together, not in code or chat:

```dotenv
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
RAZORPAY_WEBHOOK_SECRET=
SMX_RAZORPAY_MERCHANT_SHOP_SLUG=
SMX_RAZORPAY_MERCHANT_APPROVED=false
```

If approved and tested, set the merchant shop's exact lowercase slug and approval flag only after verifying the actual account/payee arrangement. Keep the other shops counter-only. Configure the provider's webhook URL as `https://your-real-domain/api/webhooks/razorpay` and use the matching server secret. Verify the callback signature, captured amount and currency, duplicate events, refunds and settlement against the provider. Do not enable live credentials or claim a paid order succeeded from a client display alone.

## Print Agent (optional, on the printer workstation)

The agent runs on a separate shop computer that can access its actual printer. Install Python 3.10+ on that workstation and copy `print_agent/agent.py`. In the owner dashboard, create a one-time pairing code and use the real public HTTPS URL (plain HTTP is intended for localhost testing only). Keep each paired token private.

Linux with CUPS:

```sh
lpstat -p -d
python3 print_agent/agent.py pair --url https://your-real-domain --name shop-printer
python3 print_agent/agent.py test
python3 print_agent/agent.py run
```

Windows PowerShell:

```powershell
$env:SMX_SUMATRA_PATH = 'C:\Program Files\SumatraPDF\SumatraPDF.exe'
py print_agent\agent.py pair --url https://your-real-domain --name shop-printer
py print_agent\agent.py test
py print_agent\agent.py run
```

Set `SMX_SUMATRA_PATH` in the workstation user's environment before pairing or running. The test command asks you to type `YES` before submitting a page to the default ready printer; obtain operator approval, then physically check the expected orientation, sides, color, number of copies, page selection and paper size. The agent should run under the OS account authorized to use the printer. On Windows you can use an operator-configured Task Scheduler entry; on Linux use the operator's local service manager. Protect pairing config/retry ledger and revoke any lost or replaced device; never put printer credentials in source control.

Printer status/discovery reflect the OS spooler, not guaranteed physical output. Keep manual printing available and reconcile any ambiguous outcome before a retry. Do not assume that a restored DB captures every physical print that occurred after its backup timestamp.

## Security, documents and recovery

- Limit access by shop and role. Use authenticated staff/owner accounts with unique passwords; revoke lost sessions and agent credentials. If an operator-approved password recovery is needed, use the offline interactive command instead of passing a password on the command line.
- Document bytes are private and retained according to the configured document lifecycle, shop policy and any lawful operator obligation. Active print work must not be stranded by cleanup. Historical order/payment/refund/audit records remain. Backup archives also contain restricted data and need their own approved expiry/encryption/access practices.
- Treat every upload as untrusted. File-type and page-count validation do not replace malware scanning or isolated viewer/printer configuration. Verify the actual storage, host quotas, operator review and retention behavior before accepting sensitive documents.
- Protect the operator-held secrets, DB/files, access/error logs, proxy temp directory and complete backup sets. Never share a customer's secret tracking URL or actual document for troubleshooting.
- Use `/api/health` and host/process/disk monitoring, not customer tracking links. A healthy response only confirms the application/database responded. Follow the [operations runbook](docs/operations.md) for release, backups, restore, monitoring, and incident response.

## Trial site on Vercel and Supabase

`vercel.json` runs the same `Dockerfile` on Vercel, in Mumbai. Vercel keeps no disk, so when
`SMX_DATABASE_URL` is set everything lives in PostgreSQL: records, private files and attempt limits.
Without it the app uses SQLite and local files, as before.

- The only setting Vercel needs is `SMX_DATABASE_URL`, for Production only. Use Supabase's transaction pooler
  address (port 6543) with the `blue_quire_app` login and `sslmode=require`. Keep it out of this repository.
- The site starts in `trial` mode: HTTPS, host and cookie checks are on, search engines are told not to list it,
  the policy page is a draft and online card payment is off. Set `SMX_ENV=production` only after the
  [legal review](docs/legal-launch-review.md).
- Tables are in the private `blue_quire` schema, which Supabase's public API does not serve.
- Vercel limits a request or response to about 4.5 MB. Browsers and the Print Agent send and fetch larger files in pieces.
- Vercel calls `/api/maintenance` daily to delete files that are due. Each shop may hold 150 MB unless
  `SMX_MAX_SHOP_STORAGE_BYTES` says otherwise.
- Back up with `manage.py backup-postgres`. See [speed, safety and running it](docs/performance-and-reliability.md)
  for restore, monitoring, measurements and known limits.

Run the tests on a throwaway local PostgreSQL with
`SMX_TEST_POSTGRES=postgresql://postgres@127.0.0.1:5432/postgres python tests/run_on_postgres.py`.

## Current deployment boundaries

PostgreSQL support is tested for a trial, not under real load. The product has no HA failover, independent marketplace settlement scheme, built-in malware detection or verified real-printer/payment deployment. More advanced pricing tiers, scanning, logo upload, business-hours rules, automatic SMS/WhatsApp/email delivery (staff can open a ready-written WhatsApp message), automatic subscription charges and managed infrastructure integrations require actual implementation and validation rather than placeholder promises.

A real launch requires an authorized legal/policy review, actual merchant configuration for any online payment, correct TLS and hosting, tested encrypted backups/restore, device/print validation, access controls and realistic load/abuse testing in the target environment.

### Platform-owner console (multi-shop)
Run `python manage.py create-super-admin` on the server; enter credentials in the interactive prompt, not in source code. Sign in at `/platform` with that account. Shop staff continue to use `/admin?shop=YOUR-SHOP-SLUG`.

The platform console opens on Blue Quire's own revenue: monthly recurring revenue, income received by month, paying and free-month shops, and a follow-up list of due payments, upgrade requests and shops near their limit. Shop collections are customer money and stay in a separate view. It also shows active/suspended shops, print queues, payment exceptions and agent heartbeat status. Shops with no paired agent are identified as manual/unpaired, not offline. Onboard a shop with its separate owner account; share the temporary password securely and ask the owner to change it. Shops that signed up by themselves wait at the top of the follow-up list: call the owner, then approve or reject. Turn on two-step sign-in for this account under **Account security**. If an owner forgets their password, confirm who they are and use **Owner password link** in the shop's details. Shop suspension blocks new checkout, owner access and agent requests while preserving records. A platform administrator may deliberately open an individual shop for support; that action and shop status changes are audited. The network overview does not expose customer files, customer phone numbers or payment credentials. SSO, external uptime monitoring, automated onboarding emails and real payment/printer integrations remain deployment decisions, not simulated capabilities.

### Plans and payments from shops

Every new shop gets a free first month with Growth limits, then moves to Free unless it has paid for a plan. Each plan has a monthly order limit and a page limit, and whichever is reached first applies. A page is one printed side, copies included. Only paid orders count and cancelled orders do not. Owners are warned at 80%, and new customer orders pause at 110%; orders already placed are never blocked.

| Plan | Price a month | Orders | Pages |
|---|---|---|---|
| Free | ₹0 | 50 | 2,500 |
| Starter | ₹199 | 500 | 25,000 |
| Growth | ₹499 | 1,500 | 75,000 |
| Pro | ₹999 | 4,000 | 2,00,000 |

These are starting values. Prices, limits, the extra pack (100 orders and 5,000 pages for ₹99) the UPI ID shops pay you on, the payment note and whether new shops can sign up are edited under **Plans & payments** in the console, and `/pricing` always shows the saved values. Money is collected outside the app (UPI, bank or cash) and recorded by a platform administrator with **Record payment**; nothing is charged automatically and no GST invoice is produced. A wrong entry is voided, never deleted.
