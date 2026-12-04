"""Rule-based comprehension insights computed on the fly (BE-24, ADR-018).

No dedicated table and no ML: per-`(user, domain)` aggregates come from
`quiz_records` (scores/trend) and `messages`⋈`conversations` (user-turn
assist proxy). Dwell/reading time is deliberately never consulted here
beyond the statistics endpoint — dwell alone never raises the signal.
"""

from datetime import datetime, time, timedelta, timezone
from urllib.parse import urlsplit

from sqlalchemy import select

from app.core.auth import Principal
from app.core.config import get_settings
from app.core.database import transaction
from app.core.privacy.domain_filter import normalize_domain
from app.models.conversation import Conversation, Message
from app.models.quiz import QuizRecord
from app.models.reading_history import ReadingHistory
from app.services.common import parse_utc_range


def domain_of(url: str) -> str:
    """One host-normalized grouping key shared by every insight source."""
    host = urlsplit(url).hostname or ""
    try:
        return normalize_domain(host)
    except UnicodeError:
        return host


def _range_bounds(start, end) -> tuple:
    """Inclusive UTC day bounds converted to half-open timestamp filters."""
    lower = datetime.combine(start, time.min, tzinfo=timezone.utc)
    upper = lower + (end - start).days * timedelta(days=1) + timedelta(days=1)
    return lower, upper


def _trend(recent: float | None, previous: float | None) -> str:
    """Compare the newest quiz window against the preceding one."""
    settings = get_settings()
    if recent is None:
        return "stable"
    if previous is not None and recent < previous and recent < (
        settings.insight_difficulty_threshold
    ):
        return "declining"
    if previous is not None and recent > previous:
        return "improving"
    return "stable"


def _difficulty(recent: float | None, trend: str, assist_rate: float) -> str:
    """Quiz decay plus assist frequency; dwell never raises the signal."""
    settings = get_settings()
    if recent is None:
        return "none"
    low_recent = recent < settings.insight_difficulty_threshold
    declining = trend == "declining"
    assist_elevated = assist_rate >= settings.insight_assist_rate_threshold
    if low_recent and declining:
        if recent < (
            settings.insight_difficulty_threshold
            - settings.insight_high_difficulty_margin
        ):
            return "high"
        return "medium"
    if low_recent or (declining and assist_elevated) or assist_elevated:
        return "low"
    return "none"


async def _collect(principal: Principal, start, end) -> dict:
    """Gather per-domain quiz, visit and user-turn aggregates for one range."""
    lower, upper = _range_bounds(start, end)
    async with transaction() as db:
        quiz_rows = (
            await db.execute(
                select(
                    QuizRecord.page_url,
                    QuizRecord.score,
                    QuizRecord.questions_payload,
                    QuizRecord.created_at,
                ).where(
                    QuizRecord.user_id == principal.user_id,
                    QuizRecord.score.is_not(None),
                    QuizRecord.created_at >= lower,
                    QuizRecord.created_at < upper,
                )
            )
        ).all()
        visit_rows = (
            await db.execute(
                select(ReadingHistory.page_url).where(
                    ReadingHistory.user_id == principal.user_id,
                    ReadingHistory.visited_at >= lower,
                    ReadingHistory.visited_at < upper,
                )
            )
        ).all()
        turn_rows = (
            await db.execute(
                select(Conversation.page_url)
                .join(Message, Message.conversation_id == Conversation.id)
                .where(
                    Conversation.user_id == principal.user_id,
                    Conversation.is_deleted.is_(False),
                    Message.sender_role == "user",
                    Message.created_at >= lower,
                    Message.created_at < upper,
                )
            )
        ).all()
    domains: dict[str, dict] = {}
    for row in quiz_rows:
        entry = domains.setdefault(
            domain_of(row.page_url), dict(quizzes=[], visits=0, turns=0)
        )
        entry["quizzes"].append((row.created_at, row.score, len(row.questions_payload)))
    for row in visit_rows:
        domains.setdefault(domain_of(row.page_url), dict(quizzes=[], visits=0, turns=0))[
            "visits"
        ] += 1
    for row in turn_rows:
        # Tombstoned conversations were already filtered out; NULL page_url
        # (anonymized by clear_history) has no domain to attribute.
        if row.page_url:
            domains.setdefault(
                domain_of(row.page_url), dict(quizzes=[], visits=0, turns=0)
            )["turns"] += 1
    return domains


async def reading_insights(principal: Principal, start, end) -> dict:
    """Per-domain rule aggregates for the requested bounded range."""
    start, end = parse_utc_range(start, end)
    settings = get_settings()
    domains = await _collect(principal, start, end)
    items = []
    for domain in sorted(domains):
        entry = domains[domain]
        quizzes = sorted(entry["quizzes"], key=lambda item: item[0])
        ratios = [score / total for _, score, total in quizzes if total]
        window = settings.insight_quiz_window
        recent_ratios = ratios[-window:] if ratios else []
        previous_ratios = ratios[-2 * window : -window] if ratios else []
        recent_avg = (
            sum(recent_ratios) / len(recent_ratios) if recent_ratios else None
        )
        previous_avg = (
            sum(previous_ratios) / len(previous_ratios) if previous_ratios else None
        )
        trend = _trend(recent_avg, previous_avg)
        assist_rate = (
            entry["turns"] / entry["visits"] if entry["visits"] else float(entry["turns"])
        )
        has_sufficient_data = (
            len(ratios) >= settings.insight_min_quizzes
            or entry["turns"] >= settings.insight_min_turns
        )
        items.append(
            dict(
                domain=domain,
                avg_quiz_score=round(recent_avg, 3) if recent_avg is not None else None,
                quiz_trend=trend,
                assist_request_rate=round(assist_rate, 3),
                difficulty_signal=(
                    _difficulty(recent_avg, trend, assist_rate)
                    if has_sufficient_data
                    else "none"
                ),
                sample_size=len(ratios) + entry["turns"],
                has_sufficient_data=has_sufficient_data,
            )
        )
    return dict(data=dict(items=items))


async def domain_signal(principal: Principal, domain: str) -> str:
    """Current difficulty signal for one domain over the proactive window."""
    settings = get_settings()
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=settings.insight_proactive_range_days - 1)
    domains = await _collect(principal, start, end)
    entry = domains.get(domain)
    if not entry:
        return "none"
    ratios = [score / total for _, score, total in sorted(entry["quizzes"]) if total]
    window = settings.insight_quiz_window
    recent_ratios = ratios[-window:] if ratios else []
    previous_ratios = ratios[-2 * window : -window] if ratios else []
    recent_avg = sum(recent_ratios) / len(recent_ratios) if recent_ratios else None
    previous_avg = (
        sum(previous_ratios) / len(previous_ratios) if previous_ratios else None
    )
    trend = _trend(recent_avg, previous_avg)
    assist_rate = (
        entry["turns"] / entry["visits"] if entry["visits"] else float(entry["turns"])
    )
    has_sufficient_data = (
        len(ratios) >= settings.insight_min_quizzes
        or entry["turns"] >= settings.insight_min_turns
    )
    if not has_sufficient_data:
        return "none"
    return _difficulty(recent_avg, trend, assist_rate)
