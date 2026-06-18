"""Hand-written entity extractors for the Bella Vista conversation agent.

All extractors are pure functions: they take text (and optionally a reference
date) and return typed results. They NEVER call datetime.now(); callers inject
the restaurant-local today date.

Design decisions documented per PLAN.md:
- Bare weekday name  (e.g. "Friday") = the nearest upcoming occurrence of that
  weekday, which may be today if today IS that weekday.
- "next Friday" = the Friday of the following calendar week, i.e. 7 days after
  the bare-Friday date when today is not Friday, or 7 days when today IS Friday.
  (Effectively: bare weekday + 7 days always for "next".)
- Bare hour 1-9 (without am/pm) in a dinner-booking context is assumed PM
  (add 12 hours). Hour 0 and 10-12 are not adjusted. This mirrors the restaurant
  operating window (17:00-22:00); a guest saying "7" almost certainly means 19:00.
"""
from __future__ import annotations

import datetime
import re
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# Date parsing
# ---------------------------------------------------------------------------

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}


_NUM_WORD_HOUR = {w: n for w, n in _NUMBER_WORDS.items() if 1 <= n <= 12}
_HOUR_ALT = r"(\d{1,2}|" + "|".join(_NUM_WORD_HOUR) + r")"


def _word_or_int(s: str) -> Optional[int]:
    """Digit string or number-word -> int (None if neither)."""
    if s.isdigit():
        return int(s)
    return _NUMBER_WORDS.get(s)


def _dinner_hour(h: int) -> int:
    """Apply the dinner PM heuristic: bare hours 1-9 mean PM (add 12)."""
    return h + 12 if 1 <= h <= 9 else h


def _nearest_weekday(today: datetime.date, target_wd: int) -> datetime.date:
    """Return the nearest upcoming occurrence of target_wd (Mon=0..Sun=6).
    If today IS that weekday, return today.
    """
    delta = (target_wd - today.weekday()) % 7
    return today + datetime.timedelta(days=delta)


def parse_date(text: str, today: datetime.date) -> Optional[str]:
    """Extract a date from text. Returns ISO 'YYYY-MM-DD' or None.

    today: restaurant-local date injected by caller (never call now() here).

    Supported patterns:
    - "today" -> today
    - "tomorrow" -> today + 1
    - Bare weekday name -> nearest upcoming (may be today)
    - "next <weekday>" -> bare weekday + 7 days
    - "this <weekday>" -> same as bare weekday (nearest upcoming)
    - "YYYY-MM-DD" explicit ISO
    - "MM/DD" or "M/D"
    - "Month DD" or "DD Month" (e.g. "June 21", "21 June")
    """
    lower = text.lower()

    # "today" / "tonight" (tonight still means today's date)
    if re.search(r'\b(today|tonight|tonite)\b', lower):
        return today.isoformat()

    # "tomorrow" (+ common shorthands)
    if re.search(r'\b(tomorrow|tmrw|tmrrw|tmw|tomorow|tomoro|2morrow)\b', lower):
        return (today + datetime.timedelta(days=1)).isoformat()

    # "next <weekday>"
    next_wd = re.search(r'\bnext\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b', lower)
    if next_wd:
        wd = _WEEKDAYS[next_wd.group(1)]
        bare = _nearest_weekday(today, wd)
        # "next" always means the following week, so add 7 days
        return (bare + datetime.timedelta(days=7)).isoformat()

    # "this <weekday>" — treat same as bare weekday (nearest upcoming)
    this_wd = re.search(r'\bthis\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b', lower)
    if this_wd:
        wd = _WEEKDAYS[this_wd.group(1)]
        return _nearest_weekday(today, wd).isoformat()

    # Bare weekday name (must come after "next/this" checks)
    bare_wd = re.search(r'\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b', lower)
    if bare_wd:
        wd = _WEEKDAYS[bare_wd.group(1)]
        return _nearest_weekday(today, wd).isoformat()

    # Explicit ISO "YYYY-MM-DD"
    iso_match = re.search(r'\b(\d{4})-(\d{2})-(\d{2})\b', text)
    if iso_match:
        try:
            y, m, d = int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3))
            return datetime.date(y, m, d).isoformat()
        except ValueError:
            pass

    # "MM/DD" or "M/D"
    mdy_match = re.search(r'\b(\d{1,2})/(\d{1,2})\b', text)
    if mdy_match:
        try:
            month, day = int(mdy_match.group(1)), int(mdy_match.group(2))
            year = today.year
            candidate = datetime.date(year, month, day)
            # If the date already passed this year, roll to next year
            if candidate < today:
                candidate = datetime.date(year + 1, month, day)
            return candidate.isoformat()
        except ValueError:
            pass

    # "Month DD" e.g. "June 21"
    month_day = re.search(
        r'\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\s+(\d{1,2})\b',
        lower
    )
    if month_day:
        try:
            month = _MONTHS[month_day.group(1)]
            day = int(month_day.group(2))
            year = today.year
            candidate = datetime.date(year, month, day)
            if candidate < today:
                candidate = datetime.date(year + 1, month, day)
            return candidate.isoformat()
        except ValueError:
            pass

    # "DD Month" e.g. "21 June"
    day_month = re.search(
        r'\b(\d{1,2})\s+(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\b',
        lower
    )
    if day_month:
        try:
            day = int(day_month.group(1))
            month = _MONTHS[day_month.group(2)]
            year = today.year
            candidate = datetime.date(year, month, day)
            if candidate < today:
                candidate = datetime.date(year + 1, month, day)
            return candidate.isoformat()
        except ValueError:
            pass

    return None


