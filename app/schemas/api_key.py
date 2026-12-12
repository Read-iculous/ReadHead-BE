"""Vault inputs; public responses contain only masked key hints."""

import ipaddress
import socket
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator

from app.schemas.common import Provider, RequestModel, validate_postgres_text


def blocked_custom_endpoint_host(host: str) -> bool:
    """SSRF guard (§10.7): reject endpoints in the non-routable danger zone.

    Loopback, link-local (incl. the cloud-metadata address 169.254.169.254)
    and unspecified addresses are never legitimate user gateways. LAN
    gateways (RFC1918, e.g. a self-hosted vLLM/LiteLLM) stay allowed — the
    BYOK model means the user probes their own infrastructure. An
    unresolvable hostname is NOT blocked here: it surfaces later through the
    normal upstream-error mapping as an unreachable provider.
    """
    lowered = host.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    try:
        infos = socket.getaddrinfo(lowered, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:  # pragma: no cover - getaddrinfo returns IPs
            continue
        if address.is_loopback or address.is_link_local or address.is_unspecified:
            return True
    return False


def normalize_base_url(value: str) -> str:
    """Normalize a user-supplied OpenAI-compatible endpoint URL.

    Requires http(s), no embedded credentials, strips the trailing slash
    so the OpenAI SDK receives a clean base URL, and applies the SSRF
    guard (§10.7) against loopback/metadata endpoints.
    """
    text = validate_postgres_text(value.strip().rstrip("/"))
    if not text:
        raise ValueError("base_url is required for the custom provider")
    try:
        url = urlparse(text)
    except Exception as exc:  # pragma: no cover - urlparse rarely raises
        raise ValueError("base_url must be a valid URL") from exc
    if url.scheme not in ("http", "https") or not url.netloc:
        raise ValueError("base_url must be an absolute http(s) URL")
    if url.username or url.password or "@" in url.netloc:
        raise ValueError("base_url must not embed credentials")
    if url.path and not url.path.startswith("/"):
        raise ValueError("base_url path is invalid")
    host = url.hostname
    if host and blocked_custom_endpoint_host(host):
        raise ValueError("Custom endpoint host is not allowed")
    return text


class ApiKeyCreateRequest(RequestModel):
    """Validate and atomically replace a provider key.

    The ``custom`` provider stores a user-supplied OpenAI-compatible
    endpoint (``base_url``) plus a model used for the live connection probe.
    """

    provider: Provider
    api_key: SecretStr = Field(min_length=8, max_length=4096)
    set_active: bool = True
    base_url: str | None = Field(None, max_length=512)
    model: str | None = Field(None, min_length=1, max_length=200)

    @field_validator("api_key")
    @classmethod
    def valid_key_text(cls, value: SecretStr) -> SecretStr:
        """Reject unsupported credential text before transport or hint persistence."""
        validate_postgres_text(value.get_secret_value())
        return value

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value: str | None) -> str | None:
        """Normalize and validate the custom endpoint URL."""
        if value is None:
            return None
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def valid_model_text(cls, value: str | None) -> str | None:
        """Reject blank or NUL-bearing model identifiers."""
        if value is None:
            return None
        stripped = validate_postgres_text(value.strip())
        if not stripped:
            raise ValueError("Model must not be blank")
        return stripped

    @model_validator(mode="after")
    def custom_requirements(self) -> "ApiKeyCreateRequest":
        """The custom provider requires both an endpoint and a probe model."""
        if self.provider == "custom":
            missing = [
                name
                for name in ("base_url", "model")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(
                    f"{', '.join(missing)} is required for the custom provider"
                )
        elif self.base_url is not None:
            raise ValueError("base_url is only allowed for the custom provider")
        return self


class ConnectionTestRequest(RequestModel):
    """Probe a provider connection without storing anything.

    ``api_key``/``base_url`` fall back to the stored vault row for their
    provider when omitted, so users can re-test saved credentials; supplying
    them tests values the user is still typing before any write happens.
    """

    provider: Provider
    api_key: SecretStr | None = Field(None, min_length=8, max_length=4096)
    base_url: str | None = Field(None, max_length=512)
    model: str | None = Field(None, min_length=1, max_length=200)

    @field_validator("api_key")
    @classmethod
    def valid_key_text(cls, value: SecretStr | None) -> SecretStr | None:
        """Reject unsupported credential text before transport."""
        if value is None:
            return None
        validate_postgres_text(value.get_secret_value())
        return value

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value: str | None) -> str | None:
        """Normalize and validate the custom endpoint URL."""
        if value is None:
            return None
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def valid_model_text(cls, value: str | None) -> str | None:
        """Reject blank or NUL-bearing model identifiers."""
        if value is None:
            return None
        stripped = validate_postgres_text(value.strip())
        if not stripped:
            raise ValueError("Model must not be blank")
        return stripped

    @model_validator(mode="after")
    def custom_requirements(self) -> "ConnectionTestRequest":
        """A custom endpoint must carry a base URL when the key is supplied."""
        if self.provider == "custom" and self.api_key is not None:
            if self.base_url is None:
                raise ValueError(
                    "base_url is required to test the custom provider"
                )
        elif self.base_url is not None:
            raise ValueError("base_url is only allowed for the custom provider")
        return self
