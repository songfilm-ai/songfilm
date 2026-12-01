// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for normalizing and deduplicating Visual Bible rules saved from
 * AI Co-Director suggestions.
 */

const MAX_BIBLE_RULE_CHARS = 200;
const MAX_BIBLE_RULES = 50;

export function normalizeBibleRule(raw: string): string {
  const withoutControls = Array.from(
    raw.replace(/[\r\n\t\u0085\u2028\u2029]/g, " ")
  )
    .filter((ch) => {
      const code = ch.charCodeAt(0);
      if (code < 32 || (code >= 0x7f && code <= 0x9f)) return false;
      if ((code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069)) {
        return false;
      }
      return true;
    })
    .join("");
  const collapsed = withoutControls.trim().replace(/\s+/g, " ");
  if (!collapsed) return "";
  return collapsed.length > MAX_BIBLE_RULE_CHARS
    ? collapsed.slice(0, MAX_BIBLE_RULE_CHARS).trimEnd()
    : collapsed;
}

function ruleKey(rule: string): string {
  return normalizeBibleRule(rule).replace(/\.+$/, "").toLowerCase();
}

export function hasVisualBibleRule(existing: readonly string[], candidate: string): boolean {
  const target = ruleKey(candidate);
  if (!target) return false;
  return existing.some((item) => ruleKey(item) === target);
}

export function appendVisualBibleRule(
  existing: readonly string[],
  candidate: string
): { rules: string[]; added: boolean } {
  const cleanedCandidate = normalizeBibleRule(candidate);
  const next: string[] = [];
  const seen = new Set<string>();

  for (const item of existing) {
    const cleaned = normalizeBibleRule(item);
    if (!cleaned) continue;
    const key = ruleKey(cleaned);
    if (!seen.has(key)) {
      seen.add(key);
      next.push(cleaned);
    }
  }

  if (!cleanedCandidate) {
    return { rules: next, added: false };
  }

  const candidateKey = ruleKey(cleanedCandidate);
  if (seen.has(candidateKey) || next.length >= MAX_BIBLE_RULES) {
    return { rules: next, added: false };
  }

  next.push(cleanedCandidate);
  return { rules: next, added: true };
}