# ---------------------------------------------------------------------------
# Time parsing
# ---------------------------------------------------------------------------

def parse_time(text: str) -> Optional[str]:
    """Extract a time from text. Returns 'HH:MM' 24h or None.

    Heuristic: bare hour 1-9 (no am/pm) is assumed PM in a dinner context.
    Hours 10-12 bare are treated as-is (12 -> 12:00 noon, not 24:00).
    "noon" -> 12:00, "midnight" -> 00:00.
    """
    lower = text.lower()

    if re.search(r'\bnoon\b', lower):
        return "12:00"
    if re.search(r'\bmidnight\b', lower):
        return "00:00"

    # "HH:MM am/pm" or "H:MM am/pm"
    hm_ampm = re.search(r'\b(\d{1,2}):(\d{2})\s*(am|pm)\b', lower)
    if hm_ampm:
        h, m, meridiem = int(hm_ampm.group(1)), int(hm_ampm.group(2)), hm_ampm.group(3)
        if meridiem == "pm" and h != 12:
            h += 12
        elif meridiem == "am" and h == 12:
            h = 0
        if 0 <= h <= 23 and 0 <= m <= 59:
            return f"{h:02d}:{m:02d}"

    # "HH:MM" 24h (no am/pm suffix) — e.g. "19:00", "07:30"
    hm_24 = re.search(r'\b(\d{1,2}):(\d{2})\b', text)
    if hm_24:
        h, m = int(hm_24.group(1)), int(hm_24.group(2))
        if 0 <= h <= 23 and 0 <= m <= 59:
            return f"{h:02d}:{m:02d}"

    # "7pm", "7:00pm" handled above. Now bare hour with am/pm: "7pm" (no colon)
    h_ampm = re.search(r'\b(\d{1,2})\s*(am|pm)\b', lower)
    if h_ampm:
        h, meridiem = int(h_ampm.group(1)), h_ampm.group(2)
        if meridiem == "pm" and h != 12:
            h += 12
        elif meridiem == "am" and h == 12:
            h = 0
        if 0 <= h <= 23:
            return f"{h:02d}:00"

    # Bare hour 1-9 with "at": "at 7" -> 19:00 (dinner PM assumption)
    bare_hour = re.search(r'\bat\s+(\d{1,2})\b', lower)
    if bare_hour:
        h = int(bare_hour.group(1))
        if 1 <= h <= 9:
            h += 12  # PM assumption
        if 0 <= h <= 23:
            return f"{h:02d}:00"

    # --- Unambiguous word/phrase times (never confused with a party size) ---

    # "half past seven" / "half past 7"
    m = re.search(r'\bhalf\s+past\s+' + _HOUR_ALT + r'\b', lower)
    if m:
        h = _word_or_int(m.group(1))
        if h is not None:
            return f"{_dinner_hour(h):02d}:30"

    # "quarter past seven" / "quarter to eight"
    m = re.search(r'\bquarter\s+past\s+' + _HOUR_ALT + r'\b', lower)
    if m:
        h = _word_or_int(m.group(1))
        if h is not None:
            return f"{_dinner_hour(h):02d}:15"
    m = re.search(r'\bquarter\s+to\s+' + _HOUR_ALT + r'\b', lower)
    if m:
        h = _word_or_int(m.group(1))
        if h is not None:
            return f"{_dinner_hour(h) - 1:02d}:45"

    # "seven o'clock" / "7 o'clock" / "7 oclock"
    m = re.search(r'\b' + _HOUR_ALT + r"\s*o'?clock\b", lower)
    if m:
        h = _word_or_int(m.group(1))
        if h is not None:
            return f"{_dinner_hour(h):02d}:00"

    # "seven thirty" / "seven fifteen" / "seven forty-five"
    m = re.search(r'\b' + _HOUR_ALT + r'\s+(thirty|fifteen|forty[\s-]?five|oh\s+five)\b', lower)
    if m:
        h = _word_or_int(m.group(1))
        word = m.group(2).replace("-", " ")
        minute = {"thirty": 30, "fifteen": 15, "forty five": 45, "oh five": 5}.get(word, 0)
        if h is not None:
            return f"{_dinner_hour(h):02d}:{minute:02d}"

    # word hour with explicit am/pm: "seven pm" / "seven am"
    m = re.search(r'\b(' + '|'.join(_NUM_WORD_HOUR) + r')\s*(am|pm)\b', lower)
    if m:
        h = _NUMBER_WORDS[m.group(1)]
        if m.group(2) == "pm" and h != 12:
            h += 12
        elif m.group(2) == "am" and h == 12:
            h = 0
        return f"{h:02d}:00"

    return None


