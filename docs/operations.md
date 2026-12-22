# Blue Quire operations & launch runbook

## Launch checklist

A code audit and automated tests are only part of production readiness. The operator should record **who verified each item, which environment/commit was tested, and the result**:

- [ ] Production hostname/domain, working TLS, certificate renewal, firewall, exact trusted proxy settings and Secure cookies confirmed.
- [ ] Correct real legal entity, address, support email, grievance contact, policy effective date and separate reviewed artifact configured; local counsel/operator review complete. See [legal launch review](legal-launch-review.md).
- [ ] Patched host/base image and Poppler; signed packages; source/CI review, image ID and migration record. Production app starts without test defaults, or incomplete credentials.
- [ ] App container is non-root, source filesystem read-only, data volume private with correct ownership. Restore backup destinations are not inside git, the app's public directory, or the private document tree.
- [ ] App and HTTPS health checked; shop and actual rates configured; all roles/access checked across two isolated dummy shops, including denied cross-shop access.
- [ ] Phone and desktop order flow tested with empty and malformed files, wrong credentials, unverified PDF/page counts, duplicate submissions, cancelled/failed orders, tracking authorization and disabled checkout. No sensitive real documents used in a demo.
- [ ] Direct UPI tested with a real small payment: the amount and payee are right, and staff confirm only after seeing the money in their own UPI app.
- [ ] Counter payment tested; authorized staff confirms completion. If enabling online payment, separately complete the merchant account/payee, single approved shop configuration, test-mode callback/webhook signature/amount/idempotency, refund and settlement verification. Never switch to live keys merely because the UI looks ready.
- [ ] On the actual printer-linked Linux/Windows workstation, verify pairing/authentication, test page and print settings (size, orientation, color, sides, copies, page selection); staff physically confirms print outcome and knows the manual fallback. No real prints until explicitly authorized.
- [ ] Document retention and disk/active-draft quotas verified. Malware and exploit scanning/safe rendering of uploaded files need an operator-reviewed plan; file-format/size validation and Poppler page inspection are not antivirus.
- [ ] Load and abuse tests against the target machine with dummy uploads, including worker exhaustion, slow connections, proxy connection/rate limits and global disk restrictions. Confirm acceptable resource consumption, not just a responsive UI.
- [ ] Secure backups scheduled by the operator, with a documented recovery point/recovery time objective, actual restoration drill and off-host encrypted copies. Ensure backup retention aligns with the reviewed privacy policy.
- [ ] Support and incident responsibility assigned; staff know how to stop checkout/printing, suspend a shop or revoke a printer agent/token in a suspected incident.

## Configuration, privacy and maintenance

- Keep the actual `.env` on the host with mode 0600. Do not send it in chat, add it to Git, bake it into the image, print it via interpolated Compose output or use real secrets in CI. Restrict Docker administration: Docker daemon/host-root access can read volumes and container environment variables.
- The application stores customer documents separately from public static assets. DB state includes account, order, payment, refund, audit and potentially contact information. The database and entire private directory, proxy temporary files, logs and backups require restricted access and storage encryption appropriate to the operator's environment. The application backup command does not itself encrypt files.
- Drafts and old eligible finished-order document bytes are cleaned by the app's retention logic, while business records remain. Abandoned unpaid, nonterminal orders may be cancelled after the configured SMX_ABANDONED_ORDER_DAYS interval (default 30), only when payment/print state meets the cleanup eligibility checks; known online reservations, captures or active jobs are not blindly cancelled. Preserve unfinished print work. Check cleanup outcomes in the activity/audit logs; archive expiration and deletion must also account for encrypted backup retention.
- A customer tracking URL or print-agent token is a credential. Never place them in support screenshots, access logs, metrics labels, monitoring probes, analytics or shared release notes. Restrict reverse proxy diagnostics and redact them before sharing.
- A single production host and network filesystem are not an HA database design. Do not run parallel application instances or background writers using the same SQLite file; run only one application/retention scheduler. Additional shops do not have a true independent storage cluster. Monitor total host capacity even though each shop has application quotas.

