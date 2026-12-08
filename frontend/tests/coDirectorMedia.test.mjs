// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import {
  buildShotInspectionKey,
  isVisualDiagnosticPrompt,
  resolveInspectMedia,
} from "../.test-dist/coDirectorMedia.js";

const CO_DIRECTOR_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/CoDirectorPanel.tsx"),
  "utf8"
);

test("CoDirectorPanel stops hardcoding inspect_media: true and wires Attach frames toggle", () => {
  assert.doesNotMatch(CO_DIRECTOR_SRC, /inspect_media:\s*true/);
  assert.match(
    CO_DIRECTOR_SRC,
    /const \[attachFrames,\s*setAttachFrames\]\s*=\s*useState\(false\)/
  );
  assert.match(CO_DIRECTOR_SRC, /inspect_media:\s*shouldInspectMedia/);
  assert.match(CO_DIRECTOR_SRC, /resolveInspectMedia\(/);
  assert.match(CO_DIRECTOR_SRC, /buildShotInspectionKey\(/);
  assert.match(CO_DIRECTOR_SRC, /Attach frames/);
  assert.match(CO_DIRECTOR_SRC, /checked=\{attachFrames\}/);
});

test("buildShotInspectionKey formats shot and attempt numbers deterministically", () => {
  assert.equal(buildShotInspectionKey(null, 1, 1), null);
  assert.equal(buildShotInspectionKey("   ", 1, 1), null);
  assert.equal(buildShotInspectionKey("s001", null, undefined), "s001:0:0");
  assert.equal(buildShotInspectionKey("s004", 2, 3), "s004:2:3");
});

test("isVisualDiagnosticPrompt detects visual inspection intent without over-triggering on edits", () => {
  for (const diagnostic of [
    "Audit this clip for AI tells (teeth, eyelines, skin, hands, shadows)",
    "Describe how this shot looks right now and diagnose any visual or QC issues.",
    "Describe how it looks and why the lighting feels flat.",
    "Describe how this looks right now.",
    "What's wrong with this shot?",
    "Check the hands and lighting on this still.",
    "Look at this frame and tell me why the skin looks waxy.",
    "Does the wardrobe match the character sheet?",
  ]) {
    assert.equal(
      isVisualDiagnosticPrompt(diagnostic),
      true,
      `Expected diagnostic=true for: ${diagnostic}`
    );
  }

  for (const creativeEdit of [
    "",
    "   ",
    "Tighter close-up and warmer rim lighting.",
    "Make it a duet with the partner in mid-ground.",
    "Smooth out the camera motion into one continuous slow push-in.",
    "Change the setting to a desert highway at dusk.",
    "Rewrite the motion prompt for slower lateral tracking.",
  ]) {
    assert.equal(
      isVisualDiagnosticPrompt(creativeEdit),
      false,
      `Expected diagnostic=false for: ${creativeEdit}`
    );
  }
});

test("resolveInspectMedia attaches only on opt-in or first diagnostic inspection per shot attempt", () => {
  const k1 = buildShotInspectionKey("s001", 1, 1);
  const k2 = buildShotInspectionKey("s001", 2, 1);
  const inspected = new Set();

  // Creative edit with default toggle -> false
  assert.equal(
    resolveInspectMedia({
      attachFrames: false,
      message: "Make it a tighter close-up.",
      inspectionKey: k1,
      inspectedKeys: inspected,
    }),
    false
  );

  // First diagnostic turn for (s001, 1, 1) -> true
  assert.equal(
    resolveInspectMedia({
      attachFrames: false,
      message: "What's wrong with this shot?",
      inspectionKey: k1,
      inspectedKeys: inspected,
    }),
    true
  );

  // Once recorded, a second diagnostic turn for the same attempt -> false
  inspected.add(k1);
  assert.equal(
    resolveInspectMedia({
      attachFrames: false,
      message: "Audit this clip for AI tells",
      inspectionKey: k1,
      inspectedKeys: inspected,
    }),
    false
  );

  // New attempt (still #2) -> true again
  assert.equal(
    resolveInspectMedia({
      attachFrames: false,
      message: "Check the frame again.",
      inspectionKey: k2,
      inspectedKeys: inspected,
    }),
    true
  );

  // Explicit Attach frames toggle overrides -> always true
  assert.equal(
    resolveInspectMedia({
      attachFrames: true,
      message: "Make the rim light warmer.",
      inspectionKey: k1,
      inspectedKeys: inspected,
    }),
    true
  );

  // Missing shot key without opt-in -> false
  assert.equal(
    resolveInspectMedia({
      attachFrames: false,
      message: "Audit this shot.",
      inspectionKey: null,
      inspectedKeys: inspected,
    }),
    false
  );

  // Object.prototype property names must not be treated as already inspected
  for (const protoKey of ["toString", "constructor", "valueOf", "__proto__"]) {
    assert.equal(
      resolveInspectMedia({
        attachFrames: false,
        message: "Audit this shot.",
        inspectionKey: protoKey,
        inspectedKeys: {},
      }),
      true,
      `Expected protoKey ${protoKey} not to hit Object.prototype`
    );
  }
});

test("StagePrompts Re-plan passes force=true and CoDirectorPanel gates inspected key on on_topic", () => {
  const stagePromptsSrc = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/components/StagePrompts.tsx"),
    "utf8"
  );
  assert.match(stagePromptsSrc, /api\.planProject\(targetProjectId,\s*true,/);
  assert.match(
    CO_DIRECTOR_SRC,
    /if\s*\(shouldInspectMedia\s*&&\s*currentInspectionKey\s*&&\s*res\.on_topic\)/
  );
});
