// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/** Shared band / cast roster helpers for Stage 1 lineup, Stage 2 Visual Bible, and shot binding. */

export const RECOMMENDED_MAX_FRAME_MEMBERS = 5;
export const MAX_FRAME_MEMBERS = 7;
export const MAX_ROSTER_MEMBERS = 16;

export const BAND_ROLE_PRESETS: readonly string[] = [
  "Lead Singer",
  "Backup Singer",
  "Guitarist",
  "Bassist",
  "Drummer",
  "Keyboardist",
  "Soprano",
  "Alto",
  "Tenor",
  "Baritone",
  "Rapper",
  "DJ",
];

export interface BandLineupEntry {
  role: string;
  look: string;
}

export interface EditableWardrobeState {
  id: string;
  description: string;
}

export interface EditableBandMember {
  id: string;
  name: string;
  appearance: string;
  invariants: string;
  wardrobe: EditableWardrobeState[];
  is_primary: boolean;
}

export interface CharacterEntryPayload {
  id: string;
  name: string;
  appearance: string;
  invariants: string;
  wardrobe?: EditableWardrobeState[];
  is_primary: boolean;
}

export interface BandLineupPreset {
  id: string;
  label: string;
  members: readonly BandLineupEntry[];
}

export const BAND_LINEUP_PRESETS: readonly BandLineupPreset[] = [
  {
    id: "solo",
    label: "Solo (1)",
    members: [{ role: "Lead Singer", look: "" }],
  },
  {
    id: "duo",
    label: "Duo (2)",
    members: [
      { role: "Lead Singer", look: "" },
      { role: "Co-Vocalist / Guitarist", look: "" },
    ],
  },
  {
    id: "trio",
    label: "Trio (3)",
    members: [
      { role: "Lead Singer", look: "" },
      { role: "Guitarist", look: "" },
      { role: "Drummer", look: "" },
    ],
  },
  {
    id: "four_piece",
    label: "4-Piece Band",
    members: [
      { role: "Lead Singer", look: "" },
      { role: "Guitarist", look: "" },
      { role: "Bassist", look: "" },
      { role: "Drummer", look: "" },
    ],
  },
  {
    id: "five_piece",
    label: "5-Piece Band (Rec.)",
    members: [
      { role: "Lead Singer", look: "" },
      { role: "Guitarist", look: "" },
      { role: "Bassist", look: "" },
      { role: "Drummer", look: "" },
      { role: "Keyboardist", look: "" },
    ],
  },
];

interface CharacterLike {
  name?: string;
  appearance?: string;
  invariants?: string;
  wardrobe?: Array<{ id: string; description: string }>;
}

interface ManifestLike {
  character?: CharacterLike | null;
  characters?: Record<string, CharacterLike> | null;
}

export function slugifyMemberId(label: string, fallback = "band_member"): string {
  const slug = label
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!slug) return fallback;
  return /^[a-z0-9]/.test(slug) ? slug.slice(0, 48) : `m_${slug.slice(0, 46)}`;
}

export function uniqueMemberId(base: string, existing: ReadonlySet<string>): string {
  const normalized = slugifyMemberId(base, "member");
  if (!existing.has(normalized)) return normalized;
  let n = 2;
  while (existing.has(`${normalized}_${n}`)) n += 1;
  return `${normalized}_${n}`;
}

export function extractManifestRoster(manifest: ManifestLike | null | undefined): EditableBandMember[] {
  if (!manifest) return [];
  const entries = Object.entries(manifest.characters ?? {});
  if (entries.length > 0) {
    return entries.map(([cid, char], idx) => ({
      id: cid,
      name: char?.name || cid.replace(/_/g, " "),
      appearance: char?.appearance || "",
      invariants: char?.invariants || "",
      wardrobe: (char?.wardrobe ?? []).map((w) => ({ id: w.id, description: w.description })),
      is_primary: idx === 0,
    }));
  }
  const primary = manifest.character;
  if (!primary) return [];
  const primaryId = slugifyMemberId(primary.name || "lead_singer", "lead_singer");
  return [
    {
      id: primaryId,
      name: primary.name || "",
      appearance: primary.appearance || "",
      invariants: primary.invariants || "",
      wardrobe: (primary.wardrobe ?? []).map((w) => ({ id: w.id, description: w.description })),
      is_primary: true,
    },
  ];
}

export function toggleShotCharacter(
  current: readonly string[],
  charId: string,
  maxMembers: number = MAX_FRAME_MEMBERS
): string[] {
  const cleanId = charId.trim();
  if (!cleanId) return [...current];
  if (current.includes(cleanId)) {
    return current.filter((c) => c !== cleanId);
  }
  if (current.length >= maxMembers) {
    return [...current];
  }
  return [...current, cleanId];
}

const LINEUP_HEADER_RE = /^Band Lineup\s*(?:\([^)]*\))?:\s*$/i;
const LINEUP_BULLET_RE = /^-\s+([^:]+?)(?:\s*:\s*(.*))?$/;

export function parseBandLineupFromGuidance(guidance: string): {
  lineup: BandLineupEntry[];
  freeformGuidance: string;
} {
  const lines = (guidance || "").split(/\r?\n/);
  const lineup: BandLineupEntry[] = [];
  const kept: string[] = [];

  let i = 0;
  while (i < lines.length) {
    if (LINEUP_HEADER_RE.test(lines[i].trim())) {
      i += 1;
      while (i < lines.length) {
        const trimmed = lines[i].trim();
        if (!trimmed) {
          i += 1;
          break;
        }
        const match = LINEUP_BULLET_RE.exec(trimmed);
        if (!match) break;
        const role = match[1].trim();
        const look = (match[2] ?? "").trim();
        if (role) {
          lineup.push({ role, look });
        }
        i += 1;
      }
      continue;
    }
    kept.push(lines[i]);
    i += 1;
  }

  return {
    lineup,
    freeformGuidance: kept.join("\n").replace(/^\n+|\n+$/g, ""),
  };
}

export function mergeBandLineupIntoGuidance(
  freeformGuidance: string,
  lineup: readonly BandLineupEntry[]
): string {
  const { freeformGuidance: base } = parseBandLineupFromGuidance(freeformGuidance);
  const cleaned = lineup
    .map((entry) => ({
      role: entry.role.replace(/[\r\n]+/g, " ").trim(),
      look: entry.look.replace(/[\r\n]+/g, " ").trim(),
    }))
    .filter((entry) => entry.role.length > 0)
    .slice(0, MAX_ROSTER_MEMBERS);

  if (cleaned.length <= 1 && cleaned.every((e) => !e.look)) {
    return base;
  }

  const framingNote =
    cleaned.length <= RECOMMENDED_MAX_FRAME_MEMBERS
      ? `${cleaned.length} members; up to ${RECOMMENDED_MAX_FRAME_MEMBERS} per frame`
      : cleaned.length <= MAX_FRAME_MEMBERS
        ? `${cleaned.length} members; use wide framing for 6-7 together, or cut in 3-5 person subgroups`
        : `${cleaned.length}-member collective; cut between solos, duets, and 3-5 person subgroups (hard ceiling ${MAX_FRAME_MEMBERS} per wide frame)`;

  const bulletLines = cleaned.map((entry) =>
    entry.look ? `- ${entry.role}: ${entry.look}` : `- ${entry.role}`
  );
  const block = `Band Lineup (${framingNote}):\n${bulletLines.join("\n")}`;
  return base ? `${base}\n\n${block}` : block;
}