## Daily operational checks

Start with checks that don't expose customer data:

```sh
docker compose ps
docker compose exec smart-xerox sh -c 'id; test -w /data; df -h /data; df -i /data'
curl --fail --silent http://127.0.0.1:8080/api/health
# Public monitor: substitute your actual hostname. Never use personal tracking links.
curl --fail --silent https://print.example.org/api/health
```

Compose health confirms the process and database responded; it does not ensure paper came out, payment provider is reachable, disk is healthy or a shop's pricing is configured. Container restart policy does not automatically restart every unhealthy-but-running process; an external monitor/operator needs to investigate and decide.

Suggested initial monitoring targets (not automated or verified on a live host by this repository):

| Signal | Starting alert / response |
| --- | --- |
| HTTP status/latency, repeated server errors | Alert after repeated failures; distinguish public TLS/proxy issue from loopback service. Check service logs without revealing request secrets. |
| Disk space and inodes, including proxy body spool and backup disk | Warn at ~70% usage, urgent at ~85% or earlier for small disks. Watch rate of growth, DB WAL/checkpoint behavior and per-shop storage. |
| Memory, CPU, process count, worker saturation | Investigate repeated near-limit values/errors/restarts. Tune HTTP concurrency and limits only after a realistic load test; do not uncap. |
| Last verified complete backup and off-host copy | Alert when the operator's defined recovery window is missed. Verify manifest and restore independently. |
| Print job queue, stale agent heartbeat, ambiguous spooler outcomes | Inspect staff dashboard. Reconcile physical output; do not blindly retry uncertain jobs. Preserve manual fallback. |
| Payments/refunds (if approved and enabled) | Reconcile provider's actual capture/refund/settlement records to order/account records. Investigate mismatch; never infer success from callback alone. |
| Retention/cleanup errors and unexpected storage growth | Check restricted logs, file permissions, actual retention settings and incomplete jobs. Do not bulk-delete live files by hand. |
| Certificate expiration and security updates | Monitor renewal, patched runtime and dependencies. Review/retest before upgrading. |

Retain only necessary protected operational logs. Docker log rotation in Compose caps local container logs, but does not ship alerts or replace a backup/monitor service. No external observability vendor or credentials have been configured.

## Consistent backups: database *and* private documents

A SQLite DB-only backup contains metadata, not the bytes of uploaded documents. It is useful for narrowly scoped debugging/accounting where permitted, not a full restore.

The new maintenance bundle uses SQLite's backup API (committed WAL data included), standalone `database.sqlite3`, the complete `documents/` tree and a SHA-256 file manifest. It checks SQLite structural/foreign-key integrity, exact file inventory and sizes of every non-expired document reference. It refuses overwritten destinations, symlinks/special files and incomplete/corrupted bundles. The full snapshot must be taken when **all application writers are stopped**. `--service-stopped` is the operator's assertion, not process detection across containers/hosts. Never take a full filesystem bundle concurrently with uploads/retention/print/payment writes.

The manifest detects accidental missing/damaged bytes; it is not encrypted or cryptographically signed. Keep the complete backup directory private (Linux files/dirs are created with restrictive modes), encrypt it before off-host transfer, and store at least one independent/off-site copy with appropriate retention and access controls. A verified checksum is no substitute for a secure, isolated backup.

### Docker Compose backup

On a Linux host, create a backup destination outside the repository and data volume, accessible only to application UID 10001 and authorized host administrators:

```sh
sudo install -d -m 0700 -o 10001 -g 10001 /srv/copera-backups
# At an agreed maintenance window, stop inbound work and any printer agents.
# Verify no other instance or administrative process is writing to the DB/files:
docker compose stop -t 45 smart-xerox
docker compose ps

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
docker compose run --rm --no-deps \
  -v /srv/copera-backups:/backup \
  smart-xerox python manage.py backup-bundle \
  --output "/backup/copera-$STAMP" --service-stopped

docker compose run --rm --no-deps \
  -v /srv/copera-backups:/backup:ro \
  smart-xerox python manage.py verify-backup \
  --input "/backup/copera-$STAMP"
```

