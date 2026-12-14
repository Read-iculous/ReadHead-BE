"""Validate BYOK credentials before encrypted atomic vault replacement."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import redis
from app.core.ai.factory import ProviderFactory
from app.core.auth import Principal
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import decrypt_secret, encrypt_secret, utcnow
from app.models.api_key import UserApiKey
from app.schemas.api_key import ApiKeyCreateRequest, ConnectionTestRequest
from app.schemas.common import public
from app.services.common import settings_for, sync_stamp

FIELDS = (
    "id",
    "provider",
    "base_url",
    "key_hint",
    "is_active",
    "last_validated_at",
    "created_at",
    "updated_at",
)


async def active_credential(
    db: AsyncSession, uid: UUID, provider: str
) -> tuple[str, str | None]:
    """Decrypt a single owned active key into request-local memory.

    Returns ``(decrypted_key, base_url)``; ``base_url`` is the user-supplied
    OpenAI-compatible endpoint for the ``custom`` provider, else ``None``.
    """
    row = await db.scalar(
        select(UserApiKey).where(
            UserApiKey.user_id == uid,
            UserApiKey.provider == provider,
            UserApiKey.is_active.is_(True),
        )
    )
    if not row:
        raise AppException(
            400,
            "NO_ACTIVE_API_KEY",
            "Configure an active key for the selected provider",
        )
    return decrypt_secret(row.encrypted_key), row.base_url


async def active_key(db: AsyncSession, uid: UUID, provider: str) -> str:
    """Decrypt a single owned active key into request-local memory."""
    return (await active_credential(db, uid, provider))[0]


async def list_keys(principal: Principal) -> dict:
    """Return masked metadata; ciphertext is never serialized."""
    async with transaction() as db:
        rows = (
            await db.scalars(
                select(UserApiKey)
                .where(UserApiKey.user_id == principal.user_id)
                .order_by(UserApiKey.provider)
            )
        ).all()
        return {"data": [public(row, FIELDS) for row in rows]}


async def store(principal: Principal, data: ApiKeyCreateRequest) -> dict:
    """Preserve the existing key unless the replacement passes upstream validation."""
    raw = data.api_key.get_secret_value()
    try:
        provider = ProviderFactory.create(data.provider, raw, data.base_url)
        await provider.validate_key()
        if data.provider == "custom":
            # BE-33: a custom endpoint is only accepted when the endpoint is
            # reachable AND the declared model actually serves a completion.
            await provider.probe_model(data.model)
    except AppException as exc:
        if exc.code == "KEY_VALIDATION_FAILED":
            raise AppException(
                400, "KEY_VALIDATION_FAILED", "Provider rejected the new key"
            ) from exc
        raise
    now = utcnow()
    values = dict(
        encrypted_key=encrypt_secret(raw),
        base_url=data.base_url,
        key_hint=raw[:3] + "..." + raw[-4:],
        is_active=data.set_active,
        last_validated_at=now,
        updated_at=now,
    )
    mutex = redis.Mutex(f"lock:apikey:{principal.user_id}:{data.provider}")
    await mutex.acquire()
    try:
        async with transaction() as db:
            result = await db.execute(
                insert(UserApiKey)
                .values(user_id=principal.user_id, provider=data.provider, **values)
                .on_conflict_do_update(
                    index_elements=["user_id", "provider"], set_=values
                )
                .returning(UserApiKey)
            )
            stored = result.scalar_one()
            # F-MODEL-1 (owner report 2026-12-14): the model typed on a BYOK key
            # used to be PROBE-ONLY and silently discarded — AI calls kept the
            # seeded `settings.default_model` (gemini-3.5-flash-lite) and no
            # portal control could change it. Saving an ACTIVE key WITH a model
            # now makes it the user's real default (provider + model) — chat,
            # quick actions and the extension model picker all follow
            # `settings.default_model`. An inactive key never becomes the
            # default (it would 400 NO_ACTIVE_API_KEY at call time).
            if data.set_active and data.model and data.model.strip():
                settings = await settings_for(db, principal.user_id)
                stamp = await sync_stamp(db, principal.user_id)
                settings.default_provider = data.provider
                settings.default_model = data.model.strip()
                settings.version += 1
                settings.updated_at = stamp
            return {"data": public(stored, FIELDS)}
    finally:
        await mutex.release()


async def remove(principal: Principal, provider: str) -> None:
    """Delete only this user's key for a provider and clear a matching default."""
    mutex = redis.Mutex(f"lock:apikey:{principal.user_id}:{provider}")
    await mutex.acquire()
    try:
        async with transaction() as db:
            result = await db.execute(
                delete(UserApiKey)
                .where(
                    UserApiKey.user_id == principal.user_id,
                    UserApiKey.provider == provider,
                )
                .returning(UserApiKey.id)
            )
            if result.scalar_one_or_none() is None:
                raise AppException(404, "API_KEY_NOT_FOUND", "Stored key not found")
            settings = await settings_for(db, principal.user_id)
            if settings.default_provider == provider:
                # Reset under the same user lock discipline as settings PATCH (§4.3).
                stamp = await sync_stamp(db, principal.user_id)
                settings.default_provider = None
                settings.version += 1
                settings.updated_at = stamp
    finally:
        await mutex.release()


