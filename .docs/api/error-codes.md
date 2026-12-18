# Standard API Error Codes

## 1. Error Response Format
All non-2xx responses from ReadHead-BE follow the standardized JSON structure:

```json
{
  "detail": "Human-readable explanation of what went wrong",
  "code": "STANDARDIZED_ERROR_CODE",
  "field": "optional_name_of_invalid_field"
}
```

---

## 2. Error Code Registry

Each code carries a **Status**: `Live` (implemented), `Planned` / `Planned (BE-xx)` (contract documented, not yet implemented — the `BE-xx` label references the implementation task when one exists; see `implementation-status.md`) or `Reserved` (registered but currently unused).

### 2.1 Authentication & Authorization (`401`, `403` — Feature A)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `401` | `UNAUTHORIZED` | Authentication credentials missing, invalid or malformed | Live |
| `401` | `INVALID_CREDENTIALS` | Incorrect email or password (`POST /auth/login`); wrong `current_password` on change-email (§3.5) and change-password (§3.9, Live since BE-29) | Live |
| `401` | `TOKEN_EXPIRED` | Access token has expired; client should refresh | Live |
| `401` | `TOKEN_INVALID` | Malformed or improperly signed JWT | Live |
| `401` | `REFRESH_TOKEN_EXPIRED` | Refresh token expired; user must log in again | Live |
| `401` | `REFRESH_TOKEN_REVOKED` | Session/token revoked by logout/security, or rotated token used outside grace; does not automatically revoke unrelated sessions | Live |
| `401` | `REFRESH_TOKEN_MISMATCH` | Refresh token decodes but belongs to a different session than the access token's `sid` (`POST /auth/logout`). Anti-enumeration: uniform 401 revealing nothing about other sessions. Anti-enumeration: **Live since BE-32** — undecodable tokens keep `TOKEN_INVALID` | Live |
| `401` | `USER_SUSPENDED` | Account has been suspended or banned by administrator | Live |
| `403` | `ACCOUNT_INACTIVE` | Account has been deactivated | Reserved |
| `403` | `EMAIL_NOT_VERIFIED` | Account email has not been verified. The **OAuth path is Live** (OAuth sign-in where the identity provider indicates the email is not verified returns this code at `POST /auth/oauth/google`). The **password-login gate is Live since BE-19**: password login of a registered-but-unverified account (`POST /auth/login`, response includes `can_resend: true`). Resolution: `POST /auth/verify-email/resend` then `POST /auth/verify-email` | Live (BE-19) |
| `403` | `FORBIDDEN_RESOURCE` | User does not own the requested resource | Live |

### 2.2 Validation & Client Errors (`400`, `422`)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `422` | `VALIDATION_ERROR` | General schema validation failure, including NUL/invalid Unicode in PostgreSQL-bound text and email exceeding 255 characters after normalization; domain-specific cases below take precedence | Live |
| `400` | `INVALID_JSON` | Malformed JSON request body | Live |
| `400` | `OAUTH_EMAIL_MISSING` | OAuth provider account has no public or verified email address | Live |
| `400` | `CANNOT_MODIFY_SELF_STATUS` | Administrators cannot suspend, ban, or alter their own account status | Live |
| `400` | `LAST_ADMIN_LOCKOUT` | Suspending or banning the **last active administrator** is rejected (`PATCH /admin/users/{id}/status`, Live since BE-27). Moderating other administrators remains allowed; the last admin must always be able to act on everyone else | Planned (BE-27) |
| `400` | `QUIZ_ALREADY_SUBMITTED` | Quiz has already been submitted and graded; submitted quizzes cannot be retaken (no retry/reset path) | Live |
| `400` | `UNSUPPORTED_LANGUAGE` | Unsupported language value: `ui_language` outside `{vi, en}` in `PATCH /users/me/settings`, or `target_language` outside the supported translation set (`vi`, `en`, `ja`, `zh`, `ko`, `fr`, `de`, `es`) in settings PATCH or `POST /ai/stream` | Live (BE-21) |
| `409` | `EMAIL_ALREADY_EXISTS` | `PATCH /users/me` email change (authenticated caller only — no unauthenticated enumeration surface) | Live |
| `403` | `ADMIN_DELETE_FORBIDDEN` | An administrator attempting `DELETE /users/me` on their own admin account is rejected — admin removal must go through another admin's lifecycle action (file 09). Owner decision 2026-12-12 (validation 06 F05-C7) | Live |
| `400` | `INVALID_PROVIDER_MODEL_PAIR` | The custom provider was addressed without a usable `base_url` — the stored `custom` key row is missing its endpoint (`ProviderFactory.create`, BE-33; surfaces with `field="base_url"`). Formerly the settings provider/model whitelist check (BE-32); that check was **removed** in BE-33 — any model now syncs through PATCH/sync. | Live (narrowed scope) |
| `422` | `INVALID_ANSWER_SET` | Quiz submit answer set does not map the generated questions — missing answers, extra answers or a `question_id` not belonging to the quiz (`POST /quiz/{id}/submit`); rejected before grading without consuming the attempt. Answer-value type/range violations remain `VALIDATION_ERROR`. **Live since BE-32** (endpoints §6.2) | Live |

