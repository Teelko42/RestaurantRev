# Bella Vista — Restaurant Reservation Agent

A localhost web chat application that lets a guest **book, modify, and cancel**
table reservations at *Bella Vista* (a fictional Italian restaurant) in natural
language. It offers **real, verified alternatives** when a slot is full, records
special requests **without guaranteeing** them, and **politely refuses**
out-of-scope questions (menu prices, food orders, allergen advice) by redirecting
the guest to call the restaurant. It **never double-books a table**.

The running conversation agent is powered by **OpenAI's Responses API** (the
OpenAI *API*, not the ChatGPT consumer website). The model is the conversational
orchestrator — it understands natural, multi-turn requests and decides when to
call the reservation tools — but it is **never** the source of truth: every
booking, change, and cancellation goes through the same authoritative,
transactional service layer, and the model can neither invent availability nor
bypass a single business rule. A `.env` with an `OPENAI_API_KEY` is required to
run the chat (see **Setup**); without it the UI and `/health` still load and
`POST /chat` returns a clear `503`.

---

## Quick start

> **Prerequisites:** Python 3.10+ (this project was built and verified on Python
> **3.10.4** via the Windows `py` launcher), the `pip` packages in
> `requirements.txt` (now including the official `openai` SDK and
> `python-dotenv`), and an **OpenAI API key**. A virtual environment is strongly
> recommended.

### Setup — copy `.env` and add your key

The agent reads `OPENAI_API_KEY` from a local `.env` (server-side only — never
sent to the browser, never committed; `.env` is git-ignored).

```bash
cp .env.example .env
# then edit .env and set:  OPENAI_API_KEY=sk-...
```

The default model is **`gpt-5.4-mini`** (favoring latency and cost). To use the
flagship instead, set `OPENAI_MODEL=gpt-5.5` in `.env` — no code change needed.

> This is the OpenAI **API**, billed per token — not the free ChatGPT website. A
> running chat makes API calls that may incur charges. Get a key at
> <https://platform.openai.com>. **Never share or commit your key.**

### Manual — explicit steps

**Windows (PowerShell)**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env   # then edit .env and set OPENAI_API_KEY
.\.venv\Scripts\python.exe app.py
```

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then edit .env and set OPENAI_API_KEY
python app.py
```

### One-command launcher

`run.bat` / `.\run.ps1` / `./run.sh` create the `.venv` and install dependencies
on first run, then start the app. They do **not** create your `.env` — set
`OPENAI_API_KEY` first (above).

Then open **http://127.0.0.1:8000** in any modern browser.

The SQLite database is created and seeded automatically on first start at
`data/reservations.db` (override with `BV_DB_PATH`). On startup the console prints
whether the OpenAI agent is configured; if not, the UI still loads and `/chat`
returns a `503` until you add the key and restart.

---

## Tests

```bash
# all tests (domain, allocation, tools, concurrency, agent, API, e2e, seam contract,
# OpenAI config / tool schema / dispatcher / orchestration / API)
.venv/Scripts/python.exe -m pytest -q          # Windows
python -m pytest -q                            # macOS/Linux
```

**393 tests pass (1 skipped — the opt-in live test).** The suite **never** needs a
real OpenAI key or network: the OpenAI orchestration is tested through a
dependency-injected **fake client** (`tests/fixtures/fake_openai.py`) that returns
scripted Responses-style output items (function calls + final structured
messages). There is no separate lint step; the code uses type hints and
standard-library tooling only.

### Optional live smoke test (opt-in, billable)

A real-API check is skipped by default. Enable it with an explicit flag **and** a
key; it makes the smallest practical request and creates no lasting demo data:

```bash
# pytest version (greeting round-trip)
RUN_OPENAI_LIVE_TESTS=1 OPENAI_API_KEY=sk-... \
  .venv/Scripts/python.exe -m pytest tests/test_openai_live.py -q

# richer manual script: booking / alternatives / cancel-with-confirmation / refusal
RUN_OPENAI_LIVE_TESTS=1 .venv/Scripts/python.exe scripts/live_smoke.py
```

