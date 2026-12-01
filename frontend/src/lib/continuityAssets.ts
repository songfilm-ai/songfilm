// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for Wave 3 continuity assets: multi-photo character seeding,
 * 4-view set plate turnarounds, and shot rough-sketch validation.
 * Kept free of imports from ../types or ../api so tsconfig.test.json (rootDir: "src/lib") compiles cleanly.
 */

export const MAX_SEED_PHOTOS = 10;

export const SEED_ANGLE_OPTIONS = [
  "front",
  "profile",
  "three_quarter",
  "face",
  "back",
] as const;

export const SEED_ANGLE_LABELS: Record<string, string> = {
  front: "Front",
  profile: "Side Profile",
  three_quarter: "Three-Quarter",
  face: "Face Close-Up",
  back: "Back (Inferred/Seeded)",
};

export const PLATE_ANGLE_ORDER = ["wide", "reverse", "side", "detail"] as const;

export const PLATE_ANGLE_LABELS: Record<string, string> = {
  wide: "Wide Establishing",
  reverse: "Reverse Angle",
  side: "Side Angle",
  detail: "Architectural Detail",
};

export interface SeedPhotoEntryLike {
  name: string;
  type?: string;
  size?: number;
  angle?: string;
}

export type ContinuityValidationResult = { ok: true } | { ok: false; error: string };

export interface OrderedPanel {
  angle: string;
  label: string;
  path: string;
}

export type PlateCandidateKind =
  | "single_candidate"
  | "single_locked"
  | "turnaround_candidate"
  | "turnaround_sheet"
  | "other";

export interface PlateCandidateClassification {
  setName: string;
  kind: PlateCandidateKind;
  lockableSingle: boolean;
}

const VALID_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
const VALID_SEED_ANGLE_SET = new Set<string>(SEED_ANGLE_OPTIONS);

export function safeSeedImageMimeType(file: { name: string; type?: string }): string | null {
  const mime = (file.type || "").trim().toLowerCase();
  if (mime && VALID_IMAGE_TYPES.has(mime)) {
    return mime;
  }
  const lowerName = (file.name || "").trim().toLowerCase();
  if (lowerName.endsWith(".png")) return "image/png";
  if (lowerName.endsWith(".jpg") || lowerName.endsWith(".jpeg")) return "image/jpeg";
  if (lowerName.endsWith(".webp")) return "image/webp";
  return null;
}

function isSupportedImageFile(file: { name: string; type?: string }): boolean {
  return safeSeedImageMimeType(file) !== null;
}

export function defaultSeedAnglesForCount(
  count: number,
  layout?: "row" | "grid" | "columns"
): string[] {
  if (!Number.isFinite(count) || count <= 0) {
    return [];
  }
  const n = Math.floor(count);
  const order =
    layout === "columns"
      ? ["front", "profile", "face", "back", "three_quarter"]
      : ["front", "profile", "three_quarter", "face", "back"];
  if (n <= order.length) {
    return order.slice(0, n);
  }
  return Array.from({ length: n }, () => "");
}

export function validateSeedPhotoEntries(
  entries: ReadonlyArray<SeedPhotoEntryLike>
): ContinuityValidationResult {
  if (entries.length === 0) {
    return { ok: false, error: "Select at least 1 character reference photo." };
  }
  if (entries.length > MAX_SEED_PHOTOS) {
    return {
      ok: false,
      error: `At most ${MAX_SEED_PHOTOS} character reference photos are supported.`,
    };
  }
  const seenAngles = new Set<string>();
  let nonEmptyCount = 0;

  for (let i = 0; i < entries.length; i += 1) {
    const entry = entries[i];
    if (!isSupportedImageFile(entry)) {
      return {
        ok: false,
        error: `Photo #${i + 1} (${entry.name || "unnamed"}) must be a PNG, JPEG, or WebP image.`,
      };
    }
    if (typeof entry.size === "number" && entry.size <= 0) {
      return {
        ok: false,
        error: `Photo #${i + 1} (${entry.name || "unnamed"}) is empty.`,
      };
    }
    const angle = (entry.angle || "").trim();
    if (angle) {
      if (!VALID_SEED_ANGLE_SET.has(angle)) {
        return {
          ok: false,
          error: `Photo #${i + 1} has unsupported angle "${angle}".`,
        };
      }
      if (seenAngles.has(angle)) {
        return {
          ok: false,
          error: `Duplicate angle "${SEED_ANGLE_LABELS[angle] || angle}" selected.`,
        };
      }
      seenAngles.add(angle);
      nonEmptyCount += 1;
    }
  }

  if (nonEmptyCount > 0 && nonEmptyCount < entries.length) {
    return {
      ok: false,
      error: "Assign an angle to every photo or leave all set to Auto.",
    };
  }
  return { ok: true };
}

