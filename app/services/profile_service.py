"""Create isolated named profiles without enabling legacy authentication."""

from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.core.database import transaction
from app.core.exceptions import AppException
from app.models.user import User
from app.models.user_setting import UserSetting
from app.schemas.common import public
from app.schemas.profile import ProfileCreate
from app.services.common import USER_FIELDS


async def create_profile(data: ProfileCreate) -> dict:
    """Atomically create a normal user and preferences; never find users by name."""
    cfg = get_settings()
    if not cfg.dev_user_id_auth_enabled or cfg.environment != "development":
        raise AppException(404, "NOT_FOUND", "Profile onboarding is not enabled")
    # The schema still requires a unique email. This reserved synthetic address
    # is never delivered to or presented as a verified email address.
    email = f"profile-{data.profile_id.hex}@profiles.readhead.invalid"
    async with transaction() as db:
        user = await db.scalar(
            insert(User)
            .values(
                id=data.profile_id,
                email=email,
                full_name=data.full_name,
                role="user",
                status="active",
                is_active=True,
                is_verified=False,
            )
            .on_conflict_do_nothing(index_elements=[User.id])
            .returning(User)
        )
        if user is None:
            user = await db.get(User, data.profile_id)
            if (
                user is None
                or user.email != email
                or user.full_name != data.full_name
                or user.role != "user"
                or not user.is_active
                or user.status != "active"
            ):
                raise AppException(
                    409,
                    "PROFILE_ID_CONFLICT",
                    "This setup identifier is already in use; start a new profile",
                )
        else:
            db.add(
                UserSetting(
                    user_id=user.id,
                    default_model="gemini-3.5-flash-lite",
                    proactive_assistance_enabled=False,
                )
            )
            await db.flush()
        return {"data": dict(public(user, USER_FIELDS), linked_accounts=[])}