A sample `curl` against a running, configured server:

```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"I'\''d like a table for 2 this Saturday at 6:30pm"}'
# -> {"reply":"...","session_id":"...","metadata":{"confirmation_code":null,"state":{...}}}
```

---

## Configuration (`.env.example`)

Copy `.env.example` to `.env` and set `OPENAI_API_KEY`. Everything else has a safe
default. `.env` is loaded server-side via `python-dotenv` and is git-ignored; the
API key is read only on the server and is excluded from the settings `repr`,
`/health`, and logs.

| Variable | Default | Purpose |
|---|---|---|
| `AGENT_PROVIDER` | `openai` | Conversation provider. Only `openai` is supported. |
| `OPENAI_API_KEY` | *(none)* | **Required** for chat. Server-side only; never sent to the browser or committed. |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Chat model. Set `gpt-5.5` for the flagship — no code change. |
| `OPENAI_REASONING_EFFORT` | `low` | Optional reasoning effort; leave blank to omit the field entirely. |
| `OPENAI_REQUEST_TIMEOUT_SECONDS` | `30` | Per-request timeout for the Responses API. |
| `OPENAI_MAX_TOOL_ROUNDS` | `8` | Max sequential tool rounds per turn (loop safety cap). |
| `OPENAI_MAX_OUTPUT_TOKENS` | `1200` | Cap on the model's output tokens per call. |
| `OPENAI_MAX_HISTORY_MESSAGES` | `30` | Bounded transcript length sent each turn. |
| `OPENAI_STORE` | `false` | Privacy-conscious default: do not let OpenAI store the conversation. |
| `OPENAI_BASE_URL` | *(none)* | Optional API base-URL override (e.g. a proxy). |
| `BV_DB_PATH` | `data/reservations.db` | SQLite file path |
| `RESTAURANT_TIMEZONE` | `America/Chicago` | Timezone for hours, slots, "today"/"tomorrow", and the past/60-day checks |
| `BV_HOST` | `127.0.0.1` | Server bind address |
| `BV_PORT` | `8000` | Server port |
| `BV_RESPONSE_DELAY` | `1` | Human-like "typing" delay before replies (`0` disables). See below. |

Numeric settings are validated at startup with a clear error message; a missing
key is **not** an error (the app starts degraded).

---

## Stack & rationale

| Choice | Why |
|---|---|
| **FastAPI + Uvicorn** | Small, async ASGI server; Pydantic validation at the boundary; `TestClient` gives deterministic API/e2e tests without a live server. |
| **stdlib `sqlite3` + SQLite** | Zero-install durable persistence. Crucially, `BEGIN IMMEDIATE` write transactions plus `UNIQUE(table_id, date, time)` and a partial unique index make double-booking a **database-level impossibility**, not an application-level hope. |
| **Pydantic models** | Typed request/response and domain contracts. |
| **Vanilla HTML/CSS/JS** | No build step, no CDN, readable by a non-frontend reviewer; responsive in a small CSS file. |
| **OpenAI Responses API (official SDK)** | The model is the conversation orchestrator: natural multi-turn understanding, out-of-order info, corrections, and tool-call decisions. Reservation correctness stays in server-side tools — the model calls strict function tools and can't touch the DB, invent availability, or skip validation. The Responses API (not the legacy Assistants or Chat Completions APIs) gives first-class function calling + structured outputs and a clean per-turn tool loop. |
| **Deterministic engine retained as a library** | The original rule-based engine (`app/agent.py`) is **not** the production chat path anymore, but it is kept for its reusable validators/formatters and its UI-state projection (which the OpenAI agent reuses verbatim so cards never drift), and it still backs its own unit tests. It is **never** silently used to answer a production `/chat` turn. |
| **`secrets` for codes & session IDs** | Cryptographically strong confirmation codes and session identifiers. |

---

## Architecture

