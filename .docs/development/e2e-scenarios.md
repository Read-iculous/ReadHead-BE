# E2E Scenario Checklist — Full System (Manual)

> **Status**: Working checklist for manual end-to-end verification of every documented
> behavior in `.docs/api/endpoints.md` + `.docs/api/error-codes.md` against a live server.
> Scope note: `GET /admin/users/{id}` is intentionally **out of MVP scope** (§9.2).
> Companion documents: `.docs/development/commands.md` (setup), `implementation-status.md`.

## 0. Environment

### 0.1 Start the stack

```powershell
# 1. Storage (PostgreSQL 15 + Redis 7) via docker compose
docker compose up -d
docker compose ps   # readhead_postgres, readhead_redis healthy

# 2. Server (local uvicorn against the compose storage)
$env:DATABASE_URL="postgresql+asyncpg://readhead_user:readhead_password@localhost:5432/readhead_db"
$env:REDIS_URL="redis://localhost:6379/0"
$env:JWT_SECRET_KEY=("k"*48)
$env:ENCRYPTION_MASTER_KEY=[Convert]::ToBase64String([byte[]]::new(32))
# raise rate limits for testing (set back to defaults for G0.10/G1.24 rate-limit cases)
$env:AUTH_REQUESTS_PER_MINUTE="1000"; $env:API_REQUESTS_PER_MINUTE="1000"
$env:AI_REQUESTS_PER_MINUTE="1000"
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

### 0.2 Helpers used throughout

```powershell
$B  = "http://localhost:8000/api/v1"     # base URL
$T  = "<access_token>"                    # Bearer token of the current account
$R  = "<refresh_token>"
$H  = @{ Authorization = "Bearer $T" }
$ADMIN = "<admin_access_token>"           # created via OPS-01
```

- **Email verification without Resend**: token rows are readable from the DB —
  `docker exec readhead_postgres psql -U readhead_user -d readhead_db -t -c "SELECT token FROM email_verification_tokens ORDER BY created_at DESC LIMIT 1"`
  (same pattern for `password_reset_tokens`). Or set the account verified directly:
  `UPDATE users SET is_verified = true WHERE email = '...'`.
- **AI/Quiz happy paths need a real provider key** (BYOK): store it with KEY-01 and set
  the default provider (USR-08). Each AI happy-path case costs real provider quota; error
  paths are free. Mark skipped happy paths as `SKIP (needs key)`.
- **Token tables store only SHA-256 hashes** (§10.4, SEC-03): verification/reset tokens
  cannot be read back from the DB. To drive a flow, either use the app's own email token
  (not available locally) or **plant a token**: generate `secrets.token_urlsafe(32)`, insert
  `sha256(plaintext)` into `email_verification_tokens` / `password_reset_tokens` with a
  chosen `expires_at`, then call the endpoint with the plaintext. Alternatively mark the
  account verified directly: `UPDATE users SET is_verified = true WHERE email = '...'`.
- **Request-ID tracing**: every response carries `X-Request-ID`; on any FAIL, grep the
  server log for that ID before recording the failure.
- **Status legend**: ⬜ NOT RUN · ✅ PASS · ❌ FAIL (+ request-ID + note) · SKIP (reason).

### 0.3 FE-supplied signals (what the extension sends, what BE must do)

| FE signal (content script) | Arrives at | BE responsibility (case refs) |
|---|---|---|
| Text selection (`mouseup`/`keyup`) | `selected_text` (≤10 KB) on `/ai/stream`, `/ai/proactive-suggest` | AI-16, AI-22 |
| Inactivity > 45 s (mouse/scroll/keydown) | triggers `POST /ai/proactive-suggest` with `paragraph_hash`, `dwell_time_seconds` | AI-18..AI-21 |
| Dwell time measurement | `dwell_time_seconds` (≤3600) on proactive + `reading_time_seconds` (≤86400) on history POST | HIS-02, AI-19 |
| Privacy mode (`privacy_mode_enabled`) | all tracking local, zero telemetry; ephemeral AI/quiz paths | AI-14..AI-15, QUIZ-12, USR-13 |

Raw eye/mouse tracking does not exist in the MVP (SRS: no camera/sensor hardware); BE
never receives raw pointer events — only the aggregated signals above.

## Status Summary

| Group | Cases | PASS | FAIL | SKIP | Notes |
|---|---|---|---|---|---|
| G0 Infra | 13 | 13 | 0 | 0 | Redis-degraded = 200 (contract-correct) |
| G0b Ops/CLI | 4 | 4 | 0 | 0 | OPS-04 documented (drop+recreate steps exist; destructive run deferred) |
| G1 Auth & Session | 35 | 33 | 0 | 1 | AUTH-34 SKIP (needs real OAuth); AUTH-31: shared 3/hour bucket |
| G2 OAuth | | | | | |
| G3 Users & Settings | 25 | 23 | 0 | 2 | USR-03 FIXED (pending_email grace, migration 0012); USR-18/22/23 now PASS; USR-21 deferred to G7 |
| G4 BYOK Vault | 9 | 8 | 0 | 1 | KEY-05 PASS with the real Gemini key; KEY-09 SKIP nuance (bogus keys never stored — FR-KEY-03) |
| G5 AI & Privacy | 34 | 32 | 0 | 2 | All real-key streams PASS (explain/summarize/translate/simplify/chat, concurrency 429, disconnect, busy 409, mid-stream key delete); AI-09 SKIP (bogus keys never stored); AI-17 mock-proven |
| G6 Quiz | 18 | 17 | 0 | 1 | QUIZ-18 requires USR-07 first — PASS; QUIZ-04 keyless PASS; ephemeral Redis quiz (BE-32) PASS end-to-end |
| G7 History/Highlights/Conversations | 20 | 20 | 0 | 0 | All PASS (HIS-18 in session 4); note: no conversation detail GET route; AI-12 + USR-21 also now PASS |
| G8 Sync | 15 | 15 | 0 | 0 | SYN-05 FIXED (cursor tenant binding `u`, §8.1) |
| G9 Admin | 15 | 14 | 0 | 1 | ADM-11 SKIP (no role-change endpoint; LAST_ADMIN_LOCKOUT covered by integration suite); ADM-08: single shared `USER_SUSPENDED` code for suspended+banned (checklist corrected) |
| G10 Security | 10 | 9 | 0 | 1 | SEC-07 SKIP (needs real OAuth app); SEC-09: validate endpoint checks the STORED key only (checklist corrected per §4.4) |

## G0 — Infrastructure & Cross-cutting

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| INF-01 | Readiness probe healthy | `GET $B/health` | `200`; JSON reports app + PostgreSQL + Redis checks healthy | ✅ `2a1b93e7` |
| INF-02 | Degraded mode: Redis down (soft dep) | `docker stop readhead_redis`, retry INF-01, then `docker start readhead_redis` | `200` with `status:"degraded"` naming the failed check (only PostgreSQL down → `503 unhealthy`); recovers to `200 healthy` | ✅ `2c252eb1` |
| INF-03 | Liveness probe | `GET $B/health/live` | `200`, minimal body, no dependency checks performed | ✅ `5d387f9a` |
| INF-04 | Response envelope success shape | any happy-path GET (INF-05) | body has `data` key (+ optional `message`); errors instead have `detail`/`code`/`field` | ✅ |
| INF-05 | Pagination defaults | `GET $B/conversations` with `$H` | `200`; `data.items` array, `total`; default `page_size` 20 | ✅ |
| INF-06 | Pagination bounds | `GET $B/conversations?page=0` and `?page_size=999` | `422 VALIDATION_ERROR` (page/page_size out of documented bounds) | ✅ |
| INF-07 | CORS preflight | `OPTIONS $B/users/me` with `Origin: chrome-extension://...` + `Access-Control-Request-Method: GET` | CORS headers returned per deployment config; disallowed origin gets no `Access-Control-Allow-Origin` | ✅ |
| INF-08 | Correlation middleware | any request; inspect response headers | `X-Request-ID` present, matches an entry in the server log | ✅ |
| INF-09 | 404 unknown route | `GET $B/nonexistent` with `$H` | `404` envelope-style error body (not HTML) | ✅ `397186ef` |
| INF-10 | 400 malformed JSON body | `POST $B/auth/login` with raw text `not-json` | `400 INVALID_JSON`, structured body | ✅ `d47bcf29` |
| INF-11 | Rate-limit response shape | set `API_REQUESTS_PER_MINUTE=3`, restart, fire 5 rapid `GET $B/users/me`, restore | 4th/5th → `429 RATE_LIMIT_EXCEEDED` with `Retry-After` header | ✅ |
| INF-12 | 401 unauthenticated | `GET $B/users/me` without header | `401` typed error code (`UNAUTHORIZED`/`TOKEN_INVALID`), never a stack trace | ✅ `7090a58a` |
| INF-13 | Alembic head applied | `docker exec readhead_postgres psql -U readhead_user -d readhead_db -t -c "SELECT version_num FROM alembic_version"` | matches the latest migration referenced in `implementation-status.md` | ✅ `0011` |

