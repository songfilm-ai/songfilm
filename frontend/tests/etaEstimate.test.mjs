// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { EtaTracker, formatEtaRange } from "../.test-dist/etaEstimate.js";

const TOTAL = 71;

/**
 * Synthetic bimodal upscale workload: five slow high-res sources first (the first also pays
 * model cold-start), followed by 66 smaller clips at roughly 49 s each.
 * Returns the time each item finished, in seconds since the run started.
 */
function realTimeline() {
  const gaps = [290, 253, 250, 250, 232];
  const jitter = [-6, 4, 9, -3, 0, 7, -8, 2, 5, -4, 3, -1];
  for (let i = 0; i < TOTAL - 5; i += 1) gaps.push(49 + jitter[i % jitter.length]);
  const times = [];
  let t = 0;
  for (const gap of gaps) {
    t += gap;
    times.push(t);
  }
  return times;
}

/** Poll once a second like the page does; call ``check`` after every reading. */
function replay(times, check) {
  const tracker = new EtaTracker();
  const end = times[times.length - 1];
  for (let t = 0; t <= end; t += 1) {
    const completed = times.filter((x) => x <= t).length;
    tracker.observe({ completed, total: TOTAL, now: t, runElapsed: t });
    check({ tracker, t, completed, truth: end - t });
  }
}

/** What the page used to show: elapsed / finished x remaining. */
function oldEstimate(t, completed) {
  return (t / completed) * (TOTAL - completed);
}

test("says nothing until it has a real pace, then stays near the truth", () => {
  const times = realTimeline();
  const seen = new Map();
  replay(times, ({ tracker, t, completed, truth }) => {
    const est = tracker.estimate(t);
    if (completed <= 1) assert.equal(est, null, `no estimate with ${completed} done at ${t}s`);
    if (completed >= 18 && completed < TOTAL && truth > 120) {
      assert.ok(est, `estimate at ${completed} done`);
      const error = Math.abs(est.seconds - truth) / truth;
      seen.set(completed, Math.max(seen.get(completed) ?? 0, error));
    }
  });
  // Once the pace has settled, the best guess is within 25% of what really remained, always.
  for (const [completed, worst] of seen) {
    assert.ok(worst < 0.25, `${completed} done: worst error ${(worst * 100).toFixed(0)}%`);
  }
});

test("beats the elapsed/finished average the page used to show", () => {
  const times = realTimeline();
  let checked = 0;
  replay(times, ({ tracker, t, completed, truth }) => {
    if (completed !== 42 || t !== times[41] + 25) return;
    const next = Math.abs(tracker.estimate(t).seconds - truth);
    const old = Math.abs(oldEstimate(t, completed) - truth);
    assert.ok(old / truth > 0.3, "the old formula is badly off here");
    assert.ok(next < old / 2, `new error ${next.toFixed(0)}s vs old ${old.toFixed(0)}s`);
    checked += 1;
  });
  assert.equal(checked, 1);
});

test("the estimate counts down while an item runs and never jumps up by more than a few percent", () => {
  const times = realTimeline();
  let last = null;
  replay(times, ({ tracker, t, completed }) => {
    if (completed < 30 || completed >= 40) return;
    const est = tracker.estimate(t);
    // A shift of the pace window by a second or two can nudge it at an item boundary; a real jump
    // would be far larger than 5% of what is left.
    if (last !== null && est.seconds > last * 1.05) {
      assert.fail(`estimate rose from ${last.toFixed(0)}s to ${est.seconds.toFixed(0)}s at ${t}s`);
    }
    last = est.seconds;
  });
});

test("the first item of a run is treated as warm-up, not as the pace", () => {
  const tracker = new EtaTracker();
  tracker.observe({ completed: 0, total: 10, now: 0, runElapsed: 0 });
  tracker.observe({ completed: 1, total: 10, now: 300, runElapsed: 300 });
  assert.equal(tracker.estimate(300), null, "one slow start-up item is not a pace");
  tracker.observe({ completed: 2, total: 10, now: 350, runElapsed: 350 });
  const est = tracker.estimate(350);
  assert.ok(est);
  // 8 left at ~50 s each, not at the 300 s the first one took.
  assert.ok(est.seconds > 300 && est.seconds < 500, `got ${est.seconds}`);
});

