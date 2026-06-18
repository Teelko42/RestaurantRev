"""FastAPI application factory for the Bella Vista Reservation Agent.

Usage:
    from app.main import create_app
    app = create_app()  # production: real stack
    app = create_app(settings=settings, agent=stub_agent)  # tests: DI
"""
from __future__ import annotations

import asyncio
import logging
import random
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Deque, Dict, Optional

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Security response headers (defense-in-depth)
# ---------------------------------------------------------------------------

# The SPA loads only same-origin /static/app.js + /static/styles.css and makes
# same-origin fetches to /chat and /reservations/*. No inline scripts, no inline
# style attributes, no third-party origins — so a strict CSP is safe here.
_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_SECURITY_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}


# ---------------------------------------------------------------------------
# In-process fixed-window per-IP rate limiter
# ---------------------------------------------------------------------------

class _RateLimiter:
    """Tiny, dependency-free fixed-window limiter keyed by (bucket, client IP).

    Single-process only (matches the default single-worker uvicorn run). For a
    multi-worker / multi-host deployment, front this with a shared store
    (e.g. Redis) or an edge/WAF rate limit instead.
    """

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = window_seconds
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, now: float) -> bool:
        cutoff = now - self._window
        with self._lock:
            dq = self._hits[key]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True

    def retry_after(self, key: str, now: float) -> int:
        with self._lock:
            dq = self._hits.get(key)
            if not dq:
                return 1
            return max(1, int(self._window - (now - dq[0])) + 1)


# ---------------------------------------------------------------------------
# Human-like response delay
# ---------------------------------------------------------------------------

def compute_response_delay(reply: str, settings, rng: Optional[random.Random] = None) -> float:
    """Seconds to wait before sending a reply, to feel like a person typing.

    Models a short "thinking" pause (base) plus per-character typing time, with
    random jitter, clamped to [min, max]. Longer replies take a little longer.
    Returns 0.0 when the delay is disabled. Pure and deterministic given `rng`.
    """
    if not getattr(settings, "response_delay_enabled", False):
        return 0.0
    r = rng if rng is not None else random
    length = len(reply or "")
    seconds = settings.response_delay_base + length * settings.response_delay_per_char
    jitter = getattr(settings, "response_delay_jitter", 0.0) or 0.0
    if jitter:
        seconds *= 1.0 + r.uniform(-jitter, jitter)
    return max(settings.response_delay_min, min(seconds, settings.response_delay_max))


# ---------------------------------------------------------------------------
# Request/response models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str

    @field_validator("message")
    @classmethod
    def message_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message must not be empty")
        return v


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def _agent_is_ready(agent) -> bool:
    """Readiness of the active agent.

    The production OpenAI agent exposes ``is_ready`` (False when no API key is
    configured). Injected test agents have no such attribute and are treated as
    ready, since a working agent was deliberately supplied.
    """
    r = getattr(agent, "is_ready", None)
    return r if isinstance(r, bool) else True


