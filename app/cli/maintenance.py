"""Idempotent periodic cleanup jobs for external schedulers (BE-30, ADR-020).

Three bounded-batch purge jobs: expired email tokens, audit rows past
the 90-day retention, and telemetry minute-buckets older than 31 days.
Each job deletes only rows past its threshold, never in a single long
transaction, and is safe to re-run (a second run affects 0 rows).
"""

import argparse
import asyncio
import logging
import os
import time
from datetime import timedelta

from sqlalchemy import text

from app.core import redis
from app.core.database import engine, transaction
from app.core.logging import configure_logging
from app.core.security import utcnow

BATCH_SIZE = int(os.getenv("MAINTENANCE_BATCH_SIZE", "5000"))
AUDIT_RETENTION_DAYS = int(os.getenv("AUDIT_RETENTION_DAYS", "90"))
TELEMETRY_RETENTION_DAYS = int(os.getenv("TELEMETRY_RETENTION_DAYS", "31"))
TOKEN_GRACE_DAYS = int(os.getenv("TOKEN_GRACE_DAYS", "7"))

# PostgreSQL has no DELETE..LIMIT; the ctid subselect bounds every
# statement to one batch so no transaction grows unbounded.
_TOKEN_PURGE_TEMPLATE = (
    "DELETE FROM {table} WHERE ctid IN ("
    "SELECT ctid FROM {table} WHERE "
    "expires_at < :now OR (used_at IS NOT NULL AND used_at < :expired_before) "
    "LIMIT :batch) RETURNING id"
)
_AUDIT_PURGE_SQL = (
    "DELETE FROM admin_audit_logs WHERE ctid IN ("
    "SELECT ctid FROM admin_audit_logs WHERE created_at < :cutoff "
    "LIMIT :batch) RETURNING id"
)
_TOKEN_TABLES = ("email_verification_tokens", "password_reset_tokens")


async def purge_email_tokens(grace_days: int, batch_size: int) -> int:
    """Delete expired tokens and consumed tokens past their grace window."""
    now = utcnow()
    expired_before = now - timedelta(days=grace_days)
    total = 0
    while True:
        deleted = 0
        async with transaction() as db:
            for table in _TOKEN_TABLES:
                rows = await db.execute(
                    text(_TOKEN_PURGE_TEMPLATE.format(table=table)),
                    dict(now=now, expired_before=expired_before, batch=batch_size),
                )
                deleted += len(rows.all())
        total += deleted
        if deleted < batch_size:
            break
    logging.getLogger(__name__).info("email_tokens_purged rows=%d", total)
    return total


async def purge_audit_logs(retention_days: int, batch_size: int) -> int:
    """Delete admin_audit_logs rows older than the retention window."""
    cutoff = utcnow() - timedelta(days=retention_days)
    total = 0
    while True:
        async with transaction() as db:
            rows = await db.execute(
                text(_AUDIT_PURGE_SQL), dict(cutoff=cutoff, batch=batch_size)
            )
            deleted = len(rows.all())
        total += deleted
        if deleted < batch_size:
            break
    logging.getLogger(__name__).info("audit_logs_purged rows=%d", total)
    return total


async def purge_telemetry_buckets(retention_days: int, batch_size: int) -> int:
    """Delete metrics:{minute} keys older than the retention window.

    The middleware already sets a 31-day TTL on every bucket; this job is
    the bounded sweep that corrects drift (failed writes, clock edges).
    """
    cutoff_minute = int(time.time() // 60) - retention_days * 1440
    total = 0
    batch: list[str] = []
    async for key in redis.client.scan_iter(match="metrics:*", count=500):
        name = key.decode() if isinstance(key, bytes) else key
        try:
            minute = int(name.split(":", 1)[1])
        except (ValueError, IndexError):
            continue
        if minute < cutoff_minute:
            batch.append(name)
            if len(batch) >= batch_size:
                total += await redis.client.delete(*batch)
                batch.clear()
    if batch:
        total += await redis.client.delete(*batch)
    logging.getLogger(__name__).info("telemetry_buckets_purged keys=%d", total)
    return total


async def run(selected: str, args: argparse.Namespace) -> None:
    """Execute the selected jobs and print one affected-row line each."""
    try:
        if selected in ("purge-email-tokens", "all"):
            print(
                f"purge-email-tokens: "
                f"{await purge_email_tokens(args.grace_days, args.batch_size)} rows affected"
            )
        if selected in ("purge-audit-logs", "all"):
            print(
                f"purge-audit-logs: "
                f"{await purge_audit_logs(args.retention_days or AUDIT_RETENTION_DAYS, args.batch_size)} rows affected"
            )
        if selected in ("purge-telemetry-buckets", "all"):
            print(
                f"purge-telemetry-buckets: "
                f"{await purge_telemetry_buckets(args.retention_days or TELEMETRY_RETENTION_DAYS, args.batch_size)} keys affected"
            )
    finally:
        await engine.dispose()


def main() -> None:
    """Run only when invoked by an operator or the external scheduler."""
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "job",
        choices=[
            "purge-email-tokens",
            "purge-audit-logs",
            "purge-telemetry-buckets",
            "all",
        ],
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=None,
        help="Override the retention window (audit default 90, telemetry 31)",
    )
    parser.add_argument(
        "--grace-days",
        type=int,
        default=TOKEN_GRACE_DAYS,
        help="Grace window for consumed tokens in days (default 7)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE,
        help="Rows deleted per bounded transaction (default 5000)",
    )
    args = parser.parse_args()
    asyncio.run(run(args.job, args))


if __name__ == "__main__":
    main()
