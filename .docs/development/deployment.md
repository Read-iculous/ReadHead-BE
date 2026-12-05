# Production Deployment Guide

> **Status**: No production deployment exists in the MVP, and no default admin account is created automatically (see `implementation-status.md`). This guide documents the intended production procedure derived from the local setup and existing tooling; it is not a claim that production hosting has been exercised.

## 1. Build & Run (Dockerfile + Runtime Environment)

The API is packaged using the repository root `Dockerfile`; environment configuration is supplied **at runtime**, never baked into the image, and database migrations run **separately** from the application container (same contract as local setup — see `setup.md`).

1. Build the image once per release tag:
   ```bash
   docker build -t readhead-be:<version> .
   ```
2. Supply configuration at runtime via environment variables (`DATABASE_URL`, `REDIS_URL`, `JWT_SECRET_KEY`, `ENCRYPTION_MASTER_KEYS`, `CURRENT_KEY_VERSION`, `RESEND_API_KEY`, `MAIL_FROM_ADDRESS`, `APP_BASE_URL`, ports — full registry in `.docs/technical/environment-variables.md`). Do not copy a `.env` file into the image; the local `.env` is git-ignored development material.
   - **Note (BE-19, implemented 2026-11-29)**: the email variables (`RESEND_API_KEY`, `MAIL_FROM_ADDRESS`, `APP_BASE_URL`, `VERIFICATION_TOKEN_TTL_HOURS`, `PASSWORD_RESET_TOKEN_TTL_MINUTES`, `VERIFICATION_RESEND_LIMIT_PER_HOUR`) are now read by `config.py`; with an empty `RESEND_API_KEY` registration still succeeds but `verification_email_sent` is `false` and verification cannot complete.
3. Run migrations as a separate, one-off step against the target database before (or while) the new version serves traffic:
   ```bash
   alembic upgrade head
   ```
4. Start the container:
   ```bash
   docker run -d --name readhead-be --env-file /secure/path/prod.env -p 8000:8000 readhead-be:<version>
   ```
   Multiple workers may run the same image; every worker must receive the **same** `ENCRYPTION_MASTER_KEYS` keyring (see the Zero-Downtime Rotation Runbook in `commands.md`).
5. Bootstrap the initial administrator via CLI, once, with server-level access (ADR-019 — there is deliberately no role-promotion API):
   ```bash
   python -m app.cli.create_admin --email admin@readhead.io --password "SecureAdminPassword123!"
   ```

## 2. Secrets Management

- All secrets live in environment variables provided by the deployment platform's secret store (or an equivalent runtime `--env-file` with restrictive permissions). **No secret is ever committed** to the repository; the committed `.env.example` contains placeholders only.
- `ENCRYPTION_MASTER_KEYS` is the highest-value secret: it decrypts every stored BYOK key. Distribute it only to API workers and maintenance processes, rotate exclusively via the Zero-Downtime Rotation Runbook in `commands.md`, and pair every backup with the key versions it needs (Backup & Restore Runbook, `commands.md`).
- Database/Redis credentials, the JWT secret and `RESEND_API_KEY` follow the same rule: injected at runtime, never logged (`FR-OPS-03`), never echoed in error responses or issue reports. (`RESEND_API_KEY` — Live since BE-19; the email-variable registry is in `.docs/technical/environment-variables.md`.)
- If a secret is suspected to be leaked, rotate it (keys via the rotation runbook; DB/Redis credentials via the provider) and revoke user sessions where the exposure implies account access.

## 3. Rollback Deployment

1. Keep the previous release image (`readhead-be:<previous>`) available on the host until the new version has passed the health checks in §4.
2. Schema migrations are **forward-only in practice**: a rollback redeploys the previous image, but the database usually stays at the new revision. This is safe for all current additive migrations (`0004`–`0008` are new tables/columns/indexes the old code simply ignores); a genuinely destructive migration (e.g. `0007` column drop) must not be rolled back after it is applied — restore from backup instead (Backup & Restore Runbook).
3. Roll back the container:
   ```bash
   docker stop readhead-be && docker rm readhead-be
   docker run -d --name readhead-be --env-file /secure/path/prod.env -p 8000:8000 readhead-be:<previous>
   ```
