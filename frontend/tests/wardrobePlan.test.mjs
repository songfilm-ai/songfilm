// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { applyOutfitFrom, outfitUsage, showsCharacter } from "../.test-dist/wardrobePlan.js";

const outfits = ["clean_wool_dress", "scorched_dress"];
const shots = [
  { id: "s001", type: "lipsync", wardrobe: "clean_wool_dress" },
  { id: "s002", type: "broll", wardrobe: null },
  { id: "s003", type: "performance", wardrobe: "clean_wool_dress" },
  { id: "s004", type: "lipsync", wardrobe: "clean_wool_dress" },
  { id: "s005", type: "broll", wardrobe: null },
];

test("outfitUsage counts character shots and flags unused outfits", () => {
  assert.deepEqual(outfitUsage(shots, outfits), [
    { id: "clean_wool_dress", shotCount: 3, firstShotId: "s001" },
    { id: "scorched_dress", shotCount: 0, firstShotId: null },
  ]);
  assert.equal(showsCharacter({ id: "x", type: "broll" }), false);
});

test("applyOutfitFrom switches character shots from the chosen shot onward", () => {
  const next = applyOutfitFrom(shots, "s003", "scorched_dress", outfits);
  assert.deepEqual(
    next.map((s) => s.wardrobe),
    ["clean_wool_dress", null, "scorched_dress", "scorched_dress", null]
  );
  // Input is not mutated.
  assert.equal(shots[2].wardrobe, "clean_wool_dress");
});

test("applyOutfitFrom never moves a shot back to an earlier outfit", () => {
  const three = ["a", "b", "c"];
  const list = [
    { id: "s1", type: "lipsync", wardrobe: "a" },
    { id: "s2", type: "lipsync", wardrobe: "c" },
    { id: "s3", type: "lipsync", wardrobe: null },
  ];
  assert.deepEqual(
    applyOutfitFrom(list, "s1", "b", three).map((s) => s.wardrobe),
    ["b", "c", "b"]
  );
});

test("applyOutfitFrom ignores unknown shots or outfits", () => {
  assert.deepEqual(applyOutfitFrom(shots, "nope", "scorched_dress", outfits), shots);
  assert.deepEqual(applyOutfitFrom(shots, "s003", "nope", outfits), shots);
});
