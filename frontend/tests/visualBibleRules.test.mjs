// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  appendVisualBibleRule,
  hasVisualBibleRule,
  normalizeBibleRule,
} from "../.test-dist/visualBibleRules.js";

test("normalizeBibleRule strips control/bidi chars, collapses whitespace, and caps length", () => {
  assert.equal(normalizeBibleRule("  \n\t\r\u0000\u202e "), "");
  assert.equal(
    normalizeBibleRule("  Render\tmatte\nskin\u0007\u202e  texture. \r\n"),
    "Render matte skin texture."
  );
  const longRule = "A".repeat(240);
  assert.equal(normalizeBibleRule(longRule).length, 200);
});

test("hasVisualBibleRule matches case-insensitively and ignores trailing periods", () => {
  const existing = ["Render natural matte skin texture."];
  assert.equal(hasVisualBibleRule(existing, "render natural matte skin texture"), true);
  assert.equal(hasVisualBibleRule(existing, "Keep motivated rim lighting."), false);
  assert.equal(hasVisualBibleRule(existing, "   "), false);
});

test("appendVisualBibleRule appends cleanly, deduplicates existing rules, and respects max cap", () => {
  const existing = ["Keep motivated rim lighting."];
  const first = appendVisualBibleRule(existing, "Render matte skin texture with visible pores.");
  assert.equal(first.added, true);
  assert.deepEqual(first.rules, [
    "Keep motivated rim lighting.",
    "Render matte skin texture with visible pores.",
  ]);
  // Original array not mutated
  assert.equal(existing.length, 1);

  const dup = appendVisualBibleRule(first.rules, "keep motivated rim lighting");
  assert.equal(dup.added, false);
  assert.deepEqual(dup.rules, first.rules);

  const blank = appendVisualBibleRule(first.rules, " \n\t ");
  assert.equal(blank.added, false);
  assert.deepEqual(blank.rules, first.rules);

  const full = Array.from({ length: 50 }, (_, idx) => `Rule ${idx + 1}`);
  const capped = appendVisualBibleRule(full, "Rule 51");
  assert.equal(capped.added, false);
  assert.equal(capped.rules.length, 50);
});
