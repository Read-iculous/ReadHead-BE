"""Grounded quiz generation, hidden answer storage and atomic single grading."""

import json
from datetime import datetime, time, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import Float, func, select

from app.core import redis
from app.core.auth import Principal, revalidate_principal
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import utcnow
from app.models.quiz import QuizRecord
from app.schemas.quiz import GeneratedQuiz, QuizGenerateRequest, QuizSubmitRequest
from app.services.ai_service import complete_source
from app.services.common import lock_user, parse_utc_range, settings_for

INSTRUCTION = 'Return ONLY JSON: {"questions":[{"question_id":1,"question_text":"...","options":["...","...","...","..."],"correct_option":0,"explanation":"...source evidence..."}]}. Generate 3 to 5 questions with unique IDs 1..5, exactly 4 options, zero-based correct_option. Use only the page; no invented facts. Escape every double quote inside string values. Keep each explanation under 300 characters. Output one JSON object and nothing else - no markdown fences, no prose.'

# One corrective retry: reasoning models (GLM-5.3 via OpenAI-compatible
# gateways) intermittently emit malformed JSON - unescaped quotes inside
# question_text, a stray trailing token - while still reporting
# finish_reason=stop (diag 2026-12-16, 1/6 attempts on real page text).
RETRY_INSTRUCTION_SUFFIX = (
    " Your previous reply was not valid JSON. Reply again with ONLY the"
    " corrected JSON object - no markdown fences, no prose, all string"
    ' values valid JSON (escape inner double quotes as \\").'
)


def extract_json_object(raw: str) -> str:
    """Pull the outermost JSON object out of a model reply.

    Providers intermittently wrap the quiz JSON in markdown fences or
    surrounding prose; the strict ``model_validate_json`` call rejects any
    leading/trailing text. Slicing from the first ``{`` to the last ``}``
    recovers the payload without per-provider formatting promises.
    """
    text = raw.strip()
    if text.startswith("```"):
        text = "\n".join(text.splitlines()[1:-1]).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def parse_generated_quiz(raw: str) -> list[dict]:
    """Validate a model reply into redactable question dicts.

    Raises ValueError/ValidationError - the caller decides whether one
    corrective retry is worth it before surfacing UPSTREAM_AI_ERROR.
    """
    quiz = GeneratedQuiz.model_validate_json(extract_json_object(raw))
    questions = [q.model_dump() for q in quiz.questions]
    if len({q["question_id"] for q in questions}) != len(questions):
        raise ValueError("duplicate question_id")
    return questions


async def generate(principal: Principal, data: QuizGenerateRequest) -> dict:
    """Generate validated multiple choice questions without exposing answer keys."""
    if len(data.page_text.split()) < 20:
        raise AppException(
            422,
            "UNREPRESENTATIVE_SOURCE",
            "Provide at least 20 words of representative source text",
        )
    async with transaction() as db:
        private = (await settings_for(db, principal.user_id)).privacy_mode_enabled
    if private:
        try:
            await redis.client.ping()
        except RedisError as exc:
            raise AppException(
                503, "SERVICE_DEGRADED", "Private quizzes require temporary caching"
            ) from exc
    questions: list[dict] | None = None
    # Both failure classes warrant the corrective retry (diag 2026-12-16):
    # - parse failure on finish_reason=stop (malformed JSON from reasoning
    #   models), raising ValueError/ValidationError;
    # - a truncated reply raising UPSTREAM_AI_ERROR mid-pipeline (reasoning
    #   token budget can still clip content even with a raised max_tokens).
    last_error: Exception | None = None
    for prompt in (INSTRUCTION, INSTRUCTION + RETRY_INSTRUCTION_SUFFIX):
        try:
            raw = await complete_source(
                principal,
                data.page_url,
                data.page_text,
                prompt,
                data.bypass_protection,
                max_tokens=8192,
                purpose="quiz",
                provider_override=data.provider,
                model_override=data.model,
            )
            questions = parse_generated_quiz(raw)
            break
        except (ValueError, ValidationError) as exc:
            last_error = exc
        except AppException as exc:
            # Only a mid-stream provider failure is transient enough to retry;
            # auth/config errors (4xx) fail fast.
            if exc.code != "UPSTREAM_AI_ERROR":
                raise
            last_error = exc
    if questions is None:
        raise AppException(
            502,
            "UPSTREAM_AI_ERROR",
            "Provider returned an invalid quiz; retry manually",
        ) from last_error
    qid = uuid4()
    async with transaction() as db:
        # Every cache write shares deletion's user lock, including initially private requests.
        await lock_user(db, principal.user_id)
        await revalidate_principal(db, principal)
        if private or (await settings_for(db, principal.user_id)).privacy_mode_enabled:
            if not await redis.cache_private_quiz(
                str(principal.user_id),
                str(qid),
                dict(
                    user_id=str(principal.user_id), questions=questions, submitted=False
                ),
            ):
                raise AppException(
                    503, "SERVICE_DEGRADED", "Private quiz cache is unavailable"
                )
        else:
            db.add(
                QuizRecord(
                    id=qid,
                    user_id=principal.user_id,
                    page_url=data.page_url,
                    page_title=data.page_title,
                    questions_payload=questions,
                )
            )
    return {
        "data": dict(
            quiz_id=qid,
            questions=[
                {
                    k: v
                    for k, v in q.items()
                    if k not in {"correct_option", "explanation"}
                }
                for q in questions
            ],
        )
    }