Clean layering with a one-way dependency direction (UI → agent → tools → service
→ repository → DB). The frontend drives the conversation through `POST /chat` and
reads one **read-only** projection endpoint (`GET /reservations/{code}`); the agent
could be swapped without touching the UI, and the UI without touching the agent.

```
app/
  config.py              Settings (env-driven; injectable for tests)
  clock.py               Clock abstraction: SystemClock / FixedClock (no hidden now())
  schemas.py             Reservation / AvailabilityResult / ToolResult + domain errors
  db.py                  Connections (FK on, BEGIN IMMEDIATE, busy_timeout), schema, idempotent seed
  allocation.py          Deterministic table-combination algorithm (pure function)
  repository.py          Parameterized SQL only — no business logic
  reservation_service.py Business rules (BR-1..BR-9) + atomic create/modify/cancel
  tools.py               The five logged, typed tools (the agent's only DB access)
  parsing.py             Date/time/party/name/phone/code/notes extraction (hand-written, tested)
  agent.py               Retained rule-based engine + the shared UI-state projection
  agent_openai/          PRODUCTION conversation orchestrator (OpenAI Responses API)
    prompts/reservation_agent.md   Static, reviewable developer/system instructions
    prompt.py            Loads the developer instructions
    schemas.py           Strict structured-output schema for the final reply
    tool_definitions.py  The six strict function tools (allowlist)
    tool_dispatcher.py   Allowlisted dispatch → service; cancel gate; idempotency
    session.py           Per-session transcript + authoritative UI snapshot
    client.py            OpenAI SDK adapter + normalized error categories (DI seam)
    orchestrator.py      The Responses API tool loop + server-authoritative state
  config.py              Settings incl. typed OpenAI config + .env loading + validation
  main.py                FastAPI app factory: POST /chat, GET /health,
                         GET /reservations/{code} (read-only tracker lookup), static, cookies
  static/                index.html, styles.css, app.js  (the chat SPA — unchanged)
app.py                   One-command entry point (uvicorn)
scripts/                 reset_demo_data.py, seed_busy_slot.py, list_reservations.py, live_smoke.py
tests/                   business rules, allocation, tools, concurrency, agent, api, e2e,
                         seam contract, integration regressions, and the OpenAI suites
                         (config / tool schema / dispatcher / orchestration / api / live)
                         with tests/fixtures/fake_openai.py
```

### Frontend / backend boundary

The browser sends `{"message": "..."}` to `POST /chat` and renders
`{"reply", "session_id", "metadata": {"confirmation_code", "state"}}`. The
`metadata.state` field is a **read-only, UI-safe projection** of the same
per-session dialogue state the agent already tracks (`Agent.get_state()`):
workflow status, the in-progress draft / active reservation (phone **masked**),
and a per-turn structured `card`. The UI renders the reservation-details pane and
the structured cards from that authoritative state instead of scraping the
assistant's prose — visual state stays separate from reservation state. The
session lives in an `HttpOnly`, `SameSite=Lax` cookie (`bv_session`); all
dialogue state is server-side, keyed by session id. The browser keeps a
`sessionStorage` copy of the transcript so a refresh preserves the visible
history.

**My reservations tracker.** Because the product has no accounts (BRD non-goal),
a reservation is referenced only by its confirmation code (a bearer reference).
The "My reservations" tab records the codes you book/look up **in this browser**
(`localStorage`, captured from the authoritative card payloads) and refreshes
their current status via `GET /reservations/{code}` — a pure read that returns
the same phone-masked projection and never mutates anything. Removing an entry
from the list only forgets it locally; it never cancels a booking.

---

## Conversation agent (OpenAI Responses API)

### How a turn works

`POST /chat` loads the server-side session and calls the orchestrator
(`app/agent_openai/orchestrator.py`), which:

1. Builds **static developer instructions** (`prompts/reservation_agent.md`) plus a
   clearly-delimited, authoritative **runtime context** block (current date/time +
   timezone, the business rules, and a compact snapshot of this session's
   intent/draft/offered alternatives/pending cancellation). Runtime data is labeled
   as application context, never as guest instructions.
