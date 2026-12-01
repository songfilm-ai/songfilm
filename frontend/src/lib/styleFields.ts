// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/** Max lengths mirror the backend's ``UpdateTextInputsRequest`` limits. */
export const MAX_MUSIC_STYLE_CHARS = 2000;
export const MAX_VIBE_CHARS = 50_000;

/** Legacy saves copied the single Creative Vibe box into music_style, truncated to 200 chars. */
const LEGACY_STYLE_TRUNCATION = 200;
/** Slack for the legacy copy losing trailing whitespace when the backend stripped it. */
const LEGACY_TRUNCATION_SLACK = 10;

export interface StyleFields {
  musicStyle: string;
  vibe: string;
}

/**
 * Split saved project text into the start screen's two boxes: Music Style and Creative Vibe.
 *
 * Projects saved before the boxes were separate stored the one vibe text as
 * ``director_guidance`` plus a ≤200-char copy in ``music_style``. That copy is not a real
 * music style, so it is folded back into the vibe instead of being shown twice.
 */
export function splitStyleFields(
  musicStyle: string | null | undefined,
  directorGuidance: string | null | undefined
): StyleFields {
  const style = (musicStyle ?? "").trim();
  const guidance = (directorGuidance ?? "").trim();
  const legacyCopy =
    style !== "" &&
    (guidance === style ||
      (style.length >= LEGACY_STYLE_TRUNCATION - LEGACY_TRUNCATION_SLACK &&
        style.length <= LEGACY_STYLE_TRUNCATION &&
        guidance.startsWith(style)));
  return legacyCopy ? { musicStyle: "", vibe: guidance } : { musicStyle: style, vibe: guidance };
}
