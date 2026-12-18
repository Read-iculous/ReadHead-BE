# Database Relationships & Entity-Relationship Diagram (ERD)

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ oauth_accounts : "has"
    users ||--o{ auth_sessions : "opens"
    auth_sessions ||--o{ refresh_tokens : "rotates"
    users ||--o{ refresh_tokens : "owns"
    users ||--o{ user_api_keys : "manages"
    users ||--|| user_settings : "configures"
    users ||--o{ conversations : "initiates"
    users ||--o{ reading_history : "logs"
    users ||--o{ highlights : "creates"
    users ||--o{ quiz_records : "takes"
    users ||--o{ ai_feedback : "submits"
    users ||--o{ email_verification_tokens : "verifies"
    users ||--o{ password_reset_tokens : "resets"
    users ||--o{ usage_daily : "accumulates"
    users ||--o{ admin_audit_logs : "acts on"

    conversations ||--o{ messages : "contains"
    messages ||--o{ ai_feedback : "receives"

    users {
        uuid id PK
        string email UK
        string hashed_password
        string full_name
        string avatar_url
        string role
        string status
        boolean is_active
        boolean is_verified
        datetime sync_clock
        datetime created_at
    }

    oauth_accounts {
        uuid id PK
        uuid user_id FK
        string provider
        string provider_user_id
    }

    auth_sessions {
        uuid id PK
        uuid user_id FK
        datetime expires_at
        datetime revoked_at
        string revocation_reason
    }

    refresh_tokens {
        uuid id PK
        uuid user_id FK
        uuid session_id FK
        uuid replaced_by_token_id FK
        string token_hash
        datetime revoked_at
        string revocation_reason
        boolean is_revoked
        datetime expires_at
    }

    user_api_keys {
        uuid id PK
        uuid user_id FK
        string provider
        text encrypted_key
        string key_hint
        boolean is_active
    }

    user_settings {
        uuid id PK
        uuid user_id FK
        string default_provider
        string default_model
        string target_language
        string explanation_level
        jsonb accessibility_profile
        boolean proactive_assistance_enabled
        string proactive_sensitivity
        boolean data_protection_mode
        boolean privacy_mode_enabled
        jsonb blacklisted_domains
        integer version
    }

    conversations {
        uuid id PK
        uuid user_id FK
        uuid reading_session_id
        string title
        text page_url
        string page_title
        integer version
        boolean is_deleted
        datetime created_at
    }

    messages {
        uuid id PK
        uuid conversation_id FK
        string sender_role
        text content
        text selected_context
        string provider_used
        string model_used
        boolean is_grounded
        boolean uncertainty_flag
        text grounding_notes
        datetime created_at
    }

    reading_history {
        uuid id PK
        uuid user_id FK
        text page_url
        string page_title
        text cached_summary
        integer reading_time_seconds
        datetime visited_at
    }

    email_verification_tokens {
        uuid id PK
        uuid user_id FK
        string token_hash UK
        datetime expires_at
        datetime used_at
        datetime created_at
    }

    password_reset_tokens {
        uuid id PK
        uuid user_id FK
        string token_hash UK
        datetime expires_at
        datetime used_at
        datetime created_at
    }

    usage_daily {
        uuid id PK
        uuid user_id FK
        date date
        string provider
        string model
        integer request_count
        bigint input_tokens
        bigint output_tokens
        datetime updated_at
    }

    admin_audit_logs {
        uuid id PK
        uuid actor_user_id FK
        uuid target_user_id FK
        string action
        jsonb details
        string request_id
        datetime created_at
    }

    highlights {
        uuid id PK
        uuid user_id FK
        text page_url
        text highlighted_text
        text user_note
        string color
        integer version
        boolean is_deleted
        datetime created_at
        datetime updated_at
    }

    quiz_records {
        uuid id PK
        uuid user_id FK
        text page_url
        jsonb questions_payload
        jsonb user_answers
        integer score
        datetime created_at
    }

    ai_feedback {
        uuid id PK
        uuid user_id FK
        uuid message_id FK
        string rating
        string report_reason
        text comment
        datetime created_at
        datetime updated_at
    }

    system_feedback {
        uuid id PK
        uuid user_id FK
        string category
        text message
        text page_url
        string status
        datetime created_at
        datetime updated_at
    }
```

## 2. Foreign Key & Cascade Policies
- **User Cascade**: When a `user` is deleted, all dependent records (`oauth_accounts`, `auth_sessions`, `refresh_tokens`, `user_api_keys`, `user_settings`, `conversations`, `reading_history`, `highlights`, `quiz_records`, `ai_feedback`, `email_verification_tokens`, `password_reset_tokens`, `usage_daily`, `system_feedback`) are **CASCADED** (`ON DELETE CASCADE`).
- **Admin Audit Trail**: `admin_audit_logs.actor_user_id` is **CASCADED** (`ON DELETE CASCADE` — audit rows of a deleted admin actor are removed), while `admin_audit_logs.target_user_id` is **SET NULL** (`ON DELETE SET NULL` — deleting a targeted account preserves the audit row; see schema §2.16; Live since BE-27, migration `0009`).
- **Session Cascade**: Physical deletion of an `auth_sessions` row cascades its refresh-token chain. Logout normally revokes the row instead of deleting it. Token `[session_id, user_id]` must reference the matching session owner.
- **Conversation Cascade**: When a `conversation` is deleted, child `messages` are **CASCADED** (`ON DELETE CASCADE`).
- **Message Cascade**: When a `message` is deleted, its `ai_feedback` is **CASCADED**.
- **`reading_history.is_bookmarked` note**: the column was **dropped by migration `0010`** — it no longer exists in the schema or in `app/models/reading_history.py`, and it was never exposed by any endpoint or sync payload. Bookmarks are not a backend feature.
- **Token tables note**: `email_verification_tokens` and `password_reset_tokens` store only SHA-256 hex digests of single-use 256-bit URL-safe tokens (unique `token_hash`, nullable `used_at`); TTLs are `VERIFICATION_TOKEN_TTL_HOURS` = 24h and `PASSWORD_RESET_TOKEN_TTL_MINUTES` = 30 minutes per ADR-021 (Live since BE-19, migration `0005`).
- **`usage_daily` note**: unique `[user_id, date, provider, model]` with atomic upsert-increment counters (implemented — BE-20, migration `0006`); not part of `/sync`.
- **Index Recommendations**:
  - `users(email)`: Unique index.
  - `user_api_keys(user_id, provider)`: Unique index.
  - `reading_history(user_id, visited_at DESC)`: B-tree index for efficient pagination.
  - `highlights(user_id, md5(page_url))`: B-tree expression index for page-level highlight retrieval with bounded entries. Queries also compare the full URL; ownership and cascade relationships are unchanged.
  - `conversations(user_id, updated_at DESC)`: Index for recent conversation lookups.
  - `messages(conversation_id, created_at ASC)`: Chronological retrieval.
  - `quiz_records(user_id, created_at DESC)`: Historical quiz reviews.
  - `ai_feedback(user_id, message_id)`: Unique index enforcing one active rating per user per message.

- Session validation/chain indexes and tombstone-inclusive sync indexes: see `.docs/database/schema.md` §3.

Named profile onboarding uses the existing one-to-one users → user_settings relation in a single transaction. No relationships or cascade rules change. It does not create AuthSession/OAuthAccount records.
