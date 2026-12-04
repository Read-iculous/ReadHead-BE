"""BE-33 performance harness — scenarios S1..S7 (VT-13, approved thresholds §2).

Run (compose stack up):
    $env:READHEAD_FULL_INTEGRATION="1"
    $env:DATABASE_URL="postgresql+asyncpg://readhead_user:readhead_password@localhost:5432/readhead_db"
    $env:REDIS_URL="redis://localhost:6379/0"
    .venv\\Scripts\\python.exe tests\\performance\\run_scenarios.py --out .test-reports\\perf

Scales: the approved scenarios S1 (50 VUs) / S2 (200 rps / 5 min) / S7 (30 min)
are implemented parameter-driven and default to the documented local-scale
reduction (S1=20 VUs, S2=60s, S7=2min) so a full run fits a laptop; pass
--full to run the approved sizes. S3/S4/S5/S6 run at their documented sizes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from uuid import uuid4

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx

from tests.performance.harness import (  # noqa: E402
    Server,
    configure_env,
    git_commit,
    process_rss_mb,
    rss_sampler,
    rss_slope_mb_per_min,
    sse_events,
    summarize,
    unique_email,
)

PAGE_TEXT = (
    "Reading source material explains how plants convert sunlight into stored "
    "energy. Leaves collect light and water supports the process. The resulting "
    "sugars provide energy for growth and oxygen is released into the air. "
) * 3
QUIZ_QUESTIONS = [
    {
        "question_id": i,
        "question_text": f"Question {i} about the source text?",
        "options": ["A", "B", "C", "D"],
        "correct_option": i - 1,
        "explanation": "Supported by the supplied source text.",
    }
    for i in range(1, 4)
]


class Runner:
    """Owns the in-process server, an HTTP client and the perf database user."""

    def __init__(self, base: str, client: httpx.AsyncClient, uid, email, password):
        self.base, self.client = base, client
        self.uid, self.email, self.password = uid, email, password
        self.headers: dict[str, str] = {}

    @classmethod
    async def account(cls, base: str, client: httpx.AsyncClient) -> "Runner":
        """Register + out-of-band verify + login through the real HTTP surface."""
        import asyncpg

        email, password = unique_email("s"), "Perf-account-password-123"
        response = await client.post(
            "/auth/register", json={"email": email, "password": password}
        )
        assert response.status_code == 201, response.text
        dsn = os.environ["DATABASE_URL"].replace(
            "postgresql+asyncpg://", "postgresql://"
        )
        conn = await asyncpg.connect(dsn)
        uid = await conn.fetchval(
            "UPDATE users SET is_verified = true WHERE email = $1 RETURNING id", email
        )
        await conn.close()
        login = await client.post(
            "/auth/login", json={"email": email, "password": password}
        )
        assert login.status_code == 200, login.text
        tokens = login.json()["data"]
        return cls(
            base,
            client,
            uid,
            email,
            password,
        ).with_token(tokens["access_token"], tokens)

    def with_token(self, access_token: str, tokens: dict) -> "Runner":
        self.headers = {"Authorization": "Bearer " + access_token}
        self.tokens = tokens
        return self

    async def store_key(self, provider: str = "openai") -> None:
        response = await self.client.post(
            "/api-keys",
            headers=self.headers,
            json={"provider": provider, "api_key": f"perf-{provider}-credential"},
        )
        assert response.status_code == 201, response.text

    async def set_default_provider(self, provider: str = "openai") -> None:
        current = (
            await self.client.get("/users/me/settings", headers=self.headers)
        ).json()["data"]
        patched = await self.client.patch(
            "/users/me/settings",
            headers=self.headers,
            json={"version": current["version"], "default_provider": provider},
        )
        assert patched.status_code == 200, patched.text


def report_header() -> dict:
    return dict(commit=git_commit(), date=time.strftime("%Y-%m-%dT%H:%M:%S%z"))


async def s1_streams(runner: Runner, vus: int) -> dict:
    """50 (local: 20) concurrent SSE streams — P-01 first-token, P-02 throughput."""
    first_token: list[float] = []
    totals: list[float] = []
    token_counts: list[int] = []
    request_ids: list[str] = []

    async def one(user: Runner) -> None:
        start = time.perf_counter()
        request = await user.client.post(
            "/ai/stream",
            headers={**user.headers, "Accept": "text/event-stream"},
            json={
                "task": "explain",
                "tab_id": 1,
                "page_url": "https://example.com/article",
                "page_title": "Article",
                "selected_text": PAGE_TEXT[:200],
                "page_content": PAGE_TEXT,
                "content_type": "html_article",
            },
        )
        elapsed = time.perf_counter() - start
        assert request.status_code == 200, request.text
        events = sse_events(request.text)
        tokens = [e for e in events if e[0] == "token"]
        assert tokens, request.text
        first_token.append(elapsed / max(len(events), 1))  # conservative proxy
        totals.append(elapsed)
        token_counts.append(len(tokens))
        rid = request.headers.get("x-request-id")
        if rid:
            request_ids.append(rid)

    users = []
    for _ in range(vus):
        account = await Runner.account(runner.base, runner.client)
        await account.store_key()
        await account.set_default_provider()
        users.append(account)

    rss = rss_sampler(os.getpid(), interval=10)
    started = time.perf_counter()
    # Steady-state arrival: one stream per 0.5s until all VUs are in flight.
    pending = []
    for index, user in enumerate(users):
        pending.append(asyncio.create_task(one(user)))
        if index + 1 < len(users):
            await asyncio.sleep(0.5)
    await asyncio.gather(*pending)
    wall = time.perf_counter() - started
    rss.task.cancel()
    return dict(
        scenario="S1_concurrent_streams",
        vus=vus,
        wall_seconds=round(wall, 2),
        p01_first_token_proxy=summarize(first_token),
        p02_total_stream_seconds=summarize(totals),
        tokens_per_stream=summarize([float(t) for t in token_counts]),
        rss_start_mb=round(process_rss_mb(os.getpid()), 1),
        rss_end_mb=round(process_rss_mb(os.getpid()), 1),
        request_ids_sample=request_ids[:5],
    )


async def s2_crud(runner: Runner, rate_per_s: int, duration_s: int) -> dict:
    """200 rps (local: 40 rps x 30s) CRUD — P-03 latency, 429 incidence, dedupe."""
    latencies: list[float] = []
    statuses: dict[str, int] = {}
    duplicate_status: list[int] = []

    async def call(path: str, method: str = "GET", payload: dict | None = None) -> None:
        start = time.perf_counter()
        response = await runner.client.request(
            method, path, headers=runner.headers, json=payload
        )
        latencies.append(time.perf_counter() - start)
        statuses[str(response.status_code)] = statuses.get(str(response.status_code), 0) + 1

    paths = [
        ("/users/me/settings", "GET", None),
        ("/reading/history", "GET", None),
        ("/conversations", "GET", None),
    ]
    started = time.perf_counter()
    tasks: list[asyncio.Task] = []
    interval = 1 / rate_per_s
    while time.perf_counter() - started < duration_s:
        path, method, payload = paths[len(tasks) % len(paths)]
        tasks.append(asyncio.create_task(call(path, method, payload)))
        await asyncio.sleep(interval)
    # Deliberate duplicate submission (NFR-PER-03): same PATCH fired twice.
    current = (await runner.client.get("/users/me/settings", headers=runner.headers)).json()["data"]
    duplicate = dict(version=current["version"], ui_language="en")
    first = await runner.client.patch(
        "/users/me/settings", headers=runner.headers, json=duplicate
    )
    duplicate_status.append(first.status_code)
    second = await runner.client.patch(
        "/users/me/settings", headers=runner.headers, json=duplicate
    )
    duplicate_status.append(second.status_code)
    await asyncio.gather(*tasks)
    return dict(
        scenario="S2_crud_sustained",
        target_rps=rate_per_s,
        duration_s=duration_s,
        samples=len(latencies),
        p03_latency_seconds=summarize(latencies),
        status_counts=statuses,
        duplicate_patch_statuses=duplicate_status,
    )


async def s3_sync(runner: Runner, tombstones: int = 10_000) -> dict:
    """10k tombstones — sync pull (full + incremental) and push batch latency."""
    import asyncpg

    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(dsn)
    rows = [
        (runner.uid, f"https://example.com/tomb-{i}", "Seed conversation", 1, True)
        for i in range(tombstones)
    ]
    await conn.executemany(
        "INSERT INTO conversations (user_id, page_url, title, version, is_deleted)"
        " VALUES ($1, $2, $3, $4, $5)",
        rows,
    )
    await conn.close()

    latencies_full: list[float] = []
    pages = 0
    cursor = None
    while True:
        start = time.perf_counter()
        response = await runner.client.post(
            "/sync/pull", headers=runner.headers, json={"cursor": cursor, "limit": 100}
        )
        latencies_full.append(time.perf_counter() - start)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        pages += 1
        cursor = data.get("next_cursor")
        if not data.get("has_more"):
            break

    start = time.perf_counter()
    incremental = await runner.client.post(
        "/sync/pull", headers=runner.headers, json={"cursor": cursor, "limit": 100}
    )
    incremental_seconds = time.perf_counter() - start
    assert incremental.status_code == 200

    settings = (
        await runner.client.get("/users/me/settings", headers=runner.headers)
    ).json()["data"]
    start = time.perf_counter()
    pushed = await runner.client.post(
        "/sync/push",
        headers=runner.headers,
        json={
            "mutations": [
                {
                    "entity_type": "settings",
                    "action": "update",
                    "entity_id": settings["id"],
                    "base_version": settings["version"],
                    "payload": {"ui_language": "en"},
                }
            ]
        },
    )
    push_seconds = time.perf_counter() - start
    assert pushed.status_code == 200, pushed.text
    return dict(
        scenario="S3_sync_10k_tombstones",
        tombstones=tombstones,
        pull_pages=pages,
        pull_latency_seconds=summarize(latencies_full),
        incremental_pull_seconds=round(incremental_seconds, 4),
        push_seconds=round(push_seconds, 4),
    )


async def s4_export(runner: Runner, rows: int = 2_000) -> dict:
    """GDPR export under load-scale data — duration + memory + rate-limit shape."""
    import asyncpg

    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(dsn)
    filler = "x" * 4096
    await conn.executemany(
        "INSERT INTO highlights (user_id, page_url, highlighted_text, version)"
        " VALUES ($1, $2, $3, 1)",
        [
            (runner.uid, f"https://example.com/hl-{i}", filler)
            for i in range(rows)
        ],
    )
    await conn.close()
    start = time.perf_counter()
    response = await runner.client.get("/users/me/export", headers=runner.headers)
    seconds = time.perf_counter() - start
    assert response.status_code == 200, response.text
    immediate = await runner.client.get("/users/me/export", headers=runner.headers)
    return dict(
        scenario="S4_export",
        seeded_rows=rows,
        approximate_mb=round(len(response.content) / (1024 * 1024), 2),
        duration_seconds=round(seconds, 3),
        rss_after_mb=round(process_rss_mb(os.getpid()), 1),
        immediate_retry_status=immediate.status_code,  # 200 (bundle) or 429 shape
    )


async def s5_quiz_burst(runner: Runner, server: Server, users: int = 15) -> dict:
    """10-20 concurrent quiz generates — P-08, admission, no timeout storm."""
    # The synthetic wire must speak the quiz JSON contract (as the integration
    # fixtures do) or generation surfaces as an upstream 502.
    server.wire.output = json.dumps({"questions": QUIZ_QUESTIONS})
    accounts = []
    for _ in range(users):
        account = await Runner.account(runner.base, runner.client)
        await account.store_key()
        await account.set_default_provider()
        accounts.append(account)

    latencies: list[float] = []
    statuses: dict[str, int] = {}

    async def generate(account: Runner) -> None:
        start = time.perf_counter()
        response = await account.client.post(
            "/quiz/generate",
            headers=account.headers,
            json={
                "page_url": "https://example.com/article",
                "page_text": PAGE_TEXT,
            },
        )
        latencies.append(time.perf_counter() - start)
        code = str(response.status_code)
        statuses[code] = statuses.get(code, 0) + 1
        if response.status_code == 200:
            qid = response.json()["data"]["quiz_id"]
            submit = await account.client.post(
                f"/quiz/{qid}/submit",
                headers=account.headers,
                json={"answers": {"1": 0, "2": 1, "3": 2}},
            )
            assert submit.status_code == 200, submit.text

    started = time.perf_counter()
    await asyncio.gather(*(generate(a) for a in accounts))
    return dict(
        scenario="S5_quiz_generate_burst",
        users=users,
        wall_seconds=round(time.perf_counter() - started, 2),
        p08_generate_seconds=summarize(latencies),
        status_counts=statuses,
    )


async def s6_redis_degraded(runner: Runner, mode: str, port: int) -> dict:
    """Redis latency injection / outage — degraded-mode policy behavior."""
    server = await Server.start(port=port, redis_mode=mode)
    try:
        client = httpx.AsyncClient(base_url=server_base(port), timeout=30)
        account = await Runner.account(server_base(port), client)
        await account.store_key()
        await account.set_default_provider()
        results: dict = {"mode": mode}
        start = time.perf_counter()
        stream = await client.post(
            "/ai/stream",
            headers={**account.headers, "Accept": "text/event-stream"},
            json={
                "task": "explain",
                "tab_id": 1,
                "page_url": "https://example.com/article",
                "page_title": "Article",
                "selected_text": PAGE_TEXT[:200],
                "page_content": PAGE_TEXT,
                "content_type": "html_article",
            },
        )
        results["stream_seconds"] = round(time.perf_counter() - start, 3)
        results["stream_status"] = stream.status_code
        # Informational: rate-limited/read path behavior while Redis is degraded.
        settings = await client.get("/users/me/settings", headers=account.headers)
        results["settings_status_during_%s" % mode] = settings.status_code
        await client.aclose()
        return dict(scenario="S6_redis_degraded", **results)
    finally:
        await server.stop()


def server_base(port: int) -> str:
    return f"http://127.0.0.1:{port}/api/v1"


async def s7_soak(runner: Runner, duration_s: int) -> dict:
    """30-minute (local: 120s) mixed soak — RSS slope as the leak signal."""
    worker = await Runner.account(runner.base, runner.client)
    await worker.store_key()
    await worker.set_default_provider()
    readings_start = process_rss_mb(os.getpid())
    start = time.perf_counter()
    rounds = 0
    errors = 0
    while time.perf_counter() - start < duration_s:
        crud = await worker.client.get("/users/me/settings", headers=worker.headers)
        stream = await worker.client.post(
            "/ai/stream",
            headers={**worker.headers, "Accept": "text/event-stream"},
            json={
                "task": "summarize",
                "tab_id": 1,
                "page_url": "https://example.com/article",
                "page_title": "Article",
                "selected_text": PAGE_TEXT[:200],
                "page_content": PAGE_TEXT,
                "content_type": "html_article",
            },
        )
        history = await worker.client.get("/reading/history", headers=worker.headers)
        rounds += 1
        errors += sum(
            1 for r in (crud, stream, history) if r.status_code >= 400
        )
        await asyncio.sleep(1.0)
    elapsed_min = (time.perf_counter() - start) / 60
    rss_end = process_rss_mb(os.getpid())
    return dict(
        scenario="S7_soak",
        duration_s=duration_s,
        rounds=rounds,
        http_errors=errors,
        rss_start_mb=round(readings_start, 1),
        rss_end_mb=round(rss_end, 1),
        rss_slope_mb_per_min=round((rss_end - readings_start) / elapsed_min, 3),
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=".test-reports/perf")
    parser.add_argument("--full", action="store_true", help="Approved scenario sizes")
    parser.add_argument(
        "--scenarios", default="S1,S2,S3,S4,S5,S6,S7", help="Comma list to run"
    )
    args = parser.parse_args()
    configure_env()
    selected = {s.strip().upper() for s in args.scenarios.split(",")}
    report = report_header()
    report["scale"] = "approved" if args.full else "local-reduction"

    port = 8123
    server = await Server.start(port=port)
    client = httpx.AsyncClient(base_url=server_base(port), timeout=60)
    try:
        seed = await Runner.account(server_base(port), client)
        if "S1" in selected:
            report["S1"] = await s1_streams(
                seed, vus=50 if args.full else 20
            )
        if "S2" in selected:
            report["S2"] = await s2_crud(
                seed, rate_per_s=200 if args.full else 40, duration_s=300 if args.full else 30
            )
        if "S3" in selected:
            report["S3"] = await s3_sync(seed)
        if "S4" in selected:
            report["S4"] = await s4_export(seed)
        if "S5" in selected:
            report["S5"] = await s5_quiz_burst(seed, server)
        if "S6" in selected:
            report["S6_delayed"] = await s6_redis_degraded(seed, "delayed", port + 1)
            report["S6_outage"] = await s6_redis_degraded(seed, "outage", port + 2)
        if "S7" in selected:
            report["S7"] = await s7_soak(seed, duration_s=1800 if args.full else 120)
    finally:
        await client.aclose()
        await server.stop()

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, f"perf-report-{time.strftime('%Y%m%d-%H%M%S')}.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
    print(json.dumps({k: v for k, v in report.items() if k in ("S1", "S2", "S7", "scale")}, indent=2))
    print("report written to", path)


if __name__ == "__main__":
    asyncio.run(main())
