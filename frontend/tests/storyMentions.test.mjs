// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import {
  applyStoryMentionSelection,
  extractStoryElements,
  filterStoryElements,
  findActiveMention,
  mergeShotBindings,
} from "../.test-dist/storyMentions.js";

const SAMPLE_MANIFEST = {
  character: {
    name: "Elias Vance",
    appearance: "Silver trench coat, dark tousled hair",
    invariants: "Thin silver scar above left eyebrow",
  },
  characters: {
    elias: {
      name: "Elias Vance",
      appearance: "Silver trench coat, dark tousled hair",
      invariants: "Thin silver scar",
    },
    mira: {
      name: "Mira Chen",
      appearance: "Crimson leather jacket",
      invariants: "Gold hoop earrings",
    },
  },
  visual_bible: {
    props: [
      {
        id: "brass_lantern",
        name: "Brass Lantern",
        description: "Weathered brass storm lantern glowing amber",
      },
      {
        id: "vintage_mic",
        name: "Vintage Ribbon Mic",
        description: "Chrome 1950s ribbon microphone",
      },
    ],
    settings: [
      {
        name: "Neon Rooftop",
        description: "Rain-slicked rooftop overlooking midnight city",
      },
      {
        name: "Prism Corridor",
        description: "Glass tunnel lit by sodium-vapor tubes",
      },
    ],
  },
};

test("extractStoryElements extracts characters, props, and settings and falls back to primary character", () => {
  const elements = extractStoryElements(SAMPLE_MANIFEST);
  assert.equal(elements.length, 6);
  assert.deepEqual(
    elements.map((e) => `${e.kind}:${e.id}:${e.displayName}`),
    [
      "character:elias:Elias Vance",
      "character:mira:Mira Chen",
      "prop:brass_lantern:Brass Lantern",
      "prop:vintage_mic:Vintage Ribbon Mic",
      "setting:Neon Rooftop:Neon Rooftop",
      "setting:Prism Corridor:Prism Corridor",
    ]
  );

  const singleChar = extractStoryElements({
    character: { name: "Nova Star", appearance: "Cyberpunk coat" },
    characters: {},
    visual_bible: { props: [], settings: [] },
  });
  assert.equal(singleChar.length, 1);
  assert.equal(singleChar[0].id, "nova_star");
  assert.equal(singleChar[0].displayName, "Nova Star");
});

test("findActiveMention detects valid @ triggers and ignores emails or punctuation stops", () => {
  assert.deepEqual(findActiveMention("@el", 3), { start: 0, end: 3, query: "el" });
  assert.deepEqual(findActiveMention("Close-up of @elias in rain", 18), {
    start: 12,
    end: 18,
    query: "elias",
  });
  assert.deepEqual(findActiveMention("Look at (@Neon Roof", 19), {
    start: 9,
    end: 19,
    query: "Neon Roof",
  });
  assert.equal(findActiveMention("Contact foo@bar.com today", 16), null);
  assert.equal(findActiveMention("Line 1 @el\nLine 2", 17), null);
  assert.equal(findActiveMention("Hello, @el. Next", 12), null);
});

test("filterStoryElements ranks prefix and word-boundary matches above substrings and subtitles", () => {
  const elements = extractStoryElements(SAMPLE_MANIFEST);
  assert.equal(filterStoryElements(elements, "").length, 6);

  const elMatch = filterStoryElements(elements, "el");
  assert.equal(elMatch[0].id, "elias");

  const lanternMatch = filterStoryElements(elements, "lantern");
  assert.equal(lanternMatch[0].id, "brass_lantern");

  const subMatch = filterStoryElements(elements, "sodium");
  assert.equal(subMatch[0].id, "Prism Corridor");
});

test("applyStoryMentionSelection inserts plain displayName cleanly and auto-binds shot metadata", () => {
  const elements = extractStoryElements(SAMPLE_MANIFEST);
  const elias = elements.find((e) => e.id === "elias");
  const lantern = elements.find((e) => e.id === "brass_lantern");
  const rooftop = elements.find((e) => e.id === "Neon Rooftop");
  assert.ok(elias && lantern && rooftop);

  // Mid-sentence before punctuation (no extra space before comma)
  const text1 = "Close-up of @el, holding the lamp.";
  const mention1 = findActiveMention(text1, 15);
  assert.ok(mention1);
  const res1 = applyStoryMentionSelection(text1, mention1, elias, {
    characters: [],
    props: [],
    setting: "Prism Corridor",
  });
  assert.equal(res1.nextText, "Close-up of Elias Vance, holding the lamp.");
  assert.equal(res1.nextCursorPos, "Close-up of Elias Vance".length);
  assert.deepEqual(res1.nextBindings, {
    characters: ["elias"],
    props: [],
    setting: "Prism Corridor",
  });

  // End of string adds trailing space; subsequent bindings are idempotent
  const text2 = "Holding @br";
  const mention2 = findActiveMention(text2, text2.length);
  assert.ok(mention2);
  const res2 = applyStoryMentionSelection(text2, mention2, lantern, res1.nextBindings);
  assert.equal(res2.nextText, "Holding Brass Lantern ");
  assert.equal(res2.nextCursorPos, "Holding Brass Lantern ".length);
  assert.deepEqual(res2.nextBindings, {
    characters: ["elias"],
    props: ["brass_lantern"],
    setting: "Prism Corridor",
  });

  // Setting updates setting; duplicate character is not duplicated
  const dup = mergeShotBindings(res2.nextBindings, elias);
  assert.deepEqual(dup.characters, ["elias"]);
  const withSet = mergeShotBindings(dup, rooftop);
  assert.equal(withSet.setting, "Neon Rooftop");
});

test("leading hyphen or underscore character IDs are ignored by extractStoryElements and mergeShotBindings", () => {
  const elements = extractStoryElements({
    characters: {
      "-bad_char": { name: "Bad Hyphen", appearance: "Jacket" },
      _bad_under: { name: "Bad Underscore", appearance: "Coat" },
      valid_1: { name: "Valid One", appearance: "Hat" },
    },
    visual_bible: { props: [], settings: [] },
  });
  assert.deepEqual(
    elements.map((e) => e.id),
    ["valid_1"]
  );

  const boundHyphen = mergeShotBindings(
    { characters: [], props: [], setting: "Stage" },
    { kind: "character", id: "-bad_char" }
  );
  assert.deepEqual(boundHyphen.characters, []);

  const boundUnderscore = mergeShotBindings(boundHyphen, {
    kind: "character",
    id: "_bad_under",
  });
  assert.deepEqual(boundUnderscore.characters, []);
});

test("extractStoryElements slugifies fallback character IDs in linear time on repeated hyphens", () => {
  const start = performance.now();
  const elements = extractStoryElements({
    character: { name: `${"-".repeat(50_000)}hero${"-".repeat(50_000)}` },
    characters: {},
    visual_bible: { props: [], settings: [] },
  });
  assert.equal(elements.length, 1);
  assert.equal(elements[0].id, "hero");

  const allHyphens = extractStoryElements({
    character: { name: "-".repeat(50_000) },
    characters: {},
    visual_bible: { props: [], settings: [] },
  });
  assert.equal(allHyphens[0].id, "lead");
  assert.ok(performance.now() - start < 50);
});
