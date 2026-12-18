"""Measure time-to-first-token and total stream duration (one-off diagnostic)."""

import json
import time

import httpx

BASE = "http://127.0.0.1:8000/api/v1/ai/stream"
UID = "66f6903a-3fa5-4e2d-95fe-2f40299e6c28"

SMALL = {
    "task": "chat",
    "target_language": "vi",
    "page_url": "https://example.com/small",
    "page_title": "Small page",
    "page_content": "Hà Nội là thủ đô Việt Nam, có Hồ Hoàn Kiếm với truyền thuyết vua Lê Lợi trả gươm cho rùa thần.",
    "selected_text": "",
    "user_prompt": "Hồ Gươm tên tiếng Anh là gì?",
}

# ~9KB of repeated prose — closer to a real article payload.
BIG = dict(SMALL)
BIG["page_content"] = (
    "Hà Nội là thủ đô của Việt Nam, thuộc đồng bằng sông Hồng, "
    "có lịch sử hơn 1000 năm kể từ khi vua Lý Thái Tổ dời đô về Thăng Long năm 1010. " * 30
)
BIG["page_url"] = "https://example.com/big"
BIG["user_prompt"] = "Tóm tắt ngắn nội dung trên."


def measure(label: str, body: dict) -> None:
    start = time.perf_counter()
    first_token = None
    hb_count = 0
    tokens = 0
    error = None
    try:
        with httpx.stream(
            "POST", BASE, json=body, headers={"X-User-ID": UID}, timeout=180
        ) as response:
            for line in response.iter_lines():
                if line.startswith("event: token"):
                    if first_token is None:
                        first_token = time.perf_counter() - start
                    tokens += 1
                elif line.startswith(": hb"):
                    hb_count += 1
                elif line.startswith("event: error"):
                    error = line
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    total = time.perf_counter() - start
    print(
        f"{label}: first_token={first_token and round(first_token, 1)}s "
        f"tokens={tokens} heartbeats={hb_count} total={round(total, 1)}s "
        f"error={error or 'none'}"
    )


measure("SMALL (~180 bytes content)", SMALL)
measure("BIG   (~9KB content)    ", BIG)