# ---------------------------------------------------------------------------
# Party size parsing
# ---------------------------------------------------------------------------

def parse_party_size(text: str) -> Optional[int]:
    """Extract party size from text. Returns int 1-8 or None.

    Supports:
    - Plain digits: "4", "for 4", "party of 6", "table for 2"
    - Word numbers: "four", "a party of six"
    - "me and N friends" -> N+1
    - "just me" / "just myself" / "only me" -> 1
    """
    lower = text.lower()

    # "me and N friends/people/others/guests/colleagues"
    me_and = re.search(
        r'\bme\s+and\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:friends?|people|others?|guests?|colleagues?)\b',
        lower
    )
    if me_and:
        raw = me_and.group(1)
        n = _to_int(raw)
        if n is not None:
            return n + 1

    # "just me" / "just myself" / "only me" / "myself" / bare "me"
    if re.search(r'\b(just\s+me|just\s+myself|only\s+me|only\s+myself|myself)\b', lower):
        return 1
    if re.fullmatch(r"\s*(?:just\s+)?me\s*", lower):
        return 1

    # "a couple" / "couple" / "couple of us" -> 2
    if re.search(r'\b(?:a\s+)?couple\b', lower):
        return 2

    # "the two of us" / "just the two of us" / "N of us" -> N
    m = re.search(
        r'\b(?:the\s+|just\s+the\s+)?(\d+|' + '|'.join(_NUMBER_WORDS) + r')\s+of\s+us\b',
        lower
    )
    if m:
        n = _to_int(m.group(1))
        if n is not None and 1 <= n <= 20:
            return n

    # "us two" / "us 4"
    m = re.search(r'\bus\s+(\d+|' + '|'.join(_NUMBER_WORDS) + r')\b', lower)
    if m:
        n = _to_int(m.group(1))
        if n is not None and 1 <= n <= 20:
            return n

    # "party of N" / "table for N" / "group of N" / "party to N" / "party size N"
    for pattern in [
        r'(?:party|table|group)\s+(?:of|to|size)\s+(?:to\s+)?(\d+|' + '|'.join(_NUMBER_WORDS) + r')',
        r'(?:party|group)\s+size\s+(?:to\s+|of\s+)?(\d+|' + '|'.join(_NUMBER_WORDS) + r')',
        r'(?:for|of)\s+(\d+|' + '|'.join(_NUMBER_WORDS) + r')\s*(?:people|guests?|persons?|adults?)?',
        r'(\d+|' + '|'.join(_NUMBER_WORDS) + r')\s+(?:people|guests?|persons?|adults?)',
        # "change/update party to N" / "make it N people"
        r'(?:change|update|make|increase|decrease)\s+(?:the\s+)?(?:party|group|size)\s+(?:size\s+)?to\s+(\d+|' + '|'.join(_NUMBER_WORDS) + r')',
        r'(?:make\s+it|change\s+to)\s+(\d+|' + '|'.join(_NUMBER_WORDS) + r')\s+(?:people|guests?|persons?)',
        r'actually\s+(?:make\s+it|change\s+to)\s+(\d+|' + '|'.join(_NUMBER_WORDS) + r')',
    ]:
        m = re.search(pattern, lower)
        if m:
            n = _to_int(m.group(1))
            if n is not None and 1 <= n <= 20:
                return n

    return None


def _to_int(s: str) -> Optional[int]:
    """Convert a digit string or number word to int."""
    if s.isdigit():
        return int(s)
    return _NUMBER_WORDS.get(s)


# ---------------------------------------------------------------------------
# Phone parsing
# ---------------------------------------------------------------------------

def extract_phone(text: str) -> Optional[str]:
    """Extract a phone number from text. Returns the display form or None.

    Looks for sequences of digits (possibly with dashes, dots, spaces, parens)
    that are plausible phone numbers (7+ digits).
    """
    # Find sequences that look like phone numbers
    candidates = re.findall(r'[\d\s\(\)\-\.]{7,}', text)
    for candidate in candidates:
        digits = re.sub(r'\D', '', candidate)
        if len(digits) >= 7:
            # Return the original candidate stripped
            return candidate.strip()
    return None


