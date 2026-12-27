// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/** Default hybrid/narrative lip-sync screen-time share (matches mvdirector PlanningConfig). */
export const DEFAULT_LIPSYNC_SHARE = 0.35;
export const DEFAULT_LIPSYNC_SHARE_OPTION = "0.35";

/** Canonical preset values shared by DropStartView and StageInputs singing-share selectors. */
export const SINGING_SHARE_PRESET_VALUES = new Set([
  "0.2",
  "0.35",
  "0.45",
  "0.7",
  "unlimited",
]);

/** Normalize backend `max_lipsync_share` floats (e.g. `0.35000000004 -> "0.35"`, `null -> "unlimited"`). */
export function normalizeLipsyncShareOption(value: number | null | undefined): string {
  if (value === null) return "unlimited";
  if (typeof value !== "number" || !Number.isFinite(value)) return DEFAULT_LIPSYNC_SHARE_OPTION;
  const clamped = Math.max(0, Math.min(1, value));
  const rounded = Math.round(clamped * 100) / 100;
  return String(rounded);
}
