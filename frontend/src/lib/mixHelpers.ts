// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure, framework-free helpers for the WeaveShift Audio Mix Studio UI:
 * filename-based profile suggestion, verdict tone classification, candidate score
 * explanations, history grouping, and audio timestamp formatting.
 */

export interface ProfileSuggestion {
  profileName: string;
  reason: string;
}

export type VerdictTone = "good" | "caution" | "neutral";

export interface ComponentScoreMap {
  vocal_collision_risk: number;
  beat_alignment: number;
  energy: number;
  placement: number;
  loudness: number;
  compatibility: number;
}

export interface ExplainableCandidate {
  rank: number;
  recommendation: "recommended" | "alternate";
  component_scores: ComponentScoreMap;
}

export interface MixHistoryRow {
  id: string;
  kind:
    | "plan_two_track"
    | "execute_two_track"
    | "preview_two_track"
    | "plan_setlist"
    | "execute_setlist"
    | "preview_setlist";
  status: "queued" | "analyzing" | "scoring" | "rendering" | "done" | "failed";
  profile_name: string | null;
  plan_job_id: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export type MixAttemptStage = "processing" | "reviewing" | "done" | "failed";

export interface MixAttempt<T extends MixHistoryRow = MixHistoryRow> {
  entry: T;
  mixMode: "junction" | "setlist";
  stage: MixAttemptStage;
  profileName: string | null;
  trackCount: number | null;
  createdAt: string;
}

const PROFILE_KEYWORDS: Record<string, string[]> = {
  edm: ["edm", "house", "techno", "dance", "club", "dubstep", "trap", "electro", "rave"],
  smooth: ["smooth", "mellow", "blend", "flow", "seamless"],
  vocal_trance: ["trance", "vocal"],
  lounge: ["lounge", "chill", "ambient", "downtempo", "lofi", "lo-fi", "relax"],
  jazz: ["jazz", "swing", "blues", "bossa"],
  heart: ["love", "heart", "romantic", "wedding", "ballad"],
  cinematic: ["cinematic", "score", "trailer", "epic", "orchestral", "film", "soundtrack"],
};

function normalizeFilename(filename: string): string {
  return filename
    .replace(/\.(wav|wave|mp3)$/i, "")
    .toLowerCase()
    .replace(/[_\-.]+/g, " ");
}

export function suggestProfile(filenames: readonly string[]): ProfileSuggestion | null {
  const text = filenames.map(normalizeFilename).join(" ");
  const scores: Array<{ profileName: string; hits: string[] }> = [];

  for (const [profileName, keywords] of Object.entries(PROFILE_KEYWORDS)) {
    const hits = keywords.filter((kw) => text.includes(kw));
    if (hits.length > 0) {
      scores.push({ profileName, hits });
    }
  }

  if (scores.length === 0) return null;
  scores.sort((a, b) => b.hits.length - a.hits.length);

  const [top, runnerUp] = scores;
  if (runnerUp && runnerUp.hits.length === top.hits.length) return null;

  return {
    profileName: top.profileName,
    reason: `filename mentions "${top.hits[0]}"`,
  };
}

export function verdictTone(verdict: string): VerdictTone {
  if (verdict.startsWith("Audition carefully")) return "caution";
  if (verdict.startsWith("Natural track boundary")) return "neutral";
  return "good";
}

export const SCORE_LABELS: Record<keyof ComponentScoreMap, string> = {
  vocal_collision_risk: "Vocal safety",
  beat_alignment: "Beat alignment",
  energy: "Energy match",
  placement: "Placement",
  loudness: "Loudness match",
  compatibility: "Tempo/key fit",
};

export const SCORE_EXPLANATIONS: Record<keyof ComponentScoreMap, string> = {
  vocal_collision_risk:
    "How cleanly the outgoing and incoming tracks avoid clashing vocal lines during the overlap.",
  beat_alignment: "How closely the beats and transients of both tracks lock together at the handoff.",
  energy: "How smoothly Track B's energy level follows where Track A leaves off.",
  placement: "How natural the cut point feels inside Track A without chopping a phrase.",
  loudness: "How closely perceived loudness matches across the transition.",
  compatibility: "How compatible the tracks' tempo (BPM) and musical key (Camelot) are.",
};

export const INVERTED_SCORE_KEYS = new Set<keyof ComponentScoreMap>(["vocal_collision_risk"]);

const STRONG_THRESHOLD = 0.9;
const WEAK_THRESHOLD = 0.65;

function joinList(items: string[]): string {
  if (items.length <= 1) return items.join("");
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")}, and ${items[items.length - 1]}`;
}

export function explainCandidate(candidate: ExplainableCandidate): string {
  const scores = (
    Object.entries(candidate.component_scores) as Array<[keyof ComponentScoreMap, number]>
  ).map(([key, raw]) => ({
    label: SCORE_LABELS[key],
    value: INVERTED_SCORE_KEYS.has(key) ? 1 - raw : raw,
  }));

  const strengths = scores
    .filter((s) => s.value >= STRONG_THRESHOLD)
    .map((s) => s.label.toLowerCase());
  const weaknesses = scores
    .filter((s) => s.value < WEAK_THRESHOLD)
    .map((s) => s.label.toLowerCase());

  if (candidate.recommendation === "recommended") {
    if (weaknesses.length === 0) {
      return "Picked as the top match: strong scores across every category with no weak points.";
    }
    const strengthText = strengths.length > 0 ? joinList(strengths) : "its overall balance";
    const verb = weaknesses.length > 1 ? "are" : "is";
    return `Picked as the top match for ${strengthText}. Tradeoff: ${joinList(weaknesses)} ${verb} lower than ideal, but outweighed by the rest.`;
  }

  if (weaknesses.length > 0) {
    const verb = weaknesses.length > 1 ? "are" : "is";
    return `Ranked #${candidate.rank} mainly because ${joinList(weaknesses)} ${verb} weaker here than on the recommended pick.`;
  }
  return `Ranked #${candidate.rank}: a solid alternative, edged out by the recommended pick on overall balance.`;
}

const PLAN_KINDS = new Set(["plan_two_track", "plan_setlist"]);
const NON_TERMINAL = new Set(["queued", "analyzing", "scoring", "rendering"]);

function mixModeOf(kind: MixHistoryRow["kind"]): "junction" | "setlist" {
  return kind === "plan_setlist" || kind === "execute_setlist" ? "setlist" : "junction";
}

function trackCountOf(entry: MixHistoryRow, mixMode: "junction" | "setlist"): number | null {
  if (mixMode === "junction") return 2;
  const tracks = entry.result?.tracks;
  return Array.isArray(tracks) ? tracks.length : null;
}

export function buildMixAttempts<T extends MixHistoryRow>(entries: readonly T[]): Array<MixAttempt<T>> {
  const byId = new Map(entries.map((e) => [e.id, e]));
  const planIdsWithExecute = new Set(
    entries.filter((e) => e.plan_job_id !== null).map((e) => e.plan_job_id as string)
  );

  const attempts: Array<MixAttempt<T>> = [];
  for (const entry of entries) {
    const isPlan = PLAN_KINDS.has(entry.kind);
    if (isPlan && planIdsWithExecute.has(entry.id)) continue;

    const mixMode = mixModeOf(entry.kind);
    let stage: MixAttemptStage;
    if (entry.status === "failed") stage = "failed";
    else if (NON_TERMINAL.has(entry.status)) stage = "processing";
    else if (isPlan) stage = "reviewing";
    else stage = "done";

    let trackCount = trackCountOf(entry, mixMode);
    if (trackCount === null && entry.plan_job_id) {
      const planEntry = byId.get(entry.plan_job_id);
      if (planEntry) trackCount = trackCountOf(planEntry, mixMode);
    }

    attempts.push({
      entry,
      mixMode,
      stage,
      profileName: entry.profile_name,
      trackCount,
      createdAt: entry.created_at,
    });
  }

  return attempts.sort((a, b) => (a.createdAt < b.createdAt ? 1 : -1));
}

export function formatAudioDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return "0:00";
  }
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) {
    return `${hours}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function formatCueTime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return "—";
  }
  return formatAudioDuration(seconds);
}
