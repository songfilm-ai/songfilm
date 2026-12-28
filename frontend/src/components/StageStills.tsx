// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Image as ImageIcon,
  CheckCircle2,
  RotateCcw,
  Sparkles,
  ArrowLeftRight,
  ArrowRight,
  Layers,
  ChevronDown,
  ChevronUp,
  Lock,
  Bot,
  Pencil,
  Trash2,
  Upload,
  Users,
  X,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import {
  classifyPlateCandidate,
  isInternalSeedArtifact,
  orderedPlatePanels,
  orderedReferencePanels,
  validateSketchFile,
} from "../lib/continuityAssets";
import { referenceKeyFor } from "../lib/referenceTargets";
import { extractStoryElements, type ShotBindingState } from "../lib/storyMentions";
import {
  isTurnaroundGenerationAvailable,
  resolveLockedTurnaroundQc,
  resolveSinglePortraitUploadMode,
  shouldFallbackToDirectUpload,
} from "../lib/turnaroundQc";
import {
  formatRetryOverrideChips,
  getActiveAttempt,
  getEffectiveStillScene,
  getPrimaryCharacter,
  type DetectBandMembersResponse,
  type Manifest,
  type ProjectDetail,
  type ReferenceSeedMode,
  type Shot,
  type ShotType,
} from "../types";
import { BandPhotoModal } from "./BandPhotoModal";
import { useStudioConfig } from "../studio";
import { CoverageLintCard } from "./CoverageLintCard";
import { MentionTextarea } from "./MentionTextarea";
import { QCBadges, RunEventsDrawer } from "./QCBadges";
import { TurnaroundQcBadge } from "./TurnaroundQcBadge";
import { isOpeningShot } from "../lib/reviewQueue";

interface StageStillsProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail, advanceToVideos?: boolean) => void;
  onAskCoDirector?: (shotId: string) => void;
}

function parseReferenceCandidate(
  refPath: string,
  manifest: Manifest
): { character?: string; state?: string } {
  const filename = refPath.split("/").pop() || "";
  const match = filename.match(/^(.+)_(?:candidate_\d+|sheet)\.[a-z0-9]+$/i);
  if (!match) return {};
  const prefix = match[1];
  const entries = Object.entries(manifest.characters || {});
  if (entries.length > 0) {
    for (const [charId, char] of entries) {
      const states = [...char.wardrobe.map((w) => w.id), "base"];
      for (const st of states) {
        if (prefix.toLowerCase() === `${charId}_${st}`.toLowerCase()) {
          return {
            character: charId,
            state: char.wardrobe.some((w) => w.id === st) ? st : undefined,
          };
        }
      }
    }
    if (entries.length === 1) {
      const [charId, char] = entries[0];
      const found = char.wardrobe.find((w) => w.id.toLowerCase() === prefix.toLowerCase());
      if (found) return { character: charId, state: found.id };
    }
  } else {
    const primary = getPrimaryCharacter(manifest);
    const found = primary?.wardrobe.find((w) => w.id.toLowerCase() === prefix.toLowerCase());
    if (found) return { state: found.id };
  }
  return {};
}

