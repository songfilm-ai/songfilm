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

const EXCLUSION_CONJUNCTION_RE = /\s+(?:and|or|&)\s+/i;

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
      .filter((key) => key.split(EXCLUSION_CONJUNCTION_RE).length === 1)
  );
  if (atomic.size === 0) return normalized;
  return normalized.filter((item) => {
    const parts = item
      .toLowerCase()
      .split(EXCLUSION_CONJUNCTION_RE)
      .map((p) => p.trim())
      .filter(Boolean);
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
