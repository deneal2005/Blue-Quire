# Speed, safety and running it day to day

## How it is built

One Python server (standard library HTTP, no framework) serves plain JavaScript pages and a JSON API. Records and files are
in PostgreSQL when `SMX_DATABASE_URL` is set, otherwise in SQLite and a local folder. The server keeps no state of its own that
matters, so several copies can run at once. Print jobs are a queue in the database that each shop's Print Agent reads.

## Measurements

`python tests/load.py --seconds 3`: a temporary shop with 20,000 past orders, 16 users at once, everything on one 4-core
test machine. **These are not production numbers** and say nothing about thousands of simultaneous users.

| PostgreSQL | Before: per second, P50 / P95 / P99 ms | After |
| --- | --- | --- |
| Shop dashboard | 11.5; 1296 / 1843 / 2064 | 79.4; 195 / 287 / 307 |
| Order search | 40.8; 161 / 1994 / 2049 | 106.3; 143 / 238 / 286 |
| Order list | 249; 63 / 91 / 102 | 246; 64 / 88 / 97 |
| Whole order placed | 11.4; 747 / 3412 / 3715 | 13.3; 1169 / 1278 / 1417 |
| Preview seen before, 6 users | 1.1, and 1,515 requests refused as busy | 445; 8 / 17 / 20, none refused |

| SQLite | Before | After |
| --- | --- | --- |
| Shop dashboard | 0.7; 20862 / 21375 / 21375 | 58.7; 268 / 410 / 536 |
| Order search | 37.3; 422 / 541 / 595 | 78.4; 195 / 300 / 342 |
| Order list | 25.3; 642 / 720 / 783 | 129.8; 125 / 160 / 175 |
| Whole order placed | 12.8; 285 / 3878 / 4120 | 12.6; 731 / 3401 / 3751 |

- A preview nobody has seen yet still takes 0.6–0.9 s. With six people asking at once the old code refused 15 of 18;
  now all 18 finish, the slowest after about 6 s.
- A customer's first visit downloads 44 KB instead of about 96 KB (both compressed). Later visits reuse the files.
- **Known limit:** on PostgreSQL every change takes one shared lock, so all shops together place about 13 orders a second here.
  Going further means a lock per shop, which changes the core of the app and needs its own review and tests.

## What to watch

- `/api/live` answers when the process runs. `/api/health` also asks the database. Point an uptime monitor at `/api/health`.
- Logs are one JSON object per line: time, level, request id, method, route without ids, status and `duration_ms`. No names, tickets or tokens.
- `python manage.py latency < app.log` prints P50, P95 and P99 for every route. Vercel's free plan keeps logs for one hour only.
- No error tracker, alerting service or tracing collector is connected. Each needs an account.

## Backup and restore on PostgreSQL

Supabase's free plan makes no automatic backups. Both commands need the PostgreSQL client tools, the server's version or newer.
Set `SMX_DATABASE_URL` privately, using Supabase's **session** pooler (port 5432).

```sh
python manage.py backup-postgres --output /secure/blue-quire-2026-01-31.dump   # safe while the site runs
python manage.py restore-postgres --input /secure/blue-quire-2026-01-31.dump   # only into a new, empty database
```

The file holds customer documents: keep it encrypted and off the server. Prepare a new database with a login whose `search_path`
is `blue_quire`, restore, check it, then point `SMX_DATABASE_URL` at it and redeploy. Repeat this drill regularly.
The drill was run on a local PostgreSQL 16: every restored row and file matched. It has not been run against Supabase.

## Going back to an older release

Use Vercel's Instant Rollback. Migration 009 only adds indexes, so older code runs with it. **Exception:** passwords are now
stored with Argon2id, and a release from before this change cannot read them. Anyone who signed in since would need a password reset.

## Asked for, and deliberately not built

| Item | Why |
| --- | --- |
| Redis | A paid or extra service. Rate limits are already shared through the database, and files, previews and shop pages have caches with their own expiry. |
| OpenTelemetry | There is nowhere to send traces yet. The JSON logs already give request ids and times. |
| Circuit breakers | The only outside service is Razorpay, off on the hosted site, and it already has a timeout. |
| Load balancer, auto-scaling, CDN | Vercel provides them. |
| More job queues | Printing is already queued. Nothing else runs in the background. |
| Cursor paging | Page numbers with an index are fast at the sizes measured. |
| Optimistic orders and payments | Money and tickets must be confirmed by the server first. Marking an alert as read is optimistic, with undo. |
