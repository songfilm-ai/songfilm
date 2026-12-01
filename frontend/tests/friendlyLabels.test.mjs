// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { friendlyName, shotLabel, shotList } from "../.test-dist/friendlyLabels.js";

test("outfit and character ids read as words", () => {
  assert.equal(friendlyName("street_coat"), "Street coat");
  assert.equal(friendlyName("stage-leather2"), "Stage leather 2");
  assert.equal(friendlyName("BASE"), "Base");
  assert.equal(friendlyName("  "), "  ");
  assert.equal(friendlyName("___"), "___");
  // Shot types and framings from the engine.
  assert.equal(friendlyName("broll"), "Mood shot");
  assert.equal(friendlyName("b-roll"), "Mood shot");
  assert.equal(friendlyName("lipsync"), "Singing");
  assert.equal(friendlyName("close_up"), "Close-up");
  assert.equal(friendlyName("close-up"), "Close-up");
  assert.equal(friendlyName("medium_close"), "Medium close");
});

test("prototype keys never resolve to inherited Object.prototype properties", () => {
  assert.equal(friendlyName("__proto__"), "Proto");
  assert.equal(friendlyName("constructor"), "Constructor");
  assert.equal(friendlyName("toString"), "Tostring");
  assert.equal(friendlyName("valueOf"), "Valueof");
});

test("shot ids read as shot numbers", () => {
  assert.equal(shotLabel("s001"), "Shot 1");
  assert.equal(shotLabel("s010"), "Shot 10");
  assert.equal(shotLabel("s000"), "Shot 0");
  assert.equal(shotLabel("intro_a"), "intro_a");
});

test("shot lists collapse to one prefix", () => {
  assert.equal(shotList(["s002", "s003", "s005"]), "Shots 2, 3, 5");
  assert.equal(shotList(["s004"]), "Shot 4");
  assert.equal(shotList(["s001", "custom"]), "Shot 1, custom");
  assert.equal(shotList([]), "");
});

test("shotLabel and shotList run in linear time on strings starting with s and many zeros", () => {
  const nonMatching = `s${"0".repeat(50_000)}x`;
  const allZeros = `s${"0".repeat(50_000)}`;
  const start = performance.now();
  assert.equal(shotLabel(nonMatching), nonMatching);
  assert.equal(shotLabel(allZeros), "Shot 0");
  assert.equal(shotList([allZeros, "s007"]), "Shots 0, 7");
  assert.equal(shotList([nonMatching]), nonMatching);
  assert.ok(performance.now() - start < 50);
});
