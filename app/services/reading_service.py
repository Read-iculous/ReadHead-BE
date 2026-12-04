"""Reading logs and explicit saved highlights with privacy and sync semantics."""

from datetime import datetime, time, timedelta, timezone
from uuid import UUID

from sqlalchemy import delete, func, select, update

from app.core.auth import Principal
from app.core.config import get_settings
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.privacy.domain_filter import blocked
from app.models.conversation import Conversation
from app.models.highlight import Highlight
from app.models.reading_history import ReadingHistory
from app.schemas.common import public
from app.schemas.reading import (
    HighlightCreate,
    HighlightPatchRequest,
    ReadingHistoryCreate,
)
from app.services.common import (
    HIGHLIGHT_FIELDS,
    HISTORY_FIELDS,
    lock_user,
    owned,
    paginate,
    parse_utc_range,
    settings_for,
    sync_stamp,
)


async def record_history(principal: Principal, data: ReadingHistoryCreate) -> dict:
    """Skip automatic logging for private or blacklisted reading contexts."""
    async with transaction() as db:
        await lock_user(db, principal.user_id)
        settings = await settings_for(db, principal.user_id)
        if settings.privacy_mode_enabled or blocked(
            data.page_url, settings.blacklisted_domains
        ):
            return {
                "data": None,
                "message": "History logging skipped by privacy policy",
            }
        row = ReadingHistory(user_id=principal.user_id, **data.model_dump())
        db.add(row)
        await db.flush()
        return {"data": public(row, HISTORY_FIELDS)}


async def list_history(
    principal: Principal,
    page: int,
    page_size: int,
    search: str | None,
    start=None,
    end=None,
    domain: str | None = None,
) -> dict:
    """Return only this account's paginated reading visits (§7.5, BE-28)."""
    if (start is None) != (end is None):
        raise AppException(
            422, "VALIDATION_ERROR", "from and to must be supplied together"
        )
    filters = [ReadingHistory.user_id == principal.user_id]
    if start is not None:
        start, end = parse_utc_range(start, end)
        lower = datetime.combine(start, time.min, tzinfo=timezone.utc)
        upper = lower + (end - start).days * timedelta(days=1) + timedelta(days=1)
        filters.extend(
            [ReadingHistory.visited_at >= lower, ReadingHistory.visited_at < upper]
        )
    if search:
        filters.append(
            ReadingHistory.page_title.icontains(search, autoescape=True)
        )
    if domain:
        # Same IDNA normalization and substring convention as the quiz
        # history filters (§6.3); wildcards are stripped so raw user input
        # is never treated as a pattern.
        from app.core.privacy.domain_filter import normalize_domain

        normalized = normalize_domain(domain).replace("%", "").replace("_", "")
        filters.append(ReadingHistory.page_url.ilike(f"%{normalized}%"))
    async with transaction() as db:
        q = select(ReadingHistory).where(*filters)
        return await paginate(
            db,
            q.order_by(ReadingHistory.visited_at.desc(), ReadingHistory.id),
            HISTORY_FIELDS,
            page,
            page_size,
        )


async def history_stats(principal: Principal, start, end) -> dict:
    """On-the-fly visit aggregates for a bounded range; no stats table (BE-24)."""
    from urllib.parse import urlsplit

    from app.core.config import get_settings
    from app.core.privacy.domain_filter import normalize_domain

    start, end = parse_utc_range(start, end)
    lower = datetime.combine(start, time.min, tzinfo=timezone.utc)
    upper = lower + (end - start).days * timedelta(days=1) + timedelta(days=1)
    async with transaction() as db:
        rows = (
            await db.execute(
                select(
                    ReadingHistory.id,
                    ReadingHistory.page_url,
                    ReadingHistory.page_title,
                    ReadingHistory.reading_time_seconds,
                    ReadingHistory.visited_at,
                )
                .where(
                    ReadingHistory.user_id == principal.user_id,
                    ReadingHistory.visited_at >= lower,
                    ReadingHistory.visited_at < upper,
                )
                .order_by(ReadingHistory.visited_at.desc(), ReadingHistory.id.desc())
            )
        ).all()
    settings = get_settings()
    visits: dict[str, list[int]] = {}
    for row in rows:
        host = urlsplit(row.page_url).hostname or ""
        try:
            domain = normalize_domain(host)
        except UnicodeError:
            domain = host
        bucket = visits.setdefault(domain, [0, 0])
        bucket[0] += 1
        bucket[1] += row.reading_time_seconds
    top = sorted(visits.items(), key=lambda item: (-item[1][0], item[0]))[
        : settings.insight_top_domains
    ]
    return dict(
        data=dict(
            articles_count=len(rows),
            total_reading_time_seconds=sum(
                row.reading_time_seconds for row in rows
            ),
            top_domains=[
                dict(domain=domain, visits=visits_, reading_time_seconds=seconds)
                for domain, (visits_, seconds) in top
            ],
            recent=[
                dict(
                    id=row.id,
                    page_url=row.page_url,
                    page_title=row.page_title,
                    reading_time_seconds=row.reading_time_seconds,
                    visited_at=row.visited_at,
                )
                for row in rows[: settings.insight_recent_limit]
            ],
        )
    )


