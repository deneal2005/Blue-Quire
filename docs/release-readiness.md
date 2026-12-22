# Blue Quire production-readiness candidate

This branch prepares Blue Quire for a controlled real-world pilot. It is not a claim of certification, legal compliance, a successful production deployment, or production load capacity. The default branch is not modified by this production candidate; newer source features are selectively integrated while preserving the upgraded design.

## What is improved

| Area | Candidate implementation |
| --- | --- |
| Customer and operator experience | Responsive Blue Quire identity; improved order, quote, payment and private tracking flow; role-aware counter dashboard with grouped navigation, prioritized work lanes, mobile ticket register, queue filtering, readable order details, and clear loading/error/empty states. |
| Price and order integrity | Server-priced quotes; reject changed quote terms rather than silently creating a different order; atomic idempotency and duplicate-order safeguards; confirmed payment distinct from a pending attempt. |
| Payment safety | Signed callbacks/webhooks; provider amount and currency checks; bounded, replay-aware attempt/refund handling; production single-merchant shop guard for global Razorpay credentials; counter-only default. |
| Authentication and tenancy | Session and CSRF checks; tenant and permission enforcement; rate/abuse limits; safer password and session lifecycle, request framing, trusted proxy controls, headers and logging; approval of new shops; one-use reset links; optional two-step sign-in. |
| Print operation | PDF page composition (1/2/4 source pages per printed side), live previews, correct simplex/duplex sheet counts, copy-safe blank backs, manual approval and optional paired agent; local spooler acceptance separated from physical staff confirmation; uncertainty/retry guards; printed status does not assert the customer collected the order. |
| Documents and retention | Validated 30 MiB per-file uploads with bounded concurrent transfers, private draft replacement, aggregate/shop quotas and private storage; trusted PDF parser in production; expiration of drafts and carefully bounded abandoned-order cleanup; configured terminal-file deletion. |
| Transparency | Trust centre with privacy, service terms, refund/cancellation, acceptable-use and support sections. Operator identity, separately reviewed final policy HTML, and explicit approval are production startup gates. |
| Infrastructure | Non-root container, bounded resources, loopback service binding behind a TLS reverse proxy, health checks, CI, complete backup/verify/isolated restore tools and offline recovery. |

## Before any live orders

1. **Operator and seller identity.** Identify the actual legal entity, physical address and designated grievance/support contacts; verify seller identity and actual service prices. Review the [legal launch register](legal-launch-review.md), including applicable Indian consumer/online commerce and privacy rules. Finalise and install a separate reviewed legal-policy.html, configure its path, and only then set policy approval. Do not use the draft text as a claim of legal compliance.
2. **Merchant-of-record.** Begin counter-only with one known print shop. Configure online payment only after obtaining the provider's test account, identifying payee/settlement responsibilities, confirming appropriate contracts and reconciling test captures/refunds and webhooks. The global credentials are restricted to one approved shop, not a marketplace payout integration.
3. **Hosting.** Build the pinned runtime image, configure HTTPS with an actual domain and trusted reverse proxy, stage a single-instance persistent database and private document volume, then validate resource quotas under representative load. Use the [deployment guide](deployment.md). Do not run multiple replicas on a shared SQLite database.
4. **Device and document safety.** Verify an actual printer test page, selected pages, copies, side/orientation, color, paper capabilities and manual fallback at the shop. Isolate document decoding/optional conversion and locally spool only trusted, approved work; deploy antivirus/content scanning and appropriate local workstation controls before broad public intake. No application can guarantee files are malware-free from extension checks.
5. **Privacy operations.** Agree the actual retention period for documents and accounting/contact data, storage/backups, authorised processors, data requests and incident response. Terminal/self-abandoned document cleanup is not a complete customer data deletion/rights-management workflow. Do not publish real uploads or tracking tokens in screenshots or logs.
6. **Recovery and monitoring.** Schedule and encrypt protected offline backups; perform a full isolated restore from the same database/document snapshot. Reconcile payment-provider and printer side effects before reconnecting restored services. Assign an operator to alert triage and monitor readiness, disk/storage quotas, worker saturation, gateway and agent failures. See [operations](operations.md).
7. **Independent checks.** Complete human cross-device accessibility and usability checks, production load tests and external security review. Do not assert certifications, PCI compliance or legal approval based on automated checks. MFA and automated email/SMS recovery/notifications need additional verified provider/identity integration. The pilot can use offline operator-controlled account recovery.

## Acceptance tests

- Customer opens correct QR/shop URL, uploads benign PDF/image, configures pages and copies, verifies 1/2/4-up live preview and simplex/duplex physical sheet pricing, confirms a server quote, and gets exactly one private ticket. Check odd duplex copies, replaced-file rollback, transparent-image printing, and authenticated preview access. A changed price or document requires another review. A different tenant cannot access this ticket/document. Reload/retry is safe.
- Cash receipt, refund, daily gross/net totals and CSV use correct transaction timestamps and shop timezone. Razorpay sandbox only, not real funds.
- Staff permissions govern view, edit, download, price and administration operations; suspended shop/device does not receive new work; signed-in account can change credentials safely.
- Print flow distinguishes new, spooled, uncertain and physically printed. The current interface does not assert customer collection from print completion; a distinct pickup acknowledgement is a future operational feature. Hardware capabilities and uncertainty handling must be tested, never assumed.
- Age dummy expired drafts, safely abandoned unpaid orders, and terminal/paid/active work; verify expected private-byte cleanup while preserving necessary records.
- Back up the isolated dummy database and files with writers stopped, verify integrity, restore to an unused directory, confirm matching file references and row totals, and reject a damaged snapshot.

Run `python3 -m unittest discover -s tests -v` and `node --check static/app.js`. If Node is available run `node tests/frontend.test.cjs` for dependency-free frontend assertions. GitHub workflow also tests a non-root runtime image, HTTP smoke endpoints, complete backup/restore, and a real Chrome customer/admin flow on the specified branch/PR.

## Verification boundaries

The cloud task uses synthetic isolated test data, not customer files, live payments or real printers. The first integrated print-layout commit passed the GitHub Actions [Docker, isolated tests, backup/restore, runtime and HTTP checks](https://github.com/deneal2005/Copera/actions/runs/51004744997). Local headless Chromium and Docker were unavailable; the hosted CI browser smoke now exercises the real customer upload, layout preview, checkout and admin navigation on a synthetic loopback shop. Verify the matching final commit’s workflow result before release rather than assuming it from an earlier run. Real printer/driver behavior, payment gateway sandbox, human policy approval and stronger untrusted-renderer isolation remain explicit release gates.