def normalize_phone(phone: str) -> str:
    """Return digits-only normalized form, strip leading country code 1 if 11 digits."""
    digits = re.sub(r'\D', '', phone)
    if len(digits) == 11 and digits.startswith('1'):
        digits = digits[1:]
    return digits


def is_plausible_phone(phone: str) -> bool:
    """Return True if phone has at least 7 digits."""
    return len(normalize_phone(phone)) >= 7


# ---------------------------------------------------------------------------
# Name parsing
# ---------------------------------------------------------------------------

def parse_name(text: str) -> Optional[str]:
    """Extract a guest name from text.

    Looks for cues: "name is X", "under X", "for X", "I'm X", "it's X".
    Falls back to a standalone capitalized multi-word token.
    Returns trimmed non-blank string or None.
    """
    lower = text.lower()

    # "name is X" / "name's X"
    m = re.search(r"(?:name\s+is|name'?s)\s+([A-Za-z][A-Za-z\s'\-]{1,60}?)(?:\s*[,\.\!\?]|$)", text, re.IGNORECASE)
    if m:
        name = m.group(1).strip()
        if name and not _is_single_stop_word(name.lower()):
            return name

    # Bare "name X" cue (no "is"), e.g. "name John Smith". Require a Capitalized
    # first letter so we don't capture phrases like "name should I use" — this is
    # NOT case-insensitive on the captured group on purpose.
    m = re.search(r"\b[Nn]ame\s+(?!is\b)(?!'s)([A-Z][A-Za-z\s'\-]{1,60}?)(?:\s*[,\.\!\?]|$)", text)
    if m:
        name = m.group(1).strip()
        if name and not _is_single_stop_word(name.lower()):
            return name

    # "under X"
    m = re.search(r"(?i)\bunder\s+([A-Za-z][A-Za-z\s'\-]{1,60}?)(?:\s*[,\.\!\?]|$)", text)
    if m:
        name = m.group(1).strip()
        if name and not _is_single_stop_word(name.lower()):
            return name

    # "book / reservation / table for X" — but not "for 4" (digits)
    m = re.search(r"(?i)\b(?:book(?:ing)?|reservation|table)\s+for\s+([A-Za-z][A-Za-z\s'\-]{2,60}?)(?:\s*[,\.\!\?]|$)", text)
    if m:
        name = m.group(1).strip()
        if name and not _is_single_stop_word(name.lower()) and not name[0].isdigit():
            return name

    # "I'm X" / "I am X" / "it's X" / "its X"
    # Only match if the captured text looks like a name (no notes/occasion words)
    m = re.search(r"(?i)\b(?:I'?m|I\s+am|it'?s|its)\s+([A-Za-z][A-Za-z\s'\-]{2,40}?)(?:\s*[,\.\!\?]|$)", text)
    if m:
        name = m.group(1).strip()
        if name and not _is_single_stop_word(name.lower()) and not _contains_occasion_word(name):
            return name

    # "my name is" already covered by "name is" above
    # Check for "call me X"
    m = re.search(r"(?i)\bcall\s+me\s+([A-Za-z][A-Za-z\s'\-]{2,60}?)(?:\s*[,\.\!\?]|$)", text)
    if m:
        name = m.group(1).strip()
        if name and not _is_single_stop_word(name.lower()):
            return name

    # Fallback: two or more capitalized words at the start of the message
    # (e.g. "Jane Smith, 555-9876" or "Alex Rivera")
    m = re.match(r'^([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)', text.strip())
    if m:
        name = m.group(1).strip()
        if not _is_single_stop_word(name.lower()):
            return name

    return None


_STOP_WORDS = frozenset([
    "me", "you", "us", "we", "they", "he", "she", "it",
    "yes", "no", "ok", "okay", "sure", "great", "fine", "done",
    "please", "thanks", "thank", "hello", "hi", "hey",
    "good", "well", "now", "here", "there",
])


def _is_single_stop_word(name: str) -> bool:
    return name.strip().lower() in _STOP_WORDS


_OCCASION_WORDS = frozenset([
    "anniversary", "birthday", "celebration", "occasion",
    "wedding", "proposal", "graduation", "promotion",
    "romantic", "special", "holiday",
])


def _contains_occasion_word(text: str) -> bool:
    """Return True if text contains an occasion/event word (not a name)."""
    words = set(re.sub(r"[^a-z\s]", "", text.lower()).split())
    return bool(words & _OCCASION_WORDS)


# ---------------------------------------------------------------------------
# Confirmation code parsing
# ---------------------------------------------------------------------------

