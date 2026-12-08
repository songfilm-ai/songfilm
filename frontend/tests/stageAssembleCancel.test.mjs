// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const TYPES_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/types.ts"),
  "utf8"
);
const API_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/api.ts"),
  "utf8"
);
const STAGE_ASSEMBLE_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/StageAssemble.tsx"),
  "utf8"
);

test("FinalRenderStatus includes cancelled and PipelineSettings includes max_gpu_seconds_per_run", () => {
  assert.match(
    TYPES_SRC,
    /export type FinalRenderStatus\s*=\s*"queued"\s*\|\s*"running"\s*\|\s*"completed"\s*\|\s*"failed"\s*\|\s*"cancelled";/
  );
  assert.match(TYPES_SRC, /max_gpu_seconds_per_run\?:\s*number\s*\|\s*null;/);
});

test("api.cancelFinalRender posts to /final-render/cancel", () => {
  assert.match(
    API_SRC,
    /cancelFinalRender\(projectId:\s*string\):\s*Promise<ProjectDetail>\s*\{[\s\S]*?\/api\/projects\/\$\{encodeURIComponent\(projectId\)\}\/final-render\/cancel[\s\S]*?method:\s*"POST"/
  );
});

test("StageAssemble renders Cancel Final Render button when rendering and preserves strip_metadata default", () => {
  assert.match(STAGE_ASSEMBLE_SRC, /const \[cancellingFinal,\s*setCancellingFinal\]\s*=\s*useState\(false\)/);
  assert.match(STAGE_ASSEMBLE_SRC, /api\.cancelFinalRender\(targetProjectId\)/);
  assert.match(STAGE_ASSEMBLE_SRC, /activeProjectIdRef\.current\s*!==\s*targetProjectId/);
  assert.match(STAGE_ASSEMBLE_SRC, /\{isFinalRendering\s*&&\s*\(/);
  assert.match(STAGE_ASSEMBLE_SRC, /disabled=\{cancellingFinal\}/);
  assert.match(STAGE_ASSEMBLE_SRC, /Cancel Final Render/);
  assert.match(STAGE_ASSEMBLE_SRC, /finalRender\?\.status\s*===\s*"cancelled"/);
  assert.match(STAGE_ASSEMBLE_SRC, /ps\?\.strip_metadata\s*\?\?\s*true/);
});
