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

const CANONICAL_NUMERIC_PRESETS: ReadonlyArray<readonly [number, string]> = [
  [0.2, "0.2"],
  [0.35, "0.35"],
  [0.45, "0.45"],
  [0.7, "0.7"],
];

const FLOAT_DRIFT_EPS = 1e-6;

/**
 * Normalize backend `max_lipsync_share` floats for `<select>` values without mutating genuine
 * sub-percent custom values (e.g. `0.35000000004 -> "0.35"`, `0.125 -> "0.125"`, `null -> "unlimited"`).
 */
export function normalizeLipsyncShareOption(value: number | null | undefined): string {
  if (value === null) return "unlimited";
  if (typeof value !== "number" || !Number.isFinite(value)) return DEFAULT_LIPSYNC_SHARE_OPTION;
  const clamped = Math.max(0, Math.min(1, value));
  for (const [presetNum, presetStr] of CANONICAL_NUMERIC_PRESETS) {
    if (Math.abs(clamped - presetNum) <= FLOAT_DRIFT_EPS) {
      return presetStr;
    }
  }
  const rounded = Math.round(clamped * 10000) / 10000;
  return String(rounded);
}

/** Parse a singing-share `<select>` option back into `number | null`, rejecting empty/non-finite strings. */
export function parseLipsyncShareOption(draft: string): number | null {
  const trimmed = draft.trim();
  if (trimmed === "unlimited") return null;
  if (trimmed === "") return DEFAULT_LIPSYNC_SHARE;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return DEFAULT_LIPSYNC_SHARE;
  return Math.max(0, Math.min(1, parsed));
}

/** Format a normalized singing-share option as a human-readable percentage label (e.g. `0.125 -> "12.5"`). */
export function formatLipsyncSharePercent(option: string): string {
  const parsed = Number(option);
  if (!Number.isFinite(parsed)) return String(Math.round(DEFAULT_LIPSYNC_SHARE * 100));
  const pct = Math.max(0, Math.min(100, parsed * 100));
  const rounded = Math.round(pct * 100) / 100;
  return String(rounded);
}

export interface LipsyncShareUpdate {
  shouldSend: boolean;
  value: number | null;
}

/**
 * Decide whether a singing-share selector value should be sent to the backend.
 * Omitting `max_lipsync_share` when untouched/unchanged keeps mvdirector's stock default and
 * auto-tuning (e.g. rap 0.60, instrumental 0.0) intact across mvdirector 2.6.0 and newer releases.
 */
export function resolveLipsyncShareUpdate(
  draft: string,
  currentServerValue: number | null | undefined,
  userTouched: boolean
): LipsyncShareUpdate {
  const parsed = parseLipsyncShareOption(draft);
  if (!userTouched) {
    return { shouldSend: false, value: parsed };
  }
  if (currentServerValue !== undefined) {
    const serverOpt = normalizeLipsyncShareOption(currentServerValue);
    const draftOpt = normalizeLipsyncShareOption(parsed);
    if (serverOpt === draftOpt) {
      return { shouldSend: false, value: parsed };
    }
  }
  return { shouldSend: true, value: parsed };
}
