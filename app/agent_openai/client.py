"""OpenAI client adapter.

Owns the official SDK call (``responses.create``), request options, and error
classification. The orchestrator depends only on the small duck-typed surface:

    client.create(**responses_create_kwargs) -> response   # response has .output

so a fake client can be injected in tests without any network access.

Errors from the SDK are normalized into :class:`OpenAIClientError` with a coarse
``category`` so the orchestrator can choose a guest-safe message and log a
sanitized technical reason. The API key is NEVER logged or echoed.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)


class OpenAIClientError(Exception):
    """Normalized client error. ``category`` is one of:
    auth | rate_limit | timeout | network | server | bad_request | unknown.
    """

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.message = message


class OpenAIResponsesClient:
    """Thin wrapper over ``openai.OpenAI().responses.create``.

    The real SDK is imported lazily so the rest of the app (and the whole test
    suite) does not require the ``openai`` package unless this client is built.
    """

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 2,
        base_url: Optional[str] = None,
    ) -> None:
        from openai import OpenAI  # lazy import

        kwargs: dict = {"api_key": api_key, "timeout": timeout, "max_retries": max_retries}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = OpenAI(**kwargs)

    def create(self, **kwargs: Any) -> Any:
        """Call responses.create, translating SDK errors to OpenAIClientError."""
        try:
            return self._client.responses.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 — normalized below
            raise _classify(exc) from exc


def _classify(exc: Exception) -> OpenAIClientError:
    """Map an SDK exception to a coarse, guest-safe category (no secrets)."""
    name = type(exc).__name__
    # Use class-name matching so we don't hard-depend on importing openai here.
    if name in ("AuthenticationError", "PermissionDeniedError"):
        return OpenAIClientError("auth", "OpenAI authentication failed.")
    if name == "RateLimitError":
        return OpenAIClientError("rate_limit", "OpenAI rate limit exceeded.")
    if name in ("APITimeoutError",):
        return OpenAIClientError("timeout", "OpenAI request timed out.")
    if name in ("APIConnectionError", "InternalServerError") or "Connection" in name:
        # InternalServerError is a 5xx; group with network as a transient retry.
        cat = "network" if "Connection" in name else "server"
        return OpenAIClientError(cat, f"OpenAI {cat} error.")
    if name in ("BadRequestError", "UnprocessableEntityError", "NotFoundError"):
        return OpenAIClientError("bad_request", "OpenAI rejected the request.")
    if name in ("APIStatusError", "APIError"):
        status = getattr(exc, "status_code", None)
        if status and 500 <= int(status) < 600:
            return OpenAIClientError("server", "OpenAI service error.")
        return OpenAIClientError("unknown", "OpenAI request failed.")
    return OpenAIClientError("unknown", "OpenAI request failed.")
