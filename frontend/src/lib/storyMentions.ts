// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for @-mention Story Elements autocomplete and automatic shot bindings.
 * Kept free of imports from ../types so tsconfig.test.json (rootDir: "src/lib") compiles cleanly.
 */

export type StoryElementKind = "character" | "prop" | "setting";

export interface StoryElement {
  kind: StoryElementKind;
  id: string;
  displayName: string;
  subtitle: string;
  searchText: string;
}

export interface MentionMatch {
  start: number;
  end: number;
  query: string;
}

export interface ShotBindingState {
  characters: string[];
  props: string[];
  setting: string;
}

export interface StoryManifestLike {
  character?: {
    name?: string;
    appearance?: string;
    invariants?: string;
  } | null;
  characters?: Record<
    string,
    {
      name?: string;
      appearance?: string;
      invariants?: string;
    }
  > | null;
  visual_bible?: {
    props?: Array<{
      id?: string;
      name?: string;
      description?: string;
    }> | null;
    settings?: Array<{
      name?: string;
      description?: string;
    }> | null;
  } | null;
}

const SAFE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]*$/;
const BOUNDARY_BEFORE_AT_RE = /[\s([{"',/]/;
const MENTION_STOP_CHARS_RE = /[\n\r.!?,;:]/;
const TRAILING_PUNCT_OR_SPACE_RE = /^[\s.,!?;:)\]}"']/;
const MAX_MENTION_QUERY_LEN = 40;

function slugifySafeId(raw: string): string {
  const replaced = raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_");
  let start = 0;
  let end = replaced.length;
  while (start < end) {
    const ch = replaced.charCodeAt(start);
    if (ch === 95 /* "_" */ || ch === 45 /* "-" */) {
      start += 1;
    } else {
      break;
    }
  }
  while (end > start) {
    const ch = replaced.charCodeAt(end - 1);
    if (ch === 95 /* "_" */ || ch === 45 /* "-" */) {
      end -= 1;
    } else {
      break;
    }
  }
  return replaced.slice(start, end) || "lead";
}

export function extractStoryElements(
  manifest: StoryManifestLike | null | undefined
): StoryElement[] {
  if (!manifest) return [];
  const elements: StoryElement[] = [];
  const seen = new Set<string>();

  const pushElement = (el: Omit<StoryElement, "searchText">) => {
    const key = `${el.kind}:${el.id.toLowerCase()}`;
    if (seen.has(key)) return;
    seen.add(key);
    elements.push({
      ...el,
      searchText: `${el.displayName} ${el.id} ${el.subtitle}`.toLowerCase(),
    });
  };

  const charMap = manifest.characters ?? {};
  const charEntries = Object.entries(charMap);
  if (charEntries.length > 0) {
    for (const [charId, char] of charEntries) {
      if (!SAFE_ID_RE.test(charId)) continue;
      const displayName = (char?.name || charId).trim();
      const subtitle = (char?.appearance || char?.invariants || "Character").trim();
      pushElement({
        kind: "character",
        id: charId,
        displayName,
        subtitle,
      });
    }
  } else if (manifest.character && (manifest.character.name || "").trim()) {
    const displayName = manifest.character.name!.trim();
    const fallbackId = slugifySafeId(displayName);
    const subtitle = (
      manifest.character.appearance ||
      manifest.character.invariants ||
      "Lead character"
    ).trim();
    pushElement({
      kind: "character",
      id: fallbackId,
      displayName,
      subtitle,
    });
  }

  for (const prop of manifest.visual_bible?.props ?? []) {
    const rawId = (prop.id || prop.name || "").trim();
    const displayName = (prop.name || prop.id || "").trim();
    if (!rawId || !displayName) continue;
    pushElement({
      kind: "prop",
      id: rawId,
      displayName,
      subtitle: (prop.description || "Hero prop").trim(),
    });
  }

  for (const setting of manifest.visual_bible?.settings ?? []) {
    const name = (setting.name || "").trim();
    if (!name) continue;
    pushElement({
      kind: "setting",
      id: name,
      displayName: name,
      subtitle: (setting.description || "Set location").trim(),
    });
  }

  return elements;
}

export function findActiveMention(text: string, cursorPos: number): MentionMatch | null {
  const pos = Math.max(0, Math.min(cursorPos, text.length));
  for (let idx = pos - 1; idx >= 0; idx -= 1) {
    const ch = text[idx];
    if (ch === "@") {
      if (idx > 0 && !BOUNDARY_BEFORE_AT_RE.test(text[idx - 1])) {
        return null;
      }
      const query = text.slice(idx + 1, pos);
      if (query.length > MAX_MENTION_QUERY_LEN || MENTION_STOP_CHARS_RE.test(query)) {
        return null;
      }
      return { start: idx, end: pos, query };
    }
    if (MENTION_STOP_CHARS_RE.test(ch) || pos - idx > MAX_MENTION_QUERY_LEN) {
      return null;
    }
  }
  return null;
}

export function filterStoryElements(
  elements: readonly StoryElement[],
  query: string,
  limit = 10
): StoryElement[] {
  const q = query.trim().toLowerCase();
  if (!q) return elements.slice(0, limit);

  const scored: Array<{ el: StoryElement; score: number; index: number }> = [];
  for (let i = 0; i < elements.length; i += 1) {
    const el = elements[i];
    const nameLower = el.displayName.toLowerCase();
    const idLower = el.id.toLowerCase();
    const subLower = el.subtitle.toLowerCase();

    let score = -1;
    if (nameLower.startsWith(q) || idLower.startsWith(q)) {
      score = 0;
    } else if (
      nameLower.split(/[\s_-]+/).some((word) => word.startsWith(q)) ||
      idLower.split(/[\s_-]+/).some((word) => word.startsWith(q))
    ) {
      score = 1;
    } else if (nameLower.includes(q) || idLower.includes(q)) {
      score = 2;
    } else if (subLower.includes(q)) {
      score = 3;
    }

    if (score >= 0) {
      scored.push({ el, score, index: i });
    }
  }

  scored.sort((a, b) => a.score - b.score || a.index - b.index);
  return scored.slice(0, limit).map((item) => item.el);
}

export const RECOMMENDED_MAX_FRAME_MEMBERS = 5;
export const MAX_FRAME_MEMBERS = 7;

export function mergeShotBindings(
  current: ShotBindingState,
  element: Pick<StoryElement, "kind" | "id">
): ShotBindingState {
  const nextCharacters = [...current.characters];
  const nextProps = [...current.props];
  let nextSetting = current.setting;

  if (element.kind === "character" && SAFE_ID_RE.test(element.id)) {
    const exists = nextCharacters.some(
      (existing) => existing.toLowerCase() === element.id.toLowerCase()
    );
    if (!exists && nextCharacters.length < MAX_FRAME_MEMBERS) {
      nextCharacters.push(element.id);
    }
  } else if (element.kind === "prop" && element.id.trim()) {
    const exists = nextProps.some(
      (existing) => existing.toLowerCase() === element.id.toLowerCase()
    );
    if (!exists) {
      nextProps.push(element.id);
    }
  } else if (element.kind === "setting" && element.id.trim()) {
    nextSetting = element.id;
  }

  return {
    characters: nextCharacters,
    props: nextProps,
    setting: nextSetting,
  };
}

export function applyStoryMentionSelection(
  text: string,
  mention: MentionMatch,
  element: StoryElement,
  currentBindings: ShotBindingState
): {
  nextText: string;
  nextCursorPos: number;
  nextBindings: ShotBindingState;
} {
  const before = text.slice(0, mention.start);
  const after = text.slice(mention.end);
  const needsSpace = after.length === 0 || !TRAILING_PUNCT_OR_SPACE_RE.test(after);
  const inserted = element.displayName + (needsSpace ? " " : "");
  const nextText = before + inserted + after;
  const nextCursorPos = before.length + inserted.length;
  const nextBindings = mergeShotBindings(currentBindings, element);
  return {
    nextText,
    nextCursorPos,
    nextBindings,
  };
}