export function orderedReferencePanels(
  panels: Record<string, string> | null | undefined
): OrderedPanel[] {
  if (!panels) return [];
  const entries = Object.entries(panels).filter(([, p]) => Boolean(p));
  const rank = new Map<string, number>(SEED_ANGLE_OPTIONS.map((k, idx) => [k, idx]));
  entries.sort(([a], [b]) => {
    const ra = rank.get(a);
    const rb = rank.get(b);
    if (ra !== undefined && rb !== undefined) return ra - rb;
    if (ra !== undefined) return -1;
    if (rb !== undefined) return 1;
    return a.localeCompare(b);
  });
  return entries.map(([angle, path]) => ({
    angle,
    label: SEED_ANGLE_LABELS[angle] || angle,
    path,
  }));
}

export function orderedPlatePanels(
  panels: Record<string, string> | null | undefined
): OrderedPanel[] {
  if (!panels) return [];
  const entries = Object.entries(panels).filter(([, p]) => Boolean(p));
  const rank = new Map<string, number>(PLATE_ANGLE_ORDER.map((k, idx) => [k, idx]));
  entries.sort(([a], [b]) => {
    const ra = rank.get(a);
    const rb = rank.get(b);
    if (ra !== undefined && rb !== undefined) return ra - rb;
    if (ra !== undefined) return -1;
    if (rb !== undefined) return 1;
    return a.localeCompare(b);
  });
  return entries.map(([angle, path]) => ({
    angle,
    label: PLATE_ANGLE_LABELS[angle] || angle,
    path,
  }));
}

export function plateSlug(name: string): string {
  const replaced = name
    .normalize("NFC")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\p{M}]+/gu, "_");
  let start = 0;
  let end = replaced.length;
  while (start < end && replaced.charCodeAt(start) === 95 /* "_" */) {
    start += 1;
  }
  while (end > start && replaced.charCodeAt(end - 1) === 95 /* "_" */) {
    end -= 1;
  }
  return replaced.slice(start, end) || "set";
}

export function classifyPlateCandidate(
  platePath: string,
  settings: ReadonlyArray<{ name: string }>
): PlateCandidateClassification {
  const filename = (platePath.split("/").pop() || "").normalize("NFC").toLowerCase();
  const sortedSettings = [...settings].sort(
    (a, b) => plateSlug(b.name).length - plateSlug(a.name).length
  );
  for (const s of sortedSettings) {
    const slug = plateSlug(s.name);
    if (filename.startsWith(`${slug}_turnaround_candidate_`)) {
      return { setName: s.name, kind: "turnaround_candidate", lockableSingle: false };
    }
    if (filename === `${slug}_sheet.png`) {
      return { setName: s.name, kind: "turnaround_sheet", lockableSingle: false };
    }
    if (filename.startsWith(`${slug}_candidate_`)) {
      return { setName: s.name, kind: "single_candidate", lockableSingle: true };
    }
    if (filename === `${slug}.png`) {
      return { setName: s.name, kind: "single_locked", lockableSingle: true };
    }
  }
  return {
    setName: settings[0]?.name || "Stage",
    kind: "other",
    lockableSingle: !filename.includes("_sheet.") && !filename.includes("_turnaround_candidate_"),
  };
}

export function isInternalSeedArtifact(path: string): boolean {
  const filename = (path.split("/").pop() || "").toLowerCase();
  return filename.endsWith("_seed_input.png");
}

export function validateSketchFile(
  file: { name: string; type?: string; size?: number },
  maxBytes = 25 * 1024 * 1024
): ContinuityValidationResult {
  if (!isSupportedImageFile(file)) {
    return {
      ok: false,
      error: "Rough sketch must be a PNG, JPEG, or WebP image.",
    };
  }
  if (typeof file.size === "number" && file.size <= 0) {
    return { ok: false, error: "Rough sketch file is empty." };
  }
  if (typeof file.size === "number" && file.size > maxBytes) {
    const mb = Math.round(maxBytes / (1024 * 1024));
    return { ok: false, error: `Rough sketch file exceeds ${mb} MB limit.` };
  }
  return { ok: true };
}
