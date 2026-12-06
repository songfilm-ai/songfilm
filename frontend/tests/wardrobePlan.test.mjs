// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { applyOutfitFrom, outfitUsage, showsCharacter } from "../.test-dist/wardrobePlan.js";

const outfits = ["opening_look", "finale_look"];
const shots = [
  { id: "s001", type: "lipsync", wardrobe: "opening_look" },
  { id: "s002", type: "broll", wardrobe: null },
  { id: "s003", type: "performance", wardrobe: "opening_look" },
  { id: "s004", type: "lipsync", wardrobe: "opening_look" },
  { id: "s005", type: "broll", wardrobe: null },
];

test("outfitUsage counts character shots and flags unused outfits", () => {
  assert.deepEqual(outfitUsage(shots, outfits), [
    { id: "opening_look", shotCount: 3, firstShotId: "s001" },
    { id: "finale_look", shotCount: 0, firstShotId: null },
  ]);
  assert.equal(showsCharacter({ id: "x", type: "broll" }), false);
});

test("applyOutfitFrom switches character shots from the chosen shot onward", () => {
  const next = applyOutfitFrom(shots, "s003", "finale_look", outfits);
  assert.deepEqual(
    next.map((s) => s.wardrobe),
    ["opening_look", null, "finale_look", "finale_look", null]
  );
  // Input is not mutated.
  assert.equal(shots[2].wardrobe, "opening_look");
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
  assert.deepEqual(applyOutfitFrom(shots, "nope", "finale_look", outfits), shots);
  assert.deepEqual(applyOutfitFrom(shots, "s003", "nope", outfits), shots);
});