def grade(questions: list[dict], answers: dict) -> dict:
    """Validate every question/option and produce deterministic review feedback."""
    expected = {str(q["question_id"]) for q in questions}
    # BE-32 (endpoints 6.2): the answer set must map exactly the generated
    # questions — missing/extra/foreign question IDs are a distinct
    # `INVALID_ANSWER_SET` from per-value type/range violations.
    if set(answers) != expected:
        raise AppException(
            422,
            "INVALID_ANSWER_SET",
            "Submit exactly one answer for every question of this quiz",
            "answers",
        )
    if any(type(v) is not int or not 0 <= v < 4 for v in answers.values()):
        raise AppException(
            422,
            "VALIDATION_ERROR",
            "Submit one option index (0..3) for every question",
            "answers",
        )
    review = [
        dict(
            question_id=q["question_id"],
            selected_option=answers[str(q["question_id"])],
            correct_option=q["correct_option"],
            is_correct=answers[str(q["question_id"])] == q["correct_option"],
            explanation=q["explanation"],
        )
        for q in questions
    ]
    return dict(
        score=sum(r["is_correct"] for r in review), total=len(review), review=review
    )


async def submit(principal: Principal, qid: UUID, data: QuizSubmitRequest) -> dict:
    """Grade once, enforcing owner isolation for both persistent and private quizzes."""
    async with transaction() as db:
        row = await db.scalar(
            select(QuizRecord)
            .where(QuizRecord.id == qid, QuizRecord.user_id == principal.user_id)
            .with_for_update()
        )
        if row:
            if row.score is not None:
                raise AppException(
                    400,
                    "QUIZ_ALREADY_SUBMITTED",
                    "Quiz has already been submitted and graded",
                )
            result = grade(row.questions_payload, data.answers)
            row.user_answers = data.answers
            row.score = result["score"]
            row.submitted_at = utcnow()
            return {"data": result}
    key = f"ephemeral_quiz:{qid}"
    try:
        raw = await redis.client.get(key)
        if not raw:
            raise AppException(404, "QUIZ_NOT_FOUND", "Quiz not found or expired")
        cached = json.loads(raw)
        if cached.get("user_id") != str(principal.user_id):
            raise AppException(404, "QUIZ_NOT_FOUND", "Quiz not found")
        if cached.get("submitted"):
            raise AppException(
                400,
                "QUIZ_ALREADY_SUBMITTED",
                "Quiz has already been submitted and graded",
            )
        result = grade(cached["questions"], data.answers)
        cached["submitted"] = True
        script = "if redis.call('get',KEYS[1]) ~= ARGV[1] then return 0 end local ttl=redis.call('pttl',KEYS[1]); if ttl <= 0 then return 0 end redis.call('psetex',KEYS[1],ttl,ARGV[2]); return 1"
        if not await redis.client.eval(script, 1, key, raw, json.dumps(cached)):
            raise AppException(
                400,
                "QUIZ_ALREADY_SUBMITTED",
                "Quiz has already been submitted or expired",
            )
        return {"data": result}
    except RedisError as exc:
        raise AppException(
            503, "SERVICE_DEGRADED", "Private quiz cache is unavailable"
        ) from exc


def _history_item(row: QuizRecord) -> dict:
    """Serialize one history row; totals stay derived from the JSONB payload."""
    return dict(
        id=row.id,
        page_url=row.page_url,
        page_title=row.page_title,
        total_questions=len(row.questions_payload),
        score=row.score,
        is_submitted=row.score is not None,
        created_at=row.created_at,
        submitted_at=row.submitted_at,
    )


