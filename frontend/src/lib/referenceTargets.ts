// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Work out which character outfit a reference-sheet candidate file belongs to.
 *
 * mvdirector names candidates ``<prefix>_candidate_NN.png`` (plus ``_seed_`` / ``_video_``
 * variants) and locked sheets ``<prefix>_sheet.png``, where ``<prefix>`` is the outfit key
 * (``heavy_wool_dress``), or ``<characterId>_<key>`` when the project has several characters.
 * The first outfit is the character's base look; with no outfits the key is ``base``.
 * Mirrors ``mvdirector.generation.reference.target_state`` and the backend's
 * ``_infer_reference_target``.
 */

export const BASE_REFERENCE_KEY = "base";

export interface RefCharacter {
  /** Key in ``manifest.characters``; ``null`` for the legacy single ``manifest.character``. */
  id: string | null;
  wardrobeIds: string[];
}

export type CandidateKind = "sheet" | "candidate" | "seed" | "video";

export interface CandidateTarget {
  characterId: string | null;
  /** Outfit key the sheet is stored under (first outfit = base look). */
  stateKey: string;
  kind: CandidateKind;
  /** 1-based candidate number from the filename, or null for a locked ``_sheet``. */
  number: number | null;
}

const SEED_OR_VIDEO_RE = /^(.+)_(seed|video)_candidate_(\d+)\.[a-z0-9]+$/i;
const CANDIDATE_RE = /^(.+)_candidate_(\d+)\.[a-z0-9]+$/i;
const SHEET_RE = /^(.+)_sheet\.[a-z0-9]+$/i;

/** The key a character's sheet for ``stateId`` is stored under (empty means base look). */
export function referenceKeyFor(wardrobeIds: string[], stateId?: string | null): string {
  if (stateId) return stateId;
  return wardrobeIds[0] ?? BASE_REFERENCE_KEY;
}

/** True when ``key`` is the character's base look (its first outfit, or ``base``). */
export function isBaseKey(wardrobeIds: string[], key: string): boolean {
  return key === referenceKeyFor(wardrobeIds, null);
}

function parseFilename(
  path: string
): { prefix: string; kind: CandidateKind; number: number | null } | null {
  const name = path.split("/").pop() || "";
  let m = SEED_OR_VIDEO_RE.exec(name);
  if (m) {
    return { prefix: m[1], kind: m[2].toLowerCase() as CandidateKind, number: Number(m[3]) };
  }
  m = CANDIDATE_RE.exec(name);
  if (m) return { prefix: m[1], kind: "candidate", number: Number(m[2]) };
  m = SHEET_RE.exec(name);
  if (m) return { prefix: m[1], kind: "sheet", number: null };
  return null;
}

/**
 * Resolve a candidate path to its character and outfit, or ``null`` when the name does not
 * match any known outfit (for example a file added by hand).
 */
export function candidateTarget(path: string, characters: RefCharacter[]): CandidateTarget | null {
  const parsed = parseFilename(path);
  if (!parsed) return null;
  const { prefix, kind, number } = parsed;
  // Prefixed "<character>_<key>" names win, as on the backend.
  for (const ch of characters) {
    if (!ch.id) continue;
    for (const key of [...ch.wardrobeIds, BASE_REFERENCE_KEY]) {
      if (prefix === `${ch.id}_${key}`) {
        const stateKey = referenceKeyFor(ch.wardrobeIds, key === BASE_REFERENCE_KEY ? null : key);
        return { characterId: ch.id, stateKey, kind, number };
      }
    }
  }
  // Bare "<key>" names are only unambiguous with a single character.
  if (characters.length === 1) {
    const ch = characters[0];
    const keys = ch.wardrobeIds.length > 0 ? ch.wardrobeIds : [BASE_REFERENCE_KEY];
    if (keys.includes(prefix)) {
      return { characterId: ch.id, stateKey: prefix, kind, number };
    }
  }
  return null;
}
