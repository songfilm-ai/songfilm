// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * A shot's other takes: earlier renders that QC rejected or that a newer take replaced.
 *
 * Every take stays on disk with its QC report, so the review desk can show them behind a
 * collapsed "Other takes" section and let the person use one instead, without re-rendering.
 */

export interface TakeCheck {
  name: string;
  status: string;
  hard: boolean;
  detail: string;
}

export interface TakeLike {
  number: number;
  path?: string | null;
  created_at: string;
  error?: string | null;
  qc?: { passed: boolean; checks: TakeCheck[] } | null;
}

export interface TakeStateLike<T extends TakeLike = TakeLike> {
  attempts: T[];
  selected_attempt?: number | null;
}

/** The take the viewer shows: the selected one, else the newest (matches getActiveAttempt). */
export function currentTakeNumber(state: TakeStateLike): number | null {
  const selected = state.selected_attempt;
  if (selected !== null && selected !== undefined && state.attempts.some((a) => a.number === selected)) {
    return selected;
  }
  return state.attempts.length > 0 ? state.attempts[state.attempts.length - 1].number : null;
}

/** Takes other than the current one that have a file to show, newest first. */
export function otherTakes<T extends TakeLike>(state: TakeStateLike<T>): T[] {
  const current = currentTakeNumber(state);
  return state.attempts
    .filter((a) => a.number !== current && Boolean(a.path))
    .sort((a, b) => b.number - a.number);
}

const CHECK_LABELS = new Map<string, string>([
  ["face_framing", "Framing"],
  ["face_present", "Face not found"],
  ["identity", "Doesn't look like the cast"],
  ["vision_identity", "Doesn't look like the cast"],
  ["vision_character", "Character looks off"],
  ["vision_spec", "Doesn't match the shot"],
  ["vision_artifacts", "Visual glitches"],
  ["sharpness", "Blurry"],
  ["exposure", "Exposure"],
  ["lipsync", "Lip-sync"],
  ["temporal", "Motion"],
  ["dimensions", "Wrong size"],
  ["duration", "Wrong length"],
]);

export function checkLabel(name: string): string {
  const known = CHECK_LABELS.get(name);
  if (known) return known;
  const words = name.replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "Check";
}

export interface TakeReason {
  label: string;
  detail: string;
}

export interface TakeVerdict {
  passed: boolean;
  reasons: TakeReason[];
}

/** Why QC turned a take down, in plain words; hard failures first. */
export function takeVerdict(take: TakeLike): TakeVerdict {
  if (take.error) return { passed: false, reasons: [{ label: "Render failed", detail: take.error }] };
  if (!take.qc) return { passed: true, reasons: [] };
  const failed = take.qc.checks
    .filter((c) => c.status === "failed")
    .sort((a, b) => Number(b.hard) - Number(a.hard));
  return {
    passed: take.qc.passed,
    reasons: failed.map((c) => ({ label: checkLabel(c.name), detail: c.detail })),
  };
}

/**
 * True when a clip was rendered from a different frame than the shot's current still: it was
 * made before the current still existed, or before a person picked that still by hand.
 * mvdirector does not record a clip's source frame, so this compares times.
 */
export function clipFromOtherFrame(
  clip: TakeLike,
  still: TakeStateLike,
  stillChosenAt?: string | null
): boolean {
  const current = currentTakeNumber(still);
  const currentStill = still.attempts.find((a) => a.number === current);
  const clipTime = Date.parse(clip.created_at);
  if (Number.isNaN(clipTime)) return false;
  const since = [currentStill?.created_at, stillChosenAt ?? undefined]
    .map((t) => (t ? Date.parse(t) : Number.NaN))
    .filter((t) => !Number.isNaN(t));
  return since.some((t) => clipTime < t);
}