Only after verification, resume the stopped service and confirm health (recovery/rollback decisions remain operator-controlled):

```sh
docker compose start smart-xerox
docker compose ps
curl --fail --silent --show-error http://127.0.0.1:8080/api/health
```

Record current image ID, Git commit, backup UTC timestamp, verification result and encrypted off-host copy location in your operator-controlled inventory. Keep necessary release artifacts. A failed/incomplete backup must not replace the last known good backup; investigate and keep the existing data unchanged. Do not leave maintenance enabled indefinitely by accident; confirm the service has restarted and is healthy or communicate the outage to the operator.

For a direct single-host app installation, stop service/agents and run from the application folder with its actual environment:

```sh
umask 077
python3 manage.py backup-bundle --output /secure/backup/copera-unique-timestamp --service-stopped
python3 manage.py verify-backup --input /secure/backup/copera-unique-timestamp
```

The legacy `python3 manage.py backup --output /secure/backup/database.sqlite3` remains a **database-only** snapshot. It now refuses to replace an existing file and does not migrate/create the source database. Do not rely on it for a full restore.

## Isolated restore drill

Perform before accepting live work and repeat at the frequency in the operator's recovery policy. Extract/decrypt only into a secured location on a trusted host, and do not reuse or overwrite a previous restore directory.

```sh
sudo install -d -m 0700 -o 10001 -g 10001 /srv/copera-drills
# Record/use the approved image ID. This example obtains it from the running
# Compose repository; if stopped/unavailable, select the recorded known-good ID.
IMAGE=$(docker compose images -q smart-xerox | head -n 1)
test -n "$IMAGE"
STAMP=unique-existing-backup-timestamp
DRILL=unique-new-restore-directory
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:size=128m,mode=1777,nosuid,nodev,noexec \
  --mount type=bind,src=/srv/copera-backups,dst=/backup,readonly \
  --mount type=bind,src=/srv/copera-drills,dst=/drills \
  "$IMAGE" python manage.py restore-bundle \
  --input "/backup/copera-$STAMP" --output "/drills/$DRILL"
```

The command verifies source checksums, copies into a **new** data directory with `xerox.sqlite3` and `private-documents/`, and checks copied bytes and DB references again; there is no automatically destructive restore command. It does not touch the active service or connect to external providers. CI exercises the same restore/verification logic with synthetic data.

For an additional isolated runtime drill, launch a disposable container **without network access and without live credentials or printer agents**, mounting only the isolated restored directory, not the live data volume. Starting it may apply migrations and cleanup to the restored copy; that is why the original backup must remain read-only:

```sh
docker run -d --name copera-restore-drill --network none --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:size=128m,mode=1777,nosuid,nodev,noexec \
  --mount "type=bind,src=/srv/copera-drills/$DRILL,dst=/data" \
  -e SMX_ENV=development -e SMX_PUBLIC_BASE_URL=http://127.0.0.1:8080 \
  -e SMX_SECURE_COOKIES=false \
  "$IMAGE"
# Wait for startup, then verify the DB/API is ready inside this isolated container:
docker exec copera-restore-drill python -c \
  'from urllib.request import urlopen; import json; result=json.load(urlopen("http://127.0.0.1:8080/api/health",timeout=3)); assert result["status"]=="ok" and result["configured"]'
docker stop --time 45 copera-restore-drill
docker rm copera-restore-drill
```

Use synthetic data to exercise restored end-to-end business flows; if recovery drills use a real backup, treat its data as restricted and do not expose it to the internet/demo. Confirm the time to recover, verify a sample of authorized document references and reconcile record totals without logging content/contact details. Re-check periodically after code/deployment changes. Dispose of the isolated drill copy through the operator's approved secure retention process when no longer needed.

