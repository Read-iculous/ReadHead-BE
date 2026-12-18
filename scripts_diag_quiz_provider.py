"""Diag round 2: reproduce the quiz parse failure at max_tokens=8192 with the
user's real custom provider (FPT GLM-5.3-Flash), real page text, EXACT BE
prompt pipeline, streaming like the adapter. Print finish_reason, usage,
reasoning size, and validation outcome. Key stays in memory.

Run: .venv\\Scripts\\python.exe scripts_diag_quiz_provider.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import openai
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.ai.grounding import build_messages
from app.core.security import decrypt_secret
from app.schemas.quiz import GeneratedQuiz

INSTRUCTION = (
    'Return ONLY JSON: {"questions":[{"question_id":1,"question_text":"...",'
    '"options":["...","...","...","..."],"correct_option":0,'
    '"explanation":"...source evidence..."}]}. Generate 3 to 5 questions with '
    "unique IDs 1..5, exactly 4 options, zero-based correct_option. "
    "Use only the page; no invented facts. Escape every double quote inside "
    "string values. Keep each explanation under 300 characters. Output one "
    "JSON object and nothing else - no markdown fences, no prose."
)
RETRY_SUFFIX = (
    " Your previous reply was not valid JSON. Reply again with ONLY the"
    " corrected JSON object - no markdown fences, no prose, all string"
    ' values valid JSON (escape inner double quotes as \\").'
)


def load_wikipedia_text() -> str:
    import re

    import httpx

    r = httpx.get(
        "https://en.wikipedia.org/wiki/Main_Page",
        headers={"User-Agent": "Mozilla/5.0 (diag)"},
        timeout=30,
    )
    r.raise_for_status()
    html = r.text
    html = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", html)
    text = re.sub(r"<[^>]+>", "\n", html)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


async def fetch_key() -> str:
    import asyncpg

    be_settings = get_settings()
    conn = await asyncpg.connect(
        be_settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        row = await conn.fetchrow(
            "SELECT encrypted_key FROM user_api_keys k JOIN users u ON u.id = k.user_id "
            "WHERE u.email = '23021716@vnu.edu.vn' AND k.provider = 'custom'"
        )
        return decrypt_secret(row["encrypted_key"])
    finally:
        await conn.close()


async def one_call(client: openai.AsyncOpenAI, messages, label: str) -> str | None:
    """Mirror the BE adapter path exactly. Returns cleaned text or None."""
    parts: list[str] = []
    reasoning_chars = 0
    finish = None
    post_finish = []  # content chunks arriving AFTER the finish frame
    usage = None
    stream = await client.chat.completions.create(
        model="GLM-5.3-Flash",
        messages=messages,
        stream=True,
        stream_options={"include_usage": True},
        max_tokens=8192,
    )
    finished = False
    async for event in stream:
        if getattr(event, "usage", None):
            usage = event.usage
        if event.choices:
            choice = event.choices[0]
            if choice.finish_reason:
                finish = choice.finish_reason
                finished = True
            delta = choice.delta
            rc = getattr(delta, "reasoning_content", None)
            if rc:
                reasoning_chars += len(rc)
            if delta.content:
                if finished:
                    post_finish.append(delta.content)
                else:
                    parts.append(delta.content)
    text = "".join(parts)
    if post_finish:
        pf = "".join(post_finish)
        print(
            f"[{label}] ⚠️ POST-FINISH CONTENT: {len(pf)} chars "
            f"head={pf[:80]!r} tail={pf[-80:]!r}"
        )
    u = getattr(usage, "total_tokens", None) if usage else None
    ct = getattr(usage, "completion_tokens", None) if usage else None
    print(
        f"[{label}] finish={finish!r} content={len(text)}ch "
        f"reasoning={reasoning_chars}ch completion_tokens={ct} total_tokens={u}"
    )
    if finish != "stop":
        print(f"[{label}] BE would raise UPSTREAM_AI_ERROR (finish != stop)")
        print(f"[{label}] content tail:", repr(text[-120:]))
        return None
    clean = text.strip()
    if clean.startswith("```"):
        clean = "\n".join(clean.splitlines()[1:-1]).strip()
    start, end = clean.find("{"), clean.rfind("}")
    if start != -1 and end > start:
        clean = clean[start : end + 1]
    try:
        quiz = GeneratedQuiz.model_validate_json(clean)
        print(f"[{label}] VALID ✅ ({len(quiz.questions)}q)")
        return text
    except ValidationError as exc:
        print(f"[{label}] INVALID ❌")
        for err in exc.errors()[:3]:
            print(f"  err: {err.get('type')} {str(err.get('msg'))[:90]}")
        # Show the offending line
        loc_line = next((e for e in exc.errors() if "line" in str(e.get("msg", ""))), None)
        if loc_line:
            import re as _re

            m = _re.search(r"line (\d+)", str(loc_line.get("msg")))
            if m:
                ln = int(m.group(1))
                print("  offending line:", repr(clean.splitlines()[ln - 1][:140]))
        return None


async def main() -> None:
    key = await fetch_key()
    page_text = load_wikipedia_text()
    print(f"[diag] page text: {len(page_text)} chars (en.wikipedia Main_Page)")
    messages, _ = build_messages(
        "chat", page_text, "", INSTRUCTION, [], "vi", "standard", "general"
    )
    failures = 0
    async with openai.AsyncOpenAI(
        api_key=key, base_url="https://token-api.fpt.ai/v1", max_retries=0, timeout=90
    ) as client:
        for attempt in range(1, 9):
            label = f"try{attempt}"
            ok = await one_call(client, messages, label)
            if ok is None:
                failures += 1
                # Retry path: corrected instruction, exactly like the fix.
                await one_call(client, messages, label + "-RETRY")
    print(f"[diag] first-attempt failures: {failures}/8")


asyncio.run(main())
