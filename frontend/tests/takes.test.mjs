// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  checkLabel,
  clipFromOtherFrame,
  currentTakeNumber,
  otherTakes,
  takeVerdict,
} from "../.test-dist/takes.js";

const take = (number, extra = {}) => ({
  number,
  path: `assets/stills/s001_a0${number}.png`,
  created_at: `2026-11-26T01:0${number}:00+00:00`,
  ...extra,
});

test("current take is the selected one, else the newest", () => {
  assert.equal(currentTakeNumber({ attempts: [take(1), take(2)], selected_attempt: 1 }), 1);
  assert.equal(currentTakeNumber({ attempts: [take(1), take(2)] }), 2);
  assert.equal(currentTakeNumber({ attempts: [take(1), take(2)], selected_attempt: 9 }), 2);
  assert.equal(currentTakeNumber({ attempts: [] }), null);
});

test("other takes exclude the current one and takes without a file, newest first", () => {
  const state = {
    attempts: [take(1), take(2), take(3, { path: null, error: "ComfyUI timed out" }), take(4)],
    selected_attempt: 2,
  };
  assert.deepEqual(
    otherTakes(state).map((a) => a.number),
    [4, 1]
  );
});

test("verdict lists failed checks in plain words, hard failures first", () => {
  const verdict = takeVerdict(
    take(1, {
      qc: {
        passed: false,
        checks: [
          { name: "sharpness", status: "failed", hard: false, detail: "image is blurry" },
          { name: "identity", status: "passed", hard: true, detail: "" },
          { name: "face_framing", status: "failed", hard: true, detail: "face is 26% of frame height" },
        ],
      },
    })
  );
  assert.equal(verdict.passed, false);
  assert.deepEqual(verdict.reasons, [
    { label: "Framing", detail: "face is 26% of frame height" },
    { label: "Blurry", detail: "image is blurry" },
  ]);
  assert.deepEqual(takeVerdict(take(2, { qc: { passed: true, checks: [] } })), {
    passed: true,
    reasons: [],
  });
  assert.equal(takeVerdict(take(3, { error: "out of memory" })).reasons[0].label, "Render failed");
});

test("unknown check names are made readable", () => {
  assert.equal(checkLabel("temporal"), "Motion");
  assert.equal(checkLabel("color_drift"), "Color drift");
  assert.equal(checkLabel("constructor"), "Constructor");
  assert.equal(checkLabel("toString"), "ToString");
  assert.equal(checkLabel("__proto__"), "Proto");
});

test("a clip made before the current still, or before it was picked by hand, is from another frame", () => {
  const still = { attempts: [take(1), take(5)], selected_attempt: 5 }; // still 5 made at 01:05
  assert.equal(clipFromOtherFrame({ number: 1, created_at: "2026-11-26T01:04:00+00:00" }, still), true);
  assert.equal(clipFromOtherFrame({ number: 2, created_at: "2026-11-26T01:06:00+00:00" }, still), false);
  // Picking the older still 1 at 02:00 makes every earlier clip suspect.
  const picked = { attempts: [take(1), take(5)], selected_attempt: 1 };
  assert.equal(
    clipFromOtherFrame({ number: 2, created_at: "2026-11-26T01:06:00+00:00" }, picked, "2026-11-26T02:00:00+00:00"),
    true
  );
  assert.equal(
    clipFromOtherFrame({ number: 3, created_at: "2026-11-26T02:01:00+00:00" }, picked, "2026-11-26T02:00:00+00:00"),
    false
  );
});