async def validate(principal: Principal, provider: str) -> dict:
    """Validate a stored key outside the database transaction."""
    async with transaction() as db:
        row = await db.scalar(
            select(UserApiKey).where(
                UserApiKey.user_id == principal.user_id, UserApiKey.provider == provider
            )
        )
        if not row:
            raise AppException(404, "API_KEY_NOT_FOUND", "Stored key not found")
        cipher = row.encrypted_key
        key = decrypt_secret(cipher)
        base_url = row.base_url
    await ProviderFactory.create(provider, key, base_url).validate_key()
    async with transaction() as db:
        from sqlalchemy import update

        await db.execute(
            update(UserApiKey)
            .where(
                UserApiKey.user_id == principal.user_id,
                UserApiKey.provider == provider,
                UserApiKey.encrypted_key == cipher,
            )
            .values(last_validated_at=utcnow())
        )
    return {"data": dict(valid=True, message="Key validated successfully")}


async def test_connection(
    principal: Principal, data: ConnectionTestRequest
) -> dict:
    """Probe a provider connection without storing anything (BE-33).

    Uses the supplied credentials, falling back to the stored vault row for
    values the caller omits, so the extension's "Test connection" button can
    verify either a draft configuration or saved credentials. A supplied
    ``model`` additionally runs a one-token completion probe, which is how a
    custom endpoint proves the chosen model actually serves requests.
    """
    supplied_key = (
        data.api_key.get_secret_value() if data.api_key is not None else None
    )
    if supplied_key is None or (data.provider == "custom" and not data.base_url):
        async with transaction() as db:
            row = await db.scalar(
                select(UserApiKey).where(
                    UserApiKey.user_id == principal.user_id,
                    UserApiKey.provider == data.provider,
                )
            )
            if supplied_key is None:
                if not row:
                    raise AppException(
                        404,
                        "API_KEY_NOT_FOUND",
                        "Stored key not found; enter an API key to test",
                    )
                supplied_key = decrypt_secret(row.encrypted_key)
            if data.provider == "custom" and not data.base_url:
                if not row or not row.base_url:
                    raise AppException(
                        422,
                        "VALIDATION_ERROR",
                        "base_url is required to test the custom provider",
                        "base_url",
                    )
                data = data.model_copy(update={"base_url": row.base_url})
    provider = ProviderFactory.create(data.provider, supplied_key, data.base_url)
    await provider.validate_key()
    if data.model:
        await provider.probe_model(data.model)
    message = "Connection test passed"
    if data.model:
        message = f"Connection test passed for model {data.model}"
    return {"data": dict(valid=True, message=message)}
