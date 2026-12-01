// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  candidateTarget,
  isBaseKey,
  referenceKeyFor,
} from "../.test-dist/referenceTargets.js";

const witch = [{ id: null, wardrobeIds: ["heavy_wool_dress", "charred_dress"] }];

test("referenceKeyFor maps base selection to the first outfit, or 'base' with none", () => {
  assert.equal(referenceKeyFor(["heavy_wool_dress", "charred_dress"], ""), "heavy_wool_dress");
  assert.equal(referenceKeyFor(["heavy_wool_dress", "charred_dress"], "charred_dress"), "charred_dress");
  assert.equal(referenceKeyFor([], null), "base");
  assert.equal(isBaseKey(["heavy_wool_dress", "charred_dress"], "heavy_wool_dress"), true);
  assert.equal(isBaseKey(["heavy_wool_dress", "charred_dress"], "charred_dress"), false);
});

test("candidateTarget sorts a single character's files by outfit", () => {
  assert.deepEqual(candidateTarget("assets/reference/charred_dress_candidate_02.png", witch), {
    characterId: null,
    stateKey: "charred_dress",
    kind: "candidate",
    number: 2,
  });
  assert.deepEqual(candidateTarget("assets/reference/heavy_wool_dress_sheet.png", witch), {
    characterId: null,
    stateKey: "heavy_wool_dress",
    kind: "sheet",
    number: null,
  });
  assert.equal(
    candidateTarget("assets/reference/heavy_wool_dress_seed_candidate_01.png", witch)?.kind,
    "seed"
  );
  assert.equal(
    candidateTarget("assets/reference/charred_dress_video_candidate_03.mp4", witch)?.stateKey,
    "charred_dress"
  );
  assert.equal(candidateTarget("assets/reference/mystery.png", witch), null);
  assert.equal(candidateTarget("assets/reference/other_outfit_candidate_01.png", witch), null);
});

test("candidateTarget handles a character without outfits ('base')", () => {
  const solo = [{ id: null, wardrobeIds: [] }];
  assert.equal(candidateTarget("assets/reference/base_candidate_01.png", solo)?.stateKey, "base");
});

test("candidateTarget resolves prefixed names in multi-character projects", () => {
  const cast = [
    { id: "witch", wardrobeIds: ["wool", "charred"] },
    { id: "hunter", wardrobeIds: [] },
  ];
  assert.deepEqual(candidateTarget("assets/reference/witch_charred_candidate_01.png", cast), {
    characterId: "witch",
    stateKey: "charred",
    kind: "candidate",
    number: 1,
  });
  assert.equal(
    candidateTarget("assets/reference/hunter_base_candidate_02.png", cast)?.characterId,
    "hunter"
  );
  // A character's base written as "<id>_base" resolves to its first outfit key.
  assert.equal(candidateTarget("assets/reference/witch_base_sheet.png", cast)?.stateKey, "wool");
  // Bare outfit names are ambiguous with several characters.
  assert.equal(candidateTarget("assets/reference/charred_candidate_01.png", cast), null);
});
