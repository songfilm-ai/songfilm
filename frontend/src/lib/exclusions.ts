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

export function parseExclusionsInput(raw: string): string[] {
  if (!raw || !raw.trim()) return [];
  const parts = raw.split(/[,;\n\r]+/);
  const result: string[] = [];
  const seen = new Set<string>();
  for (const part of parts) {
    const cleaned = normalizeExclusionItem(part);
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      result.push(cleaned);
    }
  }
  return result;
}

export function addExclusionItems(existing: readonly string[], raw: string): string[] {
  const incoming = parseExclusionsInput(raw);
  const next: string[] = [];
  const seen = new Set<string>();
  for (const item of existing) {
    const cleaned = normalizeExclusionItem(item);
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      next.push(cleaned);
    }
  }
  for (const item of incoming) {
    const key = item.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      next.push(item);
    }
  }
  return next;
}

export function removeExclusionItem(existing: readonly string[], index: number): string[] {
  if (index < 0 || index >= existing.length) return [...existing];
  return existing.filter((_, idx) => idx !== index);
}
