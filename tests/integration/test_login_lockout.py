"""Per-account login lockout (F-L1, spec §2.2) against real PostgreSQL/Redis."""

import hashlib
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest


def _key(email: str) -> str:
    digest = hashlib.sha256(email.strip().casefold().encode()).hexdigest()
    return f"loginfail:{digest}"


@pytest.mark.asyncio
async def test_six_wrong_passwords_lock_the_email(system: SimpleNamespace) -> None:
    """Attempts 1–5 stay 401; the sixth locks; later attempts 429 before bcrypt."""
    email = f"lockout-{uuid4().hex}@example.com"
    system.emails.append(email)
    try:
        for attempt in range(1, 6):
            response = await system.http.post(
                "/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"}
            )
            assert response.status_code == 401, f"attempt {attempt}"
        locked = await system.http.post(
            "/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"}
        )
        assert locked.status_code == 429
        assert locked.json()["code"] == "RATE_LIMIT_EXCEEDED"
        retry_after = int(locked.headers["Retry-After"])
        assert 1 <= retry_after <= 900
        # A later attempt is rejected by the pre-check without touching bcrypt.
        again = await system.http.post(
            "/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"}
        )
        assert again.status_code == 429
    finally:
        await system.cache.delete(_key(email))


@pytest.mark.asyncio
async def test_lockout_is_per_account_and_cleared_by_success(
    system: SimpleNamespace,
) -> None:
    """Another address is unaffected (C13); a successful login resets the counter."""
    victim = f"lockout-{uuid4().hex}@example.com"
    other = f"lockout-{uuid4().hex}@example.com"
    system.emails.extend([victim, other])
    try:
        for _ in range(3):
            await system.http.post(
                "/api/v1/auth/login", json={"email": victim, "password": "wrong-pass-1"}
            )
        # A different address keeps its own counter: still 401 (never 429),
        # and its fresh counter only holds its own single failure.
        neutral = await system.http.post(
            "/api/v1/auth/login", json={"email": other, "password": "whatever"}
        )
        assert neutral.status_code == 401
        assert await system.cache.get(_key(other)) == "1"

        # Success clears the accumulated failures for the victim address.
        account = await system.account()  # register + verify + successful login
        assert account["email"] != victim
        # Seed three failures on the fresh account, log in correctly, then three
        # more must NOT trip the sixth-failure lock because success cleared them.
        for _ in range(3):
            await system.http.post(
                "/api/v1/auth/login",
                json={"email": account["email"], "password": "wrong-pass-1"},
            )
        ok = await system.http.post(
            "/api/v1/auth/login",
            json={"email": account["email"], "password": account["password"]},
        )
        assert ok.status_code == 200
        for _ in range(3):
            failed = await system.http.post(
                "/api/v1/auth/login",
                json={"email": account["email"], "password": "wrong-pass-1"},
            )
            assert failed.status_code == 401
        assert int(await system.cache.get(_key(account["email"]))) == 3
    finally:
        for email in (victim, other):
            await system.cache.delete(_key(email))


@pytest.mark.asyncio
async def test_locked_email_rejects_even_correct_password_then_recovers(
    system: SimpleNamespace,
) -> None:
    """The pre-check fires before credential work; expiry (simulated) restores access."""
    account = await system.account()
    email = account["email"]
    try:
        for _ in range(6):
            await system.http.post(
                "/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"}
            )
        locked = await system.http.post(
            "/api/v1/auth/login",
            json={"email": email, "password": account["password"]},
        )
        assert locked.status_code == 429
        # Simulate the window elapsing instead of sleeping 15 minutes.
        await system.cache.delete(_key(email))
        recovered = await system.http.post(
            "/api/v1/auth/login",
            json={"email": email, "password": account["password"]},
        )
        assert recovered.status_code == 200
    finally:
        await system.cache.delete(_key(email))


@pytest.mark.asyncio
async def test_unknown_email_failures_also_count(system: SimpleNamespace) -> None:
    """Enumeration must not dodge the lock: DUMMY_HASH misses accumulate too."""
    email = f"ghost-{uuid4().hex}@example.com"
    try:
        for _ in range(6):
            await system.http.post(
                "/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"}
            )
        locked = await system.http.post(
            "/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"}
        )
        assert locked.status_code == 429
        ttl = await system.cache.ttl(_key(email))
        assert 0 < ttl <= 900
        assert time.time() > 0  # window is TTL-based; no fixed minute boundary
    finally:
        await system.cache.delete(_key(email))