export const StageStills: React.FC<StageStillsProps> = ({
  project,
  onUpdated,
  onAskCoDirector,
}) => {
  const { slots, features } = useStudioConfig();
  const [studioMediaConfigured, setStudioMediaConfigured] = useState<boolean | null>(
    features.allowDemoMode ? null : true
  );
  const canGenerateTurnaround = isTurnaroundGenerationAvailable(project, {
    allowDemoMode: features.allowDemoMode,
    studioMediaConfigured,
  });
  const manifest = project.manifest;
  const [showRefsDrawer, setShowRefsDrawer] = useState(false);
  const [skipPreflight, setSkipPreflight] = useState(true);
  const [selectedChapter, setSelectedChapter] = useState<string>("all");
  const [selectedCharacter, setSelectedCharacter] = useState<string>("");
  const [selectedWardrobe, setSelectedWardrobe] = useState<string>("");
  const [selectedSet, setSelectedSet] = useState<string>("");
  const [selectedPlateStyleRef, setSelectedPlateStyleRef] = useState<string>("auto");
  const [generatingStills, setGeneratingStills] = useState(false);
  const [uploadingRef, setUploadingRef] = useState(false);
  const [seedMode, setSeedMode] = useState<ReferenceSeedMode>(() =>
    canGenerateTurnaround ? "generate" : "direct"
  );
  const [detectingBand, setDetectingBand] = useState(false);
  const [bandDetection, setBandDetection] = useState<DetectBandMembersResponse | null>(null);
  const refPhotoInputRef = useRef<HTMLInputElement | null>(null);
  const bandPhotoInputRef = useRef<HTMLInputElement | null>(null);
  const userTouchedSeedModeRef = useRef(false);
  const mountedRef = useRef(true);
  const activeProjectIdRef = useRef(project.id);
  const refUploadReqIdRef = useRef(0);
  activeProjectIdRef.current = project.id;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!features.allowDemoMode) {
      setStudioMediaConfigured(true);
      return;
    }
    if (project.demo_mode) {
      setStudioMediaConfigured(false);
      return;
    }
    let canceled = false;
    const targetProjectId = project.id;
    api
      .getStudioSettings()
      .then((studio) => {
        if (canceled || activeProjectIdRef.current !== targetProjectId) return;
        const mediaUrl = String(
          studio.provider_configs?.[studio.media_engine_id]?.base_url ?? ""
        ).trim();
        setStudioMediaConfigured(Boolean(mediaUrl));
      })
      .catch(() => {
        if (canceled || activeProjectIdRef.current !== targetProjectId) return;
        setStudioMediaConfigured(false);
      });
    return () => {
      canceled = true;
    };
  }, [features.allowDemoMode, project.id, project.demo_mode]);
  const [generatingRefs, setGeneratingRefs] = useState(false);
  const [generatingPlates, setGeneratingPlates] = useState(false);
  const [turningSet, setTurningSet] = useState<string | null>(null);
  const [busyShotId, setBusyShotId] = useState<string | null>(null);
  const [approvingAll, setApprovingAll] = useState(false);
  const [rejectNotes, setRejectNotes] = useState<Record<string, string>>({});
  const [repairInstructions, setRepairInstructions] = useState<Record<string, string>>({});
  const [promptOverrides, setPromptOverrides] = useState<Record<string, string>>({});
  const [bindingOverrides, setBindingOverrides] = useState<Record<string, ShotBindingState>>({});
  const [typeOverrides, setTypeOverrides] = useState<Record<string, ShotType>>({});
  const [shotEditMode, setShotEditMode] = useState<Record<string, "edit" | "recreate" | null>>({});
  const [bulkUpdatingType, setBulkUpdatingType] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const storyElements = useMemo(() => extractStoryElements(manifest), [manifest]);

  // Poll project status while stills are generating so newly completed stills & QC badges appear live.
  useEffect(() => {
    if (!generatingStills) return;
    let canceled = false;
    let timer: number | null = null;
    const poll = async () => {
      try {
        const latest = await api.getProject(project.id);
        if (!canceled) onUpdated(latest, false);
      } catch {
        // Ignore transient poll errors while generation is running.
      } finally {
        if (!canceled) {
          timer = window.setTimeout(() => void poll(), 5000);
        }
      }
    };
    timer = window.setTimeout(() => void poll(), 5000);
    return () => {
      canceled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [generatingStills, project.id, onUpdated]);

  // Reset per-shot local draft state when switching projects so shot IDs (e.g. "s001") cannot leak.
  useEffect(() => {
    refUploadReqIdRef.current += 1;
    setRejectNotes({});
    setRepairInstructions({});
    setPromptOverrides({});
    setBindingOverrides({});
    setTypeOverrides({});
    setShotEditMode({});
    setUploadingRef(false);
    setError(null);
    userTouchedSeedModeRef.current = false;
    setSeedMode(canGenerateTurnaround ? "generate" : "direct");
  }, [project.id]);

  useEffect(() => {
    if (!userTouchedSeedModeRef.current) {
      setSeedMode(canGenerateTurnaround ? "generate" : "direct");
    }
  }, [canGenerateTurnaround]);

  if (!manifest) return null;

  const effectiveSeedMode: ReferenceSeedMode = canGenerateTurnaround ? seedMode : "direct";
  const isMixMode = (manifest.mode || project.mode) === "mix";
  const usesStillsOnly = Boolean(isMixMode && project.mix_config?.visual_source === "stills");
  const chapters = manifest.chapters || [];
  const isVisualStyle = project.video_style === "visual";
  const characterEntries = Object.entries(manifest.characters || {});
  const primaryCharacter = getPrimaryCharacter(manifest);
  const activeCharacter =
    (selectedCharacter && manifest.characters?.[selectedCharacter]) || primaryCharacter;
  const wardrobeStates = activeCharacter?.wardrobe || [];
  const activeRefKey = referenceKeyFor(
    wardrobeStates.map((w) => w.id),
    selectedWardrobe || null
  );
  const activeLockedRef = activeCharacter?.references?.[activeRefKey] ?? null;
  const activeRefPanels = orderedReferencePanels(activeLockedRef?.panels);
  const activeLockedQc = resolveLockedTurnaroundQc(activeLockedRef, project.turnaround_qc);
  const lockedRefCount =
    characterEntries.length > 0
      ? characterEntries.reduce(
          (sum, [, char]) => sum + Object.keys(char.references || {}).length,
          0
        )
      : Object.keys(primaryCharacter?.references || {}).length;
  const shots = manifest.shots;
  const visibleShots =
    isMixMode && selectedChapter !== "all"
      ? shots.filter((s) => s.chapter_id === selectedChapter)
      : shots;
  const hasAnyStills = shots.some((s) => s.still.attempts.length > 0);
  const generatedCount = shots.filter((s) => s.still.status !== "pending").length;
  const approvedCount = shots.filter((s) => project.still_approvals[s.id] === "approved").length;
  const allApproved = shots.length > 0 && approvedCount === shots.length;

  const handleGenerateAllStills = async () => {
    setError(null);
    setGeneratingStills(true);
    try {
      const updated = await api.generateStills(project.id, {
        skip_preflight: skipPreflight,
        chapters:
          isMixMode && selectedChapter !== "all" ? [selectedChapter] : undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate stills");
    } finally {
      setGeneratingStills(false);
    }
  };

  const handleGenerateRefs = async () => {
    setError(null);
    setGeneratingRefs(true);
    try {
      const updated = await api.generateReferences(project.id, {
        count: 2,
        character: selectedCharacter || undefined,
        state: selectedWardrobe || undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate reference sheets");
    } finally {
      setGeneratingRefs(false);
    }
  };

  const handleLockRef = async (imagePath: string) => {
    setError(null);
    const parsed = parseReferenceCandidate(imagePath, manifest);
    try {
      const updated = await api.lockReference(project.id, {
        image_path: imagePath,
        character: parsed.character || selectedCharacter || undefined,
        state: parsed.state || selectedWardrobe || undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to lock reference sheet");
    }
  };

  const handleUploadRef = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const targetProjectId = project.id;
    const reqId = ++refUploadReqIdRef.current;
    const isStale = () =>
      !mountedRef.current ||
      activeProjectIdRef.current !== targetProjectId ||
      refUploadReqIdRef.current !== reqId;
    const charArg = selectedCharacter || undefined;
    const stateArg = selectedWardrobe || undefined;
    setError(null);
    setUploadingRef(true);
    try {
      const uploadMode = resolveSinglePortraitUploadMode(canGenerateTurnaround, effectiveSeedMode);
      let updated: ProjectDetail;
      if (uploadMode === "generate") {
        try {
          updated = await api.synthesizeCharacterTurnaround(targetProjectId, [file], {
            character: charArg,
            state: stateArg,
            mode: "generate",
            preserve_uploaded_angles: true,
            lock: true,
          });
        } catch (synthErr) {
          if (isStale()) return;
          if (!shouldFallbackToDirectUpload(synthErr)) {
            throw synthErr;
          }
          updated = await api.uploadReference(targetProjectId, file, {
            character: charArg,
            state: stateArg,
            single: true,
          });
        }
      } else {
        updated = await api.uploadReference(targetProjectId, file, {
          character: charArg,
          state: stateArg,
          single: true,
        });
      }
      if (isStale()) return;
      onUpdated(updated, false);
    } catch (err) {
      if (!isStale()) {
        setError(err instanceof Error ? err.message : "Failed to upload reference photo");
      }
    } finally {
      if (!isStale()) {
        setUploadingRef(false);
      }
    }
  };

  const handleUploadBandPhoto = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setError(null);
    setDetectingBand(true);
    try {
      const detected = await api.detectBandMembers(project.id, file);
      setBandDetection(detected);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to detect band members in photo");
    } finally {
      setDetectingBand(false);
    }
  };

  const styleRefs = project.inputs.style_references ?? [];
  const effectivePlateStyleRef =
    selectedPlateStyleRef === "auto" ||
    selectedPlateStyleRef === "none" ||
    styleRefs.includes(selectedPlateStyleRef)
      ? selectedPlateStyleRef
      : "auto";

  const handleGeneratePlates = async () => {
    setError(null);
    setGeneratingPlates(true);
    try {
      const updated = await api.generatePlates(project.id, {
        count: 1,
        set_name: selectedSet || undefined,
        use_style_ref: effectivePlateStyleRef !== "none",
        style_ref_path:
          effectivePlateStyleRef !== "auto" && effectivePlateStyleRef !== "none"
            ? effectivePlateStyleRef
            : undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate set plates");
    } finally {
      setGeneratingPlates(false);
    }
  };

  const handleLockPlate = async (imagePath: string, setName: string) => {
    setError(null);
    try {
      const updated = await api.lockPlate(project.id, {
        image_path: imagePath,
        set_name: setName,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to lock plate");
    }
  };

  const handleGeneratePlateTurnaround = async (setName: string) => {
    setError(null);
    setTurningSet(setName);
    try {
      const updated = await api.generatePlateTurnaround(project.id, setName, {
        count: 1,
        lock: true,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : `Failed to generate 4-view turnaround for ${setName}`
      );
    } finally {
      setTurningSet(null);
    }
  };

  const handleUploadShotSketch = async (shotId: string, file: File) => {
    const check = validateSketchFile(file);
    if (!check.ok) {
      setError(check.error);
      return;
    }
    setError(null);
    setBusyShotId(shotId);
    try {
      const updated = await api.uploadShotSketch(project.id, shotId, file);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to attach rough sketch for ${shotId}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleClearShotSketch = async (shotId: string) => {
    setError(null);
    setBusyShotId(shotId);
    try {
      const updated = await api.clearShotSketch(project.id, shotId);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to remove rough sketch for ${shotId}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleApproveShot = async (shotId: string) => {
    setError(null);
    setBusyShotId(shotId);
    try {
      const updated = await api.reviewStill(project.id, shotId, { decision: "approve" });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to approve ${shotId}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const isLipsyncStyle = project.video_style === "lipsync" && !isMixMode;

  const persistShotBindingsIfDirty = async (shot: Shot): Promise<ProjectDetail | null> => {
    const ov = bindingOverrides[shot.id];
    const nextType = typeOverrides[shot.id];
    const typeChanged =
      !isMixMode &&
      !isVisualStyle &&
      shot.type === "broll" &&
      Boolean(nextType && nextType !== shot.type);
    const bindingsChanged = Boolean(
      ov &&
        (ov.setting !== shot.setting ||
          ov.characters.length !== (shot.characters ?? []).length ||
          ov.characters.some((c, idx) => c !== (shot.characters ?? [])[idx]) ||
          ov.props.length !== (shot.props ?? []).length ||
          ov.props.some((p, idx) => p !== (shot.props ?? [])[idx]))
    );
    if (!bindingsChanged && !typeChanged) return null;
    const saved = await api.updatePrompts(project.id, {
      shots: [
        {
          id: shot.id,
          ...(typeChanged && nextType ? { type: nextType } : {}),
          ...(ov
            ? {
                characters: ov.characters,
                props: ov.props,
                setting: ov.setting,
              }
            : {}),
        },
      ],
    });
    onUpdated(saved, false);
    return saved;
  };

  const handleToggleShotType = async (shot: Shot) => {
    if (!isLipsyncStyle || generatingStills || bulkUpdatingType) return;
    const nextType: ShotType =
      shot.type === "lipsync"
        ? "performance"
        : shot.type === "broll"
          ? (shot.lyrics || "").trim()
            ? "lipsync"
            : "performance"
          : "lipsync";
    setError(null);
    setBusyShotId(shot.id);
    try {
      const updated = await api.updatePrompts(project.id, {
        shots: [{ id: shot.id, type: nextType }],
      });
      setTypeOverrides((prev) => {
        if (!(shot.id in prev)) return prev;
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to update shot type for ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const bulkPerformanceToSingingTargets = isLipsyncStyle
    ? visibleShots.filter((s) => s.type === "performance")
    : [];

  const handleBulkSetPerformanceToSinging = async () => {
    if (!isLipsyncStyle || bulkUpdatingType || generatingStills) return;
    if (bulkPerformanceToSingingTargets.length === 0) return;
    setError(null);
    setBulkUpdatingType(true);
    try {
      const switchedIds = new Set(bulkPerformanceToSingingTargets.map((s) => s.id));
      const updated = await api.updatePrompts(project.id, {
        shots: bulkPerformanceToSingingTargets.map((s) => ({
          id: s.id,
          type: "lipsync" as ShotType,
        })),
      });
      setTypeOverrides((prev) => {
        let changed = false;
        const next = { ...prev };
        for (const sid of switchedIds) {
          if (sid in next) {
            delete next[sid];
            changed = true;
          }
        }
        return changed ? next : prev;
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to switch shots to Singing");
    } finally {
      setBulkUpdatingType(false);
    }
  };

  const handleRepairShot = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      const effectivePrompt = getEffectiveStillScene(shot, project.composed_prompts).trim();
      const rawOverride = promptOverrides[shot.id]?.trim();
      const promptOverride =
        rawOverride && rawOverride !== effectivePrompt ? rawOverride : undefined;
      await persistShotBindingsIfDirty(shot);
      const updated = await api.repairStill(project.id, shot.id, {
        instruction: (repairInstructions[shot.id] || "").trim(),
        prompt_override: promptOverride,
      });
      setShotEditMode((prev) => ({ ...prev, [shot.id]: null }));
      setBindingOverrides((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setTypeOverrides((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setPromptOverrides((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setRepairInstructions((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setRejectNotes((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to edit frame for ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleRejectShot = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      const effectivePrompt = getEffectiveStillScene(shot, project.composed_prompts).trim();
      const rawOverride = promptOverrides[shot.id]?.trim();
      const promptOverride =
        rawOverride && rawOverride !== effectivePrompt ? rawOverride : undefined;
      await persistShotBindingsIfDirty(shot);
      const updated = await api.reviewStill(project.id, shot.id, {
        decision: "reject",
        note: rejectNotes[shot.id] || "Regenerate still with improved framing and lighting.",
        prompt_override: promptOverride,
        regenerate_now: true,
      });
      setShotEditMode((prev) => ({ ...prev, [shot.id]: null }));
      setBindingOverrides((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setTypeOverrides((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setPromptOverrides((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setRepairInstructions((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      setRejectNotes((prev) => {
        const next = { ...prev };
        delete next[shot.id];
        return next;
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to regenerate ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleApproveAllAndAdvance = async () => {
    setError(null);
    setApprovingAll(true);
    try {
      const targetChapters =
        isMixMode && selectedChapter !== "all" ? [selectedChapter] : undefined;
      const updated = await api.approveAllStills(project.id, targetChapters);
      const canAdvance =
        !targetChapters &&
        (updated.stage === "video_prompts_review" ||
          updated.stage === "videos_review" ||
          updated.stage === "assembled");
      if (!targetChapters && !canAdvance) {
        setError(
          "Some shots still do not have passing stills. Generate or review remaining stills before advancing."
        );
      }
      onUpdated(updated, canAdvance);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to approve all stills");
    } finally {
      setApprovingAll(false);
    }
  };

  return (
    <div className="max-w-6xl mx-auto space-y-6">
      {/* Header Card */}
      <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-amber-400">
            Stage 3 · Generate &amp; Review {usesStillsOnly ? "Hero Stills" : "Shot Stills"}
          </span>
          <h2 className="text-xl font-bold text-white mt-0.5">
            {usesStillsOnly
              ? `Hero Stills Generation & Review (${generatedCount}/${shots.length} rendered · ${approvedCount} approved)`
              : `First-Frame Stills Generation & Shot Review (${generatedCount}/${shots.length} rendered · ${approvedCount} approved)`}
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            {usesStillsOnly
              ? "In Hero Stills mix mode, mvdirector animates each approved still with subpixel camera drift and beat-synced pulse during assembly."
              : "mvdirector generates and quality-checks each shot's first-frame still. Review each still below—approve shots you like or send any shot back with direction to regenerate."}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 shrink-0">
          {isMixMode && chapters.length > 0 && (
            <select
              value={selectedChapter}
              onChange={(e) => setSelectedChapter(e.target.value)}
              aria-label="Filter by mix chapter"
              className="px-3 py-2 rounded-xl bg-slate-950 border border-slate-800 text-xs text-slate-200"
            >
              <option value="all">All Chapters ({chapters.length})</option>
              {chapters.map((ch) => (
                <option key={ch.id} value={ch.id}>
                  {ch.id}: {ch.title}
                </option>
              ))}
            </select>
          )}

          <button
            type="button"
            disabled={generatingStills}
            onClick={handleGenerateAllStills}
            className="px-4 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold shadow flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            <Sparkles className="w-4 h-4" />
            {generatingStills
              ? "Generating Stills..."
              : selectedChapter !== "all"
                ? `Generate ${selectedChapter} Stills`
                : hasAnyStills
                  ? "Run Pending Stills"
                  : "Generate All Stills"}
          </button>

          {hasAnyStills &&
            isLipsyncStyle &&
            bulkPerformanceToSingingTargets.length > 0 && (
              <button
                type="button"
                disabled={bulkUpdatingType || generatingStills}
                onClick={() => void handleBulkSetPerformanceToSinging()}
                title="Switch eligible visible Performance shots to Singing (keeps existing still approvals)"
                className="px-3.5 py-2.5 rounded-xl bg-sky-600/20 hover:bg-sky-600/30 border border-sky-500/40 text-sky-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
              >
                <ArrowLeftRight className="w-3.5 h-3.5" />
                {bulkUpdatingType
                  ? "Updating…"
                  : `Set Performance → Singing (${bulkPerformanceToSingingTargets.length})`}
              </button>
            )}

          {hasAnyStills && (
            <button
              type="button"
              disabled={approvingAll}
              onClick={handleApproveAllAndAdvance}
              className="px-5 py-2.5 rounded-xl bg-gradient-to-r from-emerald-600 to-teal-600 hover:from-emerald-500 hover:to-teal-500 text-white text-xs font-bold shadow-lg flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
            >
              {approvingAll ? (
                "Approving..."
              ) : selectedChapter !== "all" ? (
                <>
                  Approve {selectedChapter} Stills <CheckCircle2 className="w-4 h-4" />
                </>
              ) : allApproved ? (
                <>
                  {usesStillsOnly ? "Proceed to Final Cut" : "Proceed to Video Prompts"}{" "}
                  <ArrowRight className="w-4 h-4" />
                </>
              ) : (
                <>
                  {usesStillsOnly
                    ? "Approve All Stills & Assemble"
                    : "Approve All Stills & Proceed"}{" "}
                  <ArrowRight className="w-4 h-4" />
                </>
              )}
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">
          {error}
        </div>
      )}

      <CoverageLintCard
        project={project}
        onUpdated={(updated) => onUpdated(updated, false)}
        disabled={generatingStills}
      />

      {slots.stageSummary?.(project, "stills")}

      <RunEventsDrawer events={project.last_events} />

      {/* Optional Reference Sheet & Set Plates Drawer */}
      <div className="bg-slate-900/70 border border-slate-800 rounded-2xl overflow-hidden">
        <div
          onClick={() => setShowRefsDrawer(!showRefsDrawer)}
          className="px-4 sm:px-5 py-3.5 flex flex-wrap items-center justify-between gap-2 cursor-pointer hover:bg-slate-800/40 transition"
        >
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <Layers className="w-4 h-4 text-indigo-400 shrink-0" />
            <span className="text-xs font-bold text-white">
              {isVisualStyle
                ? "Optional Pre-Stills Assets: Set Plates"
                : "Optional Pre-Stills Assets: Character Reference Sheets & Set Plates"}
            </span>
            {!isVisualStyle && (
              <span className="text-[11px] text-slate-400">
                ({lockedRefCount} reference {lockedRefCount === 1 ? "sheet" : "sheets"} locked)
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2 sm:gap-3">
            <label
              onClick={(e) => e.stopPropagation()}
              className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer"
            >
              <input
                type="checkbox"
                checked={skipPreflight}
                onChange={(e) => setSkipPreflight(e.target.checked)}
                className="rounded border-slate-700 text-indigo-600 shrink-0"
              />
              <span>
                Auto-resolve missing reference preflight (
                <code className="font-mono text-indigo-300">skip_preflight</code>)
              </span>
            </label>
            {showRefsDrawer ? (
              <ChevronUp className="w-4 h-4 text-slate-400" />
            ) : (
              <ChevronDown className="w-4 h-4 text-slate-400" />
            )}
          </div>
        </div>

        {showRefsDrawer && (
          <div
            className={`p-5 border-t border-slate-800 grid grid-cols-1 ${
              isVisualStyle ? "" : "lg:grid-cols-2"
            } gap-6 bg-slate-950/50`}
          >
            {/* Character Reference Sheets */}
            {!isVisualStyle && (
              <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h4 className="text-xs font-bold text-white">
                    4-Panel Character Reference Sheets (
                    <code className="font-mono text-indigo-300 text-[11px]">mvd reference</code>)
                  </h4>
                  <p className="text-[11px] text-slate-400">
                    Locks front, profile, 3/4, and macro face panels for identity consistency.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {characterEntries.length > 1 && (
                    <select
                      value={selectedCharacter}
                      onChange={(e) => {
                        setSelectedCharacter(e.target.value);
                        setSelectedWardrobe("");
                      }}
                      className="px-2.5 py-1.5 bg-slate-900 border border-slate-700 rounded-lg text-xs text-slate-200"
                    >
                      <option value="">Primary Performer</option>
                      {characterEntries.map(([cid, char]) => (
                        <option key={cid} value={cid}>
                          {char.name || cid} ({cid})
                        </option>
                      ))}
                    </select>
                  )}
                  {wardrobeStates.length > 0 && (
                    <select
                      value={selectedWardrobe}
                      onChange={(e) => setSelectedWardrobe(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-900 border border-slate-700 rounded-lg text-xs text-slate-200"
                    >
                      <option value="">Base / Default Wardrobe</option>
                      {wardrobeStates.map((w) => (
                        <option key={w.id} value={w.id}>
                          {w.id}
                        </option>
                      ))}
                    </select>
                  )}
                  <input
                    ref={refPhotoInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    onChange={handleUploadRef}
                    className="hidden"
                  />
                  <input
                    ref={bandPhotoInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    onChange={handleUploadBandPhoto}
                    className="hidden"
                  />
                  <button
                    type="button"
                    disabled={generatingRefs || uploadingRef || detectingBand}
                    onClick={() => bandPhotoInputRef.current?.click()}
                    className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <Users className="w-3.5 h-3.5 text-amber-400" />
                    {detectingBand ? "Detecting..." : "Split Band Photo"}
                  </button>
                  <button
                    type="button"
                    disabled={generatingRefs || uploadingRef || detectingBand}
                    onClick={() => refPhotoInputRef.current?.click()}
                    title={
                      effectiveSeedMode === "generate"
                        ? "Upload a portrait to synthesize and lock a 4-panel turnaround sheet"
                        : "Upload a portrait and lock it directly as the character reference"
                    }
                    className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <Upload className="w-3.5 h-3.5 text-teal-400" />
                    {uploadingRef
                      ? effectiveSeedMode === "generate"
                        ? "Synthesizing..."
                        : "Uploading..."
                      : effectiveSeedMode === "generate"
                        ? "Upload Photo (4-Panel)"
                        : "Upload Photo (Direct)"}
                  </button>
                  {canGenerateTurnaround && (
                    <select
                      aria-label="Portrait upload mode"
                      title="Choose whether uploaded portraits synthesize a 4-panel turnaround sheet or lock directly"
                      value={effectiveSeedMode}
                      disabled={generatingRefs || uploadingRef || detectingBand}
                      onChange={(e) => {
                        userTouchedSeedModeRef.current = true;
                        setSeedMode(e.target.value as ReferenceSeedMode);
                      }}
                      className="px-2 py-1.5 bg-slate-900 border border-slate-700 rounded-lg text-[11px] text-slate-200"
                    >
                      <option value="generate">Auto 4-Panel</option>
                      <option value="direct">Direct Lock</option>
                    </select>
                  )}
                  <button
                    type="button"
                    disabled={generatingRefs || uploadingRef || detectingBand}
                    onClick={handleGenerateRefs}
                    className="px-3 py-1.5 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/30 text-indigo-300 text-xs font-semibold cursor-pointer disabled:opacity-50"
                  >
                    {generatingRefs ? "Generating..." : "Generate Candidates"}
                  </button>
                </div>
              </div>

              {activeLockedRef && (activeLockedRef.sheet || activeRefPanels.length > 0) && (
                <div
                  data-testid="stage-stills-locked-turnaround"
                  className="p-3 rounded-xl bg-slate-900 border border-teal-500/35 space-y-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-teal-300 inline-flex items-center gap-1.5">
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        Locked Turnaround ({activeCharacter?.name || "Primary"} ·{" "}
                        {activeRefKey || "base"})
                      </span>
                      {activeLockedQc && (
                        <TurnaroundQcBadge
                          qc={activeLockedQc}
                          testId="stage-stills-turnaround-qc-badge"
                        />
                      )}
                    </div>
                    {activeLockedRef.sheet && (
                      <span className="text-[10px] font-mono text-slate-400 truncate">
                        {activeLockedRef.sheet}
                      </span>
                    )}
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-6 gap-2">
                    {activeLockedRef.sheet && (
                      <div className="col-span-2 rounded-lg overflow-hidden border border-slate-800 bg-slate-950 flex flex-col">
                        <img
                          src={projectFileUrl(
                            project.id,
                            activeLockedRef.sheet,
                            project.updated_at
                          )}
                          alt="Locked turnaround sheet"
                          className="w-full flex-1 min-h-[96px] aspect-video object-contain"
                        />
                        <div className="px-1.5 py-0.5 text-[9px] text-slate-400 font-medium">
                          Composite Sheet
                        </div>
                      </div>
                    )}
                    {activeRefPanels.map((panel) => (
                      <div
                        key={panel.angle}
                        className="rounded-lg overflow-hidden border border-slate-800 bg-slate-950 flex flex-col"
                      >
                        <img
                          src={projectFileUrl(project.id, panel.path, project.updated_at)}
                          alt={`${panel.label} panel`}
                          className="w-full aspect-[3/4] object-contain"
                        />
                        <div className="px-1.5 py-0.5 text-[9px] text-slate-200 font-medium truncate">
                          {panel.label}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {project.reference_candidates.length > 0 && (
                <div className="grid grid-cols-2 gap-3">
                  {project.reference_candidates
                    .filter(
                      (p) => !isInternalSeedArtifact(p) && (p.includes("candidate") || p.includes("sheet"))
                    )
                    .slice(0, 8)
                    .map((cand) => {
                      const parsed = parseReferenceCandidate(cand, manifest);
                      const tagParts = [parsed.character, parsed.state].filter(Boolean);
                      const candQc = project.turnaround_qc?.[cand];
                      return (
                        <div
                          key={cand}
                          className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden"
                        >
                          <div className="relative bg-slate-950">
                            <img
                              src={projectFileUrl(project.id, cand, project.updated_at)}
                              alt={cand}
                              className="w-full h-28 object-contain"
                            />
                            {candQc && (
                              <div className="absolute top-1.5 right-1.5">
                                <TurnaroundQcBadge qc={candQc} />
                              </div>
                            )}
                          </div>
                          <div className="p-2 flex items-center justify-between gap-1">
                            <span className="text-[10px] text-slate-400 truncate">
                              {cand.split("/").pop()}
                              {tagParts.length > 0 ? ` (${tagParts.join(" · ")})` : ""}
                            </span>
                            {cand.includes("candidate") && (
                              <button
                                type="button"
                                onClick={() => handleLockRef(cand)}
                                className="px-2 py-1 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-[10px] font-semibold flex items-center gap-1 cursor-pointer shrink-0"
                              >
                                <Lock className="w-2.5 h-2.5" /> Lock
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                </div>
              )}
              </div>
            )}

            {/* Set Plates */}
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h4 className="text-xs font-bold text-white">
                    Empty Location Set Plates (
                    <code className="font-mono text-fuchsia-300 text-[11px]">mvd plates</code>)
                  </h4>
                  <p className="text-[11px] text-slate-400">
                    Locks empty background plates for visual bible settings.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {manifest.visual_bible.settings.length > 0 && (
                    <select
                      value={selectedSet}
                      onChange={(e) => setSelectedSet(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-900 border border-slate-700 rounded-lg text-xs text-slate-200 max-w-[160px]"
                    >
                      <option value="">All Sets</option>
                      {manifest.visual_bible.settings.map((s) => (
                        <option key={s.name} value={s.name}>
                          {s.name}
                        </option>
                      ))}
                    </select>
                  )}
                  {styleRefs.length > 0 && (
                    <select
                      value={effectivePlateStyleRef}
                      onChange={(e) => setSelectedPlateStyleRef(e.target.value)}
                      title="Style reference image used to seed set plate generation"
                      className="px-2.5 py-1.5 bg-slate-900 border border-slate-700 rounded-lg text-xs text-slate-200 max-w-[170px]"
                    >
                      <option value="auto">Style Ref: Primary (#1)</option>
                      {styleRefs.map((refPath, idx) => (
                        <option key={refPath} value={refPath}>
                          Style Ref #{idx + 1}
                        </option>
                      ))}
                      <option value="none">No Style Ref (text only)</option>
                    </select>
                  )}
                  <button
                    type="button"
                    disabled={generatingPlates}
                    onClick={handleGeneratePlates}
                    className="px-3 py-1.5 rounded-lg bg-fuchsia-600/20 hover:bg-fuchsia-600/30 border border-fuchsia-500/30 text-fuchsia-300 text-xs font-semibold cursor-pointer disabled:opacity-50"
                  >
                    {generatingPlates ? "Generating..." : "Generate Set Plates"}
                  </button>
                </div>
              </div>

              {manifest.visual_bible.settings.length > 0 && (
                <div className="space-y-2">
                  {manifest.visual_bible.settings.map((s) => {
                    const panels = orderedPlatePanels(s.panels);
                    return (
                      <div
                        key={s.name}
                        className="p-2.5 rounded-xl bg-slate-900 border border-slate-800 space-y-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[11px] font-semibold text-slate-200">{s.name}</span>
                          <button
                            type="button"
                            disabled={Boolean(turningSet) || !s.plate}
                            onClick={() => void handleGeneratePlateTurnaround(s.name)}
                            title={
                              !s.plate
                                ? "Lock a primary set plate first"
                                : "Generate 4-view location turnaround (wide, reverse, side, detail)"
                            }
                            className="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-teal-300 text-[10px] font-semibold cursor-pointer disabled:opacity-45"
                          >
                            {turningSet === s.name
                              ? "Generating 4-View..."
                              : "Generate 4-View Turnaround"}
                          </button>
                        </div>
                        {panels.length > 0 && (
                          <div className="grid grid-cols-4 gap-1.5">
                            {panels.map((panel) => (
                              <div
                                key={panel.angle}
                                className="rounded overflow-hidden border border-slate-700 bg-slate-950"
                              >
                                <img
                                  src={projectFileUrl(project.id, panel.path, project.updated_at)}
                                  alt={`${s.name} ${panel.label}`}
                                  className="w-full h-14 object-cover"
                                />
                                <div className="px-1 py-0.5 text-[9px] text-teal-300 truncate">
                                  {panel.angle}
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              {project.plate_candidates.length > 0 && (
                <div className="grid grid-cols-2 gap-3">
                  {project.plate_candidates.slice(0, 8).map((platePath) => {
                    const info = classifyPlateCandidate(
                      platePath,
                      manifest.visual_bible.settings
                    );
                    const matchedSet = info.setName;
                    return (
                      <div
                        key={platePath}
                        className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden"
                      >
                        <img
                          src={projectFileUrl(project.id, platePath, project.updated_at)}
                          alt={platePath}
                          className="w-full h-28 object-cover"
                        />
                        <div className="p-2 flex items-center justify-between gap-1">
                          <span
                            className="text-[10px] text-slate-400 truncate"
                            title={`${platePath.split("/").pop()} -> ${matchedSet}`}
                          >
                            {matchedSet} · {platePath.split("/").pop()}
                          </span>
                          {info.lockableSingle && platePath.includes("candidate") && (
                            <button
                              type="button"
                              onClick={() => handleLockPlate(platePath, matchedSet)}
                              className="px-2 py-1 rounded bg-fuchsia-600 hover:bg-fuchsia-500 text-white text-[10px] font-semibold flex items-center gap-1 cursor-pointer shrink-0"
                            >
                              <Lock className="w-2.5 h-2.5" /> Lock Plate
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Shot Stills Grid */}
      {!hasAnyStills ? (
        <div className="bg-slate-900/60 border border-dashed border-slate-800 rounded-2xl p-12 text-center space-y-3">
          <ImageIcon className="w-10 h-10 text-indigo-400 mx-auto" />
          <h3 className="text-base font-bold text-white">Ready to Render First-Frame Stills</h3>
          <p className="text-xs text-slate-400 max-w-md mx-auto">
            Click &ldquo;Generate All Stills&rdquo; to call{" "}
            <code className="font-mono text-indigo-300">mvdirector.api.generate</code> for all{" "}
            {shots.length} shots and run automated image quality gates.
          </p>
          <button
            type="button"
            disabled={generatingStills}
            onClick={handleGenerateAllStills}
            className="px-6 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold shadow-lg inline-flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            <Sparkles className="w-4 h-4" />
            {generatingStills ? "Generating Stills..." : "Generate All Stills Now"}
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {visibleShots.map((shot) => {
            const attempt = getActiveAttempt(shot.still);
            const effectivePrompt = getEffectiveStillScene(shot, project.composed_prompts);
            const approval = project.still_approvals[shot.id] || "pending";
            const isBusy = busyShotId === shot.id;
            const editMode = shotEditMode[shot.id] ?? null;
            const activeBindings: ShotBindingState = bindingOverrides[shot.id] ?? {
              characters: shot.characters ?? [],
              props: shot.props ?? [],
              setting: shot.setting,
            };

            return (
              <div
                key={shot.id}
                className={`bg-slate-900/90 border rounded-2xl overflow-hidden flex flex-col justify-between transition ${
                  approval === "approved"
                    ? "border-emerald-500/50"
                    : approval === "rejected"
                      ? "border-rose-500/50"
                      : "border-slate-800"
                }`}
              >
                <div>
                  {/* Still Preview */}
                  <div className="relative aspect-video bg-slate-950 border-b border-slate-800">
                    {attempt?.path ? (
                      <img
                        src={projectFileUrl(
                          project.id,
                          attempt.path,
                          `${attempt.number}_${project.updated_at}`
                        )}
                        alt={`Shot ${shot.id}`}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-xs text-slate-500">
                        No still generated yet
                      </div>
                    )}

                    <div className="absolute inset-x-3 top-3 flex flex-wrap items-start justify-between gap-2 pointer-events-none">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="px-2.5 py-1 rounded-lg bg-slate-950/85 backdrop-blur text-white font-mono text-xs font-bold border border-slate-700">
                          {shot.id}
                        </span>
                        {isOpeningShot(shot, project.pipeline_settings?.opening_seconds ?? 8.0) && (
                          <span className="px-2 py-0.5 rounded-md bg-orange-950/85 backdrop-blur text-[11px] text-orange-200 border border-orange-500/40 font-semibold">
                            Opening
                          </span>
                        )}
                        {shot.chapter_id && (
                          <span className="px-2 py-0.5 rounded-md bg-violet-950/90 backdrop-blur text-[11px] text-violet-200 border border-violet-500/40 font-mono">
                            {shot.chapter_id}
                          </span>
                        )}
                        {isLipsyncStyle ? (
                          <button
                            type="button"
                            disabled={isBusy || generatingStills || bulkUpdatingType}
                            onClick={() => void handleToggleShotType(shot)}
                            title={
                              shot.type === "broll"
                                ? (shot.lyrics || "").trim()
                                  ? "Click to switch Mood shot to Singing (requires recreating still)"
                                  : "Click to switch Mood shot to Performance (requires recreating still)"
                                : "Click to switch Performance ↔ Singing (keeps still approval)"
                            }
                            className={`pointer-events-auto inline-flex items-center gap-1 px-2 py-0.5 rounded-md backdrop-blur text-[11px] font-semibold border transition cursor-pointer disabled:opacity-50 ${
                              shot.type === "lipsync"
                                ? "bg-indigo-600/35 hover:bg-indigo-600/50 border-indigo-400/60 text-indigo-100"
                                : shot.type === "performance"
                                  ? "bg-sky-950/85 hover:bg-sky-900/90 border-sky-400/55 text-sky-200"
                                  : "bg-slate-900/85 hover:bg-slate-800 border-slate-600 text-slate-200"
                            }`}
                          >
                            <span>
                              {shot.type === "lipsync"
                                ? "Singing"
                                : shot.type === "performance"
                                  ? "Performance"
                                  : "Mood"}{" "}
                              · {shot.framing}
                            </span>
                            <ArrowLeftRight className="w-2.5 h-2.5 opacity-85" />
                          </button>
                        ) : (
                          <span className="px-2 py-0.5 rounded-md bg-slate-950/80 backdrop-blur text-[11px] text-slate-200 border border-slate-800">
                            {shot.type} · {shot.framing}
                          </span>
                        )}
                        {shot.continuity && shot.continuity !== "cut" && (
                          <span className="px-2 py-0.5 rounded-md bg-cyan-950/85 backdrop-blur text-[11px] text-cyan-300 border border-cyan-500/40 font-medium">
                            {shot.continuity}
                          </span>
                        )}
                        {attempt?.strategy === "repair_still" && (
                          <span className="px-2 py-0.5 rounded-md bg-indigo-950/85 backdrop-blur text-[11px] text-indigo-200 border border-indigo-500/40 font-medium">
                            repaired
                          </span>
                        )}
                        {attempt?.strategy === "handoff" && (
                          <span className="px-2 py-0.5 rounded-md bg-teal-950/85 backdrop-blur text-[11px] text-teal-200 border border-teal-500/40 font-medium">
                            handoff
                          </span>
                        )}
                        {shot.sketch_image && (
                          <span className="px-2 py-0.5 rounded-md bg-emerald-950/85 backdrop-blur text-[11px] text-emerald-200 border border-emerald-500/40 font-medium">
                            sketch
                          </span>
                        )}
                        {shot.plate_angle && (
                          <span className="px-2 py-0.5 rounded-md bg-sky-950/85 backdrop-blur text-[11px] text-sky-200 border border-sky-500/40 font-medium">
                            angle: {shot.plate_angle}
                          </span>
                        )}
                      </div>

                      <div>
                        {approval === "approved" ? (
                          <span className="px-2.5 py-1 rounded-full bg-emerald-500 text-slate-950 text-[11px] font-bold flex items-center gap-1 shadow">
                            <CheckCircle2 className="w-3.5 h-3.5" /> Approved
                          </span>
                        ) : (
                          <span className="px-2.5 py-1 rounded-full bg-slate-950/85 text-amber-300 border border-amber-500/40 text-[11px] font-semibold">
                            Awaiting Review · Attempt #{attempt?.number || 0}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Shot Details & QC */}
                  <div className="p-5 space-y-3">
                    <div className="flex items-center justify-between text-xs text-slate-400">
                      <span>
                        {shot.start.toFixed(2)}s – {shot.end.toFixed(2)}s · {shot.setting}
                      </span>
                      <span>{shot.still.attempts.length} attempt(s)</span>
                    </div>

                    {shot.lyrics && (
                      <div className="text-xs italic text-fuchsia-300 bg-fuchsia-950/20 border border-fuchsia-800/30 rounded-lg px-3 py-1.5">
                        &ldquo;{shot.lyrics}&rdquo;
                      </div>
                    )}

                    <p className="text-xs text-slate-300 line-clamp-2">{effectivePrompt}</p>

                    {(() => {
                      const retryChips = formatRetryOverrideChips(shot.still?.retry_override);
                      const hasRetryProse = Boolean(shot.still?.prompt_override?.trim());
                      if (retryChips.length === 0 && !hasRetryProse) return null;
                      return (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-[10px] font-semibold uppercase tracking-wide text-amber-300/90">
                            Retry Override:
                          </span>
                          {retryChips.map((chip) => (
                            <span
                              key={chip}
                              className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-500/15 text-amber-200 border border-amber-500/30"
                            >
                              {chip}
                            </span>
                          ))}
                          {hasRetryProse && (
                            <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-indigo-500/15 text-indigo-200 border border-indigo-500/30">
                              Retry prose active
                            </span>
                          )}
                        </div>
                      );
                    })()}

                    <QCBadges qc={attempt?.qc} />

                    <div className="pt-2 border-t border-slate-800/70 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                      <div className="flex items-center gap-2 min-w-0">
                        {shot.sketch_image ? (
                          <>
                            <img
                              src={projectFileUrl(project.id, shot.sketch_image, project.updated_at)}
                              alt={`Sketch for ${shot.id}`}
                              className="w-10 h-7 rounded object-cover border border-slate-700 bg-slate-950 shrink-0"
                            />
                            <span className="text-teal-300 font-medium truncate">
                              Rough sketch attached
                            </span>
                          </>
                        ) : (
                          <span className="text-slate-500">No rough sketch</span>
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        <label className="text-sky-400 hover:text-sky-300 font-semibold cursor-pointer inline-flex items-center gap-1">
                          <Upload className="w-3 h-3" />
                          {shot.sketch_image ? "Replace Sketch" : "Upload Sketch"}
                          <input
                            type="file"
                            accept="image/png,image/jpeg,image/webp"
                            disabled={isBusy}
                            className="hidden"
                            onChange={(e) => {
                              const file = e.target.files?.[0];
                              e.target.value = "";
                              if (file) void handleUploadShotSketch(shot.id, file);
                            }}
                          />
                        </label>
                        {shot.sketch_image && (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleClearShotSketch(shot.id)}
                            className="text-rose-400 hover:text-rose-300 inline-flex items-center gap-1 cursor-pointer disabled:opacity-40"
                          >
                            <Trash2 className="w-3 h-3" /> Clear
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Review Actions */}
                <div className="p-4 bg-slate-950/60 border-t border-slate-800/80 space-y-3">
                  {editMode !== null && (
                    <div className="space-y-2">
                      {editMode === "edit" ? (
                        <input
                          type="text"
                          value={repairInstructions[shot.id] || ""}
                          onChange={(e) =>
                            setRepairInstructions((prev) => ({
                              ...prev,
                              [shot.id]: e.target.value,
                            }))
                          }
                          placeholder="In-place edit instruction (e.g. remove extra mic stand, warm rim light)..."
                          className="w-full px-3 py-2 bg-slate-900 border border-indigo-500/50 rounded-xl text-xs text-white"
                        />
                      ) : (
                        <input
                          type="text"
                          value={rejectNotes[shot.id] || ""}
                          onChange={(e) =>
                            setRejectNotes((prev) => ({ ...prev, [shot.id]: e.target.value }))
                          }
                          placeholder="Director note for recreating from scratch (e.g. wider angle, moody fog)..."
                          className="w-full px-3 py-2 bg-slate-900 border border-rose-500/40 rounded-xl text-xs text-white"
                        />
                      )}
                      <MentionTextarea
                        rows={2}
                        variant="slate"
                        value={promptOverrides[shot.id] ?? effectivePrompt}
                        elements={storyElements}
                        bindings={activeBindings}
                        onChange={(nextText) =>
                          setPromptOverrides((prev) => ({ ...prev, [shot.id]: nextText }))
                        }
                        onMentionSelect={({ nextBindings, element }) => {
                          setBindingOverrides((prev) => ({ ...prev, [shot.id]: nextBindings }));
                          if (
                            element.kind === "character" &&
                            shot.type === "broll" &&
                            project.video_style !== "visual" &&
                            !isMixMode
                          ) {
                            const autoNext: ShotType =
                              isLipsyncStyle && (shot.lyrics || "").trim()
                                ? "lipsync"
                                : "performance";
                            setTypeOverrides((prev) => ({
                              ...prev,
                              [shot.id]: prev[shot.id] ?? autoNext,
                            }));
                          }
                        }}
                        className="w-full px-3 py-2 bg-slate-900 border border-slate-700 rounded-xl text-xs text-slate-200"
                      />
                      {!isMixMode &&
                        !isVisualStyle &&
                        shot.type === "broll" &&
                        typeOverrides[shot.id] &&
                        typeOverrides[shot.id] !== "broll" && (
                          <div className="p-2 rounded-lg bg-sky-950/50 border border-sky-500/40 text-[11px] text-sky-200 flex flex-wrap items-center justify-between gap-2">
                            <span>
                              Performer tagged on a Mood shot — switching to{" "}
                              <strong>
                                {typeOverrides[shot.id] === "lipsync" ? "Singing" : "Performance"}
                              </strong>{" "}
                              so they appear on camera.
                            </span>
                            {isLipsyncStyle && (
                              <button
                                type="button"
                                onClick={() =>
                                  setTypeOverrides((prev) => ({
                                    ...prev,
                                    [shot.id]:
                                      prev[shot.id] === "lipsync" ? "performance" : "lipsync",
                                  }))
                                }
                                className="px-2 py-0.5 rounded bg-sky-500/25 hover:bg-sky-500/40 border border-sky-400/40 text-sky-100 font-semibold cursor-pointer"
                              >
                                Use{" "}
                                {typeOverrides[shot.id] === "lipsync" ? "Performance" : "Singing"}
                              </button>
                            )}
                          </div>
                        )}
                      {(activeBindings.characters.length > 0 || activeBindings.props.length > 0) && (
                        <div className="flex flex-wrap gap-1.5">
                          {activeBindings.characters.map((cid) => (
                            <span
                              key={`char-${cid}`}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-indigo-500/20 text-indigo-200 border border-indigo-500/30"
                            >
                              Char: {cid}
                              <button
                                type="button"
                                onClick={() => {
                                  const nextChars = activeBindings.characters.filter(
                                    (x) => x !== cid
                                  );
                                  setBindingOverrides((prev) => ({
                                    ...prev,
                                    [shot.id]: {
                                      ...activeBindings,
                                      characters: nextChars,
                                    },
                                  }));
                                  if (nextChars.length === 0 && shot.type === "broll") {
                                    setTypeOverrides((prev) => {
                                      if (!(shot.id in prev)) return prev;
                                      const next = { ...prev };
                                      delete next[shot.id];
                                      return next;
                                    });
                                  }
                                }}
                                aria-label={`Unbind character ${cid}`}
                                className="hover:text-white cursor-pointer"
                              >
                                <X className="w-2.5 h-2.5" />
                              </button>
                            </span>
                          ))}
                          {activeBindings.props.map((pid) => (
                            <span
                              key={`prop-${pid}`}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-500/20 text-amber-200 border border-amber-500/30"
                            >
                              Prop: {pid}
                              <button
                                type="button"
                                onClick={() =>
                                  setBindingOverrides((prev) => ({
                                    ...prev,
                                    [shot.id]: {
                                      ...activeBindings,
                                      props: activeBindings.props.filter((x) => x !== pid),
                                    },
                                  }))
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
                  )}

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={isBusy || !attempt}
                      onClick={() => handleApproveShot(shot.id)}
                      className={`flex-1 py-2 px-3 rounded-xl text-xs font-bold flex items-center justify-center gap-1.5 transition cursor-pointer disabled:opacity-40 ${
                        approval === "approved"
                          ? "bg-emerald-600/20 border border-emerald-500/40 text-emerald-300"
                          : "bg-emerald-600 hover:bg-emerald-500 text-white shadow"
                      }`}
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      {approval === "approved" ? "Approved" : "Approve Still"}
                    </button>

                    {editMode === null ? (
                      <>
                        <button
                          type="button"
                          disabled={isBusy || !attempt?.path}
                          onClick={() =>
                            setShotEditMode((prev) => ({ ...prev, [shot.id]: "edit" }))
                          }
                          title="In-place repair on current frame (keeps pose & composition)"
                          className="py-2 px-3 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/40 text-indigo-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-40"
                        >
                          <Pencil className="w-3.5 h-3.5" /> Edit Frame
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            setShotEditMode((prev) => ({ ...prev, [shot.id]: "recreate" }))
                          }
                          title="Reject current frame and regenerate from scratch"
                          className="py-2 px-3 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-40"
                        >
                          <RotateCcw className="w-3.5 h-3.5" /> Recreate Frame
                        </button>
                        {onAskCoDirector && (
                          <button
                            type="button"
                            onClick={() => onAskCoDirector(shot.id)}
                            title="Collaborate with AI Co-Director to inspect and fix this shot"
                            className="py-2 px-3 rounded-xl bg-indigo-600/20 hover:bg-indigo-600/30 border border-indigo-500/40 text-indigo-300 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer"
                          >
                            <Bot className="w-3.5 h-3.5" /> AI Fix
                          </button>
                        )}
                      </>
                    ) : editMode === "edit" ? (
                      <>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleRepairShot(shot)}
                          className="py-2 px-3 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-40"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                          {isBusy ? "Editing Frame..." : "Apply Frame Edit"}
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShotEditMode((prev) => ({ ...prev, [shot.id]: null }));
                            setTypeOverrides((prev) => {
                              if (!(shot.id in prev)) return prev;
                              const next = { ...prev };
                              delete next[shot.id];
                              return next;
                            });
                            setBindingOverrides((prev) => {
                              if (!(shot.id in prev)) return prev;
                              const next = { ...prev };
                              delete next[shot.id];
                              return next;
                            });
                          }}
                          className="py-2 px-2.5 rounded-xl text-xs text-slate-400 hover:text-white cursor-pointer"
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleRejectShot(shot)}
                          className="py-2 px-3 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-bold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-40"
                        >
                          <RotateCcw className="w-3.5 h-3.5" />
                          {isBusy ? "Recreating..." : "Recreate From Scratch"}
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShotEditMode((prev) => ({ ...prev, [shot.id]: null }));
                            setTypeOverrides((prev) => {
                              if (!(shot.id in prev)) return prev;
                              const next = { ...prev };
                              delete next[shot.id];
                              return next;
                            });
                            setBindingOverrides((prev) => {
                              if (!(shot.id in prev)) return prev;
                              const next = { ...prev };
                              delete next[shot.id];
                              return next;
                            });
                          }}
                          className="py-2 px-2.5 rounded-xl text-xs text-slate-400 hover:text-white cursor-pointer"
                        >
                          Cancel
                        </button>
                      </>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
      {bandDetection && (
        <BandPhotoModal
          projectId={project.id}
          projectUpdatedAt={project.updated_at}
          detection={bandDetection}
          onClose={() => setBandDetection(null)}
          onCommitted={(updated) => {
            setBandDetection(null);
            onUpdated(updated, false);
          }}
        />
      )}
    </div>
  );
};
