// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for resolving and formatting per-shot / per-clip lyrics so
 * creators can tell where each clip sits in the song without relying solely
 * on timestamps. Zero imports outside src/lib/ so tsconfig.test.json compiles cleanly.
 */

export interface MinimalLyricLine {
  text: string;
  section?: string | null;
  start?: number | null;
  end?: number | null;
}

export interface MinimalShotForLyrics {
  id?: string;
  start: number;
  end: number;
  lyrics?: string | null;
  section?: string | null;
}

export interface MinimalAnalysisForLyrics {
  lyric_lines?: readonly MinimalLyricLine[] | null;
}

const DEFAULT_UNTIMED_LINE_DURATION_SEC = 2.5;
const MIN_OVERLAP_SECONDS = 0.4;
const MIN_OVERLAP_RATIO = 0.3;

function normalizeLyricWhitespace(text: unknown): string {
  // Tolerate malformed API payloads (null / numbers / objects) so a bad lyric field can never
  // throw inside a React render and blank the whole page.
  return typeof text === "string" ? text.replace(/\s+/g, " ").trim() : "";
}

/**
 * Resolve the sung lyrics for a shot/clip.
 *
 * Uses `shot.lyrics` when already populated by the planner; otherwise falls
 * back to timed `analysis.lyric_lines` that meaningfully overlap `[shot.start, shot.end]`
 * (for example when a lyric line straddles a cut boundary and its midpoint
 * landed in the neighboring shot).
 */
export function resolveShotLyrics(
  shot: MinimalShotForLyrics | null | undefined,
  analysis?: MinimalAnalysisForLyrics | null
): string {
  if (!shot) return "";
  const direct = normalizeLyricWhitespace(shot.lyrics);
  if (direct) return direct;

  const lines = analysis?.lyric_lines;
  if (
    !lines ||
    lines.length === 0 ||
    !Number.isFinite(shot.start) ||
    !Number.isFinite(shot.end) ||
    shot.end <= shot.start
  ) {
    return "";
  }

  const shotDuration = shot.end - shot.start;
  const matched: string[] = [];

  for (const line of lines) {
    const text = normalizeLyricWhitespace(line.text);
    if (!text) continue;
    const lineStart =
      typeof line.start === "number" && Number.isFinite(line.start) ? line.start : null;
    if (lineStart === null) continue;
    const lineEnd =
      typeof line.end === "number" && Number.isFinite(line.end) && line.end > lineStart
        ? line.end
        : lineStart + DEFAULT_UNTIMED_LINE_DURATION_SEC;

    const overlap = Math.min(shot.end, lineEnd) - Math.max(shot.start, lineStart);
    if (overlap <= 0) continue;

    const minRefDuration = Math.min(shotDuration, lineEnd - lineStart);
    if (overlap >= MIN_OVERLAP_SECONDS || overlap >= minRefDuration * MIN_OVERLAP_RATIO) {
      matched.push(text);
    }
  }

  return matched.join(" / ");
}

/**
 * Format a compact lyric snippet suitable for tooltips or tight timeline tiles.
 */
export function truncateLyricSnippet(text: string, maxLength = 60): string {
  const cleaned = normalizeLyricWhitespace(text);
  if (!cleaned) return "";
  if (!Number.isFinite(maxLength) || maxLength <= 1 || cleaned.length <= maxLength) return cleaned;
  return `${cleaned.slice(0, Math.floor(maxLength) - 1).trimEnd()}…`;
}

/**
 * Resolve a clip's display lyrics from an optional explicit excerpt (e.g., on
 * planned/rendered short-form clips) with fallback to overlapping timed
 * analysis lyric lines for its `[start, end]` window.
 */
export function resolveClipLyrics(
  clip: {
    start: number;
    end: number;
    lyric_excerpt?: string | null;
    lyrics?: string | null;
  },
  analysis?: MinimalAnalysisForLyrics | null
): string {
  const explicit = normalizeLyricWhitespace(clip.lyric_excerpt) || normalizeLyricWhitespace(clip.lyrics);
  if (explicit) return explicit;
  return resolveShotLyrics({ start: clip.start, end: clip.end, lyrics: "" }, analysis);
}
