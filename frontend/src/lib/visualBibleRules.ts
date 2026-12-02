// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for normalizing and deduplicating Visual Bible rules saved from
 * AI Co-Director suggestions.
 */

const MAX_BIBLE_RULE_CHARS = 200;
const MAX_BIBLE_RULES = 50;

export type AppendVisualBibleRuleReason = "added" | "duplicate" | "limit_reached" | "invalid";

export interface AppendVisualBibleRuleResult {
  rules: string[];
  added: boolean;
  reason: AppendVisualBibleRuleReason;
}

function cleanBibleRuleText(raw: string): string {
  const withoutControls = Array.from(
    raw.replace(/[\r\n\t\u0085\u2028\u2029]/g, " ")
  )
    .filter((ch) => {
      const code = ch.codePointAt(0) ?? 0;
      if (code < 32 || (code >= 0x7f && code <= 0x9f)) return false;
      if ((code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069)) {
        return false;
      }
      return true;
    })
    .join("");
  return withoutControls.trim().replace(/\s+/g, " ");
}

export function normalizeBibleRule(raw: string): string {
  const collapsed = cleanBibleRuleText(raw);
  if (!collapsed) return "";
  const codePoints = Array.from(collapsed);
  return codePoints.length > MAX_BIBLE_RULE_CHARS
    ? codePoints.slice(0, MAX_BIBLE_RULE_CHARS).join("").trimEnd()
    : collapsed;
}

function stripTrailingDots(text: string): string {
  let end = text.length;
  while (end > 0 && text.charCodeAt(end - 1) === 46) {
    end -= 1;
  }
  return end === text.length ? text : text.slice(0, end);
}

function ruleKey(rule: string): string {
  return stripTrailingDots(cleanBibleRuleText(rule)).toLowerCase();
}

export function hasVisualBibleRule(existing: readonly string[], candidate: string): boolean {
  const target = ruleKey(normalizeBibleRule(candidate));
  if (!target) return false;
  return existing.some((item) => ruleKey(item) === target);
}

export function appendVisualBibleRule(
  existing: readonly string[],
  candidate: string
): AppendVisualBibleRuleResult {
  const cleanedCandidate = normalizeBibleRule(candidate);
  const next: string[] = [];
  const seen = new Set<string>();

  for (const item of existing) {
    const cleaned = cleanBibleRuleText(item);
    if (!cleaned) continue;
    const key = ruleKey(item);
    if (!seen.has(key)) {
      seen.add(key);
      next.push(item);
    }
  }

  if (!cleanedCandidate) {
    return { rules: next, added: false, reason: "invalid" };
  }

  const candidateKey = ruleKey(cleanedCandidate);
  if (seen.has(candidateKey)) {
    return { rules: next, added: false, reason: "duplicate" };
  }
  if (next.length >= MAX_BIBLE_RULES) {
    return { rules: next, added: false, reason: "limit_reached" };
  }

  next.push(cleanedCandidate);
  return { rules: next, added: true, reason: "added" };
}
