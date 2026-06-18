"""Application configuration — injectable, env-driven.

The running conversation agent uses OpenAI (the Responses API). OpenAI settings
are loaded here from the environment / a local ``.env`` file. The API key is read
server-side only and is deliberately excluded from this object's ``repr`` so it can
never leak into logs, tracebacks, or serialized settings.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

# Load a local .env once, without overriding values already in the environment.
# python-dotenv is a declared dependency; degrade gracefully if it is absent.
_ENV_LOADED = False


def _load_dotenv_once() -> None:
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    try:
        from dotenv import load_dotenv  # type: ignore
    except Exception:  # noqa: BLE001 — optional at runtime
        return
    load_dotenv(override=False)


@dataclass
class Settings:
    db_path: str = "data/reservations.db"
    timezone: str = "America/Chicago"
    host: str = "127.0.0.1"
    port: int = 8000
    open_time: str = "17:00"
    close_time: str = "22:00"
    slot_minutes: int = 30
    max_party: int = 8
    max_days_ahead: int = 60
    # Field length limits
    max_name_len: int = 80
    max_phone_len: int = 32
    max_notes_len: int = 500
    max_chat_msg_len: int = 2000

    # Human-like "typing" delay before the agent's reply is sent (seconds).
    response_delay_enabled: bool = True
    response_delay_base: float = 0.4
    response_delay_per_char: float = 0.012
    response_delay_min: float = 0.5
    response_delay_max: float = 1.8
    response_delay_jitter: float = 0.2

    # --- Abuse / resource limits (production hardening) -------------------
    # Per-client-IP rate limits (fixed 60s window). Protect the paid OpenAI
    # call on /chat and guard /reservations/{code} against confirmation-code
    # enumeration. Applied only on the live stack (see main.create_app).
    rate_limit_enabled: bool = True
    rate_limit_chat_per_min: int = 20
    rate_limit_lookup_per_min: int = 60
    # Cap on retained in-memory conversation sessions (prevents unbounded
    # growth from cookieless/abusive clients). Oldest are evicted first.
    max_sessions: int = 5000

    # --- OpenAI agent configuration ---------------------------------------
    agent_provider: str = "openai"
    # repr=False so the secret never appears in logs / tracebacks / serialized form.
    openai_api_key: Optional[str] = field(default=None, repr=False)
    openai_model: str = "gpt-5.4-mini"
    openai_reasoning_effort: Optional[str] = "low"  # blank/None -> omit the field
    openai_request_timeout_seconds: float = 30.0
    openai_max_tool_rounds: int = 8
    openai_max_output_tokens: int = 1200
    openai_max_history_messages: int = 30
    openai_store: bool = False
    openai_base_url: Optional[str] = None

    def tzinfo(self) -> ZoneInfo:
        """Return a ZoneInfo for the restaurant timezone."""
        return ZoneInfo(self.timezone)

    # ------------------------------------------------------------------ #
    # Readiness / introspection                                           #
    # ------------------------------------------------------------------ #

    @property
    def agent_ready(self) -> bool:
        """True when the OpenAI agent has everything it needs to run."""
        return self.agent_provider == "openai" and bool(self.openai_api_key)

    def agent_not_ready_reason(self) -> Optional[str]:
        """A short, secret-free reason the agent is not ready, or None."""
        if self.agent_provider != "openai":
            return "unsupported_provider"
        if not self.openai_api_key:
            return "missing_api_key"
        return None

    def safe_dict(self) -> Dict[str, Any]:
        """Settings safe to log/serialize — the API key is reduced to a boolean."""
        return {
            "agent_provider": self.agent_provider,
            "openai_model": self.openai_model,
            "openai_api_key_set": bool(self.openai_api_key),
            "openai_reasoning_effort": self.openai_reasoning_effort or None,
            "openai_request_timeout_seconds": self.openai_request_timeout_seconds,
            "openai_max_tool_rounds": self.openai_max_tool_rounds,
            "openai_max_output_tokens": self.openai_max_output_tokens,
            "openai_max_history_messages": self.openai_max_history_messages,
            "openai_store": self.openai_store,
            "timezone": self.timezone,
            "db_path": self.db_path,
        }

    def validate(self) -> None:
        """Validate numeric/string settings, raising ValueError with guidance.

        A missing API key is NOT an error here — the app starts in a degraded
        state so the UI and health endpoint still load.
        """
        if not self.openai_model or not str(self.openai_model).strip():
            raise ValueError("OPENAI_MODEL must be a non-empty model id.")
        if self.openai_request_timeout_seconds <= 0:
            raise ValueError("OPENAI_REQUEST_TIMEOUT_SECONDS must be > 0.")
        if self.openai_max_tool_rounds < 1:
            raise ValueError("OPENAI_MAX_TOOL_ROUNDS must be >= 1.")
        if self.openai_max_output_tokens < 1:
            raise ValueError("OPENAI_MAX_OUTPUT_TOKENS must be >= 1.")
        if self.openai_max_history_messages < 1:
            raise ValueError("OPENAI_MAX_HISTORY_MESSAGES must be >= 1.")
        if self.rate_limit_chat_per_min < 1:
            raise ValueError("BV_RATE_LIMIT_CHAT_PER_MIN must be >= 1.")
        if self.rate_limit_lookup_per_min < 1:
            raise ValueError("BV_RATE_LIMIT_LOOKUP_PER_MIN must be >= 1.")
        if self.max_sessions < 1:
            raise ValueError("BV_MAX_SESSIONS must be >= 1.")

    @classmethod
    def from_env(cls) -> "Settings":
        """Build Settings from environment variables (and a local .env), with
        validated numeric fields and safe defaults."""
        _load_dotenv_once()

        try:
            timeout = float(os.environ.get("OPENAI_REQUEST_TIMEOUT_SECONDS", "30"))
            max_rounds = int(os.environ.get("OPENAI_MAX_TOOL_ROUNDS", "8"))
            max_tokens = int(os.environ.get("OPENAI_MAX_OUTPUT_TOKENS", "1200"))
            max_history = int(os.environ.get("OPENAI_MAX_HISTORY_MESSAGES", "30"))
        except ValueError as exc:
            raise ValueError(f"Invalid numeric OpenAI setting in environment: {exc}") from exc

        reasoning = os.environ.get("OPENAI_REASONING_EFFORT", "low").strip() or None

        try:
            rl_chat = int(os.environ.get("BV_RATE_LIMIT_CHAT_PER_MIN", "20"))
            rl_lookup = int(os.environ.get("BV_RATE_LIMIT_LOOKUP_PER_MIN", "60"))
            max_sessions = int(os.environ.get("BV_MAX_SESSIONS", "5000"))
        except ValueError as exc:
            raise ValueError(f"Invalid numeric rate-limit/session setting in environment: {exc}") from exc

        settings = cls(
            db_path=os.environ.get("BV_DB_PATH", "data/reservations.db"),
            timezone=os.environ.get("RESTAURANT_TIMEZONE", "America/Chicago"),
            host=os.environ.get("BV_HOST", "127.0.0.1"),
            port=int(os.environ.get("BV_PORT", "8000")),
            response_delay_enabled=_env_bool("BV_RESPONSE_DELAY", True),
            response_delay_base=float(os.environ.get("BV_RESPONSE_DELAY_BASE", "0.4")),
            response_delay_per_char=float(os.environ.get("BV_RESPONSE_DELAY_PER_CHAR", "0.012")),
            response_delay_max=float(os.environ.get("BV_RESPONSE_DELAY_MAX", "1.8")),
            rate_limit_enabled=_env_bool("BV_RATE_LIMIT", True),
            rate_limit_chat_per_min=rl_chat,
            rate_limit_lookup_per_min=rl_lookup,
            max_sessions=max_sessions,
            agent_provider=os.environ.get("AGENT_PROVIDER", "openai").strip() or "openai",
            openai_api_key=(os.environ.get("OPENAI_API_KEY", "").strip() or None),
            openai_model=os.environ.get("OPENAI_MODEL", "gpt-5.4-mini").strip() or "gpt-5.4-mini",
            openai_reasoning_effort=reasoning,
            openai_request_timeout_seconds=timeout,
            openai_max_tool_rounds=max_rounds,
            openai_max_output_tokens=max_tokens,
            openai_max_history_messages=max_history,
            openai_store=_env_bool("OPENAI_STORE", False),
            openai_base_url=(os.environ.get("OPENAI_BASE_URL", "").strip() or None),
        )
        settings.validate()
        return settings


def _env_bool(name: str, default: bool) -> bool:
    """Parse a boolean environment variable (1/true/yes/on -> True)."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def default_settings() -> Settings:
    """Return a Settings instance built from environment variables."""
    return Settings.from_env()
