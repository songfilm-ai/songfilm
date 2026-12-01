// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  buildPropFromFinding,
  classifyPropCandidate,
  slugifyPropId,
} from "../.test-dist/propHelpers.js";

test("slugifyPropId normalizes unsafe characters and avoids case-insensitive collisions", () => {
  assert.equal(slugifyPropId("Chrome Walkman!"), "chrome_walkman");
  assert.equal(slugifyPropId("--123-prop--"), "123-prop--");
  assert.equal(slugifyPropId("___"), "prop");
  assert.equal(slugifyPropId("Neon Guitar", ["neon_guitar", "NEON_GUITAR_2"]), "neon_guitar_3");
});

test("classifyPropCandidate distinguishes lockable candidate sheets from locked sheets", () => {
  const props = [{ id: "walkman", name: "Chrome Walkman" }];
  assert.deepEqual(
    classifyPropCandidate("assets/props/walkman_candidate_01.png", props),
    { propId: "walkman", propName: "Chrome Walkman", lockable: true }
  );
  assert.deepEqual(
    classifyPropCandidate("assets/props/walkman.png", props),
    { propId: "walkman", propName: "Chrome Walkman", lockable: false }
  );
  assert.deepEqual(
    classifyPropCandidate("assets/props/unknown_prop_candidate_01.png", props),
    { propId: "unknown_prop", propName: "unknown prop", lockable: false }
  );
});

test("buildPropFromFinding title-cases name, deduplicates sections, and avoids id collisions", () => {
  const created = buildPropFromFinding(
    { noun: "silver microphone", sections: ["Verse 1", "Chorus", "Verse 1", " "] },
    [{ id: "silver_microphone", name: "Silver Microphone" }]
  );
  assert.deepEqual(created, {
    id: "silver_microphone_2",
    name: "Silver Microphone",
    description: "",
    sections: ["Verse 1", "Chorus"],
  });
});

test("slugifyPropId handles long repeated underscores in linear time", () => {
  const start = performance.now();
  assert.equal(slugifyPropId(`${"_".repeat(50_000)}prop${"_".repeat(50_000)}`), "prop");
  assert.equal(slugifyPropId("_".repeat(50_000)), "prop");
  assert.ok(performance.now() - start < 50);
});
