// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_SEED_PHOTOS,
  classifyPlateCandidate,
  defaultSeedAnglesForCount,
  isInternalSeedArtifact,
  orderedPlatePanels,
  orderedReferencePanels,
  plateSlug,
  safeSeedImageMimeType,
  validateSeedPhotoEntries,
  validateSketchFile,
} from "../.test-dist/continuityAssets.js";

test("defaultSeedAnglesForCount handles grid, columns, and 5+ auto-unassigned counts", () => {
  assert.deepEqual(defaultSeedAnglesForCount(0), []);
  assert.deepEqual(defaultSeedAnglesForCount(3, "grid"), [
    "front",
    "profile",
    "three_quarter",
  ]);
  assert.deepEqual(defaultSeedAnglesForCount(4, "columns"), [
    "front",
    "profile",
    "face",
    "back",
  ]);
  assert.deepEqual(defaultSeedAnglesForCount(5, "grid"), [
    "front",
    "profile",
    "three_quarter",
    "face",
    "back",
  ]);
  assert.deepEqual(defaultSeedAnglesForCount(7, "grid"), [
    "",
    "",
    "",
    "",
    "",
    "",
    "",
  ]);
});

test("validateSeedPhotoEntries enforces count, image format, uniqueness, and all-or-none angle assignment", () => {
  assert.equal(validateSeedPhotoEntries([]).ok, false);

  const eleven = Array.from({ length: MAX_SEED_PHOTOS + 1 }, (_, i) => ({
    name: `p${i}.png`,
    type: "image/png",
    size: 100,
    angle: "",
  }));
  assert.equal(validateSeedPhotoEntries(eleven).ok, false);

  const dupAngle = validateSeedPhotoEntries([
    { name: "a.png", type: "image/png", size: 100, angle: "front" },
    { name: "b.jpg", type: "image/jpeg", size: 100, angle: "front" },
  ]);
  assert.equal(dupAngle.ok, false);

  const mixedAngles = validateSeedPhotoEntries([
    { name: "a.png", type: "image/png", size: 100, angle: "front" },
    { name: "b.png", type: "image/png", size: 100, angle: "" },
  ]);
  assert.equal(mixedAngles.ok, false);

  const badType = validateSeedPhotoEntries([
    { name: "notes.txt", type: "text/plain", size: 100, angle: "front" },
  ]);
  assert.equal(badType.ok, false);

  const validTagged = validateSeedPhotoEntries([
    { name: "a.png", type: "image/png", size: 1024, angle: "front" },
    { name: "b.webp", type: "image/webp", size: 2048, angle: "back" },
  ]);
  assert.equal(validTagged.ok, true);

  const validSixAuto = validateSeedPhotoEntries(
    Array.from({ length: 6 }, (_, i) => ({
      name: `photo_${i}.jpeg`,
      size: 512,
      angle: "",
    }))
  );
  assert.equal(validSixAuto.ok, true);
});

test("orderedReferencePanels and orderedPlatePanels preserve canonical angle ordering", () => {
  const refPanels = orderedReferencePanels({
    back: "assets/reference/lead/lead_back.png",
    face: "assets/reference/lead/lead_face.png",
    front: "assets/reference/lead/lead_front.png",
    extra: "assets/reference/lead/lead_extra.png",
  });
  assert.deepEqual(
    refPanels.map((p) => p.angle),
    ["front", "face", "back", "extra"]
  );
  assert.equal(refPanels[2].label, "Back (Inferred/Seeded)");

  const platePanels = orderedPlatePanels({
    detail: "assets/plates/set/detail.png",
    wide: "assets/plates/set/wide.png",
    reverse: "assets/plates/set/reverse.png",
  });
  assert.deepEqual(
    platePanels.map((p) => p.angle),
    ["wide", "reverse", "detail"]
  );
  assert.equal(platePanels[0].label, "Wide Establishing");
  assert.equal(platePanels[1].label, "Reverse Angle");
});

test("plateSlug, classifyPlateCandidate, and isInternalSeedArtifact handle Unicode and turnaround artifacts", () => {
  assert.equal(plateSlug("Café Stage #1"), "café_stage_1");
  const settings = [{ name: "Neon Rooftop" }, { name: "Neon Rooftop Overlook" }];

  assert.deepEqual(
    classifyPlateCandidate("assets/plates/neon_rooftop_overlook_candidate_01.png", settings),
    { setName: "Neon Rooftop Overlook", kind: "single_candidate", lockableSingle: true }
  );
  assert.deepEqual(
    classifyPlateCandidate("assets/plates/neon_rooftop_sheet.png", settings),
    { setName: "Neon Rooftop", kind: "turnaround_sheet", lockableSingle: false }
  );
  assert.deepEqual(
    classifyPlateCandidate("assets/plates/neon_rooftop_turnaround_candidate_01.png", settings),
    { setName: "Neon Rooftop", kind: "turnaround_candidate", lockableSingle: false }
  );

  assert.equal(isInternalSeedArtifact("assets/reference/lead_seed_input.png"), true);
  assert.equal(isInternalSeedArtifact("assets/reference/lead_seed_candidate_01.png"), false);
});

test("validateSketchFile validates image extensions, empty files, and max size", () => {
  assert.equal(validateSketchFile({ name: "rough.png", type: "image/png", size: 4096 }).ok, true);
  assert.equal(validateSketchFile({ name: "rough.jpg", size: 1024 }).ok, true);
  assert.equal(validateSketchFile({ name: "rough.png", type: "image/png", size: 0 }).ok, false);
  assert.equal(
    validateSketchFile({ name: "huge.png", type: "image/png", size: 1024 }, 512).ok,
    false
  );
  assert.equal(validateSketchFile({ name: "doc.pdf", type: "application/pdf", size: 100 }).ok, false);
});

test("safeSeedImageMimeType allows only PNG/JPEG/WebP and rejects SVG/HTML", () => {
  assert.equal(safeSeedImageMimeType({ name: "photo.png", type: "image/png" }), "image/png");
  assert.equal(safeSeedImageMimeType({ name: "photo.jpg", type: "" }), "image/jpeg");
  assert.equal(safeSeedImageMimeType({ name: "photo.webp" }), "image/webp");
  assert.equal(safeSeedImageMimeType({ name: "payload.svg", type: "image/svg+xml" }), null);
  assert.equal(safeSeedImageMimeType({ name: "page.html", type: "text/html" }), null);
});

test("plateSlug handles long repeated underscores in linear time", () => {
  const start = performance.now();
  assert.equal(plateSlug(`${"_".repeat(50_000)}stage${"_".repeat(50_000)}`), "stage");
  assert.equal(plateSlug("_".repeat(50_000)), "set");
  assert.ok(performance.now() - start < 50);
});
