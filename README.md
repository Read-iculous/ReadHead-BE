# ReadHead-BE

Hướng dẫn tiếng Việt từ backend đến extension: [Cài đặt và sử dụng ReadHead](../ReadHead-FE/.docs/huong-dan-cai-dat-va-su-dung.md). Luồng hiện tại dùng User ID local, không login/token.

Async FastAPI backend for the Intelligent Reading Assistant Chrome extension. Provides session-based JWT/OAuth login, AES-256-GCM BYOK storage, reading data, source-grounded AI streaming, comprehension quizzes, cross-device sync and administrator APIs.

## Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

The current default is User-ID-only local development (`DEV_USER_ID_AUTH_ENABLED=true`). Set generated `ENCRYPTION_MASTER_KEY` in `.env`; `JWT_SECRET_KEY` is only required if restoring legacy JWT mode. Then:

```bash
docker compose up -d
alembic upgrade head
uvicorn app.main:app --reload --port 8000 --no-access-log
```

- Swagger: <http://localhost:8000/docs>
- Readiness: <http://localhost:8000/api/v1/health>
- Liveness: <http://localhost:8000/api/v1/health/live>

If ports are occupied, set `POSTGRES_PORT` / `REDIS_PORT` and change the ports in `DATABASE_URL` / `REDIS_URL` to match. Docker Compose starts only this project's PostgreSQL and Redis. The API runs separately.

Run `python -m app.cli.create_dev_user`, copy its `user_id`, and supply `X-User-ID` on requests/Swagger. No login/token/refresh is used. Add your own provider key through `/api/v1/api-keys` before using AI. Legacy JWT/OAuth routes are not registered in this mode; restore them explicitly with `DEV_USER_ID_AUTH_ENABLED=false`, a valid JWT secret and a server restart. Provider/model availability is controlled by the upstream account; model IDs in the specification are initial defaults and may require updating in user settings.

## Operations

```bash
python -m app.cli.create_admin --email admin@example.com
python -m app.cli.rotate_keys --old-version v1 --new-version v2
python -m app.cli.purge_tombstones --days 30
```

Read the keyring rollout procedure in [.docs/development/commands.md](.docs/development/commands.md) before rotating keys. Schema is changed only by Alembic, never by application startup.

A `Dockerfile` is included for the API. Provide environment variables at runtime; container builds exclude `.env` and the API image does not start or migrate databases automatically.

## Implementation and verification

The backend implementation covers BE-01–BE-33 (BE-17 automated tests/coverage targets remain explicitly deferred by the user; BE-33 is the performance harness + AI evaluation assets). Focused review regressions run with `python -m pytest tests/ -q`; a Redis integration check is opt-in. Real provider calls and OAuth require configured accounts; see `.docs/development/e2e-scenarios.md` for the manual full-system checklist and `.docs/development/implementation-status.md` for the per-task status.

To run all current automated tests against disposable PostgreSQL/Redis containers:

```bash
python tests/run_integration.py --report-dir /tmp/readhead-integration-report
```

The runner applies the existing migrations, executes the suite, saves pytest/JUnit/coverage reports, and stops only its own containers. AI/OAuth upstream HTTP responses are synthetic fixtures; the installed SDKs, authentication, business services and database/cache operations are real. Normal `pytest` skips these database tests unless explicitly enabled with disposable storage configuration. This verifies local behavior and error handling; successful real AI calls and OAuth consent/login still require live test credentials.

For an opt-in browser/database check, install `playwright` in the development environment and start the current source with `uvicorn app.main:app --host 127.0.0.1 --port 18000` in another terminal. With Chrome installed:

```bash
python -m pip install playwright
python tests/manual/verify_swagger_database.py --report-dir /tmp/readhead-swagger-check
```

This uses real Swagger **Try it out / Execute** buttons, actual HTTP requests, and independent PostgreSQL queries. It creates disposable accounts, checks committed changes, and deletes its own accounts. It also needs an available allowed `http://localhost:<port>` origin in `CORS_ORIGINS` for its temporary CORS fixture server. Reports and screenshots exclude passwords/tokens; a conversation is explicitly seeded as a database fixture, without pretending to be real AI output. Use a local development environment only.

See [.docs/development/implementation-status.md](.docs/development/implementation-status.md) for the current status and verification limits.


## Local extension without token authentication

For the owner-requested basic extension only, set `ENVIRONMENT=development` and `DEV_USER_ID_AUTH_ENABLED=true`, apply migrations, then run `python -m app.cli.create_dev_user`. Paste its `user_id` into the extension; requests use `X-User-ID`. Keep Uvicorn bound to `127.0.0.1`: anyone knowing an ID can act as that user in this mode. Default is now true for the development workflow; non-development startup rejects it. Legacy JWT/OAuth source is retained but its routes and Bearer dependency are disabled in this mode. Set false and restart to restore the old flow. No new database schema is required.

### Named profile onboarding for shared testing

The extension can now create a normal user directly with `POST /api/v1/profiles` (`full_name`, optional setup UUID), and remembers the selected backend address and profile ID across browser restarts. New users do not need the create_dev_user CLI. Display names are not unique login credentials: all business requests still use X-User-ID, and there is no name-lookup endpoint. The route is development/User-ID-only and IP-limited; the legacy mode remains unchanged. See [the endpoint contract](.docs/api/endpoints.md#named-profile-onboarding-2026-12-05) and [sharing/onboarding guide](../ReadHead-FE/.docs/development/shared-backend-and-onboarding.md). The current local process remains bound to loopback; no public deployment has been performed.
