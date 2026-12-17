"""Source-grounded AI orchestration with short DB transactions and SSE lifetime cleanup."""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core import redis
from app.core.ai.base import BaseAIProvider
from app.core.ai.cleanup import shielded_cleanup
from app.core.ai.errors import provider_error
from app.core.ai.factory import DEFAULT_MODELS, ProviderFactory
from app.core.ai.grounding import attribution, build_messages
from app.core.auth import Principal, revalidate_principal
from app.core.config import get_settings
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import utcnow
from app.models.conversation import Conversation, Message
from app.models.usage import UsageDaily, UsageHourly
from app.schemas.ai import AiStreamRequest, ProactiveSuggestRequest
from app.schemas.common import validate_postgres_text
from app.services.api_key_service import active_credential
from app.services.common import lock_user, owned, settings_for, sync_stamp
from app.services.privacy_service import enforce

logger = logging.getLogger(__name__)


def paragraph_fingerprint(text: str) -> str:
    """Hash the whitespace-normalized paragraph for the proactive dedup cache.

    Normalization collapses runs of whitespace and casefolds, so the same
    paragraph re-read from the page (whitespace drift, capitalization) still
    dedups, while any real content change produces a distinct key.
    """
    normalized = " ".join(text.split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


HEARTBEAT_FRAME = ": hb\n\n"
HEARTBEAT_INTERVAL = 8
STALL_LIMIT = 45
# 5-minute per-(user, paragraph) dedup window for proactive suggestions (BE-23).
PROACTIVE_DEDUP_TTL_SECONDS = 300
# 24h insight-enrichment cap window and dismissal suppression (BE-24, ADR-018).
INSIGHT_CAP_TTL_SECONDS = 86400
INSIGHT_DISMISS_TTL_SECONDS = 86400


@dataclass
class PreparedStream:
    """Private request-local state; never log or serialize this object."""

    cid: UUID
    mid: UUID
    private: bool
    provider_name: str
    model: str
    provider: BaseAIProvider = field(repr=False)
    messages: list = field(repr=False)
    sources: dict = field(repr=False)
    lease: redis.StreamLease = field(repr=False)


async def prepare(principal: Principal, data: AiStreamRequest) -> PreparedStream:
    """Validate outbound policy before persisting a turn or starting HTTP streaming."""
    cid = data.conversation_id or uuid4()
    async with transaction() as db:
        settings = await settings_for(db, principal.user_id)
        private = settings.privacy_mode_enabled
        if data.ephemeral_history and not private:
            raise AppException(
                422,
                "VALIDATION_ERROR",
                "ephemeral_history is only allowed in Privacy Mode",
                "ephemeral_history",
            )
        history = [t.model_dump() for t in data.ephemeral_history] if private else []
        if not private and data.conversation_id:
            await owned(
                db, Conversation, cid, principal.user_id, "CONVERSATION_NOT_FOUND"
            )
        outbound = "\n".join(
            [
                data.page_content,
                data.selected_text,
                data.user_prompt,
                *[t["content"] for t in history],
            ]
        )
        # Pre-check before key load: no audit log here; the final re-check
        # (after history reload) is the authoritative single audit point.
        enforce(settings, data.page_url, outbound, data.bypass_protection, audit=False)
        if data.task in {"summarize", "simplify", "translate"} and not (
            data.page_content.strip() or data.selected_text.strip()
        ):
            raise AppException(
                422,
                "UNREPRESENTATIVE_SOURCE",
                "Provide source text for this reading task",
            )
        provider_name = data.provider or settings.default_provider
        if provider_name is None:
            # default_provider was reset to NULL after its key was deleted (§4.3).
            raise AppException(
                400,
                "NO_ACTIVE_API_KEY",
                "Configure an active key for the selected provider",
            )
        model = data.model or (
            settings.default_model
            if provider_name == settings.default_provider
            else DEFAULT_MODELS[provider_name]
        )
        if not model:
            # BE-33: a custom endpoint has no universal default model; the
            # request (or the stored settings default) must name one.
            raise AppException(
                422,
                "VALIDATION_ERROR",
                "Model is required for the custom provider",
                "model",
            )
        key, base_url = await active_credential(db, principal.user_id, provider_name)
    lease = redis.StreamLease(str(principal.user_id), str(cid))
    try:
        async with transaction() as db:
            # Bind/stream admission share this user-row lock, closing their race window.
            stamp = await sync_stamp(db, principal.user_id)
            await revalidate_principal(db, principal)
            current_settings = await settings_for(db, principal.user_id)
            if current_settings.privacy_mode_enabled and not private:
                # Privacy became active after the first read. Use only private input.
                private = True
                history = [turn.model_dump() for turn in data.ephemeral_history]
            if not private:
                if data.conversation_id:
                    conv = await owned(
                        db,
                        Conversation,
                        cid,
                        principal.user_id,
                        "CONVERSATION_NOT_FOUND",
                        True,
                    )
                    if (
                        conv.reading_session_id is None
                        or data.reading_session_id is None
                        or conv.reading_session_id != data.reading_session_id
                    ):
                        raise AppException(
                            400,
                            "TAB_CONTEXT_MISMATCH",
                            "Explicitly bind this reading session before continuing",
                        )
                    if conv.page_url and conv.page_url != data.page_url:
                        raise AppException(
                            400,
                            "TAB_CONTEXT_MISMATCH",
                            "Page URL does not match the conversation",
                        )
                else:
                    conv = Conversation(
                        id=cid,
                        user_id=principal.user_id,
                        reading_session_id=data.reading_session_id,
                        page_url=data.page_url,
                        page_title=data.page_title,
                        title=(
                            data.page_title or data.user_prompt or "New Conversation"
                        )[:255],
                        updated_at=stamp,
                    )
                    db.add(conv)
                    await db.flush()
                await lease.acquire()
                # The preceding stream may have committed after the initial read.
                previous = (
                    await db.scalars(
                        select(Message)
                        .where(Message.conversation_id == cid)
                        .order_by(Message.created_at.desc(), Message.id.desc())
                        .limit(10)
                    )
                ).all()
                history = [
                    dict(role=row.sender_role, content=row.content)
                    for row in reversed(previous)
                    if row.sender_role in {"user", "assistant"}
                ]
            else:
                await lease.acquire()
            enforce(
                current_settings,
                data.page_url,
                "\n".join(
                    [
                        data.page_content,
                        data.selected_text,
                        data.user_prompt,
                        *[turn["content"] for turn in history],
                    ]
                ),
                data.bypass_protection,
            )
            messages, sources = build_messages(
                data.task,
                data.page_content,
                data.selected_text,
                data.user_prompt,
                history,
                data.target_language or current_settings.target_language,
                current_settings.explanation_level,
                current_settings.persona,
            )
            if not private:
                db.add(
                    Message(
                        conversation_id=cid,
                        sender_role="user",
                        content=data.user_prompt or data.task,
                        selected_context=data.selected_text or None,
                        created_at=stamp,
                    )
                )
                conv.version += 1
                conv.updated_at = stamp
        return PreparedStream(
            cid,
            uuid4(),
            private,
            provider_name,
            model,
            ProviderFactory.create(provider_name, key, base_url),
            messages,
            sources,
            lease,
        )
    except BaseException:
        await shielded_cleanup(lease.close)
        raise


async def record_usage(
    user_id: UUID, provider: str, model: str, usage: dict | None
) -> None:
    """Upsert-increment the daily AND hourly aggregates once per completed generation.

    Atomic `ON CONFLICT` increments never lose concurrent completions; rows
    stay aggregate-only (no message IDs, prompts or response content), so
    Privacy Mode records usage without any content linkage. The hourly twin
    (`usage_hourly`, owner request 2026-12-16) powers the dashboard's
    last-24-hours chart. A recording failure never breaks the completed
    stream — it is metadata, not content.
    """
    values = usage or {}
    now = utcnow()
    try:
        async with transaction() as db:
            daily = insert(UsageDaily).values(
                user_id=user_id,
                date=now.date(),
                provider=provider,
                model=model,
                request_count=1,
                input_tokens=values.get("input_tokens") or 0,
                output_tokens=values.get("output_tokens") or 0,
                updated_at=now,
            )
            await db.execute(
                daily.on_conflict_do_update(
                    index_elements=["user_id", "date", "provider", "model"],
                    set_=dict(
                        request_count=UsageDaily.request_count + 1,
                        input_tokens=UsageDaily.input_tokens
                        + func.coalesce(daily.excluded.input_tokens, 0),
                        output_tokens=UsageDaily.output_tokens
                        + func.coalesce(daily.excluded.output_tokens, 0),
                        updated_at=now,
                    ),
                )
            )
            # Hourly twin — same upsert-increment, floored to the UTC hour so
            # the "last 24 hours" chart can bucket without a content trail.
            hourly = insert(UsageHourly).values(
                user_id=user_id,
                bucket_hour=now.replace(minute=0, second=0, microsecond=0),
                provider=provider,
                model=model,
                request_count=1,
                input_tokens=values.get("input_tokens") or 0,
                output_tokens=values.get("output_tokens") or 0,
                updated_at=now,
            )
            await db.execute(
                hourly.on_conflict_do_update(
                    index_elements=["user_id", "bucket_hour", "provider", "model"],
                    set_=dict(
                        request_count=UsageHourly.request_count + 1,
                        input_tokens=UsageHourly.input_tokens
                        + func.coalesce(hourly.excluded.input_tokens, 0),
                        output_tokens=UsageHourly.output_tokens
                        + func.coalesce(hourly.excluded.output_tokens, 0),
                        updated_at=now,
                    ),
                )
            )
    except Exception:
        # asyncpg surfaces raw OSError (e.g. ConnectionRefusedError) outside the
        # SQLAlchemyError hierarchy; usage is best-effort metadata and must
        # never break a completed stream. exc_info keeps the root cause
        # (constraint/DDL drift) diagnosable from logs alone.
        logger.warning("usage_recording_failed", exc_info=True)


async def persist(
    principal: Principal, prepared: PreparedStream, text: str, metadata: dict
) -> None:
    """Commit assistant output before done; skip every content write in Privacy Mode."""
    if prepared.private or not text:
        return
    async with transaction() as db:
        stamp = await sync_stamp(db, principal.user_id)
        if (await settings_for(db, principal.user_id)).privacy_mode_enabled:
            # Also guards disconnect partial writes; once private, stay ephemeral.
            prepared.private = True
            return
        conv = await owned(
            db,
            Conversation,
            prepared.cid,
            principal.user_id,
            "CONVERSATION_NOT_FOUND",
            True,
        )
        db.add(
            Message(
                id=prepared.mid,
                conversation_id=conv.id,
                sender_role="assistant",
                content=text,
                provider_used=prepared.provider_name,
                model_used=prepared.model,
                created_at=stamp,
                **metadata,
            )
        )
        conv.version += 1
        conv.updated_at = stamp


def event(name: str, value: dict) -> str:
    """Encode SSE without allowing content to inject event delimiters."""
    return f"event: {name}\ndata: {json.dumps(jsonable_encoder(value),ensure_ascii=False)}\n\n"


async def check_stream_revocation(principal: Principal) -> None:
    """Check sticky per-session revocation without opening a streaming DB session."""
    try:
        if await redis.client.exists(f"revoked_users:{principal.user_id}"):
            raise AppException(401, "USER_SUSPENDED", "Account was suspended")
        if not principal.development and await redis.client.exists(
            f"revoked_sessions:{principal.session_id}"
        ):
            raise AppException(401, "UNAUTHORIZED", "Session has ended")
    except RedisError:
        pass  # ADR-010: declared degraded-stream policy.


async def generate(
    principal: Principal, prepared: PreparedStream
) -> AsyncGenerator[str, None]:
    """Yield tokens, then commit, and close the provider on every exit path."""
    chunks = []
    persisted = False
    size = 0
    upstream = prepared.provider.generate_stream(prepared.messages, prepared.model)
    stream = bounded_tokens(upstream)
    try:
        await redis.metric(prepared.provider_name)
        yield event(
            "start", dict(conversation_id=prepared.cid, message_id=prepared.mid)
        )
        async for kind, token in stream:
            if kind == "hb":
                # SSE comment frame: ignored by event parsers, keeps proxies open.
                yield HEARTBEAT_FRAME
                continue
            await check_stream_revocation(principal)
            validate_postgres_text(token)
            size += len(token)
            if size > 100000:
                raise AppException(
                    502,
                    "UPSTREAM_AI_ERROR",
                    "Provider output exceeded the safe limit",
                )
            chunks.append(token)
            yield event("token", dict(content=token, index=len(chunks) - 1))
        text = "".join(chunks)
        await check_stream_revocation(principal)
        if not text.strip():
            raise AppException(
                502, "UPSTREAM_AI_ERROR", "Provider returned no usable text"
            )
        finish_reason = prepared.provider.finish_reason
        if finish_reason not in {"stop", "length"}:
            raise AppException(
                502,
                "UPSTREAM_AI_ERROR",
                "Provider did not complete a usable response; retry manually",
            )
        metadata, citations = attribution(text, prepared.sources)
        if finish_reason == "length":
            metadata.update(
                is_grounded=False,
                uncertainty_flag=True,
                grounding_notes="truncated_by_provider: output token limit reached",
            )
        for citation in citations:
            yield event("citation", citation)
        # Aggregate usage is recorded after the authoritative revocation check
        # and before/with content persistence; Privacy Mode still records it.
        usage = prepared.provider.usage or {}
        await record_usage(
            principal.user_id, prepared.provider_name, prepared.model, usage
        )
        try:
            await persist(principal, prepared, text, metadata)
            persisted = True
        except Exception as exc:
            logger.warning("assistant_persistence_failed")
            raise AppException(
                500,
                "PERSISTENCE_FAILED",
                "Failed to persist response; keep this text in the current UI and copy it",
            ) from exc
        yield event(
            "done",
            dict(
                message_id=prepared.mid,
                finish_reason=finish_reason,
                provider=prepared.provider_name,
                model=prepared.model,
                total_tokens=(
                    usage["input_tokens"] + usage["output_tokens"]
                    if usage.get("input_tokens") is not None
                    and usage.get("output_tokens") is not None
                    else None
                ),
                input_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
                **metadata,
            ),
        )
    except (asyncio.CancelledError, GeneratorExit):
        # Stop token consumption before doing any best-effort partial DB write.
        await shielded_cleanup(upstream.aclose)
        if chunks and not persisted and not prepared.private:
            try:
                await shielded_cleanup(
                    lambda: persist(
                        principal,
                        prepared,
                        "".join(chunks),
                        dict(
                            is_grounded=False,
                            uncertainty_flag=True,
                            grounding_notes="interrupted_by_client",
                        ),
                    )
                )
            except Exception:
                logger.warning("partial_response_persistence_failed")
        raise
    except AppException as exc:
        await redis.metric("errors")
        yield event("error", exc.payload())
    except TimeoutError:
        await redis.metric("errors")
        yield event(
            "error",
            dict(
                code="UPSTREAM_AI_TIMEOUT",
                detail="AI request timed out; retry manually",
            ),
        )
    except Exception as exc:
        await redis.metric("errors")
        logger.warning("stream_generation_failed")
        # SDKs can expose transport errors directly while consuming response bytes.
        # Mid-stream auth failures surface as 403 UPSTREAM_KEY_INVALID (§5.2).
        yield event("error", provider_error(exc, midstream=True).payload())
    finally:
        try:
            # Close the pacing generator first so a pending token read is
            # cancelled through its own abandon path before upstream closure.
            await shielded_cleanup(stream.aclose)
        finally:
            try:
                await shielded_cleanup(upstream.aclose)
            finally:
                try:
                    await shielded_cleanup(prepared.lease.close)
                finally:
                    prepared.provider.key = ""
                    prepared.messages.clear()
                    prepared.sources.clear()
                    chunks.clear()


async def complete_source(
    principal: Principal,
    url: str,
    text: str,
    instruction: str,
    bypass: bool,
    max_tokens: int = 4096,
) -> str:
    """Run non-streaming quiz/proactive generation through the same policy and key gateway."""
    async with transaction() as db:
        settings = await settings_for(db, principal.user_id)
        enforce(settings, url, text, bypass)
        provider_name = settings.default_provider
        if provider_name is None:
            # default_provider was reset to NULL after its key was deleted (§4.3).
            raise AppException(
                400,
                "NO_ACTIVE_API_KEY",
                "Configure an active key for the selected provider",
            )
        key, base_url = await active_credential(db, principal.user_id, provider_name)
        provider = ProviderFactory.create(provider_name, key, base_url)
        model = settings.default_model
        messages, _ = build_messages(
            "chat",
            text,
            "",
            instruction,
            [],
            settings.target_language,
            settings.explanation_level,
            settings.persona,
        )
    await redis.metric(provider_name)
    try:
        return await asyncio.wait_for(
            provider.generate_complete(messages, model, max_tokens), timeout=90
        )
    except TimeoutError as exc:
        raise AppException(
            504, "UPSTREAM_AI_TIMEOUT", "AI provider timed out; retry manually"
        ) from exc
    except AppException:
        raise
    except Exception as exc:
        raise provider_error(exc) from exc
    finally:
        provider.key = ""
        messages.clear()


async def dismiss_insight(principal: Principal, page_url: str) -> None:
    """Cache a 24h insight suppression for the page's domain (BE-24, ADR-018)."""
    from app.services.insight_service import domain_of

    await redis.insight_mark_dismissed(
        str(principal.user_id), domain_of(page_url), INSIGHT_DISMISS_TTL_SECONDS
    )


async def _insight_enrichment(
    principal: Principal, consent: bool, page_url: str
) -> tuple[dict | None, tuple[str, str] | None]:
    """Aggregate the current domain and build the optional insight field.

    Consent (re-read under the user row lock by the caller), the 24h dismissal
    cache and the daily per-domain cap all gate this field. Redis degraded
    mode skips the cap and dismissal checks. Returns the field and the cap
    key coordinates; the caller increments the cap only after the upstream
    hint completes, so failed suggestions never consume cap quota.
    """
    if not consent:
        return None, None
    from app.services.insight_service import domain_of, domain_signal

    uid = str(principal.user_id)
    domain = domain_of(page_url)
    if await redis.insight_dismissed(uid, domain):
        return None, None
    cap = await redis.insight_cap_count(uid, domain)
    settings = get_settings()
    if cap is not None and cap >= settings.insight_daily_cap_per_domain:
        return None, None
    signal = await domain_signal(principal, domain)
    if signal not in {"medium", "high"}:
        return None, None
    return dict(domain_difficulty=signal, suggested_action="quiz"), (uid, domain)


async def proactive(principal: Principal, data: ProactiveSuggestRequest) -> dict:
    """Respect opt-out and sensitivity; suggestions never execute the suggested action."""
    async with transaction() as db:
        # ADR-017: consent is re-read under the user row lock at the point
        # of use, so a concurrent settings flip is never observed stale.
        await lock_user(db, principal.user_id)
        settings = await settings_for(db, principal.user_id)
        threshold = {"low": 45, "medium": 25, "high": 15}[
            settings.proactive_sensitivity
        ]
        consent = settings.personalization_consent
        if (
            not settings.proactive_assistance_enabled
            or data.dwell_time_seconds < threshold
        ):
            return {"data": {"has_suggestion": False}}
    paragraph_hash = paragraph_fingerprint(data.paragraph_text)
    # Redis TTL dedup (ISSUE-043): a repeated paragraph re-dispatches nothing for
    # 5 minutes; degraded Redis silently skips both the check and the write.
    if await redis.proactive_seen(str(principal.user_id), paragraph_hash):
        return {"data": {"has_suggestion": False}}
    # Cap and dismissal checks run before any provider dispatch so an exhausted
    # or dismissed domain never spends upstream quota on enrichment it would drop.
    enrichment, cap_key = await _insight_enrichment(principal, consent, data.page_url)
    hint = await complete_source(
        principal,
        data.page_url,
        data.paragraph_text,
        "Return one short optional hint (at most two sentences) about the hardest concept. Do not perform any action.",
        data.bypass_protection,
    )
    await redis.proactive_mark(
        str(principal.user_id), paragraph_hash, PROACTIVE_DEDUP_TTL_SECONDS
    )
    if enrichment is not None and cap_key is not None:
        # The suggestion completed; only now does it consume cap quota.
        uid, domain = cap_key
        await redis.insight_cap_increment(uid, domain, INSIGHT_CAP_TTL_SECONDS)
    payload = dict(
        has_suggestion=True,
        suggestion_type="key_concept",
        hint=hint[:1000],
        suggested_action="explain",
    )
    if enrichment is not None:
        payload["insight"] = enrichment
    return {"data": payload}


async def bounded_tokens(
    upstream: AsyncGenerator[str, None],
) -> AsyncGenerator[tuple[str, str], None]:
    """Bound total generation duration and stalled token reads on Python 3.10+.

    While the provider is silent, yield ``("hb", None)`` markers every 8 seconds
    so the SSE response emits a heartbeat comment and load balancers keep the
    connection open (deployment.md §6). A provider stall beyond 45 seconds or a
    total duration beyond 180 seconds still raises ``TimeoutError``. The token
    read is never cancelled by a heartbeat: only beats are, so a resumed read
    keeps the same upstream iterator alive.
    """
    deadline = time.monotonic() + 180
    stalled = 0.0
    reader: asyncio.Future | None = None

    async def abandon() -> None:
        """Cancel a pending token read and let provider cleanup finish."""
        nonlocal reader
        if reader is not None:
            pending = reader
            if not pending.done():
                pending.cancel()
            with suppress(asyncio.CancelledError, Exception):
                # anyio cancellation is sticky: only a shielded scope may await
                # here after the enclosing task was already cancelled.
                await shielded_cleanup(lambda: pending)
        reader = None

    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await abandon()
                raise TimeoutError()
            if reader is None:
                reader = asyncio.ensure_future(upstream.__anext__())
            beat = asyncio.ensure_future(
                asyncio.sleep(min(HEARTBEAT_INTERVAL, remaining))
            )
            try:
                await asyncio.wait({reader, beat}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                beat.cancel()
                with suppress(asyncio.CancelledError):
                    await beat
            if beat.done() and not reader.done():
                stalled += HEARTBEAT_INTERVAL
                if stalled >= STALL_LIMIT:
                    await abandon()
                    raise TimeoutError()
                yield "hb", ""
                continue
            try:
                token = reader.result()
            except StopAsyncIteration:
                return
            reader = None
            stalled = 0.0
            yield "token", token
    finally:
        await abandon()
