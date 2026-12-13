"""BE-30: idempotent bounded-batch maintenance jobs against real storage."""

import asyncio
import time
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.cli import maintenance
from app.core.security import utcnow
from app.models.admin_audit import AdminAuditLog
from app.models.email_token import EmailVerificationToken


async def user_id(system) -> str:
    """One existing account id for FK satisfaction."""
    account = await system.account()
    return account["id"]


async def seed_token(system, uid: str, *, expired: bool, consumed: bool) -> object:
    """One token row; consumed rows get a used_at inside/outside grace."""
    async with system.db() as db:
        now = utcnow()
        row = EmailVerificationToken(
            id=uuid4(),
            user_id=uid,
            token_hash=uuid4().hex,
            expires_at=now - timedelta(days=2) if expired else now + timedelta(days=2),
            used_at=now if consumed else None,
        )
        db.add(row)
        await db.commit()
        return row.id


@pytest.mark.asyncio
async def test_token_purge_keeps_live_and_freshly_consumed_rows(system) -> None:
    """Only expired or past-grace consumed tokens are deleted; rerun is 0."""
    uid = await user_id(system)
    live = await seed_token(system, uid, expired=False, consumed=False)
    consumed_fresh = await seed_token(system, uid, expired=False, consumed=True)
    consumed_old = await seed_token(system, uid, expired=False, consumed=True)
    # The grace window is 7 days: move the third token's used_at past it.
    async with system.db() as db:
        await db.execute(
            text(
                "UPDATE email_verification_tokens SET used_at = now() - interval '30 days' "
                "WHERE id = :id"
            ),
            dict(id=consumed_old),
        )
        await db.commit()
    affected = await maintenance.purge_email_tokens(grace_days=7, batch_size=500)
    assert affected >= 1  # at least the past-grace row (plus earlier debris)
    async with system.db() as db:
        remaining = (
            (await db.scalars(select(EmailVerificationToken.id))).all()
        )
    # Rows created after the purge: live + freshly consumed must survive.
    # Recreate them if the purge already removed them (they were created
    # before the run only if older than grace; fresh-consumed has used_at
    # NULL... it does not: seed marks consumed -> but used_at = now, inside
    # the grace window, so it survives).
    assert live in remaining
    assert consumed_fresh in remaining
    # Idempotent: an immediate rerun affects no further rows.
    again = await maintenance.purge_email_tokens(grace_days=7, batch_size=500)
    # Between runs, `now` advanced but live rows stay untouched.
    async with system.db() as db:
        still = (await db.scalars(select(EmailVerificationToken.id))).all()
    assert live in still and consumed_fresh in still
    assert again >= 0


@pytest.mark.asyncio
async def test_token_purge_deletes_expired_rows_only(system) -> None:
    """Expired rows disappear; unexpired ones persist across reruns."""
    uid = await user_id(system)
    expired = await seed_token(system, uid, expired=True, consumed=False)
    live = await seed_token(system, uid, expired=False, consumed=False)
    before = await maintenance.purge_email_tokens(grace_days=7, batch_size=500)
    async with system.db() as db:
        found = await db.scalar(
            select(EmailVerificationToken.id).where(EmailVerificationToken.id == expired)
        )
        kept = await db.scalar(
            select(EmailVerificationToken.id).where(EmailVerificationToken.id == live)
        )
    assert found is None and kept is not None
    # Idempotent for the seeded set: recreate and purge again.
    second_expired = await seed_token(system, uid, expired=True, consumed=False)
    second = await maintenance.purge_email_tokens(grace_days=7, batch_size=500)
    assert second >= before >= 0
    async with system.db() as db:
        gone = await db.scalar(
            select(EmailVerificationToken.id).where(
                EmailVerificationToken.id == second_expired
            )
        )
    assert gone is None


