"""Resend transactional email delivery with bounded retries (BE-19).

Dispatch is fire-and-forget: HTTP responses never fail because of mail errors.
Logs stay sanitized (`FR-OPS-03`): no tokens, links, subjects or mail bodies.
"""

import asyncio
import logging
import random

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

BACKOFF_SECONDS = (1, 2, 4)
_tasks: set[asyncio.Task] = set()

RETRY_STATUS = {429, 500, 502, 503, 504}


def configured() -> bool:
    """Return whether Resend delivery has its required environment values."""
    cfg = get_settings()
    return bool(
        cfg.resend_api_key.get_secret_value()
        and cfg.mail_from_address
        and cfg.app_base_url
    )


def _client() -> httpx.AsyncClient:
    """Build the transport used by tests and production alike."""
    return httpx.AsyncClient(timeout=10)


async def send_email(to: str, subject: str, html: str) -> bool:
    """Deliver one email via the Resend HTTP API with 3 exponential retries.

    Returns True only on an accepted send; 429/5xx/timeouts retry, other 4xx
    client faults (invalid key, unverified domain) fail immediately.
    """
    cfg = get_settings()
    if not configured():
        logger.warning("email_dispatch_unconfigured")
        return False
    payload = {
        "from": cfg.mail_from_address,
        "to": [to],
        "subject": subject,
        "html": html,
    }
    headers = {
        "Authorization": f"Bearer {cfg.resend_api_key.get_secret_value()}",
        "Content-Type": "application/json",
    }
    async with _client() as client:
        for attempt in range(len(BACKOFF_SECONDS) + 1):
            retryable = False
            try:
                response = await client.post(
                    "https://api.resend.com/emails",
                    json=payload,
                    headers=headers,
                )
                if response.status_code < 300:
                    return True
                if response.status_code not in RETRY_STATUS:
                    # Configuration fault (bad key/domain): never retried.
                    logger.error(
                        "email_dispatch_rejected status=%s", response.status_code
                    )
                    return False
                retryable = True
            except httpx.TimeoutException:
                retryable = True
            except httpx.HTTPError:
                retryable = True
            if not retryable or attempt == len(BACKOFF_SECONDS):
                break
            await asyncio.sleep(
                BACKOFF_SECONDS[attempt] + random.uniform(0, 0.25)
            )
    logger.error("email_dispatch_failed retries_exhausted")
    return False


def _verification_link(token: str) -> str:
    return f"{get_settings().app_base_url}/verify-email?token={token}"


def _reset_link(token: str) -> str:
    return f"{get_settings().app_base_url}/reset-password?token={token}"


def _wrap(body: str, link_label: str, link: str) -> str:
    return (
        "<div style=\"font-family:sans-serif\">"
        f"<p>{body}</p>"
        f"<p><a href=\"{link}\">{link_label}</a></p>"
        "<p>If you did not request this, you can ignore this email.</p>"
        "</div>"
    )


def _track(task: asyncio.Task) -> None:
    """Retain background dispatch tasks so they are never garbage-collected."""
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def dispatch(
    kind: str, to: str, token: str | None = None, provider: str | None = None
) -> bool:
    """Schedule one email without blocking the HTTP response.

    Returns whether a dispatch was initiated (Resend configured); the actual
    delivery outcome is logged by the background task only.
    """
    if not configured():
        logger.warning("email_dispatch_skipped_unconfigured")
        return False
    if kind == "verification":
        link = _verification_link(token or "")
        subject = "Verify your ReadHead email address"
        body = (
            "Welcome to ReadHead! Confirm your email address to activate "
            "sign-in. This link expires in 24 hours and can be used once."
        )
        html = _wrap(body, "Verify my email", link)
    elif kind == "reset":
        link = _reset_link(token or "")
        subject = "Reset your ReadHead password"
        body = (
            "A password reset was requested for your account. This link "
            "expires in 30 minutes and can be used once."
        )
        html = _wrap(body, "Choose a new password", link)
    elif kind == "oauth_no_password":
        # No reset token exists against a nonexistent credential (§9.5); the
        # link points at the app, where the account's first-time password is
        # set from Account settings (dual-auth, BE-29).
        link = get_settings().app_base_url
        subject = "Set a password for your ReadHead account"
        body = (
            "This address signs in with a social provider. Open ReadHead, "
            "sign in with your social account, then go to Account settings "
            "to set a first-time password and enable email/password "
            "sign-in as well."
        )
        html = _wrap(body, "Open ReadHead", link)
    elif kind == "oauth_linked":
        # §10.6 anti-takeover: a NEW provider identity attached to an existing
        # account must be visible to the legitimate owner. No token, no CTA
        # beyond the app itself.
        link = get_settings().app_base_url
        provider_name = (provider or "an external").capitalize()
        subject = "A new sign-in provider was linked to your account"
        body = (
            f"Your ReadHead account can now also be signed into with "
            f"{provider_name}. If this was not you, reset your password "
            "immediately and contact support."
        )
        html = _wrap(body, "Open ReadHead", link)
    else:  # pragma: no cover - internal guard against unknown kinds
        logger.error("email_dispatch_unknown_kind")
        return False
    task = asyncio.create_task(send_email(to, subject, html))
    _track(task)
    return True
