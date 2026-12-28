// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowLeftRight,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  Film,
  Grid,
  Image as ImageIcon,
  Link2,
  ListChecks,
  Mic,
  Pencil,
  RotateCcw,
  Save,
  Sparkles,
  Trash2,
  Upload,
  Volume2,
  X,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import {
  PLATE_ANGLE_LABELS,
  PLATE_ANGLE_ORDER,
  validateSketchFile,
} from "../lib/continuityAssets";
import { mergeField } from "../lib/mergeDraft";
import {
  isRenderable,
  planRender,
  presetIds,
  sectionIds,
  sectionNames,
  type SelectableShot,
} from "../lib/renderSelection";
import { extractStoryElements, type ShotBindingState } from "../lib/storyMentions";
import { isOpeningShot, orderShotsForReview } from "../lib/reviewQueue";
import {
  FULL_MEDIA_RECT,
  clampDragBox,
  computeContainedMediaRect,
  isEditableShortcutTarget,
  mouthBoxKey,
  resolveClipFps,
  resolveThumbTestBox,
  seekVideoToRelativeTime,
  stepVideoByFrames,
  type ContainedMediaRect,
  type NormalizedBox,
} from "../lib/lipsyncQaUtils";
import { resolveShotLyrics } from "../lib/shotLyrics";
import {
  formatRetryOverrideChips,
  getActiveAttempt,
  getEffectiveMotionAction,
  getEffectiveStillScene,
  mergeRetryOverrides,
  type ComposedShotPrompts,
  type ContinuityMode,
  type Framing,
  type PlateAngle,
  type ProjectDetail,
  type Shot,
  type ShotType,
} from "../types";
import { CoDirectorPanel } from "./CoDirectorPanel";
import { useStudioConfig } from "../studio";
import { CoverageLintCard } from "./CoverageLintCard";
import { FAST_DRAFT_CLIPS_HELP, HelpTooltip } from "./HelpTooltip";
import { LiveGenerationBar } from "./LiveGenerationBar";
import { MentionTextarea } from "./MentionTextarea";
import { OtherTakes } from "./OtherTakes";
import { QCBadges } from "./QCBadges";
import { shotLabel } from "../lib/friendlyLabels";

interface CinemaReviewDeskProps {
  project: ProjectDetail;
  phase: "stills" | "videos";
  onUpdated: (project: ProjectDetail, advanceNext?: boolean) => void;
}

function shotNeedsAttention(shot: Shot, approval: string | undefined, phase: "stills" | "videos"): boolean {
  if (approval === "approved") return false;
  const asset = phase === "stills" ? shot.still : shot.video;
  const attempt = getActiveAttempt(asset);
  if (!attempt) return true;
  if (asset.status === "exhausted") return true;
  if (attempt.qc && !attempt.qc.passed) return true;
  if (shot.review.reasons.includes("opening")) return true;
  if (phase === "videos" && (shot.fallback_from || shot.review.reasons.includes("lipsync"))) {
    return true;
  }
  return false;
}

