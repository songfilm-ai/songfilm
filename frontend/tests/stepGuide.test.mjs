// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { guideSteps, stageLabel, stepGuide, stepTitle } from "../.test-dist/stepGuide.js";

const video = { isMix: false, showCast: true };
const moodVideo = { isMix: false, showCast: false };
const stillsMix = { isMix: true, showCast: false, stillsOnly: true };

test("a music video with people has six steps, in order", () => {
  assert.deepEqual(guideSteps(video), ["inputs", "prompts", "cast", "stills", "videos", "assemble"]);
  const plan = stepGuide("prompts", video);
  assert.equal(plan.number, 2);
  assert.equal(plan.total, 6);
  assert.equal(plan.title, "Shot Plan");
  assert.equal(plan.next, "Characters & Places");
  assert.match(plan.todo, /Approve Shot Plan/);
});

test("mood visuals skip Characters, so the plan leads straight to the Storyboard", () => {
  assert.deepEqual(guideSteps(moodVideo), ["inputs", "prompts", "stills", "videos", "assemble"]);
  assert.equal(stepGuide("prompts", moodVideo).next, "Storyboard");
  assert.equal(stepGuide("stills", moodVideo).number, 3);
  // Opened anyway, a skipped step is numbered where it would sit, never past the end.
  assert.equal(stepGuide("cast", moodVideo).number, 3);
});

test("a stills-only long mix keeps the Loops tab, numbered like the header, with nothing to make", () => {
  // Header.tsx always shows the Loops tab, so the guide must count it or the numbers disagree.
  assert.deepEqual(guideSteps(stillsMix), ["inputs", "prompts", "stills", "videos", "assemble"]);
  const pictures = stepGuide("stills", stillsMix);
  assert.equal(pictures.title, "Key Pictures");
  // Approving the pictures jumps straight to Finish, so the guide says so.
  assert.equal(pictures.next, "Finish");
  const loops = stepGuide("videos", stillsMix);
  assert.equal(loops.number, 4);
  assert.equal(loops.total, 5);
  assert.equal(loops.next, "Finish");
  assert.match(loops.todo, /Click Finish/);
  const finish = stepGuide("assemble", stillsMix);
  assert.equal(finish.number, 5);
  assert.equal(finish.next, null);
  assert.equal(stepTitle("prompts", stillsMix), "Chapter Looks");
});

test("a step is never numbered past the total", () => {
  for (const ctx of [video, moodVideo, stillsMix, { isMix: true, showCast: true }]) {
    for (const step of ["inputs", "prompts", "cast", "stills", "videos", "assemble"]) {
      const info = stepGuide(step, ctx);
      assert.ok(info.number >= 1 && info.number <= info.total, `${step} ${JSON.stringify(ctx)}`);
    }
  }
});

test("every step has plain copy without pipeline jargon", () => {
  const jargon = /blueprint|lora|comfy|seed|prompt|manifest|mvdirector|i2v|lip-?sync qc/i;
  for (const ctx of [video, moodVideo, stillsMix]) {
    for (const step of ["inputs", "prompts", "cast", "stills", "videos", "assemble"]) {
      const info = stepGuide(step, ctx);
      for (const text of [info.title, info.what, info.todo]) {
        assert.ok(text.length > 0);
        assert.doesNotMatch(text, jargon, `${step}: ${text}`);
      }
    }
  }
});

test("saved stages read as plain words in project lists", () => {
  assert.equal(stageLabel("inputs"), "Getting started");
  assert.equal(stageLabel("prompts_review"), "Shot plan ready");
  assert.equal(stageLabel("videos_review"), "Video clips");
  assert.equal(stageLabel("assembled"), "Finished");
  assert.equal(stageLabel("some_future_stage"), "some future stage");
});