2. Sends a **bounded transcript** (`store=false`; the app owns conversation state,
   not OpenAI) plus the latest message to `responses.create` with the six strict
   reservation tools, `tool_choice="auto"`, `parallel_tool_calls=false`, a bounded
   `max_output_tokens`, the configured timeout, and a strict **structured-output**
   schema for the final reply.
3. Runs the **tool loop**: each `function_call` is dispatched **sequentially**
   through the allowlisted dispatcher to the authoritative service; the JSON result
   is fed back as a `function_call_output`; repeat until the model returns a final
   message or the `OPENAI_MAX_TOOL_ROUNDS` cap is hit. (With `store=false`,
   reasoning items are not echoed back — they aren't server-persisted.)
4. Derives the guest-facing `reply` from the structured output and builds the
   `metadata.state` UI projection from **real tool results + the validated draft** —
   never from the model's claimed status.

### Why the model can't bypass the rules

Authority is **model → strict tools → reservation service → database**. The model
chooses *what to say* and *which tool to call*; the service decides *what is true*:

- `create_reservation` / `modify_reservation` re-validate and re-allocate tables
  **inside the write transaction** — a prior `check_availability` is informative,
  never a lock. `UNIQUE(table_id, date, time)` + the partial unique index are the
  final backstop.
- `confirmation_code` in the response is set **only** from a `create_reservation`
  that actually succeeded on that turn — the model cannot mint one.
- **Cancellation gate (server-enforced, session-bound).** Cancelling is two-step:
  the first `cancel_reservation` call **stages** a pending cancellation and returns
  `confirmation_required` with the reservation summary; it executes only when a
  matching, un-expired pending cancel exists **and** the current raw user turn is an
  explicit affirmative on a *later* turn. A model "confirmed=true" flag is never
  sufficient; a vague "okay", a topic change, or a same-turn repeat cannot cancel.
- **Idempotency.** Each turn has a server-generated op scope; a repeated `create` /
  `modify` / `cancel` within a turn returns the original result instead of acting
  twice. If the post-commit model call fails, the committed result is returned via a
  **deterministic** message — the mutation is never retried.
- Tool arguments are validated through typed schemas (unknown tool, malformed JSON,
  extra/missing fields, bad formats are all rejected as safe structured errors); the
  model sees phone numbers only **masked**, and never raw exceptions, SQL, or paths.

### Session context

Conversation state lives **server-side** (in-memory, keyed by the `bv_session`
cookie); the app does not depend on OpenAI-hosted state (`store=false`). Each turn
sends a bounded recent transcript plus the compact session snapshot, capped by
`OPENAI_MAX_HISTORY_MESSAGES`. Two sessions never share transcript, draft, pending
action, or response id.

### Missing / invalid key & errors

- **No key:** the server still starts; `GET /health` reports
  `{"status":"degraded","agent_ready":false,"reason":"missing_api_key", ...}` (no
  secret), and `POST /chat` returns `503` with an actionable message — it never
  silently falls back to the rule-based engine.
- **Invalid key / timeout / rate limit / network / 5xx:** the guest gets a safe
  retry message while the session transcript and draft are preserved; a sanitized
  technical reason is logged (the key is never logged).

### Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `/chat` returns `503`, `/health` shows `missing_api_key` | `OPENAI_API_KEY` not set — add it to `.env` and restart. |
| "authentication failed" in logs | Invalid/revoked key, or wrong org/project — re-issue at platform.openai.com. |
| "rate limit" replies | You're hitting your account's RPM/TPM — slow down or raise limits. |
| Model-access / `bad_request` errors | Your account may not have access to `OPENAI_MODEL`; pick a model you can use (e.g. `OPENAI_MODEL=gpt-5.5`). |
| Replies feel slow | Lower latency with `OPENAI_REASONING_EFFORT=` (blank) and/or a smaller `OPENAI_MAX_OUTPUT_TOKENS`. |

> **Cost:** every chat turn makes one or more OpenAI API calls and is billed per
> token. Watch usage on your OpenAI dashboard.

---

## Reservation tools (agent capabilities)

All five tools are typed, log a masked structured line on invocation + outcome
(phone shown as `***-**NN`; notes/chat text never logged), and are unit-tested
for success and every failure path.

| Tool | Contract |
|---|---|
| `check_availability(date, time, party_size, exclude_confirmation_code=None)` | Returns `{available, date, time, party_size, alternatives[]}`. Alternatives are **real allocatable** same-date slots within **±90 min**, sorted by distance (earlier-first tie-break), never invented, never the requested slot. `exclude_confirmation_code` frees that reservation's own tables (used by modify). |
| `create_reservation(date, time, party_size, guest_name, phone, notes="")` | Re-validates and **re-allocates inside the write transaction**; never trusts a prior availability check. |
| `get_reservation(confirmation_code)` | Case-insensitive lookup → the 9-key reservation dict or `None`. |
| `modify_reservation(confirmation_code, changes)` | Validates the merged result and releases/reallocates atomically; any failure leaves the original reservation **and its table assignments exactly unchanged**. |
| `cancel_reservation(confirmation_code)` | Marks cancelled and releases tables in one transaction; a second cancel returns `already_cancelled` with no corruption. |

`error_code` is one of: `validation_error`, `unavailable`, `duplicate_guest_date`,
`not_found`, `already_cancelled`, `conflict`.

A `lookup_by_name_and_date(name, date)` helper supports modify/cancel-by-name;
if it is not unique the agent asks for the confirmation code or phone.

The OpenAI agent reaches these capabilities through **six strict function tools**
(`check_availability`, `create_reservation`, `get_reservation`,
`find_reservations` — the name+date lookup, `modify_reservation`,
`cancel_reservation`). Every tool is `strict: true` with
`additionalProperties: false`, every property required (optional values nullable),
dates as `YYYY-MM-DD` and times as 24-hour `HH:MM` — and **all** of it is
re-validated in the service layer. No SQL, shell, filesystem, or web tool is ever
exposed to the model.

### No-double-booking strategy

Availability is computed from **actual free tables**, never `44 − sum(party_size)`.
Every write opens `BEGIN IMMEDIATE`, re-reads free tables and re-allocates inside
the transaction, and commits atomically. Two defenses back this up: a
`UNIQUE(table_id, date, time)` constraint on assignments and a partial unique
index `ON reservations(date, phone_normalized) WHERE status='confirmed'` (BR-8).
Integrity errors are translated to friendly domain errors, never HTTP 500. A
concurrency test runs two competing threads for the last feasible table
combination and asserts **exactly one** winner with no duplicate assignment.

### Table-allocation algorithm

Over the free tables for a slot, the allocator enumerates feasible combinations
(total capacity ≥ party) and picks by, in order: **least unused capacity → fewest
tables → preserve scarce large tables → stable table-id order**. Tables may be
combined (covering parties of 7–8). It returns no allocation when nothing fits.
The same allocator powers `check_availability` and the committed write.

---

## Seed data & demo utilities

On first DB creation the store seeds the exact inventory — **4×2-top, 6×4-top,
2×6-top** (ids `T2-01..04`, `T4-01..06`, `T6-01..02`; 44 reservable seats/slot) —
and one reservation **`BV-DEMO`** for **tomorrow at 19:00**, party 4, *Alex
Rivera*, `555-0123`, confirmed, with a real table assignment. Seeding is
idempotent and never resurrects a modified/cancelled `BV-DEMO`.

```bash
# reset the DB to the clean initial seed state
.venv/Scripts/python.exe scripts/reset_demo_data.py

# fill a slot so US-2 alternatives can be demoed (default: tomorrow 19:00)
.venv/Scripts/python.exe scripts/seed_busy_slot.py --date 2026-06-20 --time 20:00

# list reservations (optionally --date YYYY-MM-DD) with assigned tables
.venv/Scripts/python.exe scripts/list_reservations.py
```

There is **no** destructive reset endpoint in the web app — resets are local CLI
only.

### Restaurant-side admin CLI (ST-3 — staff only, never in guest chat)

```bash
.venv/Scripts/python.exe scripts/admin.py list --date 2026-06-20      # reservations + tables for a date
.venv/Scripts/python.exe scripts/admin.py block --date 2026-06-20 --time 19:00 --reason "private event"
.venv/Scripts/python.exe scripts/admin.py blocks                      # active blocks
.venv/Scripts/python.exe scripts/admin.py unblock --date 2026-06-20 --time 19:00
.venv/Scripts/python.exe scripts/admin.py waitlist --date 2026-06-20  # waitlist entries
```

A **blocked slot** participates in availability inside the same write
transactions: it is unavailable to new bookings, filtered out of alternatives,
and refused on create/modify. Blocking a slot that already has reservations only
prevents *new* bookings.

---

## Requirement traceability

### User stories

| Story | Where | Verified by |
|---|---|---|
| **US-1** Book a table | `agent.py` booking flow → `tools.create_reservation` | `test_agent.py`, `test_e2e.py`, real browser (BV-VSZG) |
| **US-2** Alternatives when unavailable | `reservation_service._compute_alternatives` (±90 min, real) | `test_allocation.py`, `test_reservation_tools.py`, live demo via `seed_busy_slot.py` |
| **US-3** Modify a reservation | `agent.py` modify flow → `tools.modify_reservation` (excludes self) | `test_agent.py`, `test_reservation_tools.py` (rollback-safe), live curl |
| **US-4** Cancel a reservation | `agent.py` cancel flow (explicit confirm) → `tools.cancel_reservation` | `test_agent.py`, `test_e2e.py`, live curl (confirm + decline) |
| **US-5** Special requests | `parsing.extract_notes` + "I'll note that…" phrasing | `test_agent.py`, `test_integration_fixes.py`, real browser |
| **US-6** Refuse out-of-scope | `agent.py` out-of-scope detection + call-the-restaurant redirect | `test_agent.py`, live browser/curl |

### Business rules

| Rule | Enforcement |
|---|---|
| **BR-1** Tue–Sun, 17:00–22:00; closed Monday | `reservation_service.validate_slot` (Monday rejected) |
| **BR-2** 30-minute slots | `validate_slot` (minute ∈ {0,30}) |
| **BR-3** Max party 8 (larger → call) | `validate_slot` + agent redirect |
| **BR-4** Min party 1 | `validate_slot` |
| **BR-5** No past times | `validate_slot` vs restaurant-local clock |
| **BR-6** ≤ 60 days ahead (60 ok, 61 no) | `validate_slot` |
| **BR-7** Finite slot capacity | allocator over the 12-table inventory |
| **BR-8** One reservation per guest per date | normalized-phone + date check **and** partial unique index |
| **BR-9** Unique, human-readable codes (`BV-XXXX`) | `generate_code` (confusable-free alphabet, collision retry) + PK |

Valid start times are 17:00–21:30 inclusive (22:00 is closing, not bookable).

---

## Assumptions (ambiguity resolutions)

1. **Reservable capacity** = the §8 inventory (4×2 + 6×4 + 2×6 = 44 seats/slot);
   the "60-seat" figure is total physical capacity, 16 seats not in the pool.
2. **Tables may be combined** (covers parties of 7–8); a table belongs to at most
   one confirmed reservation per slot.
3. **Independent 30-minute slots** — a reservation occupies exactly its slot (no
   multi-hour dining duration modelled).
4. **22:00 is closing**, so valid start times are 17:00–21:30.
5. **Date window:** today is allowed only if still in the future; exactly +60 days
   allowed; +61 rejected.
6. **Timezone** is `RESTAURANT_TIMEZONE` (default `America/Chicago`), tz-aware,
   never hard-coded.
7. **Relative dates:** `today`, `tomorrow`, explicit dates, weekday names, and
   `next <weekday>` resolve in the restaurant timezone. **Bare `Friday`** = the
   nearest upcoming Friday (today if today is Friday); **`next Friday`** = the
   Friday of the following week. The resolved full date is echoed before booking.
8. **Mid-flow corrections** update the draft in place, discard stale availability,
   and revalidate — no restart.
9. **Guest identity (BR-8)** = normalized phone + date (one confirmed reservation
   per guest per date); display phone preserved. Name+date is a lookup fallback;
   if not unique the agent asks for code/phone.
10. **Input credibility:** structure only — a non-blank name and a phone with
    enough digits; guests are never accused of using fake info.
11. **Alternatives:** at least two within ±90 min when two truly exist; near
    boundaries/full days, every real alternative and never an invented one.
12. **Seed timing:** `BV-DEMO` for tomorrow 19:00 on a fresh DB; existing DBs are
    not silently reset; a cancelled/modified `BV-DEMO` is not resurrected.
13. **Special requests** are stored verbatim (after length/safety checks) and
    phrased as "I'll note that…", never a guarantee. The note captures only the
    request clause — contact details/booking mechanics in the same message are
    stripped out.
14. **Restaurant contact:** no number is invented — the agent says "please call
    the restaurant directly".

Additional: **Python 3.10** target (no 3.11-only syntax); on Windows, `tzdata`
provides the IANA timezone database for `zoneinfo`.

---

## Conversational understanding (terse replies)

Free-form natural-language understanding is now the **OpenAI model's** job (it
handles out-of-order details, corrections, and casual phrasing directly). The
hand-written parsers below are **retained** for deterministic server-side use —
e.g. the affirmative check that gates cancellation, and date/time/party validation
— and they still document the breadth of inputs the system understands:

