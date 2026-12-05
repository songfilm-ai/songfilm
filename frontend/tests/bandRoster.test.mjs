// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_FRAME_MEMBERS,
  mergeBandLineupIntoGuidance,
  parseBandLineupFromGuidance,
  slugifyMemberId,
  toggleShotCharacter,
  uniqueMemberId,
} from "../.test-dist/bandRoster.js";

test("slugifyMemberId normalizes labels and runs in linear time on repeated underscores", () => {
  assert.equal(slugifyMemberId("  Lead Singer!! "), "lead_singer");
  assert.equal(slugifyMemberId("___"), "band_member");
  const start = performance.now();
  const res = slugifyMemberId(`${"_".repeat(50_000)}guitar${"_".repeat(50_000)}`);
  const elapsedMs = performance.now() - start;
  assert.equal(res, "guitar");
  assert.ok(elapsedMs < 200, `slugifyMemberId took ${elapsedMs}ms`);
});

test("parseBandLineupFromGuidance and mergeBandLineupIntoGuidance round-trip cleanly", () => {
  const merged = mergeBandLineupIntoGuidance("Neon rooftop rain at midnight", [
    { role: "Lead Singer", look: "silver trench coat" },
    { role: "Guitarist", look: "black leather jacket, red Telecaster" },
  ]);
  const parsed = parseBandLineupFromGuidance(merged);
  assert.equal(parsed.freeformGuidance, "Neon rooftop rain at midnight");
  assert.deepEqual(parsed.lineup, [
    { role: "Lead Singer", look: "silver trench coat" },
    { role: "Guitarist", look: "black leather jacket, red Telecaster" },
  ]);
});

test("parseBandLineupFromGuidance handles adversarial whitespace and newlines in linear time", () => {
  const input = [
    "\n".repeat(20_000),
    "Band Lineup (2 members):",
    `- ${"  ".repeat(20_000)}Lead: silver coat`,
    `- 9${"  ".repeat(20_000)}: neon jacket`,
    "",
    "Keep camera handheld.",
    "\n".repeat(20_000),
  ].join("\n");
  const start = performance.now();
  const parsed = parseBandLineupFromGuidance(input);
  const elapsedMs = performance.now() - start;
  assert.equal(parsed.lineup.length, 2);
  assert.equal(parsed.lineup[0].role, "Lead");
  assert.equal(parsed.lineup[0].look, "silver coat");
  assert.equal(parsed.lineup[1].role, "9");
  assert.equal(parsed.lineup[1].look, "neon jacket");
  assert.equal(parsed.freeformGuidance, "Keep camera handheld.");
  assert.ok(elapsedMs < 300, `parseBandLineupFromGuidance took ${elapsedMs}ms`);
});

test("toggleShotCharacter enforces MAX_FRAME_MEMBERS cap", () => {
  let cast = [];
  for (let i = 1; i <= MAX_FRAME_MEMBERS + 2; i += 1) {
    cast = toggleShotCharacter(cast, `member_${i}`);
  }
  assert.equal(cast.length, MAX_FRAME_MEMBERS);
  const afterRemove = toggleShotCharacter(cast, "member_1");
  assert.equal(afterRemove.length, MAX_FRAME_MEMBERS - 1);
  assert.ok(!afterRemove.includes("member_1"));
});

test("8-member collective lineup round-trips cleanly without breaking on header parentheses", () => {
  const members = Array.from({ length: 8 }, (_, idx) => ({
    role: `Member ${idx + 1}`,
    look: `outfit ${idx + 1}`,
  }));
  const merged = mergeBandLineupIntoGuidance("Warehouse live session", members);
  const parsed = parseBandLineupFromGuidance(merged);
  assert.equal(parsed.freeformGuidance, "Warehouse live session");
  assert.deepEqual(parsed.lineup, members);
});

test("colons in role serialize safely and uniqueMemberId is case-insensitive", () => {
  const merged = mergeBandLineupIntoGuidance("", [
    { role: "Vocals: Lead", look: "silver coat" },
    { role: "Guitarist", look: "red Strat" },
  ]);
  const parsed = parseBandLineupFromGuidance(merged);
  assert.equal(parsed.lineup.length, 2);
  assert.equal(parsed.lineup[0].look, "silver coat");
  assert.equal(uniqueMemberId("Guitarist", new Set(["Guitarist"])), "guitarist_2");
});