#### Email Verification & Password Reset (`400` — Feature A, implemented BE-19)
Token semantics: unknown/already-consumed → `*_INVALID`; known-but-past-expiry → `*_EXPIRED`. Plaintext tokens exist only in email links; the database stores SHA-256 hashes only. **All four codes below are Live since BE-19 (2026-11-29).**
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `400` | `VERIFICATION_TOKEN_EXPIRED` | Verification token known but past its 24h TTL (`POST /auth/verify-email`); user must request a resend | Live (BE-19) |
| `400` | `VERIFICATION_TOKEN_INVALID` | Verification token unknown or already consumed (single use) (`POST /auth/verify-email`) | Live (BE-19) |
| `400` | `RESET_TOKEN_EXPIRED` | Password reset token known but past its 30-minute TTL (`POST /auth/reset-password`); user must request a new link | Live (BE-19) |
| `400` | `RESET_TOKEN_INVALID` | Password reset token unknown or already consumed (single use) (`POST /auth/reset-password`) | Live (BE-19) |
| `400` | `SAME_PASSWORD` | The submitted new password equals the account's current secret (`POST /auth/reset-password`); the reset link stays live - submit a different password. Owner decision F04-C6 (2026-12-11) | Live |

### 2.3 Not Found (`404`)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `404` | `NOT_FOUND` | Unmatched route (no endpoint registered at the requested path) | Live |
| `404` | `USER_NOT_FOUND` | User entity not found | Live |
| `404` | `API_KEY_NOT_FOUND` | No API key found for requested provider | Live |
| `404` | `CONVERSATION_NOT_FOUND` | Conversation session ID not found | Live |
| `404` | `MESSAGE_NOT_FOUND` | Message ID not found. Also returned by `POST /ai/feedback` for a Privacy-Mode ephemeral message (never persisted, so the `ai_feedback.message_id` FK target does not exist), and for a message belonging to another user — ownership failures and absence are indistinguishable (anti-enumeration, BE-15) | Live |
| `404` | `HIGHLIGHT_NOT_FOUND` | Highlight ID not found, unowned, or already tombstoned (also for `PATCH /reading/highlights/{id}` edits) | Live |
| `404` | `QUIZ_NOT_FOUND` | Quiz ID not found, belongs to another user, or was tombstoned. Also covers ephemeral Privacy-Mode quizzes whose Redis cache entry has expired (30-minute TTL) — expiry is indistinguishable from absence | Live |

### 2.4 Privacy & Sensitive Data (`400` — Feature H)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `400` | `SENSITIVE_DATA_DETECTED` | Request text contains credentials, keys, or PII. Blocked by default policy | Live |
| `400` | `DOMAIN_BLOCKED_BY_PRIVACY`| Target domain is in user's privacy blacklist (`/ai/check-sensitive`, `/ai/stream`, `/ai/proactive-suggest`); not bypassable by `bypass_protection` | Live |

