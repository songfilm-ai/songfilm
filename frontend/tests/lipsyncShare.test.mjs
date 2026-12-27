// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import {
  DEFAULT_LIPSYNC_SHARE,
  DEFAULT_LIPSYNC_SHARE_OPTION,
  SINGING_SHARE_PRESET_VALUES,
  formatLipsyncSharePercent,
  normalizeLipsyncShareOption,
  parseLipsyncShareOption,
  resolveLipsyncShareUpdate,
} from "../.test-dist/lipsyncShare.js";

const FRONTEND_SRC = path.resolve(import.meta.dirname, "../src");
const readSrc = (rel) => fs.readFileSync(path.join(FRONTEND_SRC, rel), "utf8");

test("normalizeLipsyncShareOption defaults to 0.35, snaps float drift, and preserves sub-percent custom values", () => {
  assert.equal(DEFAULT_LIPSYNC_SHARE, 0.35);
  assert.equal(DEFAULT_LIPSYNC_SHARE_OPTION, "0.35");
  assert.equal(normalizeLipsyncShareOption(undefined), "0.35");
  assert.equal(normalizeLipsyncShareOption(Number.NaN), "0.35");
  assert.equal(normalizeLipsyncShareOption(Number.POSITIVE_INFINITY), "0.35");
  assert.equal(normalizeLipsyncShareOption(Number.NEGATIVE_INFINITY), "0.35");
  assert.equal(normalizeLipsyncShareOption(null), "unlimited");
  assert.equal(normalizeLipsyncShareOption(0), "0");
  assert.equal(normalizeLipsyncShareOption(1), "1");
  assert.equal(normalizeLipsyncShareOption(0.35000000004), "0.35");
  assert.equal(normalizeLipsyncShareOption(0.45), "0.45");
  assert.equal(normalizeLipsyncShareOption(0.2), "0.2");
  assert.equal(normalizeLipsyncShareOption(0.6), "0.6");
  assert.equal(normalizeLipsyncShareOption(0.7), "0.7");
  // Sub-percent custom values must not be silently mutated to 2 decimals.
  assert.equal(normalizeLipsyncShareOption(0.125), "0.125");
  assert.equal(normalizeLipsyncShareOption(0.354), "0.354");
  assert.equal(normalizeLipsyncShareOption(0.004), "0.004");
  assert.equal(normalizeLipsyncShareOption(-0.2), "0");
  assert.equal(normalizeLipsyncShareOption(1.5), "1");
  for (const preset of ["0.2", "0.35", "0.45", "0.7", "unlimited"]) {
    assert.equal(SINGING_SHARE_PRESET_VALUES.has(preset), true);
  }
});

test("parseLipsyncShareOption and formatLipsyncSharePercent handle unlimited, zero, empty, and custom fractions", () => {
  assert.equal(parseLipsyncShareOption("unlimited"), null);
  assert.equal(parseLipsyncShareOption("0"), 0);
  assert.equal(parseLipsyncShareOption("0.35"), 0.35);
  assert.equal(parseLipsyncShareOption("0.6"), 0.6);
  assert.equal(parseLipsyncShareOption("0.125"), 0.125);
  assert.equal(parseLipsyncShareOption("1"), 1);
  // Empty/whitespace/non-finite strings fall back safely to 0.35 (never 0 or NaN -> null).
  assert.equal(parseLipsyncShareOption(""), 0.35);
  assert.equal(parseLipsyncShareOption("   "), 0.35);
  assert.equal(parseLipsyncShareOption("not-a-number"), 0.35);
  assert.equal(parseLipsyncShareOption("Infinity"), 0.35);
  assert.equal(parseLipsyncShareOption("-0.5"), 0);
  assert.equal(parseLipsyncShareOption("1.5"), 1);

  assert.equal(formatLipsyncSharePercent("0.6"), "60");
  assert.equal(formatLipsyncSharePercent("0.125"), "12.5");
  assert.equal(formatLipsyncSharePercent("0"), "0");
});

test("resolveLipsyncShareUpdate omits untouched defaults to preserve mvdirector auto-tune and sends explicit changes", () => {
  // Untouched pre-created or mvdirector 2.6.0 (0.45) project: do NOT send 0.35 override.
  assert.deepEqual(resolveLipsyncShareUpdate("0.35", 0.45, false), {
    shouldSend: false,
    value: 0.35,
  });
  assert.deepEqual(resolveLipsyncShareUpdate("0.35", undefined, false), {
    shouldSend: false,
    value: 0.35,
  });
  // Touched but unchanged vs server: no redundant overwrite.
  assert.deepEqual(resolveLipsyncShareUpdate("0.45", 0.45, true), {
    shouldSend: false,
    value: 0.45,
  });
  assert.deepEqual(resolveLipsyncShareUpdate("unlimited", null, true), {
    shouldSend: false,
    value: null,
  });
  // Explicitly changed by user (including 0% and unlimited): must send.
  assert.deepEqual(resolveLipsyncShareUpdate("0.2", 0.35, true), {
    shouldSend: true,
    value: 0.2,
  });
  assert.deepEqual(resolveLipsyncShareUpdate("0", 0.35, true), {
    shouldSend: true,
    value: 0,
  });
  assert.deepEqual(resolveLipsyncShareUpdate("unlimited", 0.35, true), {
    shouldSend: true,
    value: null,
  });
  assert.deepEqual(resolveLipsyncShareUpdate("0.35", null, true), {
    shouldSend: true,
    value: 0.35,
  });
});

test("StageInputs and DropStartView wire shared helpers without legacy 0.45 fallbacks", () => {
  const stageInputsSrc = readSrc("components/StageInputs.tsx");
  const dropStartSrc = readSrc("components/DropStartView.tsx");
  for (const src of [stageInputsSrc, dropStartSrc]) {
    assert.match(src, /normalizeLipsyncShareOption\(/);
    assert.match(src, /resolveLipsyncShareUpdate\(/);
    assert.match(src, /SINGING_SHARE_PRESET_VALUES/);
    assert.match(src, /<option value="0\.35">/);
    assert.match(src, /<option value="0\.45">Balanced \(45%\)<\/option>/);
    assert.doesNotMatch(src, /max_lipsync_share \?\? 0\.45/);
  }
  // DropStartView tracks touched state, syncs live server updates, and persists on Autopilot.
  assert.match(dropStartSrc, /userTouchedLipsyncShareRef/);
  assert.match(dropStartSrc, /\[project\?\.id,\s*project\?\.max_lipsync_share\]/);
});