test("items finishing together (skipped or reused) do not drag the pace to zero", () => {
  const tracker = new EtaTracker();
  tracker.observe({ completed: 0, total: 30, now: 0, runElapsed: 0 });
  tracker.observe({ completed: 1, total: 30, now: 60, runElapsed: 60 });
  tracker.observe({ completed: 2, total: 30, now: 110, runElapsed: 110 });
  tracker.observe({ completed: 12, total: 30, now: 110.2, runElapsed: 110.2 }); // ten skipped
  tracker.observe({ completed: 13, total: 30, now: 160, runElapsed: 160 });
  const est = tracker.estimate(160);
  assert.ok(est);
  // 17 left at about 50 s each; if the skips had counted it would claim a minute or two.
  assert.ok(est.seconds > 600, `got ${est.seconds}`);
});

test("opening the page mid-run gives a wide rough range, then real timings", () => {
  const tracker = new EtaTracker();
  tracker.observe({ completed: 30, total: 71, now: 1000, runElapsed: 1700 });
  const rough = tracker.estimate(1000);
  assert.ok(rough, "a rough estimate from the server's run time");
  assert.ok(rough.high / rough.low >= 2, "and it is honest about being rough");
  tracker.observe({ completed: 31, total: 71, now: 1049, runElapsed: 1749 });
  tracker.observe({ completed: 32, total: 71, now: 1098, runElapsed: 1798 });
  const real = tracker.estimate(1098);
  assert.ok(real);
  assert.ok(real.high / real.low < rough.high / rough.low, "narrows once it has timings");
});

test("a count that goes backwards starts a fresh run", () => {
  const tracker = new EtaTracker();
  tracker.observe({ completed: 0, total: 10, now: 0, runElapsed: 0 });
  tracker.observe({ completed: 1, total: 10, now: 100, runElapsed: 100 });
  tracker.observe({ completed: 2, total: 10, now: 150, runElapsed: 150 });
  assert.ok(tracker.estimate(150));
  tracker.observe({ completed: 0, total: 5, now: 500, runElapsed: 0 });
  assert.equal(tracker.estimate(500), null);
});

test("nothing to estimate when finished or for a single item", () => {
  const tracker = new EtaTracker();
  tracker.observe({ completed: 0, total: 1, now: 0, runElapsed: 0 });
  assert.equal(tracker.estimate(5), null);
  const done = new EtaTracker();
  done.observe({ completed: 0, total: 3, now: 0, runElapsed: 0 });
  done.observe({ completed: 1, total: 3, now: 10, runElapsed: 10 });
  done.observe({ completed: 2, total: 3, now: 20, runElapsed: 20 });
  done.observe({ completed: 3, total: 3, now: 30, runElapsed: 30 });
  assert.equal(done.estimate(30), null);
});

test("formatEtaRange rounds honestly and shows a range when the spread is real", () => {
  assert.equal(formatEtaRange(10, 40), "less than a minute left");
  assert.equal(formatEtaRange(20 * 60, 20.5 * 60), "about 20 min left");
  assert.equal(formatEtaRange(20 * 60, 30 * 60), "about 20 to 30 min left");
  assert.equal(formatEtaRange(3 * 60, 4 * 60), "about 3 to 4 min left");
  assert.equal(formatEtaRange(70 * 60, 100 * 60), "about 1 h 10 min to 1 h 40 min left");
  assert.equal(formatEtaRange(Number.NaN, 100), null);
  assert.equal(formatEtaRange(0, -1), null);
});

test("final-item retry overrun drops stale sub-minute estimate instead of freezing", () => {
  const tracker = new EtaTracker();
  tracker.observe({ completed: 0, total: 5, now: 0, runElapsed: 0 });
  tracker.observe({ completed: 1, total: 5, now: 45, runElapsed: 45 });
  tracker.observe({ completed: 2, total: 5, now: 90, runElapsed: 90 });
  tracker.observe({ completed: 3, total: 5, now: 135, runElapsed: 135 });
  tracker.observe({ completed: 4, total: 5, now: 180, runElapsed: 180 });
  // Within normal pace: still estimates cleanly.
  assert.ok(tracker.estimate(200) !== null);
  // Final shot stuck retrying for 10+ minutes past normal ~45s pace -> returns null.
  assert.equal(tracker.estimate(800), null);
});
