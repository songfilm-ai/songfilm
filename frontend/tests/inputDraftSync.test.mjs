// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import assert from "node:assert/strict";
import test from "node:test";
import { mergeIncomingLyrics } from "../.test-dist/inputDraftSync.js";

test("mergeIncomingLyrics preserves local lyrics when stem ingestion returns empty lyrics", () => {
  const pasted = "[Verse 1]\nHold the signal through the night";
  assert.equal(mergeIncomingLyrics(pasted, ""), pasted);
  assert.equal(mergeIncomingLyrics(pasted, "   \n  "), pasted);
  assert.equal(mergeIncomingLyrics(pasted, null), pasted);
  assert.equal(mergeIncomingLyrics(pasted, undefined), pasted);
});

test("mergeIncomingLyrics adopts server lyrics when local draft is empty or nullish", () => {
  const transcribed = "[Verse 1]\nTranscribed from Whisper";
  assert.equal(mergeIncomingLyrics("", transcribed), transcribed);
  assert.equal(mergeIncomingLyrics("   ", transcribed), transcribed);
  assert.equal(mergeIncomingLyrics(null, transcribed), transcribed);
  assert.equal(mergeIncomingLyrics(undefined, transcribed), transcribed);
  assert.equal(mergeIncomingLyrics(null, null), "");
});

test("mergeIncomingLyrics preserves local lyrics over server lyrics unless overwriteNonEmpty is set", () => {
  const pasted = "[Verse 1]\nUser pasted lyrics";
  const server = "[Verse 1]\nWhisper draft";
  assert.equal(mergeIncomingLyrics(pasted, server), pasted);
  assert.equal(mergeIncomingLyrics(pasted, server, { overwriteNonEmpty: true }), server);
  assert.equal(mergeIncomingLyrics(pasted, "", { overwriteNonEmpty: true }), "");
});
