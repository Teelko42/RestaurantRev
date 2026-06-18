"""A fake OpenAI Responses client for tests — NO network, NO API key.

It mimics the small surface the orchestrator depends on: ``create(**kwargs)``
returns an object with ``.output`` (a list of Responses-style output items),
``.output_text``, ``.status``, and ``.id``.

Scripting model: construct with an ordered list of "responses". Each entry is the
list of output items returned by ONE ``create()`` call. A single ``handle_message``
turn may consume several ``create()`` calls (one per tool round), so script the
sequence across the whole conversation.

Helpers build the two item kinds the loop cares about:
  * ``fn_call(name, args)``      -> a function_call output item
  * ``final(reply, ...)``        -> a final message carrying strict structured JSON
  * ``final_raw(text)``          -> a final message with arbitrary (non-JSON) text
"""
from __future__ import annotations

import itertools
import json
from typing import Any, Callable, Dict, List, Optional

from app.agent_openai.client import OpenAIClientError

_CALL_IDS = itertools.count(1)


def _null_draft() -> Dict[str, Any]:
    return {
        "date": None, "time": None, "party_size": None,
        "guest_name": None, "phone": None, "notes": None, "confirmation_code": None,
    }


def fn_call(name: str, args: Dict[str, Any], call_id: Optional[str] = None) -> Dict[str, Any]:
    cid = call_id or f"call_{next(_CALL_IDS)}"
    return {
        "type": "function_call",
        "name": name,
        "arguments": json.dumps(args),
        "call_id": cid,
        "id": f"fc_{cid}",
        "status": "completed",
    }


def final(
    reply: str,
    intent: str = "unknown",
    phase: str = "idle",
    draft: Optional[Dict[str, Any]] = None,
    quick_replies: Optional[List[str]] = None,
) -> Dict[str, Any]:
    d = _null_draft()
    if draft:
        d.update(draft)
    payload = {
        "reply": reply,
        "intent": intent,
        "phase": phase,
        "draft": d,
        "quick_replies": quick_replies or [],
    }
    return _message(json.dumps(payload))


def final_raw(text: str) -> Dict[str, Any]:
    return _message(text)


def _message(text: str) -> Dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


class _FakeResponse:
    def __init__(self, items: List[Dict[str, Any]], status: str = "completed") -> None:
        self.output = items
        self.status = status
        self.id = "resp_fake"
        self.incomplete_details = None
        self.error = None

    @property
    def output_text(self) -> str:
        chunks = []
        for it in self.output:
            if it.get("type") == "message":
                for c in it.get("content", []):
                    if c.get("type") in ("output_text", "text"):
                        chunks.append(c.get("text", ""))
        return "".join(chunks)


class ScriptedOpenAIClient:
    """Returns pre-scripted responses, one per ``create`` call.

    ``responses`` is a list where each element is EITHER a list of output items
    (returned as one response) OR a single item (wrapped automatically).
    Optionally pass ``on_call`` to dynamically build items from the create kwargs.
    """

    def __init__(
        self,
        responses: Optional[List[Any]] = None,
        on_call: Optional[Callable[[Dict[str, Any]], List[Dict[str, Any]]]] = None,
        status: str = "completed",
    ) -> None:
        self._responses = list(responses or [])
        self._on_call = on_call
        self._status = status
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs: Any) -> _FakeResponse:
        self.calls.append(kwargs)
        if self._on_call is not None:
            items = self._on_call(kwargs)
        elif self._responses:
            items = self._responses.pop(0)
        else:
            # Safe default: a generic final message (avoids IndexError in loops).
            items = [final("Okay.")]
        if isinstance(items, dict):
            items = [items]
        return _FakeResponse(list(items), status=self._status)


class RaisingOpenAIClient:
    """Raises an OpenAIClientError, optionally after a fake delegate runs N calls.

    Used to simulate a transient OpenAI failure (optionally AFTER a committed
    mutation, by delegating the first calls to a scripted client).
    """

    def __init__(self, category: str = "timeout", delegate: Optional[ScriptedOpenAIClient] = None,
                 fail_on_call: int = 1) -> None:
        self._category = category
        self._delegate = delegate
        self._fail_on_call = fail_on_call
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if len(self.calls) >= self._fail_on_call:
            raise OpenAIClientError(self._category, f"simulated {self._category} error")
        if self._delegate is not None:
            return self._delegate.create(**kwargs)
        # Shouldn't reach here unless fail_on_call > 1 with no delegate.
        return _FakeResponse([final("Okay.")])
