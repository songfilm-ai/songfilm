// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

export const DEFAULT_REVIEW_FPS = 24;

export type PhonemeSymbol = "M" | "B" | "P" | "W";
export type PhonemeKind = "bilabial_closure" | "lip_rounding";

export interface PhonemeAnchor {
  time: number;
  relative_time: number;
  phoneme: PhonemeSymbol;
  kind: PhonemeKind;
  word: string;
}

export interface WordTimestampLike {
  word?: string | null;
  text?: string | null;
  start: number;
  end: number;
}

export interface NormalizedBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

export const DEFAULT_THUMB_TEST_BOX: NormalizedBox = {
  x: 0.34,
  y: 0.62,
  w: 0.32,
  h: 0.22,
};

const BILABIAL_MAP: Record<string, PhonemeSymbol> = { m: "M", b: "B", p: "P" };
const SILENT_W_WORDS = new Set(["who", "whom", "whose", "whoever", "whomever", "whole", "wholly"]);
const SILENT_P_PREFIXES = ["ps", "pn", "pt"];

export function resolveClipFps(
  actualFps?: number | null,
  manifestFps?: number | null
): number {
  for (const candidate of [actualFps, manifestFps]) {
    if (typeof candidate === "number" && Number.isFinite(candidate) && candidate >= 1 && candidate <= 120) {
      return candidate;
    }
  }
  return DEFAULT_REVIEW_FPS;
}

export function computeFrameStepTime(
  currentTime: number,
  deltaFrames: number,
  fps: number,
  duration?: number | null
): number {
  const safeFps = resolveClipFps(fps);
  const safeCur = Number.isFinite(currentTime) && currentTime >= 0 ? currentTime : 0;
  const safeDelta = Number.isFinite(deltaFrames) ? deltaFrames : 0;
  let next = safeCur + safeDelta / safeFps;
  if (next < 0) next = 0;
  if (typeof duration === "number" && Number.isFinite(duration) && duration > 0 && next > duration) {
    next = duration;
  }
  return Math.round(next * 10_000) / 10_000;
}

export function stepVideoByFrames(
  video: { currentTime: number; duration: number; paused?: boolean; pause?: () => void } | null | undefined,
  deltaFrames: number,
  fps: number
): number | null {
  if (!video) return null;
  if (typeof video.pause === "function" && !video.paused) {
    video.pause();
  }
  const next = computeFrameStepTime(video.currentTime, deltaFrames, fps, video.duration);
  video.currentTime = next;
  return next;
}

export function seekVideoToRelativeTime(
  video: { currentTime: number; duration: number; paused?: boolean; pause?: () => void } | null | undefined,
  relativeSeconds: number,
  headHandleSeconds = 0
): number | null {
  if (!video || !Number.isFinite(relativeSeconds)) return null;
  if (typeof video.pause === "function" && !video.paused) {
    video.pause();
  }
  const safeHead =
    typeof headHandleSeconds === "number" && Number.isFinite(headHandleSeconds) && headHandleSeconds > 0
      ? headHandleSeconds
      : 0;
  let target = Math.max(0, relativeSeconds + safeHead);
  if (Number.isFinite(video.duration) && video.duration > 0) {
    target = Math.min(video.duration, target);
  }
  const rounded = Math.round(target * 10_000) / 10_000;
  video.currentTime = rounded;
  return rounded;
}

export function mouthBoxKey(mouthBox?: readonly number[] | null): string {
  if (!mouthBox || mouthBox.length !== 4) return "";
  return mouthBox.every((v) => typeof v === "number" && Number.isFinite(v)) ? mouthBox.join(",") : "";
}

export interface ContainedMediaRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export const FULL_MEDIA_RECT: ContainedMediaRect = { left: 0, top: 0, width: 1, height: 1 };

export function computeContainedMediaRect(
  containerW: number,
  containerH: number,
  mediaW: number,
  mediaH: number
): ContainedMediaRect {
  if (
    !Number.isFinite(containerW) ||
    !Number.isFinite(containerH) ||
    !Number.isFinite(mediaW) ||
    !Number.isFinite(mediaH) ||
    containerW <= 0 ||
    containerH <= 0 ||
    mediaW <= 0 ||
    mediaH <= 0
  ) {
    return { ...FULL_MEDIA_RECT };
  }
  const scale = Math.min(containerW / mediaW, containerH / mediaH);
  const rw = (mediaW * scale) / containerW;
  const rh = (mediaH * scale) / containerH;
  return {
    left: Math.round(((1 - rw) / 2) * 10_000) / 10_000,
    top: Math.round(((1 - rh) / 2) * 10_000) / 10_000,
    width: Math.round(rw * 10_000) / 10_000,
    height: Math.round(rh * 10_000) / 10_000,
  };
}

export function isEditableShortcutTarget(target: EventTarget | null): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as { tagName?: string; isContentEditable?: boolean; closest?: (sel: string) => unknown };
  const tag = (el.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable) {
    return true;
  }
  if (typeof el.closest === "function") {
    return Boolean(el.closest('[contenteditable="true"], [contenteditable=""]'));
  }
  return false;
}

