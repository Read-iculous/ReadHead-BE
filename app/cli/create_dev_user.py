"""Create/reuse one local extension-development identity without login credentials."""

import argparse
import asyncio
import json

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import engine, transaction
from app.models.user import User
from app.models.user_setting import UserSetting


async def create(email: str, name: str) -> dict:
    """Create account/settings only when the explicit local identity mode is enabled."""
    if not get_settings().dev_user_id_auth_enabled:
        raise SystemExit("Enable DEV_USER_ID_AUTH_ENABLED in development first")
    async with transaction() as db:
        user = await db.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email, full_name=name, is_verified=True)
            db.add(user)
            await db.flush()
            db.add(UserSetting(user_id=user.id))
        return {"user_id": str(user.id), "email": user.email}


def main() -> None:
    """Print a non-secret user identifier for the local extension's connect form."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", default="reader@readhead.local")
    parser.add_argument("--name", default="Local Reader")
    args = parser.parse_args()

    async def run() -> None:
        try:
            print(json.dumps(await create(args.email.strip().casefold(), args.name)))
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
