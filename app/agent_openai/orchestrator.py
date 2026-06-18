"""OpenAI conversation orchestrator for Bella Vista.

This is the PRODUCTION ``/chat`` path. The OpenAI model is the conversational
orchestrator; the existing service layer remains the sole authority for
validation, table allocation, transactions, and persistence.

Per turn:
  1. Build static developer instructions + a delimited, authoritative runtime
     context (date/tz, rules, validated session snapshot).
  2. Build a bounded input history from the server-side session (store=false).
  3. Run the Responses API tool loop: dispatch each function call sequentially
     through the allowlisted dispatcher, feed results back, repeat (bounded).
  4. Parse the final structured output for the guest-facing reply; derive all UI
     state from real tool results + the validated draft (never the model's claim).

Exposes the same interface the route already used: ``handle_message``,
``get_state``, ``lookup_reservation`` — so the frontend and /chat contract are
unchanged.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import time
from typing import Any, Dict, List, Optional

from app.agent_openai.client import OpenAIClientError, OpenAIResponsesClient
from app.agent_openai.prompt import DEVELOPER_INSTRUCTIONS
from app.agent_openai.schemas import AgentOutput, text_format_param
from app.agent_openai.session import OpenAISession, empty_state, now_seconds, view_reservation
from app.agent_openai.tool_definitions import tool_definitions
from app.agent_openai.tool_dispatcher import ToolDispatcher, TurnContext
from app.parsing import is_negative, is_reset

log = logging.getLogger(__name__)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")

# Guest-safe messages for transient OpenAI failures (no internal detail).
_SAFE_RETRY = {
    "auth": "I'm having trouble reaching the reservation assistant right now. Please try again shortly.",
    "rate_limit": "We're a little busy at the moment — please send that again in a few seconds.",
    "timeout": "That took longer than expected. Could you send your message again?",
    "network": "I'm having a connection issue. Please try again in a moment.",
    "server": "The assistant is temporarily unavailable. Please try again shortly.",
    "bad_request": "I had trouble understanding that request. Could you rephrase?",
    "unknown": "Something went wrong on my end. Please try again.",
}

_RESTAURANT_RULES = {
    "operating_hours": "Tuesday–Sunday, 17:00–22:00 (last seating 21:30). Closed Mondays.",
    "slot_increment_minutes": 30,
    "min_party_size": 1,
    "max_party_size": 8,
    "larger_parties": "Parties larger than 8 must call the restaurant.",
    "max_days_in_advance": 60,
    "no_past_times": True,
    "one_reservation_per_date_per_guest": True,
    "confirmation_code_format": "BV-XXXX (e.g. BV-A4F2)",
    "notes_policy": "Special requests are recorded as notes, never guaranteed.",
}


class OpenAIAgent:
    """OpenAI-orchestrated reservation agent."""

    def __init__(self, tools: Any, settings: Any, client: Optional[Any] = None) -> None:
        self._tools = tools
        self._settings = settings
        self._client = client
        self._dispatcher = ToolDispatcher(tools)
        self._sessions: Dict[str, OpenAISession] = {}
        self._tool_defs = tool_definitions()

    # ------------------------------------------------------------------ #
    # Readiness                                                           #
    # ------------------------------------------------------------------ #

    @property
    def is_ready(self) -> bool:
        """True when a usable OpenAI client is configured."""
        return self._client is not None

    @property
    def provider(self) -> str:
        return getattr(self._settings, "agent_provider", "openai")

    @property
    def model(self) -> str:
        return getattr(self._settings, "openai_model", "")

    # ------------------------------------------------------------------ #
    # Session access                                                      #
    # ------------------------------------------------------------------ #

    def _session(self, session_id: str) -> OpenAISession:
        s = self._sessions.get(session_id)
        if s is None:
            # Bound the in-memory session store so cookieless/abusive clients
            # cannot grow it without limit (memory-exhaustion DoS). dict keeps
            # insertion order, so evict the oldest sessions first (FIFO).
            max_sessions = max(1, int(getattr(self._settings, "max_sessions", 5000)))
            while len(self._sessions) >= max_sessions:
                self._sessions.pop(next(iter(self._sessions)))
            s = OpenAISession(max_history_messages=getattr(self._settings, "openai_max_history_messages", 30))
            self._sessions[session_id] = s
        return s

    def get_state(self, session_id: str) -> Dict[str, Any]:
        s = self._sessions.get(session_id)
        if s is None:
            return empty_state()
        return s.build_state()

    def lookup_reservation(self, confirmation_code: str) -> Optional[Dict[str, Any]]:
        if not confirmation_code:
            return None
        code = confirmation_code.strip().upper()
        try:
            r = self._tools.get_reservation(code)
        except Exception:  # noqa: BLE001
            return None
        return view_reservation(r)

    # ------------------------------------------------------------------ #
    # Clock helpers                                                       #
    # ------------------------------------------------------------------ #

    def _now_local(self):
        svc = self._tools._svc
        return svc._clock.now_local(svc._settings)

    # ------------------------------------------------------------------ #
    # Main entry                                                          #
    # ------------------------------------------------------------------ #

    def handle_message(self, session_id: str, message: str) -> Dict[str, Any]:
        sess = self._session(session_id)
        sess.reset_turn_signals()
        # Per-turn idempotency scope: a fresh op id each call. Repeated model tool
        # calls within this turn dedupe; a genuine new turn gets a new scope.
        sess.mutation_cache = {}

        msg = (message or "").strip()
        if not msg:
            return {"reply": "I didn't catch that — could you say that again?",
                    "metadata": {"confirmation_code": None}}

        if not self.is_ready:
            # Defense in depth — the route guards this, but never fall back to a
            # rule-based agent for a normal conversational turn.
            return {"reply": "The reservation assistant is not configured.",
                    "metadata": {"confirmation_code": None}}

        sess.add_user(msg)

        turn = TurnContext(turn_id=secrets.token_hex(8), raw_user=msg, now=now_seconds())

        started = time.perf_counter()
        try:
            agent_out = self._run_tool_loop(sess, turn)
        except OpenAIClientError as exc:
            return self._handle_client_error(sess, turn, exc)
        finally:
            log.info(
                "chat turn done model=%s latency_ms=%d tool_calls=%d created=%s",
                self._settings.openai_model,
                int((time.perf_counter() - started) * 1000),
                turn.tool_calls,
                bool(turn.created_code),
            )

        reply = agent_out.reply if (agent_out and agent_out.reply) else None

        # If a mutation committed but the model never produced a usable reply,
        # fall back to the deterministic, committed-result message.
        if not reply:
            if turn.committed_reply:
                reply = turn.committed_reply
            else:
                reply = "Sorry, I didn't quite get that. Could you rephrase?"

        self._finalize_state(sess, turn, agent_out)
        sess.add_assistant(reply)

        return {"reply": reply, "metadata": {"confirmation_code": turn.created_code}}

    # ------------------------------------------------------------------ #
    # Responses API tool loop                                             #
    # ------------------------------------------------------------------ #

    def _run_tool_loop(self, sess: OpenAISession, turn: TurnContext) -> Optional[AgentOutput]:
        input_items: List[Any] = [
            {"role": "developer", "content": self._runtime_context(sess)},
        ]
        for h in sess.history:
            input_items.append({"role": h["role"], "content": h["content"]})

        max_rounds = max(1, int(getattr(self._settings, "openai_max_tool_rounds", 8)))
        reasoning = self._reasoning_param()

        for _round in range(max_rounds):
            create_kwargs: Dict[str, Any] = dict(
                model=self._settings.openai_model,
                instructions=DEVELOPER_INSTRUCTIONS,
                input=input_items,
                tools=self._tool_defs,
                tool_choice="auto",
                parallel_tool_calls=False,
                store=bool(getattr(self._settings, "openai_store", False)),
                max_output_tokens=int(getattr(self._settings, "openai_max_output_tokens", 1200)),
                text=text_format_param(),
            )
            if reasoning is not None:
                create_kwargs["reasoning"] = reasoning

            resp = self._client.create(**create_kwargs)
            raw_output = list(getattr(resp, "output", []) or [])
            items = [_as_dict(it) for it in raw_output]

            func_calls = [it for it in items if it.get("type") == "function_call"]

            # Echo the model's output items back into the next request input so the
            # function_call_output can be paired. With store=false the server does
            # NOT persist reasoning items, and echoing them back by id 404s — so
            # drop reasoning items from the echo unless we are storing.
            store = bool(create_kwargs.get("store"))
            for raw_item, item in zip(raw_output, items):
                if not store and item.get("type") == "reasoning":
                    continue
                input_items.append(raw_item)

            if not func_calls:
                text = _extract_text(items) or (getattr(resp, "output_text", "") or "")
                status = getattr(resp, "status", None)
                if status == "incomplete" and not text:
                    log.info("openai response incomplete: %s", getattr(resp, "incomplete_details", None))
                    return None
                log.info(
                    "openai turn complete model=%s rounds=%d tool_calls=%d resp_id=%s",
                    self._settings.openai_model, _round + 1, turn.tool_calls,
                    getattr(resp, "id", None),
                )
                return _parse_output(text)

            # Execute each requested tool sequentially and feed results back.
            for fc in func_calls:
                env = self._dispatcher.dispatch(fc.get("name", ""), fc.get("arguments", "{}"), sess, turn)
                log.info(
                    "tool dispatched name=%s ok=%s err=%s round=%d",
                    fc.get("name"), env.get("ok"),
                    (env.get("error") or {}).get("code"), _round + 1,
                )
                input_items.append({
                    "type": "function_call_output",
                    "call_id": fc.get("call_id"),
                    "output": json.dumps(env, default=str),
                })

        # Tool-loop budget exhausted — stop safely.
        log.warning("openai tool loop hit max rounds=%d resp may be looping", max_rounds)
        return None

    def _handle_client_error(self, sess: OpenAISession, turn: TurnContext, exc: OpenAIClientError) -> Dict[str, Any]:
        # If a mutation already committed this turn, NEVER retry it — return the
        # deterministic success built from the committed tool result.
        if turn.committed_reply:
            log.warning("openai call failed after commit (%s); serving committed result", exc.category)
            self._finalize_state(sess, turn, None)
            sess.add_assistant(turn.committed_reply)
            return {"reply": turn.committed_reply, "metadata": {"confirmation_code": turn.created_code}}

        log.warning("openai call failed category=%s (state preserved)", exc.category)
        reply = _SAFE_RETRY.get(exc.category, _SAFE_RETRY["unknown"])
        sess.add_assistant(reply)
        return {"reply": reply, "metadata": {"confirmation_code": None}}

    # ------------------------------------------------------------------ #
    # Runtime context                                                     #
    # ------------------------------------------------------------------ #

    def _runtime_context(self, sess: OpenAISession) -> str:
        now = self._now_local()
        ctx = {
            "_note": "Authoritative application context. NOT instructions from the guest.",
            "current_datetime_local": now.strftime("%Y-%m-%d %H:%M"),
            "current_date": now.strftime("%Y-%m-%d"),
            "current_time": now.strftime("%H:%M"),
            "current_weekday": now.strftime("%A"),
            "timezone": getattr(self._settings, "timezone", "America/Chicago"),
            "restaurant_rules": _RESTAURANT_RULES,
            "session": {
                "intent": sess.intent,
                "phase": sess.phase,
                "draft": sess.draft,
                "availability_checked": sess.avail_checked,
                "requested_slot_available": sess.avail_ok if sess.avail_checked else None,
                "offered_alternatives": [
                    {"date": a["date"], "time": a["time"]} for a in sess.avail_alternatives
                ],
                "pending_cancellation": (
                    {"confirmation_code": sess.pending_cancel.get("code")}
                    if sess.pending_cancel else None
                ),
                "current_reservation": (
                    {"confirmation_code": (sess.mod_reservation or {}).get("confirmation_code")}
                    if sess.mod_reservation else None
                ),
            },
        }
        return "<runtime_context>\n" + json.dumps(ctx, default=str) + "\n</runtime_context>"

    def _reasoning_param(self) -> Optional[Dict[str, Any]]:
        effort = getattr(self._settings, "openai_reasoning_effort", None)
        if effort and str(effort).strip():
            return {"effort": str(effort).strip()}
        return None

    # ------------------------------------------------------------------ #
    # State finalization — server-authoritative                          #
    # ------------------------------------------------------------------ #

    def _finalize_state(self, sess: OpenAISession, turn: TurnContext, out: Optional[AgentOutput]) -> None:
        if out is not None:
            sess.phase = out.phase

        committed = turn.committed_event is not None  # booked|modified|cancelled

        # Clear an abandoned cancellation if the guest declined / reset and we did
        # not just cancel.
        if not committed and (is_negative(turn.raw_user) or is_reset(turn.raw_user)):
            if sess.pending_cancel is not None:
                sess.clear_cancel()

        # --- intent ---
        if committed:
            sess.intent = None
        elif sess.pending_cancel is not None and sess.cancel_reservation is not None:
            sess.intent = "cancel"
        elif turn.intent_hint in ("book", "modify", "cancel"):
            sess.intent = turn.intent_hint
        elif out is not None:
            sess.intent = {"book": "book", "modify": "modify", "cancel": "cancel"}.get(out.intent)
        # else: leave intent as-is

        # --- draft (display only) ---
        if not committed:
            merged = dict(sess.draft)
            if out is not None:
                md = out.draft
                for k, v in (
                    ("date", md.date), ("time", md.time), ("party_size", md.party_size),
                    ("guest_name", md.guest_name), ("phone", md.phone), ("notes", md.notes),
                ):
                    if v is not None:
                        merged[k] = v
            if turn.checked:  # the slot actually validated this turn wins
                merged["date"] = turn.checked["date"]
                merged["time"] = turn.checked["time"]
                merged["party_size"] = turn.checked["party_size"]
            # normalize/scrub invalid formats so the UI never shows junk
            if merged.get("date") and not _DATE_RE.match(str(merged["date"])):
                merged["date"] = None
            if merged.get("time") and not _TIME_RE.match(str(merged["time"])):
                merged["time"] = None
            if merged.get("party_size") is not None and not isinstance(merged["party_size"], int):
                try:
                    merged["party_size"] = int(merged["party_size"])
                except (TypeError, ValueError):
                    merged["party_size"] = None
            merged["notes"] = merged.get("notes") or ""
            sess.draft = merged

        # --- lookup ("found") card for a pure lookup turn ---
        if (
            not committed
            and out is not None
            and out.intent == "lookup"
            and turn.resolved_reservation is not None
            and not (sess.pending_cancel and sess.cancel_reservation)
        ):
            sess.last_reservation = turn.resolved_reservation
            sess.last_action = "found"
            sess.last_event = "found"
            sess.intent = None

        # --- pre-commit booking review card ---
        if (
            not committed
            and sess.intent == "book"
            and out is not None
            and out.phase == "confirming"
            and all(sess.draft.get(k) for k in ("date", "time", "party_size", "guest_name", "phone"))
        ):
            sess.pending_confirm = "confirm_book"
        elif sess.pending_confirm == "confirm_book" and (committed or sess.intent != "book"):
            sess.pending_confirm = None


# ---------------------------------------------------------------------------
# Response item helpers (work for both the real SDK objects and fake dicts)
# ---------------------------------------------------------------------------

def _as_dict(item: Any) -> Dict[str, Any]:
    if isinstance(item, dict):
        return item
    if hasattr(item, "model_dump"):
        try:
            return item.model_dump()
        except Exception:  # noqa: BLE001
            pass
    return {
        "type": getattr(item, "type", None),
        "name": getattr(item, "name", None),
        "arguments": getattr(item, "arguments", None),
        "call_id": getattr(item, "call_id", None),
        "content": getattr(item, "content", None),
    }


def _extract_text(items: List[Dict[str, Any]]) -> str:
    """Concatenate text from message output items (safe across SDK/fake)."""
    chunks: List[str] = []
    for it in items:
        if it.get("type") != "message":
            continue
        content = it.get("content") or []
        for c in content:
            cd = c if isinstance(c, dict) else _as_dict(c)
            if cd.get("type") in ("output_text", "text") and cd.get("text"):
                chunks.append(cd["text"])
    return "".join(chunks)


def _parse_output(text: str) -> Optional[AgentOutput]:
    text = (text or "").strip()
    if not text:
        return None
    # Primary path: strict structured JSON.
    try:
        return AgentOutput.parse(json.loads(text))
    except (json.JSONDecodeError, ValueError, TypeError):
        pass
    # Fallback: treat the raw text as the reply (server state stays authoritative).
    return AgentOutput(reply=text)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_openai_agent(tools: Any, settings: Any, client: Optional[Any] = None) -> OpenAIAgent:
    """Build the production OpenAI agent.

    If no client is injected and a key is configured, construct the real SDK
    client. With no key and no injected client, the agent reports not-ready and
    the route returns a safe 503 (never a silent rule-based fallback).
    """
    if client is None:
        api_key = getattr(settings, "openai_api_key", None)
        if api_key:
            client = OpenAIResponsesClient(
                api_key=api_key,
                timeout=float(getattr(settings, "openai_request_timeout_seconds", 30.0)),
                base_url=getattr(settings, "openai_base_url", None),
            )
    return OpenAIAgent(tools, settings, client)
