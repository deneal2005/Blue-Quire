# Blue Quire deployment guide

## Operating model and launch gates

Blue Quire is designed here for an **owner-operated, single-host pilot**: one Python application process, one SQLite database on a local persistent filesystem, one private document directory and a TLS reverse proxy. Each shop's optional Print Agent stays on its own printer-connected workstation. There is no managed database cluster, automatic failover, multi-instance support or guaranteed capacity/SLA. Do not use an ephemeral serverless filesystem, network-mounted SQLite file, shared database volume across replicas, or production customer uploads on a demonstration environment.

A reliable first launch looks like this:

| Component | Starting point |
| --- | --- |
| Host | Patched Linux server, initially 2 vCPU / 2+ GiB RAM and durable local disk sized for expected files, SQLite, logs, OS and growth. Load-test before increasing limits. |
| Application | One non-root ID 10001 container, 1 GiB memory / 2 CPU pilot caps, 8 concurrent HTTP workers in the sample. |
| Storage | Named volume `smart-xerox-data` (actual name is Compose-project scoped), not public. Files under `/data/private-documents`; DB under `/data/xerox.sqlite3`. |
| Ingress | Host TLS reverse proxy listening on the public hostname; app port bound to localhost only. |
| Payments | Counter-only until merchant-of-record, shop settlement, actual credentials, refund process and Razorpay test-mode flow have been reviewed and verified. |
| Availability | Monitor HTTP, disk/inodes, CPU/memory, queue state, cleanup and logs. Verified backups and a restore drill before live use. |

**Do not open production to customers without completing the launch checklist** in [operations.md](operations.md) and the [legal review](legal-launch-review.md). A prepared codebase is not itself proof of compliance, capacity, usable payment/provider configuration, or reliable physical printer output.

## Build and stage

Requirements: a compatible Docker Engine and Docker Compose v2, a domain under the operator's control, and a configured TLS proxy. No application package install step is needed. The Dockerfile pins the [official Python 3.13.18 image manifest](https://github.com/docker-library/repo-info/blob/master/repos/python/remote/3.13.18-slim-bookworm.md) and installs Poppler's `pdfinfo` from signed Debian repositories. Debian package updates are intentionally not frozen indefinitely; exact image bytes therefore depend on the build date. Test, retain and promote the same successfully tested image ID/digest rather than assuming an independent later build is identical. Review Python, Debian and Poppler security advisories and deliberately update pin/build/test regularly.

1. Check out a reviewed release commit. Run the CI workflow or the equivalent local build/tests with no live payment keys.
2. On the host, keep the repository, secrets and backups outside the public web root:

   ```sh
   umask 077
   cp .env.example .env
   chmod 600 .env
   # Edit .env securely on the host; never send it in chat or commit it.
   docker compose config -q  # validates without printing interpolated credentials
   docker compose build --pull smart-xerox
   ```

