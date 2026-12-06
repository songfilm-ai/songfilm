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

const soloCast = [{ id: null, wardrobeIds: ["stage_outfit", "encore_outfit"] }];

test("referenceKeyFor maps base selection to the first outfit, or 'base' with none", () => {
  assert.equal(referenceKeyFor(["stage_outfit", "encore_outfit"], ""), "stage_outfit");
  assert.equal(referenceKeyFor(["stage_outfit", "encore_outfit"], "encore_outfit"), "encore_outfit");
  assert.equal(referenceKeyFor([], null), "base");
  assert.equal(isBaseKey(["stage_outfit", "encore_outfit"], "stage_outfit"), true);
  assert.equal(isBaseKey(["stage_outfit", "encore_outfit"], "encore_outfit"), false);
});

test("candidateTarget sorts a single character's files by outfit", () => {
  assert.deepEqual(candidateTarget("assets/reference/encore_outfit_candidate_02.png", soloCast), {
    characterId: null,
    stateKey: "encore_outfit",
    kind: "candidate",
    number: 2,
  });
  assert.deepEqual(candidateTarget("assets/reference/stage_outfit_sheet.png", soloCast), {
    characterId: null,
    stateKey: "stage_outfit",
    kind: "sheet",
    number: null,
  });
  assert.equal(
    candidateTarget("assets/reference/stage_outfit_seed_candidate_01.png", soloCast)?.kind,
    "seed"
  );
  assert.equal(
    candidateTarget("assets/reference/encore_outfit_video_candidate_03.mp4", soloCast)?.stateKey,
    "encore_outfit"
  );
  assert.equal(candidateTarget("assets/reference/mystery.png", soloCast), null);
  assert.equal(candidateTarget("assets/reference/other_outfit_candidate_01.png", soloCast), null);
});

test("candidateTarget handles a character without outfits ('base')", () => {
  const solo = [{ id: null, wardrobeIds: [] }];
  assert.equal(candidateTarget("assets/reference/base_candidate_01.png", solo)?.stateKey, "base");
});

test("candidateTarget resolves prefixed names in multi-character projects", () => {
  const cast = [
    { id: "lead", wardrobeIds: ["day_look", "night_look"] },
    { id: "co_lead", wardrobeIds: [] },
  ];
  assert.deepEqual(candidateTarget("assets/reference/lead_night_look_candidate_01.png", cast), {
    characterId: "lead",
    stateKey: "night_look",
    kind: "candidate",
    number: 1,
  });
  assert.equal(
    candidateTarget("assets/reference/co_lead_base_candidate_02.png", cast)?.characterId,
    "co_lead"
  );
  // A character's base written as "<id>_base" resolves to its first outfit key.
  assert.equal(candidateTarget("assets/reference/lead_base_sheet.png", cast)?.stateKey, "day_look");
  // Bare outfit names are ambiguous with several characters.
  assert.equal(candidateTarget("assets/reference/night_look_candidate_01.png", cast), null);
});
