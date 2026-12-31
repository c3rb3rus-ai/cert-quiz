// Obolus skill map engine. Pure functions over a skill map (lessons with hard and soft
// prerequisites, grouped into milestones) and a learner's progress. No I/O, no DOM, so the
// same module runs in the browser now and in a Worker later. Progress objects are never
// mutated: every record* function returns a new one.

export const MASTERY_QUIZ = 0.8; // quiz share needed for a lesson to count as mastered
const HINT_CREDIT = [1, 0.9, 0.75, 0.5, 0]; // lab credit by hint rungs used; rung 4 = full answer

export function emptyProgress() {
  return { version: 1, goal: null, lessons: {}, review: [] };
}

export function hintCredit(hintsUsed) {
  const i = Math.max(0, Math.min(HINT_CREDIT.length - 1, Math.trunc(hintsUsed)));
  return HINT_CREDIT[i];
}

function lessonIndex(map) {
  return new Map(map.lessons.map((l) => [l.id, l]));
}

function milestoneById(map, id) {
  const m = map.milestones.find((x) => x.id === id);
  if (!m) throw new Error(`unknown milestone "${id}"`);
  return m;
}

// Returns a list of human-readable problems; empty means the map is usable.
export function validateMap(map) {
  const errors = [];
  const lessons = lessonIndex(map);
  if (lessons.size !== map.lessons.length) errors.push("duplicate lesson id");
  const milestoneIds = new Set(map.milestones.map((m) => m.id));
  for (const l of map.lessons) {
    for (const kind of ["hard", "soft"]) {
      for (const p of l.prereqs?.[kind] ?? []) {
        if (!lessons.has(p)) errors.push(`lesson "${l.id}": unknown prerequisite "${p}"`);
      }
    }
    if (!milestoneIds.has(l.milestone)) errors.push(`lesson "${l.id}": unknown milestone "${l.milestone}"`);
  }
  for (const m of map.milestones) {
    for (const id of m.lessons) if (!lessons.has(id)) errors.push(`milestone "${m.id}": unknown lesson "${id}"`);
    for (const id of m.requires ?? []) if (!milestoneIds.has(id)) errors.push(`milestone "${m.id}": unknown milestone "${id}"`);
  }
  // Cycle check over hard + soft edges (a soft cycle would still make routes loop).
  const state = new Map(); // 1 = visiting, 2 = done
  const visit = (id, stack) => {
    if (state.get(id) === 2 || !lessons.has(id)) return;
    if (state.get(id) === 1) {
      errors.push(`prerequisite cycle: ${[...stack, id].join(" -> ")}`);
      return;
    }
    state.set(id, 1);
    const l = lessons.get(id);
    for (const p of [...(l.prereqs?.hard ?? []), ...(l.prereqs?.soft ?? [])]) visit(p, [...stack, id]);
    state.set(id, 2);
  };
  for (const l of map.lessons) visit(l.id, []);
  return errors;
}

export function isMastered(progress, lessonId) {
  return progress.lessons[lessonId]?.mastered === true;
}

export function isUnlocked(map, progress, lessonId) {
  const l = lessonIndex(map).get(lessonId);
  if (!l) throw new Error(`unknown lesson "${lessonId}"`);
  return (l.prereqs?.hard ?? []).every((p) => isMastered(progress, p));
}

function withLesson(progress, lessonId, entry, inReview) {
  const review = progress.review.filter((id) => id !== lessonId);
  if (inReview) review.push(lessonId);
  return { ...progress, lessons: { ...progress.lessons, [lessonId]: entry }, review };
}

// quiz: share of the lesson quiz answered right (0..1); hintsUsed: rungs of the lab's hint ladder;
// selfReported: the learner says they did the lab where nothing could check it.
export function recordLesson(progress, lessonId, { quiz, hintsUsed, selfReported = false }) {
  const labCredit = hintCredit(hintsUsed);
  const mastered = quiz >= MASTERY_QUIZ && labCredit > 0;
  const prev = progress.lessons[lessonId] ?? { attempts: 0 };
  const entry = { ...prev, attempts: prev.attempts + 1, quiz, labCredit, mastered, testedOut: false, selfReported };
  return withLesson(progress, lessonId, entry, labCredit === 0);
}