- **Party size:** `2`, `two`, `a couple`, `the two of us`, `just me`, `4 of us`,
  `party of 6`. Parties over 8 are redirected to call (BR-3).
- **Date:** `tomorrow`, `tonight`, `tmrw`, `friday`, `next friday`, `June 21`,
  `6/21`, `2026-06-21`.
- **Time:** `7` (→ 7:00 PM at the time step), `7pm`, `7:30`, `seven thirty`,
  `half past seven`, `quarter to eight`, `7 o'clock`, `7ish`, `19:00`.
- **Name:** `John`, `john` (title-cased to `John`), `Pat Lee`, `O'Brien`.
- **Yes / No:** `y`, `ya`, `yep`, `sure`, `ok`, `go`, `book it` / `n`, `nah`,
  `nope`, `keep it`.
- **Alternatives:** `the early one`, `later`, `the 7:30 one`, `second`, `1`.

A bare `7` means *party size* at the "how many?" step and *7:00 PM* at the
"what time?" step; a time given at the party step (e.g. `7pm`) is captured as the
time without being mistaken for a count. Covered by `tests/test_simple_responses.py`.

### Human-like response pacing

To feel less robotic, the server waits briefly before each reply (the UI shows
its animated "typing…" indicator during the pause). The delay models a short
thinking pause plus per-character typing time with random jitter, clamped to
**0.5–1.8 s** — short prompts come back in well under a second, longer replies
take a touch longer. It is computed in `compute_response_delay()`
(`app/main.py`), configurable via `BV_RESPONSE_DELAY*` env vars, applied only on
the live server (never in tests, so the suite stays fast), and covered by
`tests/test_response_delay.py`. Set `BV_RESPONSE_DELAY=0` to turn it off.

