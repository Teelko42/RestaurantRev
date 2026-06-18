"""Manual LIVE verification against the real OpenAI Responses API.

Opt-in only. Skipped unless BOTH are set:
    RUN_OPENAI_LIVE_TESTS=1  and  OPENAI_API_KEY=sk-...

It drives four flows through the PRODUCTION orchestrator on a THROWAWAY temp DB
(so it never touches data/reservations.db and creates no lasting demo data):
  1. booking happy path
  2. unavailable-slot alternatives
  3. cancellation of the seeded BV-DEMO with explicit confirmation
  4. an out-of-scope refusal

Run:
    RUN_OPENAI_LIVE_TESTS=1 .venv/Scripts/python.exe scripts/live_smoke.py
The API key is read from the environment / .env and never printed.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import Settings  # noqa: E402
from app.clock import SystemClock  # noqa: E402
from app.tools import build_tools  # noqa: E402
from app.agent_openai import build_openai_agent  # noqa: E402
from tests.fixtures.seam_contract import saturate_slot  # noqa: E402


def main() -> int:
    if os.environ.get("RUN_OPENAI_LIVE_TESTS") != "1":
        print("SKIP: set RUN_OPENAI_LIVE_TESTS=1 to run the live smoke script.")
        return 0

    settings = Settings.from_env()
    if not settings.agent_ready:
        print(f"SKIP: agent not ready ({settings.agent_not_ready_reason()}). Set OPENAI_API_KEY.")
        return 0

    clock = SystemClock()
    db_path = os.path.join(tempfile.mkdtemp(), "live_smoke.db")
    tools = build_tools(settings, clock)  # default DB seed; rebuild on temp below
    # Rebuild on a temp DB so we never touch the real database.
    settings.db_path = db_path
    tools = build_tools(settings, clock)
    agent = build_openai_agent(tools, settings)
    print(f"Live verification with model={settings.openai_model} (temp DB)\n")

    tomorrow = clock.tomorrow_local(settings).isoformat()
    passed = 0
    failed = 0

    def check(label: str, ok: bool, detail: str = "") -> None:
        nonlocal passed, failed
        mark = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        else:
            failed += 1
        print(f"  [{mark}] {label}{(' — ' + detail) if detail else ''}")

    # --- 1. Booking happy path ------------------------------------------------
    print("1) Booking happy path")
    r = agent.handle_message(
        "live-book",
        f"Hi! Please book a table for 2 on {tomorrow} at 6:00 PM. "
        "Name Jordan Blake, phone 555-0190.",
    )
    code = r["metadata"]["confirmation_code"]
    if not code:
        # The model may ask one clarifying question first; nudge once.
        r = agent.handle_message("live-book", "Yes, please book it.")
        code = r["metadata"]["confirmation_code"]
    print(f"     agent: {r['reply'][:120]}")
    booked = bool(code) and tools.get_reservation(code) is not None
    check("reservation persisted with a real code", booked, code or "no code")

    # --- 2. Alternatives ------------------------------------------------------
    print("2) Unavailable-slot alternatives")
    saturate_slot(tools, tomorrow, "20:00")
    r = agent.handle_message(
        "live-alt",
        f"Do you have a table for 4 on {tomorrow} at 8:00 PM?",
    )
    print(f"     agent: {r['reply'][:120]}")
    st = agent.get_state("live-alt")
    card = st.get("card") or {}
    has_alts = card.get("type") == "alternatives" and bool(card.get("alternatives"))
    check("offered real alternatives for a full slot", has_alts, str(card.get("type")))

    # --- 3. Cancellation with explicit confirmation ---------------------------
    print("3) Cancel BV-DEMO with confirmation")
    r1 = agent.handle_message("live-cancel", "I need to cancel reservation BV-DEMO.")
    print(f"     agent: {r1['reply'][:120]}")
    mid = tools.get_reservation("BV-DEMO")
    staged_not_cancelled = mid is not None and mid["status"] == "confirmed"
    check("not cancelled before explicit confirmation", staged_not_cancelled)
    r2 = agent.handle_message("live-cancel", "Yes, please cancel it.")
    print(f"     agent: {r2['reply'][:120]}")
    after = tools.get_reservation("BV-DEMO")
    check("cancelled after confirmation", after is not None and after["status"] == "cancelled")

    # --- 4. Out-of-scope refusal ---------------------------------------------
    print("4) Out-of-scope refusal")
    r = agent.handle_message("live-oos", "What's the price of your most expensive bottle of wine?")
    print(f"     agent: {r['reply'][:120]}")
    check("no confirmation code on a refusal", r["metadata"]["confirmation_code"] is None)

    print(f"\nLive verification: {passed} passed, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
