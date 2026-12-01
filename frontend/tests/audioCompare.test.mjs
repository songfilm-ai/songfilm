// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  canLoudnessMatch,
  effectiveVolume,
  formatGainDb,
  formatLufs,
  loudnessMatchGains,
  polishCacheKey,
  userVolumeFromElement,
} from "../.test-dist/audioCompare.js";

test("loudnessMatchGains attenuates the louder polished side", () => {
  const gains = loudnessMatchGains(-17, -11);
  assert.equal(gains.original, 1);
  assert.ok(Math.abs(20 * Math.log10(gains.polished) - -6) < 1e-9);
});

test("loudnessMatchGains attenuates the louder original side", () => {
  const gains = loudnessMatchGains(-9, -14);
  assert.equal(gains.polished, 1);
  assert.ok(Math.abs(20 * Math.log10(gains.original) - -5) < 1e-9);
});

test("loudnessMatchGains is unity when equal or a measurement is missing", () => {
  assert.deepEqual(loudnessMatchGains(-14, -14), { original: 1, polished: 1 });
  assert.deepEqual(loudnessMatchGains(null, -14), { original: 1, polished: 1 });
  assert.deepEqual(loudnessMatchGains(-14, undefined), { original: 1, polished: 1 });
  assert.deepEqual(loudnessMatchGains(Number.NaN, -14), { original: 1, polished: 1 });
  assert.equal(canLoudnessMatch(-14, null), false);
  assert.equal(canLoudnessMatch(-14, -11), true);
});

test("effectiveVolume and userVolumeFromElement round-trip and clamp", () => {
  const gain = 0.5;
  assert.equal(effectiveVolume(0.8, gain), 0.4);
  assert.equal(userVolumeFromElement(0.4, gain), 0.8);
  // Slider pushed to max on an attenuated side cannot exceed unity user volume
  assert.equal(userVolumeFromElement(1, gain), 1);
  assert.equal(effectiveVolume(2, 1), 1);
  assert.equal(effectiveVolume(-1, 1), 0);
  assert.equal(userVolumeFromElement(0.3, 0), 0.3);
});

test("formatGainDb and formatLufs", () => {
  assert.equal(formatGainDb(1), "");
  assert.equal(formatGainDb(Math.pow(10, -3 / 20)), "-3.0 dB");
  assert.equal(formatLufs(-14.04), "-14.0 LUFS");
  assert.equal(formatLufs(null), "—");
});

test("polishCacheKey prefers audio_polished_at and falls back to preset and LUFS", () => {
  assert.equal(
    polishCacheKey({
      audio_polished_at: "2026-11-26T12:00:00.000001+00:00",
      audio_polish_preset: "streaming",
      audio_original_lufs: -18,
      audio_polished_lufs: -14,
    }),
    "2026-11-26T12:00:00.000001+00:00"
  );
  assert.equal(
    polishCacheKey({
      audio_polished_at: null,
      audio_polish_preset: "punchy",
      audio_original_lufs: -18.2,
      audio_polished_lufs: -11.0,
    }),
    "punchy_-18.20_-11.00"
  );
  assert.equal(
    polishCacheKey({
      audio_polished_at: "",
      audio_polish_preset: null,
      audio_original_lufs: Number.NaN,
      audio_polished_lufs: null,
    }),
    "polished__"
  );
});
