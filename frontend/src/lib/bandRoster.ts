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
      { role: "Co-Vocalist / Performer", look: "" },
    ],
  },
  {
    id: "trio",
    label: "Trio (3)",
    members: [
      { role: "Vocalist 1", look: "" },
      { role: "Vocalist 2", look: "" },
      { role: "Vocalist 3", look: "" },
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

function trimChar(value: string, ch: string): string {
  let start = 0;
  let end = value.length;
  while (start < end && value[start] === ch) start += 1;
  while (end > start && value[end - 1] === ch) end -= 1;
  return start === 0 && end === value.length ? value : value.slice(start, end);
}

export function slugifyMemberId(label: string, fallback = "band_member"): string {
  const slug = trimChar(label.toLowerCase().replace(/[^a-z0-9]+/g, "_"), "_");
  if (!slug) return fallback;
  return /^[a-z0-9]/.test(slug) ? slug.slice(0, 48) : `m_${slug.slice(0, 46)}`;
}

export function uniqueMemberId(base: string, existing: ReadonlySet<string>): string {
  const normalized = slugifyMemberId(base, "member");
  const lowerExisting = new Set(Array.from(existing, (id) => id.toLowerCase()));
  if (!lowerExisting.has(normalized.toLowerCase())) return normalized;
  let n = 2;
  while (lowerExisting.has(`${normalized}_${n}`.toLowerCase())) n += 1;
  return `${normalized}_${n}`;
}

/**
 * Derive collision-free character slugs for every entry in a pre-plan band lineup.
 * The first member with a given role keeps its normalized slug (so existing staged assets stay
 * linked when another member is added later), and duplicate roles receive a ``_${idx + 1}``
 * (or unique) suffix so two members sharing a role never overwrite each other's pre-plan slot.
 */
export function deriveBandLineupCharacterSlugs(
  lineup: ReadonlyArray<Pick<BandLineupEntry, "role">>
): string[] {
  const used = new Set<string>();
  return lineup.map((entry, idx) => {
    const base = slugifyMemberId(entry.role || `member_${idx + 1}`, `member_${idx + 1}`);
    let candidate = base;
    if (used.has(candidate.toLowerCase())) {
      candidate = `${base}_${idx + 1}`;
      let suffix = 2;
      while (used.has(candidate.toLowerCase())) {
        candidate = `${base}_${idx + 1}_${suffix}`;
        suffix += 1;
      }
    }
    used.add(candidate.toLowerCase());
    return candidate;
  });
}

export interface PreplanTurnaroundEntryLike {
  character?: string | null;
  state?: string | null;
  mode?: "direct" | "generate";
  sheet?: string | null;
  panels?: Record<string, string>;
}

/**
 * Resolve any staged pre-plan turnaround entry matching a lineup member's disambiguated slug.
 */
export function findPreplanTurnaroundForMember<T extends PreplanTurnaroundEntryLike>(
  preplanTurnarounds: Readonly<Record<string, T>> | null | undefined,
  memberSlug: string
): T | null {
  if (!preplanTurnarounds || !memberSlug) return null;
  const direct = preplanTurnarounds[`${memberSlug}:base`];
  if (direct) return direct;
  const target = memberSlug.toLowerCase();
  for (const entry of Object.values(preplanTurnarounds)) {
    if (!entry) continue;
    const entryChar = (entry.character || "default").toLowerCase();
    if (entryChar === target) {
      return entry;
    }
  }
  return null;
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

function isLineupHeader(trimmed: string): boolean {
  if (!trimmed.endsWith(":")) return false;
  const lower = trimmed.toLowerCase();
  if (!lower.startsWith("band lineup")) return false;
  const middle = trimmed.slice("band lineup".length, -1).trim();
  if (!middle) return true;
  return middle.startsWith("(") && middle.endsWith(")");
}

function parseLineupBullet(trimmed: string): BandLineupEntry | null {
  if (!trimmed.startsWith("-")) return null;
  const rest = trimmed.slice(1);
  if (!rest || !/\s/.test(rest[0])) return null;
  const body = rest.trim();
  if (!body) return null;
  const colonIdx = body.indexOf(":");
  if (colonIdx === -1) {
    return { role: body, look: "" };
  }
  const role = body.slice(0, colonIdx).trim();
  if (!role) return null;
  const look = body.slice(colonIdx + 1).trim();
  return { role, look };
}

export function parseBandLineupFromGuidance(guidance: string): {
  lineup: BandLineupEntry[];
  freeformGuidance: string;
} {
  const lines = (guidance || "").split(/\r?\n/);
  const lineup: BandLineupEntry[] = [];
  const kept: string[] = [];

  let i = 0;
  while (i < lines.length) {
    if (isLineupHeader(lines[i].trim())) {
      i += 1;
      while (i < lines.length) {
        const trimmed = lines[i].trim();
        if (!trimmed) {
          i += 1;
          break;
        }
        const parsed = parseLineupBullet(trimmed);
        if (!parsed) break;
        lineup.push(parsed);
        i += 1;
      }
      continue;
    }
    kept.push(lines[i]);
    i += 1;
  }

  return {
    lineup,
    freeformGuidance: trimChar(kept.join("\n"), "\n"),
  };
}

export function mergeBandLineupIntoGuidance(
  freeformGuidance: string,
  lineup: readonly BandLineupEntry[]
): string {
  const { freeformGuidance: base } = parseBandLineupFromGuidance(freeformGuidance);
  const cleaned = lineup
    .map((entry) => ({
      role: entry.role.replace(/[\r\n]+/g, " ").replace(/:/g, " - ").trim(),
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
        : `${cleaned.length}-member collective; cut between solos, duets, and 3-5 person subgroups; hard ceiling ${MAX_FRAME_MEMBERS} per wide frame`;

  const bulletLines = cleaned.map((entry) =>
    entry.look ? `- ${entry.role}: ${entry.look}` : `- ${entry.role}`
  );
  const block = `Band Lineup (${framingNote}):\n${bulletLines.join("\n")}`;
  return base ? `${base}\n\n${block}` : block;
}
