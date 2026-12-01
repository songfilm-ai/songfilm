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

test("normalizeBibleRule strips control/bidi chars, collapses whitespace, and caps by code points", () => {
  assert.equal(normalizeBibleRule("  \n\t\r\u0000\u202e "), "");
  assert.equal(
    normalizeBibleRule("  Render\tmatte\nskin\u0007\u202e  texture. \r\n"),
    "Render matte skin texture."
  );
  const longRule = "A".repeat(240);
  assert.equal(normalizeBibleRule(longRule).length, 200);

  // Surrogate pairs (emoji) must never be split into lone surrogates at the 200-char boundary
  const withEmojiAtBoundary = "A".repeat(199) + "🎬" + "B".repeat(10);
  const sliced = normalizeBibleRule(withEmojiAtBoundary);
  assert.equal(Array.from(sliced).length, 200);
  assert.equal(sliced, "A".repeat(199) + "🎬");
  assert.equal(sliced.isWellFormed(), true);
});

test("hasVisualBibleRule matches case-insensitively and ignores trailing periods", () => {
  const existing = ["Render natural matte skin texture."];
  assert.equal(hasVisualBibleRule(existing, "render natural matte skin texture"), true);
  assert.equal(hasVisualBibleRule(existing, "Keep motivated rim lighting."), false);
  assert.equal(hasVisualBibleRule(existing, "   "), false);
});

test("appendVisualBibleRule preserves existing rules verbatim, returns discriminated reason, and respects max cap", () => {
  const longExisting = "Keep motivated rim lighting across all rooftop cuts: " + "R".repeat(240);
  const existing = [longExisting];
  const first = appendVisualBibleRule(existing, "Render matte skin texture with visible pores.");
  assert.equal(first.added, true);
  assert.equal(first.reason, "added");
  assert.deepEqual(first.rules, [
    longExisting,
    "Render matte skin texture with visible pores.",
  ]);
  // Existing >200-char rule was preserved verbatim without truncation
  assert.equal(first.rules[0].length, longExisting.length);
  // Original array not mutated
  assert.equal(existing.length, 1);

  const dup = appendVisualBibleRule(first.rules, "render matte skin texture with visible pores");
  assert.equal(dup.added, false);
  assert.equal(dup.reason, "duplicate");
  assert.deepEqual(dup.rules, first.rules);

  const blank = appendVisualBibleRule(first.rules, " \n\t ");
  assert.equal(blank.added, false);
  assert.equal(blank.reason, "invalid");
  assert.deepEqual(blank.rules, first.rules);

  const full = Array.from({ length: 50 }, (_, idx) => `Rule ${idx + 1}`);
  const capped = appendVisualBibleRule(full, "Rule 51");
  assert.equal(capped.added, false);
  assert.equal(capped.reason, "limit_reached");
  assert.equal(capped.rules.length, 50);
});

test("hasVisualBibleRule strips trailing periods in linear time on repeated dots", () => {
  const adversarial = ".".repeat(50_000) + "x";
  const trailing = "x" + ".".repeat(50_000);
  const started = performance.now();
  assert.equal(hasVisualBibleRule([adversarial], "other"), false);
  assert.equal(hasVisualBibleRule([trailing], "x"), true);
  assert.equal(hasVisualBibleRule(["keep lighting"], "keep lighting..."), true);
  assert.ok(performance.now() - started < 500);
});