3. For a **local-only** installation, keep the example development settings and use `http://127.0.0.1:8080`. Do not expose that mode to untrusted traffic.
4. For the actual public deployment, replace the example with a real environment:

   - `SMX_ENV=production`
   - `SMX_PUBLIC_BASE_URL=https://print.example.org` (replace with the **actual HTTPS origin**; no path/query/credentials)
   - `SMX_SECURE_COOKIES=true`
   - `SMX_LEGAL_ENTITY`, `SMX_LEGAL_ADDRESS`, `SMX_GRIEVANCE_CONTACT`, `SMX_SUPPORT_EMAIL` and `SMX_POLICY_EFFECTIVE_DATE` (real nonfuture ISO date) must reflect the actual operator and policy.
   - Keep `SMX_POLICY_APPROVED=false` until the operator and appropriate legal reviewer finish a separate final static HTML policy. Copy the reviewed file to the private persistent volume as `/data/legal-policy.html`, set `SMX_APPROVED_LEGAL_HTML=/data/legal-policy.html`, and set `SMX_POLICY_APPROVED=true` only after review. Preserve the six disclosure placeholders, the privacy/terms/refunds/support section anchors, and an explicit `data-policy-status="reviewed"` attribute on the document container; remove draft-only copy. The app refuses production startup with the shipped draft or missing/invalid final artifact. Back up the approved policy version separately.
   - Keep all three Razorpay variables blank for a counter-only pilot. If enabling online payment later, configure key ID, key secret and webhook secret together, set SMX_RAZORPAY_MERCHANT_SHOP_SLUG to the exact approved lowercase shop slug, and set SMX_RAZORPAY_MERCHANT_APPROVED=true only after verifying that operator’s merchant account, payee and settlement contract. This enables checkout initiation for one shop only; other shops remain counter-only. There is no multi-seller payout integration. Never put credentials in browser code.
   - `SMX_TRUSTED_PROXY_CIDRS` is empty by default: only set it after measuring the reverse proxy's immediate IP as observed by the application and confirming the proxy always overwrites forwarding headers. Supply that exact IP or a tightly scoped trusted range, not every address. Docker's bridge/gateway address can differ per host or recreation; verify it again after network changes. If left unset, IP-based limits may apply to the immediate reverse proxy peer rather than the individual client.
   - Keep the starting caps in the example. Request body (32 MiB by default), whole draft (100 MiB), shop storage (2 GiB) and active drafts (200 per shop) cap abuse but are not substitutes for global disk and memory controls. The 30 MiB per-file cap includes a lower effective limit if the server request cap is configured smaller. Customers upload files individually. The request cap includes multipart overhead. Limits satisfy `1 KiB ≤ MAX_REQUEST_BYTES ≤ MAX_DRAFT_BYTES ≤ MAX_SHOP_STORAGE_BYTES`; The administrator setting may be up to 128 MiB, but document HTTP uploads are capped at 32 MiB and two simultaneous uploads. SMX_ABANDONED_ORDER_DAYS defaults to 30: legitimate abandoned-order cancellation is constrained by the app's actual unpaid/order/print eligibility checks, not a blanket deletion or automatic refund.

5. Start service and initialize the first shop:

   ```sh
   docker compose up -d --no-deps smart-xerox
   docker compose ps
   docker compose exec smart-xerox python manage.py setup
   # Only a designated platform operator, if required:
   # docker compose exec smart-xerox python manage.py create-super-admin
   ```

   New shops have no prices. Configure the real local shop's profile, price table, enabled formats, order and retention limits, payment options and staff permissions before giving out its QR. Use unique passwords (not a shared owner/staff login). Check `/api/health` reports `configured: true` after setup; HTTP 200 alone means the server/database responded, not that a shop is ready.

The image includes Poppler for PDF page-count inspection; it does **not** include LibreOffice. Use PDF/JPEG/PNG in the initial container pilot. An office-document converter processes untrusted inputs and needs explicit additional dependency review, sandbox/isolation and validation before it is enabled. On a direct Linux host install `poppler-utils` from the maintained distribution package manager and check `pdfinfo -v`. If trustworthy PDF counts cannot be obtained, staff page-count review must resolve them before quoting/collecting payment; do not substitute a guessed count.

## Host TLS reverse proxy example (Nginx)

The Compose service publishes only `127.0.0.1:8080`; do not change this to a public bind. Install and maintain Nginx separately on the host. Provision a real certificate for your domain; configure DNS, renewal, firewall and the operator's existing Nginx defaults. The following is an example for `print.example.org`; substitute your actual hostname and provisioned certificate paths. Validate before reloading.

The app expects a public HTTPS origin and exact host in production. Forwarding headers must be overwritten by the TLS proxy, not appended from the incoming request. Avoid logging document/tracking URLs or session/payment tokens. Nginx access-log format below intentionally excludes request target and query. Restrict access to its error log too: diagnostics may contain request information. Set retention to actual operational needs.

