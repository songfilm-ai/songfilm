// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import {
  deriveBandLineupCharacterSlugs,
  findPreplanTurnaroundForMember,
} from "../.test-dist/bandRoster.js";
import {
  describeTurnaroundQcBadge,
  isTurnaroundGenerationAvailable,
  resolveLockedTurnaroundQc,
  resolveSinglePortraitUploadMode,
  resolveTurnaroundPreserveUploadedAngles,
  shouldFallbackToDirectUpload,
} from "../.test-dist/turnaroundQc.js";

const API_SRC = fs.readFileSync(path.resolve(import.meta.dirname, "../src/api.ts"), "utf8");
const TYPES_SRC = fs.readFileSync(path.resolve(import.meta.dirname, "../src/types.ts"), "utf8");
const STAGE_STILLS_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/StageStills.tsx"),
  "utf8"
);
const CAST_WORLD_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/CastAndWorldView.tsx"),
  "utf8"
);
const BAND_LINEUP_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/BandLineupBuilder.tsx"),
  "utf8"
);
const DROP_START_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/DropStartView.tsx"),
  "utf8"
);

test("isTurnaroundGenerationAvailable distinguishes demo, unconfigured, and live projects", () => {
  assert.equal(isTurnaroundGenerationAvailable(null), false);
  assert.equal(
    isTurnaroundGenerationAvailable({ demo_mode: true, comfy_url: "http://127.0.0.1:8188" }),
    false
  );
  assert.equal(
    isTurnaroundGenerationAvailable({ demo_mode: false, comfy_url: "" }),
    false
  );
  assert.equal(
    isTurnaroundGenerationAvailable({ demo_mode: false, comfy_url: "   " }),
    false
  );
  assert.equal(
    isTurnaroundGenerationAvailable({ demo_mode: false, comfy_url: "http://127.0.0.1:8188" }),
    true
  );
  assert.equal(
    isTurnaroundGenerationAvailable(
      { demo_mode: false, comfy_url: "" },
      { allowDemoMode: false }
    ),
    true
  );
  assert.equal(
    isTurnaroundGenerationAvailable(
      { demo_mode: false, comfy_url: "" },
      { studioMediaConfigured: true }
    ),
    true
  );
  // Explicit studioMediaConfigured === false overrides default comfy_url ("http://127.0.0.1:8188")
  // and allowDemoMode === false.
  assert.equal(
    isTurnaroundGenerationAvailable(
      { demo_mode: false, comfy_url: "http://127.0.0.1:8188" },
      { studioMediaConfigured: false }
    ),
    false
  );
  assert.equal(
    isTurnaroundGenerationAvailable(
      { demo_mode: false, comfy_url: "http://127.0.0.1:8188" },
      { allowDemoMode: false, studioMediaConfigured: false }
    ),
    false
  );
});

test("shouldFallbackToDirectUpload distinguishes unconfigured/unreachable worker errors from validation and auth errors", () => {
  assert.equal(shouldFallbackToDirectUpload(null), false);
  assert.equal(shouldFallbackToDirectUpload({ status: 503, message: "Service unavailable" }), true);
  assert.equal(shouldFallbackToDirectUpload({ status: 502, message: "Bad gateway" }), true);
  assert.equal(shouldFallbackToDirectUpload({ status: 504, message: "Gateway timeout" }), true);
  assert.equal(
    shouldFallbackToDirectUpload({ status: 500, message: "ComfyUI server unreachable: ECONNREFUSED" }),
    true
  );
  assert.equal(
    shouldFallbackToDirectUpload({
      status: 400,
      message: "The configured still workflow does not accept reference_image conditioning.",
    }),
    true
  );
  assert.equal(
    shouldFallbackToDirectUpload({ status: 400, message: "No media provider configured" }),
    true
  );

  // Validation, auth, quota, and payload-limit errors must surface directly without fallback.
  assert.equal(
    shouldFallbackToDirectUpload({ status: 400, message: "Character reference photo #1 is not a valid image." }),
    false
  );
  assert.equal(shouldFallbackToDirectUpload({ status: 401, message: "Unauthorized" }), false);
  assert.equal(shouldFallbackToDirectUpload({ status: 403, message: "Forbidden" }), false);
  assert.equal(shouldFallbackToDirectUpload({ status: 413, message: "Payload too large" }), false);
  assert.equal(shouldFallbackToDirectUpload({ status: 422, message: "Unprocessable entity" }), false);
  assert.equal(shouldFallbackToDirectUpload({ status: 429, message: "Rate limit exceeded" }), false);
});