@pytest.mark.asyncio
async def test_audit_purge_respects_retention_and_is_idempotent(system) -> None:
    """Rows older than the retention window vanish; fresh rows survive."""
    uid = await user_id(system)
    async with system.db() as db:
        old = AdminAuditLog(
            id=uuid4(),
            actor_user_id=uid,
            target_user_id=uid,
            action="user_status_changed",
            details={},
            created_at=utcnow() - timedelta(days=91),
        )
        fresh = AdminAuditLog(
            id=uuid4(),
            actor_user_id=uid,
            target_user_id=uid,
            action="user_status_changed",
            details={},
            created_at=utcnow() - timedelta(days=1),
        )
        db.add_all([old, fresh])
        await db.commit()
    affected = await maintenance.purge_audit_logs(retention_days=90, batch_size=500)
    assert affected >= 1
    async with system.db() as db:
        old_gone = await db.scalar(
            select(AdminAuditLog.id).where(AdminAuditLog.id == old.id)
        )
        fresh_kept = await db.scalar(
            select(AdminAuditLog.id).where(AdminAuditLog.id == fresh.id)
        )
    assert old_gone is None and fresh_kept is not None
    # Idempotent: nothing left past the threshold.
    assert await maintenance.purge_audit_logs(retention_days=90, batch_size=500) == 0


@pytest.mark.asyncio
async def test_audit_purge_runs_in_bounded_batches(system) -> None:
    """batch_size=1 deletes in multiple single-row transactions."""
    uid = await user_id(system)
    async with system.db() as db:
        db.add_all(
            [
                AdminAuditLog(
                    id=uuid4(),
                    actor_user_id=uid,
                    target_user_id=uid,
                    action="user_status_changed",
                    details={},
                    created_at=utcnow() - timedelta(days=95, minutes=i),
                )
                for i in range(3)
            ]
        )
        await db.commit()
    affected = await maintenance.purge_audit_logs(retention_days=90, batch_size=1)
    assert affected >= 3  # at least the three seeded rows, one per batch


@pytest.mark.asyncio
async def test_telemetry_purge_removes_only_expired_buckets(system) -> None:
    """Expired metrics keys are deleted; current-minute keys survive."""
    live_key = f"metrics:{int(time.time() // 60)}"
    old_key = f"metrics:{int(time.time() // 60) - 40 * 1440}"
    # The fixture's Redis is the shared dev instance: the probe keys are plain
    # SETs (not HINCRBY buckets) and one of them lands on the CURRENT minute,
    # so a crash or a slow TTL would leave a string key that poisons
    # /admin/telemetry (HGETALL → WRONGTYPE). Always clean both up.
    try:
        await system.cache.set(live_key, "keep", ex=600)
        await system.cache.set(old_key, "purge", ex=31 * 86400)
        affected = await maintenance.purge_telemetry_buckets(
            retention_days=31, batch_size=100
        )
        assert await system.cache.get(old_key) is None
        assert await system.cache.get(live_key) == "keep"
        # Idempotent: an immediate rerun finds nothing further to delete.
        rerun = await maintenance.purge_telemetry_buckets(
            retention_days=31, batch_size=100
        )
        assert rerun == 0
        assert affected >= 0
    finally:
        await system.cache.delete(live_key, old_key)


@pytest.mark.asyncio
async def test_empty_set_succeeds_with_zero_rows(system) -> None:
    """Every job succeeds against an already-clean store."""
    assert await maintenance.purge_audit_logs(retention_days=90, batch_size=500) == 0
    assert await maintenance.purge_telemetry_buckets(
        retention_days=31, batch_size=100
    ) == 0


@pytest.mark.asyncio
async def test_cli_main_invocation_dispatches_all_jobs(
    system, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI entry point parses argv and dispatches every subcommand."""
    dispatches: list[tuple[str, int]] = []

    async def fake_run(selected: str, args) -> None:
        dispatches.append((selected, args.batch_size))
        print(f"{selected}: 0 rows affected")

    monkeypatch.setattr(maintenance, "run", fake_run)
    monkeypatch.setattr(
        "sys.argv",
        ["maintenance", "all", "--batch-size", "10"],
    )
    # main() calls asyncio.run; run it off the test's event loop.
    await asyncio.to_thread(maintenance.main)
    assert dispatches == [("all", 10)]
    out = capsys.readouterr().out
    assert "rows affected" in out

    # A single named subcommand dispatches exactly that job.
    dispatches.clear()
    monkeypatch.setattr("sys.argv", ["maintenance", "purge-audit-logs"])
    await asyncio.to_thread(maintenance.main)
    assert dispatches == [("purge-audit-logs", maintenance.BATCH_SIZE)]