4. Confirm the rolled-back workers can still read the current schema (`alembic current` unchanged) and that health checks pass (§4). Never remove an encryption key version still referenced by stored records, even after rollback.

## 4. Post-Deploy Health Checks

- **Readiness**: `GET /api/v1/health` (§1.1) must return `200 OK` with `status: "healthy"` — PostgreSQL is mandatory; `status: "degraded"` (Redis down) means the instance may serve but investigate before proceeding.
- **Liveness**: `GET /api/v1/health/live` (§1.2) returns for each running container; the orchestrator (or process supervisor) should restart instances on failure.
- **Functional smoke**: one authenticated request against a non-AI endpoint (e.g. `GET /users/me`) and, where credentials allow, `GET /admin/telemetry` with an admin account.
- **Migration check**: `alembic current` on the production database equals the expected head revision for the deployed release.
- Monitoring scope in the MVP is deliberately limited to these health probes plus admin telemetry (§9.1): APM agents, Prometheus exporters and alerting pipelines are out of scope (SYS-FUN-062; OpsCon out-of-scope).

## 5. Zero-Downtime Notes

- Rolling deploys rely on the shared PostgreSQL/Redis state, so workers of the old and new version may run concurrently only when both tolerate the same schema — keep additive migrations separate from code that uses them (deploy schema first, code second).
- Encryption key changes are **not** a deploy event: they follow the Zero-Downtime Rotation Runbook in `commands.md` (dual keyring → writer switch → batch re-encryption → verification), independent of image releases.
- For data-level rollback and host loss, use the Backup & Restore Runbook in `commands.md` (RTO/RPO targets are placeholders pending approval).

## 6. SSE in Production Topology (added 2026-11-29)

- **Reverse proxy must disable response buffering**: an SSE stream must not be buffered by the edge. Set `X-Accel-Buffering: no` (nginx) or the equivalent (`proxy_buffering off;`, or the matching setting for your proxy/CDN) for streaming routes; otherwise tokens arrive in large bursts or not at all until the stream ends.
- **Proxy read timeout must exceed 180 seconds**: the maximum SSE stream duration is 180 seconds, so proxy read/idle timeouts must be configured strictly above that value (`proxy_read_timeout` > 180s on nginx, or equivalent), including any intermediate LB. A shorter timeout silently truncates valid streams mid-flight.
- **Heartbeats vs LB idle detection**: the backend emits a heartbeat every 8 seconds on open streams. Load-balancer health checks and idle-timeout policies must NOT count a stream that is still receiving heartbeats as idle — treat active heartbeat traffic as liveness for as long as the stream runs (bounded by the 180 s maximum).
- **Rolling deploy: graceful shutdown drain (SIGTERM)**:
  1. On `SIGTERM` the process stops accepting NEW stream requests immediately (admission refuses while draining) but lets already-running streams continue up to a **grace period (proposed: 30 seconds)** before force-closing them.
  2. When the grace period expires, open streams are closed without a terminal `done` event — clients observe a **silent disconnect** and must **retry from the beginning** of the request (no resume semantics in the MVP). This matches the FE retry contract in FE ADR-09: silent disconnect → client re-issues the full request; partial text saved under the standard-mode interruption rules (ISSUE-001) is treated as conversation history, not as a resumable stream.
- **Worker/stream-slot accounting (added BE-31)**: stream admission runs entirely in Redis, not in process memory — a per-user sorted set `active_streams:{user_id}` holds one member per live stream (score = slot lease expiry), and a per-conversation key `conversation_stream:{user_id}:{cid}` guards the binding. Each running worker only accounts for the slots it holds; because admission and cleanup go through Redis, streams may be served by any worker behind the LB and a crashed worker's slots self-expire (30 s lease TTL, renewed every 8 s by the in-stream heartbeat; the set itself expires after 35 s). No shared worker state or sticky session is required; sizing is N workers × max 2 slots per user, bounded only by the per-user limit below.
- **Max 2 concurrent streams per user (added BE-31)**: admission refuses a third simultaneous stream for the same user with `429 STREAM_CONCURRENCY_EXCEEDED` and `Retry-After: 30` (the slot lease TTL) — the same code path also returns `409 CONVERSATION_BUSY` when the contended slot is the same conversation's binding. A slot frees within 30 s of the stream ending or the worker dying (heartbeat renewal lapses), so a client that retries after the advertised window is admitted without operator intervention. During SIGTERM drain, released slots free up exactly like naturally finished streams; no extra accounting is needed.

