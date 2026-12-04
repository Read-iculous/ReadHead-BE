"""Shared harness plumbing for the BE-33 performance scenarios (VT-13).

The harness boots the real FastAPI application in-process on a loopback port
with the synthetic provider wire (controlled token timing, cost-free) and the
project's real PostgreSQL/Redis, then drives scenarios over real HTTP so
measurements include the full ASGI middleware stack (VT-13 §3.2).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import statistics
import subprocess
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from uuid import uuid4

import httpx

PERF_ENV = {
    "READHEAD_FULL_INTEGRATION": "1",
    "JWT_SECRET_KEY": "k" * 48,
    "AI_REQUESTS_PER_MINUTE": "100000",
    "API_REQUESTS_PER_MINUTE": "100000",
    "AUTH_REQUESTS_PER_MINUTE": "100000",
    "EXPORT_REQUESTS_PER_MINUTE": "1000",
}


class Patcher:
    """Minimal stand-in for pytest.MonkeyPatch (setattr + undo)."""

    def __init__(self) -> None:
        self._undo: list = []

    def setattr(self, target, name: str, value) -> None:
        import importlib

        if isinstance(target, str):
            module_name, _, attr = target.rpartition(".")
            target = getattr(importlib.import_module(module_name), attr)
        original = getattr(target, name)
        self._undo.append((target, name, original))
        setattr(target, name, value)

    def undo(self) -> None:
        while self._undo:
            target, name, original = self._undo.pop()
            setattr(target, name, original)


def configure_env() -> None:
    """Apply perf defaults without overriding an explicit DATABASE_URL."""
    for key, value in PERF_ENV.items():
        os.environ.setdefault(key, value)
    if "ENCRYPTION_MASTER_KEY" not in os.environ:
        os.environ["ENCRYPTION_MASTER_KEY"] = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"


@dataclass
class Server:
    """In-process Uvicorn instance serving the real app on a loopback port."""

    port: int
    wire: object = None
    patcher: Patcher = field(default_factory=Patcher)
    _task: asyncio.Task | None = None
    _server: object = None

    @classmethod
    async def start(cls, port: int = 8123, redis_mode: str = "normal") -> "Server":
        """`redis_mode`: normal | delayed | outage (VT-13 S6 fault injection)."""
        import uvicorn

        from app.core import redis as redis_module
        from app.main import app
        from tests.integration.provider_wire import ProviderWire

        self = cls(port=port)
        self.wire = ProviderWire()
        if not getattr(Server, "_wire_installed", False):
            # ProviderWire.install swaps SDK constructors at module level; a
            # second install would double-wrap them. Install once per process.
            self.wire.install(self.patcher)
            Server._wire_installed = True
        from app.core.ai import factory

        self.patcher.setattr(
            factory,
            "SUPPORTED_MODELS",
            {
                provider: models | {"test-model"}
                for provider, models in factory.SUPPORTED_MODELS.items()
            },
        )
        if redis_mode != "normal":
            real = redis_module.client
            self.patcher.setattr(redis_module, "client", _FaultRedis(real, redis_mode))
        config = uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", access_log=False
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        while not getattr(self._server, "started", False):
            await asyncio.sleep(0.05)
        return self

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(self._task, timeout=10)
        self.patcher.undo()


class _FaultRedis:
    """Fault-injection wrapper around the real async Redis (VT-13 §4 S6)."""

    def __init__(self, real, mode: str, added_latency: float = 0.2) -> None:
        self._real, self._mode, self._latency = real, mode, added_latency

    def __getattr__(self, name: str):
        attr = getattr(self._real, name)
        if self._mode == "outage":
            from redis.exceptions import RedisError

            if not callable(attr):
                return attr

            def broken(*args, **kwargs):
                raise RedisError("synthetic redis outage")

            return broken

        if asyncio.iscoroutinefunction(attr):
            async def delayed(*args, **kwargs):
                await asyncio.sleep(self._latency)
                return await attr(*args, **kwargs)
            return delayed
        # Sync-returning methods (e.g. pipeline()) must stay sync; the injected
        # latency applies on the awaited Redis commands instead.
        return attr


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1)))
    return ordered[index]


def summarize(samples: list[float]) -> dict:
    return dict(
        n=len(samples),
        p50=round(percentile(samples, 50), 4),
        p95=round(percentile(samples, 95), 4),
        max=round(max(samples), 4) if samples else 0.0,
        mean=round(statistics.fmean(samples), 4) if samples else 0.0,
    )


def process_rss_mb(pid: int | None = None) -> float:
    """Cross-process RSS sample without third-party deps (VT-13 P-06 style)."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        handle = ctypes.windll.kernel32.OpenProcess(0x0400, False, pid or os.getpid())
        if handle:
            ctypes.WinDLL("psapi").GetProcessMemoryInfo(
                handle, ctypes.byref(pmc), pmc.cb
            )
            ctypes.windll.kernel32.CloseHandle(handle)
            return pmc.WorkingSetSize / (1024 * 1024)
        return 0.0
    with open(f"/proc/{pid or os.getpid()}/status", encoding="utf-8") as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def rss_sampler(pid: int, interval: float = 10.0) -> SimpleNamespace:
    """Return an object with .samples() appended by a background task."""
    state = SimpleNamespace(readings=[], task=None)

    async def loop() -> None:
        while True:
            state.readings.append((time.time(), process_rss_mb(pid)))
            await asyncio.sleep(interval)

    state.task = asyncio.create_task(loop())
    return state


def rss_slope_mb_per_min(readings: list[tuple[float, float]]) -> float:
    if len(readings) < 2:
        return 0.0
    (t0, r0), (t1, r1) = readings[0], readings[-1]
    minutes = max((t1 - t0) / 60, 1e-6)
    return round((r1 - r0) / minutes, 3)


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 - informational metadata only
        return "unknown"


def sse_events(response_text: str) -> list[tuple[str, dict]]:
    events = []
    for block in response_text.strip().split("\n\n"):
        lines = block.splitlines()
        if len(lines) >= 2 and lines[0].startswith("event:") and lines[1].startswith("data:"):
            try:
                events.append((lines[0][6:].strip(), json.loads(lines[1][5:])))
            except json.JSONDecodeError:
                continue
    return events


def unique_email(prefix: str) -> str:
    return f"perf-{prefix}-{uuid4().hex[:10]}@example.com"
