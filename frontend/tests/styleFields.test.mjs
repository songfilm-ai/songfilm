// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { splitStyleFields } from "../.test-dist/styleFields.js";

test("splitStyleFields keeps separately saved style and vibe", () => {
  assert.deepEqual(splitStyleFields("Dark synthwave, 120 BPM", "Neon rooftop at dusk"), {
    musicStyle: "Dark synthwave, 120 BPM",
    vibe: "Neon rooftop at dusk",
  });
  assert.deepEqual(splitStyleFields("  Electropop  ", ""), { musicStyle: "Electropop", vibe: "" });
  assert.deepEqual(splitStyleFields(null, undefined), { musicStyle: "", vibe: "" });
});

test("splitStyleFields folds a legacy short-vibe copy back into the vibe", () => {
  assert.deepEqual(splitStyleFields("Moody neon city", "Moody neon city"), {
    musicStyle: "",
    vibe: "Moody neon city",
  });
});

test("splitStyleFields folds a legacy 200-char truncated copy back into the vibe", () => {
  const long = "Electropop, melodic EDM; icy reverb and detuned lead synth ".repeat(8).trim();
  const legacy = long.slice(0, 200).trim();
  assert.deepEqual(splitStyleFields(legacy, long), { musicStyle: "", vibe: long });
});

test("splitStyleFields keeps a short style that merely prefixes the vibe", () => {
  assert.deepEqual(splitStyleFields("Synthwave", "Synthwave visuals: neon grids"), {
    musicStyle: "Synthwave",
    vibe: "Synthwave visuals: neon grids",
  });
});
