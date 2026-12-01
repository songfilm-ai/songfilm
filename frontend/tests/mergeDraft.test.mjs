// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { mergeById, mergeField, sameValue } from "../.test-dist/mergeDraft.js";

test("sameValue compares structurally", () => {
  assert.equal(sameValue([{ id: "a" }], [{ id: "a" }]), true);
  assert.equal(sameValue([{ id: "a" }], [{ id: "b" }]), false);
  assert.equal(sameValue("x", "x"), true);
});

test("an untouched field adopts the new server value", () => {
  assert.equal(mergeField("server v1", "server v1", "server v2"), "server v2");
});

test("an edited field survives a background server refresh", () => {
  assert.equal(mergeField("my edit", "server v1", "server v2"), "my edit");
});

test("structured fields (wardrobe lists) are compared by value, not identity", () => {
  const prev = [{ id: "coat" }];
  assert.deepEqual(mergeField([{ id: "coat" }], prev, [{ id: "coat" }, { id: "hat" }]), [
    { id: "coat" },
    { id: "hat" },
  ]);
  assert.deepEqual(mergeField([{ id: "edited" }], prev, [{ id: "coat" }, { id: "hat" }]), [
    { id: "edited" },
  ]);
});

const shot = (id, still, extra = {}) => ({ id, still_prompt: still, review: "r0", ...extra });

test("mergeById keeps only the edited fields and refreshes everything else", () => {
  const prev = [shot("s001", "old-1"), shot("s002", "old-2")];
  const local = [shot("s001", "MY EDIT"), shot("s002", "old-2")];
  const next = [shot("s001", "old-1", { review: "r1" }), shot("s002", "co-director fix")];

  const merged = mergeById(local, prev, next, ["still_prompt"]);

  assert.deepEqual(merged, [
    shot("s001", "MY EDIT", { review: "r1" }),
    shot("s002", "co-director fix"),
  ]);
});

test("mergeById adopts shots new to the server and drops removed ones", () => {
  const prev = [shot("s001", "a"), shot("s002", "b")];
  const local = [shot("s001", "a"), shot("s002", "b")];
  const next = [shot("s001", "a"), shot("s003", "c")];

  assert.deepEqual(
    mergeById(local, prev, next, ["still_prompt"]).map((s) => s.id),
    ["s001", "s003"]
  );
});

const chapter = (id, title, extra = {}) => ({
  id,
  index: 0,
  start: 0,
  end: 12,
  title,
  artist: null,
  bpm: 124,
  energy: 0.7,
  mood_tags: ["atmospheric"],
  genre_tags: ["melodic house"],
  environment: "Rainy neon terminal",
  palette: "Cyan and amber",
  lighting: "Volumetric haze",
  motion_style: "Slow dolly glide",
  shot_ids: [`${id}_c01`],
  ...extra,
});

test("mergeById preserves unsaved mix chapter edits and refreshes server tags/metadata", () => {
  const editable = ["title", "artist", "environment", "palette", "lighting", "motion_style"];
  const prev = [chapter("ch01", "Opening Horizon")];
  const local = [chapter("ch01", "Opening Horizon (VIP)", { artist: "Aether" })];
  const next = [
    chapter("ch01", "Opening Horizon", {
      mood_tags: ["atmospheric", "hypnotic"],
      environment: "Server updated environment",
    }),
  ];

  const merged = mergeById(local, prev, next, editable);
  assert.equal(merged[0].title, "Opening Horizon (VIP)");
  assert.equal(merged[0].artist, "Aether");
  assert.equal(merged[0].environment, "Server updated environment");
  assert.deepEqual(merged[0].mood_tags, ["atmospheric", "hypnotic"]);
});
