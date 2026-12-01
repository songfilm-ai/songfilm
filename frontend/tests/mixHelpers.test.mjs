// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  buildMixAttempts,
  explainCandidate,
  formatAudioDuration,
  formatCueTime,
  suggestProfile,
  verdictTone,
} from "../.test-dist/mixHelpers.js";

test("suggestProfile detects genre keywords from filenames and ignores ties", () => {
  const edm = suggestProfile(["01_midnight_house.wav", "02_club_drop.mp3"]);
  assert.equal(edm?.profileName, "edm");
  assert.match(edm?.reason ?? "", /house|club/);

  const tie = suggestProfile(["chill_lounge.wav", "jazz_swing.wav"]);
  assert.equal(tie, null);

  const none = suggestProfile(["track_01.wav", "track_02.wav"]);
  assert.equal(none, null);
});

test("verdictTone maps WeaveShift verdict prefixes accurately", () => {
  assert.equal(verdictTone("Best technical balance; audition this first."), "good");
  assert.equal(verdictTone("Audition carefully: possible vocal overlap."), "caution");
  assert.equal(verdictTone("Natural track boundary with 1.0s of silence."), "neutral");
});

test("explainCandidate inverts vocal_collision_risk and summarizes strengths/tradeoffs", () => {
  const clean = explainCandidate({
    rank: 1,
    recommendation: "recommended",
    component_scores: {
      vocal_collision_risk: 0.02,
      beat_alignment: 0.95,
      energy: 0.92,
      placement: 0.91,
      loudness: 0.94,
      compatibility: 0.93,
    },
  });
  assert.match(clean, /no weak points/i);

  const vocalRisk = explainCandidate({
    rank: 2,
    recommendation: "alternate",
    component_scores: {
      vocal_collision_risk: 0.6,
      beat_alignment: 0.9,
      energy: 0.9,
      placement: 0.9,
      loudness: 0.9,
      compatibility: 0.9,
    },
  });
  assert.match(vocalRisk, /vocal safety/i);
});

test("buildMixAttempts collapses superseded plan jobs and backfills setlist track counts", () => {
  const attempts = buildMixAttempts([
    {
      id: "plan-1",
      kind: "plan_setlist",
      status: "done",
      profile_name: "edm",
      plan_job_id: null,
      result: { tracks: ["A", "B", "C"] },
      error: null,
      created_at: "2026-01-01T10:00:00Z",
      updated_at: "2026-01-01T10:01:00Z",
    },
    {
      id: "exec-1",
      kind: "execute_setlist",
      status: "done",
      profile_name: "edm",
      plan_job_id: "plan-1",
      result: { output_file_id: "mixf_1" },
      error: null,
      created_at: "2026-01-01T10:02:00Z",
      updated_at: "2026-01-01T10:03:00Z",
    },
    {
      id: "plan-2",
      kind: "plan_two_track",
      status: "done",
      profile_name: "lounge",
      plan_job_id: null,
      result: { recommended_name: "smooth" },
      error: null,
      created_at: "2026-01-01T11:00:00Z",
      updated_at: "2026-01-01T11:01:00Z",
    },
  ]);

  assert.equal(attempts.length, 2);
  assert.equal(attempts[0].entry.id, "plan-2");
  assert.equal(attempts[0].stage, "reviewing");
  assert.equal(attempts[0].trackCount, 2);
  assert.equal(attempts[1].entry.id, "exec-1");
  assert.equal(attempts[1].stage, "done");
  assert.equal(attempts[1].trackCount, 3);
});

test("formatAudioDuration and formatCueTime format mm:ss and h:mm:ss cleanly", () => {
  assert.equal(formatAudioDuration(0), "0:00");
  assert.equal(formatAudioDuration(125.4), "2:05");
  assert.equal(formatAudioDuration(3661), "1:01:01");
  assert.equal(formatCueTime(null), "—");
  assert.equal(formatCueTime(74), "1:14");
});
