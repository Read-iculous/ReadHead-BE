"""User-ID admission for the extension; legacy JWT kept for explicit rollback."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import decode_token, utcnow
from app.models.auth_session import AuthSession
from app.models.user import User

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    """Detached identity safe to retain across an SSE request."""

    user_id: UUID
    session_id: UUID
    role: str
    development: bool = False


async def get_user_by_id(
    user_id: str | None = Header(None, alias="X-User-ID"),
) -> Principal:
    """Resolve the active local user without any JWT/refresh-token fallback."""
    if not get_settings().dev_user_id_auth_enabled:
        raise AppException(401, "UNAUTHORIZED", "User-ID access is disabled")
    if not isinstance(user_id, str):
        raise AppException(
            401, "UNAUTHORIZED", "X-User-ID header is required", "X-User-ID"
        )
    try:
        uid = UUID(user_id)
    except ValueError as exc:
        raise AppException(
            401, "UNAUTHORIZED", "X-User-ID must be a UUID", "X-User-ID"
        ) from exc
    async with transaction() as db:
        user = await db.get(User, uid)
        if not user:
            raise AppException(401, "UNAUTHORIZED", "Development user not found")
        if user.status != "active" or not user.is_active:
            raise AppException(401, "USER_SUSPENDED", "Account is not active")
        return Principal(user.id, user.id, user.role, development=True)


# Legacy flow retained, but NOT selected in the default User-ID configuration.
# Previously: get_current_user = get_user_from_jwt (Bearer + AuthSession).
async def get_user_from_jwt(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> Principal:
    """Legacy JWT resolver; used only after explicitly disabling User-ID mode."""
    if credentials is None:
        raise AppException(
            401,
            "UNAUTHORIZED",
            "Bearer authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    claims = decode_token(credentials.credentials, "access")
    async with transaction() as db:
        user = await db.get(User, UUID(claims["sub"]))
        session = await db.get(AuthSession, UUID(claims["sid"]))
        if not user or not session or session.user_id != user.id:
            raise AppException(401, "UNAUTHORIZED", "Session no longer exists")
        if user.status != "active" or not user.is_active:
            raise AppException(401, "USER_SUSPENDED", "Account is not active")
        if session.revoked_at or session.expires_at <= utcnow():
            raise AppException(401, "UNAUTHORIZED", "Session has ended")
        return Principal(user.id, session.id, user.role)


# Choose once at startup so OpenAPI reflects the active flow, not both schemes.
get_current_user = (
    get_user_by_id if get_settings().dev_user_id_auth_enabled else get_user_from_jwt
)


async def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> Principal | None:
    """Legacy optional JWT resolver; its auth routes are disabled in User-ID mode."""
    if get_settings().dev_user_id_auth_enabled or credentials is None:
        return None
    try:
        return await get_user_from_jwt(credentials)
    except AppException:
        return None


async def require_admin(current: Principal = Depends(get_current_user)) -> Principal:
    """Restrict administrative resources to active administrators."""
    if current.role != "admin":
        raise AppException(403, "FORBIDDEN_RESOURCE", "Administrator access required")
    return current


async def revalidate_principal(db: AsyncSession, principal: Principal) -> None:
    """Recheck admission after the service's user lock, including local identities."""
    if principal.development:
        if not get_settings().dev_user_id_auth_enabled:
            raise AppException(401, "UNAUTHORIZED", "Development access is disabled")
        user = await db.get(User, principal.user_id, populate_existing=True)
        if not user:
            raise AppException(401, "UNAUTHORIZED", "Development user not found")
        if user.status != "active" or not user.is_active:
            raise AppException(401, "USER_SUSPENDED", "Account is not active")
        return
    from app.services.auth_service import checked_session

    await checked_session(db, principal.user_id, principal.session_id, False)