test("resolveSinglePortraitUploadMode defaults to generate when available and falls back cleanly", () => {
  assert.equal(resolveSinglePortraitUploadMode(true, undefined), "generate");
  assert.equal(resolveSinglePortraitUploadMode(true, "generate"), "generate");
  assert.equal(resolveSinglePortraitUploadMode(true, "direct"), "direct");
  assert.equal(resolveSinglePortraitUploadMode(false, "generate"), "direct");
  assert.equal(resolveSinglePortraitUploadMode(false, undefined), "direct");
});

test("resolveLockedTurnaroundQc checks embedded turnaround_qc, sheet path, and video path", () => {
  const embedded = { passed: true, score: 0.91, issues: [] };
  const sheetQc = { passed: false, score: 0.44, issues: ["profile ear mismatch"] };
  const videoQc = { passed: true, score: 0.87, issues: [] };
  const qcMap = {
    "assets/reference/lead_sheet.png": sheetQc,
    "assets/reference/lead_turnaround.mp4": videoQc,
  };

  assert.equal(resolveLockedTurnaroundQc(null, qcMap), null);
  assert.deepEqual(
    resolveLockedTurnaroundQc(
      { sheet: "assets/reference/lead_sheet.png", turnaround_qc: embedded },
      qcMap
    ),
    embedded
  );
  assert.deepEqual(
    resolveLockedTurnaroundQc({ sheet: "assets/reference/lead_sheet.png" }, qcMap),
    sheetQc
  );
  assert.deepEqual(
    resolveLockedTurnaroundQc(
      { sheet: "assets/reference/other.png", video: "assets/reference/lead_turnaround.mp4" },
      qcMap
    ),
    videoQc
  );
});

test("describeTurnaroundQcBadge formats pass, warning, issues tooltip, and audit states", () => {
  const passBadge = describeTurnaroundQcBadge({
    passed: true,
    score: 0.92,
    issues: [],
    source_photo_audit: "applied",
    source_photo_count: 2,
  });
  assert.equal(passBadge.tone, "pass");
  assert.equal(passBadge.label, "QC Pass · 92% · Verified");
  assert.equal(passBadge.sourceAuditState, "verified");
  assert.match(passBadge.tooltip, /2 uploaded source photos/);

  const warnBadge = describeTurnaroundQcBadge({
    passed: false,
    score: 0.41,
    issues: ["glasses missing in profile", "jacket lapel shifted"],
  });
  assert.equal(warnBadge.tone, "warn");
  assert.equal(warnBadge.label, "QC Warning · 41%");
  assert.equal(warnBadge.warningDetail, "glasses missing in profile · jacket lapel shifted");
  assert.match(warnBadge.tooltip, /glasses missing in profile/);

  const gatedBadge = describeTurnaroundQcBadge({
    passed: true,
    score: 0.88,
    issues: [],
    source_photo_audit: "skipped_identity_disabled",
  });
  assert.equal(gatedBadge.tone, "warn");
  assert.equal(gatedBadge.sourceAuditState, "gated_off");
  assert.match(gatedBadge.label, /Source Check Off/);
});

test("deriveBandLineupCharacterSlugs disambiguates duplicate roles and avoids overwrites", () => {
  assert.deepEqual(
    deriveBandLineupCharacterSlugs([
      { role: "Lead Singer" },
      { role: "Guitarist" },
      { role: "Drummer" },
    ]),
    ["lead_singer", "guitarist", "drummer"]
  );

  // Two or three members sharing the same role get distinct suffixes without changing the first.
  const dupSlugs = deriveBandLineupCharacterSlugs([
    { role: "Vocalist" },
    { role: "Vocalist" },
    { role: "Vocalist" },
  ]);
  assert.deepEqual(dupSlugs, ["vocalist", "vocalist_2", "vocalist_3"]);
  assert.equal(new Set(dupSlugs).size, 3);

  // Collision with an explicitly numbered role still produces unique slugs.
  const colliding = deriveBandLineupCharacterSlugs([
    { role: "Vocalist" },
    { role: "Vocalist 2" },
    { role: "Vocalist" },
  ]);
  assert.equal(new Set(colliding).size, 3);
  assert.equal(colliding[0], "vocalist");
  assert.equal(colliding[1], "vocalist_2");
  assert.notEqual(colliding[2], "vocalist");
  assert.notEqual(colliding[2], "vocalist_2");
});

