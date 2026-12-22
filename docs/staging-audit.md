# Blue Quire — staging acceptance and release gates

**Audit scope:** application source, customer and shop workflows, platform-owner console, multi-tenant authorization, document handling, local data integrity, payments, printer workflow and deployment artifacts. This is an engineering audit of an isolated candidate, not a penetration-test report or a legal/security certification. No real customer records, merchant credentials, printer or production server were used.

## Findings and corrective changes

| Finding | Severity | Change / remaining risk |
|---|---|---|
| Platform dashboard browser check found horizontal overflow at desktop layout | Medium | Constrained grid and scrollable table; subsequent CI revealed visually hidden chart labels extended outside their boxes. Replaced them with accessible aria-labels and clipped hidden text. Expanded browser regression checks; require matching CI to finish successfully. |
| PDF page-count parser inherited the parent process environment and collected output in memory | High defense-in-depth | Allowlisted environment variables, used a private temporary output file and limited reads to 64 KiB. Added regression test with synthetic credential variables. The parser still shares the worker's filesystem/OS identity, so this is not complete sandboxing. |
| Privileged/owner file reads were not explicitly recorded | Medium | Successful original/print/download requests now record an audit action with actor, shop and document ID but no file bytes, names or tokens. Tests verify two successful accesses and denial of cross-tenant access. |
| Shop suspension could be submitted without a reason | Medium | Server now requires a nonblank reason, recorded in the audit log; CSRF and platform role enforced. |
| Platform collections with old undated receipts could be mistaken for today's receipts | Medium | Explicit undated receipt total; daily chart only uses confirmed payment timestamps, lifetime gross includes undated receipts. |
| Suspended shop may have a recent agent heartbeat | Low | Suspended agents no longer count as online in platform reporting. |
| Cross-network trend reporting lacked time-window indexes | Low | Added migration 005 with global time indexes for orders, confirmed receipts and audits; preserves original shop indexes. |

## Verified with synthetic data

