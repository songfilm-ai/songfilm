// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  resolveClipLyrics,
  resolveShotLyrics,
  truncateLyricSnippet,
} from "../.test-dist/shotLyrics.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_DIR = path.resolve(__dirname, "../src");

test("resolveShotLyrics returns normalized direct shot.lyrics when populated", () => {
  const result = resolveShotLyrics(
    { start: 10, end: 14, lyrics: "  Walking   through the   neon rain  " },
    {
      lyric_lines: [{ text: "Different line", start: 10, end: 14 }],
    }
  );
  assert.equal(result, "Walking through the neon rain");
});

test("resolveShotLyrics falls back to overlapping timed analysis lyric_lines when shot.lyrics is empty", () => {
  const analysis = {
    lyric_lines: [
      { text: "Opening line ends right before", start: 4.0, end: 7.9, section: "Verse 1" },
      { text: "Straddling across the cut boundary", start: 8.1, end: 12.4, section: "Verse 1" },
      { text: "Next phrase starts here", start: 12.6, end: 15.2, section: "Chorus" },
    ],
  };

  assert.equal(
    resolveShotLyrics({ start: 8.0, end: 10.0, lyrics: "" }, analysis),
    "Straddling across the cut boundary"
  );

  assert.equal(
    resolveShotLyrics({ start: 10.0, end: 14.0, lyrics: "" }, analysis),
    "Straddling across the cut boundary / Next phrase starts here"
  );
});

test("resolveShotLyrics ignores tiny boundary bleed and instrumental spans", () => {
  const analysis = {
    lyric_lines: [
      { text: "Line starting near end", start: 9.85, end: 13.0, section: "Verse 1" },
    ],
  };

  assert.equal(resolveShotLyrics({ start: 6.0, end: 10.0, lyrics: "" }, analysis), "");
  assert.equal(resolveShotLyrics({ start: 0.0, end: 5.0, lyrics: "" }, analysis), "");
  assert.equal(resolveShotLyrics(null, analysis), "");
  assert.equal(resolveShotLyrics({ start: 10, end: 10, lyrics: "" }, analysis), "");
  assert.equal(
    resolveShotLyrics(
      { start: 0, end: 4, lyrics: "" },
      { lyric_lines: [{ text: "Untimed lyric", start: null, end: null }] }
    ),
    ""
  );
});

test("resolveShotLyrics handles short fast-cut shots using overlap ratio", () => {
  const analysis = {
    lyric_lines: [{ text: "Quick vocal hit", start: 12.0, end: 12.8 }],
  };
  assert.equal(
    resolveShotLyrics({ start: 12.0, end: 12.6, lyrics: "" }, analysis),
    "Quick vocal hit"
  );
});

test("truncateLyricSnippet formats clean compact snippets", () => {
  assert.equal(truncateLyricSnippet("Short line", 40), "Short line");
  assert.equal(truncateLyricSnippet("   ", 40), "");
  assert.equal(truncateLyricSnippet("Hold on to the midnight signal rising", 16), "Hold on to the…");
});

test("resolveClipLyrics prioritizes explicit lyric_excerpt and falls back to analysis", () => {
  const analysis = {
    lyric_lines: [
      { text: "Chorus hook one", start: 40, end: 44 },
      { text: "Chorus hook two", start: 44, end: 48 },
    ],
  };

  assert.equal(
    resolveClipLyrics(
      { start: 40, end: 48, lyric_excerpt: "Custom excerpt from planner" },
      analysis
    ),
    "Custom excerpt from planner"
  );

  assert.equal(
    resolveClipLyrics({ start: 40, end: 48, lyric_excerpt: null }, analysis),
    "Chorus hook one / Chorus hook two"
  );
});

test("OSS clip UI components wire shot/clip lyric helpers", () => {
  const expectedFiles = [
    "components/CinemaReviewDesk.tsx",
    "components/StageAssemble.tsx",
    "components/StageVideos.tsx",
    "components/AutopilotMonitor.tsx",
    "components/BlueprintView.tsx",
    "components/ShortsGeneratorPanel.tsx",
  ];

  for (const rel of expectedFiles) {
    const src = fs.readFileSync(path.join(SRC_DIR, rel), "utf8");
    assert.match(
      src,
      /shotLyrics/,
      `${rel} should import and use shotLyrics helpers to display lyrics on clips`
    );
  }
});

test("lyric helpers never throw on malformed (non-string / non-finite) API payloads", () => {
  const analysis = {
    lyric_lines: [
      { text: null, start: 0, end: 2 },
      { text: 42, start: 0, end: 2 },
      { text: "ok line", start: Number.NaN, end: Number.NaN },
      { text: "<img src=x onerror=alert(1)>", start: 0, end: 2 },
    ],
  };
  for (const bad of [null, undefined, 42, Number.NaN, {}, []]) {
    assert.doesNotThrow(() => resolveShotLyrics({ start: 0, end: 2, lyrics: bad }, analysis));
    assert.doesNotThrow(() =>
      resolveClipLyrics({ start: 0, end: 2, lyric_excerpt: bad, lyrics: bad }, analysis)
    );
    assert.doesNotThrow(() => truncateLyricSnippet(bad, 10));
  }
  // Markup is returned verbatim as plain text (React escapes it on render).
  assert.equal(
    resolveShotLyrics({ start: 0, end: 2, lyrics: "" }, analysis),
    "<img src=x onerror=alert(1)>"
  );
  // An empty explicit excerpt falls back to clip.lyrics.
  assert.equal(
    resolveClipLyrics({ start: 0, end: 2, lyric_excerpt: "", lyrics: "from lyrics" }, null),
    "from lyrics"
  );
});
