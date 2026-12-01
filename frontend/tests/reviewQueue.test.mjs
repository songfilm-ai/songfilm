// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { isOpeningShot, orderShotsForReview } from "../.test-dist/reviewQueue.js";

test("isOpeningShot honors explicit boolean and falls back to start < openingSeconds", () => {
  assert.equal(isOpeningShot({ is_opening: true, start: 25.0 }, 8.0), true);
  assert.equal(isOpeningShot({ is_opening: false, start: 1.0 }, 8.0), false);
  assert.equal(isOpeningShot({ start: 0.0 }, 8.0), true);
  assert.equal(isOpeningShot({ start: 7.99 }, 8.0), true);
  assert.equal(isOpeningShot({ start: 8.0 }, 8.0), false);
  assert.equal(isOpeningShot({ start: 2.0 }, 0), false);
  assert.equal(isOpeningShot({ start: 2.0 }, -1), false);
});

test("orderShotsForReview partitions opening shots first while preserving relative order", () => {
  const shots = [
    { id: "s1", start: 12.0, is_opening: false },
    { id: "s2", start: 2.0, is_opening: true },
    { id: "s3", start: 20.0, is_opening: false },
    { id: "s4", start: 5.5, is_opening: true },
  ];
  const ordered = orderShotsForReview(shots, 8.0);
  assert.deepEqual(
    ordered.map((s) => s.id),
    ["s2", "s4", "s1", "s3"]
  );
  // Input array is not mutated.
  assert.deepEqual(
    shots.map((s) => s.id),
    ["s1", "s2", "s3", "s4"]
  );
});