async def history(
    principal: Principal,
    page: int,
    page_size: int,
    start,
    end,
    domain: str | None,
    status: str,
) -> dict:
    """Paginated persistent quiz history; Privacy-Mode quizzes never appear."""
    if (start is None) != (end is None):
        raise AppException(
            422, "VALIDATION_ERROR", "from and to must be supplied together"
        )
    if start is not None:
        start, end = parse_utc_range(start, end)
        start_filter = datetime.combine(start, time.min, tzinfo=timezone.utc)
        end_filter = (
            start_filter + (end - start).days * timedelta(days=1) + timedelta(days=1)
        )
    else:
        start_filter = None
        end_filter = None
    filters = [
        QuizRecord.user_id == principal.user_id,
    ]
    if start_filter is not None:
        filters.extend(
            [
                func.timezone("UTC", QuizRecord.created_at) >= start_filter,
                func.timezone("UTC", QuizRecord.created_at) < end_filter,
            ]
        )
    if status == "submitted":
        filters.append(QuizRecord.score.is_not(None))
    elif status == "unsubmitted":
        filters.append(QuizRecord.score.is_(None))
    if domain:
        # Same IDNA normalization as the domain blacklist; match the host
        # inside stored URLs without trusting raw user input as a pattern.
        from app.core.privacy.domain_filter import normalize_domain

        normalized = normalize_domain(domain).replace("%", "").replace("_", "")
        filters.append(QuizRecord.page_url.ilike(f"%{normalized}%"))
    async with transaction() as db:
        query = (
            select(QuizRecord)
            .where(*filters)
            .order_by(QuizRecord.created_at.desc(), QuizRecord.id.desc())
        )
        total = (
            await db.scalar(
                select(func.count()).select_from(query.order_by(None).subquery())
            )
            or 0
        )
        rows = (
            await db.scalars(query.offset((page - 1) * page_size).limit(page_size))
        ).all()
        items = [_history_item(row) for row in rows]
    return dict(
        data=dict(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=(total + page_size - 1) // page_size,
        )
    )


async def stats(
    principal: Principal,
    start,
    end,
    bucket: str = "day",
    hour_date=None,
    tz_offset_minutes: int = 0,
) -> dict:
    """Submitted-only aggregates for the dashboard chart.

    `bucket=day` (default) → per calendar day in the `from`/`to` window.
    `bucket=hour` → per UTC hour; each item's `date` is the ISO UTC hour.
    Hour window: with `hour_date` set, the 24 UTC buckets covering that
    LOCAL calendar day shifted by `tz_offset_minutes` (F-MODEL-3, diag
    2026-12-19 — the rolling-24h window dropped yesterday-evening rows
    after local midnight, emptying the "Ngày" line chart); otherwise the
    legacy rolling last 24 hours.
    """
    now = utcnow()
    if bucket == "hour":
        if hour_date is not None:
            offset = timedelta(minutes=tz_offset_minutes)
            lower = datetime.combine(hour_date, time.min) - offset
        else:
            lower = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
        upper = lower + timedelta(hours=24)
    else:
        start, end = parse_utc_range(start, end)
        lower = datetime.combine(start, time.min, tzinfo=timezone.utc)
        upper = lower + (end - start).days * timedelta(days=1) + timedelta(days=1)
    if bucket == "hour":
        day = func.date_trunc("hour", func.timezone("UTC", QuizRecord.created_at)).label("day")
    else:
        day = func.date(func.timezone("UTC", QuizRecord.created_at)).label("day")
    ratio = QuizRecord.score.cast(Float) / func.jsonb_array_length(
        QuizRecord.questions_payload
    )
    filters = [
        QuizRecord.user_id == principal.user_id,
        QuizRecord.score.is_not(None),
        func.timezone("UTC", QuizRecord.created_at) >= lower,
        func.timezone("UTC", QuizRecord.created_at) < upper,
    ]
    async with transaction() as db:
        daily = (
            await db.execute(
                select(day, func.count().label("attempts"), func.avg(ratio))
                .where(*filters)
                .group_by(day)
                .order_by(day)
            )
        ).all()
        overall = (
            await db.execute(
                select(func.count().label("total"), func.avg(ratio)).where(*filters)
            )
        ).one()
    return dict(
        data=dict(
            days=[
                dict(
                    date=str(row.day),
                    attempts=row.attempts,
                    avg_score=round(row.avg, 3) if row.avg is not None else 0.0,
                )
                for row in daily
            ],
            overall=dict(
                total_submitted=overall.total,
                avg_score=round(overall.avg, 3) if overall.total else 0.0,
            ),
        )
    )


async def detail(principal: Principal, qid: UUID) -> dict:
    """Owner-only quiz review; answers stay hidden until the single submission."""
    async with transaction() as db:
        row = await db.scalar(
            select(QuizRecord).where(
                QuizRecord.id == qid, QuizRecord.user_id == principal.user_id
            )
        )
    if row is None:
        # Privacy-Mode quizzes are Redis-ephemeral and never surface here either.
        raise AppException(404, "QUIZ_NOT_FOUND", "Quiz not found")
    submitted = row.score is not None
    questions = []
    for q in row.questions_payload:
        item = dict(
            question_id=q["question_id"],
            question_text=q["question_text"],
            options=q["options"],
        )
        if submitted and row.user_answers:
            selected = row.user_answers.get(str(q["question_id"]))
            item.update(
                selected_option=selected,
                correct_option=q["correct_option"],
                is_correct=selected == q["correct_option"],
                explanation=q["explanation"],
            )
        questions.append(item)
    return dict(
        data=dict(
            id=row.id,
            page_url=row.page_url,
            page_title=row.page_title,
            is_submitted=submitted,
            created_at=row.created_at,
            submitted_at=row.submitted_at,
            questions=questions,
            score=row.score,
            total=len(row.questions_payload),
        )
    )