export function resolveThumbTestBox(mouthBox?: readonly number[] | null): NormalizedBox {
  if (!mouthBox || mouthBox.length !== 4) return { ...DEFAULT_THUMB_TEST_BOX };
  const [rx, ry, rw, rh] = mouthBox;
  if (![rx, ry, rw, rh].every((v) => typeof v === "number" && Number.isFinite(v))) {
    return { ...DEFAULT_THUMB_TEST_BOX };
  }
  if (rw <= 0 || rh <= 0) return { ...DEFAULT_THUMB_TEST_BOX };
  const w = Math.max(0.08, Math.min(0.85, rw));
  const h = Math.max(0.08, Math.min(0.85, rh));
  const x = Math.max(0, Math.min(1 - w, rx));
  const y = Math.max(0, Math.min(1 - h, ry));
  return {
    x: Math.round(x * 10_000) / 10_000,
    y: Math.round(y * 10_000) / 10_000,
    w: Math.round(w * 10_000) / 10_000,
    h: Math.round(h * 10_000) / 10_000,
  };
}

export function clampDragBox(box: NormalizedBox, dxNorm: number, dyNorm: number): NormalizedBox {
  const safeDx = Number.isFinite(dxNorm) ? dxNorm : 0;
  const safeDy = Number.isFinite(dyNorm) ? dyNorm : 0;
  const x = Math.max(0, Math.min(1 - box.w, box.x + safeDx));
  const y = Math.max(0, Math.min(1 - box.h, box.y + safeDy));
  return {
    ...box,
    x: Math.round(x * 10_000) / 10_000,
    y: Math.round(y * 10_000) / 10_000,
  };
}

export function extractBilabialPhonemeAnchors(
  words: readonly WordTimestampLike[] | null | undefined,
  shotStart = 0,
  shotEnd?: number | null,
  maxAnchors = 32
): PhonemeAnchor[] {
  if (!words || !words.length || !Number.isFinite(shotStart) || maxAnchors <= 0) return [];
  const startS = Math.max(0, shotStart);
  const endS = typeof shotEnd === "number" && Number.isFinite(shotEnd) ? shotEnd : null;
  if (endS !== null && endS <= startS) return [];

  const candidates: PhonemeAnchor[] = [];
  for (const item of words) {
    const rawWord = item.word ?? item.text ?? "";
    if (typeof rawWord !== "string" || !Number.isFinite(item.start) || !Number.isFinite(item.end)) {
      continue;
    }
    if (item.start < 0) continue;
    const wStart = item.start;
    const wEnd = Math.max(wStart, item.end);
    if (wEnd < startS || (endS !== null && wStart > endS)) continue;
    const display = rawWord.replace(/\s+/g, " ").trim().slice(0, 48);
    const token = display
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/[^a-z]/g, "");
    if (!token) continue;
    const wDur = Math.max(0, wEnd - wStart);
    const n = token.length;
    for (let i = 0; i < n; i += 1) {
      const ch = token[i];
      if (i > 0 && token[i - 1] === ch) continue;
      let sym: PhonemeSymbol | null = null;
      let kind: PhonemeKind = "bilabial_closure";
      if (ch in BILABIAL_MAP) {
        if (
          ch === "p" &&
          ((i + 1 < n && token[i + 1] === "h") ||
            (i === 0 && SILENT_P_PREFIXES.some((p) => token.startsWith(p))))
        ) {
          continue;
        }
        if (
          ch === "b" &&
          ((i === n - 1 && i > 0 && token[i - 1] === "m") ||
            (i + 1 < n &&
              token[i + 1] === "t" &&
              (i + 2 === n ||
                token.includes("debt") ||
                token.includes("doubt") ||
                token.includes("subtl"))))
        ) {
          continue;
        }
        sym = BILABIAL_MAP[ch];
      } else if (ch === "w") {
        if ((i === 0 && n >= 2 && token[1] === "r") || (i === 0 && SILENT_W_WORDS.has(token))) {
          continue;
        }
        if (i > 0 && "aeou".includes(token[i - 1])) continue;
        sym = "W";
        kind = "lip_rounding";
      }
      if (!sym) continue;
      const frac = i === 0 ? 0.05 : Math.min(0.92, i / n);
      const tAbs = wStart + frac * wDur;
      if (tAbs < startS - 1e-6 || (endS !== null && tAbs > endS + 1e-6)) continue;
      const clamped = Math.max(startS, endS !== null ? Math.min(endS, tAbs) : tAbs);
      candidates.push({
        time: Math.round(clamped * 1000) / 1000,
        relative_time: Math.round(Math.max(0, clamped - startS) * 1000) / 1000,
        phoneme: sym,
        kind,
        word: display,
      });
    }
  }
  candidates.sort((a, b) => a.time - b.time || a.phoneme.localeCompare(b.phoneme));
  const deduped: PhonemeAnchor[] = [];
  for (const anchor of candidates) {
    if (!deduped.length || Math.abs(anchor.time - deduped[deduped.length - 1].time) >= 0.06) {
      deduped.push(anchor);
      if (deduped.length >= maxAnchors) break;
    }
  }
  return deduped;
}
