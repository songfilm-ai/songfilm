// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { parseInline, parseMarkdown } from "../.test-dist/markdown.js";

test("bold may nest inline code", () => {
  assert.deepEqual(parseInline("**Shot `s001`** done"), [
    {
      kind: "bold",
      children: [
        { kind: "text", text: "Shot " },
        { kind: "code", text: "s001" },
      ],
    },
    { kind: "text", text: " done" },
  ]);
});

test("italic needs non-space edges so spaced stars stay literal", () => {
  assert.deepEqual(parseInline("5 * 3 * 2"), [{ kind: "text", text: "5 * 3 * 2" }]);
  assert.deepEqual(parseInline("a *soft* glow"), [
    { kind: "text", text: "a " },
    { kind: "italic", children: [{ kind: "text", text: "soft" }] },
    { kind: "text", text: " glow" },
  ]);
});

test("inline code keeps stars verbatim", () => {
  assert.deepEqual(parseInline("`a*b` and *x*"), [
    { kind: "code", text: "a*b" },
    { kind: "text", text: " and " },
    { kind: "italic", children: [{ kind: "text", text: "x" }] },
  ]);
});

test("raw HTML is never interpreted, only kept as text", () => {
  const [first] = parseInline("<img src=x onerror=alert(1)> **b**");
  assert.deepEqual(first, { kind: "text", text: "<img src=x onerror=alert(1)> " });
});

test("fenced code keeps contents verbatim, including markdown syntax", () => {
  assert.deepEqual(parseMarkdown("```json\n**not bold**\n| a | b |\n```\nafter"), [
    { kind: "code", text: "**not bold**\n| a | b |" },
    { kind: "paragraph", children: [{ kind: "text", text: "after" }] },
  ]);
});

test("an unterminated fence swallows the rest of the message instead of throwing", () => {
  assert.deepEqual(parseMarkdown("```\nline 1\nline 2"), [
    { kind: "code", text: "line 1\nline 2" },
  ]);
});

test("headings support levels 1-3; deeper levels are plain paragraphs", () => {
  const kinds = parseMarkdown("# a\n## b\n### c\n#### d").map((b) => [b.kind, b.level]);
  assert.deepEqual(kinds, [
    ["heading", 1],
    ["heading", 2],
    ["heading", 3],
    ["paragraph", undefined],
  ]);
});

test("tables support one and two columns and tolerate ragged rows", () => {
  const [two] = parseMarkdown("| Check | Ran |\n| --- | --- |\n| lipsync | yes |\n| only-one |");
  assert.equal(two.kind, "table");
  assert.equal(two.headers.length, 2);
  assert.equal(two.rows.length, 2);

  const [one] = parseMarkdown("| Solo |\n| --- |\n| value |");
  assert.equal(one.kind, "table");
  assert.equal(one.headers.length, 1);
  assert.equal(one.rows.length, 1);
});

test("a prose line containing a pipe is not mistaken for a table", () => {
  const [block] = parseMarkdown("pick a | b");
  assert.equal(block.kind, "paragraph");
});

test("bullet and ordered lists stay separate blocks", () => {
  const blocks = parseMarkdown("- one\n* two\n1. first\n2. second");
  assert.deepEqual(
    blocks.map((b) => [b.kind, b.items.length]),
    [
      ["ul", 2],
      ["ol", 2],
    ]
  );
});

test("consecutive quote lines merge into one blockquote", () => {
  const blocks = parseMarkdown("> a\n> b");
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].kind, "quote");
});

test("empty and whitespace-only input yields no blocks; CRLF is handled", () => {
  assert.deepEqual(parseMarkdown(""), []);
  assert.deepEqual(parseMarkdown("  \n\t\n"), []);
  assert.equal(parseMarkdown("# t\r\ntext\r\n").length, 2);
});

test("parseMarkdown heading matching runs in linear time on repeated spaces", () => {
  const paddedHeading = `#${"  ".repeat(25_000)}Title`;
  const adversarial = `#${"  ".repeat(25_000)}a\u2028b`;
  const start = performance.now();
  assert.deepEqual(parseMarkdown(paddedHeading), [
    { kind: "heading", level: 1, children: [{ kind: "text", text: "Title" }] },
  ]);
  const [nonHeading] = parseMarkdown(adversarial);
  assert.equal(nonHeading.kind, "paragraph");
  assert.ok(performance.now() - start < 50);
});