export const CinemaReviewDesk: React.FC<CinemaReviewDeskProps> = ({
  project,
  phase,
  onUpdated,
}) => {
  const { slots } = useStudioConfig();
  const manifest = project.manifest;
  const shots = manifest?.shots ?? [];
  const openingSeconds = project.pipeline_settings?.opening_seconds ?? 8.0;
  const approvals = phase === "stills" ? project.still_approvals : project.video_approvals;

  const [filter, setFilter] = useState<"attention" | "all">("attention");
  const [layout, setLayout] = useState<"cinema" | "grid">("cinema");
  const [inspectorTab, setInspectorTab] = useState<"shot" | "codirector">("shot");
  const [selectedId, setSelectedId] = useState<string>(() => {
    const orderedAttention = orderShotsForReview(
      shots.filter((s) => shotNeedsAttention(s, approvals[s.id], phase)),
      project.pipeline_settings?.opening_seconds ?? 8.0
    );
    return orderedAttention[0]?.id ?? shots[0]?.id ?? "";
  });
  const [draftMode, setDraftMode] = useState(true);
  // "Choose shots" mode: filmstrip / grid clicks tick shots instead of opening them.
  const [chooseMode, setChooseMode] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [promptDraft, setPromptDraft] = useState("");
  const [rejectNote, setRejectNote] = useState("");
  const [repairOpen, setRepairOpen] = useState(false);
  const [repairInstruction, setRepairInstruction] = useState("");
  const [bindingDraft, setBindingDraft] = useState<ShotBindingState | null>(null);
  const [typeDraft, setTypeDraft] = useState<ShotType | null>(null);
  const [sketchAnalyzeWithLlm, setSketchAnalyzeWithLlm] = useState(false);
  const [sketchResetStill, setSketchResetStill] = useState(false);
  const [generatingAll, setGeneratingAll] = useState(false);
  const [approvingAll, setApprovingAll] = useState(false);
  const [busyShotId, setBusyShotId] = useState<string | null>(null);
  const [savingShot, setSavingShot] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cinemaVideoEl, setCinemaVideoEl] = useState<HTMLVideoElement | null>(null);
  const [thumbTestOn, setThumbTestOn] = useState(false);
  const [thumbBox, setThumbBox] = useState<NormalizedBox>(() => resolveThumbTestBox(null));
  const [videoMediaRect, setVideoMediaRect] = useState<ContainedMediaRect>(FULL_MEDIA_RECT);
  const thumbDragRef = useRef<{ x: number; y: number; box: NormalizedBox; w: number; h: number } | null>(null);

  // A run started elsewhere (before a reload, from Autopilot, another tab) that this screen
  // didn't start: found by asking the server, so the bar and live refresh still appear.
  const [externalRun, setExternalRun] = useState(false);
  const generationRunning = generatingAll || busyShotId !== null || externalRun;

  useEffect(() => {
    let canceled = false;
    let timer: number | null = null;
    const ownOps = phase === "stills" ? ["stills", "review_still", "repair_still"] : ["videos", "review_video"];
    const check = async () => {
      try {
        const p = await api.getProjectProgress(project.id);
        if (!canceled) setExternalRun(Boolean(p.active && p.operation && ownOps.includes(p.operation)));
      } catch {
        // Transient; try again on the next tick.
      } finally {
        if (!canceled) {
          timer = window.setTimeout(() => void check(), 5000);
        }
      }
    };
    void check();
    return () => {
      canceled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [project.id, phase]);

  // While a run is going, pull the project every few seconds so finished stills / clips show
  // up in the viewer and filmstrip right away instead of only when the whole batch returns.
  // Safe for unsaved edits: the prompt draft only adopts server changes to untouched fields.
  const onUpdatedRef = useRef(onUpdated);
  onUpdatedRef.current = onUpdated;
  useEffect(() => {
    if (!generationRunning) return;
    let canceled = false;
    let timer: number | null = null;
    const refresh = async () => {
      try {
        const latest = await api.getProject(project.id);
        if (!canceled) onUpdatedRef.current(latest, false);
      } catch {
        // Keep the current view; the next tick retries.
      } finally {
        if (!canceled) {
          timer = window.setTimeout(() => void refresh(), 6000);
        }
      }
    };
    timer = window.setTimeout(() => void refresh(), 6000);
    return () => {
      canceled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [generationRunning, project.id]);

  const selectedShot = useMemo(
    () => shots.find((s) => s.id === selectedId) ?? shots[0] ?? null,
    [shots, selectedId]
  );
  const selectedInspection = selectedShot
    ? project.shot_lipsync_inspection?.[selectedShot.id] ?? null
    : null;
  const selectedClipFps = useMemo(() => {
    const activeVid = selectedShot ? getActiveAttempt(selectedShot.video) : null;
    return resolveClipFps(activeVid?.actual_fps, manifest?.fps);
  }, [selectedShot, manifest?.fps]);

  const selectedMouthBoxKey = mouthBoxKey(selectedInspection?.mouth_box);
  const selectedHeadHandle = Math.max(0, Number(selectedShot?.audio_slice?.head_handle ?? 0) || 0);

  useEffect(() => {
    setThumbBox(resolveThumbTestBox(selectedInspection?.mouth_box));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedShot?.id, selectedMouthBoxKey]);

  useEffect(() => {
    if (!cinemaVideoEl) {
      setVideoMediaRect(FULL_MEDIA_RECT);
      return;
    }
    const updateRect = () => {
      setVideoMediaRect(
        computeContainedMediaRect(
          cinemaVideoEl.clientWidth,
          cinemaVideoEl.clientHeight,
          cinemaVideoEl.videoWidth,
          cinemaVideoEl.videoHeight
        )
      );
    };
    updateRect();
    cinemaVideoEl.addEventListener("loadedmetadata", updateRect);
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(updateRect) : null;
    ro?.observe(cinemaVideoEl);
    return () => {
      cinemaVideoEl.removeEventListener("loadedmetadata", updateRect);
      ro?.disconnect();
    };
  }, [cinemaVideoEl]);

  useEffect(() => {
    if (phase !== "videos" || layout !== "cinema" || !cinemaVideoEl) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (isEditableShortcutTarget(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "," || e.key === "<") {
        e.preventDefault();
        stepVideoByFrames(cinemaVideoEl, -1, selectedClipFps);
      } else if (e.key === "." || e.key === ">") {
        e.preventDefault();
        stepVideoByFrames(cinemaVideoEl, 1, selectedClipFps);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [phase, layout, cinemaVideoEl, selectedClipFps]);

  const storyElements = useMemo(() => extractStoryElements(manifest), [manifest]);

  const getShotServerPrompt = (
    shot: Shot,
    composedPrompts: Readonly<Record<string, ComposedShotPrompts>> | null | undefined = project.composed_prompts
  ): string =>
    phase === "stills"
      ? getEffectiveStillScene(shot, composedPrompts)
      : getEffectiveMotionAction(shot, composedPrompts);

  const currentServerPrompt = selectedShot ? getShotServerPrompt(selectedShot) : "";
  const shotPhaseKey = selectedShot ? `${project.id}:${selectedShot.id}:${phase}` : "";
  const prevShotPhaseKeyRef = useRef<string>("");
  const prevServerPromptRef = useRef<string>(currentServerPrompt);

  useEffect(() => {
    if (!selectedShot) return;
    if (selectedShot.id !== selectedId) {
      setSelectedId(selectedShot.id);
    }
    if (prevShotPhaseKeyRef.current !== shotPhaseKey) {
      prevShotPhaseKeyRef.current = shotPhaseKey;
      prevServerPromptRef.current = currentServerPrompt;
      setPromptDraft(currentServerPrompt);
      setRejectNote("");
      setRepairOpen(false);
      setRepairInstruction("");
      setBindingDraft(null);
      setTypeDraft(null);
      return;
    }
    const prevServer = prevServerPromptRef.current;
    if (prevServer !== currentServerPrompt) {
      prevServerPromptRef.current = currentServerPrompt;
      setPromptDraft((prev) => mergeField(prev, prevServer, currentServerPrompt));
    }
  }, [project.id, selectedShot?.id, selectedId, phase, shotPhaseKey, currentServerPrompt]);

  const attentionShots = useMemo(
    () =>
      orderShotsForReview(
        shots.filter((s) => shotNeedsAttention(s, approvals[s.id], phase)),
        openingSeconds
      ),
    [shots, approvals, phase, openingSeconds]
  );

  const visibleShots = filter === "attention" && attentionShots.length > 0 ? attentionShots : shots;
  const approvedCount = shots.filter((s) => approvals[s.id] === "approved").length;
  const hasAnyAssets = shots.some((s) =>
    phase === "stills" ? s.still.attempts.length > 0 : s.video.attempts.length > 0
  );
  const selectable: SelectableShot[] = shots.map((s) => ({
    id: s.id,
    type: s.type,
    section: s.section,
    stillStatus: s.still.status,
    videoStatus: s.video.status,
  }));
  const renderPlan = planRender(selectable, picked, phase);
  const pickSet = (ids: string[]) => setPicked(new Set(ids));
  const togglePick = (id: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  // Lip-sync QA pass: only singing shots with a passed still still waiting for a clip. (The
  // runner skips shots that already passed or lack a still; matching isRenderable keeps counts accurate.)
  const pendingLipsyncIds =
    phase === "videos"
      ? selectable
          .filter((s) => s.type === "lipsync" && isRenderable(s, "videos"))
          .map((s) => s.id)
      : [];

  const navigateOffset = (delta: number) => {
    const queue = visibleShots.length > 0 ? visibleShots : shots;
    if (!selectedShot || queue.length === 0) return;
    const idx = queue.findIndex((s) => s.id === selectedShot.id);
    const startIdx = idx >= 0 ? idx : 0;
    const nextIdx = (startIdx + delta + queue.length) % queue.length;
    setSelectedId(queue[nextIdx].id);
  };

  const handleGenerateAll = async () => {
    setError(null);
    setGeneratingAll(true);
    try {
      let updated: ProjectDetail;
      if (phase === "stills") {
        updated = await api.generateStills(project.id, { skip_preflight: true });
      } else {
        if (!project.video_prompts_approved) {
          await api.approveVideoPrompts(project.id);
        }
        updated = await api.generateVideos(project.id, { draft: draftMode });
      }
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to generate ${phase}`);
    } finally {
      setGeneratingAll(false);
    }
  };

  /** Render only the shots ticked in "Choose shots" mode (pending ones; done ones are skipped). */
  const handleRenderPicked = async () => {
    const ids = renderPlan.toRender;
    if (ids.length === 0) return;
    setError(null);
    setGeneratingAll(true);
    try {
      let updated: ProjectDetail;
      if (phase === "stills") {
        updated = await api.generateStills(project.id, { shot_ids: ids, skip_preflight: true });
      } else {
        if (!project.video_prompts_approved) {
          await api.approveVideoPrompts(project.id);
        }
        updated = await api.generateVideos(project.id, { shot_ids: ids, draft: draftMode });
      }
      setPicked(new Set());
      setChooseMode(false);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to render the selected shots`);
    } finally {
      setGeneratingAll(false);
    }
  };

  /**
   * Render clips for the singing shots only. With Fast Draft on this is a cheap lip-sync QA
   * pass: the Rough Cut holds each b-roll shot's still, so you can judge the singing against
   * the song for about half the GPU time of a full run.
   */
  const handleGenerateLipsyncOnly = async () => {
    if (pendingLipsyncIds.length === 0) return;
    setError(null);
    setGeneratingAll(true);
    try {
      if (!project.video_prompts_approved) {
        await api.approveVideoPrompts(project.id);
      }
      const updated = await api.generateVideos(project.id, {
        shot_ids: pendingLipsyncIds,
        draft: draftMode,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate lip-sync clips");
    } finally {
      setGeneratingAll(false);
    }
  };

  /** Render 1 representative hero shot first to validate framing, likeness, and motion. */
  const handleGenerateCanary = async () => {
    if (phase !== "videos" || shots.length === 0) return;
    setError(null);
    setGeneratingAll(true);
    try {
      if (!project.video_prompts_approved) {
        await api.approveVideoPrompts(project.id);
      }
      const updated = await api.generateVideos(project.id, {
        canary: true,
        draft: draftMode,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate canary test clip");
    } finally {
      setGeneratingAll(false);
    }
  };

  /** Render just this shot's first still / clip (the empty-preview button). */
  const handleGenerateShot = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      let updated: ProjectDetail;
      if (phase === "stills") {
        updated = await api.generateStills(project.id, {
          shot_ids: [shot.id],
          skip_preflight: true,
        });
      } else {
        if (!project.video_prompts_approved) {
          await api.approveVideoPrompts(project.id);
        }
        updated = await api.generateVideos(project.id, { shot_ids: [shot.id], draft: draftMode });
      }
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to generate ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleApproveShot = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      const updated =
        phase === "stills"
          ? await api.reviewStill(project.id, shot.id, { decision: "approve" })
          : await api.reviewVideo(project.id, shot.id, { decision: "approve" });
      onUpdated(updated, false);
      const nextUnapproved = orderShotsForReview(shots, openingSeconds).find(
        (s) => s.id !== shot.id && (phase === "stills" ? updated.still_approvals : updated.video_approvals)[s.id] !== "approved"
      );
      if (nextUnapproved) setSelectedId(nextUnapproved.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not approve ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const persistShotBindingsIfDirty = async (shot: Shot) => {
    const bindingsChanged = Boolean(
      bindingDraft &&
        (bindingDraft.characters.length !== (shot.characters ?? []).length ||
          bindingDraft.characters.some((c, idx) => c !== (shot.characters ?? [])[idx]) ||
          bindingDraft.props.length !== (shot.props ?? []).length ||
          bindingDraft.props.some((p, idx) => p !== (shot.props ?? [])[idx]) ||
          bindingDraft.setting !== shot.setting)
    );
    const canPromoteMoodShot = !isMixMode && project.video_style !== "visual";
    const typeChanged =
      canPromoteMoodShot &&
      shot.type === "broll" &&
      Boolean(typeDraft && typeDraft !== shot.type);
    if (!bindingsChanged && !typeChanged) return;
    const saved = await api.updatePrompts(project.id, {
      shots: [
        {
          id: shot.id,
          ...(typeChanged && typeDraft ? { type: typeDraft } : {}),
          ...(bindingsChanged && bindingDraft
            ? {
                characters: bindingDraft.characters,
                props: bindingDraft.props,
                setting: bindingDraft.setting,
              }
            : {}),
        },
      ],
    });
    onUpdated(saved, false);
  };

  const handleRepairShot = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      await persistShotBindingsIfDirty(shot);
      const trimmedDraft = promptDraft.trim();
      const serverPrompt = getShotServerPrompt(shot).trim();
      const promptOverride =
        trimmedDraft && trimmedDraft !== serverPrompt ? trimmedDraft : undefined;
      const updated = await api.repairStill(project.id, shot.id, {
        instruction: repairInstruction.trim(),
        prompt_override: promptOverride,
      });
      setRepairOpen(false);
      setRepairInstruction("");
      setRejectNote("");
      setBindingDraft(null);
      setTypeDraft(null);
      const updatedShot = updated.manifest?.shots.find((s) => s.id === shot.id);
      if (updatedShot) {
        const nextPrompt = getShotServerPrompt(updatedShot, updated.composed_prompts);
        prevServerPromptRef.current = nextPrompt;
        setPromptDraft(nextPrompt);
      }
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not edit frame for ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleRedoShot = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      if (phase === "stills") {
        await persistShotBindingsIfDirty(shot);
      }
      const trimmedDraft = promptDraft.trim();
      const serverPrompt = getShotServerPrompt(shot).trim();
      const promptOverride =
        trimmedDraft && trimmedDraft !== serverPrompt ? trimmedDraft : undefined;
      const updated =
        phase === "stills"
          ? await api.reviewStill(project.id, shot.id, {
              decision: "reject",
              note: rejectNote.trim() || "Regenerate still with improved framing and quality.",
              prompt_override: promptOverride,
              regenerate_now: true,
            })
          : await api.reviewVideo(project.id, shot.id, {
              decision: "reject",
              note: rejectNote.trim() || "Smooth camera motion and improve lip-sync.",
              prompt_override: promptOverride,
              regenerate_now: true,
              draft: draftMode,
            });
      setRepairOpen(false);
      setRepairInstruction("");
      setRejectNote("");
      setBindingDraft(null);
      setTypeDraft(null);
      const updatedShot = updated.manifest?.shots.find((s) => s.id === shot.id);
      if (updatedShot) {
        const nextPrompt = getShotServerPrompt(updatedShot, updated.composed_prompts);
        prevServerPromptRef.current = nextPrompt;
        setPromptDraft(nextPrompt);
      }
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not regenerate ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleApproveAllAndContinue = async () => {
    setError(null);
    setApprovingAll(true);
    try {
      const updated =
        phase === "stills"
          ? await api.approveAllStills(project.id)
          : await api.approveAllVideos(project.id);
      const updatedShots = updated.manifest?.shots ?? [];
      const map = phase === "stills" ? updated.still_approvals : updated.video_approvals;
      const allDone = updatedShots.length > 0 && updatedShots.every((s) => map[s.id] === "approved");
      if (!allDone) {
        setError(
          `Some shots still lack passing ${phase}. Generate or redo remaining shots before continuing.`
        );
      }
      onUpdated(updated, allDone);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to approve all ${phase}`);
    } finally {
      setApprovingAll(false);
    }
  };

  const [bulkSwitchingType, setBulkSwitchingType] = useState(false);
  const isMixMode = (manifest?.mode || project.mode) === "mix";
  const isLipsyncStyle = project.video_style === "lipsync" && !isMixMode;

  useEffect(() => {
    setTypeDraft(null);
  }, [project.id, phase, selectedShot?.id, selectedShot?.type]);

  const handleToggleShotType = async (shot: Shot) => {
    if (!isLipsyncStyle || generationRunning || bulkSwitchingType) return;
    const nextType: ShotType =
      shot.type === "lipsync"
        ? "performance"
        : shot.type === "broll"
          ? (shot.lyrics || "").trim()
            ? "lipsync"
            : "performance"
          : "lipsync";
    setError(null);
    setSavingShot(true);
    try {
      const updated = await api.updatePrompts(project.id, {
        shots: [{ id: shot.id, type: nextType }],
      });
      setTypeDraft(null);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not update shot type for ${shot.id}`);
    } finally {
      setSavingShot(false);
    }
  };

  const handleBulkSwitchToSinging = async (targetIds: string[]) => {
    if (!isLipsyncStyle || generationRunning || bulkSwitchingType || targetIds.length === 0) return;
    setError(null);
    setBulkSwitchingType(true);
    try {
      const updated = await api.updatePrompts(project.id, {
        shots: targetIds.map((id) => ({ id, type: "lipsync" as ShotType })),
      });
      setTypeDraft(null);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not switch shots to Singing");
    } finally {
      setBulkSwitchingType(false);
    }
  };

  const handleSaveShotDetails = async (updates: {
    framing?: Framing;
    continuity?: ContinuityMode;
    plate_angle?: PlateAngle | null;
    type?: ShotType;
    prompt?: string;
    characters?: string[];
    props?: string[];
    setting?: string;
  }) => {
    if (!selectedShot) return;
    setError(null);
    setSavingShot(true);
    try {
      const activeChars = updates.characters ?? bindingDraft?.characters;
      const activeProps = updates.props ?? bindingDraft?.props;
      const activeSetting = updates.setting ?? bindingDraft?.setting;
      const activeType =
        updates.type ??
        (!isMixMode &&
        project.video_style !== "visual" &&
        selectedShot.type === "broll" &&
        typeDraft &&
        typeDraft !== selectedShot.type
          ? typeDraft
          : undefined);
      const updated = await api.updatePrompts(project.id, {
        shots: [
          {
            id: selectedShot.id,
            ...(activeType ? { type: activeType } : {}),
            ...(updates.framing ? { framing: updates.framing } : {}),
            ...(updates.continuity ? { continuity: updates.continuity } : {}),
            ...("plate_angle" in updates ? { plate_angle: updates.plate_angle ?? null } : {}),
            ...(activeChars !== undefined ? { characters: activeChars } : {}),
            ...(activeProps !== undefined ? { props: activeProps } : {}),
            ...(activeSetting !== undefined ? { setting: activeSetting } : {}),
            ...(updates.prompt !== undefined
              ? phase === "stills"
                ? { still_prompt: updates.prompt }
                : { motion_prompt: updates.prompt }
              : {}),
          },
        ],
      });
      setBindingDraft(null);
      setTypeDraft(null);
      if (updates.prompt !== undefined) {
        const updatedShot = updated.manifest?.shots.find((s) => s.id === selectedShot.id);
        if (updatedShot) {
          const nextPrompt = getShotServerPrompt(updatedShot, updated.composed_prompts);
          prevServerPromptRef.current = nextPrompt;
          setPromptDraft(nextPrompt);
        }
      }
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save shot details");
    } finally {
      setSavingShot(false);
    }
  };

  const handleUploadShotSketch = async (file: File) => {
    if (!selectedShot) return;
    const check = validateSketchFile(file);
    if (!check.ok) {
      setError(check.error);
      return;
    }
    setError(null);
    setBusyShotId(selectedShot.id);
    try {
      const updated = await api.uploadShotSketch(project.id, selectedShot.id, file, {
        analyze_with_llm: !project.demo_mode && sketchAnalyzeWithLlm,
        reset_still: sketchResetStill,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not attach sketch for ${selectedShot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleClearShotSketch = async () => {
    if (!selectedShot) return;
    setError(null);
    setBusyShotId(selectedShot.id);
    try {
      const updated = await api.clearShotSketch(project.id, selectedShot.id, {
        reset_still: sketchResetStill,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not remove sketch for ${selectedShot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  // Keyboard shortcuts: A approve, R redo, C Co-Director, ArrowLeft/Right navigate.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      const activeEl = document.activeElement as HTMLElement | null;
      const tag = activeEl?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || activeEl?.isContentEditable) {
        return;
      }
      if (document.querySelector('[role="dialog"]')) return;
      if (!selectedShot || busyShotId !== null) return;
      if (e.key === "ArrowRight") {
        e.preventDefault();
        navigateOffset(1);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        navigateOffset(-1);
      } else if (e.key === "a" || e.key === "A") {
        e.preventDefault();
        void handleApproveShot(selectedShot);
      } else if (e.key === "r" || e.key === "R") {
        e.preventDefault();
        void handleRedoShot(selectedShot);
      } else if (e.key === "c" || e.key === "C") {
        e.preventDefault();
        setInspectorTab("codirector");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  if (!manifest || !selectedShot) {
    return (
      <div className="max-w-3xl mx-auto bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-8 text-center text-sm text-[#A8A095]">
        No shots available yet. Build and approve your shot plan first.
      </div>
    );
  }

  const stillAttempt = getActiveAttempt(selectedShot.still);
  const videoAttempt = getActiveAttempt(selectedShot.video);
  const activeAttempt = phase === "stills" ? stillAttempt : videoAttempt;
  const isApproved = approvals[selectedShot.id] === "approved";

  return (
    <div className="max-w-7xl mx-auto space-y-4">
      {/* Top Filter & Batch Action Bar */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg bg-[#12110F] border border-[#2E2B26] p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setFilter("attention")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                filter === "attention" ? "bg-[#F0A500] text-[#141311] font-bold shadow" : "text-[#A8A095] hover:text-[#F4EFE6]"
              }`}
            >
              Needs a look ({attentionShots.length})
            </button>
            <button
              type="button"
              onClick={() => setFilter("all")}
              className={`px-3 py-1.5 rounded-md font-medium cursor-pointer transition ${
                filter === "all" ? "bg-[#26231F] text-[#F4EFE6] font-semibold shadow" : "text-[#A8A095] hover:text-[#F4EFE6]"
              }`}
            >
              All ({shots.length})
            </button>
          </div>

          <button
            type="button"
            onClick={() => setLayout((prev) => (prev === "cinema" ? "grid" : "cinema"))}
            className="px-3 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs font-medium text-[#E6DFD3] hover:bg-[#26231F] inline-flex items-center gap-1.5 cursor-pointer transition"
          >
            {layout === "cinema" ? (
              <>
                <Grid className="w-3.5 h-3.5 text-[#60A5FA]" /> Grid view
              </>
            ) : (
              <>
                <Film className="w-3.5 h-3.5 text-[#F0A500]" /> Cinema Focus
              </>
            )}
          </button>

          <button
            type="button"
            aria-pressed={chooseMode}
            onClick={() => {
              setChooseMode((prev) => !prev);
              setPicked(new Set());
            }}
            className={`px-3 py-1.5 rounded-lg border text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer transition ${
              chooseMode
                ? "bg-[#F26430]/15 border-[#F26430] text-[#F8A27A]"
                : "bg-[#12110F] border-[#2E2B26] text-[#E6DFD3] hover:bg-[#26231F]"
            }`}
          >
            <ListChecks className="w-3.5 h-3.5" />
            {chooseMode ? "Done choosing" : "Choose shots…"}
          </button>

          {phase === "videos" && (
            <div className="inline-flex items-center gap-1.5 ml-1">
              <label
                title={FAST_DRAFT_CLIPS_HELP.what}
                className="inline-flex items-center gap-1.5 text-xs text-[#E6DFD3] cursor-pointer select-none"
              >
                <input
                  type="checkbox"
                  checked={draftMode}
                  onChange={(e) => setDraftMode(e.target.checked)}
                  className="rounded border-[#3A3630] bg-[#12110F] accent-[#F0A500]"
                />
                <span className="text-[#F0A500] font-semibold">Quick preview clips</span>
              </label>
              <HelpTooltip {...FAST_DRAFT_CLIPS_HELP} />
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-mono text-[#A8A095]">
            {approvedCount}/{shots.length} approved
          </span>
          {phase === "videos" && shots.length > 0 && (
            <button
              type="button"
              disabled={generationRunning}
              onClick={() => void handleGenerateCanary()}
              title="Generate 1 representative hero shot first to check likeness, framing, and motion before batch rendering."
              className="px-3.5 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#2DD4BF]/50 text-[#6CE5D7] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Film className="w-3.5 h-3.5" />
              Test 1 Shot (Canary)
            </button>
          )}
          {pendingLipsyncIds.length > 0 && (
            <button
              type="button"
              disabled={generationRunning}
              onClick={() => void handleGenerateLipsyncOnly()}
              title={
                `Render clips for the ${pendingLipsyncIds.length} singing shots only` +
                (draftMode ? " at Fast Draft size" : "") +
                ". The Rough Cut holds each b-roll shot's still, so you can check the lip-sync " +
                "against the song before rendering everything."
              }
              className="px-3.5 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#F26430]/50 text-[#F8A27A] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Mic className="w-3.5 h-3.5" />
              Singing shots only ({pendingLipsyncIds.length})
            </button>
          )}
          <button
            type="button"
            disabled={generationRunning}
            onClick={handleGenerateAll}
            className="px-3.5 py-1.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50 shadow-sm"
          >
            <Sparkles className="w-3.5 h-3.5" />
            {generatingAll
              ? `Generating ${phase}...`
              : hasAnyAssets
                ? `Make the missing ${phase === "stills" ? "pictures" : "clips"}`
                : `Make all ${phase === "stills" ? "pictures" : "clips"}`}
          </button>
          {hasAnyAssets && (
            <button
              type="button"
              disabled={approvingAll || generationRunning}
              title={
                generationRunning
                  ? `Wait for ${phase} generation to finish before approving and advancing.`
                  : undefined
              }
              onClick={handleApproveAllAndContinue}
              className="px-4 py-1.5 rounded-xl bg-[#1FB6A6] hover:bg-[#25CCBA] text-[#141311] text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed shadow-sm"
            >
              <CheckCircle2 className="w-3.5 h-3.5" />
              {approvingAll
                ? "Approving..."
                : phase === "stills"
                  ? "Approve the good ones & continue →"
                  : "Approve the good ones & finish →"}
            </button>
          )}
        </div>
      </div>

      {chooseMode && (
        <div className="bg-[#1D1B18] border border-[#F26430]/45 rounded-2xl px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[#A8A095] mr-1">
              Tick shots in the filmstrip or grid, or pick:
            </span>
            {(
              [
                ["pending", "Pending"],
                ["lipsync", "Lip-sync"],
                ["broll", "B-roll"],
                ["all", "All"],
              ] as const
            ).map(([preset, label]) => (
              <button
                key={preset}
                type="button"
                onClick={() => pickSet(presetIds(selectable, preset, phase))}
                className="px-2.5 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3] hover:bg-[#26231F] cursor-pointer"
              >
                {label}
              </button>
            ))}
            {sectionNames(selectable).length > 0 && (
              <select
                aria-label="Select a song section"
                value=""
                onChange={(e) => {
                  if (e.target.value) pickSet(sectionIds(selectable, e.target.value));
                }}
                className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
              >
                <option value="">Section…</option>
                {sectionNames(selectable).map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              onClick={() => setPicked(new Set())}
              className="px-2.5 py-1 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] cursor-pointer"
            >
              Clear
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[#A8A095]">
              {picked.size} ticked
              {renderPlan.skipped > 0
                ? ` · ${renderPlan.skipped} already done (use Redo to re-render one)`
                : ""}
            </span>
            {phase === "stills" &&
              isLipsyncStyle &&
              (() => {
                const pickedPerfIds = Array.from(picked).filter((id) => {
                  const s = shots.find((item) => item.id === id);
                  return s?.type === "performance";
                });
                if (pickedPerfIds.length === 0) return null;
                return (
                  <button
                    type="button"
                    disabled={bulkSwitchingType || generationRunning}
                    onClick={() => void handleBulkSwitchToSinging(pickedPerfIds)}
                    title="Switch selected Performance shots to Singing (keeps still approvals)"
                    className="px-3 py-1.5 rounded-xl bg-[#3B82F6]/20 hover:bg-[#3B82F6]/30 border border-[#60A5FA]/50 text-[#BFDBFE] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <ArrowLeftRight className="w-3.5 h-3.5" />
                    {bulkSwitchingType
                      ? "Updating…"
                      : `Set Selected → Singing (${pickedPerfIds.length})`}
                  </button>
                );
              })()}
            <button
              type="button"
              disabled={renderPlan.toRender.length === 0 || generationRunning}
              onClick={() => void handleRenderPicked()}
              className="px-3.5 py-1.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Sparkles className="w-3.5 h-3.5" />
              Render {renderPlan.toRender.length} Selected
              {phase === "videos" && draftMode ? " (Fast Draft)" : ""}
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="p-3.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
          {error}
        </div>
      )}

      {phase === "stills" && (
        <CoverageLintCard
          project={project}
          onUpdated={(updated) => onUpdated(updated, false)}
          disabled={generationRunning}
        />
      )}

      {slots.stageSummary?.(project, phase)}

      <LiveGenerationBar
        projectId={project.id}
        active={generationRunning}
        allowInterrupt={!project.demo_mode}
        fallbackLabel={
          busyShotId
            ? `Regenerating ${phase === "stills" ? "still" : "video clip"} ${busyShotId}...`
            : `Making ${phase === "stills" ? "storyboard pictures" : "video clips"}...`
        }
      />

      {layout === "grid" ? (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4">
          {visibleShots.map((shot) => {
            const st = getActiveAttempt(shot.still);
            const vd = getActiveAttempt(shot.video);
            const approved = approvals[shot.id] === "approved";
            const attn = shotNeedsAttention(shot, approvals[shot.id], phase);
            return (
              <div
                key={shot.id}
                className={`rounded-2xl overflow-hidden border-2 bg-[#1D1B18] transition ${
                  shot.id === selectedShot.id
                    ? "border-[#F26430]"
                    : attn
                      ? "border-[#F0A500]/75"
                      : "border-[#2E2B26]"
                }`}
              >
                <button
                  type="button"
                  aria-pressed={chooseMode ? picked.has(shot.id) : undefined}
                  onClick={() => {
                    if (chooseMode) {
                      togglePick(shot.id);
                      return;
                    }
                    setSelectedId(shot.id);
                    setLayout("cinema");
                  }}
                  className={`block w-full aspect-video bg-[#12110F] relative cursor-pointer ${
                    chooseMode && picked.has(shot.id) ? "ring-4 ring-inset ring-[#F26430]" : ""
                  }`}
                >
                  {phase === "videos" && vd?.path ? (
                    <video
                      src={projectFileUrl(project.id, vd.path, `${vd.number}_${project.updated_at}`)}
                      poster={
                        st?.path
                          ? projectFileUrl(project.id, st.path, `${st.number}_${project.updated_at}`)
                          : undefined
                      }
                      preload="none"
                      muted
                      playsInline
                      className="w-full h-full object-cover"
                    />
                  ) : st?.path ? (
                    <img
                      src={projectFileUrl(project.id, st.path, `${st.number}_${project.updated_at}`)}
                      alt={shot.id}
                      className="w-full h-full object-cover"
                    />
                  ) : (
                    <div className="w-full h-full flex items-center justify-center text-xs text-[#7D766D]">
                      Not generated
                    </div>
                  )}
                  <div className="absolute top-2 left-2 flex items-center gap-1">
                    <span className="px-2 py-0.5 rounded bg-black/80 text-[#F4EFE6] text-xs font-semibold">
                      {shotLabel(shot.id)}
                    </span>
                    {isOpeningShot(shot, openingSeconds) && (
                      <span className="px-1.5 py-0.5 rounded bg-[#F26430]/25 border border-[#F26430]/50 text-[#FFB394] text-[10px] font-semibold">
                        Opening
                      </span>
                    )}
                    {(shot.still_restarts ?? 0) > 0 && (
                      <span
                        title="Automatic still restarts after video failure"
                        className="px-1.5 py-0.5 rounded bg-[#3B82F6]/25 border border-[#3B82F6]/50 text-[#93C5FD] text-[10px] font-semibold"
                      >
                        Restarted {shot.still_restarts}×
                      </span>
                    )}
                    {(shot.rejection_count ?? 0) > 0 && (
                      <span
                        title="Total reviewer rejections across regenerations"
                        className="px-1.5 py-0.5 rounded bg-[#E05A47]/25 border border-[#E05A47]/50 text-[#FCA5A5] text-[10px] font-semibold"
                      >
                        Rejected {shot.rejection_count}×
                      </span>
                    )}
                  </div>
                  <span
                    className={`absolute top-2 right-2 px-2 py-0.5 rounded text-[11px] font-bold ${
                      approved
                        ? "bg-[#1FB6A6] text-[#141311]"
                        : attn
                          ? "bg-[#F0A500] text-[#141311]"
                          : "bg-black/80 text-[#D8D1C6]"
                    }`}
                  >
                    {approved ? "✓" : attn ? "Check" : "Pending"}
                  </span>
                </button>
                <div className="p-2.5 flex items-center justify-between text-xs">
                  <span className="text-[#D8D1C6] truncate">
                    {shot.type} · {shot.framing}
                  </span>
                  <button
                    type="button"
                    onClick={() => handleApproveShot(shot)}
                    className="px-2 py-1 rounded bg-[#26231F] hover:bg-[#1FB6A6] text-[#E6DFD3] hover:text-[#141311] font-bold cursor-pointer transition"
                  >
                    ✓
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        /* Cinema Focus + Integrated Tabbed Inspector */
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          {/* Cinema Stage */}
          <div className="lg:col-span-8 bg-[#1D1B18] border border-[#2E2B26] rounded-2xl overflow-hidden flex flex-col">
            <div className="relative aspect-video bg-[#0D0C0A] flex items-center justify-center">
              {phase === "videos" && videoAttempt?.path ? (
                <>
                  <video
                    ref={setCinemaVideoEl}
                    key={`${selectedShot.id}_${videoAttempt.number}_${project.updated_at}`}
                    playsInline
                    src={projectFileUrl(
                      project.id,
                      videoAttempt.path,
                      `${videoAttempt.number}_${project.updated_at}`
                    )}
                    poster={
                      stillAttempt?.path
                        ? projectFileUrl(
                            project.id,
                            stillAttempt.path,
                            `${stillAttempt.number}_${project.updated_at}`
                          )
                        : undefined
                    }
                    controls
                    preload="metadata"
                    className="w-full h-full object-contain"
                  />
                  {thumbTestOn && (
                    <div
                      className="absolute pointer-events-none z-10"
                      style={{
                        left: `${videoMediaRect.left * 100}%`,
                        top: `${videoMediaRect.top * 100}%`,
                        width: `${videoMediaRect.width * 100}%`,
                        height: `${videoMediaRect.height * 100}%`,
                      }}
                    >
                      <div
                        data-testid="cinema-thumb-test-mask"
                        role="presentation"
                        title="Drag to reposition Thumb Test mouth cover; double-click to reset"
                        onDoubleClick={() => setThumbBox(resolveThumbTestBox(selectedInspection?.mouth_box))}
                        onPointerDown={(e) => {
                          const rect = e.currentTarget.parentElement?.getBoundingClientRect();
                          if (!rect || rect.width <= 0 || rect.height <= 0) return;
                          e.currentTarget.setPointerCapture(e.pointerId);
                          thumbDragRef.current = { x: e.clientX, y: e.clientY, box: thumbBox, w: rect.width, h: rect.height };
                        }}
                        onPointerMove={(e) => {
                          const drag = thumbDragRef.current;
                          if (!drag) return;
                          setThumbBox(clampDragBox(drag.box, (e.clientX - drag.x) / drag.w, (e.clientY - drag.y) / drag.h));
                        }}
                        onPointerUp={() => {
                          thumbDragRef.current = null;
                        }}
                        onPointerCancel={() => {
                          thumbDragRef.current = null;
                        }}
                        style={{
                          left: `${thumbBox.x * 100}%`,
                          top: `${thumbBox.y * 100}%`,
                          width: `${thumbBox.w * 100}%`,
                          height: `${thumbBox.h * 100}%`,
                        }}
                        className="pointer-events-auto absolute rounded-xl bg-[#12110F]/92 backdrop-blur-md border border-[#F26430]/75 shadow-lg cursor-grab active:cursor-grabbing flex items-center justify-center select-none"
                      >
                        <span className="text-[10px] font-semibold uppercase tracking-wider text-[#F4EFE6]/80 pointer-events-none">
                          Thumb Test
                        </span>
                      </div>
                    </div>
                  )}
                </>
              ) : stillAttempt?.path ? (
                <>
                  <img
                    src={projectFileUrl(
                      project.id,
                      stillAttempt.path,
                      `${stillAttempt.number}_${project.updated_at}`
                    )}
                    alt={selectedShot.id}
                    className="w-full h-full object-contain"
                  />
                  {phase === "videos" && (
                    // No clip yet: the still is the first frame. Let the user render just
                    // this clip instead of the whole song.
                    <div className="absolute inset-x-0 bottom-14 flex flex-col items-center gap-1.5">
                      <span className="px-2.5 py-1 rounded-lg bg-[#0D0C0A]/85 text-[11px] text-[#D8D1C6]">
                        No clip yet. This still will be its first frame.
                      </span>
                      <button
                        type="button"
                        disabled={generationRunning}
                        onClick={() => void handleGenerateShot(selectedShot)}
                        className="px-4 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold cursor-pointer disabled:opacity-50 shadow-lg"
                      >
                        {busyShotId === selectedShot.id
                          ? "Generating..."
                          : "Make this clip only"}
                      </button>
                    </div>
                  )}
                </>
              ) : (
                <div className="text-center space-y-2 p-6">
                  <p className="text-sm font-semibold text-[#D8D1C6]">
                    No {phase === "stills" ? "picture" : "clip"} for {shotLabel(selectedShot.id)} yet
                  </p>
                  <button
                    type="button"
                    disabled={generationRunning}
                    onClick={() => void handleGenerateShot(selectedShot)}
                    className="px-4 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold cursor-pointer disabled:opacity-50"
                  >
                    {busyShotId === selectedShot.id
                      ? "Generating..."
                      : "Make this picture only"}
                  </button>
                  <p className="text-[11px] text-[#7D766D]">
                    Or use &ldquo;Make all {phase === "stills" ? "pictures" : "clips"}&rdquo;
                    above for every shot.
                  </p>
                </div>
              )}

              {/* Top Overlay Pill */}
              <div className="absolute top-3 left-3 flex flex-wrap items-center gap-2 pointer-events-none">
                <span className="px-2.5 py-1 rounded-lg bg-[#0D0C0A]/85 text-[#F4EFE6] text-xs font-mono font-semibold">
                  <span className="text-[#60A5FA] font-sans">{shotLabel(selectedShot.id)}</span> ·{" "}
                  {selectedShot.start.toFixed(1)}s–{selectedShot.end.toFixed(1)}s
                  {selectedShot.section ? ` · ${selectedShot.section}` : ""}
                </span>
                {phase === "stills" && isLipsyncStyle && (
                  <button
                    type="button"
                    data-testid="cinema-shot-type-pill"
                    disabled={savingShot || generationRunning || bulkSwitchingType}
                    onClick={() => void handleToggleShotType(selectedShot)}
                    title={
                      selectedShot.type === "broll"
                        ? (selectedShot.lyrics || "").trim()
                          ? "Click to switch Mood shot to Singing (requires recreating still)"
                          : "Click to switch Mood shot to Performance (requires recreating still)"
                        : "Click to switch Performance ↔ Singing (keeps still approval)"
                    }
                    className={`pointer-events-auto inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-semibold border transition cursor-pointer disabled:opacity-50 ${
                      selectedShot.type === "lipsync"
                        ? "bg-[#3B82F6]/30 hover:bg-[#3B82F6]/45 border-[#60A5FA]/60 text-[#DBEAFE]"
                        : selectedShot.type === "performance"
                          ? "bg-[#1FB6A6]/20 hover:bg-[#1FB6A6]/35 border-[#2DD4BF]/55 text-[#CCFBF1]"
                          : "bg-[#1D1B18]/90 hover:bg-[#26231F] border-[#3A3630] text-[#D8D1C6]"
                    }`}
                  >
                    <span>
                      {selectedShot.type === "lipsync"
                        ? "Singing"
                        : selectedShot.type === "performance"
                          ? "Performance"
                          : "Mood"}
                    </span>
                    <ArrowLeftRight className="w-3 h-3 opacity-85" />
                  </button>
                )}
                {isOpeningShot(selectedShot, openingSeconds) && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#F26430]/20 border border-[#F26430]/45 text-[#FFB394] text-xs font-semibold">
                    Opening
                  </span>
                )}
                {(selectedShot.still_restarts ?? 0) > 0 && (
                  <span
                    title="Automatic still restarts after video failure"
                    className="px-2.5 py-1 rounded-lg bg-[#3B82F6]/20 border border-[#3B82F6]/45 text-[#93C5FD] text-xs font-semibold"
                  >
                    Restarted {selectedShot.still_restarts}×
                  </span>
                )}
                {(selectedShot.rejection_count ?? 0) > 0 && (
                  <span
                    title="Total reviewer rejections across regenerations"
                    className="px-2.5 py-1 rounded-lg bg-[#E05A47]/20 border border-[#E05A47]/45 text-[#FCA5A5] text-xs font-semibold"
                  >
                    Rejected {selectedShot.rejection_count}×
                  </span>
                )}
                {selectedShot.review.reasons.includes("opening") && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#F0A500]/20 border border-[#F0A500]/45 text-[#F8C85C] text-xs font-semibold">
                    Opening Review
                  </span>
                )}
                {activeAttempt && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#0D0C0A]/85 text-[#D8D1C6] text-xs">
                    Take #{activeAttempt.number}
                  </span>
                )}
                {phase === "stills" && activeAttempt?.strategy === "repair_still" && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#171613]/90 border border-[#F0A500]/55 text-[#F8C85C] text-xs font-semibold">
                    Repaired
                  </span>
                )}
                {selectedShot.sketch_image && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#171613]/90 border border-[#2DD4BF]/50 text-[#8EECE1] text-xs font-semibold">
                    Sketch
                  </span>
                )}
                {selectedShot.plate_angle && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#171613]/90 border border-[#60A5FA]/50 text-[#93C5FD] text-xs font-semibold">
                    Angle: {selectedShot.plate_angle}
                  </span>
                )}
                {selectedShot.fallback_from && (
                  <span className="px-2.5 py-1 rounded-lg bg-[#F0A500] text-[#141311] text-xs font-bold">
                    Fallback from {selectedShot.fallback_from}
                  </span>
                )}
              </div>
            </div>

            {/* Lip-Sync QA Inspection Bar (Frame-Step, Thumb Test, M/B/P/W Ticks) */}
            {phase === "videos" && videoAttempt?.path && (
              <div
                data-testid="cinema-lipsync-qa-bar"
                className="px-4 py-2 border-t border-[#2E2B26] bg-[#161411] flex flex-wrap items-center justify-between gap-2 text-xs"
              >
                <div className="flex items-center gap-1.5 flex-wrap">
                  <button
                    type="button"
                    onClick={() => stepVideoByFrames(cinemaVideoEl, -1, selectedClipFps)}
                    className="px-2 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] text-[#E6DFD3] font-mono text-[11px] cursor-pointer"
                    title={`Step back 1 frame (,)`}
                  >
                    −1f
                  </button>
                  <button
                    type="button"
                    onClick={() => stepVideoByFrames(cinemaVideoEl, 1, selectedClipFps)}
                    className="px-2 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] text-[#E6DFD3] font-mono text-[11px] cursor-pointer"
                    title={`Step forward 1 frame (.)`}
                  >
                    +1f
                  </button>
                  <button
                    type="button"
                    aria-pressed={thumbTestOn}
                    onClick={() => setThumbTestOn((prev) => !prev)}
                    className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold border cursor-pointer transition ${
                      thumbTestOn
                        ? "bg-[#F26430] border-[#F26430] text-[#141311]"
                        : "bg-[#26231F] border-[#3A3630] text-[#E6DFD3] hover:text-[#F4EFE6]"
                    }`}
                    title="Cover the mouth to inspect eyes, brows, and head phrasing"
                  >
                    Thumb Test
                  </button>
                  {selectedInspection?.tail_cutaway_recommended_at_seconds != null && (
                    <button
                      type="button"
                      onClick={() =>
                        seekVideoToRelativeTime(
                          cinemaVideoEl,
                          selectedInspection.tail_cutaway_recommended_at_seconds!,
                          selectedHeadHandle
                        )
                      }
                      className="px-2 py-1 rounded-lg bg-[#F0A500]/15 border border-[#F0A500]/45 text-[#F8C85C] text-[11px] font-semibold cursor-pointer"
                    >
                      Tail cutaway @ {selectedInspection.tail_cutaway_recommended_at_seconds.toFixed(2)}s
                    </button>
                  )}
                </div>
                {(selectedInspection?.phoneme_anchors?.length ?? 0) > 0 && (
                  <div className="flex items-center gap-1 flex-wrap">
                    <span className="text-[10px] uppercase tracking-wider text-[#948C82] mr-0.5">
                      Phonemes:
                    </span>
                    {selectedInspection!.phoneme_anchors.slice(0, 12).map((anchor, idx) => (
                      <button
                        key={`${anchor.time}-${anchor.phoneme}-${idx}`}
                        type="button"
                        onClick={() =>
                          seekVideoToRelativeTime(
                            cinemaVideoEl,
                            anchor.relative_time,
                            selectedHeadHandle
                          )
                        }
                        title={`${anchor.phoneme} ("${anchor.word}") @ ${anchor.relative_time.toFixed(2)}s`}
                        className={`px-1.5 py-0.5 rounded font-mono text-[10px] font-bold border cursor-pointer ${
                          anchor.phoneme === "W"
                            ? "bg-[#1FB6A6]/15 border-[#1FB6A6]/45 text-[#8EECE1]"
                            : "bg-[#F26430]/15 border-[#F26430]/45 text-[#FFB394]"
                        }`}
                      >
                        {anchor.phoneme}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Lyrics Strip */}
            {(() => {
              const selectedLyrics = resolveShotLyrics(selectedShot, project.analysis);
              if (!selectedLyrics) return null;
              return (
                <div
                  data-testid="cinema-review-shot-lyrics"
                  className="px-4 py-2 border-t border-[#2E2B26] bg-[#141720] text-xs italic text-[#93C5FD]"
                >
                  &ldquo;{selectedLyrics}&rdquo;
                </div>
              );
            })()}

            {/* QC Strip */}
            {activeAttempt?.qc && (
              <div className="px-4 py-2.5 border-t border-[#2E2B26] bg-[#12110F]">
                <QCBadges qc={activeAttempt.qc} />
              </div>
            )}

            {/* Action Bar */}
            <div className="p-3.5 border-t border-[#2E2B26] flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => navigateOffset(-1)}
                  className="px-3 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-medium inline-flex items-center gap-1 cursor-pointer"
                >
                  <ArrowLeft className="w-3.5 h-3.5" /> Prev
                </button>
                <button
                  type="button"
                  onClick={() => navigateOffset(1)}
                  className="px-3 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-medium inline-flex items-center gap-1 cursor-pointer"
                >
                  Next <ArrowRight className="w-3.5 h-3.5" />
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {phase === "stills" && (
                  <button
                    type="button"
                    disabled={busyShotId === selectedShot.id || !activeAttempt?.path}
                    onClick={() => setRepairOpen((prev) => !prev)}
                    title="In-place repair on current frame (keeps pose & composition)"
                    className="px-3.5 py-2 rounded-xl bg-[#3B82F6]/15 hover:bg-[#3B82F6]/25 border border-[#3B82F6]/45 text-[#93C5FD] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-45"
                  >
                    <Pencil className="w-3.5 h-3.5" />
                    Edit Frame
                  </button>
                )}
                <button
                  type="button"
                  disabled={busyShotId === selectedShot.id}
                  onClick={() => handleRedoShot(selectedShot)}
                  title={
                    phase === "stills"
                      ? "Reject current frame and regenerate from scratch"
                      : "Regenerate video clip"
                  }
                  className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                >
                  <RotateCcw className="w-3.5 h-3.5 text-[#F0A500]" />
                  {busyShotId === selectedShot.id
                    ? "Working..."
                    : phase === "stills"
                      ? "Redo picture (R)"
                      : "Redo (R)"}
                </button>
                <button
                  type="button"
                  onClick={() => setInspectorTab("codirector")}
                  className="px-3.5 py-2 rounded-xl bg-[#3B82F6]/12 hover:bg-[#3B82F6]/22 border border-[#3B82F6]/40 text-[#93C5FD] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer"
                >
                  <Bot className="w-3.5 h-3.5" /> Ask the AI (C)
                </button>
                <button
                  type="button"
                  disabled={busyShotId === selectedShot.id || !activeAttempt}
                  onClick={() => handleApproveShot(selectedShot)}
                  className={`px-4 py-2 rounded-xl text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50 ${
                    isApproved
                      ? "bg-[#1FB6A6]/18 border border-[#1FB6A6]/45 text-[#6CE5D7]"
                      : "bg-[#1FB6A6] hover:bg-[#25CCBA] text-[#141311]"
                  }`}
                >
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  {isApproved ? "Approved ✓" : "Approve (A)"}
                </button>
              </div>
            </div>
            {phase === "stills" && repairOpen && (
              <div className="px-3.5 py-3 border-t border-[#2E2B26] bg-[#141311] flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={repairInstruction}
                  onChange={(e) => setRepairInstruction(e.target.value)}
                  placeholder="In-place edit instruction (e.g. remove extra mic stand, warm rim light)..."
                  className="flex-1 min-w-[220px] px-3 py-2 rounded-xl bg-[#1D1B18] border border-[#3B82F6]/45 text-xs text-[#F4EFE6] placeholder-[#7D766D] focus:outline-none focus:border-[#60A5FA]"
                />
                <button
                  type="button"
                  disabled={busyShotId === selectedShot.id || !activeAttempt?.path}
                  onClick={() => void handleRepairShot(selectedShot)}
                  className="px-3.5 py-2 rounded-xl bg-[#3B82F6] hover:bg-[#2563EB] text-white text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-45"
                >
                  <Pencil className="w-3.5 h-3.5" />
                  {busyShotId === selectedShot.id ? "Applying..." : "Apply Edit"}
                </button>
                <button
                  type="button"
                  onClick={() => setRepairOpen(false)}
                  className="px-2.5 py-2 rounded-xl text-xs text-[#A8A095] hover:text-white cursor-pointer"
                >
                  Cancel
                </button>
              </div>
            )}
            <OtherTakes
              project={project}
              shot={selectedShot}
              phase={phase}
              disabled={generationRunning}
              onUpdated={(updated) => onUpdated(updated, false)}
              onError={setError}
            />
          </div>

          {/* Right Tabbed Inspector: Shot Details | Integrated Co-Director */}
          <div className="lg:col-span-4 bg-[#1D1B18] border border-[#2E2B26] rounded-2xl overflow-hidden flex flex-col">
            <div className="grid grid-cols-2 gap-1 p-1 bg-[#12110F] border-b border-[#2E2B26] text-xs">
              <button
                type="button"
                onClick={() => setInspectorTab("shot")}
                className={`py-2 rounded-lg font-semibold cursor-pointer transition ${
                  inspectorTab === "shot" ? "bg-[#26231F] text-[#F4EFE6]" : "text-[#A8A095]"
                }`}
              >
                Shot Details
              </button>
              <button
                type="button"
                onClick={() => setInspectorTab("codirector")}
                className={`py-2 rounded-lg font-semibold cursor-pointer transition ${
                  inspectorTab === "codirector"
                    ? "bg-[#3B82F6] text-white"
                    : "text-[#93C5FD] hover:text-white"
                }`}
              >
                Ask the AI
              </button>
            </div>

            {inspectorTab === "shot" ? (
              <div className="p-4 space-y-4 text-xs">
                <div className="grid grid-cols-[repeat(auto-fit,minmax(120px,1fr))] gap-2.5">
                  <label className="space-y-1">
                    <span className="text-[#A8A095]" title="How close the camera is to the subject">
                      How close
                    </span>
                    <select
                      value={selectedShot.framing}
                      onChange={(e) =>
                        void handleSaveShotDetails({ framing: e.target.value as Framing })
                      }
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
                    >
                      <option value="close_up">Close-up</option>
                      <option value="medium_close">Medium close</option>
                      <option value="medium">Medium</option>
                      <option value="wide">Wide</option>
                    </select>
                  </label>
                  <label className="space-y-1">
                    <span className="text-[#A8A095]" title="How this shot follows the one before it">
                      After the last shot
                    </span>
                    <select
                      value={selectedShot.continuity ?? "cut"}
                      onChange={(e) =>
                        void handleSaveShotDetails({
                          continuity: e.target.value as ContinuityMode,
                        })
                      }
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
                    >
                      <option value="cut" title="Cut to something new">Cut away</option>
                      <option value="reframe" title="Same scene, new framing">Same scene</option>
                      <option value="continue" title="Carry on the same moment">Same moment</option>
                    </select>
                  </label>
                  <label className="space-y-1">
                    <span className="text-[#A8A095]" title="Which side of the place the camera looks at">
                      View of the place
                    </span>
                    <select
                      value={selectedShot.plate_angle ?? ""}
                      onChange={(e) =>
                        void handleSaveShotDetails({
                          plate_angle: (e.target.value || null) as PlateAngle | null,
                        })
                      }
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
                    >
                      <option value="">Auto</option>
                      {PLATE_ANGLE_ORDER.map((angleOpt) => (
                        <option key={angleOpt} value={angleOpt}>
                          {PLATE_ANGLE_LABELS[angleOpt] || angleOpt}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <span className="text-[#A8A095]">
                      {phase === "stills" ? "Picture description" : "Movement description"}
                    </span>
                    <button
                      type="button"
                      disabled={savingShot}
                      onClick={() => void handleSaveShotDetails({ prompt: promptDraft })}
                      className="text-[#F26430] hover:text-[#FF7847] inline-flex items-center gap-1 font-semibold cursor-pointer"
                    >
                      <Save className="w-3 h-3" /> {savingShot ? "Saving..." : "Save"}
                    </button>
                  </div>
                  {phase === "stills" ? (
                    <>
                      <MentionTextarea
                        rows={4}
                        variant="cinema"
                        value={promptDraft}
                        elements={storyElements}
                        bindings={
                          bindingDraft ?? {
                            characters: selectedShot.characters ?? [],
                            props: selectedShot.props ?? [],
                            setting: selectedShot.setting,
                          }
                        }
                        onChange={setPromptDraft}
                        onMentionSelect={({ nextBindings, element }) => {
                          setBindingDraft(nextBindings);
                          if (
                            element.kind === "character" &&
                            selectedShot.type === "broll" &&
                            project.video_style !== "visual" &&
                            !isMixMode
                          ) {
                            const autoNext: ShotType =
                              isLipsyncStyle && (selectedShot.lyrics || "").trim()
                                ? "lipsync"
                                : "performance";
                            setTypeDraft((prev) => prev ?? autoNext);
                          }
                        }}
                        className="w-full p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] focus:outline-none focus:border-[#F26430]"
                      />
                      {!isMixMode &&
                        project.video_style !== "visual" &&
                        selectedShot.type === "broll" &&
                        typeDraft &&
                        typeDraft !== "broll" && (
                        <div className="p-2 rounded-lg bg-[#1FB6A6]/12 border border-[#2DD4BF]/40 text-[11px] text-[#99F6E4] flex flex-wrap items-center justify-between gap-2">
                          <span>
                            Performer tagged on a Mood shot — switching to{" "}
                            <strong>{typeDraft === "lipsync" ? "Singing" : "Performance"}</strong>{" "}
                            on save.
                          </span>
                          {isLipsyncStyle && (
                            <button
                              type="button"
                              onClick={() =>
                                setTypeDraft(typeDraft === "lipsync" ? "performance" : "lipsync")
                              }
                              className="px-2 py-0.5 rounded bg-[#2DD4BF]/20 hover:bg-[#2DD4BF]/30 border border-[#2DD4BF]/50 text-[#CCFBF1] font-semibold cursor-pointer"
                            >
                              Use {typeDraft === "lipsync" ? "Performance" : "Singing"}
                            </button>
                          )}
                        </div>
                      )}
                      {(() => {
                        const activeBindings = bindingDraft ?? {
                          characters: selectedShot.characters ?? [],
                          props: selectedShot.props ?? [],
                          setting: selectedShot.setting,
                        };
                        if (
                          activeBindings.characters.length === 0 &&
                          activeBindings.props.length === 0
                        ) {
                          return null;
                        }
                        return (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {activeBindings.characters.map((cid) => (
                              <span
                                key={`char-${cid}`}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#F26430]/15 text-[#FFB394] border border-[#F26430]/35"
                              >
                                Char: {cid}
                                <button
                                  type="button"
                                  onClick={() => {
                                    const remaining = activeBindings.characters.filter(
                                      (x) => x !== cid
                                    );
                                    setBindingDraft({
                                      ...activeBindings,
                                      characters: remaining,
                                    });
                                    if (selectedShot.type === "broll" && remaining.length === 0) {
                                      setTypeDraft(null);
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
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#F0A500]/15 text-[#F8C85C] border border-[#F0A500]/35"
                              >
                                Prop: {pid}
                                <button
                                  type="button"
                                  onClick={() =>
                                    setBindingDraft({
                                      ...activeBindings,
                                      props: activeBindings.props.filter((x) => x !== pid),
                                    })
                                  }
                                  aria-label={`Unbind prop ${pid}`}
                                  className="hover:text-white cursor-pointer"
                                >
                                  <X className="w-2.5 h-2.5" />
                                </button>
                              </span>
                            ))}
                          </div>
                        );
                      })()}
                    </>
                  ) : (
                    <textarea
                      rows={4}
                      value={promptDraft}
                      onChange={(e) => setPromptDraft(e.target.value)}
                      className="w-full p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] focus:outline-none focus:border-[#F26430]"
                    />
                  )}
                  {(() => {
                    const activeAsset =
                      phase === "stills" ? selectedShot.still : selectedShot.video;
                    const effectiveOverride =
                      phase === "stills"
                        ? selectedShot.still?.retry_override
                        : mergeRetryOverrides(
                            selectedShot.still?.retry_override,
                            selectedShot.video?.retry_override
                          );
                    const retryChips = formatRetryOverrideChips(effectiveOverride);
                    const hasRetryProse = Boolean(activeAsset?.prompt_override?.trim());
                    if (retryChips.length === 0 && !hasRetryProse) return null;
                    return (
                      <div className="flex flex-wrap items-center gap-1.5 pt-1">
                        <span className="text-[10px] font-semibold uppercase tracking-wide text-[#F0A500]">
                          Active Retry Override:
                        </span>
                        {retryChips.map((chip) => (
                          <span
                            key={chip}
                            className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#F0A500]/15 text-[#F8C85C] border border-[#F0A500]/35"
                          >
                            {chip}
                          </span>
                        ))}
                        {hasRetryProse && (
                          <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#F26430]/15 text-[#FFB394] border border-[#F26430]/35">
                            Retry prose active
                          </span>
                        )}
                      </div>
                    );
                  })()}
                </div>

                <div className="space-y-1.5">
                  <label className="text-[#A8A095]">
                    {phase === "stills"
                      ? "What should change in the new picture? (optional)"
                      : "What should change in the new clip? (optional)"}
                  </label>
                  <input
                    type="text"
                    value={rejectNote}
                    onChange={(e) => setRejectNote(e.target.value)}
                    placeholder="e.g. Warmer rim light, keep face centered..."
                    className="w-full px-3 py-2 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] placeholder-[#6E685F] focus:outline-none focus:border-[#F0A500]"
                  />
                </div>

                {phase === "stills" && (
                  <div className="pt-3 border-t border-[#2E2B26] space-y-2.5">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-[#E6DFD3] flex items-center gap-1.5">
                        <ImageIcon className="w-3.5 h-3.5 text-[#2DD4BF]" />
                        Rough sketch of the framing
                      </span>
                      <div className="flex items-center gap-2">
                        <label className="text-[#60A5FA] hover:text-[#93C5FD] font-semibold inline-flex items-center gap-1 cursor-pointer">
                          <Upload className="w-3 h-3" />
                          {selectedShot.sketch_image ? "Replace" : "+ Upload Sketch"}
                          <input
                            type="file"
                            accept="image/png,image/jpeg,image/webp"
                            disabled={busyShotId === selectedShot.id}
                            className="hidden"
                            onChange={(e) => {
                              const file = e.target.files?.[0];
                              e.target.value = "";
                              if (file) void handleUploadShotSketch(file);
                            }}
                          />
                        </label>
                        {selectedShot.sketch_image && (
                          <button
                            type="button"
                            disabled={busyShotId === selectedShot.id}
                            onClick={() => void handleClearShotSketch()}
                            className="text-[#E5534B] hover:text-[#F6A6A1] inline-flex items-center gap-1 cursor-pointer disabled:opacity-45"
                          >
                            <Trash2 className="w-3 h-3" /> Remove
                          </button>
                        )}
                      </div>
                    </div>

                    {selectedShot.sketch_image ? (
                      <div className="space-y-1.5">
                        <div className="rounded-xl overflow-hidden border border-[#2E2B26] bg-[#12110F] aspect-video">
                          <img
                            src={projectFileUrl(
                              project.id,
                              selectedShot.sketch_image,
                              project.updated_at
                            )}
                            alt={`Rough sketch for ${selectedShot.id}`}
                            className="w-full h-full object-contain"
                          />
                        </div>
                        {selectedShot.sketch_guidance && (
                          <p className="text-[11px] text-[#A8A095] leading-snug">
                            <span className="text-[#2DD4BF] font-semibold">AI Blocking: </span>
                            {selectedShot.sketch_guidance}
                          </p>
                        )}
                      </div>
                    ) : (
                      <p className="text-[11px] text-[#7D766D]">
                        Optional rough composition sketch to lock camera angle and subject blocking.
                      </p>
                    )}

                    <div className="flex flex-wrap items-center gap-3 text-[11px] text-[#A8A095]">
                      {!project.demo_mode && (
                        <label className="inline-flex items-center gap-1.5 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={sketchAnalyzeWithLlm}
                            onChange={(e) => setSketchAnalyzeWithLlm(e.target.checked)}
                            className="rounded border-[#3A3630] bg-[#12110F] accent-[#2DD4BF]"
                          />
                          <span>Analyze blocking with AI</span>
                        </label>
                      )}
                      <label className="inline-flex items-center gap-1.5 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={sketchResetStill}
                          onChange={(e) => setSketchResetStill(e.target.checked)}
                          className="rounded border-[#3A3630] bg-[#12110F] accent-[#F0A500]"
                        />
                        <span>Un-approve the picture when the sketch changes</span>
                      </label>
                    </div>
                  </div>
                )}

                {phase === "videos" && (
                  <div className="pt-3 border-t border-[#2E2B26] space-y-2.5">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-[#E6DFD3] flex items-center gap-1.5">
                        <Film className="w-3.5 h-3.5 text-[#2DD4BF]" />
                        Choreography driving video (optional)
                      </span>
                      {selectedShot.driving_video ? (
                        <button
                          type="button"
                          disabled={generationRunning}
                          onClick={async () => {
                            setError(null);
                            try {
                              const upd = await api.deleteDrivingVideo(project.id, selectedShot.id);
                              onUpdated(upd, false);
                            } catch (err) {
                              setError(
                                err instanceof Error
                                  ? err.message
                                  : "Failed to remove driving video"
                              );
                            }
                          }}
                          className="text-[#E5534B] hover:text-[#F6A6A1] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
                        >
                          <Trash2 className="w-3 h-3" /> Remove
                        </button>
                      ) : (
                        <label
                          className={`font-semibold inline-flex items-center gap-1 ${
                            generationRunning
                              ? "text-[#7D766D] opacity-50 cursor-not-allowed"
                              : "text-[#2DD4BF] hover:text-[#6CE5D7] cursor-pointer"
                          }`}
                        >
                          <Upload className="w-3 h-3" /> Upload driving video
                          <input
                            type="file"
                            disabled={generationRunning}
                            accept=".mp4,.mov,.webm,.mkv,video/mp4,video/quicktime,video/webm,video/x-matroska"
                            className="hidden"
                            onChange={async (e) => {
                              const file = e.target.files?.[0];
                              e.target.value = "";
                              if (!file) return;
                              setError(null);
                              try {
                                const defaultLockMouth =
                                  selectedShot.type !== "lipsync"
                                    ? true
                                    : Boolean(selectedShot.lock_mouth);
                                const upd = await api.uploadDrivingVideo(
                                  project.id,
                                  selectedShot.id,
                                  file,
                                  { lock_mouth: defaultLockMouth }
                                );
                                onUpdated(upd, false);
                              } catch (err) {
                                setError(
                                  err instanceof Error
                                    ? err.message
                                    : "Failed to upload driving video"
                                );
                              }
                            }}
                          />
                        </label>
                      )}
                    </div>
                    {selectedShot.driving_video ? (
                      <div className="p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#D8D1C6] font-mono truncate">
                        {selectedShot.driving_video}
                      </div>
                    ) : (
                      <p className="text-[11px] text-[#7D766D]">
                        Optional short motion reference clip (.mp4, .mov, .webm, .mkv; 0.2–30s) to
                        drive choreography or body performance.
                      </p>
                    )}
                    <label className="inline-flex items-center gap-2 text-[11px] text-[#D8D1C6] cursor-pointer select-none">
                      <input
                        type="checkbox"
                        disabled={generationRunning}
                        checked={Boolean(selectedShot.lock_mouth)}
                        onChange={async (e) => {
                          const nextLock = e.target.checked;
                          setError(null);
                          try {
                            const upd = await api.updatePrompts(project.id, {
                              shots: [{ id: selectedShot.id, lock_mouth: nextLock }],
                            });
                            onUpdated(upd, false);
                          } catch (err) {
                            setError(
                              err instanceof Error
                                ? err.message
                                : "Failed to update lock mouth setting"
                            );
                          }
                        }}
                        className="rounded border-[#3A3630] bg-[#12110F] accent-[#2DD4BF]"
                      />
                      <span>
                        Lock mouth closed
                        {selectedShot.type !== "lipsync"
                          ? " (recommended for non-singing shots)"
                          : ""}
                      </span>
                    </label>
                  </div>
                )}

                {phase === "videos" && (
                  <div className="pt-3 border-t border-[#2E2B26] space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-[#E6DFD3] flex items-center gap-1.5">
                        <Volume2 className="w-3.5 h-3.5 text-[#60A5FA]" />
                        Sound effect (optional)
                      </span>
                      {selectedShot.sfx_path ? (
                        <button
                          type="button"
                          disabled={busyShotId !== null}
                          onClick={async () => {
                            setBusyShotId(selectedShot.id);
                            setError(null);
                            try {
                              const upd = await api.clearShotSfx(project.id, selectedShot.id);
                              onUpdated(upd, false);
                            } catch (err) {
                              setError(
                                err instanceof Error
                                  ? err.message
                                  : `Could not remove sound effect for ${selectedShot.id}`
                              );
                            } finally {
                              setBusyShotId(null);
                            }
                          }}
                          className="text-[#E5534B] hover:text-[#F6A6A1] inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
                        >
                          <Trash2 className="w-3 h-3" /> Remove
                        </button>
                      ) : (
                        <label
                          className={`text-[#60A5FA] hover:text-[#93C5FD] font-semibold cursor-pointer ${
                            busyShotId !== null ? "opacity-50 pointer-events-none" : ""
                          }`}
                        >
                          + Add a sound
                          <input
                            type="file"
                            accept="audio/*"
                            disabled={busyShotId !== null}
                            className="hidden"
                            onChange={async (e) => {
                              const file = e.target.files?.[0];
                              e.target.value = "";
                              if (!file) return;
                              setBusyShotId(selectedShot.id);
                              setError(null);
                              try {
                                const upd = await api.uploadShotSfx(project.id, selectedShot.id, file);
                                onUpdated(upd, false);
                              } catch (err) {
                                setError(
                                  err instanceof Error
                                    ? err.message
                                    : `Could not upload sound effect for ${selectedShot.id}`
                                );
                              } finally {
                                setBusyShotId(null);
                              }
                            }}
                          />
                        </label>
                      )}
                    </div>
                    {selectedShot.sfx_path ? (
                      <div className="p-2.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#D8D1C6] font-mono truncate">
                        {selectedShot.sfx_path}
                      </div>
                    ) : (
                      <p className="text-[11px] text-[#7D766D]">
                        Attach optional foley/SFX; the song mix automatically ducks underneath.
                      </p>
                    )}
                  </div>
                )}
              </div>
            ) : (
              <div className="h-[620px] min-h-0 flex flex-col overflow-hidden">
                <CoDirectorPanel
                  embedded
                  project={project}
                  focusedShotId={selectedShot.id}
                  onSelectShot={(sid) => sid && setSelectedId(sid)}
                  onClose={() => setInspectorTab("shot")}
                  onProjectUpdated={(proj) => onUpdated(proj, false)}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {/* Bottom Interactive Shot Filmstrip Timeline */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-semibold text-[#F4EFE6]">
            All shots ({shots.length} shots · {manifest.duration.toFixed(1)}s)
          </span>
          <span className="text-[11px] text-[#A8A095]">
            Shortcuts: <kbd className="px-1.5 py-0.5 rounded bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]">A</kbd>{" "}
            Approve ·{" "}
            <kbd className="px-1.5 py-0.5 rounded bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]">R</kbd> Redo ·{" "}
            <kbd className="px-1.5 py-0.5 rounded bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]">C</kbd> Ask the AI ·{" "}
            <kbd className="px-1.5 py-0.5 rounded bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]">←/→</kbd> Navigate
          </span>
        </div>

        <div className="flex items-stretch gap-2 overflow-x-auto pb-1">
          {shots.map((shot) => {
            const st = getActiveAttempt(shot.still);
            const approved = approvals[shot.id] === "approved";
            const attn = shotNeedsAttention(shot, approvals[shot.id], phase);
            const isSel = shot.id === selectedShot.id;
            const isPicked = picked.has(shot.id);
            const shotLyrics = resolveShotLyrics(shot, project.analysis);
            return (
              <button
                key={shot.id}
                type="button"
                aria-pressed={chooseMode ? isPicked : undefined}
                title={shotLyrics ? `"${shotLyrics}"` : undefined}
                onClick={() => (chooseMode ? togglePick(shot.id) : setSelectedId(shot.id))}
                className={`w-[144px] p-2 rounded-xl border text-left transition cursor-pointer flex flex-col gap-1.5 shrink-0 ${
                  chooseMode && isPicked
                    ? "bg-[#F26430]/20 border-[#F26430]"
                    : isSel && !chooseMode
                      ? "bg-[#F26430]/12 border-[#F26430]"
                      : "bg-[#12110F] border-[#2E2B26] hover:border-[#47423A]"
                }`}
              >
                <div className="flex items-center justify-between text-[11px]">
                  <span
                    className={`font-mono font-bold inline-flex items-center gap-1 ${
                      isSel ? "text-[#F26430]" : "text-[#60A5FA]"
                    }`}
                  >
                    {chooseMode && (
                      <span
                        aria-hidden="true"
                        className={`w-3 h-3 rounded-sm border inline-flex items-center justify-center ${
                          isPicked ? "bg-[#F26430] border-[#F26430]" : "border-[#5C564D]"
                        }`}
                      >
                        {isPicked && <Check className="w-2.5 h-2.5 text-[#141311]" />}
                      </span>
                    )}
                    {shotLabel(shot.id)}
                  </span>
                  <span
                    className={`w-2.5 h-2.5 rounded-full ${
                      approved ? "bg-[#2DD4BF]" : attn ? "bg-[#F0A500]" : "bg-[#5C564D]"
                    }`}
                  />
                </div>
                <div className="aspect-video w-full rounded-md overflow-hidden bg-[#191714] border border-[#2E2B26]">
                  {st?.path ? (
                    <img
                      src={projectFileUrl(project.id, st.path, `${st.number}_${project.updated_at}`)}
                      alt={shot.id}
                      className="w-full h-full object-cover"
                    />
                  ) : null}
                </div>
                <div className="flex items-center justify-between text-[10px] text-[#A8A095]">
                  <span className="truncate flex items-center gap-1">
                    {shot.type}
                    {isOpeningShot(shot, openingSeconds) && (
                      <span className="px-1 rounded bg-[#F26430]/20 text-[#FFB394] text-[9px] font-semibold">
                        Opening
                      </span>
                    )}
                  </span>
                  {shot.continuity === "continue" && <Link2 className="w-3 h-3 text-[#60A5FA]" />}
                </div>
                {shotLyrics ? (
                  <div className="text-[10px] italic text-[#93C5FD] truncate">
                    &ldquo;{shotLyrics}&rdquo;
                  </div>
                ) : shot.section ? (
                  <div className="text-[10px] text-[#7D766D] truncate">{shot.section}</div>
                ) : null}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};
