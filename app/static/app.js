/* =========================================================================
   Bella Vista — Reservation Assistant (frontend)

   Architecture
   ------------
   - transcript      : append-only render of the real session transcript
   - structured cards : rendered from server `metadata.state.card` ONLY
                        (authoritative state, never scraped from prose)
   - details pane    : rendered from `metadata.state.details`
   - persistence     : transcript + last state mirrored to sessionStorage so a
                        refresh restores the visible session (server cookie keeps
                        the dialogue state independently)

   Safety
   ------
   - all message/card text is written via textContent / createElement, never
     innerHTML, so untrusted content can never be injected as markup.
   ========================================================================= */
(function () {
  "use strict";

  // ----------------------------------------------------------------------- //
  // DOM references                                                          //
  // ----------------------------------------------------------------------- //
  const $ = (id) => document.getElementById(id);
  const transcript = $("transcript");
  const transcriptWrap = transcript.parentElement;
  const typing = $("typing");
  const composer = $("composer");
  const input = $("message-input");
  const sendBtn = $("send-button");
  const quickReplies = $("quick-replies");
  const jumpLatest = $("jump-latest");
  const live = $("live");
  const liveStatus = $("live-status");
  const scrim = $("scrim");
  const statusText = $("status-text");
  const statusDot = $("status-dot");
  const shortcutsPane = $("shortcuts-pane");
  const detailsPane = $("details-pane");

  // ----------------------------------------------------------------------- //
  // Constants & state                                                       //
  // ----------------------------------------------------------------------- //
  const STORAGE_MSGS = "bv_transcript_v2";
  const STORAGE_STATE = "bv_state_v2";
  const WELCOME =
    "Welcome to Bella Vista. I can help you book, change, or cancel a reservation. " +
    "How can I help you today?";
  const WELCOME_REPLIES = [
    { label: "Book a table", send: "Book a table" },
    { label: "Change a reservation", send: "I'd like to change a reservation" },
    { label: "Cancel a reservation", send: "I'd like to cancel a reservation" },
    { label: "Restaurant hours", info: true },
  ];

  const WORKFLOW = {
    ready: ["Ready to help", "green"],
    collecting: ["Collecting details", "navy"],
    checking: ["Checking availability", "navy"],
    action_required: ["Action required", "amber"],
    ready_to_confirm: ["Ready to confirm", "amber"],
    confirmed: ["Confirmed", "green"],
    changing: ["Changing reservation", "navy"],
    cancellation_pending: ["Cancellation pending", "amber"],
    cancelled: ["Cancelled", "red"],
    lookup: ["Looking it up", "navy"],
    error: ["Something went wrong", "red"],
  };

  let inFlight = false;
  let lastState = loadState();
  let msgLog = loadMsgs();
  let lastSpeaker = null; // for grouping
  let openPane = null; // "shortcuts" | "details" | null
  let lastTrigger = null; // element to restore focus to
  let stickToBottom = true;

  // ----------------------------------------------------------------------- //
  // Persistence                                                             //
  // ----------------------------------------------------------------------- //
  function loadMsgs() {
    try { return JSON.parse(sessionStorage.getItem(STORAGE_MSGS)) || []; }
    catch (_) { return []; }
  }
  function saveMsgs() {
    try { sessionStorage.setItem(STORAGE_MSGS, JSON.stringify(msgLog)); } catch (_) {}
  }
  function loadState() {
    try { return JSON.parse(sessionStorage.getItem(STORAGE_STATE)) || null; }
    catch (_) { return null; }
  }
  function saveState() {
    try { sessionStorage.setItem(STORAGE_STATE, JSON.stringify(lastState)); } catch (_) {}
  }

  let idSeq = msgLog.reduce((m, x) => Math.max(m, x.n || 0), 0);
  function nextId() { idSeq += 1; return "m" + idSeq; }

  // ----------------------------------------------------------------------- //
  // Small DOM helpers                                                       //
  // ----------------------------------------------------------------------- //
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function icon(paths) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "ico");
    svg.setAttribute("aria-hidden", "true");
    paths.forEach((d) => {
      const p = document.createElementNS(ns, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    });
    return svg;
  }
  const ICONS = {
    check: ["M5 13l4 4 10-11"],
    clock: ["M12 7v5l3 2"],
    x: ["M6 6l12 12M18 6 6 18"],
    cal: ["M4 8h16M4 8V6h16v2M4 8v11h16V8", "M9 12h6"],
    copy: ["M9 9h11v11H9z", "M5 15V5a2 2 0 0 1 2-2h8"],
    alert: ["M12 8v5", "M12 16h.01", "M12 3l9 16H3z"],
    info: ["M12 8h.01", "M11 12h1v5h1", "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z"],
  };

  // ----------------------------------------------------------------------- //
  // Scroll handling                                                         //
  // ----------------------------------------------------------------------- //
  function nearBottom() {
    return transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 90;
  }
  function scrollToBottom(force) {
    if (force || stickToBottom) {
      transcript.scrollTop = transcript.scrollHeight;
      jumpLatest.hidden = true;
    }
  }
  transcript.addEventListener("scroll", function () {
    stickToBottom = nearBottom();
    jumpLatest.hidden = stickToBottom;
  });
  jumpLatest.addEventListener("click", function () {
    stickToBottom = true;
    scrollToBottom(true);
    input.focus();
  });

  // ----------------------------------------------------------------------- //
  // Rendering: messages                                                     //
  // ----------------------------------------------------------------------- //
  function avatar(cls) {
    const a = el("span", "msg-avatar " + (cls || ""));
    if (!cls || cls.indexOf("spacer") === -1) a.textContent = "BV";
    return a;
  }

  function cleanReply(text) {
    // Strip lightweight markdown emphasis markers that the engine emits around
    // confirmation codes; the code is shown prominently in the card + panel.
    return String(text == null ? "" : text).replace(/\*\*/g, "");
  }

  function renderMessage(entry, opts) {
    opts = opts || {};
    const grouped = lastSpeaker === entry.role;
    const row = el("li", "msg " + entry.role + (grouped ? " grouped" : ""));
    row.dataset.id = entry.id;
    if (entry.failed) row.classList.add("failed");

    if (entry.role === "agent") {
      row.appendChild(grouped ? avatar("spacer") : avatar());
    }

    const col = el("div", "msg-col");
    const bubble = el("div", "bubble");
    bubble.textContent = cleanReply(entry.text);
    col.appendChild(bubble);

    if (!grouped || entry.role === "guest") {
      const time = el("div", "msg-time", entry.ts || "");
      col.appendChild(time);
    }
    row.appendChild(col);

    if (entry.role === "guest") {
      // no avatar on guest side (compact)
    }

    transcript.appendChild(row);
    lastSpeaker = entry.role;

    // Failed guest message gets an inline retry control
    if (entry.failed && entry.role === "guest") {
      attachRetry(entry);
    }
    return row;
  }

  function dateDivider() {
    const li = el("li");
    li.appendChild(el("span", "date-divider", "Today"));
    transcript.appendChild(li);
  }

  function announce(text) {
    live.textContent = "";
    setTimeout(function () { live.textContent = text; }, 60);
  }

  // ----------------------------------------------------------------------- //
  // Rendering: structured cards (from authoritative state only)             //
  // ----------------------------------------------------------------------- //
  function kvList(pairs) {
    const dl = el("dl", "kv");
    pairs.forEach(function (p) {
      if (p == null) return;
      const val = p[1];
      if (val == null || val === "") return;
      const row = document.createDocumentFragment();
      const dt = el("dt", null, p[0]);
      const dd = el("dd", p[2] ? "change" : null);
      if (p.was != null && p.was !== val) {
        const was = el("span", "was", String(p.was));
        dd.appendChild(was);
      }
      dd.appendChild(document.createTextNode(String(val)));
      row.appendChild(dt); row.appendChild(dd);
      dl.appendChild(row);
    });
    return dl;
  }

  function actionBtn(label, sendText, variant) {
    const b = el("button", "btn " + (variant || "btn-soft"), label);
    b.type = "button";
    b.dataset.send = sendText;
    return b;
  }

  function codeCallout(code) {
    const wrap = el("div", "code-callout");
    const labelWrap = el("div");
    labelWrap.appendChild(el("div", "code-label", "Confirmation code"));
    const c = el("code", null, code); c.tabIndex = 0;
    labelWrap.appendChild(c);
    wrap.appendChild(labelWrap);
    const copy = el("button", "btn btn-copy");
    copy.type = "button";
    copy.setAttribute("aria-label", "Copy confirmation code " + code);
    copy.appendChild(icon(ICONS.copy));
    copy.appendChild(el("span", "btn-label", "Copy"));
    copy.addEventListener("click", function () { copyCode(code, copy); });
    wrap.appendChild(copy);
    return wrap;
  }

  function rsvPairs(r, includeName) {
    const out = [
      ["Date", r.date_display],
      ["Time", r.time_display],
      ["Party", r.party_size ? r.party_size + (r.party_size === 1 ? " guest" : " guests") : null],
    ];
    if (includeName) {
      out.push(["Name", r.guest_name]);
      out.push(["Phone", r.phone]);
    }
    return out;
  }

  function buildCard(card) {
    const root = el("div", "card");
    function head(title, tagText, tagCls, iconPaths) {
      const h = el("div", "card-head");
      if (iconPaths) h.appendChild(icon(iconPaths));
      h.appendChild(el("span", null, title));
      if (tagText) h.appendChild(el("span", "tag " + tagCls, tagText));
      root.appendChild(h);
      return h;
    }
    function body() { const b = el("div", "card-body"); root.appendChild(b); return b; }
    function actions() { const a = el("div", "card-actions"); root.appendChild(a); return a; }
    const r = card.reservation || {};

    switch (card.type) {
      case "availability": {
        head("Availability", "Available", "tag-ok", ICONS.check);
        const b = body();
        b.appendChild(kvList([
          ["Date", card.date_display],
          ["Time", card.time_display],
          ["Party", card.party_size ? card.party_size + " guests" : null],
        ]));
        b.appendChild(el("p", "card-note", "That slot is open — let's finish your details."));
        break;
      }
      case "alternatives": {
        head("Requested time is full", "Choose a time", "tag-no", ICONS.clock);
        const b = body();
        b.appendChild(kvList([
          ["Date", card.date_display],
          ["Requested", card.time_display],
          ["Party", card.party_size ? card.party_size + " guests" : null],
        ]));
        b.appendChild(el("p", "card-note", "Nearby alternatives:"));
        const grid = el("div", "alt-grid");
        (card.alternatives || []).forEach(function (a) {
          const btn = el("button", "alt-btn", a.time_display);
          btn.type = "button";
          btn.dataset.send = a.time_display;
          grid.appendChild(btn);
        });
        root.appendChild(grid);
        break;
      }
      case "review": {
        const isMod = card.mode === "modify";
        head(isMod ? "Review your changes" : "Review your reservation", "Please confirm", "tag-info", ICONS.info);
        const b = body();
        if (isMod) {
          const before = card.before || {};
          const changed = card.changed || [];
          const pairs = [];
          const map = { date: ["Date", "date_display"], time: ["Time", "time_display"],
            party_size: ["Party", "party_size"], guest_name: ["Name", "guest_name"],
            phone: ["Phone", "phone"], notes: ["Notes", "notes"] };
          ["date", "time", "party_size", "guest_name", "phone", "notes"].forEach(function (k) {
            if (changed.indexOf(k) === -1) return;
            const m = map[k];
            const pair = [m[0], r[m[1]], true];
            pair.was = before[m[1]];
            pairs.push(pair);
          });
          if (card.code) pairs.push(["Code", card.code]);
          b.appendChild(kvList(pairs));
        } else {
          b.appendChild(kvList(rsvPairs(r, true).concat([["Notes", r.notes]])));
        }
        const a = actions();
        a.appendChild(actionBtn(isMod ? "Confirm changes" : "Confirm reservation", "yes", "btn-primary"));
        a.appendChild(actionBtn(isMod ? "Keep as is" : "Make a change", "no", "btn-ghost"));
        break;
      }
      case "confirmation": {
        root.classList.add("success");
        head("Reservation confirmed", "Confirmed", "tag-ok", ICONS.check);
        const b = body();
        b.appendChild(kvList(rsvPairs(r, true)));
        if (r.confirmation_code) b.appendChild(codeCallout(r.confirmation_code));
        b.appendChild(el("p", "card-note", "Any preferences are noted as requests, not guarantees."));
        break;
      }
      case "modification": {
        root.classList.add("success");
        head("Reservation updated", "Updated", "tag-ok", ICONS.check);
        const b = body();
        b.appendChild(kvList(rsvPairs(r, true)));
        if (r.confirmation_code) b.appendChild(el("p", "card-note", "Confirmation code " + r.confirmation_code + " is unchanged."));
        break;
      }
      case "cancellation_pending": {
        root.classList.add("warn");
        head("Confirm cancellation", "Action needed", "tag-wait", ICONS.alert);
        const b = body();
        b.appendChild(kvList(rsvPairs(r, true).concat([["Code", r.confirmation_code]])));
        const a = actions();
        a.appendChild(actionBtn("Keep reservation", "no", "btn-ghost"));
        a.appendChild(actionBtn("Confirm cancellation", "yes", "btn-danger-soft"));
        break;
      }
      case "cancellation_done": {
        head("Reservation cancelled", "Cancelled", "tag-no", ICONS.x);
        const b = body();
        b.appendChild(kvList(rsvPairs(r, true).concat([["Code", r.confirmation_code]])));
        const a = actions();
        a.appendChild(actionBtn("Book another table", "Book a table", "btn-soft"));
        break;
      }
      case "waitlist_offer": {
        root.classList.add("warn");
        head("Join the waitlist?", "Not confirmed", "tag-wait", ICONS.clock);
        const b = body();
        b.appendChild(kvList([
          ["Date", card.date_display], ["Time", card.time_display],
          ["Party", card.party_size ? card.party_size + " guests" : null],
        ]));
        b.appendChild(el("p", "card-note", "A waitlist spot is not a confirmed reservation — we'll contact you if one opens up."));
        const a = actions();
        a.appendChild(actionBtn("Join waitlist", "yes", "btn-primary"));
        a.appendChild(actionBtn("No thanks", "no", "btn-ghost"));
        break;
      }
      case "waitlist": {
        head("Added to the waitlist", "Not confirmed", "tag-wait", ICONS.clock);
        const b = body();
        b.appendChild(kvList([
          ["Date", card.date_display], ["Time", card.time_display],
          ["Party", card.party_size ? card.party_size + " guests" : null],
          ["Name", card.guest_name],
        ]));
        b.appendChild(el("p", "card-note", "This is not a confirmed reservation. We'll reach out if a spot opens up."));
        break;
      }
      case "lookup": {
        head("Reservation found", "Found", "tag-info", ICONS.info);
        const b = body();
        b.appendChild(kvList(rsvPairs(r, true).concat([
          ["Code", r.confirmation_code],
          ["Status", r.status ? cap(r.status) : null],
        ])));
        if (r.status === "confirmed") {
          const a = actions();
          a.appendChild(actionBtn("Modify", "I'd like to change reservation " + r.confirmation_code, "btn-soft"));
          a.appendChild(actionBtn("Cancel", "Please cancel reservation " + r.confirmation_code, "btn-danger-soft"));
        }
        break;
      }
      default:
        return null;
    }
    return root;
  }

  function renderCard(card) {
    if (!card) return;
    // Freeze the previous interactive card.
    const prev = transcript.querySelector(".card:not(.stale)");
    if (prev) markStale(prev);
    const node = buildCard(card);
    if (!node) return;
    const li = el("li", "msg agent card-row");
    li.appendChild(avatar("spacer"));
    li.appendChild(node);
    transcript.appendChild(li);
    lastSpeaker = "agent";
  }
  function markStale(cardEl) {
    cardEl.classList.add("stale");
    cardEl.querySelectorAll("button").forEach(function (b) {
      b.disabled = true; b.setAttribute("aria-disabled", "true");
    });
  }

  function cap(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }

  // ----------------------------------------------------------------------- //
  // Details pane + status + progress                                        //
  // ----------------------------------------------------------------------- //
  function setStatus(workflow, processing) {
    const map = WORKFLOW[workflow] || WORKFLOW.ready;
    if (processing) {
      statusText.textContent = "Working…";
      statusDot.dataset.tone = "navy";
      transcript.setAttribute("aria-busy", "true");
    } else {
      statusText.textContent = map[0];
      statusDot.dataset.tone = map[1] === "green" ? "" : map[1];
      transcript.removeAttribute("aria-busy");
    }
    const badge = $("details-status");
    badge.textContent = processing ? "Working…" : map[0];
    badge.dataset.status = processing ? "checking" : workflow;
  }

  function setText(id, val) { const n = $(id); n.textContent = (val == null || val === "") ? "—" : val; }

  function renderDetails(state) {
    const d = state && state.details;
    const empty = $("details-empty");
    const filled = $("details-filled");
    const actions = $("details-actions");

    if (!d || (!d.date && !d.time && !d.party_size && !d.guest_name && !d.confirmation_code)) {
      empty.hidden = false; filled.hidden = true; actions.hidden = true;
      renderProgress(state);
      return;
    }
    empty.hidden = true; filled.hidden = false;

    setText("d-date", d.date_display);
    setText("d-time", d.time_display);
    setText("d-party", d.party_size ? d.party_size + (d.party_size === 1 ? " guest" : " guests") : null);
    setText("d-name", d.guest_name);
    setText("d-phone", d.phone);

    // Special requests
    const reqSec = $("d-requests-section");
    const reqWrap = $("d-requests");
    reqWrap.textContent = "";
    if (d.notes && d.notes.trim()) {
      reqSec.hidden = false;
      d.notes.split(/[,;]+/).map(function (s) { return s.trim(); }).filter(Boolean)
        .forEach(function (t) { reqWrap.appendChild(el("span", "chip", t)); });
    } else {
      reqSec.hidden = true;
    }

    // Confirmation
    const confSec = $("d-confirm-section");
    if (d.confirmation_code) {
      confSec.hidden = false;
      $("d-code").textContent = d.confirmation_code;
      $("d-confirm-status").textContent = d.status ? "Status: " + cap(d.status) : "";
      const copyBtn = $("d-copy");
      copyBtn.onclick = function () { copyCode(d.confirmation_code, copyBtn); };
    } else {
      confSec.hidden = true;
    }

    // Session actions — only when we have a confirmed, active reservation
    const hasActive = d.confirmation_code && d.status === "confirmed";
    actions.hidden = !hasActive;
    if (hasActive) {
      $("d-modify").dataset.send = "I'd like to change reservation " + d.confirmation_code;
      $("d-cancel").dataset.send = "Please cancel reservation " + d.confirmation_code;
    }

    renderProgress(state);
  }

  function renderProgress(state) {
    const block = $("progress-block");
    const d = state && state.details;
    if (!state || state.intent !== "book" || !d) { block.hidden = true; return; }
    block.hidden = false;
    const fields = {
      party: d.party_size ? d.party_size + " guests" : null,
      date: d.date_display,
      time: d.time_display,
      guest_name: d.guest_name,
      phone: d.phone,
    };
    block.querySelectorAll("li").forEach(function (li) {
      const f = li.dataset.field;
      const v = fields[f];
      li.classList.toggle("is-done", !!v);
      li.querySelector(".prog-val").textContent = v || "—";
    });
  }

  // ----------------------------------------------------------------------- //
  // Copy code                                                               //
  // ----------------------------------------------------------------------- //
  function copyCode(code, btn) {
    function ok() {
      liveStatus.textContent = "Confirmation code " + code + " copied.";
      if (btn) {
        const lbl = btn.querySelector(".btn-label");
        if (lbl) { const old = lbl.textContent; lbl.textContent = "Copied"; setTimeout(function () { lbl.textContent = old; }, 1600); }
      }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(code).then(ok).catch(fallback);
    } else { fallback(); }
    function fallback() {
      const ta = el("textarea"); ta.value = code; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); ok(); } catch (_) {}
      document.body.removeChild(ta);
    }
  }

  // ----------------------------------------------------------------------- //
  // State application                                                       //
  // ----------------------------------------------------------------------- //
  function applyState(state) {
    if (!state) return;
    lastState = state;
    saveState();
    setStatus(state.workflow, false);
    renderDetails(state);
    captureSaved(state);
  }

  // ----------------------------------------------------------------------- //
  // Send / receive                                                          //
  // ----------------------------------------------------------------------- //
  function pushMessage(role, text, opts) {
    opts = opts || {};
    const entry = {
      id: nextId(), n: idSeq, role: role, text: text,
      ts: timestamp(), card: opts.card || null, failed: !!opts.failed,
    };
    msgLog.push(entry);
    saveMsgs();
    const wasStick = stickToBottom;
    renderMessage(entry);
    if (entry.card) renderCard(entry.card);
    if (role === "agent") announce(cleanReply(text));
    stickToBottom = wasStick || role === "guest";
    scrollToBottom(role === "guest");
    return entry;
  }

  function timestamp() {
    try {
      return new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    } catch (_) { return ""; }
  }

  function setBusy(busy) {
    inFlight = busy;
    input.disabled = busy;
    updateSendEnabled();
    typing.hidden = !busy;
    if (busy) { setStatus(lastState ? lastState.workflow : "ready", true); scrollToBottom(stickToBottom); }
  }

  function sendMessage(text) {
    const trimmed = (text || "").trim();
    if (!trimmed || inFlight) return;

    hideWelcomeReplies();
    pushMessage("guest", trimmed);
    input.value = "";
    autosize();
    setBusy(true);

    postChat(trimmed)
      .then(function (data) {
        const reply = data.reply || "";
        const state = data.metadata && data.metadata.state;
        const card = state && state.card;
        pushMessage("agent", reply, { card: card });
        applyState(state);
      })
      .catch(function (err) {
        markLastGuestFailed(trimmed);
        showErrorRow(err);
      })
      .finally(function () {
        setBusy(false);
        if (!isOverlayOpen() && !dialogOpen()) input.focus();
      });
  }

  function postChat(message) {
    return fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ message: message }),
    }).then(function (res) {
      if (!res.ok) {
        return res.json().then(
          function (b) { throw new Error(b.error || ("Server error " + res.status)); },
          function () { throw new Error("Server error " + res.status); }
        );
      }
      return res.json();
    });
  }

  function markLastGuestFailed(text) {
    for (let i = msgLog.length - 1; i >= 0; i--) {
      if (msgLog[i].role === "guest" && !msgLog[i].failed) {
        msgLog[i].failed = true; msgLog[i].failedText = text; saveMsgs();
        const row = transcript.querySelector('li[data-id="' + msgLog[i].id + '"]');
        if (row) { row.classList.add("failed"); attachRetry(msgLog[i]); }
        break;
      }
    }
  }

  function attachRetry(entry) {
    const row = transcript.querySelector('li[data-id="' + entry.id + '"]');
    if (!row || row.querySelector(".retry-inline")) return;
    const col = row.querySelector(".msg-col");
    const note = el("div", "msg-time", "Not sent");
    const btn = el("button", "retry-btn retry-inline", "Retry");
    btn.type = "button";
    btn.addEventListener("click", function () {
      entry.failed = false; saveMsgs();
      row.classList.remove("failed");
      note.remove();
      sendMessage(entry.failedText || entry.text);
    });
    note.appendChild(document.createTextNode(" · "));
    note.appendChild(btn);
    col.appendChild(note);
  }

  function showErrorRow(err) {
    const li = el("li");
    const row = el("div", "status-row is-error");
    row.setAttribute("role", "alert");
    row.appendChild(icon(ICONS.alert));
    let msg = "Something went wrong. Your message was not sent.";
    if (!navigator.onLine) msg = "You appear to be offline. Your message was not sent.";
    else if (err && err.message) msg = err.message + " Your message was not sent.";
    row.appendChild(el("span", null, msg));
    li.appendChild(row);
    transcript.appendChild(li);
    setStatus("error", false);
    scrollToBottom(stickToBottom);
  }

  // ----------------------------------------------------------------------- //
  // Welcome + quick replies                                                 //
  // ----------------------------------------------------------------------- //
  function renderWelcomeReplies() {
    quickReplies.textContent = "";
    WELCOME_REPLIES.forEach(function (r) {
      const b = el("button", "qr-btn", r.label);
      b.type = "button";
      if (r.info) b.addEventListener("click", showRestaurantInfo);
      else b.dataset.send = r.send;
      quickReplies.appendChild(b);
    });
    quickReplies.hidden = false;
  }
  function hideWelcomeReplies() { quickReplies.hidden = true; }

  function showRestaurantInfo() {
    if (window.matchMedia("(max-width: 899px)").matches) {
      openOverlay("details");
      const info = $("restaurant-info");
      setTimeout(function () { info.scrollIntoView({ block: "center" }); }, 220);
    } else {
      const basics = $("basics-block");
      basics.classList.remove("is-flash"); void basics.offsetWidth;
      basics.classList.add("is-flash");
      const info = $("restaurant-info");
      info.scrollIntoView({ block: "nearest" });
    }
    liveStatus.textContent = "Open Tuesday to Sunday, 5 to 10 PM. Closed Mondays. Online parties of 1 to 8.";
  }

  // ----------------------------------------------------------------------- //
  // Composer behavior                                                       //
  // ----------------------------------------------------------------------- //
  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 132) + "px";
  }
  function updateSendEnabled() {
    sendBtn.disabled = inFlight || input.value.trim().length === 0;
  }
  input.addEventListener("input", function () { autosize(); updateSendEnabled(); });
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage(input.value);
    }
  });
  composer.addEventListener("submit", function (e) { e.preventDefault(); sendMessage(input.value); });

  // Delegated data-send buttons (shortcuts, cards, details actions)
  document.addEventListener("click", function (e) {
    const t = e.target.closest("[data-send]");
    if (!t || t.disabled) return;
    const text = t.getAttribute("data-send");
    markShortcutSelected(t);
    if (isOverlayOpen()) closeOverlay();
    sendMessage(text);
  });

  function markShortcutSelected(t) {
    if (!t.classList.contains("shortcut")) return;
    document.querySelectorAll(".shortcut.is-selected").forEach(function (s) { s.classList.remove("is-selected"); });
    t.classList.add("is-selected");
  }

  // ----------------------------------------------------------------------- //
  // Rail / topbar actions                                                   //
  // ----------------------------------------------------------------------- //
  document.querySelectorAll("[data-rail]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const action = btn.dataset.rail;
      if (action === "chat") { input.focus(); scrollToBottom(true); }
      else if (action === "details") {
        if (window.matchMedia("(max-width: 899px)").matches) openOverlay("details", btn);
        else { detailsPane.focus(); detailsPane.scrollIntoView({ block: "nearest" }); }
      }
      else if (action === "saved") {
        switchTab("saved");
        if (window.matchMedia("(max-width: 1179px)").matches) openOverlay("shortcuts", btn);
        else { shortcutsPane.scrollIntoView({ block: "nearest" }); $("tab-saved").focus(); }
      }
      else if (action === "help") { sendMessage("What can I ask?"); }
      else if (action === "start-over") { handleStartOver(btn); }
    });
  });
  document.querySelectorAll("[data-open]").forEach(function (btn) {
    btn.addEventListener("click", function () { openOverlay(btn.dataset.open, btn); });
  });
  document.querySelectorAll("[data-close]").forEach(function (btn) {
    btn.addEventListener("click", function () { closeOverlay(); });
  });

  // ----------------------------------------------------------------------- //
  // Overlays (drawers / sheets)                                             //
  // ----------------------------------------------------------------------- //
  function paneEl(name) { return name === "shortcuts" ? shortcutsPane : detailsPane; }
  function isOverlayOpen() { return openPane !== null; }

  function openOverlay(name, trigger) {
    if (openPane) closeOverlay();
    openPane = name;
    lastTrigger = trigger || document.activeElement;
    const pane = paneEl(name);
    pane.classList.add("is-open");
    scrim.hidden = false;
    requestAnimationFrame(function () { scrim.classList.add("is-open"); });
    document.querySelectorAll('[data-open="' + name + '"]').forEach(function (b) { b.setAttribute("aria-expanded", "true"); });
    const focusTarget = pane.querySelector(".sheet-close") || pane;
    focusTarget.focus();
    document.addEventListener("keydown", onOverlayKey, true);
  }
  function closeOverlay() {
    if (!openPane) return;
    const pane = paneEl(openPane);
    pane.classList.remove("is-open");
    scrim.classList.remove("is-open");
    document.querySelectorAll('[data-open="' + openPane + '"]').forEach(function (b) { b.setAttribute("aria-expanded", "false"); });
    openPane = null;
    document.removeEventListener("keydown", onOverlayKey, true);
    // Let the scrim fade out before removing it from the box model.
    setTimeout(function () { if (!openPane) scrim.hidden = true; }, 200);
    if (lastTrigger && lastTrigger.focus) lastTrigger.focus();
  }
  function onOverlayKey(e) {
    if (e.key === "Escape") { e.preventDefault(); closeOverlay(); return; }
    if (e.key === "Tab") trapTab(e, paneEl(openPane));
  }
  scrim.addEventListener("click", closeOverlay);

  function focusables(container) {
    return Array.prototype.filter.call(
      container.querySelectorAll('a[href],button:not([disabled]),textarea,input,[tabindex]:not([tabindex="-1"])'),
      function (n) { return n.offsetParent !== null || n === document.activeElement; }
    );
  }
  function trapTab(e, container) {
    const f = focusables(container);
    if (!f.length) return;
    const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }

  // ----------------------------------------------------------------------- //
  // Start over (with confirmation when work would be lost)                  //
  // ----------------------------------------------------------------------- //
  const confirmBackdrop = $("confirm-backdrop");
  function dialogOpen() { return !confirmBackdrop.hidden; }

  function hasWorkInProgress() {
    if (lastState && lastState.intent) return true;
    if (lastState && lastState.details && (lastState.details.date || lastState.details.party_size || lastState.details.guest_name)) return true;
    return msgLog.some(function (m) { return m.role === "guest"; });
  }

  function handleStartOver(trigger) {
    if (isOverlayOpen()) closeOverlay();
    if (hasWorkInProgress()) openConfirm(trigger);
    else doReset();
  }

  let confirmTrigger = null;
  function openConfirm(trigger) {
    confirmTrigger = trigger || document.activeElement;
    confirmBackdrop.hidden = false;
    $("confirm-reset").focus();
    document.addEventListener("keydown", onConfirmKey, true);
  }
  function closeConfirm() {
    confirmBackdrop.hidden = true;
    document.removeEventListener("keydown", onConfirmKey, true);
    if (confirmTrigger && confirmTrigger.focus) confirmTrigger.focus();
  }
  function onConfirmKey(e) {
    if (e.key === "Escape") { e.preventDefault(); closeConfirm(); }
    else if (e.key === "Tab") trapTab(e, $("confirm-dialog"));
  }
  $("confirm-keep").addEventListener("click", closeConfirm);
  $("confirm-reset").addEventListener("click", function () { closeConfirm(); doReset(); });
  confirmBackdrop.addEventListener("click", function (e) { if (e.target === confirmBackdrop) closeConfirm(); });

  function doReset() {
    // Clear local view.
    msgLog = []; lastState = null; lastSpeaker = null;
    saveMsgs(); saveState();
    transcript.textContent = "";
    document.querySelectorAll(".shortcut.is-selected").forEach(function (s) { s.classList.remove("is-selected"); });
    // Reset server dialogue state (recognized by the engine's reset handler),
    // discard its reply, and re-render a clean welcome.
    postChat("start over")
      .then(function (data) { if (data.metadata && data.metadata.state) applyState(data.metadata.state); })
      .catch(function () {})
      .finally(function () {
        boot();
        input.focus();
      });
  }

  // ----------------------------------------------------------------------- //
  // Saved reservations tracker (localStorage — survives across sessions)    //
  // ----------------------------------------------------------------------- //
  const STORAGE_SAVED = "bv_my_reservations_v1";
  // Card types whose `reservation` reflects PERSISTED state (never a draft/
  // proposed value). Review cards are excluded so unconfirmed edits are not
  // recorded as if they were saved.
  const PERSIST_CARDS = {
    confirmation: 1, modification: 1, cancellation_done: 1,
    cancellation_pending: 1, lookup: 1,
  };
  let savedMap = loadSaved();

  function loadSaved() {
    try { return JSON.parse(localStorage.getItem(STORAGE_SAVED)) || {}; }
    catch (_) { return {}; }
  }
  function persistSaved() {
    try { localStorage.setItem(STORAGE_SAVED, JSON.stringify(savedMap)); } catch (_) {}
  }

  function captureSaved(state) {
    if (!state || !state.card) return;
    const c = state.card;
    if (!PERSIST_CARDS[c.type] || !c.reservation || !c.reservation.confirmation_code) return;
    upsertSaved(c.reservation);
  }

  function upsertSaved(r) {
    if (!r || !r.confirmation_code) return;
    const prev = savedMap[r.confirmation_code];
    savedMap[r.confirmation_code] = {
      code: r.confirmation_code,
      guest_name: r.guest_name || null,
      date: r.date || null,
      date_display: r.date_display || null,
      time: r.time || null,
      time_display: r.time_display || null,
      party_size: r.party_size || null,
      status: r.status || "confirmed",
      saved_at: prev ? prev.saved_at : Date.now(),
    };
    persistSaved();
    renderSaved();
  }

  function removeSaved(code) {
    delete savedMap[code];
    persistSaved();
    renderSaved();
    liveStatus.textContent = "Removed " + code + " from your saved list.";
  }

  function savedArray() {
    return Object.keys(savedMap).map(function (k) { return savedMap[k]; })
      .sort(function (a, b) {
        // cancelled sink to the bottom; otherwise by date+time ascending
        const ac = a.status === "cancelled" ? 1 : 0;
        const bc = b.status === "cancelled" ? 1 : 0;
        if (ac !== bc) return ac - bc;
        const ak = (a.date || "9999-99-99") + (a.time || "99:99");
        const bk = (b.date || "9999-99-99") + (b.time || "99:99");
        return ak < bk ? -1 : ak > bk ? 1 : 0;
      });
  }

  function renderSaved() {
    const list = $("saved-list");
    const arr = savedArray();
    const n = arr.length;
    list.textContent = "";
    $("saved-empty").hidden = n > 0;
    $("saved-note").hidden = n === 0;
    const count = $("saved-count");
    count.hidden = n === 0; count.textContent = String(n);
    $("rail-saved-badge").hidden = n === 0;
    arr.forEach(function (r) { list.appendChild(savedItem(r)); });
  }

  function savedItem(r) {
    const cancelled = r.status === "cancelled";
    const item = el("div", "saved-item" + (cancelled ? " is-cancelled" : ""));
    item.setAttribute("role", "listitem");
    item.dataset.code = r.code;

    const head = el("div", "saved-item-head");
    head.appendChild(el("code", "saved-code", r.code));
    const badge = el("span", "status-badge", cancelled ? "Cancelled" : "Confirmed");
    badge.dataset.status = cancelled ? "cancelled" : "confirmed";
    head.appendChild(badge);
    item.appendChild(head);

    item.appendChild(el("div", "saved-meta",
      (r.guest_name || "Reservation") + (r.party_size ? " · party of " + r.party_size : "")));
    item.appendChild(el("div", "saved-when",
      [r.date_display, r.time_display].filter(Boolean).join(" · ") || "—"));

    const actions = el("div", "saved-actions");
    actions.appendChild(actionBtn("View", r.code, "btn-soft btn-view"));

    const copy = el("button", "btn btn-ghost icon-btn"); copy.type = "button";
    copy.setAttribute("aria-label", "Copy code " + r.code);
    copy.appendChild(icon(ICONS.copy));
    copy.addEventListener("click", function () { copyCode(r.code, copy); });
    actions.appendChild(copy);

    const rm = el("button", "btn btn-ghost icon-btn"); rm.type = "button";
    rm.setAttribute("aria-label", "Remove " + r.code + " from your saved list");
    rm.appendChild(icon(ICONS.x));
    rm.addEventListener("click", function () { removeSaved(r.code); });
    actions.appendChild(rm);

    item.appendChild(actions);
    return item;
  }

  function refreshSaved() {
    const codes = Object.keys(savedMap);
    if (!codes.length) { liveStatus.textContent = "No saved reservations to refresh."; return; }
    const btn = $("saved-refresh");
    btn.disabled = true;
    liveStatus.textContent = "Refreshing reservations…";
    Promise.all(codes.map(function (code) {
      return fetch("/reservations/" + encodeURIComponent(code), { credentials: "same-origin" })
        .then(function (res) { return res.ok ? res.json() : null; })
        .then(function (data) {
          if (data && data.reservation && savedMap[code]) {
            const r = data.reservation;
            savedMap[code].guest_name = r.guest_name;
            savedMap[code].date = r.date; savedMap[code].date_display = r.date_display;
            savedMap[code].time = r.time; savedMap[code].time_display = r.time_display;
            savedMap[code].party_size = r.party_size;
            savedMap[code].status = r.status || savedMap[code].status;
          }
        })
        .catch(function () {});
    })).then(function () {
      persistSaved(); renderSaved();
      liveStatus.textContent = "Reservations refreshed.";
      btn.disabled = false;
    });
  }
  $("saved-refresh").addEventListener("click", refreshSaved);

  // --- Tabs --------------------------------------------------------------- //
  function switchTab(name) {
    const tabs = { plan: $("tab-plan"), saved: $("tab-saved") };
    const panels = { plan: $("panel-plan"), saved: $("panel-saved") };
    Object.keys(tabs).forEach(function (k) {
      const active = k === name;
      tabs[k].classList.toggle("is-active", active);
      tabs[k].setAttribute("aria-selected", active ? "true" : "false");
      tabs[k].tabIndex = active ? 0 : -1;
      panels[k].hidden = !active;
    });
    $("shortcuts-title").textContent = name === "saved" ? "My reservations" : "Plan your visit";
  }
  const tabEls = [$("tab-plan"), $("tab-saved")];
  tabEls.forEach(function (tab, i) {
    tab.addEventListener("click", function () { switchTab(tab.dataset.tab); });
    tab.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const next = tabEls[(i + (e.key === "ArrowRight" ? 1 : tabEls.length - 1)) % tabEls.length];
      switchTab(next.dataset.tab); next.focus();
    });
  });

  // ----------------------------------------------------------------------- //
  // Boot                                                                    //
  // ----------------------------------------------------------------------- //
  function restore() {
    lastSpeaker = null;
    transcript.textContent = "";
    const cardEntries = msgLog.filter(function (m) { return m.card; });
    const lastCardEntry = cardEntries[cardEntries.length - 1];
    msgLog.forEach(function (entry) {
      renderMessage(entry);
      if (entry.card) {
        const prev = transcript.querySelector(".card:not(.stale)");
        if (prev) markStale(prev);
        const node = buildCard(entry.card);
        if (node) {
          const li = el("li", "msg agent card-row");
          li.appendChild(avatar("spacer"));
          li.appendChild(node);
          transcript.appendChild(li);
          if (entry !== lastCardEntry) markStale(node);
          lastSpeaker = "agent";
        }
      }
    });
    scrollToBottom(true);
  }

  function boot() {
    if (msgLog.length === 0) {
      pushMessage("agent", WELCOME);
      renderWelcomeReplies();
    } else {
      restore();
    }
    applyStateInitial();
    renderSaved();
    autosize();
    updateSendEnabled();
  }

  function applyStateInitial() {
    if (lastState) { setStatus(lastState.workflow, false); renderDetails(lastState); }
    else { setStatus("ready", false); renderDetails(null); }
  }

  boot();
  input.focus();
})();
