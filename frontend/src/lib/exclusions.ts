// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for normalizing and editing Global Exclusions ("Never Show").
 */

function stripTrailingExclusionPunct(value: string): string {
  let end = value.length;
  while (end > 0) {
    const ch = value.charCodeAt(end - 1);
    if (ch === 46 /* "." */ || ch === 59 /* ";" */ || ch === 44 /* "," */) {
      end -= 1;
    } else {
      break;
    }
  }
  return end === value.length ? value : value.slice(0, end);
}

function normalizeExclusionItem(raw: string): string {
  const collapsed = raw.trim().replace(/\s+/g, " ");
  return stripTrailingExclusionPunct(collapsed).trim();
}

const EXCLUSION_CONJUNCTIONS = new Set(["and", "or", "&"]);

/**
 * Split a whitespace-normalized lowercase exclusion phrase on interior conjunctions
 * ("and", "or", "&") in strictly linear time without backtracking regexes.
 */
function splitExclusionParts(normalizedLower: string): string[] {
  const tokens = normalizedLower.split(" ").filter(Boolean);
  const parts: string[] = [];
  let current: string[] = [];
  const lastIdx = tokens.length - 1;
  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i];
    if (
      EXCLUSION_CONJUNCTIONS.has(token) &&
      current.length > 0 &&
      !EXCLUSION_CONJUNCTIONS.has(current[current.length - 1]) &&
      i < lastIdx &&
      !EXCLUSION_CONJUNCTIONS.has(tokens[i + 1])
    ) {
      parts.push(current.join(" "));
      current = [];
    } else {
      current.push(token);
    }
  }
  if (current.length > 0) {
    parts.push(current.join(" "));
  }
  return parts;
}

export function dedupeExclusionsList(items: readonly string[]): string[] {
  const normalized: string[] = [];
  const seen = new Set<string>();
  for (const item of items) {
    const cleaned = normalizeExclusionItem(item);
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      normalized.push(cleaned);
    }
  }
  const atomic = new Set<string>(
    normalized
      .map((item) => item.toLowerCase())
      .filter((key) => splitExclusionParts(key).length === 1)
  );
  if (atomic.size === 0) return normalized;
  return normalized.filter((item) => {
    const parts = splitExclusionParts(item.toLowerCase());
    if (parts.length >= 2 && parts.every((part) => atomic.has(part))) {
      return false;
    }
    return true;
  });
}

export function parseExclusionsInput(raw: string): string[] {
  if (!raw || !raw.trim()) return [];
  return dedupeExclusionsList(raw.split(/[,;\n\r]+/));
}

export function addExclusionItems(existing: readonly string[], raw: string): string[] {
  const incoming = parseExclusionsInput(raw);
  return dedupeExclusionsList([...existing, ...incoming]);
}

export function removeExclusionItem(existing: readonly string[], index: number): string[] {
  if (index < 0 || index >= existing.length) return [...existing];
  return existing.filter((_, idx) => idx !== index);
}
