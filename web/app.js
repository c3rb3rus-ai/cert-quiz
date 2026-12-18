// cert-quiz browser front end. No external code (xterm.js is vendored and served locally).
// All model text goes through textContent.
"use strict";

const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const $ = (sel, root = document) => root.querySelector(sel);
let TOKEN = "";
let INFO = null;
let busy = false;          // a quiz or exam is running: lock the nav
let keyHandler = null;     // per-view keyboard handler
let clockTimer = null;

// ------------------------------------------------------------------ utilities
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "style") el.style.cssText = v;   // CSSOM: allowed under the strict CSP
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

// Item text with ``` fenced code shown as a code block (spot-the-bug items).
// Text only: every part becomes a text node, never HTML.
function qtext(text) {
  return String(text || "").split(/```[a-z0-9]*\n?/i).map((part, i) =>
    i % 2 ? h("pre", { class: "code", text: part.replace(/\n$/, "") }) : part);
}

function question(text, style) {
  return h("div", { class: "question", style }, qtext(text));
}

function store(k, v) {
  // localStorage: the token survives tab closes on this device (it is also in your bookmark)
  try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); }
  catch (_) { return null; }
}

async function api(method, path, body) {
  const opt = { method, headers: { "X-Token": TOKEN } };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  let res;
  try { res = await fetch(path, opt); }
  catch (_) { throw new Error("Can't reach the cert-quiz server. Is it still running?"); }
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 6000);
}

function show(...nodes) {
  const v = $("#view");
  v.replaceChildren(...nodes.flat().filter(x => x !== null && x !== undefined && x !== false));
  v.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function setNav(active) {
  document.querySelectorAll("#nav button").forEach(b => {
    b.classList.toggle("active", b.dataset.view === active);
    b.disabled = busy && b.dataset.view !== active;
  });
}

function fmtTime(s) {
  s = Math.max(0, Math.round(s));
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  return (hh ? hh + ":" + String(mm).padStart(2, "0") : mm) + ":" + String(ss).padStart(2, "0");
}

function startClock(remaining, onZero) {
  stopClock();
  const c = $("#clock");
  if (remaining === null || remaining === undefined) return;
  const end = Date.now() + remaining * 1000;
  let fired = false;
  const tick = () => {
    const left = (end - Date.now()) / 1000;
    c.textContent = fmtTime(left);
    c.classList.toggle("low", left < 300);
    c.hidden = false;
    if (left <= 0 && !fired) { fired = true; if (onZero) onZero(); }
  };
  tick();
  clockTimer = setInterval(tick, 500);
}
function stopClock() { clearInterval(clockTimer); clockTimer = null; $("#clock").hidden = true; }

function field(label, input, hint) {
  return h("label", { class: "field" }, label, input, hint ? h("span", { class: "small muted" }, hint) : null);
}
function num(id, value, min, max) {
  return h("input", { type: "number", id, value, min, max, inputmode: "numeric" });
}
function select(id, options, value) {
  const s = h("select", { id });
  for (const [v, label] of options) s.append(h("option", { value: v, selected: v === value }, label));
  return s;
}
function spinner(text) { return h("p", { class: "muted" }, h("span", { class: "spinner" }), " ", text); }
function isTyping(e) { return /^(TEXTAREA|INPUT|SELECT)$/.test(e.target.tagName) && e.target.type !== "radio" && e.target.type !== "checkbox"; }

// ------------------------------------------------------------------ answer widgets
// Each widget: { el, get(): response list or null, set(resp), touched }.
function widget(item, onChange) {
  const change = () => { if (onChange) onChange(); };
  const t = item.type;
  if (t === "command") {
    const input = h("input", { type: "text", class: "cmd", autocomplete: "off", autocapitalize: "off",
      spellcheck: "false", maxlength: "300", placeholder: "type the command", "aria-label": "Your command" });
    input.addEventListener("change", change);   // fires on Enter or leaving the box, not every keystroke
    const el = h("div", {}, h("div", { class: "cmdline" }, h("span", { class: "prompt", text: "$" }), input),
      h("p", { class: "small muted", text: "Type it exactly as you'd run it. Spacing doesn't matter; case and quotes do." }));
    setTimeout(() => input.focus(), 0);
    return {
      el,
      get() { const v = input.value.trim(); return v ? v : null; },
      set(resp) { if (typeof resp === "string") input.value = resp; },
      input,
    };
  }
  if (t === "mcq" || t === "multi") {
    const multi = t === "multi";
    const name = "opt" + Math.random().toString(36).slice(2);
    const rows = item.options.map((o, i) => {
      const input = h("input", { type: multi ? "checkbox" : "radio", name, value: i,
        "aria-label": LETTERS[i] });
      const row = h("label", { class: "opt" }, input, h("span", { class: "letter", text: LETTERS[i] }),
        h("span", { text: o.text }));
      input.addEventListener("change", () => {
        if (multi) {
          const on = rows.filter(r => $("input", r).checked);
          if (on.length > item.choose) { input.checked = false; toast(`Choose exactly ${item.choose}.`); }
        }
        rows.forEach(r => r.classList.toggle("sel", $("input", r).checked));
        change();
      });
      return row;
    });
    const el = h("div", { role: multi ? "group" : "radiogroup" }, rows);
    return {
      el,
      get(partial) {
        const on = rows.map((r, i) => $("input", r).checked ? i : -1).filter(i => i >= 0);
        if (multi) return on.length === item.choose || (partial && on.length) ? on : null;
        return on.length === 1 ? on : null;
      },
      set(resp) {
        const s = new Set(Array.isArray(resp) ? resp : (resp === null || resp === undefined ? [] : [resp]));
        rows.forEach((r, i) => { $("input", r).checked = s.has(i); r.classList.toggle("sel", s.has(i)); });
      },
      key(letter) {
        const i = LETTERS.indexOf(letter);
        if (i < 0 || i >= rows.length) return false;
        const inp = $("input", rows[i]);
        inp.checked = multi ? !inp.checked : true;
        inp.dispatchEvent(new Event("change"));
        return true;
      },
    };
  }
  if (t === "order") {
    let order = item.items.map((_, i) => i);
    let touched = false;
    const list = h("ol", { class: "order-list" });
    let dragFrom = null;
    const render = () => {
      list.replaceChildren(...order.map((idx, pos) => {
        const li = h("li", { class: "order-item", draggable: "true" },
          h("span", { class: "pos", text: pos + 1 + "." }),
          h("span", { class: "txt", text: item.items[idx] }),
          h("button", { class: "mini", type: "button", "aria-label": "Move up", text: "↑",
            disabled: pos === 0, onclick: () => move(pos, pos - 1) }),
          h("button", { class: "mini", type: "button", "aria-label": "Move down", text: "↓",
            disabled: pos === order.length - 1, onclick: () => move(pos, pos + 1) }));
        li.addEventListener("dragstart", e => { dragFrom = pos; li.classList.add("dragging");
          e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(pos)); });
        li.addEventListener("dragend", () => li.classList.remove("dragging"));
        li.addEventListener("dragover", e => { e.preventDefault(); li.classList.add("over"); });
        li.addEventListener("dragleave", () => li.classList.remove("over"));
        li.addEventListener("drop", e => { e.preventDefault(); li.classList.remove("over");
          if (dragFrom !== null) move(dragFrom, pos); dragFrom = null; });
        return li;
      }));
    };
    const move = (from, to) => {
      if (to < 0 || to >= order.length || from === to) return;
      const [x] = order.splice(from, 1);
      order.splice(to, 0, x);
      touched = true;
      render();
      change();
    };
    render();
    const el = h("div", {}, list,
      h("p", { class: "small muted", text: "Drag to reorder, or use the arrows. Top = first." }));
    return {
      el,
      get() { return order.slice(); },
      set(resp) { if (Array.isArray(resp) && resp.length === order.length) { order = resp.slice(); touched = true; render(); } },
      get touched() { return touched; },
      confirm() { touched = true; change(); },
    };
  }
  if (t === "match") {
    let picked = null;
    const sels = [];
    const bank = h("div", { class: "bank", "aria-label": "Options" },
      item.right.map((txt, j) => {
        const tile = h("div", { class: "tile", draggable: "true", tabindex: "0" },
          h("span", { class: "letter", text: LETTERS[j] }), txt);
        tile.addEventListener("dragstart", e => e.dataTransfer.setData("text/plain", String(j)));
        const pick = () => {
          picked = picked === j ? null : j;
          bank.querySelectorAll(".tile").forEach((x, k) => x.classList.toggle("picked", k === picked));
        };
        tile.addEventListener("click", pick);
        tile.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); pick(); } });
        return tile;
      }));
    const rows = item.left.map((txt, i) => {
      const s = h("select", { "aria-label": `Match for ${i + 1}` }, h("option", { value: "", text: "— choose —" }),
        item.right.map((r, j) => h("option", { value: j, text: `${LETTERS[j]}. ${r}` })));
      s.addEventListener("change", change);
      sels.push(s);
      const slot = h("div", { class: "slot" }, s);
      const put = j => { s.value = String(j); change(); };
      slot.addEventListener("dragover", e => { e.preventDefault(); slot.classList.add("over"); });
      slot.addEventListener("dragleave", () => slot.classList.remove("over"));
      slot.addEventListener("drop", e => { e.preventDefault(); slot.classList.remove("over");
        const j = parseInt(e.dataTransfer.getData("text/plain"), 10); if (!isNaN(j)) put(j); });
      slot.addEventListener("click", e => { if (picked !== null && e.target !== s) { put(picked); } });
      return h("div", { class: "slot-row" }, h("div", {}, h("b", { text: `${i + 1}. ` }), txt), slot);
    });
    const el = h("div", { class: "match-wrap" },
      h("div", {}, h("div", { class: "small muted", text: "Options (drag onto a slot, click one then a slot, or use the menus; some may be unused)" }), bank),
      h("div", {}, rows));
    return {
      el,
      get(partial) {
        const v = sels.map(s => s.value === "" ? null : parseInt(s.value, 10));
        if (partial) return v.every(x => x === null) ? null : v;
        return v.includes(null) ? null : v;
      },
      set(resp) { if (Array.isArray(resp)) sels.forEach((s, i) => { s.value = resp[i] >= 0 ? resp[i] : ""; }); },
    };
  }
  // table
  const name = "tbl" + Math.random().toString(36).slice(2);
  const body = item.rows.map((r, i) => h("tr", {}, h("td", { text: `${i + 1}. ${r}` }),
    item.columns.map((c, j) => h("td", {}, h("input", { type: "radio", name: `${name}-${i}`, value: j,
      "aria-label": `Row ${i + 1}: ${c}`, onchange: change })))));
  const el = h("div", { class: "table-scroll" }, h("table", { class: "grid" },
    h("thead", {}, h("tr", {}, h("th", { text: "" }), item.columns.map((c, j) => h("th", {}, h("span", { class: "letter" }, LETTERS[j] + ". "), c)))),
    h("tbody", {}, body)));
  return {
    el,
    get(partial) {
      const v = body.map(tr => { const on = tr.querySelector("input:checked"); return on ? parseInt(on.value, 10) : null; });
      if (partial) return v.every(x => x === null) ? null : v;
      return v.includes(null) ? null : v;
    },
    set(resp) {
      if (!Array.isArray(resp)) return;
      body.forEach((tr, i) => tr.querySelectorAll("input").forEach((inp, j) => { inp.checked = resp[i] === j; }));
    },
  };
}

function itemHeader(item, extra) {
  return h("div", { class: "meta" },
    h("span", { class: "chip acc", text: item.type_name }),
    h("span", { class: "chip", text: item.objective }),
    h("span", { class: "chip", text: item.domain }),
    item.difficulty ? h("span", { class: "chip", text: item.difficulty }) : null,
    item.review_step ? h("span", { class: "chip", text: `review step ${item.review_step}` }) : null,
    extra || null);
}

// ------------------------------------------------------------------ practice / review setup
function practiceView() {
  setNav("practice");
  const ex = INFO.exam;
  const domSel = select("domain", [["", "All domains"], ...INFO.domains.map(d => [d.domain, `${d.domain}. ${d.name}`])], "");
  const objSel = select("objective", [["", "Any objective"], ...INFO.objectives.map(o => [o.objective, `${o.objective} ${o.text}`])], "");
  const n = num("n", 10, 1, 200), pbq = num("pbq", 0, 0, 200), minutes = num("minutes", 0, 0, 600);
  const mode = select("mode", [["adaptive", "Adaptive (weights weak areas)"], ["exam", "Exam weights"], ["weak", "Weakest areas only"]], "adaptive");
  const diff = select("difficulty", [["auto", "Auto (follows your mastery)"], ["easy", "Easy"], ["exam", "Exam level"], ["hard", "Hard"]], "auto");
  const pace = h("span", { class: "small muted" });
  const updPace = () => {
    const m = parseFloat(minutes.value) || 0, k = parseInt(n.value, 10) || 0;
    const exPace = ex.minutes * 60 / ex.questions;
    pace.textContent = m && k ? `${fmtTime(m * 60 / k)} per item (real exam pace ${fmtTime(exPace)})` : `Real exam pace: ${fmtTime(exPace)} per item.`;
  };
  minutes.addEventListener("input", updPace); n.addEventListener("input", updPace); updPace();
  const go = h("button", { class: "btn primary", type: "button", text: "Start", disabled: !INFO.writer,
    onclick: () => startQuiz({ mode: mode.value, n: +n.value, pbq: +pbq.value, domain: domSel.value,
      objective: objSel.value, difficulty: diff.value, minutes: +minutes.value || 0 }) });
  show(
    h("h1", { text: "Practice" }),
    INFO.writer ? null : h("div", { class: "card result wrong" }, h("b", { text: "Writer model not available. " }), INFO.model_error || "",
      h("p", { class: "small", text: "Review and exam simulation still work. Set the JSAI_*_URL / _API_KEY variables and restart to practice." })),
    h("div", { class: "card" },
      h("div", { class: "grid2" },
        field("Items", n), field("Of which PBQs", pbq, "Matching, ordering, multi-select, table"),
        field("Timer (minutes, 0 = off)", minutes, pace), field("Mode", mode),
        field("Difficulty", diff), field("Domain", domSel), field("Objective", objSel, "Overrides domain")),
      h("div", { class: "row", style: "margin-top:14px" }, go,
        h("span", { class: "small muted", text: `Writer: ${INFO.writer || "none"} · Checker: ${INFO.checker || "none"}` }))),
    h("p", { class: "small muted" }, "Keys: ", h("kbd", { text: "A" }), "–", h("kbd", { text: "F" }), " pick, ",
      h("kbd", { text: "Enter" }), " submit / next, ", h("kbd", { text: "1" }), "–", h("kbd", { text: "5" }), " rate understanding."));
}

function reviewView() {
  setNav("review");
  const n = num("n", 20, 1, 200);
  const all = h("input", { type: "checkbox", id: "all" });
  show(
    h("h1", { text: "Spaced review" }),
    h("div", { class: "card" },
      h("p", {}, `${INFO.due} item(s) due now. Misses and low-understanding answers come back after 1, 3 and 7 days. `,
        "Rating 4 moves an item forward; 5 skips a step; a miss or 1–2 sends it back to tomorrow."),
      h("div", { class: "grid2" }, field("How many", n),
        h("label", { class: "row" }, all, "Include items not due yet")),
      h("div", { class: "row", style: "margin-top:14px" },
        h("button", { class: "btn primary", type: "button", text: "Start review",
          onclick: () => startQuiz({ mode: "review", n: +n.value, all: all.checked }) }))));
}

// ------------------------------------------------------------------ quiz runner
async function startQuiz(opts) {
  try {
    await api("POST", "/api/quiz/start", opts);
  } catch (e) { toast(e.message); return; }
  busy = true;
  setNav(opts.mode === "review" ? "review" : "practice");
  nextItem();
}

async function endQuiz() {
  try {
    const r = await api("POST", "/api/quiz/end", {});
    summaryView(r.summary, false, r.readiness);
  } catch (e) { toast(e.message); }
}

async function nextItem() {
  keyHandler = null;
  show(spinner("Writing the next item and cross-checking it…"),
    h("button", { class: "btn", type: "button", text: "End session", onclick: endQuiz }));
  let r;
  try { r = await api("POST", "/api/quiz/next", {}); }
  catch (e) {
    show(h("div", { class: "card result wrong" }, h("h3", { text: "Couldn't get the next item" }), e.message),
      h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", text: "Try again", onclick: nextItem }),
        h("button", { class: "btn", type: "button", text: "End session", onclick: endQuiz })));
    return;
  }
  if (r.done) { summaryView(r.summary, r.expired, r.readiness); return; }
  if (r.remaining !== null && r.remaining !== undefined) startClock(r.remaining, () => toast("Time's up. This answer won't count; the session ends after it."));
  const item = r.item;
  const w = widget(item);
  const submit = h("button", { class: "btn primary", type: "button", text: "Submit" });
  const skip = h("button", { class: "btn", type: "button", text: "Skip" });
  const resultBox = h("div");
  const send = async resp => {
    if (resp === null) {
      toast(item.type === "multi" ? `Choose exactly ${item.choose}.` : item.type === "command" ? "Type a command first." : "Answer every part first.");
      return;
    }
    submit.disabled = skip.disabled = true;
    let res;
    try { res = await api("POST", "/api/quiz/answer", { response: resp }); }
    catch (e) { toast(e.message); submit.disabled = skip.disabled = false; return; }
    w.el.querySelectorAll("input,select,button").forEach(x => { x.disabled = true; });
    submit.remove(); skip.remove();
    showResult(resultBox, res);
  };
  submit.addEventListener("click", () => send(w.get()));
  skip.addEventListener("click", () => send(undefined));
  if (w.input) w.input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); send(w.get()); } });
  keyHandler = e => {
    if (isTyping(e) || submit.disabled) return;
    if (e.key === "Enter") { e.preventDefault(); send(w.get()); }
    else if (w.key && /^[a-z]$/i.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
      if (w.key(e.key.toUpperCase())) e.preventDefault();
    }
  };
  show(
    h("div", { class: "progress" }, h("div", { style: `width:${100 * (r.index - 1) / r.n}%` })),
    h("div", { class: "row" }, h("b", { text: `Item ${r.index} of ${r.n}` }), h("span", { class: "spacer" }),
      h("button", { class: "btn", type: "button", text: "End session", onclick: endQuiz })),
    h("div", { class: "card" }, itemHeader(item),
      question(item.question),
      h("div", { class: "instr", text: item.instructions }),
      w.el,
      h("div", { class: "row", style: "margin-top:12px" }, submit, skip)),
    resultBox);
}

function showResult(box, res) {
  const label = { correct: "Correct", wrong: res.score > 0 ? `Partly right (${Math.round(res.score * 100)}%)` : "Wrong",
    disputed: "Disputed: the checker model disagreed, so this one isn't scored", skipped: res.late ? "Time was up: not counted" : "Skipped" }[res.result];
  const next = h("button", { class: "btn primary", type: "button", text: "Next", disabled: res.needs_rating });
  next.addEventListener("click", nextItem);
  let rated = !res.needs_rating;
  const rateRow = res.needs_rating ? h("div", {},
    h("p", { style: "margin:12px 0 0" }, h("b", { text: "How well did you understand it?" }),
      h("span", { class: "small muted", text: " Required. 1–3 bring it back for review." })),
    h("div", { class: "ratings" }, Object.entries(INFO.ratings).map(([k, v]) =>
      h("button", { class: "btn", type: "button", dataset: { r: k }, onclick: () => rate(k) }, h("b", { text: k }), v)))) : null;
  async function rate(k) {
    if (rated) return;
    try { await api("POST", "/api/quiz/rate", { rating: +k }); }
    catch (e) { toast(e.message); return; }
    rated = true;
    rateRow.querySelectorAll("button").forEach(b => { b.disabled = true; b.classList.toggle("on", b.dataset.r === String(k)); });
    next.disabled = false;
    next.focus();
  }
  const log = h("div", { class: "tutor-log" });
  const ta = h("textarea", { placeholder: "Ask the tutor a follow-up (e.g. why not B?)", maxlength: 2000 });
  const ask = h("button", { class: "btn", type: "button", text: "Ask" });
  ask.addEventListener("click", async () => {
    const msg = ta.value.trim();
    if (!msg) return;
    ta.value = ""; ask.disabled = true;
    log.append(h("div", { class: "bubble me", text: msg }));
    const wait = spinner("Thinking…"); log.append(wait);
    try { const r = await api("POST", "/api/quiz/tutor", { message: msg }); wait.replaceWith(h("div", { class: "bubble ai", text: r.reply })); }
    catch (e) { wait.replaceWith(h("div", { class: "bubble ai", text: e.message })); }
    ask.disabled = false;
  });
  box.replaceChildren(h("div", { class: `card result ${res.result}` },
    h("h3", { text: label }),
    h("div", { class: "small" }, `Your answer: ${res.your_answer || "none"} · Key: ${res.correct_answer} · ${res.secs}s`),
    h("div", { class: "expl", text: res.explanation.join("\n") }),
    res.dispute ? h("p", { class: "small", text: res.dispute }) : null,
    rateRow,
    h("details", { style: "margin-top:12px" }, h("summary", { text: "Ask the tutor" }), log, ta,
      h("div", { class: "row", style: "margin-top:6px" }, ask)),
    h("div", { class: "row", style: "margin-top:14px" }, next)));
  if (!res.needs_rating) next.focus();
  keyHandler = e => {
    if (isTyping(e)) return;
    if (!rated && /^[1-5]$/.test(e.key)) { e.preventDefault(); rate(e.key); }
    else if (rated && e.key === "Enter") { e.preventDefault(); nextItem(); }
  };
}

function readinessLine(rd) {
  if (!rd) return null;
  const delta = rd.prev === null || rd.prev === undefined ? "" : ` (${rd.score - rd.prev >= 0 ? "+" : ""}${(rd.score - rd.prev).toFixed(1)})`;
  const est = rd.days_low ? ` · est. ${rd.days_low}–${rd.days_high} days (${rd.confidence} confidence)` : "";
  return h("div", { class: "card row" }, h("b", { text: `Readiness ${rd.score}%${delta}` }), h("span", { class: "small muted", text: est }),
    h("span", { class: "spacer" }), h("button", { class: "btn", type: "button", text: "Study guide", onclick: guideView }));
}

function summaryView(s, expired, rd) {
  busy = false; stopClock(); keyHandler = null;
  setNav(null);
  refreshInfo();
  if (!s) { practiceView(); return; }
  const lines = [];
  lines.push(s.pct === null ? "No scored items." : `${s.correct}/${s.graded} correct (${s.pct}%)`);
  if (s.skipped) lines.push(`${s.skipped} skipped`);
  if (s.disputed) lines.push(`${s.disputed} disputed (not scored)`);
  if (s.unanswered) lines.push(`${s.unanswered} not reached before time ran out`);
  if (s.avg_secs !== null) lines.push(`${s.avg_secs}s per item on average (exam pace ${s.exam_pace_secs}s)`);
  if (s.avg_rating !== null) lines.push(`Average understanding ${s.avg_rating}/5; ${s.low_understanding} rated 3 or lower will come back for review`);
  show(h("h1", { text: expired ? "Time's up" : "Session done" }),
    h("div", { class: "card" }, h("div", { class: "big", text: s.pct === null ? "—" : s.pct + "%" }),
      h("ul", {}, lines.map(l => h("li", { text: l })))),
    readinessLine(rd),
    h("div", { class: "row" },
      h("button", { class: "btn primary", type: "button", text: "Practice again", onclick: practiceView }),
      h("button", { class: "btn", type: "button", text: "Stats", onclick: statsView })));
}

// ------------------------------------------------------------------ exam simulation
async function examView() {
  setNav("exam");
  await refreshInfo();
  if (INFO.exam_active) { resumeExam(); return; }
  const ex = INFO.exam;
  const ready = INFO.exams.filter(x => x.complete && !x.taken);
  const minutes = num("minutes", ex.minutes, 0, 600);
  const pick = select("exam", ready.map(x => [x.file, `${x.file.replace(".json", "")} · ${x.items} items`]), ready.length ? ready[0].file : "");
  const pn = num("pn", ex.questions, 5, 200), ppbq = num("ppbq", ex.pbq, 0, 200);
  const prepBox = h("div");
  show(
    h("h1", { text: "Exam simulation" }),
    h("div", { class: "card" },
      h("p", {}, `Formatted like the real exam: PBQs first, flag for review, jump between questions, one timer, no feedback until you submit. Real exam: up to ${ex.questions} items, ${ex.minutes} minutes, pass ${ex.passing} on ${ex.scale[0]}–${ex.scale[1]}.`),
      ready.length ? h("div", {},
        h("div", { class: "grid2" }, field("Prepared exam", pick), field("Minutes (0 = untimed)", minutes)),
        h("div", { class: "row", style: "margin-top:14px" },
          h("button", { class: "btn primary", type: "button", text: "Start exam",
            onclick: () => startExam(pick.value, +minutes.value) })))
        : h("p", { class: "muted", text: "No prepared exam yet. Prepare one below; it can take a while (the models write and cross-check every item), so start it before a break or overnight." })),
    h("div", { class: "card" }, h("h2", { text: "Prepare a new exam", style: "margin-top:0" }),
      h("div", { class: "grid2" }, field("Items", pn), field("PBQs", ppbq)),
      h("div", { class: "row", style: "margin-top:14px" },
        h("button", { class: "btn", type: "button", text: "Prepare", disabled: !INFO.writer,
          onclick: () => prepare(+pn.value, +ppbq.value, prepBox) }),
        INFO.writer ? null : h("span", { class: "small muted", text: "Needs the writer model." })),
      prepBox));
  pollPrep(prepBox, false);
}

async function prepare(n, pbq, box) {
  try { await api("POST", "/api/exam/prepare", { n, pbq }); }
  catch (e) { toast(e.message); return; }
  pollPrep(box, true);
}

async function pollPrep(box, force) {
  let st;
  try { st = await api("GET", "/api/exam/prepare"); } catch (_) { return; }
  if (!st.running && !st.done && !st.error && !force) return;
  if (!document.body.contains(box)) return;
  box.replaceChildren(
    h("p", {}, st.running ? spinner("Preparing… you can leave this page; it keeps going while the server runs.")
      : st.error ? h("span", { class: "fail", text: "Stopped: " + st.error + " (Prepare again to resume.)" })
      : h("span", { class: "pass", text: `Ready: ${st.done}` })),
    st.log.length ? h("div", { class: "log", text: st.log.join("\n") }) : null);
  const log = $(".log", box); if (log) log.scrollTop = log.scrollHeight;
  if (st.running) setTimeout(() => pollPrep(box, false), 3000);
  else if (st.done) { await refreshInfo(); if (document.body.contains(box)) setTimeout(examView, 1500); }
}

async function startExam(file, minutes) {
  let st;
  try { st = await api("POST", "/api/exam/start", { file, minutes }); }
  catch (e) { toast(e.message); return; }
  runExam(st);
}

async function resumeExam() {
  try { runExam(await api("GET", "/api/exam/state")); } catch (e) { toast(e.message); }
}

function runExam(st) {
  if (st.submitted) { reportView(st.report, st.items); return; }
  busy = true; setNav("exam");
  const items = st.items, N = items.length;
  const answers = Object.fromEntries(Object.entries(st.answers).map(([k, v]) => [+k, v]));
  const flags = new Set(st.state.filter(s => s.flagged).map(s => s.n - 1));
  let cur = 0, submitting = false;
  startClock(st.remaining, () => { toast("Time is up. Submitting."); doSubmit(); });

  const answered = i => answers[i] !== undefined && answers[i] !== null;

  async function save(i, resp) {
    try { await api("POST", "/api/exam/answer", { i, response: resp }); }
    catch (e) { toast(e.message); return false; }
    if (resp === null) delete answers[i]; else answers[i] = resp;
    return true;
  }

  function page(i) {
    cur = i;
    const item = items[i];
    const flagBtn = h("button", { class: "btn" + (flags.has(i) ? " on" : ""), type: "button",
      text: flags.has(i) ? "⚑ Flagged" : "⚐ Flag for review" });
    flagBtn.addEventListener("click", async () => {
      try { const r = await api("POST", "/api/exam/flag", { i }); r.flagged ? flags.add(i) : flags.delete(i); page(i); }
      catch (e) { toast(e.message); }
    });
    const status = h("span", { class: "small muted" });
    const setStatus = () => {
      const a = answers[i];
      const part = Array.isArray(a) && (a.includes(-1) || a.includes(null) || (item.type === "multi" && a.length < item.choose));
      status.textContent = !answered(i) ? "Not answered" : part ? "Partly answered (saved; partial credit)" : "Answer saved";
    };
    const w = widget(item, async () => {
      if (item.type === "order") return;           // order saves via its button
      const v = w.get(true);   // partial PBQ answers count, like the real exam
      if (v === null && !answered(i)) return;
      if (await save(i, v)) setStatus();
    });
    if (answered(i)) w.set(answers[i]);
    setStatus();
    const orderBtn = item.type === "order" ? h("button", { class: "btn", type: "button", text: "Save this order",
      onclick: async () => { if (await save(i, w.get())) setStatus(); } }) : null;
    const clearBtn = h("button", { class: "btn", type: "button", text: "Clear answer",
      onclick: async () => { if (await save(i, null)) page(i); } });
    keyHandler = e => {
      if (isTyping(e)) return;
      if (e.key === "ArrowRight" && i < N - 1) { e.preventDefault(); page(i + 1); }
      else if (e.key === "ArrowLeft" && i > 0) { e.preventDefault(); page(i - 1); }
      else if (w.key && /^[a-z]$/i.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) { if (w.key(e.key.toUpperCase())) e.preventDefault(); }
    };
    show(
      h("div", { class: "progress" }, h("div", { style: `width:${100 * Object.keys(answers).length / N}%` })),
      h("div", { class: "row" }, h("b", { text: `Question ${i + 1} of ${N}` }), h("span", { class: "spacer" }), flagBtn,
        h("button", { class: "btn", type: "button", text: "Review all", onclick: reviewScreen })),
      h("div", { class: "card" }, itemHeader(item),
        question(item.question),
        h("div", { class: "instr", text: item.instructions }),
        w.el,
        h("div", { class: "row", style: "margin-top:12px" }, orderBtn, clearBtn, status)),
      h("div", { class: "row" },
        h("button", { class: "btn", type: "button", text: "← Previous", disabled: i === 0, onclick: () => page(i - 1) }),
        h("span", { class: "spacer" }),
        i < N - 1 ? h("button", { class: "btn primary", type: "button", text: "Next →", onclick: () => page(i + 1) })
          : h("button", { class: "btn primary", type: "button", text: "Review and submit", onclick: reviewScreen })));
  }

  function reviewScreen() {
    keyHandler = null;
    const un = N - Object.keys(answers).length;
    show(h("h1", { text: "Review" }),
      h("div", { class: "card" },
        h("p", {}, `${N - un} answered · ${un} unanswered · ${flags.size} flagged. Click a number to go back to it.`),
        h("div", { class: "navgrid" }, items.map((_, i) => h("button", {
          type: "button", class: [answered(i) ? "ans" : "", flags.has(i) ? "flag" : "", i === cur ? "cur" : ""].join(" "),
          "aria-label": `Question ${i + 1}${answered(i) ? ", answered" : ", unanswered"}${flags.has(i) ? ", flagged" : ""}`,
          text: i + 1, onclick: () => page(i) }))),
        h("div", { class: "legend" }, h("span", { text: "solid = answered" }), h("span", { text: "dashed = unanswered" }), h("span", { text: "orange dot = flagged" }))),
      h("div", { class: "row" },
        h("button", { class: "btn", type: "button", text: "Back to question " + (cur + 1), onclick: () => page(cur) }),
        h("span", { class: "spacer" }),
        h("button", { class: "btn primary", type: "button", text: "Submit exam", onclick: () => confirmSubmit(un) })));
  }

  function confirmSubmit(un) {
    const back = h("div", { class: "modal-back", role: "dialog", "aria-modal": "true", "aria-labelledby": "mt" });
    const close = () => back.remove();
    back.append(h("div", { class: "card modal" },
      h("h2", { id: "mt", text: "Submit the exam?", style: "margin-top:0" }),
      h("p", {}, un ? `${un} question(s) are unanswered and will be marked wrong. ` : "All questions answered. ",
        flags.size ? `${flags.size} flagged.` : ""),
      h("p", { class: "small muted", text: "You can't change answers after submitting." }),
      h("div", { class: "row" }, h("button", { class: "btn", type: "button", text: "Keep working", onclick: close }),
        h("span", { class: "spacer" }),
        h("button", { class: "btn primary", type: "button", text: "Submit", onclick: () => { close(); doSubmit(); } }))));
    document.body.append(back);
    $("button", back).focus();
  }

  async function doSubmit() {
    if (submitting) return;
    submitting = true;
    show(spinner("Scoring…"));
    try { reportView(await api("POST", "/api/exam/submit", {}), items); }
    catch (e) { submitting = false; toast(e.message); reviewScreen(); }
  }

  page(0);
}

function reportView(rep, items) {
  busy = false; stopClock(); keyHandler = null; setNav("exam");
  refreshInfo();
  const filter = select("flt", [["missed", "Missed, partial and flagged"], ["all", "All items"]], "missed");
  const list = h("div");
  const renderList = () => {
    const rs = rep.results.filter(r => filter.value === "all" || r.score < 1 || r.flagged);
    list.replaceChildren(...(rs.length ? rs.map(r => h("details", { class: "card" },
      h("summary", {}, h("b", { text: `Q${r.n} ` }), `${r.objective} · ${INFO.type_names[r.type]} · `,
        h("span", { class: r.score >= 1 ? "pass" : "fail", text: `${Math.round(r.score * 100)}%` }), r.flagged ? " · ⚑" : ""),
      question(r.question, "margin-top:10px"),
      h("div", { class: "small" }, `Your answer: ${r.your_answer || "none"} · Key: ${r.correct_answer}`),
      h("div", { class: "expl", text: r.explanation.join("\n") }),
      r.dispute ? h("p", { class: "small", text: r.dispute }) : null))
      : [h("p", { class: "muted", text: "Nothing missed or flagged." })]));
  };
  filter.addEventListener("change", renderList);
  renderList();
  show(h("h1", { text: "Exam report" }),
    h("div", { class: "card" },
      h("div", { class: "row" },
        h("div", {}, h("div", { class: "big " + (rep.pass_estimate ? "pass" : "fail"), text: rep.scaled_estimate }),
          h("div", { class: "small muted", text: `estimated, pass ${rep.passing}` })),
        h("span", { class: "spacer" }),
        h("div", {}, h("div", { class: "big", text: rep.pct + "%" }),
          h("div", { class: "small muted", text: `${rep.answered}/${rep.total} answered · ${rep.minutes_used} min` }))),
      h("p", { class: "small muted", text: rep.note })),
    readinessLine(rep.readiness),
    h("div", { class: "card" }, h("h2", { text: "By domain", style: "margin-top:0" }),
      rep.domains.map(d => h("div", { class: "dom-row" },
        h("div", {}, h("div", { class: "small", text: `${d.domain}. ${d.name} (${d.items})` }),
          h("div", { class: "bar " + (d.pct >= 85 ? "ok" : d.pct < 70 ? "bad" : "") }, h("div", { style: `width:${d.pct}%` }))),
        h("div", { class: "small", text: d.pct + "%", style: "text-align:right" })))),
    h("div", { class: "row" }, h("h2", { text: "Walkthrough" }), h("span", { class: "spacer" }), filter),
    h("p", { class: "small muted", text: "Missed and unanswered items are now in your review queue." }),
    list,
    h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", text: "Done",
      onclick: async () => { try { await api("POST", "/api/exam/close", {}); } catch (_) { /* fine */ } examView(); } })));
}

// ------------------------------------------------------------------ readiness + study guide
function readinessCard(r) {
  const e = r.estimate;
  const minutes = num("dm", r.settings.daily_minutes, 5, 600);
  const date = h("input", { type: "date", id: "ed", value: r.settings.exam_date || "" });
  const save = h("button", { class: "btn", type: "button", text: "Save" });
  save.addEventListener("click", async () => {
    try { const nr = await api("POST", "/api/settings", { daily_minutes: +minutes.value, exam_date: date.value || null });
      card.replaceWith(readinessCard(nr)); } catch (err) { toast(err.message); }
  });
  const src = h("input", { type: "text", id: "px-src", value: "MeasureUp", maxlength: "40" });
  const pct = num("px-pct", "", 0, 100), qs = num("px-q", "", 1, 500);
  const logBtn = h("button", { class: "btn", type: "button", text: "Log score" });
  logBtn.addEventListener("click", async () => {
    if (pct.value === "") { toast("Enter the score as a percentage."); return; }
    try { const nr = await api("POST", "/api/practice", { source: src.value, percent: +pct.value, questions: qs.value === "" ? null : +qs.value });
      card.replaceWith(readinessCard(nr)); toast("Practice exam logged."); } catch (err) { toast(err.message); }
  });
  const px = r.practice_exams || [];
  const practice = h("details", { class: "practice", open: px.length > 0 },
    h("summary", { text: `Outside practice exams (${px.length})` }),
    px.length ? h("ul", {}, px.slice().reverse().map(x => h("li", { text: `${x.date} · ${x.source} · ${x.percent}%` + (x.questions ? ` · ${x.questions} questions` : "") }))) :
      h("p", { class: "small muted", text: "None logged yet. Log MeasureUp or other human-written practice exams here as a second opinion; they don't change the readiness score." }),
    h("div", { class: "grid2" }, field("Source", src), field("Score %", pct), field("Questions (optional)", qs)),
    logBtn);
  const estText = r.ready ? "Every domain is at the target. Confirm with a human-written timed practice exam."
    : e.days_low ? `Estimated ${e.days_low}–${e.days_high} days to ready at ${e.daily_minutes} min/day (${e.basis} rate, ${e.confidence} confidence).`
    : "No time estimate yet.";
  const card = h("div", { class: "card" },
    h("div", { class: "row" },
      h("div", {}, h("div", { class: "big " + (r.ready ? "pass" : ""), text: r.score + "%" }),
        h("div", { class: "small muted", text: `readiness · target ${r.target}% in every domain` })),
      h("span", { class: "spacer" }),
      h("div", {}, h("div", { class: "big", text: r.scaled_estimate }),
        h("div", { class: "small muted", text: `rough scaled estimate · pass ${r.passing}` }))),
    r.capped ? h("p", { class: "small", text: "Capped by your weakest domain: one weak domain can sink the real exam." }) : null,
    r.domains.map(d => h("div", { class: "dom-row" },
      h("div", {}, h("div", { class: "small", text: `${d.domain}. ${d.name} · ${d.items} items (${d.confidence} confidence)${d.ready ? " · READY" : ""}` }),
        h("div", { class: "bar " + (d.score >= 85 ? "ok" : d.score < 70 ? "bad" : "") }, h("div", { style: `width:${d.score}%` }))),
      h("div", { class: "small", text: d.score + "%", style: "text-align:right" }))),
    h("p", { text: estText }),
    e.note ? h("p", { class: "small muted", text: e.note }) : null,
    r.exam_days_left !== undefined ? h("p", {}, h("b", { text: `Exam ${r.settings.exam_date}: ` }),
      `${r.exam_days_left} day(s) away · ${r.exam_verdict}`) : null,
    h("p", {}, h("b", { text: "Next: " }), r.next_step),
    h("details", {}, h("summary", { class: "small", text: "Change daily minutes / exam date" }),
      h("div", { class: "grid2", style: "margin-top:8px" }, field("Study minutes per day", minutes), field("Exam date", date)),
      h("div", { class: "row", style: "margin-top:8px" }, save)),
    practice);
  return card;
}

function guideItem(o, idx) {
  const notesBox = h("div");
  const renderNotes = n => {
    if (!n) { notesBox.replaceChildren(); return; }
    const ok = n.check.accurate;
    notesBox.replaceChildren(h("div", { class: "card", style: "background:var(--panel2)" },
      h("div", { class: "small " + (ok === false ? "fail" : "muted"),
        text: `Notes written by ${n.writer} · ` + (ok ? `${n.check.checker} agrees` : ok === false ? `${n.check.checker} FLAGGED: ${n.check.issues.join("; ")}` : "not checked") }),
      h("p", { text: n.summary }),
      h("ul", {}, n.key_points.map(x => h("li", { text: x }))),
      n.confusions.length ? h("div", {}, h("b", { class: "small", text: "Don't confuse" }), h("ul", {}, n.confusions.map(x => h("li", { text: x })))) : null,
      n.exam_tip ? h("p", { class: "small" }, h("b", { text: "Exam tip: " }), n.exam_tip) : null));
  };
  renderNotes(o.notes);
  const notesBtn = h("button", { class: "btn", type: "button", text: o.notes ? "Rewrite notes" : "Write checked notes", disabled: !INFO.writer });
  notesBtn.addEventListener("click", async () => {
    notesBtn.disabled = true;
    notesBox.replaceChildren(spinner("Writing notes, then the checker fact-checks them…"));
    try { renderNotes(await api("POST", "/api/guide/notes", { objective: o.objective })); notesBtn.textContent = "Rewrite notes"; }
    catch (err) { notesBox.replaceChildren(h("p", { class: "fail", text: err.message })); }
    notesBtn.disabled = false;
  });
  const quizBtn = h("button", { class: "btn primary", type: "button", text: "Quiz this objective", disabled: !INFO.writer,
    onclick: () => startQuiz({ mode: "adaptive", n: 10, pbq: 2, objective: o.objective, difficulty: "auto", minutes: 0 }) });
  const status = o.status === "untested" ? "not tested yet" : `${o.status} · recent ${o.recent}%`;
  return h("details", { class: "card", open: idx < 2 },
    h("summary", {}, h("b", { text: `${o.objective} ` }), o.text, h("span", { class: "small muted", text: ` · ${status}` })),
    h("p", { class: "small muted", text: `${o.domain_name} · ${o.answered} answered · ${o.unseen_topics}/${o.total_topics} topics not seen yet` }),
    o.weak_topics.length ? h("p", {}, h("b", { text: "Weak topics: " }), o.weak_topics.join("; ")) : null,
    o.related ? h("p", {}, h("b", { text: "Related exam objective: " }), o.related) : null,
    o.read.length ? h("div", {}, h("b", { text: "Read" }), h("ul", {}, o.read.map(x => h("li", { text: x })))) : null,
    o.terminal_labs && o.terminal_labs.length ? h("div", {}, h("b", { text: "Sandbox labs (auto-checked, in a container)" }),
      h("div", { class: "row" }, o.terminal_labs.map(l => h("button", { class: "btn" + (l.done ? "" : " primary"), type: "button",
        text: `${l.done ? "✓ " : ""}${l.title}`, onclick: () => startLab(l.id) })))) : null,
    o.lab ? h("div", {}, h("b", { text: "Host lab (on your own machine, not auto-checked)" }), h("p", { text: o.lab })) : null,
    notesBox,
    o.misses.length ? h("div", {}, h("b", { text: `Your misses (${o.misses.length})` }),
      o.misses.map(x => h("details", { class: "card", style: "background:var(--panel2)" },
        h("summary", { class: "small", text: `${x.date} · ${x.status} · ${x.concept || x.topic}` }),
        question(x.question, "margin-top:8px"),
        h("div", { class: "small", text: `You: ${x.your_answer || "none"} · Key: ${x.correct_answer}` }),
        h("div", { class: "expl", text: x.explanation.join("\n") })))) : null,
    h("div", { class: "row", style: "margin-top:10px" }, quizBtn, notesBtn));
}

async function guideView() {
  setNav("guide");
  show(spinner("Building your study guide from your results…"));
  let r, g;
  try { [r, g] = await Promise.all([api("GET", "/api/readiness"), api("GET", "/api/guide")]); }
  catch (e) { toast(e.message); return; }
  const rest = h("div");
  const top = 8;
  const renderRest = all => rest.replaceChildren(...g.objectives.slice(top, all ? undefined : top).map((o, i) => guideItem(o, i + top)));
  show(h("h1", { text: "Readiness and study guide" }),
    readinessCard(r),
    !r.baseline_taken ? h("div", { class: "card result skipped" }, h("b", { text: "Start with a baseline. " }),
      "Take one full exam simulation first; it gives the readiness score and this guide real data across every objective.",
      h("div", { class: "row", style: "margin-top:8px" }, h("button", { class: "btn", type: "button", text: "Exam sim", onclick: examView }))) : null,
    h("h2", { text: `What to study (${g.objectives.length} objectives, ${g.mastered.length} mastered and hidden)` }),
    h("p", { class: "small muted", text: "Ranked by exam weight × how weak you are. Rebuilt from your history every time you open it." }),
    g.objectives.slice(0, top).map((o, i) => guideItem(o, i)),
    rest,
    g.objectives.length > top ? h("button", { class: "btn", type: "button", text: `Show the other ${g.objectives.length - top}`,
      onclick: e => { renderRest(true); e.target.remove(); } }) : null,
    g.mastered.length ? h("details", { class: "card" }, h("summary", { text: `Mastered (${g.mastered.length})` }),
      h("ul", {}, g.mastered.map(m => h("li", { text: `${m.objective} ${m.text} · ${m.recent}%` })))) : null);
}

// ------------------------------------------------------------------ terminal labs
let labPoll = null;   // {stop: bool} for the running output loop
let labTerm = null;

function stopLabUi() {
  if (labPoll) labPoll.stop = true;
  labPoll = null;
  if (labTerm) { try { labTerm.dispose(); } catch (_) { /* gone */ } labTerm = null; }
  window.removeEventListener("resize", fitLab);
}
function fitLab() {
  if (!labTerm || !labTerm._fit) return;
  try {
    labTerm._fit.fit();
    api("POST", "/api/lab/resize", { cols: labTerm.cols, rows: labTerm.rows }).catch(() => {});
  } catch (_) { /* hidden */ }
}

async function labsView() {
  stopLabUi();
  setNav("labs");
  show(spinner("Loading labs…"));
  let d;
  try { d = await api("GET", "/api/labs"); } catch (e) { toast(e.message); return; }
  if (d.active) { labView(d.active); return; }
  const sb = d.sandbox;
  const byObj = {};
  d.labs.forEach(l => { (byObj[l.objective] = byObj[l.objective] || []).push(l); });
  show(h("h1", { text: "Hands-on labs" }),
    h("p", { class: "muted", text: "A real Linux shell in a throwaway container with no network. Do the tasks, press Check, and the lab grades itself. Finished labs count toward readiness (full credit without hints)." }),
    !sb.runtime ? h("div", { class: "card result wrong" }, h("b", { text: "No container runtime. " }), "On the machine running cert-quiz: sudo apt install podman, then cert-quiz --lab-build") :
      !sb.image ? h("div", { class: "card result skipped" }, h("b", { text: "Lab image not built. " }), `Run once on the server machine: cert-quiz --lab-build (uses ${sb.runtime}).`) : null,
    !d.labs.length ? h("p", { class: "muted", text: "This pack has no terminal labs yet." }) : null,
    Object.keys(byObj).map(o => h("div", { class: "card" },
      h("b", { text: `${o} ` }), h("span", { class: "muted", text: (INFO.objectives.find(x => x.objective === o) || {}).text || "" }),
      byObj[o].map(l => {
        const ed = editorPicker(l.editors || []);
        return h("div", { class: "row labrow" },
        h("button", { class: "btn" + (l.done ? "" : " primary"), type: "button", text: "Start", disabled: !sb.image,
          onclick: () => startLab(l.id, ed ? ed.value : null) }),
        h("span", { text: l.title }), ed,
        h("span", { class: "small muted", text: ` ~${l.minutes || "?"} min · ${l.tasks} tasks · ` + (l.done ? `done ×${l.done} (last ${l.last})` : "not done") })); }))));
}

// Labs that list "editors" let you pick one; it becomes $EDITOR in the lab shell.
const EDITOR_NAMES = { nvim: "Neovim", vim: "Vim", vi: "vi (minimal)", nano: "nano" };
function editorPicker(editors) {
  if (editors.length < 2) return null;
  let last = null;
  try { last = localStorage.getItem("cq-editor"); } catch (_) { /* storage blocked */ }
  const s = select(null, editors.map(e => [e, EDITOR_NAMES[e] || e]), editors.includes(last) ? last : editors[0]);
  s.setAttribute("aria-label", "Editor for this lab");
  s.addEventListener("change", () => { try { localStorage.setItem("cq-editor", s.value); } catch (_) { /* fine */ } });
  return s;
}

async function startLab(id, editor) {
  stopLabUi();
  setNav("labs");
  show(spinner("Starting a fresh lab container…"));
  try { labView(await api("POST", "/api/lab/start", editor ? { id, editor } : { id })); }
  catch (e) { show(h("div", { class: "card result wrong" }, h("h3", { text: "Lab didn't start" }), e.message,
    h("div", { class: "row", style: "margin-top:8px" }, h("button", { class: "btn", type: "button", text: "Back to labs", onclick: labsView })))); }
}

let sendChain = Promise.resolve();
function sendKeys(d) {
  sendChain = sendChain.then(() => api("POST", "/api/lab/in", { data: d })).catch(e => toast(e.message));
}

function labView(lab) {
  keyHandler = null;
  const passed = new Set(lab.passed);
  const notes = {};
  const list = h("ol", { class: "tasks" });
  const renderTasks = () => list.replaceChildren(...lab.tasks.map((t, i) => {
    const hintBox = h("div", { class: "small hint", text: notes[i] || "" });
    return h("li", { class: passed.has(i) ? "task done" : "task" },
      h("span", { class: "mark", text: passed.has(i) ? "✓" : "○" }), " ", t.prompt,
      t.has_hint && !passed.has(i) ? h("button", { class: "btn tiny", type: "button", text: "hint", onclick: async () => {
        try { notes[i] = "Hint: " + (await api("POST", "/api/lab/hint", { task: i })).hint; renderTasks(); } catch (e) { toast(e.message); }
      } }) : null, hintBox);
  }));
  renderTasks();
  const status = h("div", { class: "small muted" });
  const termBox = h("div", { class: "term" });
  // Phone/tablet keyboards have no Tab, Ctrl or arrows: a key bar sends them.
  const KEYS = [["Tab", "\t"], ["Ctrl+C", "\x03"], ["Ctrl+D", "\x04"], ["Esc", "\x1b"], ["↑", "\x1b[A"], ["↓", "\x1b[B"],
    ["←", "\x1b[D"], ["→", "\x1b[C"], ["|", "|"], ["~", "~"], ["/", "/"], ["-", "-"], ["*", "*"], [">", ">"]];
  const keyBar = h("div", { class: "keybar", "aria-label": "Terminal keys" },
    KEYS.map(([label, seq]) => h("button", { class: "btn tiny", type: "button", text: label,
      onclick: () => { sendKeys(seq); if (labTerm) labTerm.focus(); } })));
  const check = h("button", { class: "btn primary", type: "button", text: "Check my work" });
  check.addEventListener("click", async () => {
    check.disabled = true; status.textContent = "Checking…";
    try {
      const r = await api("POST", "/api/lab/check", {});
      r.results.forEach((x, i) => { if (x.ok) { passed.add(i); notes[i] = x.explain ? "Why: " + x.explain : ""; } });
      renderTasks();
      if (r.done) status.replaceChildren(h("p", { class: "pass", text: "Lab complete and recorded. Keep exploring, or end the lab." }), readinessLine(r.readiness));
      else status.textContent = `${passed.size}/${lab.tasks.length} done. Keep going.`;
    } catch (e) { status.textContent = e.message; }
    check.disabled = false;
  });
  const restart = h("button", { class: "btn", type: "button", text: "Restart shell", onclick: async () => {
    try { await api("POST", "/api/lab/restart", {}); startOutput(); } catch (e) { toast(e.message); } } });
  const end = h("button", { class: "btn", type: "button", text: "End lab (delete container)", onclick: async () => {
    stopLabUi(); try { await api("POST", "/api/lab/stop", {}); } catch (_) { /* already gone */ } labsView(); } });
  show(h("h1", { text: lab.title }),
    h("p", { class: "small muted", text: `Objective ${lab.objective} · ~${lab.minutes || "?"} min · no network in the box · sudo works · it is deleted when you end the lab (or after 30 idle minutes)` }),
    lab.intro ? h("p", { text: lab.intro }) : null,
    lab.editor ? h("p", { class: "small" }, h("b", { text: "Editor: " }), `${EDITOR_NAMES[lab.editor] || lab.editor}. Open a file with `,
      h("code", { text: "$EDITOR filename" }), ". End the lab and start it again to switch editors.") : null,
    h("div", { class: "card" }, list, h("div", { class: "row" }, check, restart, end), status),
    keyBar, termBox);

  if (typeof Terminal === "undefined") { termBox.textContent = "Terminal failed to load (vendor/xterm.js)."; return; }
  const term = new Terminal({ cursorBlink: true, fontSize: 14, scrollback: 5000, convertEol: false,
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
    theme: { background: "#0d1014", foreground: "#e6e6e6", cursor: "#ff8a00" } });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term._fit = fit;
  term.open(termBox);
  labTerm = term;
  term.onData(sendKeys);
  window.addEventListener("resize", fitLab);
  setTimeout(() => { fitLab(); term.focus(); }, 50);

  function startOutput() {
    if (labPoll) labPoll.stop = true;
    const me = { stop: false };
    labPoll = me;
    (async () => {
      let since = 0, fails = 0;
      while (!me.stop) {
        try {
          const r = await api("POST", "/api/lab/out", { since });
          if (me.stop) break;
          if (r.next < since) term.reset();
          if (r.data) term.write(r.data);
          since = r.next; fails = 0;
          if (!r.alive) { status.textContent = "The shell exited. Press Restart shell (your files are kept)."; break; }
        } catch (e) {
          if (++fails > 3) { status.textContent = e.message; break; }
          await new Promise(res => setTimeout(res, 1000));
        }
      }
    })();
  }
  startOutput();
}

// ------------------------------------------------------------------ stats
async function statsView() {
  setNav("stats");
  show(spinner("Loading stats…"));
  let s;
  try { s = await api("GET", "/api/stats"); } catch (e) { toast(e.message); return; }
  const pct = v => v === null || v === undefined ? "—" : v + "%";
  show(h("h1", { text: `Stats · ${s.pack}` }),
    h("div", { class: "card grid2" },
      h("div", {}, h("div", { class: "big", text: pct(s.weighted) }), h("div", { class: "small muted", text: "exam-weighted accuracy" })),
      h("div", {}, h("div", { class: "big", text: s.due }), h("div", { class: "small muted", text: `due for review (${s.queue} in queue)` })),
      h("div", {}, h("div", { class: "big", text: `${s.coverage[0]}/${s.coverage[1]}` }), h("div", { class: "small muted", text: "topics seen" }))),
    s.domains.map(d => h("details", { class: "card", open: d.acc !== null && d.acc < 85 },
      h("summary", {}, h("b", { text: `${d.domain}. ${d.name}` }), ` · ${d.weight}% of exam · ${pct(d.acc)} (${d.total})`),
      h("div", { class: "table-scroll" }, h("table", { class: "stat-table" },
        h("thead", {}, h("tr", {}, ["Obj", "Objective", "Right", "Acc", "Recent", "Understanding", "Level", ""].map((x, k) =>
          h("th", { class: k >= 2 && k <= 5 ? "num" : "", text: x })))),
        h("tbody", {}, d.objectives.map(o => h("tr", {},
          h("td", { text: o.objective }), h("td", { text: o.text }),
          h("td", { class: "num", text: `${o.right}/${o.total}` }), h("td", { class: "num", text: pct(o.acc) }),
          h("td", { class: "num", text: pct(o.recent) }), h("td", { class: "num", text: o.avg_rating === null ? "—" : o.avg_rating + "/5" }),
          h("td", { text: o.level }), h("td", { class: "flag-" + o.flag, text: o.flag })))))))),
    s.weak_topics.length ? h("div", { class: "card" }, h("h2", { text: "Weakest topics", style: "margin-top:0" }),
      h("ul", {}, s.weak_topics.map(t => h("li", { text: `${t.objective} ${t.topic}` })))) : null,
    h("p", { class: "small muted", text: `${s.disputed} disputed item(s) excluded from scoring. ${s.exams.length} exam simulation(s) taken.` }));
}

// ------------------------------------------------------------------ boot
async function refreshInfo() {
  try {
    INFO = await api("GET", "/api/info");
    const due = $("#due");
    due.textContent = INFO.due; due.hidden = !INFO.due;
  } catch (e) { toast(e.message); }
}

// Opening a new #t= link in a tab that's already open only changes the hash; reload so it's used.
window.addEventListener("hashchange", () => { if (/t=/.test(location.hash)) location.reload(); });

// First launch in a new browser, or as a home-screen app (iOS keeps the installed app's storage
// separate from Safari's, so it starts without the token): paste the #t= link or the token once.
function parseToken(text) {
  const s = String(text || "").trim();
  const m = s.match(/[#&]t=([A-Za-z0-9_-]{20,200})$/) || s.match(/^([A-Za-z0-9_-]{20,200})$/);
  return m ? m[1] : null;
}

function tokenScreen(problem) {
  const inp = h("input", { type: "password", id: "tok", autocomplete: "off", autocapitalize: "off",
    spellcheck: "false", placeholder: "Paste the link or token", "aria-label": "Session token" });
  const msg = h("p", { class: "small", style: "color:var(--bad)", text: problem || "" });
  const save = () => {
    const t = parseToken(inp.value);
    if (!t) { msg.textContent = "That doesn't look like the quiz link or token."; return; }
    store("cq-token", t); inp.value = ""; location.replace(location.pathname);
  };
  inp.addEventListener("keydown", e => { if (e.key === "Enter") save(); });
  show(h("div", { class: "card" }, h("h3", { text: "Session token needed" }),
    h("p", { text: "This browser or app hasn't saved the quiz's session token yet (or its data was cleared). " +
      "Paste the full link that ends in #t=… or just the token. It's in your password manager " +
      "(Bitwarden: \"cert-quiz — web link\"). It's kept on this device only." }),
    h("div", { class: "row" }, inp, h("button", { class: "btn primary", type: "button", text: "Save", onclick: save })),
    msg));
  inp.focus();
}

async function boot() {
  const m = location.hash.match(/t=([A-Za-z0-9_-]+)/);
  if (m) { TOKEN = m[1]; store("cq-token", TOKEN); history.replaceState(null, "", location.pathname); }
  else TOKEN = store("cq-token") || "";
  if (!TOKEN) { tokenScreen(); return; }
  try { INFO = await api("GET", "/api/info"); }
  catch (e) {
    if (/token/i.test(e.message)) { store("cq-token", ""); tokenScreen("That token was refused. Paste it again."); return; }
    show(h("div", { class: "card result wrong" }, h("h3", { text: "Can't start" }), e.message)); return;
  }
  $("#brand").textContent = `cert-quiz · ${INFO.pack}`;
  const sel = $("#packsel");
  if (INFO.packs.length > 1) {
    sel.replaceChildren(...INFO.packs.map(p => h("option", { value: p.id, text: p.name })));
    sel.value = INFO.pack_id; sel.hidden = false;
    sel.addEventListener("change", async () => {
      if (busy) { sel.value = INFO.pack_id; toast("Finish the current session first."); return; }
      stopLabUi();
      try { INFO = await api("POST", "/api/pack", { pack: sel.value }); }
      catch (e) { sel.value = INFO.pack_id; toast(e.message); return; }
      $("#brand").textContent = `cert-quiz · ${INFO.pack}`;
      const d = $("#due"); d.textContent = INFO.due; d.hidden = !INFO.due;
      toast(`Switched to ${INFO.pack}. History and readiness are per pack.`);
      guideView();
    });
  }
  $("#foot").textContent = `cert-quiz ${INFO.version} · runs on your machine; nothing leaves your network.`;
  const due = $("#due"); due.textContent = INFO.due; due.hidden = !INFO.due;
  document.querySelectorAll("#nav button").forEach(b => b.addEventListener("click", () => {
    if (busy) return;
    if (b.dataset.view !== "labs") stopLabUi();
    ({ practice: practiceView, review: reviewView, exam: examView, guide: guideView, labs: labsView, stats: statsView })[b.dataset.view]();
  }));
  document.addEventListener("keydown", e => { if (keyHandler) keyHandler(e); });
  if (INFO.exam_active) { examView(); return; }
  if (INFO.lab_active) { labView(INFO.lab_active); setNav("labs"); return; }
  if (INFO.quiz_active) {
    // a page reload mid-session: close it cleanly (answers so far are already saved)
    try { const r = await api("POST", "/api/quiz/end", {}); summaryView(r.summary, false, r.readiness); return; } catch (_) { /* fall through */ }
  }
  practiceView();
}

boot();