```nginx
# In the http {} context of Nginx:
log_format copera_min '$remote_addr [$time_iso8601] $request_method $status $body_bytes_sent $request_time';

server {
    listen 80;
    server_name print.example.org;
    # Reserve your certificate provider's challenge path if required by its renewal method.
    return 308 https://print.example.org$request_uri;
}

server {
    listen 443 ssl;
    server_name print.example.org;
    ssl_certificate /etc/letsencrypt/live/print.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/print.example.org/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    access_log /var/log/nginx/copera-access.log copera_min;
    error_log /var/log/nginx/copera-error.log warn;

    # Match the request cap; uploads allow up to 32 MiB including multipart overhead.
    client_max_body_size 32m;
    client_header_timeout 10s;
    client_body_timeout 20s;
    send_timeout 30s;
    keepalive_timeout 30s;

    # Request buffering shields app workers from slow uploads. Nginx may spill
    # bodies here: create this directory privately for the Nginx worker, secure
    # and monitor the disk, and never expose it through static file serving.
    client_body_temp_path /var/lib/nginx/copera-body 1 2;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host print.example.org;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header Forwarded "";
        proxy_set_header X-Forwarded-Host "";
        proxy_request_buffering on;
        proxy_buffering off;
        proxy_connect_timeout 3s;
        proxy_send_timeout 30s;
        proxy_read_timeout 110s;
    }
}
```

This example assumes there is no other unvalidated proxy in front of Nginx. If using a load balancer/CDN, deliberately configure its trusted client-IP chain and TLS mode; do not trust arbitrary incoming forwarding headers. Add host/proxy request- and connection-rate limits appropriate to the shop traffic after testing. Firewall port 8080 from public access. A private host port and validated proxy Host/origin protect the app from spoofed forwarding and direct plain-HTTP exposure.

After installing TLS:

```sh
# Local service health (do not rely on a public customer's tracking URL):
curl --fail --silent --show-error http://127.0.0.1:8080/api/health
# Public TLS health: substitute your actual host.
curl --fail --silent --show-error https://print.example.org/api/health
```

Use a private browser with disposable dummy files to test QR opening, draft uploads, price confirmation, order placement, private tracking, staff access and counter payment. Check that login/session cookies are Secure and that production rejects requests from an incorrect browser origin. Verify the real public URL and QR from a separate customer device; a loopback address is not a usable customer QR.

## Upgrades and rollback

Before every release:

- Stop new work/printing using an agreed maintenance window. Record the current repository commit and image ID, then take a verified complete coordinated backup as described in [operations.md](operations.md). Never rely on DB-only snapshots when order documents matter.
- Review migrations and test them on an isolated restored copy. A downgrade of code alone does not undo a schema or data migration.
- Build and test the candidate (including UI, API and health smoke), deploy only with the operator's authorization and record the released image ID, commit, migrations and verification.
- Preserve the previous image and encrypted backup. If a rollback is required, stop the service, reconcile transactions and print outcomes after the backup, and restore database and file state from the same backup set into a separate volume. Never overwrite or delete the existing data volume as part of an ordinary rollback.

Blue Quire has no zero-downtime multi-instance migration scheme. Treat data upgrades as controlled maintenance windows and follow the [operations runbook](operations.md).

### Print layout rendering

New layout-aware orders generate an imposed PDF with 1, 2, or 4 source pages per printed side. Preview rasterizes only the requested composed side; staff and automatic agents use the PDF from the same layout algorithm. Existing orders retain their prior print behavior. Copies and duplex are applied by the printer, not duplicated in the PDF. An odd-sided duplex job with multiple copies gets one intentional blank back per copy, preventing copies sharing a physical sheet. Staff printing manually must use the selected copy count, simplex/duplex (short-edge for landscape), paper and one PDF page per printed side. The bounded child process uses a stripped environment, a one-job rendering concurrency cap and two simultaneous uploads, memory/output/time limits and temp files. It is not a complete malicious-document sandbox; validate printer margins/driver behavior on real devices and run the document renderer in stronger isolation before unrestricted public launch.