## Real disaster recovery

Do not overwrite the broken/live data volume. Stop the service and any active printer agents; disable checkout traffic during the recovery window. Preserve the previous data/image/logs for diagnosis and reconciliation. Have the actual operator select a verified encrypted backup and the known-good compatible release image.

1. Restore to a **new volume**: create a unique name, verify it does not already exist, then restore to a new child directory within that volume (rather than overwriting the volume root).
2. Run a fully isolated drill before switching production. Use the backup's known-compatible release/migration state first; do not assume a newer version is schema-compatible.
3. Configure a reviewed Compose override that mounts only the new volume at `/data` and points `SMX_DATABASE` and `SMX_STORAGE` to the restored child paths. Example if restored to `/data/restored` (replace the name with the actual verified new volume):

   ```yaml
   services:
     smart-xerox:
       environment:
         SMX_DATABASE: /data/restored/xerox.sqlite3
         SMX_STORAGE: /data/restored/private-documents
       volumes:
         - restored-data:/data
   volumes:
     restored-data:
       external: true
       name: copera-recovery-unique
   ```

   Validate the override, keep the same Compose project identity and ensure the old instance is stopped. Do not run both instances pointing at the same SQLite file.
4. **Before resuming checkout or printer agents**, reconcile post-backup order, payment, refund and print events with the payment provider, shop and physical print results. A backup may predate a successfully captured payment or a physically completed job; blind replay risks double payment or duplicate printing. Rotate/revoke compromised credentials and sessions/agent pairing if needed; verify the current production settings and policies.
5. Restart the approved recovered instance in a controlled maintenance window, verify health, staff/customer access and actual state, then resume only verified-safe payment and printer operations. Keep the prior volume and backup until the operator approves disposition.

Record backup timestamp, data gap, image/commit, migration status, decisions, validation and recovery timing. Data restore and live payment/print reconciliation require operator authorization; the backup command does not automate recovery of external transactions.

## Incident response

If upload abuse, account compromise, unexpected cross-shop access or a payment/print mismatch is suspected:

1. Stop the affected operation and protect customer/merchant data. Suspend or restrict the affected account/shop, or isolate the service if wider compromise is suspected.
2. Preserve restricted logs and a coordinated backup where safe; document observed facts/timestamps, not speculation.
3. Identify scope of affected data, review accounts/permissions, payment provider records, agent status and deployment changes; rotate only the exposed credentials through their approved facilities.
4. Fix/test in isolation; verify recovery with the operator before reopening. Follow the approved privacy/security incident policy and any applicable reporting duties; involve appropriate technical and legal advisers where necessary.

Do not paste raw tokens, passwords, customer PDFs, contact information or full diagnostics into an issue/chat to request help. Use redacted error summaries, request IDs/timestamps if available, version/commit and a synthetic reproduction.

### Password links

A shop owner creates a password link for staff under **Staff access**. A platform administrator creates one for a shop owner from the shop's details. Confirm who is asking by calling the phone number already on record, never a new number they give you. The link works once, for 24 hours, ends every session and turns off two-step sign-in. Platform administrators cannot be reset by link; use the offline recovery below.

### Local operator password recovery

If a legitimate account holder cannot complete authenticated password change, confirm identity and operator authorization out of band. Do **not** improvise an email reset without a configured/verified email provider. Only a trusted host/DB operator may run recovery. Stop the service and all writers first, take a verified backup, then:

```sh
# Interactive terminal, no credentials in flags or shell history:
docker compose run --rm --no-deps smart-xerox python manage.py reset-password --service-stopped
```

Supply the exact account email and hidden new password with confirmation. The operation replaces the password verifier and revokes all sessions atomically, records an offline reset audit event, and refuses to bypass disabled status. Restart and confirm healthy service and authorized sign-in. Never disclose the new password in logs/chat; the account holder should enter it directly or receive it through an approved secure mechanism.
