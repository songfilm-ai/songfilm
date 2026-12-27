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
  normalizeLipsyncShareOption,
} from "../.test-dist/lipsyncShare.js";

const FRONTEND_SRC = path.resolve(import.meta.dirname, "../src");
const readSrc = (rel) => fs.readFileSync(path.join(FRONTEND_SRC, rel), "utf8");

test("normalizeLipsyncShareOption defaults to 0.35 and normalizes float drift and bounds", () => {
  assert.equal(DEFAULT_LIPSYNC_SHARE, 0.35);
  assert.equal(DEFAULT_LIPSYNC_SHARE_OPTION, "0.35");
  assert.equal(normalizeLipsyncShareOption(undefined), "0.35");
  assert.equal(normalizeLipsyncShareOption(Number.NaN), "0.35");
  assert.equal(normalizeLipsyncShareOption(Number.POSITIVE_INFINITY), "0.35");
  assert.equal(normalizeLipsyncShareOption(null), "unlimited");
  assert.equal(normalizeLipsyncShareOption(0.35000000004), "0.35");
  assert.equal(normalizeLipsyncShareOption(0.45), "0.45");
  assert.equal(normalizeLipsyncShareOption(0.2), "0.2");
  assert.equal(normalizeLipsyncShareOption(0.7), "0.7");
  assert.equal(normalizeLipsyncShareOption(-0.2), "0");
  assert.equal(normalizeLipsyncShareOption(1.5), "1");
  assert.equal(SINGING_SHARE_PRESET_VALUES.has("0.35"), true);
  assert.equal(SINGING_SHARE_PRESET_VALUES.has("0.45"), true);
  assert.equal(SINGING_SHARE_PRESET_VALUES.has("unlimited"), true);
});

test("StageInputs and DropStartView wire the shared 35% default preset helper", () => {
  const stageInputsSrc = readSrc("components/StageInputs.tsx");
  const dropStartSrc = readSrc("components/DropStartView.tsx");
  assert.match(stageInputsSrc, /normalizeLipsyncShareOption\(/);
  assert.match(stageInputsSrc, /SINGING_SHARE_PRESET_VALUES/);
  assert.match(stageInputsSrc, /<option value="0\.35">/);
  assert.match(stageInputsSrc, /<option value="0\.45">Balanced \(45%\)<\/option>/);
  assert.match(dropStartSrc, /normalizeLipsyncShareOption\(/);
  assert.match(dropStartSrc, /SINGING_SHARE_PRESET_VALUES/);
  assert.match(dropStartSrc, /<option value="0\.35">/);
  assert.match(dropStartSrc, /<option value="0\.45">Balanced \(45%\)<\/option>/);
});
