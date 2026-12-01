// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Helpers for the Original / Polished A/B comparison in the audio polish panel.
 */

export type CompareSide = "original" | "polished";

export interface SideGains {
  original: number;
  polished: number;
}

const UNITY: SideGains = { original: 1, polished: 1 };

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * Linear playback gains that make both versions play at the same integrated loudness.
 *
 * Only the louder side is attenuated (gain <= 1), because `HTMLMediaElement.volume` cannot
 * exceed 1. Without both measurements there is nothing to match, so both play at unity.
 */
export function loudnessMatchGains(
  originalLufs: number | null | undefined,
  polishedLufs: number | null | undefined
): SideGains {
  if (!isFiniteNumber(originalLufs) || !isFiniteNumber(polishedLufs)) {
    return UNITY;
  }
  const diffDb = polishedLufs - originalLufs;
  const attenuation = Math.pow(10, -Math.abs(diffDb) / 20);
  return diffDb > 0
    ? { original: 1, polished: attenuation }
    : { original: attenuation, polished: 1 };
}

/** Whether loudness matching is possible from the recorded measurements. */
export function canLoudnessMatch(
  originalLufs: number | null | undefined,
  polishedLufs: number | null | undefined
): boolean {
  return isFiniteNumber(originalLufs) && isFiniteNumber(polishedLufs);
}

/** Effective element volume for a side: the listener's volume scaled by its match gain. */
export function effectiveVolume(userVolume: number, gain: number): number {
  const v = (isFiniteNumber(userVolume) ? userVolume : 1) * (isFiniteNumber(gain) ? gain : 1);
  return Math.min(1, Math.max(0, v));
}

/**
 * Recover the listener's intended volume after they moved the native volume slider on a side
 * that is being played at `gain`. Clamped to [0, 1].
 */
export function userVolumeFromElement(elementVolume: number, gain: number): number {
  if (!isFiniteNumber(elementVolume)) return 1;
  if (!isFiniteNumber(gain) || gain <= 0) return Math.min(1, Math.max(0, elementVolume));
  return Math.min(1, Math.max(0, elementVolume / gain));
}

/** Human label for the level change applied to a side, e.g. "-3.0 dB" (empty at unity). */
export function formatGainDb(gain: number): string {
  if (!isFiniteNumber(gain) || gain <= 0 || gain >= 0.9995) return "";
  return `${(20 * Math.log10(gain)).toFixed(1)} dB`;
}

/** Format a LUFS reading for display, or an em dash when unknown. */
export function formatLufs(lufs: number | null | undefined): string {
  return isFiniteNumber(lufs) ? `${lufs.toFixed(1)} LUFS` : "—";
}

/**
 * Cache-buster derived solely from audio polish state so unrelated project edits (like
 * auto-saving lyrics or style notes) never interrupt or reload the A/B <audio> players.
 */
export function polishCacheKey(inputs: {
  audio_polished_at?: string | null;
  audio_polish_preset?: string | null;
  audio_original_lufs?: number | null;
  audio_polished_lufs?: number | null;
}): string {
  if (typeof inputs.audio_polished_at === "string" && inputs.audio_polished_at.trim()) {
    return inputs.audio_polished_at.trim();
  }
  const orig = isFiniteNumber(inputs.audio_original_lufs)
    ? inputs.audio_original_lufs.toFixed(2)
    : "";
  const pol = isFiniteNumber(inputs.audio_polished_lufs)
    ? inputs.audio_polished_lufs.toFixed(2)
    : "";
  return `${inputs.audio_polish_preset ?? "polished"}_${orig}_${pol}`;
}