### 2.5 Multi-Device Synchronization & Concurrency (`409`, `410` — Feature J)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `409` | `SYNC_CONFLICT` | Stale version detected. Target record was updated by another device. Also returned for a **duplicate `create` push** (an `entity_id` that already exists on the server, tombstoned included — §8.2); `create` mutations are otherwise accepted without `base_version` and the server assigns the initial version | Live |
| `409` | `SETTINGS_VERSION_CONFLICT` | Stale optimistic `version` on `PATCH /users/me/settings` — settings were changed on another device; the response carries the server record and the client's submitted version for conflict resolution (endpoints §3.4). **Live since BE-32**; sync push version conflicts remain `SYNC_CONFLICT` | Live |
| `409` | `CONVERSATION_BUSY` | Conversation is actively streaming tokens in another tab session. Applies to binding (§5.5 — Live). Single delete while streaming (`DELETE /conversations/{id}` — client must stop the stream first) and the per-row skip in bulk delete (`DELETE /conversations`) are **Live since BE-26** | Live |
| `410` | `CURSOR_EXPIRED` | Cursor retention anchor older than 30 days; rebuild synced cache while preserving drafts, credentials and pending mutations | Live |
| `400` | `INVALID_SYNC_CURSOR` | Invalid Base64url cursor, unsupported version or invalid tuple/checkpoint fields | Live |
| `400` | `INVALID_SYNC_MUTATION` | Malformed mutation schema/payload, unsupported entity type/action, or invalid entity fields; an invalid batch is atomic and applies no changes | Live |

