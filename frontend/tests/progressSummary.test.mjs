// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  describeStopRequest,
  formatDuration,
  stopRequestLanded,
  summarizeProgress,
} from "../.test-dist/progressSummary.js";

const base = {
  active: true,
  operation: "stills",
  label: "Generating storyboard stills",
  completed_items: 23,
  total_items: 92,
  comfy_state: "running",
  shot_id: "s024",
  attempt: 1,
  percent: 50,
};

test("counts finished stills and estimates time left in plain language", () => {
  const s = summarizeProgress(base, 0, 460, "fallback");
  assert.equal(s.title, "Generating storyboard stills");
  assert.equal(s.countText, "23 of 92 stills done");
  assert.equal(s.statusLine, "Working on shot s024");
  assert.equal(s.etaText, "about 23 min left");
  assert.ok(Math.abs(s.percent - ((23 + 0.5) / 92) * 100) < 1e-9);
  for (const text of [s.title, s.countText, s.statusLine, s.etaText]) {
    assert.doesNotMatch(text, /ComfyUI|Node|Step \d|GPU \(/);
  }
});

test("the bar never falls back when the next shot starts", () => {
  const nearlyDone = summarizeProgress({ ...base, percent: 99 }, 0, 460, "");
  const nextShot = summarizeProgress(
    { ...base, completed_items: 24, shot_id: "s025", percent: 0 },
    0,
    470,
    ""
  );
  assert.ok(nextShot.percent >= nearlyDone.percent);
});

test("a client-side floor fixes a server that undercounts", () => {
  const s = summarizeProgress({ ...base, completed_items: 0 }, 23, 460, "");
  assert.equal(s.countText, "23 of 92 stills done");
});

test("retries and waiting are explained without backend jargon", () => {
  assert.equal(
    summarizeProgress({ ...base, attempt: 2 }, 0, 10, "").statusLine,
    "Working on shot s024 (take 2)"
  );
  const waiting = summarizeProgress(
    { ...base, completed_items: 0, shot_id: null, comfy_state: "queued", percent: 0 },
    0,
    3,
    ""
  );
  assert.equal(waiting.statusLine, "Waiting for the GPU to start…");
  assert.equal(waiting.etaText, "estimating time left…");
});

test("single items and the pre-poll state", () => {
  const one = summarizeProgress(
    { ...base, operation: "plates", total_items: 1, completed_items: 0, shot_id: null, percent: 40 },
    0,
    5,
    ""
  );
  assert.equal(one.countText, null);
  assert.equal(one.percent, 40);
  const before = summarizeProgress(null, 0, 1, "Generating character reference sheets...");
  assert.equal(before.title, "Generating character reference sheets...");
  assert.equal(before.percent, null);
  assert.equal(formatDuration(75), "1m 15s");
});

test("prototype property names and non-finite numbers never throw or leak NaN", () => {
  for (const op of ["toString", "constructor", "__proto__"]) {
    const summary = summarizeProgress({ ...base, operation: op }, 0, 120, "fallback");
    assert.equal(summary.countText, "23 of 92 items done");
  }
  assert.equal(formatDuration(Number.NaN), "0s");
  assert.equal(formatDuration(Number.POSITIVE_INFINITY), "0s");
  assert.equal(formatDuration(-10), "0s");

  const nanSummary = summarizeProgress(
    {
      ...base,
      percent: Number.NaN,
      completed_items: Number.NaN,
      total_items: Number.NaN,
      attempt: Number.NaN,
    },
    Number.NaN,
    Number.NaN,
    "fallback"
  );
  assert.equal(nanSummary.percent, null);
  assert.equal(nanSummary.etaText, null);
  assert.equal(nanSummary.statusLine, "Working on shot s024");

  const nanEta = summarizeProgress({ ...base, percent: Number.NaN }, 0, Number.NaN, "fallback");
  assert.equal(nanEta.etaText, null);
  assert.ok(Number.isFinite(nanEta.percent));
});

test("restarting state explains automatic still restart without losing run title", () => {
  const summary = summarizeProgress(
    { ...base, shot_id: "s024", comfy_state: "restarting", percent: 0 },
    0,
    120,
    "fallback"
  );
  assert.equal(summary.title, base.label);
  assert.equal(
    summary.statusLine,
    "Restarting shot s024 from a new still after video failure"
  );
});

test("describeStopRequest keeps saying a stop is in progress and never suggests clicking again", () => {
  const justNow = describeStopRequest(0);
  assert.match(justNow, /^Stop requested just now\./);
  assert.match(justNow, /finishes its current step/);

  const waiting = describeStopRequest(45);
  assert.match(waiting, /^Stop requested 45s ago\./);
  assert.match(waiting, /Still waiting/);

  const long = describeStopRequest(200);
  assert.match(long, /^Stop requested 3m 20s ago\./);
  assert.match(long, /No need to click again/);

  // Bad input degrades to "just now" instead of NaN.
  assert.match(describeStopRequest(Number.NaN), /^Stop requested just now\./);
});

test("stopRequestLanded ends the Stopping state on a retry of the same shot or on the next shot", () => {
  const target = { shotId: "s004", attempt: 2 };
  // Still on the attempt the stop was aimed at.
  assert.equal(stopRequestLanded(target, { shot_id: "s004", attempt: 2 }), false);
  // mvdirector retried the same shot after the interrupt.
  assert.equal(stopRequestLanded(target, { shot_id: "s004", attempt: 3 }), true);
  // The run moved on to the next shot.
  assert.equal(stopRequestLanded(target, { shot_id: "s005", attempt: 1 }), true);
  // Upscales report no attempt: only a shot change counts.
  const upscale = { shotId: "s010", attempt: null };
  assert.equal(stopRequestLanded(upscale, { shot_id: "s010", attempt: null }), false);
  assert.equal(stopRequestLanded(upscale, { shot_id: "s011", attempt: null }), true);
  // Nothing to compare yet.
  assert.equal(stopRequestLanded(null, { shot_id: "s004", attempt: 3 }), false);
  assert.equal(stopRequestLanded(target, null), false);
  assert.equal(stopRequestLanded(target, { shot_id: null, attempt: Number.NaN }), false);
});