## Session behavior

Each browser tab gets a `bv_session` cookie minted on first `POST /chat`
(`HttpOnly`, `SameSite=Lax`; `Secure` only under HTTPS so localhost works). The
agent's dialogue state is an in-memory dict keyed by session id; two sessions
never share state. Confirmed reservations persist to SQLite and survive a server
restart. In-flight (unconfirmed) dialogues are intentionally not persisted across
a restart in this phase; the browser keeps a `sessionStorage` transcript so a
refresh preserves the visible history.

---

## Verification performed

- **Automated:** `pytest -q` → **393 passed, 1 skipped** (business rules,
  allocation, tools, concurrency, the retained agent's conversation matrix, API,
  e2e, the shared seam-contract fixture with 5 adversarial cases, integration
  regressions, **and the OpenAI suites** — config, strict tool schema, dispatcher
  + cancel gate + idempotency, the orchestration tool loop, and the HTTP contract —
  all run against a fake OpenAI client with no network or key).
- **Live OpenAI (real API, `gpt-5.4-mini`):** verified end-to-end through the
  production orchestrator — a booking happy path (real confirmation code persisted),
  an unavailable-slot path offering only **real** alternatives, cancellation of
  `BV-DEMO` requiring explicit confirmation (staged first, executed only after a
  "yes"), and an out-of-scope refusal. Also smoke-tested over HTTP against a running
  `uvicorn` server (`/health` ready, `/chat` booked a table). The throwaway/local DB
  used for these checks was reset afterward.
