// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_REVIEW_FPS,
  DEFAULT_THUMB_TEST_BOX,
  clampDragBox,
  computeFrameStepTime,
  extractBilabialPhonemeAnchors,
  isEditableShortcutTarget,
  resolveClipFps,
  resolveThumbTestBox,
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
