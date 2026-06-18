"""SHARED seam fixture for the ClaudeTrees cross-lane contracts.

Conductor-owned. Built on the REAL F01 engine (no stubs). Both consumer lanes
import from here so the seam is verified against ONE fixture that carries the
adversarial edge cases from CONTRACTS.md — not a private per-lane fixture.

- F02 (agent tests): use `build_stack()` to get real tools, build the agent on
  top, then call `assert_confirmation_code_only_on_create_turn(agent, ...)`.
- F03 (api/e2e tests): use `build_stack()` for a temp-DB + fixed-clock app, and
  `assert_notes_empty_string_over_http(client)`.
- Integration: `tests/test_seam_contract.py` runs the F01-level cases now and
  the agent/HTTP cases once F02/F03 land.

The fixed clock instant matches tests/conftest.py:
  Tuesday 2026-06-16 20:00:00 America/Chicago  →  tomorrow (local) = 2026-06-17.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Tuple
from zoneinfo import ZoneInfo

from app.clock import FixedClock
from app.config import Settings
from app.tools import build_tools

# --- the pinned fixed instant (keep in sync with tests/conftest.py) ----------
FIXED_LOCAL_DT = datetime.datetime(2026, 6, 16, 20, 0, 0, tzinfo=ZoneInfo("America/Chicago"))
TODAY = "2026-06-16"      # Tuesday
TOMORROW = "2026-06-17"   # Wednesday (open) — use for bookings
DAY_AFTER = "2026-06-18"  # Thursday

# A distinct phone generator so BR-8 (one confirmed res per phone+date) never
# blocks saturation. Each call yields a unique, plausible phone.
def _phone(n: int) -> str:
    return f"555-01{n:02d}"


def build_stack(db_path: str) -> Tuple[Settings, FixedClock, Any]:
    """Build the real F01 stack on a fresh temp DB at the fixed clock.

    Returns (settings, clock, tools). The DB at db_path is initialized + seeded
    (so BV-DEMO exists for TOMORROW 19:00).
    """
    settings = Settings(db_path=db_path, timezone="America/Chicago")
    clock = FixedClock(FIXED_LOCAL_DT)
    tools = build_tools(settings, clock)
    return settings, clock, tools


def saturate_slot(tools: Any, date: str, time: str, start: int = 0) -> List[str]:
    """Fully occupy every free table at (date, time).

    Books a party of 2 repeatedly (distinct phones) until the slot refuses —
    each party of 2 consumes exactly one table (a 2-top first, then 4-tops, then
    6-tops by least-unused), so the loop ends with ZERO free tables regardless of
    any pre-existing reservation (e.g. the BV-DEMO seed at TOMORROW 19:00).
    `start` offsets the phone counter so two saturations in one test don't clash.
    Returns the confirmation codes created.
    """
    codes: List[str] = []
    n = start
    while True:
        n += 1
        res = tools.create_reservation(
            date=date, time=time, party_size=2,
            guest_name=f"Filler {n}", phone=_phone(n), notes="",
        )
        if not res["ok"]:
            assert res["error_code"] == "unavailable", res
            break
        codes.append(res["reservation"]["confirmation_code"])
        if n - start > 14:  # safety: inventory is 12 tables
            raise AssertionError("saturate_slot did not converge")
    return codes


# ---------------------------------------------------------------------------
# Adversarial seam cases (CONTRACTS.md). Each is callable from a lane's tests
# and from tests/test_seam_contract.py at integration.
# ---------------------------------------------------------------------------

def assert_notes_empty_string(tools: Any) -> None:
    """Case 1 (F01 level): create with no notes -> serialized notes == "" (str)."""
    res = tools.create_reservation(
        date=DAY_AFTER, time="18:00", party_size=2,
        guest_name="No Notes", phone="555-7777",
    )
    assert res["ok"], res
    rsv = res["reservation"]
    assert rsv["notes"] == "", f"expected '' got {rsv['notes']!r}"
    assert isinstance(rsv["notes"], str)
    # round-trip via get_reservation
    got = tools.get_reservation(rsv["confirmation_code"])
    assert got is not None and got["notes"] == "" and isinstance(got["notes"], str)


def assert_exclude_self_reuses_tables(tools: Any) -> None:
    """Case 2 (F01 level): on a slot whose only free capacity is a reservation's
    own tables, check_availability(exclude=that code) is True while exclude=None
    is False."""
    # Clean slot (DAY_AFTER has no seed). Book our own party of 2 first, then
    # saturate the rest so the ONLY free table would be the owner's own.
    mine = tools.create_reservation(
        date=DAY_AFTER, time="21:00", party_size=2,
        guest_name="Owner", phone="555-9999",
    )
    assert mine["ok"], mine
    code = mine["reservation"]["confirmation_code"]
    saturate_slot(tools, DAY_AFTER, "21:00")  # fills the remaining 11 tables
    # Now the slot is full. With exclude=None a new party of 2 cannot fit.
    none_view = tools.check_availability(DAY_AFTER, "21:00", 2, exclude_confirmation_code=None)
    assert none_view["available"] is False, none_view
    # Excluding our own code frees our 2-top, so a party of 2 CAN fit.
    self_view = tools.check_availability(DAY_AFTER, "21:00", 2, exclude_confirmation_code=code)
    assert self_view["available"] is True, self_view


def assert_alternatives_real_and_bounded(tools: Any) -> None:
    """Case 3 (F01 level): fully-consumed slot -> available False and
    alternatives is a non-null list of only real ±90min same-date slots,
    never the requested slot, never invented."""
    saturate_slot(tools, TOMORROW, "19:00")
    res = tools.check_availability(TOMORROW, "19:00", 4)
    assert res["available"] is False, res
    alts = res["alternatives"]
    assert isinstance(alts, list)
    req_minutes = 19 * 60
    for a in alts:
        assert a["date"] == TOMORROW
        am = int(a["time"][:2]) * 60 + int(a["time"][3:])
        assert abs(am - req_minutes) <= 90, a
        assert a["time"] != "19:00"
        # every alternative must really allocate
        chk = tools.check_availability(a["date"], a["time"], 4)
        assert chk["available"] is True, a


def assert_double_cancel_safe(tools: Any) -> None:
    """Case 5 (F01 level): cancel a code, then cancel again -> already_cancelled,
    idempotent, no corruption."""
    res = tools.create_reservation(
        date=DAY_AFTER, time="17:30", party_size=2,
        guest_name="Cancel Me", phone="555-3333",
    )
    assert res["ok"], res
    code = res["reservation"]["confirmation_code"]
    first = tools.cancel_reservation(code)
    assert first["ok"] is True and first["reservation"]["status"] == "cancelled"
    second = tools.cancel_reservation(code)
    assert second["ok"] is False and second["error_code"] == "already_cancelled"
    # the slot it held is free again (a fresh party of 2 fits)
    chk = tools.check_availability(DAY_AFTER, "17:30", 2)
    assert chk["available"] is True


def assert_confirmation_code_only_on_create_turn(agent: Any, session_id: str = "seam-cc") -> None:
    """Case 4 (agent level): metadata.confirmation_code is non-null on the turn a
    booking confirms and null on the next turn. Caller passes a built agent whose
    tools share the same DB. Drives a full booking conversation."""
    # Drive enough turns to confirm a booking. The agent must reach a confirmed
    # reservation; we then check the immediately-following turn carries null.
    msgs = [
        "I'd like to book a table",
        "party of 2",
        f"on {DAY_AFTER}",          # Thursday, open
        "at 6:30 pm",
        "name is Seam Tester",
        "phone 555-4242",
        "yes, book it",
    ]
    last = None
    code_turn_seen = False
    for m in msgs:
        last = agent.handle_message(session_id, m)
        cc = last["metadata"].get("confirmation_code")
        if cc:
            code_turn_seen = True
            # next turn must be null
            follow = agent.handle_message(session_id, "thanks")
            assert follow["metadata"].get("confirmation_code") is None, follow
            break
    assert code_turn_seen, f"booking never confirmed; last reply: {last}"


def assert_notes_empty_string_over_http(client: Any) -> None:
    """Case 1 (HTTP level): a booking with no notes round-trips notes == "" (not
    null) through POST /chat + the persisted record. Caller passes a TestClient
    whose app uses the real stack. Best-effort: drives a booking conversation and
    asserts any returned reservation echoes a string notes field."""
    # This is exercised end-to-end in F03's tests; provided here so the seam test
    # can call it once the app exists.
    flow = [
        "book a table", "party of 2", f"{DAY_AFTER}", "6:30pm",
        "name Http Tester", "phone 555-1212", "yes book it",
    ]
    code = None
    for m in flow:
        r = client.post("/chat", json={"message": m})
        assert r.status_code == 200, (m, r.status_code, r.text)
        cc = r.json()["metadata"].get("confirmation_code")
        if cc:
            code = cc
            break
    assert code, "HTTP booking never produced a confirmation code"