def create_app(settings=None, agent=None, openai_client=None) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        settings: Settings instance. Defaults to Settings.from_env().
        agent: Agent instance for dependency injection in tests. If None, the
               REAL production stack is built: the OpenAI orchestrator over the
               authoritative reservation tools.
        openai_client: Optional OpenAI client adapter injected into the
               production OpenAI agent (tests provide a fake client so no network
               call is made). Ignored when ``agent`` is supplied.

    Returns:
        Configured FastAPI instance.
    """
    # Resolve settings first (needed for lifespan and routes)
    if settings is None:
        from app.config import Settings
        settings = Settings.from_env()

    # Resolve or build the agent
    if agent is None:
        # Production path: the OpenAI model is the conversation orchestrator,
        # backed by the authoritative reservation tools. No rule-based fallback.
        from app.agent_openai import build_openai_agent
        from app.clock import SystemClock
        from app.tools import build_tools
        real_tools = build_tools(settings, SystemClock())
        real_agent = build_openai_agent(real_tools, settings, client=openai_client)
    else:
        # DI path: use the injected agent (tests only)
        real_agent = agent

    # Apply the human-like typing delay only on the live production stack.
    # Injected agents (tests) always respond immediately, keeping tests fast.
    delay_enabled = settings.response_delay_enabled and agent is None

    # -----------------------------------------------------------------------
    # Lifespan: initialize DB + seed on startup
    # -----------------------------------------------------------------------
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Only run DB init when using the real stack (no injected agent means
        # real stack; injected agent means tests handle their own DB)
        if agent is None:
            from app.db import connect, init_db, seed_if_empty
            from app.clock import SystemClock
            conn = connect(settings.db_path)
            try:
                init_db(conn)
                seed_if_empty(conn, SystemClock(), settings)
            finally:
                conn.close()
        yield
        # No cleanup needed (SQLite closes on process exit)

    app = FastAPI(title="Bella Vista Reservation Agent", lifespan=lifespan)

    # -----------------------------------------------------------------------
    # Rate limiting — production stack only (mirrors delay_enabled gating).
    # Injected agents (tests) skip it so the suite is unthrottled. Protects the
    # paid OpenAI call (/chat) and guards /reservations/{code} against
    # confirmation-code enumeration.
    # -----------------------------------------------------------------------
    rate_limit_active = agent is None and getattr(settings, "rate_limit_enabled", False)
    limiter = _RateLimiter() if rate_limit_active else None
    _RL_LIMITS = {
        "/chat": int(getattr(settings, "rate_limit_chat_per_min", 20)),
        "/reservations": int(getattr(settings, "rate_limit_lookup_per_min", 60)),
    }

    @app.middleware("http")
    async def security_and_rate_limit(request: Request, call_next):
        # --- per-IP rate limiting (only on guarded paths) ---
        if limiter is not None:
            path = request.url.path
            bucket = None
            if path == "/chat":
                bucket = "/chat"
            elif path.startswith("/reservations"):
                bucket = "/reservations"
            if bucket is not None:
                client = request.client.host if request.client else "unknown"
                key = f"{bucket}:{client}"
                now = time.monotonic()
                if not limiter.allow(key, _RL_LIMITS[bucket], now):
                    retry = limiter.retry_after(key, now)
                    logger.warning("rate limit exceeded bucket=%s client=%s", bucket, client)
                    resp = JSONResponse(
                        status_code=429,
                        content={"error": "Too many requests. Please slow down and try again shortly."},
                    )
                    resp.headers["Retry-After"] = str(retry)
                    for k, v in _SECURITY_HEADERS.items():
                        resp.headers.setdefault(k, v)
                    return resp

        response = await call_next(request)
        # --- security headers on every response ---
        for k, v in _SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    # -----------------------------------------------------------------------
    # Global exception handler — user-safe JSON, no stack traces or DB paths
    # -----------------------------------------------------------------------
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled exception on %s %s: %s", request.method, request.url.path, type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"error": "An unexpected error occurred. Please try again."},
        )

    # -----------------------------------------------------------------------
    # GET /health
    # -----------------------------------------------------------------------
    @app.get("/health")
    async def health() -> dict:
        """Report storage and agent readiness without revealing any secret."""
        agent_ready = _agent_is_ready(real_agent)
        provider = getattr(settings, "agent_provider", "openai")
        model = getattr(settings, "openai_model", None)
        reason = None
        if not agent_ready and hasattr(settings, "agent_not_ready_reason"):
            reason = settings.agent_not_ready_reason()
        # Storage is embedded SQLite, initialized at startup; report it healthy.
        return {
            "status": "ok" if agent_ready else "degraded",
            "database": "ok",
            "agent_provider": provider,
            "agent_ready": agent_ready,
            "model": model,
            "reason": reason,
        }

    # -----------------------------------------------------------------------
    # POST /chat
    # -----------------------------------------------------------------------
    @app.post("/chat")
    async def chat(body: ChatRequest, request: Request, response: Response) -> JSONResponse:
        # Validate message length against settings
        stripped = body.message.strip()
        if len(stripped) > settings.max_chat_msg_len:
            return JSONResponse(
                status_code=400,
                content={"error": f"Message too long (max {settings.max_chat_msg_len} characters)."},
            )

        # Refuse safely when the agent is not configured — never silently route to
        # a rule-based engine. The UI and /health still work; this is actionable.
        if not _agent_is_ready(real_agent):
            return JSONResponse(
                status_code=503,
                content={
                    "error": (
                        "The reservation assistant is not configured. Add OPENAI_API_KEY "
                        "to the server .env file and restart."
                    )
                },
            )

        # Read or mint session cookie
        session_id = request.cookies.get("bv_session")
        if not session_id:
            session_id = secrets.token_urlsafe(32)

        # Call the agent (no message rewriting — the agent's parser is the single
        # source of truth so behavior is identical via HTTP and direct calls).
        result = real_agent.handle_message(session_id, stripped)

        # Human-like pause: the frontend shows its typing indicator for the whole
        # in-flight period, so awaiting here makes the agent appear to "type".
        if delay_enabled:
            await asyncio.sleep(compute_response_delay(result["reply"], settings))

        # Structured, UI-safe state projection (real agents only). This is a
        # read-only view model the frontend uses to render the reservation
        # details pane and structured cards from authoritative state instead of
        # parsing prose. Stub agents in tests omit get_state -> state stays None.
        state = None
        get_state = getattr(real_agent, "get_state", None)
        if callable(get_state):
            try:
                state = get_state(session_id)
            except Exception:
                logger.warning("get_state failed; serving reply without state projection")
                state = None

        # Build response
        reply_body = {
            "reply": result["reply"],
            "session_id": session_id,
            "metadata": {
                "confirmation_code": result["metadata"].get("confirmation_code"),
                "state": state,
            },
        }

        json_response = JSONResponse(content=reply_body)

        # Set cookie: HttpOnly, SameSite=Lax; Secure only under HTTPS
        is_https = request.url.scheme == "https"
        json_response.set_cookie(
            key="bv_session",
            value=session_id,
            httponly=True,
            samesite="lax",
            secure=is_https,
        )

        return json_response

    # -----------------------------------------------------------------------
    # GET /reservations/{code} — read-only lookup for the reservation tracker
    # -----------------------------------------------------------------------
    @app.get("/reservations/{code}")
    async def get_reservation(code: str) -> JSONResponse:
        """Return a reservation (phone in full) by confirmation code.

        The code is the bearer reference — the same access model as the chat
        lookup. This is a pure read used by the client-side "My reservations"
        tracker to refresh status; it never mutates state. 404 if unknown.
        """
        lookup = getattr(real_agent, "lookup_reservation", None)
        if not callable(lookup) or not code or len(code) > 32:
            return JSONResponse(status_code=404, content={"error": "Reservation not found."})
        view = lookup(code)
        if view is None:
            return JSONResponse(status_code=404, content={"error": "Reservation not found."})
        return JSONResponse(content={"reservation": view})

    # -----------------------------------------------------------------------
    # Static files + SPA root
    # -----------------------------------------------------------------------
    import os
    static_dir = os.path.join(os.path.dirname(__file__), "static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(os.path.join(static_dir, "index.html"))

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    return app
