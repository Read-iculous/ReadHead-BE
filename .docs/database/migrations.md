# Database Migrations

## 1. Migration Strategy with Alembic
ReadHead-BE uses **Alembic** to manage all PostgreSQL schema evolutions.

### Golden Rules
1. **Never edit an existing applied migration**: Once merged and applied to staging or production, migration revisions are immutable. Create a new revision to alter or roll back changes.
2. **Always test both Upgrade and Downgrade**: Every migration script must implement a reversible `downgrade()` function and be tested locally via `alembic downgrade -1`.
3. **Synchronize ORM Models first**: Always update `app/models/` classes before running `alembic revision --autogenerate`.

---

## 2. Standard Migration Workflow

```bash
# 1. Update ORM models in app/models/
# 2. Generate a new revision
alembic revision --autogenerate -m "create_initial_schema"

# 3. Review the generated file in alembic/versions/
# 4. Apply migration to the database
alembic upgrade head

# 5. Verify current database head
alembic current
```

---

## 3. Migration Log

| Revision ID | Description | Impacted Tables | Status |
|---|---|---|---|
| `0001_initial_schema` | Full initial schema across all 12 core tables (`users`, `oauth_accounts`, `auth_sessions`, `refresh_tokens`, `user_api_keys`, `user_settings`, `conversations`, `messages`, `reading_history`, `highlights`, `quiz_records`, `ai_feedback`) including session lifecycle/revocation fields, `users.sync_clock`, `role`, `status`, and sync indexes. | All 12 tables | Implemented; applied locally |
| `0002_domain_blacklist` | Add PostgreSQL GIN index on `user_settings.blacklisted_domains` for high-speed domain matching. | `user_settings` | Implemented; applied locally |
| `0003_highlight_url_digest` | Replace full URL index with bounded digest expression and exact URL filtering. | `highlights` | Upgrade/downgrade/upgrade verified on disposable PostgreSQL; apply to the project database with `alembic upgrade head` |
| `0004_nullable_default_provider` | Allow `user_settings.default_provider` to be NULL so `DELETE /api-keys/{provider}` can reset a matching default (endpoints §4.3, implemented 2026-11-29). Downgrade repoints NULL rows at `gemini` and restores NOT NULL. **Note**: this revision takes the next free number after the three applied revisions; the docs-only BE-19–BE-27 revisions are numbered `0005`–`0009` (renumbered 2026-11-29 to avoid colliding with this revision). | `user_settings` | Implemented; apply to the project database with `alembic upgrade head` |
| `0005_email_verification_tokens` | Add hashed-at-rest single-use token tables for mandatory email verification and password reset (SHA-256 hex digests of 256-bit URL-safe tokens; unique `token_hash`, `expires_at`, nullable `used_at`, indexes on `user_id` and `token_hash`, FK cascade to `users`). Note: the revision id is `0005_email_verification_tokens` (the documented `0005_add_email_verification_and_password_reset_tokens` exceeded the `alembic_version` varchar(32) column). | `email_verification_tokens`, `password_reset_tokens` | Implemented (BE-19, 2026-11-29); upgrade/downgrade/upgrade roundtrip passed |
| `0006_add_usage_daily` | Add the daily AI usage aggregate table (unique `[user_id, date, provider, model]`, upsert-increment counters for `request_count`, `input_tokens`, `output_tokens`; FK cascade to `users`). | `usage_daily` | Implemented (BE-20); `alembic upgrade head` / `downgrade -1` / `upgrade head` verified |
| `0007_add_ui_language` | Add `user_settings.ui_language` (VARCHAR(10) NOT NULL DEFAULT 'vi') — the extension UI language (`vi`/`en`), separate from `target_language`. Additive only; no backfill. | `user_settings` | Implemented (BE-21) |
| `0008_quiz_history` | Add `quiz_records.submitted_at` (TIMESTAMPTZ NULL) and `quiz_records.page_title` (VARCHAR(500) NULL); index `idx_quiz_records_user_score (user_id, score)`. `total_questions` stays derived from the `questions_payload` JSONB. | `quiz_records` | Implemented (BE-22) |
| `0010_drop_history_bookmark` | Drop the unused `reading_history.is_bookmarked` column (bookmarks are not a backend feature). Destructive-but-safe: the column is dropped with its default; no other table or index changes. Downgrade re-adds the column (`BOOLEAN NOT NULL DEFAULT FALSE`). Spec number `0008` was stale — `0008`/`0009` were taken by BE-22/BE-23. | `reading_history` | Implemented (BE-26, 2026-12-04) |
| `0011_admin_audit_and_user_search` | Add the `admin_audit_logs` table (UUID PK, `actor_user_id` FK users cascade, nullable `target_user_id` FK users set-null, `action` VARCHAR(50), `details` JSONB, nullable `request_id`, `created_at`; indexes `(actor_user_id, created_at DESC)` and `(target_user_id)`). Fully additive - new table only; the §9.2 `search` ILIKE parameter needs no schema change. Spec number `0009` was stale — taken by BE-23. | `admin_audit_logs` | Implemented (BE-27, 2026-12-04) |

