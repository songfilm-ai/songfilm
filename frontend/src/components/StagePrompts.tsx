// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  FileText,
  CheckCircle2,
  ArrowRight,
  RefreshCw,
  Eye,
  Save,
  Sparkles,
  Bot,
  Disc3,
  Users,
  AlertTriangle,
  Plus,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api";
import { PLATE_ANGLE_LABELS, PLATE_ANGLE_ORDER } from "../lib/continuityAssets";
import { mergeById, mergeField } from "../lib/mergeDraft";
import { extractStoryElements } from "../lib/storyMentions";
import {
  getEffectiveFraming,
  getEffectiveMotionAction,
  getEffectiveStillScene,
  getPrimaryCharacter,
  type ComposedShotPrompts,
  type ContinuityMode,
  type Framing,
  type Manifest,
  type MixChapter,
  type PlateAngle,
  type ProjectDetail,
  type SetDesign,
  type Shot,
  type ShotType,
  type SongInterpretation,
  type WardrobeState,
  type WorldFact,
} from "../types";
import { ExclusionsInput } from "./ExclusionsInput";
import { MentionTextarea } from "./MentionTextarea";

interface StagePromptsProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail, advanceToStills?: boolean) => void;
  onAskCoDirector?: (shotId: string) => void;
}

/** Everything on this page the user can edit, as seeded from the server manifest. */
interface PromptDraft {
  interpretation: SongInterpretation | null;
  concept: string;
  style: string;
  palette: string;
  lighting: string;
  negativePrompt: string;
  exclusions: string[];
  charName: string;
  charAppearance: string;
  charInvariants: string;
  wardrobe: WardrobeState[];
  settings: SetDesign[];
  chapters: MixChapter[];
  worldFacts: WorldFact[];
  shots: Shot[];
}

const EDITABLE_SHOT_FIELDS: ReadonlyArray<keyof Shot> = [
  "type",
  "framing",
  "setting",
  "wardrobe",
  "characters",
  "props",
  "continuity",
  "plate_angle",
  "camera_path_zoom",
  "still_prompt",
  "motion_prompt",
];

const EDITABLE_CHAPTER_FIELDS: ReadonlyArray<keyof MixChapter> = [
  "title",
  "artist",
  "environment",
  "palette",
  "lighting",
  "motion_style",
];

function draftFromManifest(
  manifest: Manifest | null | undefined,
  fallbackExclusions: string[] = [],
  composedPrompts?: Readonly<Record<string, ComposedShotPrompts>> | null
): PromptDraft {
  const char = getPrimaryCharacter(manifest);
  const normalizedShots = (manifest?.shots || []).map((s) => ({
    ...s,
    framing: getEffectiveFraming(s),
    still_prompt: getEffectiveStillScene(s, composedPrompts),
    motion_prompt: getEffectiveMotionAction(s, composedPrompts),
  }));
  return {
    interpretation: manifest?.visual_bible.interpretation ?? null,
    concept: manifest?.visual_bible.concept || "",
    style: manifest?.visual_bible.style || "",
    palette: manifest?.visual_bible.palette || "",
    lighting: manifest?.visual_bible.lighting || "",
    negativePrompt: manifest?.visual_bible.negative_prompt || "",
    exclusions: manifest?.visual_bible.exclusions ?? fallbackExclusions,
    charName: char?.name || "",
    charAppearance: char?.appearance || "",
    charInvariants: char?.invariants || "",
    wardrobe: char?.wardrobe || [],
    settings: manifest?.visual_bible.settings || [],
    chapters: manifest?.chapters || [],
    worldFacts: manifest?.visual_bible.world_facts || [],
    shots: normalizedShots,
  };
}

