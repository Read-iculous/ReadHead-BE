"""Versioned API route registration."""

from fastapi import APIRouter

from app.core.config import get_settings
from app.routers import (
    admin,
    ai,
    api_keys,
    conversations,
    health,
    quiz,
    reading,
    sync,
    users,
)

api_router = APIRouter(prefix="/api/v1")
for module in (
    health,
    users,
    api_keys,
    ai,
    conversations,
    reading,
    quiz,
    sync,
    admin,
):
    api_router.include_router(module.router)

# Portal JWT auth (FE-20/FE-37) is registered ALWAYS — the Web Portal and the
# extension must run against the same deployment (ADR-01 dual delivery, owner
# decision 2026-12-13). The dev-User-ID onboarding router stays opt-in.
from app.routers import auth

api_router.include_router(auth.router)
if get_settings().dev_user_id_auth_enabled:
    from app.routers import profiles

    api_router.include_router(profiles.router)
