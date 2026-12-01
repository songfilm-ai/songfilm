// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for Hero Prop IDs, candidate sheet classification, and coverage-lint creation.
 * Kept free of `../types` imports so `tsconfig.test.json` compiles it standalone.
 */

export interface PropLike {
  id: string;
  name: string;
  description?: string;
  sections?: string[];
  plate?: string | null;
}

export interface PropCandidateClassification {
  propId: string;
  propName: string;
  lockable: boolean;
}

export function slugifyPropId(raw: string, existingIds?: Iterable<string>): string {
  const replaced = raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_");
  let start = 0;
  let end = replaced.length;
  while (start < end) {
    const code = replaced.charCodeAt(start);
    if ((code >= 97 && code <= 122) || (code >= 48 && code <= 57)) {
      break;
    }
    start += 1;
  }
  while (end > start && replaced.charCodeAt(end - 1) === 95 /* "_" */) {
    end -= 1;
  }
  const normalized = replaced.slice(start, end);
  const base = (normalized || "prop").slice(0, 56);
  if (!existingIds) return base;
  const taken = new Set(Array.from(existingIds, (id) => id.toLowerCase()));
  if (!taken.has(base.toLowerCase())) return base;
  let suffix = 2;
  while (taken.has(`${base}_${suffix}`.toLowerCase())) {
    suffix += 1;
  }
  return `${base}_${suffix}`;
}

export function classifyPropCandidate(
  path: string,
  props: readonly PropLike[]
): PropCandidateClassification {
  const filename = path.split(/[\\/]/).pop() ?? path;
  const stem = filename.replace(/\.[^.]+$/, "");
  const candMatch = /^(.+)_candidate_(\d+)$/i.exec(stem);
  const rawPropId = candMatch ? candMatch[1] : stem;
  const matched = props.find((p) => p.id.toLowerCase() === rawPropId.toLowerCase());
  return {
    propId: matched ? matched.id : rawPropId,
    propName: matched ? matched.name : rawPropId.replace(/[_-]+/g, " "),
    lockable: Boolean(candMatch && matched),
  };
}

function titleCasePropName(raw: string): string {
  return raw
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

export function buildPropFromFinding(
  finding: { noun: string; sections: readonly string[] },
  existingProps: readonly PropLike[]
): { id: string; name: string; description: string; sections: string[] } {
  const cleanName = titleCasePropName(finding.noun) || "Hero Prop";
  const id = slugifyPropId(
    finding.noun || cleanName,
    existingProps.map((p) => p.id)
  );
  const sections = Array.from(
    new Set(finding.sections.map((s) => s.trim()).filter(Boolean))
  );
  return {
    id,
    name: cleanName,
    description: "",
    sections,
  };
}
