// Obolus web app: skill map home, placement, lessons with labs and quizzes.
// All rendering builds DOM nodes with textContent; content is never inserted as HTML.
import { carryOver, isMastered, isUnlocked, recordLesson, recordPlacement, route, validateMap } from "/engine/skillmap.mjs";
import { checkLab, labAvailable, setupLab, startLab } from "/lab.mjs";
import { DEFAULT_SETTINGS, load, reset, save } from "/store.mjs";

const view = document.getElementById("view");
const state = { map: null, labOk: false, notice: "", ...load() };

// ---------- small DOM helpers ----------

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}

function speakButton(getText) {
  const btn = h("button", { class: "ghost small", type: "button", "aria-label": "Read aloud" }, "🔊 Read aloud");
  if (!("speechSynthesis" in window)) return h("span");
  btn.addEventListener("click", () => {
    if (speechSynthesis.speaking) {
      speechSynthesis.cancel();
      btn.textContent = "🔊 Read aloud";
      return;
    }
    const u = new SpeechSynthesisUtterance(getText());
    u.onend = () => (btn.textContent = "🔊 Read aloud");
    speechSynthesis.speak(u);
    btn.textContent = "■ Stop";
  });
  return btn;
}

function commit() {
  save(state);
}

const lessonsById = () => new Map(state.map.lessons.map((l) => [l.id, l]));
const milestone = (id) => state.map.milestones.find((m) => m.id === id);

function lessonStatus(id) {
  const entry = state.progress.lessons[id];
  if (entry?.testedOut) return ["tested out", "done"];
  if (entry?.mastered) return [entry.selfReported ? "done (self-checked lab)" : "mastered", "done"];
  if (state.progress.review.includes(id)) return ["review", "review"];
  if (isUnlocked(state.map, state.progress, id)) return ["ready", "ready"];
  return ["locked", "locked"];
}

function milestoneDone(m) {
  return m.lessons.length > 0 && m.lessons.every((id) => isMastered(state.progress, id));
}

// ---------- home: goal, route, map ----------

function nearestMilestones() {
  return state.map.milestones
    .filter((m) => !milestoneDone(m))
    .map((m) => ({ m, left: route(state.map, state.progress, m.id, "fastest").length }))
    .sort((a, b) => a.left - b.left)
    .slice(0, 3);
}

function setGoal(goal) {
  const before = state.progress.goal;
  state.progress = { ...state.progress, goal };
  if (before && goal && before !== goal) {
    const { carried, remaining } = carryOver(state.map, state.progress, goal);
    state.notice = `Goal changed. ${carried.length} finished lesson(s) carry over; ${remaining.length} lesson(s) left for "${milestone(goal).title}".`;
  }
  commit();
  render();
}

function goalPicker() {
  const sel = h(
    "select",
    { id: "goal", onchange: (e) => setGoal(e.target.value || null) },
    h("option", { value: "" }, "Not sure yet"),
    state.map.milestones.map((m) =>
      h("option", { value: m.id, selected: state.progress.goal === m.id }, `${m.title}${m.status === "planned" ? " (coming)" : ""}`),
    ),
  );
  return h("label", { class: "field" }, h("span", {}, "Your goal"), sel);
}

function strategyPicker() {
  const opt = (value, label, help) =>
    h(
      "label",
      { class: "radio" },
      h("input", {
        type: "radio",
        name: "strategy",
        value,
        checked: state.settings.strategy === value,
        onchange: () => {
          state.settings.strategy = value;
          commit();
          render();
        },
      }),
      h("span", {}, h("b", {}, label), " ", h("span", { class: "muted" }, help)),
    );
  return h(
    "fieldset",
    { class: "strategy" },
    h("legend", {}, "Route"),
    opt("fastest", "Fastest to your goal", "only what the goal needs"),
    opt("keep-open", "Keep options open", "adds lessons that also lead to other goals"),
  );
}

function lessonRow(id, n) {
  const l = lessonsById().get(id);
  const [label, cls] = lessonStatus(id);
  const open = cls !== "locked";
  return h(
    "li",
    { class: `lesson ${cls}` },
    n != null ? h("span", { class: "num" }, String(n)) : null,
    open ? h("a", { href: `#/lesson/${id}` }, l.title) : h("span", {}, l.title),
    l.no_test_out ? h("span", { class: "tag" }, "required") : null,
    h("span", { class: `chip ${cls}` }, label),
  );
}

