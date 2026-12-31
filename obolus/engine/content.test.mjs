// The shipped skill maps load cleanly through the engine and route in the intended order.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { emptyProgress, route, validateMap } from "./skillmap.mjs";

const linux = JSON.parse(readFileSync(new URL("../content/linux.json", import.meta.url), "utf8"));

test("the Linux map passes the engine's own checks", () => {
  assert.deepEqual(validateMap(linux), []);
});

test("Milestone 1 routes through its five lessons in order", () => {
  assert.deepEqual(route(linux, emptyProgress(), "m1-navigate", "fastest"), [
    "l1-where-am-i",
    "l2-paths",
    "l3-reading-files",
    "l4-finding-things",
    "l5-read-before-you-run",
  ]);
});

test("planned milestones route through Milestone 1 first", () => {
  const r = route(linux, emptyProgress(), "m4-ssh-keys", "fastest");
  assert.equal(r[0], "l1-where-am-i");
});