Revisions are implemented in `alembic/versions/0001_initial_schema_create_all_twelve_tables.py` and `alembic/versions/0002_add_domain_blacklist_gin_idx.py`. Applied to the local project PostgreSQL instance on 2026-11-21; `alembic check` reports no metadata drift. The initial phase did not execute downgrade tests for these two revisions; the later `0003_highlight_url_digest` upgrade/downgrade verification is recorded below. Never edit an applied/shared revision to change schema; add a new revision instead.


## 2026-11-21 — Bound highlight URL index entries

- **Revision**: `0003_highlight_url_digest`, following `0002_domain_blacklist`.
- **File**: `alembic/versions/0003_bound_highlight_url_index.py`.
- **Change**: Replace `idx_highlights_user_url(user_id, page_url)` with `(user_id, md5(page_url))`. Highlight queries use digest equality plus full URL equality; stored URLs and ownership remain unchanged.
- **Reason**: Valid URLs up to 8,192 characters can exceed PostgreSQL B-tree entry limits when indexed in full, producing a database error on save.
- **Application**: Run `.venv/bin/alembic upgrade head` against the intended database before serving the updated application. Earlier revisions are unchanged.
- **Rollback**: Downgrade restores the old full-URL index. Export/remove URLs that cannot fit the old index before rollback; otherwise PostgreSQL rejects index creation and the migration transaction rolls back. The automated runner exercises upgrade → downgrade → upgrade on disposable storage before application tests; it does not attempt to fit new long URLs into the old index.


## Implemented — Email verification, password reset and usage tables (BE-19 / BE-20)

- **Revisions**: `0005_add_email_verification_and_password_reset_tokens`, then `0006_add_usage_daily` (BE-20 depends only on `0005` ordering, not its content).
- **Design**: Both token tables store exclusively SHA-256 hex digests of 256-bit URL-safe random tokens (`secrets.token_urlsafe(32)`); the plaintext token exists only inside the emailed verification/reset link and is never persisted, logged or echoed in responses. `expires_at` enforces the configured TTL (`VERIFICATION_TOKEN_TTL_HOURS` = 24h, `PASSWORD_RESET_TOKEN_TTL_MINUTES` = 30 minutes per ADR-021); `used_at` enforces single use.
- **Application**: Generate with `alembic revision --autogenerate` after adding the ORM models, review the generated file, and apply with `alembic upgrade head`. Both revisions are additive (new tables plus FK/indexes); downgrade drops only the created tables and must be tested with `alembic downgrade -1` before application.
- **Status**: Implemented — `0005_email_verification_tokens` shipped with BE-19, `0006_add_usage_daily` shipped with BE-20 (revision ids shortened to fit the `alembic_version` varchar(32)); both verified with `upgrade head` / `downgrade -1` / `upgrade head`.


## Implemented — `0007_add_ui_language` (BE-21, 2026-12-03)

- **Revision**: `0007_add_ui_language`, following `0006_add_usage_daily`.
- **Status**: Implemented — verified with `upgrade head` / `downgrade -1` / `upgrade head`.


## Implemented — `0008_quiz_history` (BE-22, 2026-12-03)

- **Revision**: `0008_quiz_history`, following `0007_add_ui_language`.
- **Design**: Two nullable columns on `quiz_records` (`submitted_at TIMESTAMPTZ NULL`, `page_title VARCHAR(500) NULL`) and one B-tree index `idx_quiz_records_user_score (user_id, score)` for stats aggregates (the `(user_id, created_at)` history index already exists from `0001_initial_schema`). No data backfill; `total_questions` stays derived from `questions_payload` JSONB — no new column.
- **Status**: Implemented — verified with `upgrade head` / `downgrade -1` / `upgrade head`.


## Personalization consent (BE-23, implemented 2026-12-04 — REMOVED 2026-12-18)

- **Status**: Removed (owner decision 2026-12-18 — migration `0019_drop_consent` drops `user_settings.personalization_consent`; the consent gated only the optional proactive `insight` enrichment, which was removed together with the `/ai/proactive/dismiss` endpoint). The dedup TTL cache portion of BE-23 remains live.