### 2.6 AI Gateway & BYOK Errors (`400`, `502`, `504` — Features C & E)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `400` | `NO_ACTIVE_API_KEY` | User has not configured an active API key for the provider (also returned by `/ai/stream` after the default provider is removed via `DELETE /api-keys/{provider}`) | Live |
| `400` | `KEY_VALIDATION_FAILED` | Key rejected by provider during the validate/pre-flight flows (`POST /api-keys/{provider}/validate` and the validation gate of `POST /api-keys`); the provider responded and refused the key. Mid-stream auth rejections map to `403 UPSTREAM_KEY_INVALID` instead | Live |
| `400` | `UNSUPPORTED_PROVIDER` | Unsupported provider string in body, settings or provider path; missing required fields and wrong data types remain `422 VALIDATION_ERROR` | Live |
| `400` | `UNSUPPORTED_MODEL` | **Removed in BE-33** — the per-provider model whitelist was dropped; any non-blank model name (≤ 200 characters) is dispatched. An upstream unknown-model/deprecated-model response now surfaces as `502 UPSTREAM_AI_ERROR` (carrying the provider's message); a missing model for the `custom` provider returns `422 VALIDATION_ERROR` with `field="model"` instead. Clients should treat this code as retired. | Retired (2026-12-06) |
| `400` | `TAB_CONTEXT_MISMATCH` | Inbound request mixed conversation ID with incompatible tab context | Live |
| `422` | `UNREPRESENTATIVE_SOURCE` | Extracted page content insufficient to generate grounded response or quiz | Live |
| `403` | `UPSTREAM_KEY_INVALID` | Provider rejected the stored user key with an auth error while a stream was already running (`POST /ai/stream` mid-stream `event: error`; implemented). Validate/pre-flight key checks keep `400 KEY_VALIDATION_FAILED`. Distinct from `UPSTREAM_AI_ERROR` so clients route to key management. Key is not auto-deleted | Live |
| `502` | `UPSTREAM_AI_ERROR` | Provider API (OpenAI/Gemini/Claude) returned an error; on `POST /api-keys/{provider}/validate`, detail `"provider unreachable"` means the provider could not be reached — not that the key is bad | Live |
| `502` | `UPSTREAM_QUOTA_EXCEEDED` | User's provider quota/credit has been exhausted. A provider-side `429` returned mid-stream maps onto this code (endpoints §5.2) — no separate provider-429 error code exists | Live |
| `503` | `UPSTREAM_UNAVAILABLE` | Provider-side overload/outage: a mid-stream SSE error frame with code `503`/status `UNAVAILABLE` (e.g. Gemini "high demand"). Deliberately NOT `UPSTREAM_AI_ERROR` so callers never auto-retry a re-prompt against an overloaded provider | Live |
| `504` | `UPSTREAM_AI_TIMEOUT` | Provider took too long to begin streaming | Live |

### 2.7 Server & System Errors (`500`, `503` — Feature L)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `500` | `INTERNAL_SERVER_ERROR` | Unhandled runtime exception | Live |
| `500` | `DATABASE_ERROR` | Database connection or execution failure | Live |
| `500` | `ENCRYPTION_ERROR` | Key decryption failure (invalid master key) | Live |
| `500` | `PERSISTENCE_FAILED` | Failed to atomically commit stream completion and assistant message to database | Live |
| `503` | `DEPENDENCY_UNHEALTHY` | Registered for database connection failure (hard service outage). **Reserved — no code path currently raises it**; health probes report dependency state instead (§1.1). Kept in the registry like `ACCOUNT_INACTIVE` | Reserved |
| `503` | `REFRESH_TEMPORARILY_UNAVAILABLE` | Refresh lock timeout or recently rotated token with unavailable grace result; Retry-After: 1, no global logout | Live |
| `503` | `SERVICE_DEGRADED` | Ephemeral feature temporarily unavailable due to Redis downtime (ephemeral quiz submit/cache cleanup, sync lock contention — all **Live since BE-31**). Second semantic: **OAuth provider login is not configured** — `POST /auth/oauth/google|github` when the provider's client credentials are absent from configuration (`auth_service.oauth`) | Live |

### 2.8 Rate Limiting & Concurrency (`429` — Platform Ops & Guardrails)
| HTTP Status | Error Code | Description | Status |
|---|---|---|---|
| `429` | `RATE_LIMIT_EXCEEDED` | Request rate limit exceeded for IP or user. On `POST /auth/login` also the per-account lockout: six failed password checks for one address inside a 15-minute window lock that address (`Retry-After` = remaining lock seconds) — see endpoints §2.2 | Live |
| `429` | `STREAM_CONCURRENCY_EXCEEDED` | Maximum active concurrent SSE streams exceeded (max 2 active streams per user); the response carries a `Retry-After` header (value `30` — the slot lease TTL in seconds) indicating when a slot is expected to free up (endpoints §5.2) | Live |

---

## 3. Error → Client Action Matrix

A summary of how the client should react to each error group. Codes within a group share the same recovery path; the canonical per-endpoint contracts remain in `endpoints.md`. The universal rule across all groups: **never silently auto-resubmit a failed AI request** (FR-ERR, Feature K) — retries are bounded, user-visible and draft-preserving.

| Error group | Codes | Client action |
|---|---|---|
| **Auth & session** (`401`/`403`) | `TOKEN_EXPIRED`, `UNAUTHORIZED`, `TOKEN_INVALID`, `INVALID_CREDENTIALS`, `REFRESH_TOKEN_EXPIRED`, `REFRESH_TOKEN_REVOKED`, `REFRESH_TOKEN_MISMATCH`, `USER_SUSPENDED`, `EMAIL_NOT_VERIFIED`, `FORBIDDEN_RESOURCE` | `TOKEN_EXPIRED`: refresh once and retry the request. Other `REFRESH_TOKEN_*` / `UNAUTHORIZED`: clear stored tokens and sign in again (no background retry loop). `USER_SUSPENDED`: show the blocked-state screen. `EMAIL_NOT_VERIFIED`: offer `POST /auth/verify-email/resend`. `FORBIDDEN_RESOURCE`: hide the action; do not retry. |
| **Email verification, reset & OAuth identity** (`400`) | `VERIFICATION_TOKEN_EXPIRED`, `VERIFICATION_TOKEN_INVALID`, `RESET_TOKEN_EXPIRED`, `RESET_TOKEN_INVALID`, `OAUTH_EMAIL_MISSING` | Token codes: expired → request a fresh link (`POST /auth/verify-email/resend` or a new reset email); invalid → check the emailed link (open or copy it fully from the original email; single-use tokens cannot be reused) and do not retry the same token. `OAUTH_EMAIL_MISSING`: the provider exposed no verified email — register or sign in with email and password instead; do not retry the same provider identity. |
| **BYOK key problems** | `NO_ACTIVE_API_KEY`, `KEY_VALIDATION_FAILED`, `UPSTREAM_KEY_INVALID` | Route the user to key management (`POST /api-keys`, §4.2) to add/replace the provider key, then retry the action manually. Never auto-retry; `UPSTREAM_KEY_INVALID` does not mean the key was deleted. |
| **Provider quota & upstream faults** | `UPSTREAM_QUOTA_EXCEEDED` (includes provider mid-stream 429), `UPSTREAM_AI_ERROR`, `UNREPRESENTATIVE_SOURCE`, `504 UPSTREAM_AI_TIMEOUT` | Preserve drafts/partial text. Show provider-side guidance (quota/credits, provider outage/timeout). Manual retry only after user action; `UNREPRESENTATIVE_SOURCE` requires better source text, not a retry. |
| **Platform rate limiting & concurrency** (`429`) | `RATE_LIMIT_EXCEEDED`, `STREAM_CONCURRENCY_EXCEEDED` | Honor the `Retry-After` header — never assume a value. For streams, stop one of the active streams first, then retry once after the wait. |
| **Privacy & sensitive data** | `SENSITIVE_DATA_DETECTED`, `DOMAIN_BLOCKED_BY_PRIVACY` | Do not resend the request unchanged. For sensitive content, offer the explicit user-confirmation override (`bypass_protection`, §5.1). For a blocked domain, explain the blacklist — it is not bypassable; the user must remove the domain from their own blacklist. |
| **Sync conflict & concurrency** (`409`/`410`) | `SYNC_CONFLICT`, `SETTINGS_VERSION_CONFLICT`, `CONVERSATION_BUSY`, `CURSOR_EXPIRED` | Pull fresh state (`POST /sync/pull`, §8.1), surface a conflict-resolution UI (never silent overwrite), then re-apply and resubmit with a fresh `base_version`. `CONVERSATION_BUSY`: stop the streaming tab first. `CURSOR_EXPIRED`: full resync preserving drafts, credentials and pending mutations. |
| **Malformed sync/quiz input** (`400`/`422`) | `VALIDATION_ERROR`, `INVALID_JSON`, `INVALID_SYNC_CURSOR`, `INVALID_SYNC_MUTATION`, `INVALID_ANSWER_SET`, `UNSUPPORTED_PROVIDER`, `UNSUPPORTED_LANGUAGE`, `INVALID_PROVIDER_MODEL_PAIR` (custom endpoint without a stored `base_url`, BE-33), `TAB_CONTEXT_MISMATCH`, `QUIZ_ALREADY_SUBMITTED` | Fix the request client-side using the `field` attribution (bad cursor → reset to full pull; bad mutation → fix or drop the element and resubmit the batch; bad answer set → re-render the quiz; `INVALID_PROVIDER_MODEL_PAIR` → re-save the custom key with its base URL). No retry without a user-visible correction.5). `QUIZ_ALREADY_SUBMITTED`: do not retry — submitted quizzes cannot be retaken; offer generating a new quiz. |
| **Admin moderation** (`400`) | `CANNOT_MODIFY_SELF_STATUS`, `LAST_ADMIN_LOCKOUT` | Do not retry — the action is rejected by policy (administrators cannot change their own status, nor lock out the last active administrator). Surface the policy explanation; another administrator must act (a second active admin must exist for `LAST_ADMIN_LOCKOUT` to clear). |
| **Server & degradation** (`5xx`) | `INTERNAL_SERVER_ERROR`, `DATABASE_ERROR`, `ENCRYPTION_ERROR`, `PERSISTENCE_FAILED`, `SERVICE_DEGRADED`, `DEPENDENCY_UNHEALTHY`, `REFRESH_TEMPORARILY_UNAVAILABLE` | Preserve local state/drafts. Retry idempotent reads after a delay. `PERSISTENCE_FAILED`: keep the text in UI memory ("Not saved") and offer copying — no retry-save exists. `REFRESH_TEMPORARILY_UNAVAILABLE`: retry refresh at most twice (`Retry-After: 1`), then require explicit sign-in. `SERVICE_DEGRADED` (`Retry-After` present): retry later; the feature is temporarily unavailable, data is not lost. |

## Named profile onboarding

| Code | HTTP | Status | Meaning |
|---|---|---|---|
| PROFILE_ID_CONFLICT | 409 | Live | Setup UUID is already associated with another/non-active profile; no role/status/name is changed and no account is attached. Preserve the form and start a fresh setup ID for a new profile. |

`POST /profiles` also uses shared `VALIDATION_ERROR` (422), `RATE_LIMIT_EXCEEDED` (429) and `NOT_FOUND` (404 when disabled). No automatic POST retry is implied.