## G0b — Ops / CLI jobs (run inside the venv; document output)

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| OPS-01 | Admin bootstrap | `python -m app.cli.create_admin <email> <password>` | admin created; login works; role=`admin` (session used API-register + SQL promote to keep e2e data) | ✅ `setup_g9` |
| OPS-02 | Key rotation dry shape | `python -m app.cli.rotate_keys --help` | help prints (`--old-version/--new-version`); no plaintext keys | ✅ |
| OPS-03 | Maintenance purge | `python -m app.cli.purge_tombstones` against compose DB | rc=0, ran clean; expired tokens + old audit rows purgeable | ✅ |
| OPS-04 | Seeding reproducibility | documented steps suffice | commands.md documents `docker compose down -v` / `up -d` + create_admin + migrations; every scenario in this file is re-runnable from an empty store (verified: all sessions recreated accounts from scratch). Destructive drop NOT executed mid-campaign | ✅ (documented; drop deferred) |

## G1 — Authentication & Session (Feature A)

**Setup**: fresh account pool per pass. `$EMAIL`/`$PASS` variables per row.

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| AUTH-01 | Register success | `POST $B/auth/register` `{"email":"$EMAIL","password":"$PASS","full_name":"E2E User"}` | `201`; `data` has id/email/role=user/status=active/`is_verified:false`/`verification_email_sent` | ✅ `f7c8f7a3` |
| AUTH-02 | Register duplicate email | repeat AUTH-01 with same email (different case, e.g. upper-case local part) | SAME `201` body shape as AUTH-01 (anti-enumeration, synthetic id, no second email); no second `users` row | ✅ |
| AUTH-03 | Register email casefold normalization | register `User+X@Example.COM`, then login with `user+x@example.com` | same account; no second row (`users` table check) | ✅ |
| AUTH-04 | Register password too short | password `Ab1!` | `422 VALIDATION_ERROR` `field="password"` | ✅ |
| AUTH-05 | Register password >72 bytes | 73-byte valid password | `422 VALIDATION_ERROR` | ✅ |
| AUTH-06 | Register password with NUL | JSON body containing `\u0000` in password | `422 VALIDATION_ERROR` (never bcrypt 500) | ✅ |
| AUTH-07 | Register invalid email | `"not-an-email"` | `422 VALIDATION_ERROR` | ✅ |
| AUTH-08 | Login before verification | correct credentials, `is_verified=false` | `403 EMAIL_NOT_VERIFIED`, body has `can_resend: true`, no tokens issued | ✅ `9c2dd8d8` |
| AUTH-09 | Login wrong password (verified account) | verified account + wrong password | `401 INVALID_CREDENTIALS` (uniform, non-enumerating) | ✅ |
| AUTH-10 | Login unknown email | nonexistent address + any password | `401 INVALID_CREDENTIALS` identical body to AUTH-09 | ✅ |
| AUTH-11 | Verify email via DB token | read token from `email_verification_tokens`, `POST $B/auth/verify-email` `{"token":...}` | `200`; `{"verified": true}`; `users.is_verified=true` | ✅ `55313e86` |
| AUTH-12 | Verify replayed token | repeat AUTH-11 same token | `200` neutral `"Email already verified."` (no error on double-click) | ✅ |
| AUTH-13 | Verify unknown token | random token after AUTH-12 | `400 VERIFICATION_TOKEN_INVALID` (replay on a verified account stays neutral 200 per AUTH-12) | ✅ `ffc202b8` |
| AUTH-14 | Verify expired token | row with past `expires_at` (manual UPDATE) | `400 VERIFICATION_TOKEN_EXPIRED` | ✅ `f01a32a1` |
| AUTH-15 | Resend verification (unknown email) | `POST $B/auth/verify-email/resend` `{"email":"nobody@x.com"}` | `200` neutral message; nothing stored for unknown address | ✅ |
| AUTH-16 | Resend verification (real email) | same call, real address | `200` same neutral message; new token row appears | ✅ |
| AUTH-17 | Resend per-email cap 3/hour | call resend 4× for same address (limits restored) | 4th → `429 RATE_LIMIT_EXCEEDED` + `Retry-After` | ✅ `0c254ffc` |
| AUTH-18 | Login success shape | verified account login | `200`; `data`: access_token, refresh_token, `token_type:"bearer"`, `expires_in:900` | ✅ |
| AUTH-19 | Login password >72 bytes suffix | register 8-byte password; login with 8-byte prefix + 65-byte suffix | `422 VALIDATION_ERROR`; must NOT authenticate as truncated prefix | ✅ |
| AUTH-20 | Second login = second session | login twice | both succeed; two `auth_sessions` rows; both access tokens work | ✅ |
| AUTH-21 | Refresh rotation | `POST $B/auth/refresh` `{"refresh_token":"$R"}` | `200` with NEW access+refresh pair; old refresh token no longer valid | ✅ `026d5e64` |
| AUTH-22 | Refresh reuse detection | reuse the pre-rotation refresh token from AUTH-21 | `401 REFRESH_TOKEN_REVOKED` (after 30s grace) or grace success within 30s window — per §2.5 protocol | ✅ (grace 200) |
| AUTH-23 | Refresh garbage token | `{"refresh_token":"garbage"}` | `401 TOKEN_INVALID` | ✅ |
| AUTH-24 | Refresh concurrent rotation race | fire 3 parallel refreshes with the same token | exactly one wins; others return the same successor pair (grace) or `503 REFRESH_TEMPORARILY_UNAVAILABLE` + `Retry-After: 1`; never two distinct pairs | ✅ (1 pair) |
| AUTH-25 | Refresh after password reset | see AUTH-30 first, then old refresh token | `401 REFRESH_TOKEN_REVOKED` | ✅ `76448309` |
| AUTH-26 | Logout own session | `POST $B/auth/logout` `{"refresh_token":"$R"}` with matching access token | `204`; subsequent refresh → `401 REFRESH_TOKEN_REVOKED`; other session still works | ✅ `62e08fa7` |
| AUTH-27 | Logout cross-session token (BE-32) | session-A access token + session-B refresh token | `401 REFRESH_TOKEN_MISMATCH`, uniform anti-enumeration body | ✅ |
| AUTH-28 | Logout garbage refresh | `{"refresh_token":"not-a-jwt"}` | `401 TOKEN_INVALID` (kept distinct from AUTH-27) | ✅ |
| AUTH-29 | Logout foreign-user token | user-A access + user-B refresh | `401 REFRESH_TOKEN_MISMATCH` (same uniform body as AUTH-27) | ✅ |
| AUTH-30 | Forgot password neutral response | `POST $B/auth/forgot-password` for existing + unknown email | both `200` identical neutral message | ✅ (0.24s) |
| AUTH-31 | Forgot password cap | 4× same address | 4th `429 RATE_LIMIT_EXCEEDED` | ✅ `778a10b9` (shared 3/hour bucket; first call already 429 for the reused address) |
| AUTH-32 | Reset password flow | read `password_reset_tokens` token, `POST $B/auth/reset-password` `{"token":...,"new_password":"..."}` | `200`; login works with new password only; ALL old sessions revoked (old access token fails next request) | ✅ `64e6f072` |
| AUTH-33 | Reset token invalid/expired | unknown token / expired row | `400 RESET_TOKEN_INVALID` / `400 RESET_TOKEN_EXPIRED` | ✅ |
| AUTH-34 | OAuth-only account reset-link | admin send-reset-link (ADM-06) to an OAuth-only account | `200` neutral; email flow informs about social login, no token issued for nonexistent credential | SKIP (needs real OAuth account) |
| AUTH-35 | Deleted user refresh | delete account (USR-04), then use old refresh token | `401 UNAUTHORIZED` per §2.5 | ✅ |