test("findPreplanTurnaroundForMember resolves disambiguated character slugs", () => {
  const preplan = {
    "vocalist:base": {
      character: "vocalist",
      state: null,
      mode: "generate",
      panels: { front: "assets/reference/preplan/vocalist/base_front.png" },
    },
    "vocalist_2:base": {
      character: "vocalist_2",
      state: null,
      mode: "direct",
      panels: { front: "assets/reference/preplan/vocalist_2/base_front.png" },
    },
    "default:base": {
      character: null,
      state: null,
      mode: "generate",
      panels: { front: "assets/reference/preplan/default/base_front.png" },
    },
  };

  assert.equal(
    findPreplanTurnaroundForMember(preplan, "vocalist")?.panels.front,
    "assets/reference/preplan/vocalist/base_front.png"
  );
  assert.equal(
    findPreplanTurnaroundForMember(preplan, "vocalist_2")?.panels.front,
    "assets/reference/preplan/vocalist_2/base_front.png"
  );
  assert.equal(
    findPreplanTurnaroundForMember(preplan, "default")?.panels.front,
    "assets/reference/preplan/default/base_front.png"
  );
  assert.equal(findPreplanTurnaroundForMember(preplan, "drummer"), null);
});

test("api.synthesizeCharacterTurnaround and types match backend contract", () => {
  assert.match(TYPES_SRC, /export interface PreplanTurnaround/);
  assert.match(TYPES_SRC, /preplan_turnarounds\?:\s*Record<string,\s*PreplanTurnaround>/);
  assert.match(TYPES_SRC, /reference_turnaround_warnings\?:\s*Record<string,\s*string\[\]>/);
  assert.match(TYPES_SRC, /turnaround_auto_preserve_uploaded_angles\?:\s*boolean/);
  assert.match(
    API_SRC,
    /synthesizeCharacterTurnaround\([\s\S]*?\/api\/projects\/\$\{encodeURIComponent\(projectId\)\}\/references\/synthesize-turnaround[\s\S]*?method:\s*"POST"/
  );
  assert.match(API_SRC, /form\.append\("preserve_uploaded_angles",\s*String\(opts\.preserve_uploaded_angles\)\)/);
});

test("resolveTurnaroundPreserveUploadedAngles omits override in generate mode and preserves in direct mode", () => {
  assert.equal(resolveTurnaroundPreserveUploadedAngles("generate"), undefined);
  assert.equal(resolveTurnaroundPreserveUploadedAngles("direct"), true);
});

const TURNAROUND_BADGE_SRC = fs.readFileSync(
  path.resolve(import.meta.dirname, "../src/components/TurnaroundQcBadge.tsx"),
  "utf8"
);

test("StageStills and CastAndWorldView default post-plan portrait uploads to generate with backend Auto preservation, direct fallback, studio probe, and project-switch safety", () => {
  for (const src of [STAGE_STILLS_SRC, CAST_WORLD_SRC]) {
    assert.match(src, /isTurnaroundGenerationAvailable\(/);
    assert.match(src, /resolveSinglePortraitUploadMode\(/);
    assert.match(src, /shouldFallbackToDirectUpload\(/);
    assert.match(src, /api\s*\.\s*getStudioSettings\(\)/);
    assert.match(src, /studioMediaConfigured/);
    assert.match(src, /api\.synthesizeCharacterTurnaround\(/);
    assert.doesNotMatch(
      src,
      /mode:\s*"generate"[\s\S]{0,120}preserve_uploaded_angles:\s*true/
    );
    assert.match(src, /lock:\s*true/);
    assert.match(src, /api\.uploadReference\(/);
    assert.match(src, /single:\s*true/);
    assert.match(src, /TurnaroundQcBadge/);
    assert.match(src, /mountedRef/);
    assert.match(src, /activeProjectIdRef/);
    assert.match(src, /refUploadReqIdRef/);
    assert.match(src, /if\s*\(isStale\(\)\)\s*return;/);
  }
  assert.match(
    CAST_WORLD_SRC,
    /preserve_uploaded_angles:\s*resolveTurnaroundPreserveUploadedAngles\(effectiveSeedMode\)/
  );
  assert.match(STAGE_STILLS_SRC, /data-testid="stage-stills-locked-turnaround"/);
  assert.match(STAGE_STILLS_SRC, /testId="stage-stills-turnaround-qc-badge"/);
  assert.match(TURNAROUND_BADGE_SRC, /data-testid=\{testId\}/);
  assert.match(STAGE_STILLS_SRC, /orderedReferencePanels\(/);
});

test("BandLineupBuilder and DropStartView wire optional per-member staging with backend Auto generate preservation, direct preserve, slug disambiguation, race guards, and >4 notice", () => {
  assert.match(BAND_LINEUP_SRC, /deriveBandLineupCharacterSlugs\(/);
  assert.match(BAND_LINEUP_SRC, /findPreplanTurnaroundForMember\(/);
  assert.match(BAND_LINEUP_SRC, /api\.synthesizeCharacterTurnaround\(targetProjectId,/);
  assert.doesNotMatch(
    BAND_LINEUP_SRC,
    /mode:\s*"generate"[\s\S]{0,120}preserve_uploaded_angles:\s*true/
  );
  assert.match(
    BAND_LINEUP_SRC,
    /mode:\s*"direct"[\s\S]{0,120}preserve_uploaded_angles:\s*true/
  );
  assert.match(BAND_LINEUP_SRC, /shouldFallbackToDirectUpload\(/);
  assert.match(BAND_LINEUP_SRC, /mountedRef/);
  assert.match(BAND_LINEUP_SRC, /activeProjectIdRef/);
  assert.match(BAND_LINEUP_SRC, /stagingReqIdRef/);
  assert.match(BAND_LINEUP_SRC, /setStagingNotice\(/);
  assert.match(BAND_LINEUP_SRC, /data-testid="band-lineup-staging-notice"/);
  assert.match(BAND_LINEUP_SRC, /projectId\?:\s*string/);
  assert.match(BAND_LINEUP_SRC, /canEdit\?:\s*boolean/);
  assert.match(BAND_LINEUP_SRC, /onProjectUpdated\?:\s*\(project:\s*ProjectDetail\)\s*=>\s*void/);
  assert.match(DROP_START_SRC, /projectId=\{project\?\.id\}/);
  assert.match(DROP_START_SRC, /preplanTurnarounds=\{project\?\.preplan_turnarounds\}/);
  assert.match(DROP_START_SRC, /onProjectUpdated=\{\(updated\)\s*=>\s*onUpdated\(updated\)\}/);
});

test("describeTurnaroundQcBadge never displays QC Pass on unaudited or warning post-paste sheets", () => {
  const unverified = describeTurnaroundQcBadge({
    passed: true,
    score: 0.95,
    panels_replaced_post_audit: true,
    replaced_panels: ["front", "face"],
    post_composition_audit: "unverified",
    post_composition_passed: null,
    reason: "Panels (front, face) were replaced verbatim after candidate Vision QC.",
  });
  assert.equal(unverified.tone, "warn");
  assert.equal(unverified.label, "QC Unverified · Panels Replaced");
  assert.doesNotMatch(unverified.label, /QC Pass/i);
  assert.match(unverified.tooltip, /front, face/i);
  assert.ok(unverified.warningDetail);

  const skipped = describeTurnaroundQcBadge({
    passed: false,
    score: 0.0,
    panels_replaced_post_audit: true,
    replaced_panels: ["front"],
    post_composition_audit: "skipped",
    post_composition_passed: null,
  });
  assert.equal(skipped.tone, "warn");
  assert.equal(skipped.label, "QC Unverified · Panels Replaced");

  const splitWarn = describeTurnaroundQcBadge({
    passed: false,
    score: 0.42,
    panels_replaced_post_audit: true,
    replaced_panels: ["front", "face"],
    post_composition_audit: "warning",
    post_composition_passed: false,
    issues: ["Cross-panel rendering-domain split detected."],
  });
  assert.equal(splitWarn.tone, "warn");
  assert.equal(splitWarn.label, "QC Warning · 42%");
  assert.match(splitWarn.warningDetail ?? "", /Cross-panel rendering-domain split/i);

  const verifiedPass = describeTurnaroundQcBadge({
    passed: true,
    score: 0.92,
    panels_replaced_post_audit: true,
    replaced_panels: ["front", "face"],
    post_composition_audit: "passed",
    post_composition_passed: true,
    source_photo_audit: "applied",
    source_photo_count: 1,
  });
  assert.equal(verifiedPass.tone, "pass");
  assert.equal(verifiedPass.label, "QC Pass · 92% · Verified");

  const contradictoryFalse = describeTurnaroundQcBadge({
    passed: true,
    score: 0.94,
    panels_replaced_post_audit: true,
    replaced_panels: ["front"],
    post_composition_audit: "passed",
    post_composition_passed: false,
  });
  assert.equal(contradictoryFalse.tone, "warn");
  assert.doesNotMatch(contradictoryFalse.label, /QC Pass/i);

  const contradictoryWarn = describeTurnaroundQcBadge({
    passed: true,
    score: 0.94,
    panels_replaced_post_audit: true,
    replaced_panels: ["front"],
    post_composition_audit: "warning",
    post_composition_passed: true,
  });
  assert.equal(contradictoryWarn.tone, "warn");
  assert.doesNotMatch(contradictoryWarn.label, /QC Pass/i);
});
