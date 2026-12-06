// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { shouldAutoBuildDraftPreview } from "../.test-dist/draftPreviewUtils.js";

const STAGE_ASSEMBLE_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/StageAssemble.tsx"),
  "utf8"
);

const BASE_INPUT = {
  projectId: "proj_oss123",
  hasManifest: true,
  allVideosApproved: true,
  hasAssembledPreview: false,
  assembling: false,
  isFinalRendering: false,
  lastAutoAttemptProjectId: null,
};

test("shouldAutoBuildDraftPreview triggers once when all clips are approved and no preview exists", () => {
  assert.equal(shouldAutoBuildDraftPreview(BASE_INPUT), true);
  assert.equal(
    shouldAutoBuildDraftPreview({ ...BASE_INPUT, lastAutoAttemptProjectId: "proj_oss123" }),
    false
  );
  assert.equal(
    shouldAutoBuildDraftPreview({ ...BASE_INPUT, lastAutoAttemptProjectId: "proj_other" }),
    true
  );
});

test("shouldAutoBuildDraftPreview skips when preview exists, clips unapproved, or rendering", () => {
  assert.equal(shouldAutoBuildDraftPreview({ ...BASE_INPUT, hasAssembledPreview: true }), false);
  assert.equal(shouldAutoBuildDraftPreview({ ...BASE_INPUT, allVideosApproved: false }), false);
  assert.equal(shouldAutoBuildDraftPreview({ ...BASE_INPUT, assembling: true }), false);
  assert.equal(shouldAutoBuildDraftPreview({ ...BASE_INPUT, isFinalRendering: true }), false);
});

test("OSS StageAssemble surfaces free no-GPU preview copy and wires auto-build guard", () => {
  assert.match(STAGE_ASSEMBLE_SRC, /Free Draft Preview · No GPU Needed/);
  assert.match(STAGE_ASSEMBLE_SRC, /Make free draft preview/);
  assert.match(STAGE_ASSEMBLE_SRC, /Remake free draft preview/);
  assert.match(STAGE_ASSEMBLE_SRC, /shouldAutoBuildDraftPreview\(/);
});