- The prior CI run [51025097040](https://github.com/deneal2005/Copera/actions/runs/51025097040) passed frontend helpers, Compose/image build, isolated backend tests, backup/restore and rootless HTTP runtime verification. Its browser test failed at desktop platform overflow, so that run is **not** release approval. The subsequent candidate must pass its own CI, including the actual Chrome workflow.
- Backend unit/integration coverage includes: 1/2/4-up PDF imposition and previews, duplex/copy counting, per-copy binding and staff finishing confirmation, draft replacement, quote changes, lost-response recovery, order idempotency, payment/refunds/webhook signatures, login and password rotation, CSRF, role/tenant boundaries, agent pairing/revocation and uncertain-spool results, retention, policy startup checks and backups. See tests/ and workflow logs for precise assertions.
- Cross-shop metrics test uses separate tenant data, dated/undated receipts, refunds, online/stale/suspended agents and asserts that no customer identifiers or device tokens are returned.
- One local isolated SQLite benchmark used 100 synthetic shops, 10,000 orders and 10,000 payments. Ten sequential analytics queries returned correct totals (median 14.8 ms, slowest 19.2 ms in that environment), integrity_check was OK, foreign_key_check returned zero violations. This is not an HTTP concurrency, capacity, latency SLA or production sizing test.
- Current local direct Python package versions match pinned requirements; pip check reported no broken requirements. Tracked filenames and common private-key/API-token patterns were reviewed; no matching credentials or tracked database file found. This is not a comprehensive secret-history scan.
- Reviewed maintainer advisories: [pypdf 6.21.4](https://github.com/py-pdf/pypdf/security/advisories/GHSA-mfr5-77xh-9j7h) fixes a PDF dictionary cloning loop; [Pillow 13.0.0 security release notes](https://github.com/python-pillow/Pillow/blob/main/docs/releasenotes/13.0.0.rst) document multiple parser fixes. Pins contain those fixes; this targeted review is not an all-advisory SBOM/CVE scan. Scan the exact runtime image, OS/Python packages and dependency tree before promotion.

## Readiness decisions

| Area | Candidate status | Live deployment gate |
|---|---|---|
| Customer order UI and print layout | Implemented and exercised on synthetic files | Usability checks on customers' Android/iOS browsers; real print output compared with preview |
| Shop owner/staff | Implemented and role-scoped | Onboarding, permissions and password recovery with actual shop personnel |
| Platform owner | Dedicated /platform; cross-shop directory, analytics, audit, suspend/reactivate, support workspace | Two-step sign-in turned on for every platform account; monitor privilege changes; a written check for approving new shops. No production user created here. |
| Shop isolation | Application-level shop_id and permission verification tested | External security review with two separate tenants and crafted/expired tokens; do not share privileged credentials |
| Database | SQLite migrations, transaction integrity, backup/restore and synthetic reporting | Persistent local disk, migration rehearsal, encryption at rest, backup and restore to separate staging host |
| Online payments | Signed/replay-aware flows tested with synthetic providers | Counter-only initially. Live Razorpay sandbox lifecycle + merchant-of-record and settlement review. Global keys only support one approved merchant shop, not multi-shop marketplace settlement. |
| Direct UPI | Paid to the shop's own UPI ID; staff confirm after checking their UPI app; claims never mark an order paid | A real small payment from several UPI apps at each pilot shop; staff trained not to trust screenshots |
| Printing | Manual workflow, secure agent pairing, bounded retries and physical confirmation | Actual Windows/Linux printer drivers, duplex, color, paper, multiple copies and binding tested at each pilot shop. No automatic binding claim. |
| Uploaded files | Format/size/dimension checks, private storage, limits, stripped worker env, retention | Separate least-privilege renderer/scanner with no network or secrets, customer-file malware scanning and OS spooler safety. Do not accept arbitrary public files until this is verified. |
| Hosting | Docker non-root, read-only root filesystem, loopback service, health endpoint, bounded workers | Real TLS reverse proxy, firewall/WAF/rate controls, secrets management, disk and operational monitoring, log access, backup drills and exact-image vulnerability scan |
| Privacy and policies | Draft trust centre and production startup checks | Actual entity, support and grievance contacts, separately reviewed approved policy HTML, data retention/rights process and legal review |
| SaaS billing | Plans, order and page limits, free first month, and administrator-recorded shop payments with a voidable ledger. Shop collections are kept separate from platform revenue | GST treatment and invoicing, refund terms, and a payment provider if charges should become automatic |
| Scale / HA | Single-process SQLite, app-enforced tenant isolation, private filesystem | Managed relational DB and object storage migration, distributed rate limits, job workers, load tests and disaster recovery before horizontal scale. Not compatible with direct DATABASE_URL substitution. |

## Connect infrastructure in this order

1. Deploy a **private staging** instance on a patched Linux VM with persistent encrypted disk. Use Docker Compose as documented; leave the public application offline until launch gates pass. Do not use the UI-preview worker for production.
2. Initialize database schema and first test shop locally. Use the server's interactive `manage.py create-super-admin` and unique strong credentials. Confirm the owner sees /platform, while shop staff cannot access it. Keep admin access restricted by a VPN or equivalent private access layer until MFA is implemented.
3. Configure private document volume, renderer isolation and malware scanning; rehearse restore and retention using synthetic files. Ensure the public URL, HTTPS and cookie configuration match. Set monitoring and alerts for disk, unavailable service, worker saturation, error rates, payment exceptions and agent health.
4. Test end-to-end with one real shop and controlled test files, counter-only. Verify manual printer workflow, physical sheets and binding; test optional print agent with actual hardware. Only then consider controlled public pilot after policy review.
5. Decide whether to retain single-host SQLite for a limited pilot or migrate towards managed PostgreSQL (e.g. a selected managed provider) and private object storage first. PostgreSQL requires deliberate schema/query/transaction and backup migration, row-isolation tests, connection lifecycle and storage abstraction. Do not point the SQLite code at a PostgreSQL URL or mount the database on a network filesystem.
6. Integrate real online payments, payouts/fees and platform billing only after business and provider decisions. Keep secrets in the host or provider's secure secret manager, never in chat or git.
7. Before broader launch, complete current image dependency/OS scans, external penetration testing, accessibility and mobile testing, representative simultaneous traffic/load tests, MFA, recovery/incident drills and rollback practice. Record pass/fail evidence and launch decision.

**Recommendation:** start private staging infrastructure now. Do not expose broad public uploads, real-money marketplace transactions or a fleet of shops until the remaining gates have been closed. Main production branch is unchanged.
