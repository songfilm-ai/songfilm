// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_REVIEW_FPS,
  DEFAULT_THUMB_TEST_BOX,
  FULL_MEDIA_RECT,
  clampDragBox,
  computeContainedMediaRect,
  computeFrameStepTime,
  extractBilabialPhonemeAnchors,
  isEditableShortcutTarget,
  mouthBoxKey,
  resolveClipFps,
  resolveThumbTestBox,
  seekVideoToRelativeTime,
  stepVideoByFrames,
} from "../.test-dist/lipsyncQaUtils.js";

test("frame stepping computes exact +/-1/fps deltas, pauses playback, and clamps bounds", () => {
  assert.equal(resolveClipFps(29.97, 24), 29.97);
  assert.equal(resolveClipFps(null, 25), 25);
  assert.equal(resolveClipFps(Number.NaN, 0), DEFAULT_REVIEW_FPS);

  assert.equal(computeFrameStepTime(1.0, 1, 24, 4.0), 1.0417);
  assert.equal(computeFrameStepTime(0.01, -1, 24, 4.0), 0);
  assert.equal(computeFrameStepTime(3.99, 1, 24, 4.0), 4.0);

  let pausedCalled = false;
  const fakeVideo = {
    currentTime: 2.0,
    duration: 4.0,
    paused: false,
    pause() {
      pausedCalled = true;
      this.paused = true;
    },
  };
  const stepped = stepVideoByFrames(fakeVideo, 1, 25);
  assert.equal(pausedCalled, true);
  assert.equal(stepped, 2.04);
  assert.equal(fakeVideo.currentTime, 2.04);
});

test("editable shortcut guard ignores text inputs and contenteditable nodes", () => {
  assert.equal(isEditableShortcutTarget({ tagName: "INPUT" }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "textarea" }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "SELECT" }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "BUTTON", isContentEditable: false }), false);
});

test("Thumb Test box resolves MediaPipe bounds, falls back safely, and clamps drag", () => {
  assert.deepEqual(resolveThumbTestBox([0.35, 0.6, 0.25, 0.16]), {
    x: 0.35,
    y: 0.6,
    w: 0.25,
    h: 0.16,
  });
  assert.deepEqual(resolveThumbTestBox(null), DEFAULT_THUMB_TEST_BOX);
  assert.deepEqual(resolveThumbTestBox([0.1, Number.NaN, 0.2, 0.2]), DEFAULT_THUMB_TEST_BOX);

  const dragged = clampDragBox({ x: 0.8, y: 0.85, w: 0.25, h: 0.2 }, 0.5, 0.5);
  assert.equal(dragged.x, 0.75);
  assert.equal(dragged.y, 0.8);
});

test("extractBilabialPhonemeAnchors extracts M/B/P closures and W lip-rounding across words", () => {
  const words = [
    { word: "Moon", start: 2.0, end: 2.4 },
    { word: "photo", start: 2.5, end: 2.8 },
    { word: "baby", start: 2.9, end: 3.4 },
    { word: "water", start: 3.5, end: 3.9 },
    { word: "write", start: 4.0, end: 4.3 },
    { word: "pulse", start: 4.4, end: 4.8 },
  ];
  const anchors = extractBilabialPhonemeAnchors(words, 2.0, 5.0);
  assert.deepEqual(
    anchors.map((a) => [a.phoneme, a.kind, a.word]),
    [
      ["M", "bilabial_closure", "Moon"],
      ["B", "bilabial_closure", "baby"],
      ["B", "bilabial_closure", "baby"],
      ["W", "lip_rounding", "water"],
      ["P", "bilabial_closure", "pulse"],
    ]
  );
  assert.ok(anchors.every((a) => a.relative_time >= 0 && a.relative_time <= 3.0));
});

test("head_handle seeking, object-contain rect, stable mouthBoxKey, and silent bt rules", () => {
  // head_handle shifts shot-relative seek into the raw clip timeline and clamps at duration
  const vid = { currentTime: 0, duration: 4.5, paused: false, pause() { this.paused = true; } };
  assert.equal(seekVideoToRelativeTime(vid, 1.25, 0.25), 1.5);
  assert.equal(vid.paused, true);
  assert.equal(seekVideoToRelativeTime(vid, 4.4, 0.25), 4.5);

  // object-contain media rect handles 9:16 pillarbox, 1:1 square, 2.39:1 letterbox, and 16:9 fill
  const vertical = computeContainedMediaRect(1600, 900, 1080, 1920);
  assert.equal(vertical.top, 0);
  assert.equal(vertical.height, 1);
  assert.ok(vertical.width < 0.35 && Math.abs(vertical.left * 2 + vertical.width - 1) < 0.002);

  const square = computeContainedMediaRect(1600, 900, 1000, 1000);
  assert.equal(square.height, 1);
  assert.equal(square.width, 0.5625);

  const scope = computeContainedMediaRect(1600, 900, 2390, 1000);
  assert.equal(scope.left, 0);
  assert.equal(scope.width, 1);
  assert.ok(scope.height < 0.8 && Math.abs(scope.top * 2 + scope.height - 1) < 0.002);

  assert.deepEqual(computeContainedMediaRect(1600, 900, 0, 0), FULL_MEDIA_RECT);

  // Primitive mouthBoxKey stays identical across fresh array references from polling
  assert.equal(mouthBoxKey([0.35, 0.6, 0.25, 0.16]), mouthBoxKey([0.35, 0.6, 0.25, 0.16]));
  assert.equal(mouthBoxKey(null), "");

  // Silent bt words (debt/doubt/subtle) are skipped while pronounced bt (obtain) stays
  const btAnchors = extractBilabialPhonemeAnchors(
    [
      { word: "debt", start: 0.0, end: 0.4 },
      { word: "doubt", start: 0.5, end: 0.9 },
      { word: "subtle", start: 1.0, end: 1.4 },
      { word: "obtain", start: 1.5, end: 1.9 },
    ],
    0,
    2.5
  );
  assert.deepEqual(btAnchors.map((a) => [a.phoneme, a.word]), [["B", "obtain"]]);
});
