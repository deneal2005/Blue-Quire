# Scaling & Infrastructure Architecture

This document clarifies what the Blue Quire repository implements directly versus what requires external cloud/container orchestration for high-scale production deployments.

## Implemented in Application Code
- **Stateless HTTP Workers:** Authentication (`sessions` table + SHA-256 cookie tokens + `last_seen_at`), distributed rate limits (`RedisRateLimiter` Lua sliding window), shared cache (`CACHE` in Redis with `_LocalTTLCache` circuit-breaker fallback), and background job leadership (`acquire_leader_lock`) allow multiple stateless HTTP containers to run concurrently without in-memory session pinning.
- **PostgreSQL Connection Pooling & Timeouts:** `smarth_xerox/postgres.py` provides a bounded thread-safe `Pool` (`SMX_DB_POOL_MAX`, `SMX_DB_POOL_IDLE`) and per-statement timeouts (`SMX_DB_STATEMENT_TIMEOUT_MS`). SQLite dev/single-host mode uses a thread-safe WAL connection pool (`SMX_DB_POOL_MAX`).
- **Asynchronous Worker Separation:** `manage.py worker` runs heavy/deferred tasks (`prepare_order_pdfs`, `retention_cleanup`) out-of-band using Redis lists or the `background_jobs` SQL table with retry backoff and dead-letter handling. Set `SMX_INLINE_WORKER=false` on web instances when running dedicated workers.
- **Health & Graceful Drain:** `/api/health/live` confirms process liveness; `/api/health/ready` fails closed with HTTP 503 during shutdown drain (`SIGTERM`/`SIGINT`), missing schema/storage, or unreachable database.
- **CDN & Static Asset Optimization:** Static JS/CSS/WebP responses include `ETag`, `304 Not Modified`, Brotli/Gzip compression, `?v=...` `immutable` headers, and `SMX_CDN_BASE_URL` CSP allowlisting.

## External Infrastructure Required for Auto-Scaling & High Traffic
The codebase prepares stateless boundaries, **not** managed cloud clusters. Scaling to heavy production workloads or millions of users requires external provisioning and load testing on the target stack:
1. **Container Orchestrator / Auto-Scaling:** Run behind Kubernetes HPA, AWS ECS Target Tracking, or Swarm scaling `app` replicas on CPU (>=70%) or P95 latency (`blue_quire_http_latency_ms`), and `worker` replicas on `blue_quire_jobs_queued`.
2. **Managed PostgreSQL + Read Replicas + PgBouncer:** Replace container-local Postgres in `compose.prod.yaml` with managed primary/standby HA PostgreSQL and transaction pooling (`PgBouncer`).
3. **Managed Redis Cluster / Sentinel:** Required for high availability of shared cache, distributed sliding-window rate limits, and worker queues across Availability Zones.
4. **Object Storage Migration for Multi-Region Scale:** Currently PostgreSQL stores document bytes in `document_files` (`BYTEA`) and SQLite stores them on local filesystem. Multi-million-user scale requires migrating document blob storage to S3/GCS-compatible object storage with pre-signed transfers rather than storing large PDF blobs inside relational rows.
5. **CDN & Edge WAF:** Configure Cloudflare / CloudFront / Fastly in front of `deploy/nginx/blue-quire.conf` with TLS termination, `/static/*` edge caching, and DDoS rate limiting.
6. **External Observability Collectors:** Point `OTEL_EXPORTER_OTLP_ENDPOINT` to an OTel Collector, scrape `/api/metrics` with Prometheus using `deploy/monitoring/alerts.yml`, and configure Alertmanager + PagerDuty/Slack via `SMX_ALERT_WEBHOOK_URL`.
