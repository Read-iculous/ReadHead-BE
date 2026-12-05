# Local Development Setup Guide

> Current local User-ID workflow: follow the Vietnamese [installation and usage guide](../../../ReadHead-FE/.docs/huong-dan-cai-dat-va-su-dung.md) for complete setup. JWT/OAuth login is disabled in the default development mode; create a profile with `python -m app.cli.create_dev_user`.

## 1. Prerequisites
- **Python**: Version 3.10, 3.11, or 3.12 installed.
- **PostgreSQL**: Version 15+ running locally (e.g., standard PostgreSQL service or Docker container).
- **Git**: Installed and configured.

---

## 2. Step-by-Step Environment Setup

### Step 2.1: Clone & Create Virtual Environment
```bash
# In the project root
python3 -m venv .venv

# Activate virtual environment
# On Windows (PowerShell):
.\.venv\Scripts\Activate.ps1
# On Linux/macOS:
source .venv/bin/activate
```

### Step 2.2: Install Dependencies
```bash
pip install --upgrade pip
pip install -r requirements.txt
pip install -r requirements-dev.txt
```

### Step 2.3: Configure Environment Variables
Copy `.env.example` to `.env`:
```bash
cp .env.example .env
```
Generate an AES-256-GCM master key for `ENCRYPTION_MASTER_KEY`:
```bash
python -c "import secrets, base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
```
Paste the generated string into your `.env` file along with your local PostgreSQL and Redis credentials.

### Step 2.4: Prepare Database & Redis Services
Start PostgreSQL 15 and Redis 7 in one command via Docker Compose:
```bash
docker compose up -d
```
Verify containers are healthy:
```bash
docker compose ps
```
Apply database migrations via Alembic:
```bash
alembic upgrade head
```

*(Alternative without Docker)*:
- PostgreSQL: `CREATE DATABASE readhead_db;`
- Redis: `sudo systemctl start redis-server` (or local Windows Redis service)

### Step 2.5: Bootstrap Initial Super Admin (Optional for Admin Portal)
Create the initial administrator account:
```bash
python -m app.cli.create_admin --email admin@readhead.io --password "SecureAdminPassword123!"
```

### Step 2.6: Start the Development Server
```bash
uvicorn app.main:app --reload --port 8000
```
Open interactive API docs in your browser:
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`

If standard service ports are occupied, set `POSTGRES_PORT`/`REDIS_PORT` and update the URL ports in `.env` before `docker compose up -d`. The API can also be packaged using the root `Dockerfile`; supply environment configuration at runtime and run migrations separately. Focused regressions and opt-in Redis / Chrome Swagger / PostgreSQL checks are available; the full integration/error suite remains incomplete. Consult `implementation-status.md` and the README for commands and verified scope.