async def clear_history(principal: Principal) -> None:
    """Clear visits and synchronize removal of conversation URL footprints."""
    async with transaction() as db:
        stamp = await sync_stamp(db, principal.user_id)
        await db.execute(
            delete(ReadingHistory).where(ReadingHistory.user_id == principal.user_id)
        )
        await db.execute(
            update(Conversation)
            .where(Conversation.user_id == principal.user_id)
            .values(
                page_url=None,
                page_title=None,
                version=Conversation.version + 1,
                updated_at=stamp,
            )
        )


async def create_highlight(principal: Principal, data: HighlightCreate) -> dict:
    """Persist an explicit Save Highlight action even in Privacy Mode (§7.7)."""
    settings = get_settings()
    async with transaction() as db:
        stamp = await sync_stamp(db, principal.user_id)
        # Per-page cap (§7.7): 200 non-deleted highlights per page_url;
        # duplicates are allowed, only the count is capped.
        if data.page_url:
            count = await db.scalar(
                select(func.count())
                .select_from(Highlight)
                .where(
                    Highlight.user_id == principal.user_id,
                    Highlight.is_deleted.is_(False),
                    Highlight.page_url == data.page_url,
                )
            )
            if count is not None and count >= settings.highlight_max_per_page:
                raise AppException(
                    422,
                    "VALIDATION_ERROR",
                    f"Page already holds {count} highlights",
                    "page_url",
                )
        row = Highlight(
            user_id=principal.user_id, updated_at=stamp, **data.model_dump()
        )
        db.add(row)
        await db.flush()
        return {"data": public(row, HIGHLIGHT_FIELDS)}


async def patch_highlight(
    principal: Principal, entity_id: UUID, data: HighlightPatchRequest
) -> dict:
    """Edit user_note/color and emit a sync update event (§7.9a)."""
    values = data.model_dump(exclude_unset=True)
    if not values:
        raise AppException(422, "VALIDATION_ERROR", "No mutable field supplied")
    async with transaction() as db:
        stamp = await sync_stamp(db, principal.user_id)
        row = await owned(
            db, Highlight, entity_id, principal.user_id, "HIGHLIGHT_NOT_FOUND", True
        )
        for name, value in values.items():
            setattr(row, name, value)
        row.version += 1
        row.updated_at = stamp
        return {"data": public(row, HIGHLIGHT_FIELDS)}


async def list_highlights(
    principal: Principal, page: int, page_size: int, page_url: str | None
) -> dict:
    """List live highlights with an optional exact page filter."""
    async with transaction() as db:
        q = select(Highlight).where(
            Highlight.user_id == principal.user_id, Highlight.is_deleted.is_(False)
        )
        if page_url:
            # Digest bounds index entries; exact equality protects against collisions.
            q = q.where(
                func.md5(Highlight.page_url) == func.md5(page_url),
                Highlight.page_url == page_url,
            )
        return await paginate(
            db,
            q.order_by(Highlight.created_at.desc(), Highlight.id),
            HIGHLIGHT_FIELDS,
            page,
            page_size,
        )


async def delete_highlight(principal: Principal, entity_id: UUID) -> None:
    """Create a versioned tombstone rather than losing remote delete information."""
    async with transaction() as db:
        stamp = await sync_stamp(db, principal.user_id)
        row = await owned(
            db, Highlight, entity_id, principal.user_id, "HIGHLIGHT_NOT_FOUND", True
        )
        row.is_deleted = True
        row.version += 1
        row.updated_at = stamp