## 7. Deployment Hardening (ISSUE-038)

Per `.docs/knowledge/known-issues.md` ISSUE-038, the following are **deployment responsibilities, not application code**:

- **Request body size (413)**: configure a total body-size limit at the reverse proxy (`client_max_body_size` on nginx or equivalent) so oversized payloads are rejected with `413` before reaching ASGI. The application bounds per-field sizes only; a full-body 413 guard does not exist in app code.
- **Proxy headers**: run Uvicorn with `--proxy-headers --forwarded-allow-ips=<trusted proxies>` (Dockerfile command or uvicorn config) so public auth rate limiting uses the real client address instead of the proxy's IP — without this, every client shares one rate bucket.
- **WAF / network-layer filtering**: volumetric DDoS and similar network-layer attacks are outside the in-process/Redis limiter's reach; consider a CDN/WAF or infrastructure-level filtering. This is a deployment-layer decision and remains outside the application boundary.


## 8. Maintenance Jobs Cron Runbook (BE-30, ADR-020)

Three idempotent bounded-batch cleanup jobs ship in `app/cli/maintenance.py`. Each deletes only rows past its documented threshold, never holds a transaction longer than one batch (default 5,000 rows per statement via `ctid` subselects), and is **safe to re-run** - a second immediate run affects 0 rows. All commands run from the backend image/container with the normal `DATABASE_URL`/`REDIS_URL` environment.

| Job | Command | Policy | Suggested cron (off-peak) |
|---|---|---|---|
| Expired email tokens | `python -m app.cli.maintenance purge-email-tokens` | Deletes rows past `expires_at`, plus consumed rows older than the 7-day grace window | Daily 03:30 UTC |
| Admin audit trail | `python -m app.cli.maintenance purge-audit-logs` | Deletes `admin_audit_logs` rows older than **90 days** (ADR-020) | Daily 03:40 UTC |
| Telemetry buckets | `python -m app.cli.maintenance purge-telemetry-buckets` | Deletes `metrics:{minute}` Redis keys older than **31 days** (the middleware TTL is the primary mechanism; this sweep corrects drift) | Daily 03:50 UTC |
| Everything | `python -m app.cli.maintenance all` | Runs all three with their default windows | Alternative single daily entry, 04:00 UTC |

- **Flags**: `--retention-days` (audit default 90, telemetry default 31), `--grace-days` (consumed-token grace, default 7), `--batch-size` (default 5,000; `MAINTENANCE_BATCH_SIZE`, `AUDIT_RETENTION_DAYS`, `TELEMETRY_RETENTION_DAYS`, `TOKEN_GRACE_DAYS` environment variables provide the defaults). Each run prints one `rows affected` / `keys affected` line per job - capture it in the scheduler log.
- **Example crontab** (inside the backend container's host or a scheduler sidecar):
  ```
  30 3 * * * docker compose -f /srv/readhead/compose.yaml exec -T backend python -m app.cli.maintenance purge-email-tokens
  40 3 * * * docker compose -f /srv/readhead/compose.yaml exec -T backend python -m app.cli.maintenance purge-audit-logs
  50 3 * * * docker compose -f /srv/readhead/compose.yaml exec -T backend python -m app.cli.maintenance purge-telemetry-buckets
  ```
- **Idempotency & load**: jobs delete only past-threshold rows in bounded batches, so concurrent request-path queries are never blocked beyond a single batch transaction. Overlapping schedule entries (or a missed run followed by a catch-up run) are harmless.
