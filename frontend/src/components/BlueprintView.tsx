// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Plus,
  RefreshCw,
  Save,
  Star,
  Trash2,
  Users,
  X,
  Zap,
} from "lucide-react";
import { api } from "../api";
import {
  BAND_ROLE_PRESETS,
  MAX_FRAME_MEMBERS,
  MAX_ROSTER_MEMBERS,
  RECOMMENDED_MAX_FRAME_MEMBERS,
  extractManifestRoster,
  uniqueMemberId,
  type EditableBandMember,
} from "../lib/bandRoster";
import { PLATE_ANGLE_LABELS, PLATE_ANGLE_ORDER } from "../lib/continuityAssets";
import { mergeById, mergeField } from "../lib/mergeDraft";
import { extractStoryElements } from "../lib/storyMentions";
import { resolveShotLyrics } from "../lib/shotLyrics";
import {
  formatRetryOverrideChips,
  getEffectiveFraming,
  getEffectiveMotionAction,
  getEffectiveStillScene,
  type ComposedShotPrompts,
  type ContinuityMode,
  type Framing,
  type Manifest,
  type PlateAngle,
  type ProjectDetail,
  type SetDesign,
  type Shot,
  type ShotType,
  type WorldFact,
} from "../types";
import { ExclusionsInput } from "./ExclusionsInput";
import { MentionTextarea } from "./MentionTextarea";
import { PlanningProgress } from "./PlanningProgress";
import { ShotCastPicker } from "./ShotCastPicker";
import { useStudioConfig } from "../studio";
import { isOpeningShot } from "../lib/reviewQueue";
import { applyOutfitFrom, outfitUsage, showsCharacter } from "../lib/wardrobePlan";
import { friendlyName, shotLabel } from "../lib/friendlyLabels";

interface BlueprintViewProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail, advance?: "next" | "autopilot") => void;
  onAskCoDirector?: (shotId: string) => void;
}

interface BlueprintDraft {
  concept: string;
  style: string;
  palette: string;
  lighting: string;
  negativePrompt: string;
  exclusions: string[];
  characters: EditableBandMember[];
  settings: SetDesign[];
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
  "still_prompt",
  "motion_prompt",
];

function draftFromManifest(
  manifest: Manifest | null | undefined,
  fallbackExclusions: string[] = [],
  composedPrompts?: Readonly<Record<string, ComposedShotPrompts>> | null
): BlueprintDraft {
  const normalizedShots = (manifest?.shots || []).map((s) => ({
    ...s,
    framing: getEffectiveFraming(s),
    still_prompt: getEffectiveStillScene(s, composedPrompts),
    motion_prompt: getEffectiveMotionAction(s, composedPrompts),
  }));
  return {
    concept: manifest?.visual_bible.concept || "",
    style: manifest?.visual_bible.style || "",
    palette: manifest?.visual_bible.palette || "",
    lighting: manifest?.visual_bible.lighting || "",
    negativePrompt: manifest?.visual_bible.negative_prompt || "",
    exclusions: manifest?.visual_bible.exclusions ?? fallbackExclusions,
    characters: extractManifestRoster(manifest),
    settings: manifest?.visual_bible.settings || [],
    worldFacts: manifest?.visual_bible.world_facts || [],
    shots: normalizedShots,
  };
}

