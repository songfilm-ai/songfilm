// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Plain-language display names for the engine's internal ids (outfits, shots), so the studio never
 * shows a raw `street_coat` or `s004` to someone who has not read the docs. Display only: the ids
 * themselves are still what gets saved and sent to the API.
 */

/** Engine terms that would not read well even with spaces added. */
const KNOWN_TERMS: Record<string, string> = {
  broll: "Mood shot",
  b_roll: "Mood shot",
  lipsync: "Singing",
  performance: "Performance",
  close_up: "Close-up",
};

/** `street_coat` → `Street coat`; `stage-leather2` → `Stage leather 2`. Falls back to the id. */
export function friendlyName(id: string): string {
  const normalizedKey = id.trim().toLowerCase().replace(/[\s-]+/g, "_");
  if (Object.hasOwn(KNOWN_TERMS, normalizedKey)) {
    return KNOWN_TERMS[normalizedKey];
  }
  const words = id
    .replace(/[_\-]+/g, " ")
    .replace(/([a-z])(\d)/gi, "$1 $2")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
  if (!words) return id;
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function parseShotNumber(id: string): string | undefined {
  const m = /^s(\d+)$/i.exec(id.trim());
  if (!m) return undefined;
  const digits = m[1];
  let firstNonZero = 0;
  while (firstNonZero < digits.length - 1 && digits.charCodeAt(firstNonZero) === 48 /* "0" */) {
    firstNonZero += 1;
  }
  return digits.slice(firstNonZero);
}

/** `s004` → `Shot 4`. Ids that do not follow the `s<number>` pattern are shown as they are. */
export function shotLabel(id: string): string {
  const num = parseShotNumber(id);
  return num !== undefined ? `Shot ${num}` : id;
}

/** A comma-separated list of shot ids as plain labels: `s002, s003` → `Shots 2, 3`. */
export function shotList(ids: string[]): string {
  if (ids.length === 0) return "";
  const nums = ids.map(parseShotNumber);
  if (nums.every((n): n is string => n !== undefined)) {
    return `${ids.length === 1 ? "Shot" : "Shots"} ${nums.join(", ")}`;
  }
  return ids.map(shotLabel).join(", ");
}
