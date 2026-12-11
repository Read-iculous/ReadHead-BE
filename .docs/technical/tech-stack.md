# Technical Stack

## 1. Core Stack
| Layer | Technology | Version / Specification | Purpose |
|---|---|---|---|
| **Language** | Python | 3.10+ | Primary language, using type hinting & async/await |
| **Framework** | FastAPI | 0.110+ | High-performance async web framework |
| **ASGI Server** | Uvicorn | Standard (uvloop) | Production-ready ASGI server |
| **Database** | PostgreSQL | 15+ / 16+ | Primary ACID-compliant relational data store |
| **In-Memory Cache & Limiter** | Redis | 7.0+ | Fast in-memory cache, rate limiting, and token revocation |
| **ORM** | SQLAlchemy | 2.0+ (asyncio mode) | Object-relational mapping with async query execution |
| **DB Driver** | asyncpg | 0.29+ | High-performance asynchronous PostgreSQL driver |
| **Migrations** | Alembic | 1.13+ | Schema version control & migration management |
| **Validation** | Pydantic | V2 (2.6+) | Data validation and JSON serialization/deserialization |
| **Configuration**| pydantic-settings | 2.2+ | Type-safe environment variable management |

## 2. Authentication & Cryptography
| Component | Library | Purpose |
|---|---|---|
| **JWT Tokens** | `python-jose[cryptography]` / `PyJWT` | Encoding and decoding access/refresh tokens |
| **Password Hashing** | `passlib[bcrypt]` | Secure salted bcrypt hashing for email/pass auth |
| **Key Vault Encryption** | `cryptography` (AES-256-GCM) | Symmetric encryption of user-provided LLM API keys |
| **OAuth2 Clients** | `httpx` + `authlib` | Google & GitHub OAuth2 token exchange and profile fetch |
| **Transactional Email** | `httpx` (direct REST) | Email verification & password-reset delivery via the Resend HTTPS API (`RESEND_API_KEY`); no dedicated SDK (see `.docs/technical/dependencies.md`) |

## 3. External AI Integration
| Provider | Integration Method | Supported Models |
|---|---|---|
| **Google Gemini** | Google GenAI SDK / Async HTTP | Any Gemini model (suggestions: `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`; 1.x/2.x are no longer granted to new Google accounts) |
| **OpenAI** | Official `openai` Python SDK (Async) | Any OpenAI model (suggestions: `gpt-4o-mini`, `gpt-4o`) |
| **Anthropic** | Official `anthropic` Python SDK (Async) | Any Claude model (suggestions: `claude-3-5-sonnet`, `claude-3-haiku`) |
| **Custom (BE-33)** | `openai` Python SDK with a user-supplied `base_url` | Any model the endpoint serves — OpenRouter, Groq, Ollama, vLLM, LiteLLM… |

**BE-33 — any-model policy (Live)**: the per-provider model whitelist
(`400 UNSUPPORTED_MODEL`) was removed. Every non-blank model name (≤ 200
characters) is accepted and dispatched; an upstream unknown/deprecated model
surfaces as `502 UPSTREAM_AI_ERROR` carrying the provider's message. The
`custom` provider stores a user-supplied OpenAI-compatible `base_url` next to
the encrypted key; storing a custom key requires a live connection test plus a
one-token model probe (`POST /api-keys/test` verifies draft or stored
credentials without saving anything).

## 4. Testing & Code Quality
| Purpose | Tool | Configuration |
|---|---|---|
| **Test Runner** | `pytest`, `pytest-asyncio` | Full async fixture & execution support |
| **HTTP Testing** | `httpx` (AsyncClient) | Testing API endpoints asynchronously |
| **Code Formatter** | `black` | Line length 88 |
| **Import Sorter** | `isort` | Standard multi-line formatting |
| **Linting** | `ruff` | PEP8 & bug detection |
| **Type Checking** | `mypy` | Strict type validation |
