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

# Legacy route registration is disabled in the default User-ID flow:
# from app.routers import auth
# api_router.include_router(auth.router)
# Explicit rollback: set DEV_USER_ID_AUTH_ENABLED=false and restart.
if not get_settings().dev_user_id_auth_enabled:
    from app.routers import auth

    api_router.include_router(auth.router)
else:
    from app.routers import profiles

    api_router.include_router(profiles.router)
