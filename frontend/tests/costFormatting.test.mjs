// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  formatPendingScope,
  formatRetryBasis,
  formatUsd,
} from "../.test-dist/costFormatting.js";

test("formatUsd formats sub-cent, standard, and invalid amounts cleanly", () => {
  assert.equal(formatUsd(0), "$0.00");
  assert.equal(formatUsd(0.0042), "$0.0042");
  assert.equal(formatUsd(1.35), "$1.35");
  assert.equal(formatUsd(-5), "$0.00");
  assert.equal(formatUsd(Number.NaN), "$0.00");
});

test("formatRetryBasis differentiates default vs project-history multipliers", () => {
  assert.equal(
    formatRetryBasis({ retry_overhead: 1.35, settled_count: 12, retry_overhead_source: "default" }),
    "1.35× · default (12/20 settled)"
  );
  assert.equal(
    formatRetryBasis({ retry_overhead: 1.48, settled_count: 24, retry_overhead_source: "project" }),
    "1.48× · 24 settled takes"
  );
});

test("formatPendingScope renders singular/plural stills and pending video seconds", () => {
  assert.equal(
    formatPendingScope({ pending_stills: 1, pending_video_seconds: 14.4 }),
    "1 still · 14s video pending"
  );
  assert.equal(
    formatPendingScope({ pending_stills: 5, pending_video_seconds: 0 }),
    "5 stills · 0s video pending"
  );
});
