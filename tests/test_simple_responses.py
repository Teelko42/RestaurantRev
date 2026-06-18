"""Tests for accepting basic/simple/terse guest responses.

Two layers:
1. Pure parser recognizers (context-free phrases + the context-aware bare
   recognizers used by the agent).
2. End-to-end agent conversations answered entirely with one-word replies.
"""
from __future__ import annotations

import datetime

import pytest

from app import parsing as p
from app.agent import build_agent
from tests.fixtures import seam_contract as seam

TODAY = datetime.date(2026, 6, 18)  # Thursday (independent of agent fixed clock)


# ---------------------------------------------------------------------------
# Parser-level
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("seven thirty", "19:30"),
    ("half past seven", "19:30"),
    ("quarter past 7", "19:15"),
    ("quarter to eight", "19:45"),
    ("7 o'clock", "19:00"),
    ("seven o'clock", "19:00"),
    ("seven pm", "19:00"),
    ("seven am", "07:00"),
])
def test_parse_time_word_phrases(text, expected):
    assert p.parse_time(text) == expected


def test_parse_time_still_ignores_bare_number_word():
    # A lone number/number-word stays ambiguous in the context-free parser.
    assert p.parse_time("seven") is None
    assert p.parse_time("7") is None


@pytest.mark.parametrize("text,expected", [
    ("7", "19:00"), ("6", "18:00"), ("seven", "19:00"), ("eight", "20:00"),
    ("7ish", "19:00"), ("around 7", "19:00"), ("sevenish", "19:00"),
    ("at 7", "19:00"), ("7:30", "07:30"), ("7pm", "19:00"),
])
def test_parse_bare_hour(text, expected):
    assert p.parse_bare_hour(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("2", 2), ("two", 2), ("just 4", 4), ("4 people", 4),
    ("there will be 6 of us", 6), ("party of 8", 8),
])
def test_parse_bare_count(text, expected):
    assert p.parse_bare_count(text) == expected


@pytest.mark.parametrize("text", ["7pm", "john", "tomorrow", "5551234567"])
def test_parse_bare_count_rejects_non_counts(text):
    assert p.parse_bare_count(text) is None


@pytest.mark.parametrize("text,expected", [
    ("a couple", 2), ("couple", 2), ("the two of us", 2),
    ("just the two of us", 2), ("us three", 3), ("myself", 1),
    ("me", 1), ("just me", 1), ("4 of us", 4),
])
def test_party_synonyms(text, expected):
    assert p.parse_party_size(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("John", "John"), ("john", "John"), ("Pat Lee", "Pat Lee"),
    ("o'brien", "O'Brien"), ("anne-marie", "Anne-Marie"), ("asdf", "Asdf"),
])
def test_parse_bare_name_accepts(text, expected):
    assert p.parse_bare_name(text) == expected


@pytest.mark.parametrize("text", ["dinner", "yes", "no", "7", "tomorrow", "table", "ok"])
def test_parse_bare_name_rejects_non_names(text):
    assert p.parse_bare_name(text) is None


@pytest.mark.parametrize("text,expected", [
    ("tonight", "2026-06-18"), ("tmrw", "2026-06-19"), ("2morrow", "2026-06-19"),
])
def test_date_shorthands(text, expected):
    assert p.parse_date(text, TODAY) == expected


@pytest.mark.parametrize("text", ["y", "ya", "yah", "k", "kk", "go", "yes!", "sure.", "yep"])
def test_short_affirmatives(text):
    assert p.is_affirmative(text)


@pytest.mark.parametrize("text", ["n", "nah", "naw", "no", "nope", "keep it"])
def test_short_negatives(text):
    assert p.is_negative(text)


def test_alternative_earlier_later():
    alts = [{"date": "2026-06-20", "time": "18:30"}, {"date": "2026-06-20", "time": "20:30"}]
    assert p.parse_alternative_selection("earlier", alts) == 0
    assert p.parse_alternative_selection("the later one", alts) == 1
    assert p.parse_alternative_selection("the early one", alts) == 0


# ---------------------------------------------------------------------------
# Agent end-to-end: a booking answered entirely with terse one-word replies
# ---------------------------------------------------------------------------

@pytest.fixture()
def agent(tmp_path):
    _s, _c, tools = seam.build_stack(str(tmp_path / "simple.db"))
    return build_agent(tools)


def test_fully_terse_booking_completes(agent):
    sid = "terse-1"
    agent.handle_message(sid, "book a table")
    agent.handle_message(sid, "2")            # bare party size
    agent.handle_message(sid, "thursday")     # date -> 2026-06-18 (open)
    agent.handle_message(sid, "7")            # bare hour -> 19:00
    agent.handle_message(sid, "john")         # bare lowercase name
    agent.handle_message(sid, "5551234567")   # phone
    final = agent.handle_message(sid, "y")    # short confirm
    code = final["metadata"]["confirmation_code"]
    assert code and code.startswith("BV-"), final["reply"]


def test_bare_number_disambiguated_by_step(agent):
    """'7' means party at the how-many step and a time at the what-time step."""
    sid = "terse-2"
    agent.handle_message(sid, "I'd like to book")
    agent.handle_message(sid, "7")            # party = 7
    r_date = agent.handle_message(sid, "saturday")
    # Now it should be asking for the time, not re-asking party.
    r_time = agent.handle_message(sid, "8")   # time = 20:00
    # Next it should ask for the name (slot 20:00 for 7 is available on a fresh DB)
    assert "name" in r_time["reply"].lower(), r_time["reply"]


def test_time_at_party_step_does_not_become_party(agent):
    sid = "terse-3"
    agent.handle_message(sid, "book a table")
    r = agent.handle_message(sid, "7pm")  # a time given at the 'how many?' step
    # party is still unknown -> agent asks how many again; time was captured though
    assert "how many" in r["reply"].lower(), r["reply"]


def test_party_over_8_redirects_to_call(agent):
    sid = "terse-4"
    agent.handle_message(sid, "book a table")
    r = agent.handle_message(sid, "12")
    assert "call the restaurant" in r["reply"].lower()
    # and it recovers: a workable size continues the flow
    r2 = agent.handle_message(sid, "4")
    assert "date" in r2["reply"].lower()


def test_couple_is_two(agent):
    sid = "terse-5"
    agent.handle_message(sid, "I want a table")
    r = agent.handle_message(sid, "a couple")  # -> party 2
    assert "date" in r["reply"].lower() or "when" in r["reply"].lower()