def parse_confirmation_code(text: str) -> Optional[str]:
    """Extract a BV-XXXX confirmation code (case-insensitive). Returns uppercased or None."""
    m = re.search(r'\bBV-([A-Z0-9]{4}|DEMO)\b', text, re.IGNORECASE)
    if m:
        return m.group(0).upper()
    return None


# ---------------------------------------------------------------------------
# Notes / special request detection
# ---------------------------------------------------------------------------

_NOTES_CUES = [
    r'\banniversary\b',
    r'\bbirthday\b',
    r'\bgluten[- ]?free\b',
    r'\bvegan\b',
    r'\bvegetarian\b',
    r'\ballerg(?:y|ic|ies|en|ens|ic)\b',
    r'\bdairy[- ]?free\b',
    r'\bnut[- ]?free\b',
    r'\bhalal\b',
    r'\bkosher\b',
    r'\bhigh\s+chair\b',
    r'\bbaby\s+seat\b',
    r'\bwindow\s+seat\b',
    r'\bquiet\s+table\b',
    r'\boutdoor\b',
    r'\bpatio\b',
    r'\bwheelchair\b',
    r'\baccessib\b',
    r'\bproposal\b',
    r'\bromantic\b',
    r'\bcelebrat\b',
    r'\bspecial\s+occasion\b',
    r'\bspecial\s+notes?\b',
    r'\badd\s+(?:a\s+)?note\b',
    r'\brequest\b',
    r'\bprefer\b',
]

_NOTES_CUE_RE = re.compile('|'.join(_NOTES_CUES), re.IGNORECASE)


def has_notes_cue(text: str) -> bool:
    """Return True if the text contains a special-request/notes cue."""
    return bool(_NOTES_CUE_RE.search(text))


_PHONE_IN_TEXT_RE = re.compile(r'\+?\d[\d\s().\-]{5,}\d')


def extract_notes(text: str) -> str:
    """Return just the special-request portion of a message as notes.

    When the guest bundles a request with other content in one message
    (e.g. "table for 2 at 6:30, phone 555-2468, it's our anniversary"), keep only
    the clause(s) that actually carry a notes/occasion cue so booking mechanics
    and contact details never leak into the stored notes. Phone-number-like runs
    (7+ digits) and confirmation codes are stripped as a safety net even inside a
    kept clause. Whitespace and dangling punctuation are tidied.
    """
    cleaned = text.strip()

    # Split into clauses; if the message bundles multiple, keep only the ones
    # that contain a special-request cue.
    clauses = re.split(r"[;,]|\s-\s|(?<=[.!?])\s+", cleaned)
    if len(clauses) > 1:
        cue_clauses = [c.strip() for c in clauses if c.strip() and _NOTES_CUE_RE.search(c)]
        if cue_clauses:
            cleaned = ", ".join(cue_clauses)

    # Remove phone-number-like runs (only when they carry 7+ digits).
    for m in list(_PHONE_IN_TEXT_RE.finditer(cleaned)):
        if len(re.sub(r"\D", "", m.group(0))) >= 7:
            cleaned = cleaned.replace(m.group(0), " ")
    # Remove confirmation codes.
    cleaned = re.sub(r"\bBV-(?:[A-Z0-9]{4}|DEMO)\b", " ", cleaned, flags=re.IGNORECASE)
    # Tidy whitespace and dangling punctuation.
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.strip(" ,.;:-")
    return cleaned.strip()


# ---------------------------------------------------------------------------
# Out-of-scope request detection
# ---------------------------------------------------------------------------

_OUT_OF_SCOPE_PATTERNS = [
    # Menu / prices
    r'\bmenu\b',
    r'\bprice[sd]?\b',
    r'\bcost[s]?\b',
    r'\bhow\s+much\b',
    r'\bwhat\s+does\s+.{0,30}\s+cost\b',
    r'\border(?:ing)?\s+(?:food|drink|meal|item)\b',
    r'\bcan\s+I\s+order\b',
    r'\bwhat\s+(?:do\s+you|are\s+your)\s+(?:serv|offer|have|mak)\w*\b',
    r'\bwhat\s+(?:food|dishes?|items?)\b',
    # Allergen advice / ingredients
    r'\bingredients?\b',
    r'\ballergens?\b',
    r'\bcontains?\b.*\ballergen',
    r'\bis\s+.{0,20}\s+(?:safe|ok)\s+for\b',
    r'\bcan\s+someone\s+with\b',
    # Taking orders
    r'\bi\s+(?:want|would\s+like|will\s+have)\s+(?:the|a|an)?\s*(?:\w+\s+){0,3}(?:pasta|pizza|steak|chicken|fish|salad|soup|dessert|wine|beer|cocktail|appetizer|entree|main)\b',
    # Completely unrelated
    r'\bweather\b',
    r'\bnews\b',
    r'\bsports?\b',
    r'\bjoke[s]?\b',
    r'\btell\s+me\s+(?:a|about)\b',
]