function home() {
  const goal = state.progress.goal;
  const parts = [];
  if (state.notice) {
    parts.push(h("p", { class: "notice", role: "status" }, state.notice));
    state.notice = "";
  }
  for (const m of state.map.milestones) {
    if (milestoneDone(m)) parts.push(h("p", { class: "win" }, `🪙 Milestone reached: ${m.title}. You can now: ${m.can_do}`));
  }
  if (!state.progress.placementDone) {
    parts.push(
      h(
        "section",
        { class: "card" },
        h("h2", {}, "Where are you starting from?"),
        h("p", {}, "A 10-minute placement (8 questions and one small lab) skips what you already know. Safety lessons are never skipped."),
        h(
          "div",
          { class: "row" },
          h("a", { class: "btn", href: "#/placement" }, "Take the placement"),
          h(
            "button",
            {
              class: "ghost",
              onclick: () => {
                state.progress = { ...state.progress, placementDone: true };
                commit();
                render();
              },
            },
            "Start from zero",
          ),
        ),
      ),
    );
  }
  parts.push(h("section", { class: "card" }, h("div", { class: "row wrap" }, goalPicker(), strategyPicker())));

  if (goal) {
    const r = route(state.map, state.progress, goal, state.settings.strategy);
    const m = milestone(goal);
    const ready = r.filter((id) => lessonsById().has(id));
    parts.push(
      h(
        "section",
        { class: "card" },
        h("h2", {}, `Your route: ${m.title}`),
        h("p", { class: "muted" }, m.can_do),
        ready.length
          ? h("ol", { class: "lessons" }, ready.map((id, i) => lessonRow(id, i + 1)))
          : h("p", {}, milestoneDone(m) ? "Done. Pick your next goal." : "The lessons for this goal are coming soon. Everything you finish now carries over."),
        m.status === "planned" ? h("p", { class: "muted" }, "Part of this route is still being written.") : null,
      ),
    );
  } else {
    parts.push(
      h(
        "section",
        { class: "card" },
        h("h2", {}, "Not sure yet? Start with a nearby milestone"),
        h(
          "div",
          { class: "row wrap" },
          nearestMilestones().map(({ m, left }) =>
            h(
              "button",
              { class: "pick", onclick: () => setGoal(m.id) },
              h("b", {}, m.title),
              h("span", { class: "muted" }, m.status === "planned" ? "coming soon" : `${left} lesson(s)`),
            ),
          ),
        ),
      ),
    );
  }

  parts.push(
    h(
      "section",
      { class: "card" },
      h("h2", {}, "Skill map: Linux"),
      state.map.milestones.map((m) =>
        h(
          "div",
          { class: "milestone" },
          h("h3", {}, m.title, m.status === "planned" ? h("span", { class: "chip locked" }, "coming") : null),
          m.lessons.length ? h("ul", { class: "lessons" }, m.lessons.map((id) => lessonRow(id))) : null,
        ),
      ),
    ),
  );
  parts.push(settingsCard());
  return parts;
}

function settingsCard() {
  const s = state.settings;
  const set = (k, v) => {
    state.settings = { ...s, [k]: v };
    commit();
    render();
  };
  return h(
    "details",
    { class: "card" },
    h("summary", {}, "Settings"),
    h(
      "label",
      { class: "field" },
      h("span", {}, "Lesson order"),
      h(
        "select",
        { onchange: (e) => set("order", e.target.value) },
        h("option", { value: "lab-first", selected: s.order === "lab-first" }, "Straight to the lab"),
        h("option", { value: "reading-first", selected: s.order === "reading-first" }, "Reading first"),
      ),
    ),
    h(
      "label",
      { class: "field" },
      h("span", {}, "Hints go up to"),
      h(
        "select",
        { onchange: (e) => set("hintLimit", Number(e.target.value)) },
        h("option", { value: "2", selected: s.hintLimit === 2 }, "Nudges only"),
        h("option", { value: "3", selected: s.hintLimit === 3 }, "The command pattern"),
        h("option", { value: "4", selected: s.hintLimit === 4 }, "The full answer"),
      ),
    ),
    h(
      "label",
      { class: "check" },
      h("input", { type: "checkbox", checked: s.challenge, onchange: (e) => set("challenge", e.target.checked) }),
      " Challenge mode (no hints)",
    ),
    h(
      "button",
      {
        class: "ghost danger",
        onclick: () => {
          if (confirm("Erase all progress in this browser?")) {
            reset();
            Object.assign(state, load());
            render();
          }
        },
      },
      "Erase progress",
    ),
  );
}

// ---------- labs ----------