// result.items: [{lesson, correct}], result.labPassedFor: lessons the placement lab covered and passed.
// A lesson tests out only if every placement item for it was right AND the lab covered it,
// and it is not marked no_test_out.
export function recordPlacement(map, progress, result) {
  const byLesson = new Map();
  for (const it of result.items) {
    const ok = byLesson.get(it.lesson) ?? true;
    byLesson.set(it.lesson, ok && it.correct);
  }
  const lessons = lessonIndex(map);
  const labOk = new Set(result.labPassedFor ?? []);
  let p = { ...progress, placementDone: true };
  for (const [id, allRight] of byLesson) {
    const l = lessons.get(id);
    if (!l || l.no_test_out || !allRight || !labOk.has(id) || isMastered(p, id)) continue;
    p = withLesson(p, id, { attempts: 0, quiz: 1, labCredit: 1, mastered: true, testedOut: true }, false);
  }
  return p;
}

// Lessons a milestone needs: its own, those of the milestones it requires, and their hard
// prerequisites (plus soft ones when includeSoft).
function closure(map, goalId, includeSoft) {
  const lessons = lessonIndex(map);
  const need = new Set();
  const addLesson = (id) => {
    if (need.has(id)) return;
    need.add(id);
    const l = lessons.get(id);
    for (const p of l.prereqs?.hard ?? []) addLesson(p);
    if (includeSoft) for (const p of l.prereqs?.soft ?? []) addLesson(p);
  };
  const seen = new Set();
  const addMilestone = (mid) => {
    if (seen.has(mid)) return;
    seen.add(mid);
    const m = milestoneById(map, mid);
    for (const r of m.requires ?? []) addMilestone(r);
    for (const id of m.lessons) addLesson(id);
  };
  addMilestone(goalId);
  return need;
}

// How many milestones each lesson feeds (counting soft links): the "shared" score.
function shareCounts(map) {
  const counts = new Map(map.lessons.map((l) => [l.id, 0]));
  for (const m of map.milestones) for (const id of closure(map, m.id, true)) counts.set(id, counts.get(id) + 1);
  return counts;
}

// Prerequisite order. Ties are broken by `priority` (higher first), then by map order.
function ordered(map, ids, priority) {
  const lessons = lessonIndex(map);
  const pos = new Map(map.lessons.map((l, i) => [l.id, i]));
  const remaining = new Set(ids);
  const out = [];
  while (remaining.size) {
    const ready = [...remaining].filter((id) => {
      const l = lessons.get(id);
      return [...(l.prereqs?.hard ?? []), ...(l.prereqs?.soft ?? [])].every((p) => !remaining.has(p));
    });
    ready.sort((x, y) => (priority.get(y) ?? 0) - (priority.get(x) ?? 0) || pos.get(x) - pos.get(y));
    out.push(ready[0]);
    remaining.delete(ready[0]);
  }
  return out;
}

// strategy "fastest": only what the goal needs (hard links). "keep-open": soft prerequisites
// too, most-shared lessons first, so a later pivot wastes less.
export function route(map, progress, goalId, strategy = "fastest") {
  const keepOpen = strategy === "keep-open";
  const ids = [...closure(map, goalId, keepOpen)].filter((id) => !isMastered(progress, id));
  return ordered(map, ids, keepOpen ? shareCounts(map) : new Map());
}

// On a goal change: which mastered lessons count toward the new goal, and what is left.
export function carryOver(map, progress, goalId) {
  const all = ordered(map, [...closure(map, goalId, true)], new Map());
  return {
    carried: all.filter((id) => isMastered(progress, id)),
    remaining: route(map, progress, goalId, "fastest"),
  };
}
