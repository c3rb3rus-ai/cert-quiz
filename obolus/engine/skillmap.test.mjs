// Tests for the Obolus skill map engine. Run: node --test obolus/
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  carryOver,
  emptyProgress,
  hintCredit,
  isMastered,
  isUnlocked,
  recordLesson,
  recordPlacement,
  route,
  validateMap,
} from "./skillmap.mjs";

// A small map: a -> b -> c (hard), d soft-needs a, m1 = {a,b}, m2 = {c} and requires m1,
// m3 = {d} and requires nothing. "safe" is a no-test-out lesson in m1.
function sampleMap() {
  return {
    id: "t",
    title: "Test track",
    lessons: [
      { id: "a", title: "A", milestone: "m1", prereqs: { hard: [], soft: [] } },
      { id: "safe", title: "Safe", milestone: "m1", prereqs: { hard: ["a"], soft: [] }, no_test_out: true },
      { id: "b", title: "B", milestone: "m1", prereqs: { hard: ["a"], soft: [] } },
      { id: "c", title: "C", milestone: "m2", prereqs: { hard: ["b"], soft: [] } },
      { id: "d", title: "D", milestone: "m3", prereqs: { hard: [], soft: ["a"] } },
    ],
    milestones: [
      { id: "m1", title: "M1", requires: [], lessons: ["a", "safe", "b"] },
      { id: "m2", title: "M2", requires: ["m1"], lessons: ["c"] },
      { id: "m3", title: "M3", requires: [], lessons: ["d"] },
    ],
  };
}

test("a valid map has no errors", () => {
  assert.deepEqual(validateMap(sampleMap()), []);
});

test("validation catches unknown prerequisites, cycles and orphan milestones", () => {
  const map = sampleMap();
  map.lessons[0].prereqs.hard = ["c"]; // a needs c, c needs b, b needs a: cycle
  map.lessons[3].prereqs.soft = ["nope"];
  map.milestones[1].lessons.push("ghost");
  const errors = validateMap(map).join("\n");
  assert.match(errors, /cycle/);
  assert.match(errors, /unknown prerequisite "nope"/);
  assert.match(errors, /unknown lesson "ghost"/);
});

test("hint credit falls with each rung and a full answer earns nothing", () => {
  assert.equal(hintCredit(0), 1);
  assert.ok(hintCredit(1) < 1 && hintCredit(1) > hintCredit(2));
  assert.ok(hintCredit(3) > 0);
  assert.equal(hintCredit(4), 0); // rung 4 is the full answer
});

test("a lesson is mastered only with a good quiz and a lab done without the full answer", () => {
  let p = emptyProgress();
  p = recordLesson(p, "a", { quiz: 1, hintsUsed: 4 });
  assert.equal(isMastered(p, "a"), false, "full answer means not mastered");
  assert.ok(p.review.includes("a"), "it comes back in review");
  p = recordLesson(p, "a", { quiz: 0.6, hintsUsed: 0 });
  assert.equal(isMastered(p, "a"), false, "quiz under 80% is not mastery");
  p = recordLesson(p, "a", { quiz: 0.8, hintsUsed: 1 });
  assert.equal(isMastered(p, "a"), true);
  assert.equal(p.review.includes("a"), false, "mastery clears the review entry");
});

test("hard prerequisites lock a lesson, soft ones do not", () => {
  const map = sampleMap();
  const p = emptyProgress();
  assert.equal(isUnlocked(map, p, "a"), true);
  assert.equal(isUnlocked(map, p, "b"), false);
  assert.equal(isUnlocked(map, p, "d"), true, "soft prerequisite only recommends");
});

test("placement tests out lessons whose items were all right and whose lab passed", () => {
  const map = sampleMap();
  let p = emptyProgress();
  p = recordPlacement(map, p, {
    items: [
      { lesson: "a", correct: true },
      { lesson: "a", correct: true },
      { lesson: "b", correct: true },
      { lesson: "b", correct: false },
    ],
    labPassedFor: ["a", "b"],
  });
  assert.equal(isMastered(p, "a"), true);
  assert.equal(p.lessons.a.testedOut, true);
  assert.equal(isMastered(p, "b"), false, "one wrong item means no test-out");
});

test("placement never tests out a no-test-out lesson", () => {
  const map = sampleMap();
  const p = recordPlacement(map, emptyProgress(), {
    items: [{ lesson: "safe", correct: true }],
    labPassedFor: ["safe"],
  });
  assert.equal(isMastered(p, "safe"), false);
});

test("placement without a passed lab tests out nothing", () => {
  const map = sampleMap();
  const p = recordPlacement(map, emptyProgress(), { items: [{ lesson: "a", correct: true }], labPassedFor: [] });
  assert.equal(isMastered(p, "a"), false);
});

test("the fastest route covers only what the goal needs, in prerequisite order", () => {
  const map = sampleMap();
  assert.deepEqual(route(map, emptyProgress(), "m2", "fastest"), ["a", "safe", "b", "c"]);
  assert.deepEqual(route(map, emptyProgress(), "m3", "fastest"), ["d"], "soft prerequisites are skipped");
});

test("the fastest route skips mastered lessons", () => {
  const map = sampleMap();
  let p = emptyProgress();
  p = recordLesson(p, "a", { quiz: 1, hintsUsed: 0 });
  assert.deepEqual(route(map, p, "m1", "fastest"), ["safe", "b"]);
});

test("keep-options-open adds soft prerequisites, most-shared lessons first", () => {
  const map = sampleMap();
  // a feeds m1, m2 (through b) and m3 (soft), so it is the most shared lesson.
  assert.deepEqual(route(map, emptyProgress(), "m3", "keep-open"), ["a", "d"]);
  assert.deepEqual(route(map, emptyProgress(), "m2", "keep-open"), ["a", "safe", "b", "c"]);
});

test("pivoting shows what carries over and what is left", () => {
  const map = sampleMap();
  let p = emptyProgress();
  for (const id of ["a", "safe", "b"]) p = recordLesson(p, id, { quiz: 1, hintsUsed: 0 });
  assert.deepEqual(carryOver(map, p, "m2"), { carried: ["a", "safe", "b"], remaining: ["c"] });
  assert.deepEqual(carryOver(map, p, "m3"), { carried: ["a"], remaining: ["d"] });
});

test("an unknown goal is an error, not an empty route", () => {
  assert.throws(() => route(sampleMap(), emptyProgress(), "nope", "fastest"), /unknown milestone/);
});

test("a self-reported lab can master a lesson but is marked as unchecked", () => {
  const p = recordLesson(emptyProgress(), "a", { quiz: 1, hintsUsed: 0, selfReported: true });
  assert.equal(isMastered(p, "a"), true);
  assert.equal(p.lessons.a.selfReported, true);
});

test("recording does not change the progress object it was given", () => {
  const p = emptyProgress();
  recordLesson(p, "a", { quiz: 1, hintsUsed: 0 });
  assert.deepEqual(p, emptyProgress());
});