_OUT_OF_SCOPE_RE = re.compile('|'.join(_OUT_OF_SCOPE_PATTERNS), re.IGNORECASE)


def is_out_of_scope(text: str) -> bool:
    """Return True if the text appears to be an out-of-scope request."""
    return bool(_OUT_OF_SCOPE_RE.search(text))


# ---------------------------------------------------------------------------
# Intent detection helpers
# ---------------------------------------------------------------------------

_BOOK_PATTERNS = [
    r'\b(?:book|reserve|make|creat|set\s+up|want|like\s+to)\s+(?:a\s+)?(?:table|reservation|booking|spot)\b',
    r'\b(?:book|reserve)\b',
    r'\breservation\b',
    r'\bI\s+(?:want|would\s+like|need|\'d\s+like)\s+(?:to\s+)?(?:book|make|reserve|get)\b',
    r'\bcan\s+(?:I|we)\s+(?:get|have|book|reserve|make)\b',
    r'\bdo\s+you\s+have\s+(?:any\s+)?(?:availability|tables?|space|room)\b',
    r'\btable\s+for\b',
    r'\bdinner\s+(?:for|on|at)\b',
    r'\blunch\s+(?:for|on|at)\b',
]
_BOOK_RE = re.compile('|'.join(_BOOK_PATTERNS), re.IGNORECASE)

_MODIFY_PATTERNS = [
    r'\b(?:change|modify|update|alter|reschedule|move)\s+(?:my\s+)?(?:reservation|booking|table|appointment)\b',
    r'\b(?:change|modify|update|move)\b.*\b(?:reservation|booking)\b',
    r'\breservation\b.*\b(?:change|modify|update|move)\b',
    r'\bneed\s+to\s+(?:change|modify|update|move|reschedule)\b',
    r'\bcan\s+(?:I|we)\s+(?:change|modify|update|move|reschedule)\b',
    r'\bI\s+(?:want|would\s+like|need|\'d\s+like)\s+to\s+(?:change|modify|update|move|reschedule)\b',
    # Bare "modify BV-XXXX" or "change BV-XXXX"
    r'\b(?:modify|change|update|reschedule)\s+BV-',
    # Just "modify" or "change" alone
    r'^(?:modify|reschedule)\s*$',
]
_MODIFY_RE = re.compile('|'.join(_MODIFY_PATTERNS), re.IGNORECASE)

_CANCEL_PATTERNS = [
    r'\b(?:cancel|cancell?ation|canc)\s+(?:my\s+)?(?:reservation|booking|table|appointment)?\b',
    r'\b(?:cancel|delete|remove)\b.*\b(?:reservation|booking|code|BV-)\b',
    r'\bI\s+(?:want|need|would\s+like)\s+to\s+cancel\b',
    r'\bplease\s+cancel\b',
    r'\bcancel\s+(?:it|that|this|BV-)\b',
    r'\bneed\s+to\s+cancel\b',
]
_CANCEL_RE = re.compile('|'.join(_CANCEL_PATTERNS), re.IGNORECASE)


def detect_intent(text: str) -> str:
    """Detect primary intent. Returns: 'book' | 'modify' | 'cancel' | 'lookup' | 'unknown'.

    Priority: cancel > modify > book > lookup > unknown.
    """
    lower = text.lower()

    # Cancel takes highest priority to avoid "cancel my modification" confusion
    if _CANCEL_RE.search(lower):
        return "cancel"

    if _MODIFY_RE.search(lower):
        return "modify"

    if _BOOK_RE.search(lower):
        return "book"

    # Lookup by code
    if parse_confirmation_code(text):
        return "lookup"

    return "unknown"


# ---------------------------------------------------------------------------
# Affirmation / negation detection
# ---------------------------------------------------------------------------

_YES_PATTERNS = [
    r'\byes\b', r'\byep\b', r'\byeah\b', r'\byup\b', r'\bsure\b',
    r'\bya\b', r'\byah\b', r'\byeh\b', r'\byass?\b', r'\baye\b',
    r'\bconfirm\b', r'\bbook\s+it\b', r'\bgo\s+ahead\b', r'\bdo\s+it\b',
    r'\bplease\b', r'\bok(?:ay)?\b', r'\bk\b', r'\bkk\b', r'\byess?\b',
    r'\bsounds?\s+good\b', r'\bperfect\b', r'\babsolutely\b', r'\bdefinitely\b',
    r'\bgreat\b', r'\bthat\s+(?:works?|sounds?)\b', r'\bi\s+(?:agree|accept)\b',
    r"\blet'?s\s+(?:do\s+)?it\b", r'\bgo\s+for\s+it\b', r'\bcorrect\b',
    r'\bright\b', r'\bexact(?:ly)?\b', r'\bproceed\b', r'\byes\s+please\b',
    r'^y$', r'^go$',
]
_YES_RE = re.compile('|'.join(_YES_PATTERNS), re.IGNORECASE)