## Implemented — Drop `reading_history.is_bookmarked` (BE-26)

- **Design**: Remove the `is_bookmarked BOOLEAN NOT NULL DEFAULT FALSE` column from `reading_history`. The flag was never exposed by any API endpoint or sync payload (Feature J covers conversations, highlights and settings only), so no client-visible contract changes. Downgrade re-adds the column with the original definition; no data can be restored after the drop (values were uniformly `FALSE`).
- **Application**: The `ReadingHistory` ORM model attribute was removed first, the revision written by hand (single `op.drop_column`), applied with `alembic upgrade head`, and verified with `downgrade -1` → `upgrade head` (column absent → present → absent).
- **Status**: Implemented 2026-12-04; see `.docs/development/tasks.md` (BE-26), `.docs/database/schema.md` §2.8 and `.docs/api/endpoints.md` §7.3a–§7.9a.


## Implemented — Admin audit trail table (BE-27, 2026-12-04)

- **Revision**: `0011_admin_audit_and_user_search`, following `0010_drop_history_bookmark` (the spec's `0009_admin_audit_and_user_search` number was stale — `0009` was taken by BE-23; the id fits the `alembic_version` varchar(32)).
- **Retention**: the 90-day cleanup is the `purge-audit-logs` maintenance job (BE-30, `app/cli/maintenance.py`; cron runbook in `deployment.md` §8).
- **Design**: One new append-only table `admin_audit_logs` (see `.docs/database/schema.md` §2.16): `actor_user_id` FK -> `users.id` (ON DELETE CASCADE), nullable `target_user_id` FK -> `users.id` (ON DELETE SET NULL, nullable because CLI-wide actions have no single target), `action VARCHAR(50) NOT NULL` (e.g. `user_status_changed`, `password_reset_link_sent`, `role_promoted_cli`), `details JSONB NOT NULL DEFAULT '{}'` (e.g. old/new status), nullable `request_id VARCHAR(64)` for HTTP correlation (NULL on CLI rows), and `created_at`. Indexes `(actor_user_id, created_at DESC)` and `(target_user_id)`. Fully additive — no existing table, column or index changes; the §9.2 `search` parameter is query-level only. Documented **retention is 90 days**, enforced by a cleanup job planned for a later task (not part of BE-27 scope).
- **Application**: The `AdminAuditLog` ORM model was added and the revision written by hand (single `create_table` + two indexes); applied with `alembic upgrade head` and verified with `downgrade -1` → `upgrade head` (table absent → present → absent). Audit rows are written inside the same transaction as the moderation change (no orphan rows).
- **Status**: Implemented 2026-12-04; see `.docs/development/tasks.md` (BE-27), `.docs/database/schema.md` §2.16, `.docs/api/endpoints.md` §9.3, §9.5, §9.6 and ADR-020.


## Implemented - `0020_add_rerender` (BE-38, 2026-12-18)

- **Revision**: `0020_add_rerender`, following `0019_drop_consent` (17 chars - fits the `alembic_version` varchar(32)).
- **Design**: Two additive columns on `user_settings` for the on-demand page re-render (pretext Reader overlay, ADR-024):
  - `rerender_enabled BOOLEAN NOT NULL DEFAULT FALSE` - master switch; gates the on-page Re-render button + the Settings sub-rows. The overlay never auto-applies (owner decision 18/12).
  - `rerender_config JSONB NOT NULL DEFAULT '{"font_family": "OpenDyslexic", "font_size": 16, "letter_spacing": 0.0, "line_height": 1.5, "bionic": true, "bionic_ratio": 0.4, "column_width": 640, "word_break": "normal"}'::jsonb` - the full `@chenglou/pretext` parameter surface, exposed verbatim (owner decision 18/12 - NOT mapped onto the legacy `accessibility_profile`, which stays for contract stability).
- **Application**: ORM attributes added first (`app/models/user_setting.py` - `RERENDER_CONFIG` default dict), revision written by hand (two `op.add_column`), applied with `alembic upgrade head` (head = `0020_add_rerender`). Downgrade drops both columns; config customizations are not recoverable.
- **Sync**: both fields joined `SETTINGS_FIELDS` (`app/services/common.py`); `rerender_config` PATCHes merge server-side onto the stored object (same rule as `accessibility_profile`), so `/sync` push/pull round-trips partial configs.
- **Status**: Implemented 2026-12-18; see `.docs/development/tasks.md` (BE-38), `.docs/database/schema.md` (user_settings) and `.docs/api/endpoints.md` 3.4.
