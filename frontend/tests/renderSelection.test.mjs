// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  isRenderable,
  planRender,
  presetIds,
  sectionIds,
  sectionNames,
} from "../.test-dist/renderSelection.js";

const shot = (id, type, section, stillStatus, videoStatus) => ({
  id,
  type,
  section,
  stillStatus,
  videoStatus,
});

const shots = [
  shot("s001", "performance", null, "passed", "passed"),
  shot("s002", "broll", "Verse 1", "passed", "pending"),
  shot("s003", "lipsync", "Verse 1", "passed", "pending"),
  shot("s004", "lipsync", "Chorus", "passed", "passed"),
  shot("s005", "lipsync", "Chorus", "pending", "pending"),
  shot("s006", "broll", "Chorus", "passed", "exhausted"),
];

test("clips render only when pending and their still has passed", () => {
  assert.equal(isRenderable(shots[1], "videos"), true);
  assert.equal(isRenderable(shots[3], "videos"), false); // clip already passed
  assert.equal(isRenderable(shots[4], "videos"), false); // still not done yet
  assert.equal(isRenderable(shots[4], "stills"), true);
});

test("presets pick pending, lip-sync, b-roll or everything", () => {
  assert.deepEqual(presetIds(shots, "pending", "videos"), ["s002", "s003"]);
  assert.deepEqual(presetIds(shots, "lipsync", "videos"), ["s003", "s004", "s005"]);
  assert.deepEqual(presetIds(shots, "broll", "videos"), ["s002", "s006"]);
  assert.equal(presetIds(shots, "all", "videos").length, 6);
});

test("sections are listed in song order and select every matching shot", () => {
  assert.deepEqual(sectionNames(shots), ["Verse 1", "Chorus"]);
  assert.deepEqual(sectionIds(shots, "Chorus"), ["s004", "s005", "s006"]);
});

test("planRender reports which ticked shots render and how many are already done", () => {
  const plan = planRender(shots, new Set(["s002", "s003", "s004", "s006"]), "videos");
  assert.deepEqual(plan.toRender, ["s002", "s003"]);
  assert.equal(plan.skipped, 2);
  assert.deepEqual(planRender(shots, new Set(), "videos"), { toRender: [], skipped: 0 });
});