_NO_PATTERNS = [
    r'\bno\b', r'\bnope\b', r'\bnah\b', r'\bnaw\b', r'\bno\s+thanks?\b',
    r'\bdon\'?t\b', r'\bnever\s+mind\b', r'\bforget\s+it\b',
    r'\bstop\b', r'\bactually\s+no\b', r'\bnot\s+(?:right\s+now|today)\b',
    r'\bno,?\s+(?:please\s+)?(?:don\'?t|do\s+not)\b', r'\bkeep\s+it\b',
    r'^n$',
]
_NO_RE = re.compile('|'.join(_NO_PATTERNS), re.IGNORECASE)


def _normalize_short(text: str) -> str:
    """Lowercase and strip surrounding punctuation/whitespace for short answers."""
    return text.lower().strip().strip(".,!?;: ")


def is_affirmative(text: str) -> bool:
    """Return True if the text is a clear affirmation."""
    return bool(_YES_RE.search(_normalize_short(text)))


def is_negative(text: str) -> bool:
    """Return True if the text is a clear negation."""
    return bool(_NO_RE.search(_normalize_short(text)))


# ---------------------------------------------------------------------------
# Reset / never-mind detection
# ---------------------------------------------------------------------------

_RESET_PATTERNS = [
    r'\bstart\s+over\b', r'\bstart\s+again\b', r'\breset\b',
    r'\bnever\s+mind\b', r'\bnevermind\b', r'\bforget\s+it\b',
    r'\bcancel\s+(?:that|everything|all)\b',
    r'\bscratch\s+that\b', r'\bignore\s+that\b',
]
_RESET_RE = re.compile('|'.join(_RESET_PATTERNS), re.IGNORECASE)


def is_reset(text: str) -> bool:
    """Return True if the user wants to start over."""
    return bool(_RESET_RE.search(text.lower()))


# ---------------------------------------------------------------------------
# Alternative selection parsing
# ---------------------------------------------------------------------------

def parse_alternative_selection(text: str, alternatives: list) -> Optional[int]:
    """Parse which alternative the user is selecting (0-indexed).

    Supports:
    - "first" / "1st" / "1" / "option 1" -> index 0
    - "second" / "2nd" / "2" / "option 2" -> index 1
    - Time mention matching an alternative ("the 6:30 one", "6:30 pm")
    - "that one" / "either" -> first alternative (index 0)

    Returns None if no match.
    """
    lower = text.lower()

    ordinal_map = {
        "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
        "1": 0, "2": 1, "3": 2,
    }

    for word, idx in ordinal_map.items():
        pattern = rf'\b{re.escape(word)}\b'
        if re.search(pattern, lower):
            if idx < len(alternatives):
                return idx

    # "option N" / "choice N" / "number N"
    opt_m = re.search(r'\b(?:option|choice|number)\s+(\d+)\b', lower)
    if opt_m:
        idx = int(opt_m.group(1)) - 1
        if 0 <= idx < len(alternatives):
            return idx

    # "the earlier one" / "sooner" -> earliest;  "later" / "the last one" -> latest
    if alternatives:
        if re.search(r'\b(earlier|earliest|sooner|the\s+early\s+one|first\s+one)\b', lower):
            return min(range(len(alternatives)), key=lambda i: alternatives[i].get("time", ""))
        if re.search(r'\b(later|latest|the\s+late\s+one|last\s+one|the\s+later\s+one)\b', lower):
            return max(range(len(alternatives)), key=lambda i: alternatives[i].get("time", ""))

    # "that one" / "either" -> first
    if re.search(r'\b(?:that\s+one|either|any(?:\s+of\s+them)?|both)\b', lower):
        if alternatives:
            return 0

    # Match by time
    time_str = parse_time(text)
    if time_str and alternatives:
        for i, alt in enumerate(alternatives):
            if alt.get("time") == time_str:
                return i

    return None


# ---------------------------------------------------------------------------
# Context-aware "bare answer" recognizers
#
# These are used ONLY by the agent for the single field it just asked about, so
# they can safely interpret terse replies that are ambiguous out of context
# (e.g. a lone "7" is a party size at the "how many?" step and a time at the
# "what time?" step). They deliberately do NOT live in the context-free parsers
# above, which must not claim a bare number.
# ---------------------------------------------------------------------------

