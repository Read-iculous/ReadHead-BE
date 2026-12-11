"""Non-blocking Redis request limits with bounded process-local fallback."""

import hashlib
import time
from collections import OrderedDict

from redis.exceptions import RedisError

from app.core import redis
from app.core.exceptions import AppException

local_counts: OrderedDict = OrderedDict()


LOGIN_FAILURE_LIMIT = 6
LOGIN_FAILURE_WINDOW = 900  # seconds — the locked email waits out the counter TTL
LOGIN_STATE = (
    "local v=redis.call('get',KEYS[1]); "
    "if v then return {v,redis.call('ttl',KEYS[1])} end return {0,-2}"
)

local_login_failures: dict[str, tuple[int, float]] = OrderedDict()


def _login_digest(email: str) -> str:
    return hashlib.sha256(email.strip().casefold().encode()).hexdigest()


async def _login_state(key: str) -> tuple[int, int]:
    """(failure count, seconds left) with the bounded process-local fallback."""
    try:
        count, ttl = await redis.client.eval(LOGIN_STATE, 1, key)
        return int(count or 0), int(ttl)
    except RedisError:
        count, expires_at = local_login_failures.get(key, (0, 0.0))
        remaining = int(expires_at - time.time())
        if count <= 0 or remaining <= 0:
            local_login_failures.pop(key, None)
            return 0, -2
        return count, remaining


async def enforce_login_lockout(email: str) -> None:
    """Reject the attempt before any credential work once the email is locked.

    Per-account brute-force guard (spec §2.2, F-L1): six failed password
    checks inside the window lock the address for the window remainder,
    independent of the per-IP limiter.
    """
    count, ttl = await _login_state(f"loginfail:{_login_digest(email)}")
    if count >= LOGIN_FAILURE_LIMIT and ttl > 0:
        raise AppException(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Too many login attempts. Try again later",
            headers={"Retry-After": str(ttl)},
        )


async def record_login_failure(email: str) -> None:
    """Count one rejected credential check; the sixth locks the email."""
    key = f"loginfail:{_login_digest(email)}"
    count, ttl = await _login_state(key)
    if count >= LOGIN_FAILURE_LIMIT and ttl > 0:
        return  # already locked; enforce_login_lockout rejected before verify
    new_count = count + 1
    expire = LOGIN_FAILURE_WINDOW if count <= 0 else ttl
    try:
        await redis.client.set(key, new_count, ex=expire)
    except RedisError:
        local_login_failures[key] = (new_count, time.time() + expire)
        local_login_failures.move_to_end(key)
        while len(local_login_failures) > 10000:
            local_login_failures.popitem(last=False)
    if new_count >= LOGIN_FAILURE_LIMIT:
        raise AppException(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Too many login attempts. Try again later",
            headers={"Retry-After": str(expire)},
        )


async def clear_login_failures(email: str) -> None:
    """Drop the failure counter after a successful credential check."""
    key = f"loginfail:{_login_digest(email)}"
    try:
        await redis.client.delete(key)
    except RedisError:
        local_login_failures.pop(key, None)


async def enforce_rate(identity: str, group: str, limit: int) -> None:
    """Apply a fixed one-minute window keyed by verified identity or trusted client IP."""
    now = int(time.time())
    window = now // 60
    key = f"rate:{group}:{hashlib.sha256(identity.encode()).hexdigest()}:{window}"
    try:
        count = await redis.client.eval(
            "local n=redis.call('incr',KEYS[1]); if n == 1 then redis.call('expire',KEYS[1],61) end return n",
            1,
            key,
        )
    except RedisError:
        count = local_counts.get(key, 0) + 1
        local_counts[key] = count
        local_counts.move_to_end(key)
        while len(local_counts) > 10000:
            local_counts.popitem(last=False)
    if count > limit:
        raise AppException(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Request rate limit exceeded",
            headers={"Retry-After": str(60 - now % 60)},
        )


async def enforce_email_budget(email: str, limit: int) -> None:
    """Apply a fixed one-hour cap per email address (BE-19 email bombing).

    The budget is shared by verify-email/resend, forgot-password and the admin
    reset-link trigger, and it is consumed for unknown addresses too.
    """
    import hashlib

    now = int(time.time())
    window = now // 3600
    digest = hashlib.sha256(email.strip().casefold().encode()).hexdigest()
    key = f"rate:email_budget:{digest}:{window}"
    try:
        count = await redis.client.eval(
            "local n=redis.call('incr',KEYS[1]); if n == 1 then redis.call('expire',KEYS[1],3601) end return n",
            1,
            key,
        )
    except RedisError:
        count = local_counts.get(key, 0) + 1
        local_counts[key] = count
        local_counts.move_to_end(key)
        while len(local_counts) > 10000:
            local_counts.popitem(last=False)
    if count > limit:
        raise AppException(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Email rate limit exceeded",
            headers={"Retry-After": str(3600 - now % 3600)},
        )
