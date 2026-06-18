"""Conductor-owned regression tests for issues found during integration review.

1. Phone digits must NOT leak into stored notes when a guest supplies the phone
   and an occasion in the same message ("555-7788, it's our anniversary").
2. The booking confirmation summary must restate the phone number (spec: name,
   phone, date, time, party, notes).

Both run on the real F01+F02 stack via the shared seam fixture.
"""
from __future__ import annotations

from app.agent import build_agent
from app.parsing import extract_notes
from tests.fixtures import seam_contract as seam


def test_extract_notes_strips_phone_and_codes():
    assert extract_notes("555-7788, it's our anniversary") == "it's our anniversary"
    assert extract_notes("(312) 555-0199 - window seat please").lower().endswith("window seat please")
    assert "555" not in extract_notes("call 5557788 birthday dinner")
    assert extract_notes("BV-A4F2 anniversary") == "anniversary"
    # a note with no phone/code is untouched (aside from trimming)
    assert extract_notes("  quiet table near the window  ") == "quiet table near the window"


def test_extract_notes_keeps_only_cue_clause_in_rich_message():
    """All-in-one booking message: only the occasion clause becomes the note —
    booking mechanics and contact details are not absorbed."""
    msg = ("Hi, I'd like a table for 2 this Saturday at 6:30pm, "
           "name Maria Gomez, phone 555-2468, it's our anniversary")
    notes = extract_notes(msg)
    assert "anniversary" in notes.lower()
    assert "table" not in notes.lower()
    assert "maria" not in notes.lower()
    assert "5552468" not in notes.replace("-", "").replace(" ", "")


def _drive_to_summary(agent, sid):
    agent.handle_message(sid, "I'd like to book a table")
    agent.handle_message(sid, "party of 2")
    agent.handle_message(sid, seam.DAY_AFTER)  # 2026-06-18, open
    agent.handle_message(sid, "6pm")
    agent.handle_message(sid, "name is Pat Kim")
    # phone + occasion in ONE message
    return agent.handle_message(sid, "555-7788, it's our anniversary")


def test_confirm_summary_includes_phone_and_clean_notes(tmp_path):
    _s, _c, tools = seam.build_stack(str(tmp_path / "fix.db"))
    agent = build_agent(tools)
    sid = "fix-1"
    summary = _drive_to_summary(agent, sid)["reply"]
    # Phone is restated in the summary
    assert "555-7788" in summary, summary
    assert "Phone" in summary, summary
    # The occasion is noted but the phone digits are NOT in the notes portion
    assert "anniversary" in summary.lower(), summary

    # Confirm and inspect the persisted record
    confirmed = agent.handle_message(sid, "yes")
    code = confirmed["metadata"].get("confirmation_code")
    assert code, confirmed
    rec = tools.get_reservation(code)
    assert rec["phone"] == "555-7788"
    assert "5557788" not in rec["notes"].replace("-", "").replace(" ", "")
    assert "anniversary" in rec["notes"].lower()