export const BlueprintView: React.FC<BlueprintViewProps> = ({
  project,
  onUpdated,
  onAskCoDirector,
}) => {
  const { slots } = useStudioConfig();
  const manifest = project.manifest;
  const analysis = project.analysis;
  const isMix = project.mode === "mix";
  const isVisualStyle = project.video_style === "visual";

  const serverDraftRef = useRef<BlueprintDraft>(
    draftFromManifest(
      manifest,
      project.exclusions ?? project.inputs.exclusions ?? [],
      project.composed_prompts
    )
  );
  const initial = serverDraftRef.current;

  const [concept, setConcept] = useState(initial.concept);
  const [style, setStyle] = useState(initial.style);
  const [palette, setPalette] = useState(initial.palette);
  const [lighting, setLighting] = useState(initial.lighting);
  const [negativePrompt, setNegativePrompt] = useState(initial.negativePrompt);
  const [exclusions, setExclusions] = useState<string[]>(initial.exclusions);
  const [roster, setRoster] = useState<EditableBandMember[]>(initial.characters);
  const [selectedRosterId, setSelectedRosterId] = useState<string>(
    initial.characters[0]?.id ?? ""
  );
  const [settings, setSettings] = useState<SetDesign[]>(initial.settings);
  const [worldFacts, setWorldFacts] = useState<WorldFact[]>(initial.worldFacts);
  const [shots, setShots] = useState<Shot[]>(initial.shots);

  const [showAutoTune, setShowAutoTune] = useState(false);
  const [showShots, setShowShots] = useState(false);
  const [showWorldLedger, setShowWorldLedger] = useState(false);
  const [saving, setSaving] = useState(false);
  const [approving, setApproving] = useState(false);
  const [replanning, setReplanning] = useState(false);
  const [startingAutopilot, setStartingAutopilot] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Per outfit: the shot chosen in its "Wear from" picker.
  const [outfitSwitchFrom, setOutfitSwitchFrom] = useState<Record<string, string>>({});
  // Any of these writes the blueprint; only one may run at a time (see handleSave).
  const blueprintBusy = replanning || saving || approving || startingAutopilot;
  // The plan this draft was built from. Sent with saves so the server refuses (409) to write
  // this draft over a newer plan, e.g. one made in another tab or queued ahead of this save.
  const planIdRef = useRef<string | null>(project.plan_id ?? null);

  const replaceDraft = (next: BlueprintDraft) => {
    serverDraftRef.current = next;
    setConcept(next.concept);
    setStyle(next.style);
    setPalette(next.palette);
    setLighting(next.lighting);
    setNegativePrompt(next.negativePrompt);
    setExclusions(next.exclusions);
    setRoster(next.characters);
    setSelectedRosterId((cur) =>
      next.characters.some((c) => c.id === cur) ? cur : (next.characters[0]?.id ?? "")
    );
    setSettings(next.settings);
    setWorldFacts(next.worldFacts);
    setShots(next.shots);
  };

  useEffect(() => {
    if (!manifest) return;
    const next = draftFromManifest(
      manifest,
      project.exclusions ?? project.inputs.exclusions ?? [],
      project.composed_prompts
    );
    const nextPlanId = project.plan_id ?? null;
    if (nextPlanId !== planIdRef.current) {
      // A different plan arrived from elsewhere: edits made against the old one would land on
      // unrelated shots, so start from the new plan instead of merging.
      const hadPlan = planIdRef.current !== null;
      planIdRef.current = nextPlanId;
      replaceDraft(next);
      if (hadPlan) {
        setNotice("The shot plan was redone; showing the new plan.");
      }
      return;
    }
    const prev = serverDraftRef.current;
    serverDraftRef.current = next;
    setConcept((l) => mergeField(l, prev.concept, next.concept));
    setStyle((l) => mergeField(l, prev.style, next.style));
    setPalette((l) => mergeField(l, prev.palette, next.palette));
    setLighting((l) => mergeField(l, prev.lighting, next.lighting));
    setNegativePrompt((l) => mergeField(l, prev.negativePrompt, next.negativePrompt));
    setExclusions((l) => mergeField(l, prev.exclusions, next.exclusions));
    setRoster((l) => mergeField(l, prev.characters, next.characters));
    setSettings((l) => mergeField(l, prev.settings, next.settings));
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
      <div className="max-w-3xl mx-auto bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-8 text-center text-sm text-[#A8A095]">
        No shot plan yet. Add your song in step 1 first.
      </div>
    );
  }

  const updateShot = <K extends keyof Shot>(shotId: string, field: K, value: Shot[K]) => {
    setShots((prev) => prev.map((s) => (s.id === shotId ? { ...s, [field]: value } : s)));
  };

  const primaryRosterMember = roster.find((m) => m.is_primary) ?? roster[0];
  const activeRosterMember =
    roster.find((m) => m.id === selectedRosterId) ?? primaryRosterMember;
  const charName = primaryRosterMember?.name ?? "";
  const wardrobe = primaryRosterMember?.wardrobe ?? [];
  const rosterOptions = roster.map((m) => ({ id: m.id, name: m.name || m.id }));

  const updateRosterMember = (memberId: string, patch: Partial<EditableBandMember>) => {
    setRoster((prev) => prev.map((m) => (m.id === memberId ? { ...m, ...patch } : m)));
  };

  const handleAddRosterMember = () => {
    if (roster.length >= MAX_ROSTER_MEMBERS) return;
    const existingIds = new Set(roster.map((m) => m.id));
    const nextIdx = roster.length + 1;
    const defaultRole =
      BAND_ROLE_PRESETS.find(
        (preset) => !roster.some((m) => m.name.toLowerCase() === preset.toLowerCase())
      ) ?? `Band Member ${nextIdx}`;
    const nextId = uniqueMemberId(defaultRole, existingIds);
    setRoster((prev) => [
      ...prev,
      {
        id: nextId,
        name: defaultRole,
        appearance: "",
        invariants: "",
        wardrobe: [],
        is_primary: prev.length === 0,
      },
    ]);
    setSelectedRosterId(nextId);
  };

  const handleSetPrimaryRosterMember = (memberId: string) => {
    setRoster((prev) => {
      const target = prev.find((m) => m.id === memberId);
      if (!target) return prev;
      return [
        { ...target, is_primary: true },
        ...prev.filter((m) => m.id !== memberId).map((m) => ({ ...m, is_primary: false })),
      ];
    });
  };

  const handleRemoveRosterMember = (memberId: string) => {
    if (roster.length <= 1) return;
    const remaining = roster.filter((m) => m.id !== memberId);
    if (remaining.length > 0 && !remaining.some((m) => m.is_primary)) {
      remaining[0] = { ...remaining[0], is_primary: true };
    }
    const nextPrimaryId =
      (remaining.find((m) => m.is_primary) ?? remaining[0])?.id ?? "";
    setRoster(remaining);
    if (selectedRosterId === memberId) {
      setSelectedRosterId(remaining[0]?.id ?? "");
    }
    setShots((prev) =>
      prev.map((s) => {
        const nextChars = (s.characters ?? []).filter((cid) => cid !== memberId);
        const showsSinger = s.type !== "broll";
        const repairedChars =
          nextChars.length === 0 && showsSinger && nextPrimaryId
            ? [nextPrimaryId]
            : nextChars;
        const hadSingers = (s.singers ?? []).length > 0;
        let nextSingers = (s.singers ?? []).filter((cid) => cid !== memberId);
        if (hadSingers && nextSingers.length === 0 && showsSinger && repairedChars[0]) {
          nextSingers = [repairedChars[0]];
        }
        return {
          ...s,
          characters: repairedChars,
          singers: nextSingers,
        };
      })
    );
  };

  const handleSave = async (): Promise<ProjectDetail | null> => {
    // A save sent during a re-plan queues behind it on the server and then writes this
    // pre-re-plan draft over the fresh plan (bible, outfits, and every shot it shares).
    if (replanning) return null;
    setError(null);
    setNotice(null);
    setSaving(true);
    try {
      const cleanedRoster = roster
        .map((m, idx) => ({
          id: m.id.trim(),
          name: m.name.trim() || m.id.trim(),
          appearance: m.appearance,
          invariants: m.invariants,
          wardrobe: m.wardrobe,
          is_primary: m.is_primary || (idx === 0 && !roster.some((r) => r.is_primary)),
        }))
        .filter((m) => m.id.length > 0);
      const primaryOut = cleanedRoster.find((m) => m.is_primary) ?? cleanedRoster[0];
      const updated = await api.updatePrompts(project.id, {
        visual_bible: {
          concept,
          style,
          palette,
          lighting,
          negative_prompt: negativePrompt,
          exclusions,
          ...(isVisualStyle || isMix || !primaryOut
            ? {}
            : {
                character_name: primaryOut.name,
                character_appearance: primaryOut.appearance,
                character_invariants: primaryOut.invariants,
                wardrobe: primaryOut.wardrobe,
                characters: cleanedRoster,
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
        base_plan_id: planIdRef.current ?? undefined,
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
            wardrobe: isVisualStyle || isMix ? undefined : s.wardrobe || undefined,
            ...(charsChanged ? { characters: chars } : {}),
            props: s.props ?? [],
            continuity: s.continuity ?? "cut",
            ...(baseShot === undefined || (s.plate_angle ?? null) !== (baseShot.plate_angle ?? null)
              ? { plate_angle: s.plate_angle ?? null }
              : {}),
            ...(baseShot === undefined || s.still_prompt !== baseShot.still_prompt
              ? { still_prompt: s.still_prompt }
              : {}),
            ...(baseShot === undefined || s.motion_prompt !== baseShot.motion_prompt
              ? { motion_prompt: s.motion_prompt }
              : {}),
          };
        }),
      });
      if (updated.manifest) {
        replaceDraft(
          draftFromManifest(
            updated.manifest,
            updated.exclusions ?? updated.inputs.exclusions ?? [],
            updated.composed_prompts
          )
        );
      }
      setNotice("Shot plan saved.");
      onUpdated(updated);
      return updated;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the shot plan");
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
      onUpdated(approved, "next");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not approve the shot plan");
    } finally {
      setApproving(false);
    }
  };

  const handleAutoFinishFromHere = async () => {
    const saved = await handleSave();
    if (!saved) return;
    setStartingAutopilot(true);
    try {
      const started = await api.startAutopilot(project.id, {
        draft: true,
        video_style: project.video_style,
        mode: project.mode,
      });
      onUpdated(started, "autopilot");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start Autopilot");
    } finally {
      setStartingAutopilot(false);
    }
  };

  const handleReplan = async () => {
    if (!window.confirm("Redo the whole shot plan? Your edits to shot descriptions will be lost.")) {
      return;
    }
    setError(null);
    setReplanning(true);
    try {
      const replanned = await api.planProject(project.id, true, undefined, undefined, {
        exclusions,
      });
      // Adopt the new plan id first so the manifest effect treats this as our own re-plan.
      planIdRef.current = replanned.plan_id ?? null;
      replaceDraft(
        draftFromManifest(
          replanned.manifest,
          replanned.exclusions ?? replanned.inputs.exclusions ?? []
        )
      );
      onUpdated(replanned);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Re-plan failed");
    } finally {
      setReplanning(false);
    }
  };

  const mf = analysis?.musical_features;
  const bqa = analysis?.broadcast_qa;
  const alignWarnings = analysis?.alignment_warnings ?? [];
  const cues = analysis?.cues;
  const setNames = settings.map((s) => s.name);
  const wardrobeIds = wardrobe.map((w) => w.id);
  const usage = outfitUsage(shots, wardrobeIds);
  const characterShots = shots.filter(showsCharacter);

  return (
    <div className="max-w-5xl mx-auto space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-[#F26430]">
            {isMix ? "Chapter Looks" : "Shot Plan"}
          </span>
          <h2 className="text-xl font-bold text-[#F4EFE6] mt-0.5">
            {isMix
              ? "The look of each chapter"
              : "The idea behind your video, and every shot"}
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={blueprintBusy}
            onClick={handleReplan}
            title="Throw this plan away and have the AI plan the shots again"
            className="px-3 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${replanning ? "animate-spin" : ""}`} />
            Plan again
          </button>
          <button
            type="button"
            disabled={blueprintBusy}
            onClick={handleSave}
            className="px-3 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <Save className="w-3.5 h-3.5 text-[#1FB6A6]" />
            {saving ? "Saving..." : "Save"}
          </button>
          <button
            type="button"
            disabled={blueprintBusy}
            onClick={handleAutoFinishFromHere}
            title="Skip the remaining reviews: the AI approves this plan and makes the rest of the video"
            className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#F0A500]/45 text-[#F8C85C] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <Zap className="w-3.5 h-3.5 text-[#F0A500]" />
            Let the AI finish
          </button>
          <button
            type="button"
            disabled={blueprintBusy}
            onClick={handleApproveAndContinue}
            className="px-5 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold shadow-lg shadow-[#F26430]/20 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            {approving ? "Approving..." : "Approve Shot Plan"}
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <PlanningProgress
        projectId={project.id}
        active={replanning}
        fallbackLabel="Redoing your shot plan..."
        showStages
        hint="Save and Approve are paused until the new plan arrives, so they can't overwrite it."
      />

      {error && (
        <div className="p-3.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
          {error}
        </div>
      )}
      {notice && (
        <div className="p-3.5 rounded-xl bg-[#1FB6A6]/12 border border-[#1FB6A6]/35 text-[#8EECE1] text-xs flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0 text-[#2DD4BF]" />
          {notice}
        </div>
      )}

      {/* Audio Intelligence & Expandable Auto-Tuned Pill */}
      {analysis && (
        <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-xl p-3.5 space-y-2.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-4 text-[#D8D1C6]">
              <span>
                <span className="text-[#8E877D]">Tempo:</span>{" "}
                <strong className="font-mono text-[#60A5FA]">{analysis.tempo_bpm.toFixed(1)} BPM</strong>
              </span>
              {mf?.key && (
                <span>
                  <span className="text-[#8E877D]">Key:</span>{" "}
                  <strong className="font-mono text-[#60A5FA]">
                    {mf.key}
                    {mf.camelot ? ` (${mf.camelot})` : ""}
                  </strong>
                </span>
              )}
              <span>
                <span className="text-[#8E877D]">Shots:</span>{" "}
                <strong className="text-[#F4EFE6]">{shots.length}</strong>{" "}
                <span className="text-[#8E877D]">({manifest.duration.toFixed(1)}s)</span>
              </span>
              {bqa && (
                <span>
                  <span className="text-[#8E877D]">Audio:</span>{" "}
                  <strong className="font-mono text-[#2DD4BF]">
                    {bqa.integrated_lufs.toFixed(1)} LUFS
                  </strong>
                  {bqa.splice_clicks.length > 0 && (
                    <span
                      className="text-[#A8A095]"
                      title={
                        "Short, sharp transients the click detector flagged. On rhythmic music " +
                        "these are usually hi-hats or percussion, not editing glitches. Listen " +
                        `around ${bqa.splice_clicks
                          .slice(0, 3)
                          .map((t) => `${t.toFixed(1)}s`)
                          .join(", ")} if you suspect a real click.`
                      }
                    >
                      {" "}
                      · {bqa.splice_clicks.length} possible clicks (often drum hits)
                    </span>
                  )}
                </span>
              )}
            </div>

            <button
              type="button"
              onClick={() => setShowAutoTune((prev) => !prev)}
              className="px-2.5 py-1 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[#6CE5D7] text-[11px] font-semibold cursor-pointer hover:bg-[#1FB6A6]/22 transition"
            >
              Auto-tuned ✓ {showAutoTune ? "▴" : "▾"}
            </button>
          </div>

          {showAutoTune && (
            <div className="pt-2.5 border-t border-[#2E2B26] flex flex-wrap gap-2 text-[11px] text-[#D8D1C6]">
              {cues?.first_lift != null && (
                <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
                  First Lift <span className="text-[#60A5FA] font-mono">{cues.first_lift.toFixed(1)}s</span>
                </span>
              )}
              {cues?.main_peak != null && (
                <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
                  Main Peak <span className="text-[#60A5FA] font-mono">{cues.main_peak.toFixed(1)}s</span>
                </span>
              )}
              {cues?.breakdown != null && (
                <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
                  Breakdown <span className="text-[#60A5FA] font-mono">{cues.breakdown.toFixed(1)}s</span>
                </span>
              )}
              {alignWarnings.length === 0 ? (
                <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26] text-[#2DD4BF]">
                  ✓ Lyric timing &amp; bar cuts aligned cleanly
                </span>
              ) : (
                alignWarnings.slice(0, 3).map((w, i) => (
                  <span
                    key={i}
                    className="px-2 py-0.5 rounded bg-[#F0A500]/12 border border-[#F0A500]/35 text-[#F8C85C]"
                  >
                    {w.detail}
                  </span>
                ))
              )}
            </div>
          )}
        </div>
      )}

      {slots.stageSummary?.(project, "prompts")}

      {/* 1-Page Director's Treatment Card */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-8 bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold text-[#F4EFE6]">The idea</h3>
            <span className="text-[11px] text-[#A8A095]">Click any text to edit it</span>
          </div>

          <div className="space-y-3 text-xs">
            <div>
              <label className="block text-[11px] text-[#A8A095] mb-1">Main idea</label>
              <textarea
                rows={2}
                value={concept}
                onChange={(e) => setConcept(e.target.value)}
                className="w-full p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] focus:outline-none focus:border-[#F0A500]"
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-[11px] text-[#A8A095] mb-1">
                  Camera &amp; Visual Style
                </label>
                <textarea
                  rows={2}
                  value={style}
                  onChange={(e) => setStyle(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] focus:outline-none focus:border-[#3B82F6] resize-y leading-relaxed"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#A8A095] mb-1">
                  Lighting &amp; Color Palette
                </label>
                <textarea
                  rows={2}
                  value={lighting}
                  onChange={(e) => setLighting(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] focus:outline-none focus:border-[#F0A500] resize-y leading-relaxed"
                />
              </div>
            </div>
          </div>
        </div>

        {/* Visual Anchors & Cast Invariants */}
        <div className="lg:col-span-4 bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-3.5 text-xs">
          <h3 className="text-sm font-bold text-[#F4EFE6]">Look &amp; colors</h3>
          <div>
            <label className="block text-[11px] text-[#A8A095] mb-1">Colors</label>
            <textarea
              rows={2}
              value={palette}
              onChange={(e) => setPalette(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6] resize-y leading-relaxed"
            />
          </div>
          {!isVisualStyle && !isMix && (
            <div className="p-3 rounded-xl bg-[#161412] border border-[#2E2B26] space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs font-bold text-[#F4EFE6]">
                  <Users className="w-3.5 h-3.5 text-[#2DD4BF]" />
                  Cast / Band Roster ({roster.length})
                </span>
                <button
                  type="button"
                  disabled={roster.length >= MAX_ROSTER_MEMBERS}
                  onClick={handleAddRosterMember}
                  className="px-2 py-0.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[10px] font-semibold text-[#E6DFD3] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
                >
                  <Plus className="w-3 h-3 text-[#2DD4BF]" /> Add Member
                </button>
              </div>
              <p className="text-[10px] text-[#A8A095]">
                Default ≤{RECOMMENDED_MAX_FRAME_MEMBERS} per frame (hard ceiling{" "}
                {MAX_FRAME_MEMBERS} in 1536×864 wide shots; larger collectives cut in subgroups).
              </p>
              <div className="flex flex-wrap gap-1">
                {roster.map((member, idx) => (
                  <button
                    key={member.id}
                    type="button"
                    onClick={() => setSelectedRosterId(member.id)}
                    className={`px-2 py-0.5 rounded-lg text-[10px] font-semibold inline-flex items-center gap-1 border cursor-pointer ${
                      activeRosterMember?.id === member.id
                        ? "bg-[#F26430]/20 text-[#FF936A] border-[#F26430]/50"
                        : "bg-[#12110F] text-[#E6DFD3] border-[#2E2B26]"
                    }`}
                  >
                    <span>
                      #{idx + 1} {member.name || member.id}
                    </span>
                    {member.is_primary && <Star className="w-2.5 h-2.5 text-[#2DD4BF]" />}
                  </button>
                ))}
              </div>
              {activeRosterMember && (
                <div className="space-y-2 pt-1.5 border-t border-[#2E2B26]">
                  <div className="flex items-center justify-between gap-2">
                    <input
                      type="text"
                      list={`oss-bible-role-${activeRosterMember.id}`}
                      value={activeRosterMember.name}
                      onChange={(e) =>
                        updateRosterMember(activeRosterMember.id, { name: e.target.value })
                      }
                      placeholder="Role / Name"
                      className="flex-1 px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                    />
                    <datalist id={`oss-bible-role-${activeRosterMember.id}`}>
                      {BAND_ROLE_PRESETS.map((preset) => (
                        <option key={preset} value={preset} />
                      ))}
                    </datalist>
                    {!activeRosterMember.is_primary && (
                      <button
                        type="button"
                        onClick={() => handleSetPrimaryRosterMember(activeRosterMember.id)}
                        className="px-2 py-1 rounded bg-[#26231F] text-[10px] text-[#6CE5D7] cursor-pointer"
                      >
                        Primary
                      </button>
                    )}
                    {roster.length > 1 && (
                      <button
                        type="button"
                        onClick={() => handleRemoveRosterMember(activeRosterMember.id)}
                        title="Remove member"
                        className="p-1 rounded text-[#A8A095] hover:text-[#F6A6A1] cursor-pointer"
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    )}
                  </div>
                  <textarea
                    rows={2}
                    value={activeRosterMember.appearance}
                    onChange={(e) =>
                      updateRosterMember(activeRosterMember.id, { appearance: e.target.value })
                    }
                    placeholder="Permanent appearance (face, hair, build)..."
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#6E685F] resize-y"
                  />
                  <textarea
                    rows={2}
                    value={activeRosterMember.invariants}
                    onChange={(e) =>
                      updateRosterMember(activeRosterMember.id, { invariants: e.target.value })
                    }
                    placeholder="Pinned details that never change (hair, jewelry, tattoo)..."
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#6E685F] resize-y"
                  />
                </div>
              )}
            </div>
          )}
          <div className="flex flex-wrap gap-1.5 pt-1 text-[11px] text-[#D8D1C6]">
            <span className="px-2.5 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#2DD4BF]">
              {settings.length} Set{settings.length === 1 ? "" : "s"}
            </span>
            <span className="px-2.5 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#60A5FA]">
              {shots.length} Shots
            </span>
            {!isVisualStyle && !isMix && (
              <span className="px-2.5 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#2DD4BF]">
                {wardrobe.length} Outfit{wardrobe.length === 1 ? "" : "s"}
              </span>
            )}
          </div>
          {!isVisualStyle && !isMix && wardrobe.length > 0 && (
            <div className="pt-2 border-t border-[#2E2B26] space-y-2">
              <div className="text-[11px] text-[#A8A095]">
                Outfits{charName ? ` · ${charName}` : ""}{" "}
                <span className="text-[#7D766D]">(in song order; changes only move forward)</span>
              </div>
              {usage.map((u, idx) => {
                const outfit = wardrobe.find((w) => w.id === u.id);
                const from = outfitSwitchFrom[u.id] ?? "";
                return (
                  <div
                    key={u.id}
                    className="p-2.5 rounded-lg bg-[#12110F] border border-[#2E2B26] space-y-1.5 text-[11px]"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-[#E6DFD3]" title={u.id}>
                        {friendlyName(u.id)}
                        {idx === 0 ? " (main outfit)" : ""}
                      </span>
                      {u.shotCount > 0 ? (
                        <span className="text-[#6CE5D7]">
                          {u.shotCount} shot{u.shotCount === 1 ? "" : "s"} · from{" "}
                          {u.firstShotId ? shotLabel(u.firstShotId) : "the start"}
                        </span>
                      ) : (
                        <span className="text-[#F0A500] font-semibold">Not used by any shot</span>
                      )}
                    </div>
                    {outfit?.description && (
                      <p className="text-[#A8A095] line-clamp-2" title={outfit.description}>
                        {outfit.description}
                      </p>
                    )}
                    {idx > 0 && characterShots.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        <label className="text-[#A8A095]" htmlFor={`outfit-from-${u.id}`}>
                          Wear it from
                        </label>
                        <select
                          id={`outfit-from-${u.id}`}
                          value={from}
                          onChange={(e) =>
                            setOutfitSwitchFrom((prev) => ({ ...prev, [u.id]: e.target.value }))
                          }
                          className="flex-1 min-w-[160px] px-2 py-1 rounded-lg bg-[#1D1B18] border border-[#2E2B26] text-[#E6DFD3]"
                        >
                          <option value="">choose a shot…</option>
                          {characterShots.map((s) => (
                            <option key={s.id} value={s.id}>
                              {shotLabel(s.id)} · {s.start.toFixed(0)}s{s.section ? ` · ${s.section}` : ""}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          disabled={!from || blueprintBusy}
                          onClick={() => {
                            setShots((prev) => applyOutfitFrom(prev, from, u.id, wardrobeIds));
                            setNotice(
                              `${friendlyName(u.id)} is now worn from ${shotLabel(from)} onward. Click Save to keep it.`
                            );
                          }}
                          className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] font-semibold cursor-pointer disabled:opacity-50"
                        >
                          Apply
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          <div className="pt-2 border-t border-[#2E2B26]">
            <ExclusionsInput
              variant="cinema"
              value={exclusions}
              onChange={setExclusions}
            />
          </div>
        </div>
      </div>

      {/* Collapsible Shot-by-Shot Breakdown & World-State Ledger */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setShowShots((prev) => !prev)}
            className="text-sm font-bold text-[#F4EFE6] inline-flex items-center gap-1.5 cursor-pointer"
          >
            {showShots ? <ChevronDown className="w-4 h-4 text-[#60A5FA]" /> : <ChevronRight className="w-4 h-4 text-[#60A5FA]" />}
            Every shot ({shots.length})
            <span className="text-xs font-normal text-[#A8A095]">— open to read or edit each shot</span>
          </button>

          <button
            type="button"
            onClick={() => setShowWorldLedger((prev) => !prev)}
            className="text-xs font-semibold text-[#2DD4BF] hover:text-[#6CE5D7] cursor-pointer"
          >
            {showWorldLedger ? "Hide" : "Show"} story facts ({worldFacts.length})
          </button>
        </div>

        {showWorldLedger && (
          <div className="p-3.5 rounded-xl bg-[#12110F] border border-[#2E2B26] space-y-2.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-[#E6DFD3]">
                World-State Facts (prevents contradictions across shots)
              </span>
              <button
                type="button"
                onClick={() =>
                  setWorldFacts((prev) => [
                    ...prev,
                    { entity: "", attribute: "", value: "", start_shot: 0, irreversible: false },
                  ])
                }
                className="text-[#2DD4BF] hover:text-[#6CE5D7] inline-flex items-center gap-1 cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5" /> Add Fact
              </button>
            </div>
            {worldFacts.map((fact, idx) => (
              <div key={idx} className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-center">
                <input
                  type="text"
                  value={fact.entity}
                  onChange={(e) =>
                    setWorldFacts((prev) =>
                      prev.map((f, i) => (i === idx ? { ...f, entity: e.target.value } : f))
                    )
                  }
                  placeholder="Entity (e.g. Rooftop)"
                  className="sm:col-span-3 px-2.5 py-1.5 rounded-lg bg-[#1D1B18] border border-[#2E2B26] text-[#F4EFE6]"
                />
                <input
                  type="text"
                  value={fact.attribute}
                  onChange={(e) =>
                    setWorldFacts((prev) =>
                      prev.map((f, i) => (i === idx ? { ...f, attribute: e.target.value } : f))
                    )
                  }
                  placeholder="Attribute (e.g. weather)"
                  className="sm:col-span-3 px-2.5 py-1.5 rounded-lg bg-[#1D1B18] border border-[#2E2B26] text-[#F4EFE6]"
                />
                <input
                  type="text"
                  value={fact.value}
                  onChange={(e) =>
                    setWorldFacts((prev) =>
                      prev.map((f, i) => (i === idx ? { ...f, value: e.target.value } : f))
                    )
                  }
                  placeholder="Value (e.g. steady rain)"
                  className="sm:col-span-5 px-2.5 py-1.5 rounded-lg bg-[#1D1B18] border border-[#2E2B26] text-[#F4EFE6]"
                />
                <button
                  type="button"
                  onClick={() => setWorldFacts((prev) => prev.filter((_, i) => i !== idx))}
                  className="sm:col-span-1 p-1.5 text-[#7D766D] hover:text-[#E5534B] cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        )}

        {showShots && (
          <div className="divide-y divide-[#2E2B26]">
            {shots.map((shot) => {
              const shotLyrics = resolveShotLyrics(shot, project.analysis);
              return (
              <div key={shot.id} className="py-3.5 space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-bold text-[#60A5FA]" title={shot.id}>
                      {shotLabel(shot.id)}
                    </span>
                    {isOpeningShot(shot, project.pipeline_settings?.opening_seconds ?? 8.0) && (
                      <span className="px-2 py-0.5 rounded-full bg-[#F26430]/15 border border-[#F26430]/40 text-[#FFB394] text-[10px] font-semibold">
                        Opening
                      </span>
                    )}
                    <span className="text-[#A8A095] font-mono">
                      {shot.start.toFixed(1)}s–{shot.end.toFixed(1)}s
                    </span>
                    {shot.section && (
                      <span className="px-2 py-0.5 rounded bg-[#26231F] text-[#E6DFD3] text-[10px]">
                        [{shot.section}]
                      </span>
                    )}
                    <select
                      value={shot.type}
                      onChange={(e) => updateShot(shot.id, "type", e.target.value as ShotType)}
                      className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                    >
                      {!isVisualStyle && !isMix && <option value="lipsync">lipsync</option>}
                      {!isVisualStyle && !isMix && <option value="performance">performance</option>}
                      <option value="broll">broll</option>
                    </select>
                    <select
                      value={shot.framing}
                      onChange={(e) => updateShot(shot.id, "framing", e.target.value as Framing)}
                      className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                    >
                      <option value="close_up">close_up</option>
                      <option value="medium_close">medium_close</option>
                      <option value="medium">medium</option>
                      <option value="wide">wide</option>
                    </select>
                    {setNames.length > 0 && (
                      <select
                        value={shot.setting}
                        onChange={(e) => updateShot(shot.id, "setting", e.target.value)}
                        className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                      >
                        {setNames.map((sn) => (
                          <option key={sn} value={sn}>
                            {sn}
                          </option>
                        ))}
                      </select>
                    )}
                    {!isVisualStyle && !isMix && wardrobeIds.length > 0 && showsCharacter(shot) && (
                      <select
                        value={shot.wardrobe ?? ""}
                        aria-label={`Outfit for ${shot.id}`}
                        onChange={(e) => updateShot(shot.id, "wardrobe", e.target.value || null)}
                        className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                      >
                        {!shot.wardrobe && <option value="">Outfit: auto</option>}
                        {wardrobeIds.map((wid) => (
                          <option key={wid} value={wid}>
                            {wid}
                          </option>
                        ))}
                      </select>
                    )}
                    <select
                      value={shot.continuity ?? "cut"}
                      onChange={(e) =>
                        updateShot(shot.id, "continuity", e.target.value as ContinuityMode)
                      }
                      className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                    >
                      <option value="cut">Cut</option>
                      <option value="reframe">Reframe</option>
                      <option value="continue">Continue seam</option>
                    </select>
                    <select
                      value={shot.plate_angle ?? ""}
                      aria-label={`Set angle for ${shot.id}`}
                      onChange={(e) =>
                        updateShot(
                          shot.id,
                          "plate_angle",
                          (e.target.value || null) as PlateAngle | null
                        )
                      }
                      className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
                    >
                      <option value="">Angle: Auto</option>
                      {PLATE_ANGLE_ORDER.map((angleOpt) => (
                        <option key={angleOpt} value={angleOpt}>
                          {PLATE_ANGLE_LABELS[angleOpt] || angleOpt}
                        </option>
                      ))}
                    </select>
                    {shot.sketch_image && (
                      <span className="px-2 py-0.5 rounded-md bg-[#163038] border border-[#2DD4BF]/40 text-[10px] font-semibold text-[#99F6E4]">
                        Sketch
                      </span>
                    )}
                    {formatRetryOverrideChips(shot.still?.retry_override).map((chip) => (
                      <span
                        key={chip}
                        className="px-2 py-0.5 rounded-md bg-[#F0A500]/15 border border-[#F0A500]/35 text-[10px] font-medium text-[#F8C85C]"
                      >
                        {chip}
                      </span>
                    ))}
                  </div>
                  {onAskCoDirector && (
                    <button
                      type="button"
                      onClick={() => onAskCoDirector(shot.id)}
                      className="px-2.5 py-1 rounded-lg bg-[#3B82F6]/12 border border-[#3B82F6]/35 text-[#93C5FD] hover:bg-[#3B82F6]/20 inline-flex items-center gap-1 cursor-pointer transition"
                    >
                      <Bot className="w-3 h-3" /> Ask the AI
                    </button>
                  )}
                </div>

                {shotLyrics && (
                  <div className="text-[11px] italic text-[#93C5FD] bg-[#3B82F6]/12 border border-[#3B82F6]/30 rounded-lg px-2.5 py-1">
                    &ldquo;{shotLyrics}&rdquo;
                  </div>
                )}

                <MentionTextarea
                  rows={2}
                  variant="cinema"
                  value={shot.still_prompt}
                  elements={storyElements}
                  bindings={{
                    characters: shot.characters ?? [],
                    props: shot.props ?? [],
                    setting: shot.setting,
                  }}
                  onChange={(nextText) => updateShot(shot.id, "still_prompt", nextText)}
                  onMentionSelect={({ element, nextBindings }) => {
                    setShots((prev) =>
                      prev.map((s) => {
                        if (s.id !== shot.id) return s;
                        const promoteMood =
                          element.kind === "character" &&
                          s.type === "broll" &&
                          !isVisualStyle &&
                          !isMix;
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
                  className="w-full p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3] focus:outline-none focus:border-[#F0A500]"
                />
                {((!isVisualStyle &&
                  !isMix &&
                  shot.type !== "broll" &&
                  (rosterOptions.length > 1 || (shot.characters && shot.characters.length > 0))) ||
                  (shot.props && shot.props.length > 0)) && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    {!isVisualStyle && !isMix && shot.type !== "broll" && (
                      <ShotCastPicker
                        characters={shot.characters ?? []}
                        singers={shot.singers ?? []}
                        roster={rosterOptions}
                        framing={shot.framing}
                        canEdit={true}
                        onChangeCharacters={(nextChars) => updateShot(shot.id, "characters", nextChars)}
                        onPromoteWide={() => updateShot(shot.id, "framing", "wide")}
                      />
                    )}
                    {(shot.props ?? []).map((pid) => (
                      <span
                        key={`prop-${pid}`}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#F0A500]/15 text-[#F8C85C] border border-[#F0A500]/35"
                      >
                        Prop: {pid}
                        <button
                          type="button"
                          onClick={() =>
                            updateShot(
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
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