// Renders a lab and resolves with {passed, hintsUsed, selfReported} once the learner finishes it.
function labPanel(lab, { hints = true, onDone }) {
  const box = h("div", { class: "term" });
  const status = h("p", { class: "muted", role: "status" });
  const hintList = h("ol", { class: "hints" });
  let hintsUsed = 0;
  const limit = state.settings.challenge ? 0 : Math.min(state.settings.hintLimit, lab.hints?.length ?? 0);

  const hintBtn = h("button", { class: "ghost", type: "button" }, "Show a hint");
  hintBtn.addEventListener("click", () => {
    if (hintsUsed >= limit) return;
    const rung = lab.hints[hintsUsed];
    if (rung.startsWith("Full answer:") && !confirm("This shows the full answer. The lab won't count as mastered and comes back for review. Show it?")) return;
    hintsUsed += 1;
    hintList.append(h("li", {}, rung));
    if (hintsUsed >= limit) hintBtn.disabled = true;
  });

  const done = (result) => {
    onDone({ ...result, hintsUsed });
  };

  const panel = h(
    "section",
    { class: "card lab" },
    h("div", { class: "row between" }, h("h2", {}, "Lab"), speakButton(() => lab.task)),
    h("p", {}, lab.task),
    status,
  );

  if (state.labOk) {
    const checkBtn = h("button", { class: "btn", type: "button", disabled: true }, "Check my work");
    checkBtn.addEventListener("click", async () => {
      checkBtn.disabled = true;
      status.textContent = "Checking…";
      const ok = await checkLab(lab.check).catch(() => false);
      status.textContent = ok ? "✔ Passed." : "Not yet. Keep going, or take a hint.";
      checkBtn.disabled = ok;
      if (ok) done({ passed: true, selfReported: false });
    });
    panel.append(box, h("div", { class: "row" }, checkBtn, hints && limit ? hintBtn : null), hintList);
    startLab(box, (t) => (status.textContent = t))
      .then(() => setupLab(lab.setup))
      .then(() => {
        status.textContent = "Lab ready. The terminal is a Linux computer running in this tab, with no network.";
        checkBtn.disabled = false;
      })
      .catch((e) => (status.textContent = `The lab computer didn't start: ${e.message}`));
  } else {
    const selfBtn = h("button", { class: "ghost", type: "button" }, "I did this lab on my own Linux machine");
    selfBtn.addEventListener("click", () => {
      selfBtn.disabled = true;
      status.textContent = "Recorded as self-checked.";
      done({ passed: true, selfReported: true });
    });
    status.textContent = "The in-browser lab computer isn't installed here (run scripts/fetch-v86.sh). Nothing can check this lab automatically.";
    panel.append(h("div", { class: "row" }, hints && limit ? hintBtn : null, hints ? selfBtn : null), hintList);
  }
  return panel;
}

// ---------- quiz ----------

function quizPanel(items, { showWhy = true, title = "Quiz", onDone }) {
  const form = h("form", { class: "card quiz" }, h("h2", {}, title));
  items.forEach((it, i) => {
    form.append(
      h(
        "fieldset",
        {},
        h("legend", {}, `${i + 1}. ${it.q}`),
        it.options.map((o, j) => h("label", { class: "radio" }, h("input", { type: "radio", name: `q${i}`, value: String(j), required: true }), " ", o)),
        h("p", { class: "why", hidden: true }),
      ),
    );
  });
  const submit = h("button", { class: "btn", type: "submit" }, "Submit answers");
  form.append(submit);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const results = items.map((it, i) => Number(new FormData(form).get(`q${i}`)) === it.answer);
    form.querySelectorAll("fieldset").forEach((fs, i) => {
      fs.classList.add(results[i] ? "right" : "wrong");
      fs.querySelectorAll("input").forEach((inp) => (inp.disabled = true));
      const why = fs.querySelector(".why");
      if (showWhy) {
        why.hidden = false;
        why.textContent = `${results[i] ? "Right." : `Not quite. Answer: ${items[i].options[items[i].answer]}.`} ${items[i].why ?? ""}`;
      }
    });
    submit.disabled = true;
    onDone(results);
  });
  return form;
}

// ---------- lesson ----------

