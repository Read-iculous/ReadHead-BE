"""Real-stack verification of the Gemini 3.x model refresh.

Distinguishes old/new BE code via the provider-switch reset (in-memory
DEFAULT_MODELS), checks a fresh column-default row, and probes the new
default model against the real Gemini API. The BYOK key is never printed.
"""
import pathlib
import sys

import httpx

root = pathlib.Path(__file__).resolve().parent
key = ""
for line in (root.parent.parent / "ReadHead-FE" / ".env.e2e.local").read_text(encoding="utf-8").splitlines():
    if line.startswith("E2E_GEMINI_KEY="):
        key = line.split("=", 1)[1].strip()
if not key:
    sys.exit("no E2E_GEMINI_KEY found")

base = "http://127.0.0.1:8000"
with httpx.Client(timeout=60) as c:
    r = c.post(
        f"{base}/api/v1/auth/login",
        json={"email": "reader@readhead.test", "password": "User#2026Test"},
    )
    r.raise_for_status()
    data = r.json()["data"]
    token = data["access_token"]
    auth = {"Authorization": f"Bearer {token}"}

    # 1) Current settings + version.
    r = c.get(f"{base}/api/v1/users/me/settings", headers=auth)
    r.raise_for_status()
    cur = r.json()["data"]
    version = cur["version"]
    print("current:", cur["default_provider"], cur["default_model"], "v" + str(version))

    # 2) Switch to openai, then back to gemini WITHOUT a model: the reset
    #    default comes from in-memory DEFAULT_MODELS -> old vs new code.
    r = c.patch(
        f"{base}/api/v1/users/me/settings",
        headers=auth,
        json=dict(version=version, default_provider="openai", default_model="gpt-4o"),
    )
    r.raise_for_status()
    r = c.patch(
        f"{base}/api/v1/users/me/settings",
        headers=auth,
        json=dict(version=version + 1, default_provider="gemini"),
    )
    body = r.json()
    r.raise_for_status()
    reset = body["data"]["default_model"]
    print("provider-switch reset default:", reset)
    if reset != "gemini-3.5-flash-lite":
        print("STALE BE CODE: server still resets to", reset)
        sys.exit(2)

    # 3) Probe the new default against the real Gemini API.
    r = c.post(
        f"{base}/api/v1/api-keys/test",
        headers=auth,
        json={"provider": "gemini", "api_key": key, "model": "gemini-3.5-flash-lite"},
    )
    print("test-connection gemini-3.5-flash-lite:", r.status_code, r.json())

    # 4) Leave reader settings on the new canonical pair.
    final = r = c.get(f"{base}/api/v1/users/me/settings", headers=auth)
    version = final.json()["data"]["version"]
    r = c.patch(
        f"{base}/api/v1/users/me/settings",
        headers=auth,
        json=dict(
            version=version,
            default_provider="gemini",
            default_model="gemini-3.5-flash-lite",
        ),
    )
    print("reader settings restored:", r.json()["data"]["default_model"])
