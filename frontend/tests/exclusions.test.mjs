// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  addExclusionItems,
  dedupeExclusionsList,
  parseExclusionsInput,
  removeExclusionItem,
} from "../.test-dist/exclusions.js";

test("parseExclusionsInput splits delimiters, collapses whitespace, and dedupes case-insensitively", () => {
  const parsed = parseExclusionsInput("no modern   smartphones, No Logos; no logos.\n  subtitles;\n");
  assert.deepEqual(parsed, ["no modern smartphones", "No Logos", "subtitles"]);
});

test("parseExclusionsInput returns empty list for blank input", () => {
  assert.deepEqual(parseExclusionsInput("   \n , ; "), []);
});

test("addExclusionItems preserves existing order and avoids duplicates", () => {
  const existing = ["no logos", "crowd faces"];
  const next = addExclusionItems(existing, "No Logos, modern cars; daylight");
  assert.deepEqual(next, ["no logos", "crowd faces", "modern cars", "daylight"]);
});

test("removeExclusionItem removes item at valid index and handles out-of-range safely", () => {
  const list = ["a", "b", "c"];
  assert.deepEqual(removeExclusionItem(list, 1), ["a", "c"]);
  assert.deepEqual(removeExclusionItem(list, -1), ["a", "b", "c"]);
  assert.deepEqual(removeExclusionItem(list, 5), ["a", "b", "c"]);
});

test("addExclusionItems and parseExclusionsInput run in linear time on long repeated punctuation", () => {
  const dotted = `${".".repeat(50_000)}x`;
  const trailing = `no logos${".".repeat(50_000)}`;
  const start = performance.now();
  assert.deepEqual(addExclusionItems([dotted, trailing], ",".repeat(50_000)), [dotted, "no logos"]);
  assert.ok(performance.now() - start < 50);
});

test("dedupeExclusionsList drops covered compounds, keeps edge conjunctions, and stays linear on spaces", () => {
  assert.deepEqual(
    dedupeExclusionsList(["neon signs and billboards", "neon signs", "billboards", "fog"]),
    ["neon signs", "billboards", "fog"]
  );
  assert.deepEqual(dedupeExclusionsList(["and more", "more"]), ["and more", "more"]);
  assert.deepEqual(dedupeExclusionsList(["rock and", "rock"]), ["rock and", "rock"]);
  assert.deepEqual(dedupeExclusionsList(["and or neon", "and", "neon"]), [
    "and or neon",
    "and",
    "neon",
  ]);
  assert.deepEqual(dedupeExclusionsList(["neon and or fog", "neon and", "fog"]), [
    "neon and or fog",
    "neon and",
    "fog",
  ]);
  const hugeSpaces = `alpha${" ".repeat(50_000)}beta`;
  const start = performance.now();
  assert.deepEqual(dedupeExclusionsList([hugeSpaces]), ["alpha beta"]);
  assert.ok(performance.now() - start < 50);
});