function lessonView(id) {
  const lesson = lessonsById().get(id);
  if (!lesson) return [h("p", {}, "No such lesson. "), h("a", { href: "#/" }, "Back to the map")];
  if (!isUnlocked(state.map, state.progress, id)) {
    const missing = lesson.prereqs.hard.filter((p) => !isMastered(state.progress, p)).map((p) => lessonsById().get(p).title);
    return [h("section", { class: "card" }, h("h2", {}, lesson.title), h("p", {}, `Finish first: ${missing.join(", ")}.`), h("a", { href: "#/" }, "Back to the map"))];
  }
  let lab = null;
  let quiz = null;
  const outcome = h("div", { role: "status" });
  const finish = () => {
    if (!lab || !quiz) return;
    const score = quiz.filter(Boolean).length / quiz.length;
    state.progress = recordLesson(state.progress, id, { quiz: score, hintsUsed: lab.hintsUsed, selfReported: lab.selfReported });
    commit();
    const mastered = isMastered(state.progress, id);
    const next = state.progress.goal ? route(state.map, state.progress, state.progress.goal, state.settings.strategy)[0] : null;
    outcome.replaceChildren(
      h(
        "section",
        { class: `card ${mastered ? "win" : "notice"}` },
        h(
          "p",
          {},
          mastered
            ? "Lesson mastered."
            : lab.hintsUsed >= 4
              ? "You finished with the full answer, so this lesson comes back for review. Try it again tomorrow without it."
              : "Not mastered yet: you need 80% on the quiz. Read the notes again and retake it.",
        ),
        h("div", { class: "row" }, next ? h("a", { class: "btn", href: `#/lesson/${next}` }, "Next lesson") : null, h("a", { class: "ghost btn", href: "#/" }, "Skill map")),
      ),
    );
  };

  const header = h(
    "section",
    { class: "card" },
    h("p", { class: "muted" }, h("a", { href: "#/" }, "← Skill map"), " · ", milestone(lesson.milestone).title),
    h("h1", {}, lesson.title),
    lesson.no_test_out ? h("p", { class: "tag" }, "Safety lesson: required for everyone") : null,
    h("dl", {}, h("dt", {}, "You need"), h("dd", {}, lesson.before), h("dt", {}, "You'll be able to"), h("dd", {}, lesson.after)),
  );
  const notes = h(
    "section",
    { class: "card notes" },
    h("div", { class: "row between" }, h("h2", {}, "Notes"), speakButton(() => lesson.notes.join(" "))),
    lesson.notes.map((p) => h("p", {}, p)),
  );
  const labCard = labPanel(lesson.lab, { onDone: (r) => ((lab = r), finish()) });
  const quizCard = quizPanel(lesson.quiz, { onDone: (r) => ((quiz = r), finish()) });
  const middle = state.settings.order === "reading-first" ? [notes, labCard] : [labCard, h("details", { class: "card" }, h("summary", {}, "Notes (read any time)"), notes)];
  return [header, ...middle, quizCard, outcome];
}

// ---------- placement ----------

function placementView() {
  const p = state.map.placement;
  let items = null;
  const out = h("div");
  const finish = (labPassed) => {
    const results = p.items.map((it, i) => ({ lesson: it.lesson, correct: items[i] }));
    state.progress = recordPlacement(state.map, state.progress, { items: results, labPassedFor: labPassed ? p.lab.covers : [] });
    commit();
    const tested = Object.entries(state.progress.lessons).filter(([, e]) => e.testedOut).length;
    state.notice = tested ? `Placement done: ${tested} lesson(s) tested out.` : "Placement done. You'll start at the beginning, which is the right place.";
    location.hash = "#/";
  };
  const quiz = quizPanel(p.items, {
    showWhy: false,
    title: "Placement: 8 questions",
    onDone: (r) => {
      items = r;
      if (!state.labOk) {
        out.replaceChildren(
          h(
            "section",
            { class: "card notice" },
            h("p", {}, "The placement lab needs the in-browser lab computer, which isn't installed here. Without it nothing can be tested out."),
            h("button", { class: "btn", onclick: () => finish(false) }, "Finish placement"),
          ),
        );
        return;
      }
      out.replaceChildren(
        labPanel({ ...p.lab, hints: [] }, { hints: false, onDone: (r2) => finish(r2.passed && !r2.selfReported) }),
        h("button", { class: "ghost", onclick: () => finish(false) }, "I can't do this one: finish placement"),
      );
    },
  });
  return [h("section", { class: "card" }, h("h1", {}, "Placement"), h("p", {}, "No hints and no explanations here: this measures where you start. Guessing only skips lessons you'd then struggle with.")), quiz, out];
}

// ---------- router ----------

function render() {
  const [, page, arg] = location.hash.split("/");
  let nodes;
  if (page === "lesson") nodes = lessonView(arg);
  else if (page === "placement") nodes = placementView();
  else nodes = home();
  view.replaceChildren(...nodes);
  view.focus();
}

async function main() {
  const res = await fetch("/content/linux.json");
  state.map = await res.json();
  const errors = validateMap(state.map);
  if (errors.length) {
    view.replaceChildren(h("pre", { class: "card" }, `This skill map has errors:\n${errors.join("\n")}`));
    return;
  }
  state.settings = { ...DEFAULT_SETTINGS, ...state.settings };
  state.labOk = await labAvailable();
  window.addEventListener("hashchange", render);
  render();
}

main();