# Filler words that may surround a bare count without changing it.
_COUNT_FILLER = frozenset([
    "just", "only", "about", "around", "approximately", "like", "maybe",
    "please", "a", "an", "the", "of", "us", "people", "person", "persons",
    "guests", "guest", "pax", "ppl", "adults", "adult", "total", "party",
    "group", "table", "for", "seats", "seat", "and", "plus", "there", "will",
    "be", "we", "are", "is", "it", "so", "in", "all",
])

# Words that are clearly NOT a guest name even though they are alphabetic.
_NAME_STOPWORDS = frozenset([
    "yes", "no", "yep", "nope", "yeah", "nah", "ok", "okay", "sure", "please",
    "thanks", "thank", "hi", "hello", "hey", "the", "a", "an", "and", "or",
    "table", "party", "group", "people", "person", "reservation", "booking",
    "book", "cancel", "change", "modify", "update", "what", "when", "where",
    "how", "why", "who", "menu", "dinner", "lunch", "breakfast", "tonight",
    "today", "tomorrow", "time", "date", "name", "phone", "number", "it",
    "its", "me", "my", "myself", "us", "we", "you", "them", "here", "there",
    "noon", "midnight", "am", "pm", "for", "of", "at", "on", "in",
])


def parse_bare_count(text: str) -> Optional[int]:
    """Interpret a terse reply as a party size (a bare answer to "how many?").

    Accepts a lone number/number-word with optional filler ("2", "two",
    "just 4", "4 people", "there will be 6 of us"). Returns None when the
    message carries a time cue (am/pm/colon/o'clock), a long digit run (phone),
    or any non-filler non-number word.
    """
    low = text.lower().strip()
    if not low:
        return None
    if re.search(r"(?:am|pm|:|o'?clock)", low):
        return None
    if re.search(r"\d{3,}", low):  # long digit run -> phone, not a count
        return None
    tokens = re.findall(r"[a-z0-9]+", low)
    nums = []
    for t in tokens:
        if t in _COUNT_FILLER:
            continue
        n = _to_int(t)
        if n is None:
            return None  # a real, non-filler word -> not a clean bare count
        nums.append(n)
    if len(nums) == 1 and 1 <= nums[0] <= 20:
        return nums[0]
    return None


def parse_bare_hour(text: str) -> Optional[str]:
    """Interpret a terse reply as a time (a bare answer to "what time?").

    First tries the full time parser (handles "7pm", "7:30", "seven thirty",
    "half past seven", ...). Otherwise accepts a lone hour ("7", "seven",
    "7ish", "around 7", "7 o'clock") applying the dinner PM heuristic.
    """
    t = parse_time(text)
    if t is not None:
        return t
    low = text.lower().strip()
    low = re.sub(r"([a-z0-9]+?)ish\b", r"\1", low)  # "7ish"->"7", "sevenish"->"seven"
    tokens = [
        tok for tok in re.findall(r"[a-z0-9]+", low)
        if tok not in {"about", "around", "like", "just", "at", "sharp",
                       "maybe", "approximately", "or", "so", "ish", "oclock", "pm", "am"}
    ]
    if len(tokens) == 1:
        h = _to_int(tokens[0])
        if h is not None and 0 <= h <= 23:
            return f"{_dinner_hour(h):02d}:00"
    return None


def parse_bare_name(text: str) -> Optional[str]:
    """Interpret a terse reply as a guest name (a bare answer to "your name?").

    Accepts 1-4 alphabetic tokens that are not numbers, dates, times,
    affirmations, or obvious non-name words. Returns the name title-cased.
    Structure only — does not judge whether a name "sounds real" (BR/assumption).
    """
    s = text.strip().strip(".,!?")
    if not s or any(ch.isdigit() for ch in s):
        return None
    tokens = s.split()
    if not (1 <= len(tokens) <= 4):
        return None
    if is_affirmative(s) or is_negative(s) or is_reset(s):
        return None
    low = s.lower()
    if low in _WEEKDAYS or low in _MONTHS:
        return None
    for tok in tokens:
        # Allow internal apostrophes/hyphens (O'Brien, Anne-Marie).
        if not re.fullmatch(r"[a-z][a-z'’\-]*", tok.lower()):
            return None
        tl = tok.lower().strip("'’-.")
        if tl in _NUMBER_WORDS or tl in _NAME_STOPWORDS or tl in _WEEKDAYS or tl in _MONTHS:
            return None
    # Title-case each alphabetic run so "anne-marie" -> "Anne-Marie",
    # "o'brien" -> "O'Brien", "pat lee" -> "Pat Lee".
    cleaned = re.sub(r"[A-Za-z]+", lambda m: m.group(0).capitalize(), " ".join(tokens))
    return cleaned if len(cleaned) >= 2 else None