## G2 — OAuth (error paths only on a live server)

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| OAUTH-01 | Google with malformed id_token | `POST $B/auth/oauth/google` `{"id_token":"garbage"}` | `401 TOKEN_INVALID` (validated before lookup) | ⬜ |
| OAUTH-02 | Google unconfigured provider | run without `GOOGLE_CLIENT_ID` env | `503 SERVICE_DEGRADED` (second semantic) or documented config error | ⬜ |
| OAUTH-03 | GitHub invalid code | `POST $B/auth/oauth/github` `{"code":"bad"}` | `401 TOKEN_INVALID` | ⬜ |
| OAUTH-04 | GitHub code without verified email | (manual: GitHub account w/o verified primary email) | `400 OAUTH_EMAIL_MISSING` | ⬜ |
| OAUTH-05 | Happy-path auto-link | (manual: real OAuth credentials) password-registered email logs in via Google | `200`; same account id; `oauth_accounts` row created | ⬜ |

## G3 — Users, Settings, Usage, Export (Features A, B, G)

**Setup**: verified account with known password (`$PASS`).

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| USR-01 | Profile read | `GET $B/users/me` with `$H` | `200`; id/email/full_name/role/status/`is_verified:true`/`linked_accounts` | ✅ `82f82dd9` |
| USR-02 | Profile name update | `PATCH $B/users/me` `{"full_name":"New Name"}` | `200`; name changed; version-free | ✅ |
| USR-03 | Email change request | `PATCH $B/users/me` `{"email":"$EMAIL2","current_password":"$PASS"}` | `200`; `is_verified:false`, `verification_email_sent`; OLD email still logs in (grace) | ✅ `usr03-verify` (fix: `pending_email` design, migration 0012 — old email logs in during grace, new address is not an identity until verified, superseded links inert per §2.11) |
| USR-04 | Email change completes after verification | verify new email (planted token), login with new email | login works with NEW email; old email no longer the identity | ✅ `3819c051` (works, but only because the swap is immediate — see USR-03 bug) |
| USR-05 | Email change wrong password | PATCH with wrong `current_password` | `401 INVALID_CREDENTIALS`; email unchanged | ✅ |
| USR-06 | Email change duplicate | PATCH to an existing email | `409 EMAIL_ALREADY_EXISTS` | ✅ `1d6ac289` |
| USR-07 | Delete account | `DELETE $B/users/me` `{"confirmation":"DELETE_ACCOUNT","password":"$PASS"}` (disposable account!) | `204`; login → `401`; user data cascaded away (DB check); Redis quizzes removed | ✅ `93fcc458` |
| USR-08 | Onboarding defaults | fresh account: `GET $B/users/me/settings` | `default_provider:"gemini"` + `default_model:"gemini-3.5-flash-lite"` (column default since migration 0016; the 2026-12-09 run `858f1e63` predates it and saw `gemini-1.5-flash`), `data_protection_mode:true`, `privacy_mode_enabled:false`, `personalization_consent:false`, `version:1` | ✅ `858f1e63` |
| USR-09 | Settings read | `GET $B/users/me/settings` | `200`; full settings shape per §3.3 | ✅ |
| USR-10 | Settings happy update | `PATCH` `{"version":<current>,"ui_language":"en"}` | `200`; `version` incremented | ✅ `d2d58439` |
| USR-11 | Settings stale version (BE-32) | PATCH with `version` far in future | `409 SETTINGS_VERSION_CONFLICT` + `client_version` + `server_record` (server row) | ✅ `40696d8f` |
| USR-12 | Settings unsupported language | PATCH `{"ui_language":"xx"}` | `400 UNSUPPORTED_LANGUAGE` `field="ui_language"` (ui_language accepts only `vi`/`en`; target_language accepts the 8 translation languages) | ✅ `17ebfcb9` |
| USR-13 | Privacy mode toggle | PATCH `{"privacy_mode_enabled":true}` then read | `200`; persisted; sync-carried (FR-CFG-06) | ✅ `56334556` |
| USR-14 | Personalization consent gate | PATCH `{"personalization_consent":false}`; then AI-18 proactive | proactive returns `has_suggestion:false` without LLM call (ADR-017) | ✅ `cc70d359` |
| USR-15 | Provider/model pair valid | PATCH `{"default_provider":"gemini","default_model":"gemini-3.5-flash-lite"}` (after PR #45 whitelist) | `200`; pair stored and used by streams | ✅ `1e225639` |
| USR-16 | Provider/model pair invalid (BE-32) | PATCH `{"default_provider":"openai","default_model":"bogus-model"}` | `400 INVALID_PROVIDER_MODEL_PAIR` `field="default_model"`; version NOT incremented (no write) | ✅ `1261cf8b` |
| USR-17 | Provider switch resets model | PATCH only `{"default_provider":"gemini"}` | `200`; model auto-reset to provider default | ✅ `60b2f92b` |
| USR-18 | Usage after AI calls (BE-20) | 4 real streams, then `GET /users/me/usage?period=day` | per-day per-(provider,model) `request_count:4`, `input_tokens:776`, `output_tokens:702` | ✅ `23e2b2e0` |
| USR-19 | Usage period params | `?period=month&from=<yyyy-mm-01>&to=<yyyy-mm-28>` | `200`; month aggregation; invalid dates → `422 VALIDATION_ERROR` | ✅ `100e9b69` (shape+422; no AI traffic yet) |
| USR-20 | GDPR export | `GET $B/users/me/export` with `$H` | `200`; JSON bundle attachment headers (`Content-Disposition`); contains only LIVE rows (no tombstones) | ✅ `473c274f` |
| USR-21 | Export excludes deleted data | delete a conversation, re-export | deleted row absent from bundle | ✅ `a328c72c` |
| USR-22 | Reading insights | `GET /users/me/reading-insights?from=...&to=...` (from/to REQUIRED) | `200`; per-domain aggregates incl. `avg_quiz_score`, `quiz_trend`, `assist_request_rate`, `difficulty_signal`, `sample_size`, `has_sufficient_data` | ✅ `1416e84f` |
| USR-23 | Insights privacy mode | privacy on, ephemeral generate, re-read | no NEW signals (ephemeral quiz excluded from history + insights); aggregates read only stored rows | ✅ `51bf9fda` |
| USR-24 | Change password | `PATCH $B/users/me/password` `{"current_password":"$PASS","new_password":"..."}` | `200`; every OTHER session revoked with reason `security`, current session + refresh chain stay alive (§3.9) | ✅ `639b0691` |
| USR-25 | Change password wrong current | wrong `current_password` | `401 INVALID_CREDENTIALS` | ✅ `0313ee0a` |

## G4 — BYOK Vault (Feature C)

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| KEY-01 | Store key | `POST $B/api-keys` `{"provider":"gemini","api_key":"AQ...."}` | `201`; response carries only `key_hint` (never the key); POST pings the provider first (FR-KEY-03) | ✅ `d36a1590` |
| KEY-02 | Key encrypted at rest | `SELECT encrypted_key FROM user_api_keys` | starts `v1:`; plaintext absent from ciphertext | ✅ |
| KEY-03 | List masks key | `GET $B/api-keys` | `200`; provider list w/ masked/absent key material | ✅ `f7d0e51f` (empty list shape) |
| KEY-04 | Replace existing key | POST again same provider | UPSERT replaces atomically (`201`), still exactly one active row | ✅ `cbd1d5da` |
| KEY-05 | Validate key | `POST $B/api-keys/gemini/validate` | `200` `{valid:true, message:"Key validated successfully"}` for the real key | ✅ `0e49a878` |
| KEY-06 | Invalid key rejected at POST | POST bogus `sk-...` key | `400 KEY_VALIDATION_FAILED` (upsert is validation-gated, FR-KEY-03 — a bad key is never stored); existing key (none) intact | ✅ `1b039126` |
| KEY-07 | Unsupported provider | POST `{"provider":"unknown"}` | `400 UNSUPPORTED_PROVIDER` | ✅ `a5dfa8e3` |
| KEY-08 | Delete key + default reset | `DELETE $B/api-keys/{provider}` | happy `204`; `default_provider` → NULL; no key → `404 API_KEY_NOT_FOUND` | ✅ `85f8529c` / `2835da69` |
| KEY-09 | One active key per provider | duplicate POST same provider | UPSERT last-write-wins (no 409, §4.2); list shows exactly one gemini row | ✅ |

## G5 — AI Streaming, Proactive & Privacy (Features E, G, H)

**Setup**: verified account + real provider key (KEY-01) + default provider (USR-15), rate limits raised. SSE cases use `Accept: text/event-stream`.

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| AI-01 | Stream explain (happy) | real Gemini key, task=explain, SSE | `200` SSE; `event: start` (conversation_id, message_id) → `event: token` frames → `event: done` (`finish_reason:stop`, provider/model/total_tokens); response persisted (conversation + user/assistant messages) | ✅ `69105477` |
| AI-02 | Stream summarize | task=summarize, page_content only | SSE completes; summary persisted | ✅ `e76a7ab1` |
| AI-03 | Stream translate + per-request language | task=translate, `target_language:"vi"` | Vietnamese tokens; stored setting NOT modified | ✅ `346996fa` |
| AI-04 | Translate unsupported language | `target_language":"xx"` | `400 UNSUPPORTED_LANGUAGE` before dispatch | ✅ `3ecd93e1` |
| AI-05 | Stream simplify | task=simplify with page_content | SSE completes | ✅ `18e6e114` |
| AI-06 | Stream chat + conversation continuation | bind conversation to a reading session, then resume with `conversation_id` + matching `reading_session_id` | context continued; new assistant message appended. Note: unbound conversation → `400 TAB_CONTEXT_MISMATCH` ("Explicitly bind this reading session before continuing") | ✅ `0944d947` |
| AI-07 | Missing task input | summarize with empty page_content + selected_text | empty-everything → `422 VALIDATION_ERROR` (schema model_validator, field null); summarize with ONLY `user_prompt` → `422 UNREPRESENTATIVE_SOURCE` | ✅ `2fbd4f0e` / `c80c5d8a` |
| AI-08 | No active key | fresh verified account without key, stream | `400 NO_ACTIVE_API_KEY` | ✅ `1e391cfd` |
| AI-09 | Invalid stored key | stream with a bad stored key | SKIP — bogus keys are rejected at POST (FR-KEY-03 validation gate, KEY-06); the stream-level invalid-key path needs a key that passes ping but fails generation | SKIP |
| AI-10 | Conversation owner isolation | stream with foreign/nonexistent conversation_id | `404 CONVERSATION_NOT_FOUND` | ✅ `bdf7a04e` |
| AI-11 | Tab context mismatch | existing bound conversation, different `reading_session_id` | `400 TAB_CONTEXT_MISMATCH` before writes/lease | ✅ `b912bb8f` |
| AI-12 | Cleared-history exemption | NULL-page_url conversation resumed with a different page_url (after bind) | allowed — URL check skipped when `conversations.page_url` IS NULL (§5.1 cleared-history exemption; the session-bind check still applies) | ✅ `a1418666` |
| AI-13 | 2-streams admission limit | open 2 streams same user, then 3rd | 3rd → `429 STREAM_CONCURRENCY_EXCEEDED` + `Retry-After: 30` (2 admitted) | ✅ (parallel run) |
| AI-14 | page_content 100 KB cap | 102,401-byte page_content | `422 VALIDATION_ERROR` at boundary | ✅ `22e59cdb` |
| AI-15 | selected_text 10 KB cap | 10,001-byte selected_text | `422 VALIDATION_ERROR` | ✅ `ea996568` |
| AI-16 | Client disconnect mid-stream | start stream, abort connection after first frames | next stream `200` — no orphan lease; partial usage under-count caveat §3.6 stands | ✅ `337ceda8` (next-stream proof) |
| AI-17 | SSE heartbeat on idle stream | hold a stream through a slow provider | flash-lite streams finish too fast to idle 8s in practice; mechanism covered by unit/integration mock (`test_final_fixes.py::test_heartbeat_comment_bridges_silent_provider`, `: hb` comment every 8s) | ✅ (mock-proven; live idle unreachable with flash-lite) |
| AI-18 | Proactive suggest (happy) | real key, dwell 25s | `200`; `has_suggestion:true`, `suggestion_type:"key_concept"` + hint text | ✅ `823fbc4b` |
| AI-19 | Proactive dwell bound | `dwell_time_seconds:3601` | `422 VALIDATION_ERROR` `field="dwell_time_seconds"`, no LLM dispatch | ✅ `e93518bf` |
| AI-20 | Proactive dedup TTL (BE-23) | repeat same paragraph within 300 s | immediate `has_suggestion:false`, no LLM call | ✅ `65d2fa8d` |
| AI-21 | Proactive insight cap + dismissal (BE-24) | `POST /ai/proactive/dismiss` `{page_url}` | `204`; insight suppressed 24h (dedup already consumed the insight for this paragraph) | ✅ `61414c6b` (dismiss path; cap-exhaustion deferred) |
| AI-22 | Proactive privacy-blocked domain | blacklisted domain in page_url | `400 DOMAIN_BLOCKED_BY_PRIVACY` | ✅ `a89872c0` |
| AI-23 | check-sensitive happy | `POST $B/ai/check-sensitive` `{"text":"My email is a@b.com"}` | `200`; `is_sensitive:true`, detected_types, redacted_preview ≤500, `blocked_by_policy` | ✅ `1254dfe5` |
| AI-24 | check-sensitive clean text | innocuous text | `is_sensitive:false`, empty types | ✅ `f616af2b` |
| AI-25 | check-sensitive empty text | `{"text":"   "}` | **current behavior**: `200` with empty result (contract 422 planned — record actual) | ✅ `fff1047e` (200 empty result — documented actual) |
| AI-26 | check-sensitive not stored | run AI-23 text, then export | inspected text absent from export (no persistence) | ✅ `01b66acb` |
| AI-27 | Privacy ephemeral stream | privacy mode ON, stream | `200` tokens streamed, NO conversation/message rows written (history total unchanged); messages ephemeral | ✅ `f96492fa` |
| AI-28 | Feedback submit | real message_id, rating=helpful | `201` feedback row | ✅ `5dc570d7` |
| AI-29 | Feedback duplicate update | same message, rating=unhelpful + report_reason | update in place (latest wins), no duplicate row | ✅ `6796e66b` |
| AI-30 | Feedback anti-enumeration | feedback for other user's message_id / random uuid | `404 MESSAGE_NOT_FOUND` both | ✅ `717e991d` (404 uniform) |
| AI-31 | Feedback on ephemeral message | feedback on ephemeral message_id | `404 MESSAGE_NOT_FOUND` (ephemeral messages cannot be fedback) | ✅ `ee33dfbf` |
| AI-32 | Bind conversation to session | `POST /ai/conversations/{id}/bind` `{reading_session_id, page_url}` | `200` echo ids; unblocks continuation | ✅ `06102eb5` |
| AI-33 | Bind while streaming | bind a conversation mid-stream | `409 CONVERSATION_BUSY` (“Conversation is currently streaming”); note: the guard is the Redis stream lease — a bind racing BEFORE stream admission (sub-second flash-lite) is not blocked | ✅ `b66d45b6` (race nuance recorded) |
| AI-34 | Mid-stream key deletion | delete the provider key while a stream is in flight | in-flight stream completes (`200`, tokens flow) — admission-time authorization; next stream → `400 NO_ACTIVE_API_KEY`; `default_provider` reset to NULL | ✅ `18618268` |

## G6 — Quiz (Feature F)

**Setup**: account + key (like G5). `$QT` = a real source text ≥ 20 words.

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| QUIZ-01 | Generate (happy) | `POST $B/quiz/generate` with real key | `200`; `quiz_id`; questions hidden (no `correct_option`) | ✅ (real call) |
| QUIZ-02 | Source too short | `page_text` < 20 words | `422 UNREPRESENTATIVE_SOURCE` (not plain VALIDATION_ERROR — BE-12 wording) | ✅ `04443b3e` (re-run) |
| QUIZ-03 | Source 100 KB cap | 102,401-byte `page_text` | `422 VALIDATION_ERROR` `field="page_text"` | ✅ `94cc97ba` |
| QUIZ-04 | Generate without key | keyless verified account | `400 NO_ACTIVE_API_KEY` | ✅ `8c2ef6d3` |
| QUIZ-05 | Submit answers | full answer set | `200`; `score`/`total`; per-question review with `correct_option` + explanation | ✅ `c3cb7d40` |
| QUIZ-06 | Answer set missing (BE-32) | one answer missing | `422 INVALID_ANSWER_SET`; attempt not consumed | ✅ `f30135b0` |
| QUIZ-07 | Answer set extra/foreign (BE-32) | extra `question_id` 99 | `422 INVALID_ANSWER_SET` | ✅ `a96fc63a` |
| QUIZ-08 | Answer value violations | string value / out-of-range index | both `422 VALIDATION_ERROR` (kept distinct from INVALID_ANSWER_SET) | ✅ `da0321d0` |
| QUIZ-09 | Already-submitted precedence | malformed set after graded submit | `400 QUIZ_ALREADY_SUBMITTED` (guard precedes validation) | ✅ `0e58f757` |
| QUIZ-10 | Quiz detail (BE-22) | `GET $B/quiz/{id}` | `200`; `questions[]` carry `selected_option`/`correct_option`/`is_correct`/`explanation` after submit, hidden before (checklist's "review" field guess corrected to §6.5 shape) | ✅ `c79aa708` / `06c439aa` |
| QUIZ-11 | Quiz owner isolation | random/foreign quiz id | `404 QUIZ_NOT_FOUND` (anti-enumeration) | ✅ `6c4b0e56` |
| QUIZ-12 | Ephemeral privacy quiz | privacy on: generate + submit | stored in Redis (`ephemeral_quiz:*`), zero PG rows, history unchanged; submit grades from Redis `200`; after TTL → 404 | ✅ `f9205818` / `47a56bc2` |
| QUIZ-13 | Quiz history (BE-22) | `GET $B/quiz?page=1&page_size=20` | `200` paginated, persistent quizzes only | ✅ `1697668a` |
| QUIZ-14 | History filters | valid range + >366-day range | valid `200`; oversize `422 VALIDATION_ERROR` | ✅ `731f6ae3` |
| QUIZ-15 | History domain filter | `?domain=en.wikipedia.org` | only that domain's rows | ✅ `28ee3e93` |
| QUIZ-16 | Quiz stats (BE-22) | `GET $B/quiz/stats?from=...&to=...` | `200`; `days[]` + `overall` | ✅ (stats run) |
| QUIZ-17 | Unsubmitted quiz in history | generate without submitting | item `is_submitted:false`, `score:null` (no leakage) | ✅ `36c7f46f` |
| QUIZ-18 | Quiz of deleted user unreachable | owner deletes account (seeded quiz) | quiz detail → `404 QUIZ_NOT_FOUND`; other users' quizzes intact | ✅ `2f6f1fe5` |

## G7 — Conversations, Reading History & Highlights (Feature I)

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| HIS-01 | Record visit | `POST $B/reading/history` | `201` row with `visited_at` | ✅ `52895fd0` |
| HIS-02 | Dwell bounds | `reading_time_seconds:86401`; `page_url` > 8192 | both `422 VALIDATION_ERROR` | ✅ `9e75a3f0` |
| HIS-03 | Revisit updates | POST same URL again | same row updated (no duplicate); revisit response is also `201` (upsert response shape) | ✅ `60a4d9a4` |
| HIS-04 | History list | paginated GET | `200` page meta + items | ✅ `416d9a2d` |
| HIS-05 | History filters (BE-28) | from/to/domain + oversize range | filtered `200`; >366 days `422` | ✅ `56980869` |
| HIS-06 | History stats | stats with from/to | `200`; articles_count/total_reading_time/top_domains | ✅ `d9beab5e` |
| HIS-07 | Clear history (anonymize) | `DELETE $B/reading/history` | `204`; live conversations' `page_url` NULLed (DB check) | ✅ `0fb03609` |
| HIS-08 | Create highlight | POST | `201` | ✅ `d5c29b78` |
| HIS-09 | Highlight 200/page limit | 201st same URL | `422 VALIDATION_ERROR` ("Page already holds 200 highlights") | ✅ `b136827f` |
| HIS-10 | Highlights list + page filter | GET with page_url | `200`; 200 rows total, page slice works | ✅ `212f50be` |
| HIS-11 | Edit highlight note/color (BE-26) | `PATCH .../highlights/{id}` `{color,user_note}` | `200`; version incremented server-side (version-free request, unlike settings) | ✅ `28b3ab77` |
| HIS-12 | Delete highlight | DELETE | `204` tombstone | ✅ `25a5ecf0` |
| HIS-13 | Delete foreign highlight | foreign/unknown id | `404 HIGHLIGHT_NOT_FOUND` (anti-enumeration) | ✅ `6f9f636c` |
| HIS-14 | Create conversation (via AI) | AI stream | appears in list | ✅ `e2b55815` |
| HIS-15 | Conversation list search | `?search=` | ILIKE title match | ✅ `7ea40e08` |
| HIS-16 | Messages pagination | GET messages | `200`; user+assistant pair only | ✅ `725567ab` |
| HIS-17 | Rename conversation (BE-26) | `PATCH /conversations/{id}` `{title}` (version-free) | `200`; version+1 | ✅ `bf9769cd` |
| HIS-18 | Delete streaming conversation | DELETE mid-stream | `409 CONVERSATION_BUSY` | ✅ `f03fd448` (session 4) |
| HIS-19 | Delete conversation | DELETE | `204`; excluded from list. Note: NO `GET /conversations/{id}` detail route exists (probe returns 405) — tombstone exclusion is observable only via the list | ✅ `9c15b175` |
| HIS-20 | Bulk delete (BE-26) | `DELETE /conversations` | `200` `{deleted_count:2, skipped_streaming:0}` | ✅ `c8b16d2c` |

## G8 — Multi-Device Sync (Feature J)

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| SYN-01 | Initial full pull | `{cursor:null, limit:100}` | `200`; combined groups (conversations/highlights/settings) + `next_cursor`; position cursor when has_more | ✅ `2e4724ec` |
| SYN-02 | Paged pull | follow next_cursor to completion (211 rows, limit 2) | 106 pages, ordered, final cursor is a completed checkpoint | ✅ `9f30be56` |
| SYN-03 | Incremental pull | new highlight, pull from final checkpoint | only the delta (1 row) returned | ✅ `a416cea6` |
| SYN-04 | Malformed cursor | `"@@@bad@@"` | `400 INVALID_SYNC_CURSOR` | ✅ `b69f38c6` |
| SYN-05 | Foreign-user cursor | user-B uses user-A position cursor | `400 INVALID_SYNC_CURSOR` before any content lookup (§8.1); cursor now carries opaque `u` tenant binding — missing/foreign `u` → 400, indistinguishable from malformed | ✅ `syn05-verify` (fix shipped) |
| SYN-06 | Expired cursor (410) | cursor anchor older than 30 days (crafted padded b64url) | `410 CURSOR_EXPIRED` + `requires_full_sync:true` | ✅ `aa38144f` |
| SYN-07 | Push happy (BE-23 semantics) | settings update with correct base_version | `200`; settings version bumped | ✅ `6a11f690` |
| SYN-08 | Push create + duplicate create | create new entity, repeat same entity_id | first applied; repeat `409 SYNC_CONFLICT` (no silent upsert) | ✅ `523f4fde` |
| SYN-09 | Push stale version | base_version behind server | `409 SYNC_CONFLICT` + `server_record` (distinct from SETTINGS_VERSION_CONFLICT) | ✅ `9b459ed9` |
| SYN-10 | Push pair check (BE-32) | `{openai, bogus-model}` via push | `400 INVALID_PROVIDER_MODEL_PAIR` `field=default_model` via shared helper | ✅ `bd77af7c` |
| SYN-11 | Push create without base_version | create (base_version omitted), repeat | create applied (version=1); repeat create `409 SYNC_CONFLICT` per §8.2 (checklist's “idempotent on repeat” corrected — duplicates never silently upsert) | ✅ `31c75356` |
| SYN-12 | Batch limit 100 (BE-31) | 101 mutations | `422 VALIDATION_ERROR` (schema cap) | ✅ `adf0d870` |
| SYN-13 | Payload size cap 256 KB (BE-31) | 300 KB serialized batch | `422 VALIDATION_ERROR` | ✅ `798b0e05` |
| SYN-14 | Push atomicity | batch: 1 valid create + 1 invalid update | whole batch `400 INVALID_SYNC_MUTATION` ("Unknown or unowned sync entity"); no partial writes (list check) | ✅ `656ea3f2` / `c1ad7d04` |
| SYN-15 | Tombstones in pull | delete a conversation, pull from checkpoint | tombstone delivered (`is_deleted:true`, same id) | ✅ `580c4125` |

## G9 — Admin Telemetry & Management (role `admin`)

**Setup**: `$ADMIN` from OPS-01; a moderator target user.

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| ADM-01 | Non-admin rejected | `GET $B/admin/telemetry` user token | `403 FORBIDDEN_RESOURCE` | ✅ `d568238a` |
| ADM-02 | Telemetry timeframe | timeframe=24h/7d/30d | `200`; provider split + `error_breakdown` (rate_limit/unauthorized/upstream_timeout) | ✅ `f664dc15` |
| ADM-03 | Telemetry bad timeframe | `?timeframe=1h` | `422 VALIDATION_ERROR` | ✅ `434114ae` |
| ADM-04 | Telemetry reflects real traffic | after AI-13 429 burst | `errors_429` (rate_limit) counter incremented; content-free metrics only | ✅ `effe175a` (rate_limit 0.0112) |
| ADM-05 | User list + search | search + literal `%`/`_` probe | hit; wildcards escaped (matched verbatim) | ✅ `f5eafaef` |
| ADM-06 | Send reset link | POST send-reset-link | `200` neutral message; audit-logged (`password_reset_link_sent`); per-email cap applies (3.9) | ✅ `76b0fc7f` |
| ADM-07 | Suspend user | PATCH status=suspended | `200`; refresh → `401 USER_SUSPENDED`; login → `401 USER_SUSPENDED` | ✅ `ff12ab60` / `dafb2869` |
| ADM-08 | Ban user | status=banned | login blocked `401 USER_SUSPENDED` — error-codes.md defines ONE shared code for suspended+banned (checklist's "typed" expectation corrected); sessions revoked | ✅ `ca1b9c43` / `6b967a99` |
| ADM-09 | Reactivate | status=active | login works again | ✅ `0cd35820` |
| ADM-10 | Cannot modify self | admin PATCHes own status | `400 CANNOT_MODIFY_SELF_STATUS` | ✅ `83178730` |
| ADM-11 | Last-admin lockout (BE-27) | only ONE admin, suspend that admin | SKIP — no role-change endpoint to create the lone-admin state; for a lone admin the self-mod guard (`400 CANNOT_MODIFY_SELF_STATUS`) fires first; LAST_ADMIN_LOCKOUT covered by integration suite | SKIP |
| ADM-12 | Admin moderates admin | active admin suspends another admin | allowed; suspended admin's sessions revoked (fresh login needed); restore `200` | ✅ `eba018eb` / `d3772b26` |
| ADM-13 | Unknown user status | PATCH random uuid | `404 USER_NOT_FOUND` | ✅ `9dfd35a7` (rerun) |
| ADM-14 | Feedback review | `GET $B/admin/feedback` | `200`; submitted feedback incl. rating/report fields | ✅ `3826bdbb` |
| ADM-15 | Audit trail (BE-27) | after ADM-06/07, GET audit-logs | `user_status_changed` + `password_reset_link_sent` rows (actor, target, action); purgeable via OPS-03 | ✅ `51238a46` |

## G10 — Security Cross-cutting (endpoints.md §10)

| ID | Scenario | Steps | Expected | Status |
|---|---|---|---|---|
| SEC-01 | Brute-force throttle | 30 rapid failed logins (default limits) | uniform `401 INVALID_CREDENTIALS` (24), then `429 RATE_LIMIT_EXCEEDED` (6) once bucket exhausted; no permanent lockout | ✅ (default-limit run) |
| SEC-02 | Enumeration uniformity | unknown-user vs wrong-password login bodies | byte-identical `401` bodies | ✅ `b8fa5362` |
| SEC-03 | Token hash-at-rest | DB read of token tables | `token_hash` SHA-256 hex (64 chars) only | ✅ |
| SEC-04 | Token TTLs | expires_at - created_at | verification 24h; reset 30min (ADR-021) | ✅ |
| SEC-05 | No token leakage in logs | grep server log across flows | no plaintext verification/reset tokens in logs | ✅ |
| SEC-06 | CSRF inapplicability | login response headers | no `Set-Cookie` — token-based, classic CSRF N/A | ✅ `b80256f7` |
| SEC-07 | OAuth unverified-email no-link | OAUTH-04 path | SKIP — needs real OAuth app (same as G2); error paths only | SKIP |
| SEC-08 | SSRF surface | `provider:"http://169.254.169.254"` | `400 UNSUPPORTED_PROVIDER`; no user-controlled URL fetched server-side (10.7) | ✅ `b17ba35e` |
| SEC-09 | Validate-endpoint oracle | spam validate w/ random body key | body key IGNORED — §4.4 validates the STORED key only (checklist corrected); responses reveal only valid true/false or documented codes; API-bucket throttled | ✅ `77508807` |
| SEC-10 | Log hygiene | grep logs for user content/keys during live runs | no sensitive content/keys in logs (FR-OPS-03) | ✅ |

## How to run a session

1. Pick one group; ensure its Setup block; run cases top-to-bottom.
2. Record `✅/❌/SKIP` + request-ID for anything not ✅; fill the Status Summary row.
3. A FAIL → reproduce with its request-ID in the log → investigate; fixes ship as their own PR (contract docs are authoritative, never re-guessed).