export const StagePrompts: React.FC<StagePromptsProps> = ({
  project,
  onUpdated,
  onAskCoDirector,
}) => {
  const manifest = project.manifest;
  const analysis = project.analysis;
  const isMixMode = (manifest?.mode || project.mode) === "mix";

  const serverDraftRef = useRef<PromptDraft>(
    draftFromManifest(
      manifest,
      project.exclusions ?? project.inputs.exclusions ?? [],
      project.composed_prompts
    )
  );
  const initialDraft = serverDraftRef.current;
  const [interpretation, setInterpretation] = useState<SongInterpretation | null>(
    initialDraft.interpretation
  );
  const [concept, setConcept] = useState(initialDraft.concept);
  const [style, setStyle] = useState(initialDraft.style);
  const [palette, setPalette] = useState(initialDraft.palette);
  const [lighting, setLighting] = useState(initialDraft.lighting);
  const [negativePrompt, setNegativePrompt] = useState(initialDraft.negativePrompt);
  const [exclusions, setExclusions] = useState<string[]>(initialDraft.exclusions);
  const [charName, setCharName] = useState(initialDraft.charName);
  const [charAppearance, setCharAppearance] = useState(initialDraft.charAppearance);
  const [charInvariants, setCharInvariants] = useState(initialDraft.charInvariants);
  const [wardrobe, setWardrobe] = useState<WardrobeState[]>(initialDraft.wardrobe);
  const [settings, setSettings] = useState<SetDesign[]>(initialDraft.settings);
  const [chapters, setChapters] = useState<MixChapter[]>(initialDraft.chapters);
  const [worldFacts, setWorldFacts] = useState<WorldFact[]>(initialDraft.worldFacts);

  const [shots, setShots] = useState<Shot[]>(initialDraft.shots);
  const [expandedShotId, setExpandedShotId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [approving, setApproving] = useState(false);
  const [replanning, setReplanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);

  const replaceDraft = (next: PromptDraft) => {
    serverDraftRef.current = next;
    setInterpretation(next.interpretation);
    setConcept(next.concept);
    setStyle(next.style);
    setPalette(next.palette);
    setLighting(next.lighting);
    setNegativePrompt(next.negativePrompt);
    setExclusions(next.exclusions);
    setCharName(next.charName);
    setCharAppearance(next.charAppearance);
    setCharInvariants(next.charInvariants);
    setWardrobe(next.wardrobe);
    setSettings(next.settings);
    setChapters(next.chapters);
    setWorldFacts(next.worldFacts);
    setShots(next.shots);
  };

  // The plan this draft was built from; sent with saves so a stale draft gets 409, not saved.
  const planIdRef = useRef<string | null>(project.plan_id ?? null);
  const activeProjectIdRef = useRef<string>(project.id);
  activeProjectIdRef.current = project.id;

  useEffect(() => {
    setReplanning(false);
    setSaving(false);
    setApproving(false);
    setError(null);
    setSavedNotice(null);
  }, [project.id]);

  // Fresh server data (Co-Director replies, approvals, saves) must not wipe unsaved edits:
  // only fields the user has not touched adopt the new server value. A different plan
  // replaces the draft outright, since old edits would land on unrelated shots.
  useEffect(() => {
    if (!manifest) return;
    const next = draftFromManifest(
      manifest,
      project.exclusions ?? project.inputs.exclusions ?? [],
      project.composed_prompts
    );
    const nextPlanId = project.plan_id ?? null;
    if (nextPlanId !== planIdRef.current) {
      planIdRef.current = nextPlanId;
      replaceDraft(next);
      return;
    }
    const prev = serverDraftRef.current;
    serverDraftRef.current = next;
    setInterpretation((l) => mergeField(l, prev.interpretation, next.interpretation));
    setConcept((l) => mergeField(l, prev.concept, next.concept));
    setStyle((l) => mergeField(l, prev.style, next.style));
    setPalette((l) => mergeField(l, prev.palette, next.palette));
    setLighting((l) => mergeField(l, prev.lighting, next.lighting));
    setNegativePrompt((l) => mergeField(l, prev.negativePrompt, next.negativePrompt));
    setExclusions((l) => mergeField(l, prev.exclusions, next.exclusions));
    setCharName((l) => mergeField(l, prev.charName, next.charName));
    setCharAppearance((l) => mergeField(l, prev.charAppearance, next.charAppearance));
    setCharInvariants((l) => mergeField(l, prev.charInvariants, next.charInvariants));
    setWardrobe((l) => mergeField(l, prev.wardrobe, next.wardrobe));
    setSettings((l) => mergeField(l, prev.settings, next.settings));
    setChapters((l) => mergeById(l, prev.chapters, next.chapters, EDITABLE_CHAPTER_FIELDS));
    setWorldFacts((l) => mergeField(l, prev.worldFacts, next.worldFacts));
    setShots((l) => mergeById(l, prev.shots, next.shots, EDITABLE_SHOT_FIELDS));
    // replaceDraft only calls state setters, which are stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    manifest,
    project.plan_id,
    project.exclusions,
    project.inputs.exclusions,
    project.composed_prompts,
  ]);

  const storyElements = useMemo(() => extractStoryElements(manifest), [manifest]);

  if (!manifest) {
    return (
      <div className="max-w-3xl mx-auto bg-slate-900 border border-slate-800 rounded-2xl p-8 text-center">
        <p className="text-sm text-slate-300 mb-4">
          No shot plan generated yet. Analyze your audio track first.
        </p>
      </div>
    );
  }

  const updateShotField = <K extends keyof Shot>(shotId: string, field: K, value: Shot[K]) => {
    setShots((prev) => prev.map((s) => (s.id === shotId ? { ...s, [field]: value } : s)));
  };

  const updateChapterField = <K extends keyof MixChapter>(
    chapterId: string,
    field: K,
    value: MixChapter[K]
  ) => {
    setChapters((prev) =>
      prev.map((ch) => (ch.id === chapterId ? { ...ch, [field]: value } : ch))
    );
  };

  const isVisualStyle = project.video_style === "visual";
  const videoStyleLabel =
    project.video_style === "visual"
      ? "Visual / B-Roll (Characterless)"
      : project.video_style === "narrative"
        ? "Narrative (No Lip-sync)"
        : "Lip-sync";

  const handleSave = async (): Promise<ProjectDetail | null> => {
    setError(null);
    setSavedNotice(null);
    setSaving(true);
    try {
      const updated = await api.updatePrompts(project.id, {
        visual_bible: {
          ...(interpretation ? { interpretation } : {}),
          concept,
          style,
          palette,
          lighting,
          negative_prompt: negativePrompt,
          exclusions,
          ...(isVisualStyle
            ? {}
            : {
                character_name: charName,
                character_appearance: charAppearance,
                character_invariants: charInvariants,
                wardrobe,
              }),
          settings,
          world_facts: worldFacts
            .filter((f) => f.entity.trim() && f.attribute.trim() && f.value.trim())
            .map((f) => ({
              ...f,
              entity: f.entity.trim(),
              attribute: f.attribute.trim(),
              value: f.value.trim(),
            })),
        },
        chapters: chapters.map((ch) => ({
          id: ch.id,
          title: ch.title,
          artist: ch.artist ?? "",
          environment: ch.environment,
          palette: ch.palette,
          lighting: ch.lighting,
          motion_style: ch.motion_style,
        })),
        shots: shots.map((s) => {
          const baseShot = serverDraftRef.current.shots.find((b) => b.id === s.id);
          const chars = s.characters ?? [];
          const baseChars = baseShot?.characters ?? [];
          const charsChanged =
            baseShot === undefined ||
            chars.length !== baseChars.length ||
            chars.some((c, idx) => c !== baseChars[idx]);
          return {
            id: s.id,
            ...(baseShot === undefined || s.type !== baseShot.type ? { type: s.type } : {}),
            ...(baseShot === undefined || s.framing !== baseShot.framing
              ? { framing: s.framing }
              : {}),
            setting: s.setting,
            wardrobe: isVisualStyle ? undefined : s.wardrobe || undefined,
            ...(charsChanged ? { characters: chars } : {}),
            props: s.props ?? [],
            continuity: s.continuity ?? "cut",
            ...(baseShot === undefined || (s.plate_angle ?? null) !== (baseShot.plate_angle ?? null)
              ? { plate_angle: s.plate_angle ?? null }
              : {}),
            camera_path_zoom: s.camera_path_zoom ?? null,
            ...(baseShot === undefined || s.still_prompt !== baseShot.still_prompt
              ? { still_prompt: s.still_prompt }
              : {}),
            ...(baseShot === undefined || s.motion_prompt !== baseShot.motion_prompt
              ? { motion_prompt: s.motion_prompt }
              : {}),
          };
        }),
        base_plan_id: planIdRef.current ?? undefined,
      });
      setSavedNotice("Visual bible and shot prompts saved to manifest.json.");
      onUpdated(updated, false);
      return updated;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save prompt edits");
      return null;
    } finally {
      setSaving(false);
    }
  };

  const handleApproveAndContinue = async () => {
    const saved = await handleSave();
    if (!saved) return;
    setApproving(true);
    try {
      const approved = await api.approveStillPrompts(project.id);
      onUpdated(approved, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to approve prompts");
    } finally {
      setApproving(false);
    }
  };

  const handleReplan = async () => {
    const hasExistingWork = Boolean(
      project.prompts_approved ||
        shots.some((s) => s.still.attempts.length > 0 || s.video.attempts.length > 0)
    );
    // Always confirm: a re-plan replaces every prompt, including edits that were already saved.
    const warning = hasExistingWork
      ? "Regenerating the plan will overwrite edited prompts and reset shot approvals. Continue?"
      : "Regenerating the plan will overwrite your prompt edits. Continue?";
    if (!window.confirm(warning)) {
      return;
    }
    const targetProjectId = project.id;
    setError(null);
    setReplanning(true);
    try {
      const replanned = await api.planProject(targetProjectId, true, undefined, undefined, {
        exclusions,
      });
      if (activeProjectIdRef.current !== targetProjectId) return;
      // An explicit re-plan overwrites every edit (the user confirmed above): reseed the draft.
      planIdRef.current = replanned.plan_id ?? null;
      replaceDraft(
        draftFromManifest(
          replanned.manifest,
          replanned.exclusions ?? replanned.inputs.exclusions ?? [],
          replanned.composed_prompts
        )
      );
      onUpdated(replanned, false);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Failed to re-run planner");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setReplanning(false);
      }
    }
  };

  const setNames = settings.map((s) => s.name);
  const wardrobeIds = wardrobe.map((w) => w.id);

  return (
    <div className="max-w-6xl mx-auto space-y-6">
      {/* Stage Header */}
      <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-indigo-400">
              Stage 2 · Review &amp; Refine Generated Prompts
            </span>
            <span className="text-[10px] px-2 py-0.5 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-indigo-200 font-medium">
              {videoStyleLabel}
            </span>
          </div>
          <h2 className="text-xl font-bold text-white mt-0.5">
            Visual Bible &amp; Shot-by-Shot Still Prompts
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            Review the direction generated by mvdirector. You can edit any prompt, framing, or
            visual bible rule before approving them to generate the stills.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            disabled={replanning}
            onClick={handleReplan}
            className="px-3.5 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${replanning ? "animate-spin" : ""}`} />
            {replanning ? "Re-planning..." : "Regenerate Plan"}
          </button>

          <button
            type="button"
            disabled={saving || approving}
            onClick={handleApproveAndContinue}
            className="px-5 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-fuchsia-600 hover:from-indigo-500 hover:to-fuchsia-500 text-white text-xs font-bold shadow-lg shadow-indigo-600/25 flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            {approving ? (
              "Approving..."
            ) : (
              <>
                Approve Prompts &amp; Proceed to Stills <ArrowRight className="w-4 h-4" />
              </>
            )}
          </button>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">
          {error}
        </div>
      )}
      {savedNotice && (
        <div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 text-xs flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4" /> {savedNotice}
        </div>
      )}

      {/* Audio Analysis Bar */}
      {analysis && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="bg-slate-900/70 border border-slate-800 rounded-xl p-3.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Tempo</div>
              <div className="text-lg font-bold text-white mt-0.5">
                {analysis.tempo_bpm.toFixed(1)} BPM
              </div>
            </div>
            <div className="bg-slate-900/70 border border-slate-800 rounded-xl p-3.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                {isMixMode ? "Mix Duration" : "Song Duration"}
              </div>
              <div className="text-lg font-bold text-white mt-0.5">
                {analysis.duration.toFixed(1)}s ({manifest.fps} fps)
              </div>
            </div>
            <div className="bg-slate-900/70 border border-slate-800 rounded-xl p-3.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                {isMixMode ? "Chapters & Loop Units" : "Bar Grid & Cuts"}
              </div>
              <div className="text-lg font-bold text-indigo-300 mt-0.5">
                {isMixMode
                  ? `${chapters.length} ${chapters.length === 1 ? "chapter" : "chapters"} · ${shots.length} ${shots.length === 1 ? "loop" : "loops"}`
                  : `${analysis.bars.length} ${analysis.bars.length === 1 ? "bar" : "bars"} · ${shots.length} ${shots.length === 1 ? "shot" : "shots"}`}
              </div>
            </div>
            <div className="bg-slate-900/70 border border-slate-800 rounded-xl p-3.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                {isMixMode ? "Visual Source" : "Vocal Coverage & Singing"}
              </div>
              <div className="text-lg font-bold text-fuchsia-300 mt-0.5">
                {isMixMode
                  ? project.mix_config?.visual_source === "stills"
                    ? "Hero Stills"
                    : "Video Loops"
                  : (() => {
                      const sungSec = analysis.vocal_windows.reduce(
                        (acc, w) => acc + Math.max(0, w.end - w.start),
                        0
                      );
                      const pct =
                        analysis.duration > 0
                          ? Math.min(100, Math.round((sungSec / analysis.duration) * 100))
                          : 0;
                      const singingCount = shots.filter((s) => s.type === "lipsync").length;
                      return `${Math.round(sungSec)}s sung (${pct}%) · ${singingCount}/${shots.length} singing`;
                    })()}
              </div>
              {!isMixMode && (
                <div className="text-[10px] text-slate-400 mt-0.5">
                  {analysis.vocal_windows.length} continuous vocal window(s)
                </div>
              )}
            </div>
          </div>

          {analysis.track_profile && (
            <div className="bg-slate-900/70 border border-slate-800 rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-bold text-white">Track Profile:</span>
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-300 font-semibold uppercase">
                  {analysis.track_profile.vocal_mode}
                </span>
                {analysis.track_profile.languages.length > 0 && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-cyan-500/20 text-cyan-300 font-medium">
                    Languages: {analysis.track_profile.languages.join(", ")}
                    {analysis.track_profile.multilingual ? " (Multilingual)" : ""}
                  </span>
                )}
                {analysis.track_profile.rap_or_fast_vocal && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300 font-medium">
                    Fast / Rap
                    {analysis.track_profile.syllables_per_second != null
                      ? ` (${analysis.track_profile.syllables_per_second.toFixed(1)} syll/s)`
                      : ""}
                  </span>
                )}
                {analysis.track_profile.drop_or_chop_heavy && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-fuchsia-500/20 text-fuchsia-300 font-medium">
                    Drop / Chop Heavy
                  </span>
                )}
                {analysis.track_profile.extreme_vocals && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-rose-500/20 text-rose-300 font-medium">
                    Extreme Vocals
                  </span>
                )}
              </div>
              {analysis.track_profile.reasons.length > 0 && (
                <span className="text-[11px] text-slate-400">
                  {analysis.track_profile.reasons.join(" · ")}
                </span>
              )}
            </div>
          )}

          {analysis.musical_features && (
            <div className="bg-slate-900/70 border border-slate-800 rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-bold text-white">Musical Feel:</span>
                {analysis.musical_features.key && (
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-violet-500/20 text-violet-300 font-semibold">
                    Key: {analysis.musical_features.key}
                  </span>
                )}
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-sky-500/20 text-sky-300 font-medium capitalize">
                  {analysis.musical_features.brightness} tone
                </span>
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 font-medium capitalize">
                  {analysis.musical_features.percussiveness}
                </span>
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-300 font-medium capitalize">
                  {analysis.musical_features.dynamic_range} dynamics
                </span>
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-800 text-slate-300 font-mono">
                  {analysis.musical_features.onset_density.toFixed(1)} onsets/s
                </span>
              </div>
              {analysis.musical_features.summary && (
                <span className="text-[11px] text-slate-400">
                  {analysis.musical_features.summary}
                </span>
              )}
            </div>
          )}
        </div>
      )}

      {/* Stem Arrangement, Musical Character, Structural Cues & Broadcast QA (mvdirector 0.6–0.8+) */}
      {analysis &&
        (analysis.stems?.summary ||
          analysis.musical_features?.summary ||
          analysis.cues ||
          analysis.broadcast_qa) && (
          <div className="bg-slate-900/70 border border-slate-800 rounded-2xl p-4 space-y-2.5">
            {analysis.musical_features?.summary && (
              <div className="text-xs text-slate-300 flex flex-wrap items-center gap-2">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-indigo-300">
                  Musical Character
                </span>
                <span>{analysis.musical_features.summary}</span>
                {analysis.musical_features.camelot && (
                  <span className="px-1.5 py-0.5 rounded bg-indigo-500/20 border border-indigo-500/30 text-indigo-200 font-mono text-[10px]">
                    Camelot {analysis.musical_features.camelot}
                  </span>
                )}
              </div>
            )}

            {analysis.cues &&
              (analysis.cues.first_lift != null ||
                analysis.cues.main_peak != null ||
                analysis.cues.second_peak != null ||
                analysis.cues.breakdown != null) && (
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-fuchsia-300">
                    Structural Cues
                  </span>
                  {analysis.cues.first_lift != null && (
                    <span className="px-2 py-0.5 rounded-lg bg-slate-950 border border-slate-800 text-[11px]">
                      Lift {analysis.cues.first_lift.toFixed(1)}s
                    </span>
                  )}
                  {analysis.cues.main_peak != null && (
                    <span className="px-2 py-0.5 rounded-lg bg-slate-950 border border-slate-800 text-[11px] text-fuchsia-200">
                      Main Peak {analysis.cues.main_peak.toFixed(1)}s
                    </span>
                  )}
                  {analysis.cues.second_peak != null && (
                    <span className="px-2 py-0.5 rounded-lg bg-slate-950 border border-slate-800 text-[11px]">
                      2nd Peak {analysis.cues.second_peak.toFixed(1)}s
                    </span>
                  )}
                  {analysis.cues.breakdown != null && (
                    <span className="px-2 py-0.5 rounded-lg bg-slate-950 border border-slate-800 text-[11px] text-cyan-200">
                      Breakdown {analysis.cues.breakdown.toFixed(1)}s
                    </span>
                  )}
                  <span className="text-[10px] text-slate-500">
                    ({analysis.cues.confidence} confidence)
                  </span>
                </div>
              )}

            {analysis.broadcast_qa && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                  Broadcast Audio QA
                </span>
                <span className="px-2 py-0.5 rounded-lg bg-slate-950 border border-slate-800 font-mono text-[11px]">
                  {analysis.broadcast_qa.integrated_lufs.toFixed(1)} LUFS
                </span>
                <span
                  className={`px-2 py-0.5 rounded-lg bg-slate-950 border font-mono text-[11px] ${
                    analysis.broadcast_qa.true_peak_dbtp > -0.5
                      ? "border-amber-500/40 text-amber-300"
                      : "border-slate-800 text-emerald-300"
                  }`}
                >
                  {analysis.broadcast_qa.true_peak_dbtp.toFixed(2)} dBTP
                </span>
                <span
                  className={`px-2 py-0.5 rounded-lg bg-slate-950 border text-[11px] ${
                    analysis.broadcast_qa.splice_clicks.length > 0
                      ? "border-amber-500/40 text-amber-300"
                      : "border-slate-800 text-slate-300"
                  }`}
                >
                  {analysis.broadcast_qa.splice_clicks.length} splice click(s)
                </span>
              </div>
            )}

            {analysis.stems && analysis.stems.stems.length > 0 && (
              <div className="space-y-1.5">
                <div className="text-xs text-slate-300">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-emerald-300 mr-2">
                    Stem Arrangement ({analysis.stems.stems.length} stems)
                  </span>
                  {analysis.stems.summary}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {analysis.stems.stems.map((stem) => (
                    <span
                      key={stem.id}
                      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-lg bg-slate-950 border border-slate-800 text-[11px] text-slate-200"
                    >
                      <span>{stem.name}</span>
                      <span className="text-[10px] font-mono text-emerald-300">{stem.role}</span>
                      <span className="text-[10px] text-slate-500">
                        {Math.round(stem.active_fraction * 100)}%
                      </span>
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

      {/* Pre-Spend Lyric Alignment Warnings (mvdirector 0.8+) */}
      {analysis?.alignment_warnings && analysis.alignment_warnings.length > 0 && (
        <div className="bg-amber-950/30 border border-amber-500/30 rounded-2xl p-4 space-y-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-amber-300">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>
              Pre-Spend Lyric Alignment Diagnostics ({analysis.alignment_warnings.length} warning
              {analysis.alignment_warnings.length === 1 ? "" : "s"})
            </span>
          </div>
          <div className="space-y-1 max-h-32 overflow-y-auto">
            {analysis.alignment_warnings.map((w, idx) => (
              <div
                key={`${w.kind}_${w.start}_${idx}`}
                className="text-[11px] text-amber-100/90 flex flex-wrap items-center gap-2"
              >
                <span className="font-mono px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-200 text-[10px]">
                  {w.start.toFixed(1)}s–{w.end.toFixed(1)}s
                </span>
                <span className="font-semibold text-amber-200">{w.kind.replace(/_/g, " ")}</span>
                {w.detail && <span className="text-slate-300">{w.detail}</span>}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Visual Bible Editor */}
      <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-white flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-indigo-400" />{" "}
            {isVisualStyle ? "Visual Bible (Characterless B-Roll)" : "Visual Bible & Performer Identity"}
          </h3>
          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs font-semibold text-slate-200 flex items-center gap-1.5 transition cursor-pointer"
          >
            <Save className="w-3.5 h-3.5" /> {saving ? "Saving..." : "Save Edits"}
          </button>
        </div>

        {!isMixMode && interpretation && (
          <div className="p-4 rounded-xl bg-slate-950/70 border border-indigo-500/20 space-y-3">
            <div className="text-[11px] font-bold uppercase tracking-wider text-indigo-300">
              Song Interpretation &amp; Emotional Arc
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <div>
                <label className="block text-[10px] font-medium text-slate-400 mb-1">
                  Meaning &amp; Thesis
                </label>
                <textarea
                  rows={2}
                  value={interpretation.meaning}
                  onChange={(e) =>
                    setInterpretation({ ...interpretation, meaning: e.target.value })
                  }
                  className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white resize-y"
                />
              </div>
              <div>
                <label className="block text-[10px] font-medium text-slate-400 mb-1">
                  Emotional Tone
                </label>
                <textarea
                  rows={2}
                  value={interpretation.tone}
                  onChange={(e) => setInterpretation({ ...interpretation, tone: e.target.value })}
                  className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white resize-y"
                />
              </div>
              <div>
                <label className="block text-[10px] font-medium text-slate-400 mb-1">
                  Musical Feel
                </label>
                <textarea
                  rows={2}
                  value={interpretation.music_feel}
                  onChange={(e) =>
                    setInterpretation({ ...interpretation, music_feel: e.target.value })
                  }
                  className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white resize-y"
                />
              </div>
            </div>
            {interpretation.visual_motifs.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 mr-1">
                  Recurring Motifs:
                </span>
                {interpretation.visual_motifs.map((motif, idx) => (
                  <span
                    key={`${motif}_${idx}`}
                    className="text-[11px] px-2.5 py-0.5 rounded-full bg-indigo-500/15 border border-indigo-500/25 text-indigo-200"
                  >
                    {motif}
                  </span>
                ))}
              </div>
            )}
            {interpretation.section_beats.length > 0 && (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2 pt-1">
                {interpretation.section_beats.map((beat, idx) => (
                  <div
                    key={`${beat.section}_${idx}`}
                    className="p-2.5 rounded-lg bg-slate-900/90 border border-slate-800/80 space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-bold text-indigo-300">{beat.section}</span>
                      {beat.emotion && (
                        <span className="text-[10px] text-fuchsia-300 truncate">
                          {beat.emotion}
                        </span>
                      )}
                    </div>
                    {beat.visual_beat && (
                      <p className="text-[11px] text-slate-300 leading-snug">{beat.visual_beat}</p>
                    )}
                    {beat.camera_energy && (
                      <p className="text-[10px] text-slate-400 italic">{beat.camera_energy}</p>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1">Concept</label>
            <input
              type="text"
              value={concept}
              onChange={(e) => setConcept(e.target.value)}
              className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
            />
          </div>
          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1">
              Visual Style &amp; Film Look
            </label>
            <input
              type="text"
              value={style}
              onChange={(e) => setStyle(e.target.value)}
              className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
            />
          </div>
          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1">
              Color Palette
            </label>
            <input
              type="text"
              value={palette}
              onChange={(e) => setPalette(e.target.value)}
              className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
            />
          </div>
          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1">Lighting</label>
            <input
              type="text"
              value={lighting}
              onChange={(e) => setLighting(e.target.value)}
              className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
            />
          </div>
          {!isVisualStyle && (
            <>
              <div>
                <label className="block text-[11px] font-medium text-slate-400 mb-1">
                  Lead Performer Name
                </label>
                <input
                  type="text"
                  value={charName}
                  onChange={(e) => setCharName(e.target.value)}
                  className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
                />
              </div>
              <div>
                <label className="block text-[11px] font-medium text-slate-400 mb-1">
                  Lead Performer Appearance
                </label>
                <input
                  type="text"
                  value={charAppearance}
                  onChange={(e) => setCharAppearance(e.target.value)}
                  className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
                />
              </div>
              <div>
                <label className="block text-[11px] font-medium text-slate-400 mb-1">
                  Signature Performer Invariants (pinned into every still prompt — keep costume-independent)
                </label>
                <input
                  type="text"
                  value={charInvariants}
                  onChange={(e) => setCharInvariants(e.target.value)}
                  className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
                />
              </div>
            </>
          )}
          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1">
              Negative Prompt (applied to every generation)
            </label>
            <input
              type="text"
              value={negativePrompt}
              onChange={(e) => setNegativePrompt(e.target.value)}
              className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white"
            />
          </div>
          <div>
            <ExclusionsInput
              variant="slate"
              value={exclusions}
              onChange={setExclusions}
            />
          </div>
        </div>

        {((!isVisualStyle && wardrobe.length > 0) || settings.length > 0) && (
          <div className="pt-3 border-t border-slate-800/80 grid grid-cols-1 md:grid-cols-2 gap-4">
            {!isVisualStyle && wardrobe.length > 0 && (
              <div className="space-y-2">
                <label className="block text-[11px] font-semibold text-slate-300">
                  Performer Wardrobe States ({wardrobe.length})
                </label>
                {wardrobe.map((w, idx) => (
                  <div key={w.id} className="flex items-center gap-2">
                    <span className="px-2 py-1 rounded bg-slate-800 text-indigo-300 font-mono text-[11px] shrink-0">
                      {w.id}
                    </span>
                    <input
                      type="text"
                      value={w.description}
                      onChange={(e) =>
                        setWardrobe((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, description: e.target.value } : item
                          )
                        )
                      }
                      className="flex-1 px-2.5 py-1.5 bg-slate-950 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                ))}
              </div>
            )}

            {settings.length > 0 && (
              <div className="space-y-2">
                <label className="block text-[11px] font-semibold text-slate-300">
                  Visual Bible Set Locations ({settings.length})
                </label>
                {settings.map((s, idx) => (
                  <div key={s.name} className="flex items-center gap-2">
                    <span className="px-2 py-1 rounded bg-slate-800 text-fuchsia-300 text-[11px] font-medium shrink-0">
                      {s.name}
                    </span>
                    <input
                      type="text"
                      value={s.description}
                      onChange={(e) =>
                        setSettings((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, description: e.target.value } : item
                          )
                        )
                      }
                      className="flex-1 px-2.5 py-1.5 bg-slate-950 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                ))}
              </div>
            )}

            {/* Monotonic World-State Ledger (mvdirector 0.8+) */}
            <div className="space-y-2 pt-2 border-t border-slate-800/80">
              <div className="flex items-center justify-between">
                <label className="block text-[11px] font-semibold text-slate-300">
                  World-State Ledger ({worldFacts.length}) —{" "}
                  <span className="font-normal text-slate-400">
                    prevents contradicted physical states across shots
                  </span>
                </label>
                <button
                  type="button"
                  onClick={() =>
                    setWorldFacts((prev) => [
                      ...prev,
                      {
                        entity: "",
                        attribute: "",
                        value: "",
                        start_shot: 0,
                        irreversible: false,
                      },
                    ])
                  }
                  className="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-[11px] text-indigo-300 font-medium inline-flex items-center gap-1 cursor-pointer"
                >
                  <Plus className="w-3 h-3" /> Add Fact
                </button>
              </div>
              {worldFacts.map((fact, idx) => (
                <div
                  key={`wf_${idx}`}
                  className="grid grid-cols-12 gap-1.5 items-center bg-slate-950/60 border border-slate-800 rounded-lg p-2"
                >
                  <input
                    type="text"
                    value={fact.entity}
                    placeholder="Entity (e.g. stage)"
                    onChange={(e) =>
                      setWorldFacts((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, entity: e.target.value } : item
                        )
                      )
                    }
                    className="col-span-3 px-2 py-1 bg-slate-900 border border-slate-800 rounded text-[11px] text-white"
                  />
                  <input
                    type="text"
                    value={fact.attribute}
                    placeholder="Attribute (e.g. surface)"
                    onChange={(e) =>
                      setWorldFacts((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, attribute: e.target.value } : item
                        )
                      )
                    }
                    className="col-span-3 px-2 py-1 bg-slate-900 border border-slate-800 rounded text-[11px] text-white"
                  />
                  <input
                    type="text"
                    value={fact.value}
                    placeholder="Value (e.g. rain-soaked)"
                    onChange={(e) =>
                      setWorldFacts((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, value: e.target.value } : item
                        )
                      )
                    }
                    className="col-span-3 px-2 py-1 bg-slate-900 border border-slate-800 rounded text-[11px] text-white"
                  />
                  <input
                    type="number"
                    min={0}
                    value={fact.start_shot}
                    title="Start shot index (0-based)"
                    onChange={(e) =>
                      setWorldFacts((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? { ...item, start_shot: Math.max(0, Number(e.target.value) || 0) }
                            : item
                        )
                      )
                    }
                    className="col-span-1 px-1.5 py-1 bg-slate-900 border border-slate-800 rounded text-[11px] text-slate-200 font-mono"
                  />
                  <label
                    title="Irreversible state change"
                    className="col-span-1 inline-flex items-center justify-center text-[10px] text-slate-400 cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={fact.irreversible}
                      onChange={(e) =>
                        setWorldFacts((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, irreversible: e.target.checked } : item
                          )
                        )
                      }
                      className="rounded border-slate-700 bg-slate-900 text-indigo-500"
                    />
                  </label>
                  <button
                    type="button"
                    title="Remove world fact"
                    onClick={() => setWorldFacts((prev) => prev.filter((_, i) => i !== idx))}
                    className="col-span-1 p-1 text-slate-500 hover:text-rose-400 flex justify-center cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Per-Chapter Visual Themes Editor (Long-Form Mix Mode) */}
      {isMixMode && chapters.length > 0 && (
        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-sm font-bold text-white flex items-center gap-2">
                <Disc3 className="w-4 h-4 text-violet-400" /> Mix Chapter Visual Themes (
                {chapters.length} chapters)
              </h3>
              <p className="text-xs text-slate-400 mt-0.5">
                Each track chapter has its own environment, color palette, lighting, and camera
                motion style.
              </p>
            </div>
            <button
              type="button"
              disabled={saving}
              onClick={handleSave}
              className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs font-semibold text-slate-200 flex items-center gap-1.5 transition cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" /> {saving ? "Saving..." : "Save Chapters"}
            </button>
          </div>

          <div className="space-y-3">
            {chapters.map((ch) => {
              const chapterLyrics = analysis?.chapters?.find((ac) => ac.id === ch.id)?.lyrics;
              return (
              <div
                key={ch.id}
                className="p-4 rounded-xl bg-slate-950/80 border border-slate-800 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="px-2.5 py-1 rounded-lg bg-violet-500/20 border border-violet-500/30 text-violet-300 font-mono text-xs font-bold">
                      {ch.id}
                    </span>
                    <span className="text-xs font-medium text-slate-300">
                      {ch.start.toFixed(1)}s – {ch.end.toFixed(1)}s ({(ch.end - ch.start).toFixed(1)}s)
                    </span>
                    <span className="text-[11px] px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                      {ch.bpm.toFixed(0)} BPM · Energy {(ch.energy * 100).toFixed(0)}%
                    </span>
                    {[...(ch.mood_tags ?? []), ...(ch.genre_tags ?? [])].map((tag, tagIdx) => (
                      <span
                        key={`${tag}_${tagIdx}`}
                        className="text-[10px] px-2 py-0.5 rounded-full bg-indigo-500/15 text-indigo-300"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                  <span className="text-[11px] text-slate-400 font-mono">
                    Loops: {ch.shot_ids.join(", ")}
                  </span>
                </div>
                {chapterLyrics && (
                  <div className="text-[11px] text-slate-300 bg-slate-900/70 border border-slate-800/80 rounded-lg px-3 py-1.5 italic">
                    Lyrics excerpt: &ldquo;{chapterLyrics}&rdquo;
                  </div>
                )}

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[10px] text-slate-400 mb-1">Track Title</label>
                    <input
                      type="text"
                      value={ch.title}
                      onChange={(e) => updateChapterField(ch.id, "title", e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                  <div>
                    <label className="block text-[10px] text-slate-400 mb-1">Artist</label>
                    <input
                      type="text"
                      value={ch.artist ?? ""}
                      onChange={(e) => updateChapterField(ch.id, "artist", e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                  <div>
                    <label className="block text-[10px] text-slate-400 mb-1">
                      Chapter Environment
                    </label>
                    <input
                      type="text"
                      value={ch.environment}
                      onChange={(e) => updateChapterField(ch.id, "environment", e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                  <div>
                    <label className="block text-[10px] text-slate-400 mb-1">Color Palette</label>
                    <input
                      type="text"
                      value={ch.palette}
                      onChange={(e) => updateChapterField(ch.id, "palette", e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                  <div>
                    <label className="block text-[10px] text-slate-400 mb-1">Lighting</label>
                    <input
                      type="text"
                      value={ch.lighting}
                      onChange={(e) => updateChapterField(ch.id, "lighting", e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                  <div>
                    <label className="block text-[10px] text-slate-400 mb-1">Motion Style</label>
                    <input
                      type="text"
                      value={ch.motion_style}
                      onChange={(e) => updateChapterField(ch.id, "motion_style", e.target.value)}
                      className="w-full px-2.5 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white"
                    />
                  </div>
                </div>
              </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Shot-by-Shot Prompts Review */}
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-white flex items-center gap-2">
            <FileText className="w-4 h-4 text-fuchsia-400" />{" "}
            {isMixMode ? "Loop Unit Still Prompts" : "Shot-by-Shot Still Prompts"} ({shots.length}{" "}
            {isMixMode ? "loops" : "shots"})
          </h3>
          <span className="text-xs text-slate-400">
            Edit any {isMixMode ? "loop unit's" : "shot's"} prompt, framing, wardrobe, or set
            before generating stills
          </span>
        </div>

        <div className="space-y-3">
          {shots.map((shot) => {
            const composed = project.composed_prompts[shot.id];
            const isExpanded = expandedShotId === shot.id;

            return (
              <div
                key={shot.id}
                className="bg-slate-900/85 border border-slate-800 rounded-2xl p-5 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2.5">
                    <span className="px-2.5 py-1 rounded-lg bg-indigo-500/20 border border-indigo-500/30 text-indigo-300 font-mono text-xs font-bold">
                      {shot.id}
                    </span>
                    {shot.chapter_id && (
                      <span className="text-[11px] px-2 py-0.5 rounded-md bg-violet-500/20 border border-violet-500/30 text-violet-300 font-mono">
                        {shot.chapter_id}
                      </span>
                    )}
                    <span className="text-xs font-medium text-slate-300">
                      {shot.start.toFixed(2)}s – {shot.end.toFixed(2)}s ({(shot.end - shot.start).toFixed(1)}s)
                    </span>
                    {shot.section && (
                      <span className="text-[11px] px-2 py-0.5 rounded-md bg-slate-800 text-slate-300">
                        [{shot.section}]
                      </span>
                    )}
                    {shot.sketch_image && (
                      <span className="text-[11px] px-2 py-0.5 rounded-md bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-medium">
                        Sketch
                      </span>
                    )}
                    {shot.singers && shot.singers.length > 0 && (
                      <span className="text-[11px] px-2 py-0.5 rounded-md bg-cyan-500/15 border border-cyan-500/30 text-cyan-300 flex items-center gap-1">
                        <Users className="w-3 h-3" /> {shot.singers.join(" + ")}
                      </span>
                    )}
                    {shot.lyrics && (
                      <span className="text-xs italic text-fuchsia-300 truncate max-w-md">
                        &ldquo;{shot.lyrics}&rdquo;
                      </span>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {onAskCoDirector && (
                      <button
                        type="button"
                        onClick={() => onAskCoDirector(shot.id)}
                        className="px-2.5 py-1 rounded-lg bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-500/30 text-indigo-300 text-[11px] font-semibold flex items-center gap-1 transition cursor-pointer shrink-0"
                      >
                        <Bot className="w-3 h-3" /> Ask AI to Fix
                      </button>
                    )}

                    <select
                      value={shot.type}
                      disabled={isVisualStyle}
                      onChange={(e) =>
                        updateShotField(shot.id, "type", e.target.value as ShotType)
                      }
                      className="px-2.5 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-slate-200 whitespace-nowrap disabled:opacity-60"
                    >
                      {project.video_style !== "visual" && project.video_style !== "narrative" && (
                        <option value="lipsync">lipsync</option>
                      )}
                      {project.video_style !== "visual" && (
                        <option value="performance">performance</option>
                      )}
                      <option value="broll">broll</option>
                    </select>

                    <select
                      value={shot.framing}
                      onChange={(e) =>
                        updateShotField(shot.id, "framing", e.target.value as Framing)
                      }
                      className="px-2.5 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-slate-200 whitespace-nowrap"
                    >
                      <option value="close_up">close_up</option>
                      <option value="medium_close">medium_close</option>
                      <option value="medium">medium</option>
                      <option value="wide">wide</option>
                    </select>

                    <select
                      value={shot.continuity ?? "cut"}
                      disabled={shot.index === 0}
                      onChange={(e) =>
                        updateShotField(shot.id, "continuity", e.target.value as ContinuityMode)
                      }
                      title={
                        shot.index === 0
                          ? "The first shot always starts with a hard cut."
                          : "mvdirector 0.8+ shot continuity mode: cut (independent), reframe (edit previous end frame), or continue (one-take continuation)."
                      }
                      className="px-2.5 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-cyan-200 whitespace-nowrap disabled:opacity-50"
                    >
                      <option value="cut">cut</option>
                      <option value="reframe">reframe</option>
                      <option value="continue">continue</option>
                    </select>

                    <input
                      type="number"
                      step="0.05"
                      min="1.05"
                      max="3.0"
                      placeholder="zoom×"
                      title="Optional FLF2V camera-path zoom factor (1.05–3.0, leave blank for none)"
                      value={shot.camera_path_zoom ?? ""}
                      onChange={(e) => {
                        const raw = e.target.value.trim();
                        if (raw === "") {
                          updateShotField(shot.id, "camera_path_zoom", null);
                          return;
                        }
                        const parsed = Number(raw);
                        updateShotField(
                          shot.id,
                          "camera_path_zoom",
                          Number.isFinite(parsed) ? parsed : null
                        );
                      }}
                      className="w-20 px-2 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-slate-200 font-mono"
                    />

                    {!isVisualStyle && wardrobeIds.length > 0 && (
                      <select
                        value={shot.wardrobe || wardrobeIds[0]}
                        onChange={(e) => updateShotField(shot.id, "wardrobe", e.target.value)}
                        title="Performer Wardrobe State"
                        className="px-2.5 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-indigo-200 max-w-[160px] truncate"
                      >
                        {wardrobeIds.map((wid) => (
                          <option key={wid} value={wid}>
                            wardrobe: {wid}
                          </option>
                        ))}
                      </select>
                    )}

                    {setNames.length > 0 && (
                      <select
                        value={shot.setting}
                        onChange={(e) => updateShotField(shot.id, "setting", e.target.value)}
                        className="px-2.5 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-slate-200 max-w-[180px]"
                      >
                        {setNames.map((name) => (
                          <option key={name} value={name}>
                            {name}
                          </option>
                        ))}
                      </select>
                    )}

                    <select
                      value={shot.plate_angle ?? ""}
                      aria-label={`Set angle for ${shot.id}`}
                      onChange={(e) =>
                        updateShotField(
                          shot.id,
                          "plate_angle",
                          (e.target.value || null) as PlateAngle | null
                        )
                      }
                      className="px-2.5 py-1 bg-slate-950 border border-slate-800 rounded-lg text-xs text-slate-200"
                    >
                      <option value="">angle: auto</option>
                      {PLATE_ANGLE_ORDER.map((angleOpt) => (
                        <option key={angleOpt} value={angleOpt}>
                          angle: {PLATE_ANGLE_LABELS[angleOpt] || angleOpt}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div>
                  <label className="block text-[11px] font-medium text-slate-400 mb-1">
                    Scene Description
                  </label>
                  <MentionTextarea
                    rows={2}
                    variant="slate"
                    value={shot.still_prompt}
                    elements={storyElements}
                    bindings={{
                      characters: shot.characters ?? [],
                      props: shot.props ?? [],
                      setting: shot.setting,
                    }}
                    onChange={(nextText) => updateShotField(shot.id, "still_prompt", nextText)}
                    onMentionSelect={({ element, nextBindings }) => {
                      setShots((prev) =>
                        prev.map((s) => {
                          if (s.id !== shot.id) return s;
                          const promoteMood =
                            element.kind === "character" &&
                            s.type === "broll" &&
                            !isVisualStyle &&
                            project.mode !== "mix";
                          const nextType: ShotType = promoteMood
                            ? project.video_style === "lipsync" && (s.lyrics || "").trim()
                              ? "lipsync"
                              : "performance"
                            : s.type;
                          return {
                            ...s,
                            type: nextType,
                            characters: nextBindings.characters,
                            props: nextBindings.props,
                            setting: nextBindings.setting,
                          };
                        })
                      );
                    }}
                    className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white focus:outline-none focus:border-indigo-500"
                  />
                  {((shot.characters && shot.characters.length > 0) ||
                    (shot.props && shot.props.length > 0)) && (
                    <div className="flex flex-wrap gap-1.5 mt-1.5">
                      {(shot.characters ?? []).map((cid) => (
                        <span
                          key={`char-${cid}`}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-indigo-500/20 text-indigo-200 border border-indigo-500/30"
                        >
                          Char: {cid}
                          <button
                            type="button"
                            onClick={() =>
                              updateShotField(
                                shot.id,
                                "characters",
                                (shot.characters ?? []).filter((x) => x !== cid)
                              )
                            }
                            aria-label={`Unbind character ${cid}`}
                            className="hover:text-white cursor-pointer"
                          >
                            <X className="w-2.5 h-2.5" />
                          </button>
                        </span>
                      ))}
                      {(shot.props ?? []).map((pid) => (
                        <span
                          key={`prop-${pid}`}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-500/20 text-amber-200 border border-amber-500/30"
                        >
                          Prop: {pid}
                          <button
                            type="button"
                            onClick={() =>
                              updateShotField(
                                shot.id,
                                "props",
                                (shot.props ?? []).filter((x) => x !== pid)
                              )
                            }
                            aria-label={`Unbind prop ${pid}`}
                            className="hover:text-white cursor-pointer"
                          >
                            <X className="w-2.5 h-2.5" />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                {composed && (
                  <div>
                    <button
                      type="button"
                      onClick={() => setExpandedShotId(isExpanded ? null : shot.id)}
                      className="text-[11px] text-indigo-400 hover:text-indigo-300 flex items-center gap-1 cursor-pointer"
                    >
                      <Eye className="w-3 h-3" />
                      {isExpanded
                        ? "Hide full composed mvdirector prompt"
                        : "Preview full composed mvdirector still prompt (with bible, character & set)"}
                    </button>
                    {isExpanded && (
                      <div className="mt-2 p-3 rounded-xl bg-slate-950 border border-slate-800 text-[11px] text-slate-300 font-mono leading-relaxed space-y-2">
                        <div>{composed.composed_still_prompt}</div>
                        {composed.clamps && composed.clamps.length > 0 && (
                          <div className="pt-2 border-t border-amber-500/30 text-amber-300 font-sans space-y-1">
                            {composed.clamps.map((clamp, idx) => (
                              <div key={`${clamp.axis}-${idx}`}>
                                <span className="font-semibold uppercase tracking-wide text-[10px] mr-1.5">
                                  Constraint ({clamp.axis}):
                                </span>
                                {clamp.reason}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Bottom Approval Bar */}
      <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-4 flex items-center justify-between">
        <button
          type="button"
          disabled={saving}
          onClick={handleSave}
          className="px-4 py-2.5 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold transition cursor-pointer"
        >
          {saving ? "Saving..." : "Save Prompt Changes"}
        </button>

        <button
          type="button"
          disabled={approving || saving}
          onClick={handleApproveAndContinue}
          className="px-6 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-fuchsia-600 hover:from-indigo-500 hover:to-fuchsia-500 text-white text-xs font-bold shadow-lg shadow-indigo-600/25 flex items-center gap-2 transition cursor-pointer"
        >
          {approving ? (
            "Approving Prompts..."
          ) : (
            <>
              Approve Prompts &amp; Proceed to Stills <ArrowRight className="w-4 h-4" />
            </>
          )}
        </button>
      </div>
    </div>
  );
};