- **Real browser (Chrome):** loaded the UI; completed a multi-entity booking
  ("Table for 4 next Friday at 7pm, name is David Okafor, phone 555-3030, quiet
  table for a birthday please") → `next Friday` resolved to **June 26**, phone
  restated in the summary, notes cleanly captured as just the request, and the
  confirmation code rendered as a distinct badge (**BV-VSZG**). Out-of-scope,
  modify, and cancel-with-confirmation (and a declined cancel) were verified
  against the live server.
- **Data integrity (live DB):** zero duplicate `(table_id, date, time)`
  assignments; every confirmed reservation has a feasible table; cancelled
  reservations hold no tables; reservations survive a stop/restart.

> **Environment note:** the bundled Chrome automation runs in a separate network
> namespace from the host, so it cannot reach the host loopback `127.0.0.1:8000`.
> For the browser verification the server was bound to `0.0.0.0` and reached via
> the host LAN IP. For normal local use, `127.0.0.1:8000` is correct.

---

## Known gaps

- **An OpenAI API key is required** to chat (the deterministic engine is no longer
  the production path). Without a key the UI and `/health` load but `/chat` returns
  `503`. API usage is billable.
- In-flight (unconfirmed) conversation state is in-memory and lost on server
  restart (confirmed reservations persist). A production system would serialize
  sessions; it also means the cancellation pending-gate is per-process.
- Replies depend on a live OpenAI call, so latency and exact wording vary, and a
  transient API error yields a safe retry message rather than a completed turn.
  Reservation **correctness** never depends on the model — it's enforced by the
  transactional service and the server-side gates.
- No real email/SMS — confirmation is shown in chat and logged to the console.
## Stretch goals

| # | Goal | Status |
|---|---|---|
| **ST-1** | Waitlist when fully booked | **Implemented.** When a slot is unavailable with no nearby alternatives (or the guest declines them), the agent offers the waitlist and records an entry on explicit confirmation; it is clearly *not* a reservation, and a hypothetical notification is logged (no real SMS). |
| **ST-3** | Restaurant-side admin commands | **Implemented.** `scripts/admin.py` (`list`, `block`, `unblock`, `blocks`, `waitlist`) — a separate staff CLI; blocking participates in availability transactions. |
| **ST-6** | Mobile-responsive polish | **Implemented** in the core UI (usable at 320px width). |
| **ST-5** | Streaming responses | Not implemented. Next step: add an SSE endpoint alongside `POST /chat` and progressive rendering in `app.js`, keeping the non-streaming path as fallback. |
| **ST-4** | Cross-session returning-guest memory | Not implemented. Next step: after a guest supplies a known normalized phone, offer to reuse the stored name (never reveal details before the phone is given). |
| **ST-2** | Recurring reservations | Not implemented. Next step: preview all occurrences + availability, then create the bounded series atomically (all-or-none). |

The unimplemented stretch goals are honest future work (not stubs); each is
additive to the existing tool layer and leaves core integrity untouched.
