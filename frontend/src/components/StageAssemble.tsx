// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  Film,
  Download,
  Sparkles,
  CheckCircle2,
  ChevronDown,
  Play,
  BarChart3,
  Trash2,
  Bell,
  Loader2,
  AlertTriangle,
  Clapperboard,
  Copy,
  Disc3,
  ListMusic,
  Sliders,
  Activity,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import { resolveShotLyrics } from "../lib/shotLyrics";
import {
  getBrowserNotificationPermission,
  requestBrowserNotificationPermission,
  type NotificationPermissionState,
} from "../lib/notifications";
import {
  getActiveAttempt,
  type BroadcastAudioReport,
  type CleanupPlan,
  type ColorGradePreset,
  type FinalRenderResolution,
  type LetterboxAspect,
  type MixHudPosition,
  type MixLoopBlend,
  type MixVisualPacing,
  type MixVisualSource,
  type ProjectDetail,
  type TransitionMode,
  type VideoEncoder,
} from "../types";
import { LiveGenerationBar } from "./LiveGenerationBar";
import { ShortsGeneratorPanel } from "./ShortsGeneratorPanel";
import { SimpleMarkdown } from "./SimpleMarkdown";
import { shotLabel } from "../lib/friendlyLabels";
import { assembledPreviewCacheKey, shouldAutoBuildDraftPreview } from "../lib/draftPreviewUtils";

interface StageAssembleProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail) => void;
}

export const StageAssemble: React.FC<StageAssembleProps> = ({ project, onUpdated }) => {
  const manifest = project.manifest;
  const previewVideoRef = useRef<HTMLVideoElement | null>(null);
  const activeProjectIdRef = useRef<string>(project.id);
  activeProjectIdRef.current = project.id;
  const autoAssembledProjectIdRef = useRef<string | null>(null);
  const [assembling, setAssembling] = useState(false);
  const [showFinishing, setShowFinishing] = useState(false);
  const [startingFinal, setStartingFinal] = useState(false);
  const [cancellingFinal, setCancellingFinal] = useState(false);
  const [selectedChapter, setSelectedChapter] = useState<string>("all");
  const [rebuildCache, setRebuildCache] = useState<boolean>(false);
  const [copiedChapters, setCopiedChapters] = useState<boolean>(false);
  const resolution: FinalRenderResolution = "1080p";
  const [notifPermission, setNotifPermission] = useState<NotificationPermissionState>(() =>
    getBrowserNotificationPermission()
  );
  const [cleanupPlan, setCleanupPlan] = useState<CleanupPlan | null>(null);
  const [cleaning, setCleaning] = useState(false);
  const [cleanupError, setCleanupError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // mvdirector 0.8+ finishing & broadcast audio QC state
  const ps = project.pipeline_settings;
  const [colorGrade, setColorGrade] = useState<ColorGradePreset>(ps?.color_grade ?? "none");
  const [filmGrain, setFilmGrain] = useState<number>(ps?.film_grain ?? 0);
  const [letterboxAspect, setLetterboxAspect] = useState<LetterboxAspect>(
    ps?.letterbox_aspect ?? "none"
  );
  const [transition, setTransition] = useState<TransitionMode>(ps?.transition ?? "cut");
  const [transitionSeconds, setTransitionSeconds] = useState<number>(
    ps?.transition_seconds ?? 0
  );
  const [colorDriftCorrection, setColorDriftCorrection] = useState<boolean>(
    Boolean(ps?.color_drift_correction)
  );
  const [syncDelayComp, setSyncDelayComp] = useState<boolean>(
    Boolean(ps?.sync_delay_compensation)
  );
  const [stripMetadata, setStripMetadata] = useState<boolean>(ps?.strip_metadata ?? true);
  const [encoder, setEncoder] = useState<VideoEncoder>(ps?.encoder ?? "libx264");
  const [assemblyWorkers, setAssemblyWorkers] = useState<number>(ps?.assembly_workers ?? 1);
  const [assemblyIntercut, setAssemblyIntercut] = useState<boolean>(
    Boolean(ps?.assembly_intercut)
  );
  const [intercutMinIntensity, setIntercutMinIntensity] = useState<number>(
    ps?.assembly_intercut_min_intensity ?? 0.7
  );
  const [intercutAnticipation, setIntercutAnticipation] = useState<number>(
    ps?.assembly_intercut_anticipation_frames ?? 1
  );
  // WeaveShift / Long-Form Mix HUD & loop state
  const [mixVisualSource, setMixVisualSource] = useState<MixVisualSource>(
    ps?.mix_visual_source ?? "clips"
  );
  const [mixVisualPacing, setMixVisualPacing] = useState<MixVisualPacing>(
    ps?.mix_visual_pacing ?? project.mix_config?.visual_pacing ?? "visual_acts"
  );
  const [mixLoopBlend, setMixLoopBlend] = useState<MixLoopBlend>(ps?.mix_loop_blend ?? "xfade");
  const [mixBeatPulse, setMixBeatPulse] = useState<number>(ps?.mix_beat_pulse ?? 0.35);
  const [mixHudEnabled, setMixHudEnabled] = useState<boolean>(ps?.mix_hud_enabled ?? true);
  const [mixHudSpectrum, setMixHudSpectrum] = useState<boolean>(ps?.mix_hud_show_spectrum ?? true);
  const [mixHudWatermark, setMixHudWatermark] = useState<string>(ps?.mix_hud_watermark ?? "");
  const [mixHudPosition, setMixHudPosition] = useState<MixHudPosition>(
    ps?.mix_hud_position ?? "bottom_left"
  );
  const [savingFinishing, setSavingFinishing] = useState(false);
  const [finishingSaved, setFinishingSaved] = useState(false);
  const [audioQc, setAudioQc] = useState<BroadcastAudioReport | null>(null);
  const [runningAudioQc, setRunningAudioQc] = useState(false);
  const [cleanupRetentionDays, setCleanupRetentionDays] = useState<string>("");

  useEffect(() => {
    const s = project.pipeline_settings;
    setColorGrade(s?.color_grade ?? "none");
    setFilmGrain(s?.film_grain ?? 0);
    setLetterboxAspect(s?.letterbox_aspect ?? "none");
    setTransition(s?.transition ?? "cut");
    setTransitionSeconds(s?.transition_seconds ?? 0);
    setColorDriftCorrection(Boolean(s?.color_drift_correction));
    setSyncDelayComp(Boolean(s?.sync_delay_compensation));
    setStripMetadata(s?.strip_metadata ?? true);
    setEncoder(s?.encoder ?? "libx264");
    setAssemblyWorkers(s?.assembly_workers ?? 1);
    setAssemblyIntercut(Boolean(s?.assembly_intercut));
    setIntercutMinIntensity(s?.assembly_intercut_min_intensity ?? 0.7);
    setIntercutAnticipation(s?.assembly_intercut_anticipation_frames ?? 1);
    setMixVisualSource(s?.mix_visual_source ?? "clips");
    setMixVisualPacing(s?.mix_visual_pacing ?? project.mix_config?.visual_pacing ?? "visual_acts");
    setMixLoopBlend(s?.mix_loop_blend ?? "xfade");
    setMixBeatPulse(s?.mix_beat_pulse ?? 0.35);
    setMixHudEnabled(s?.mix_hud_enabled ?? true);
    setMixHudSpectrum(s?.mix_hud_show_spectrum ?? true);
    setMixHudWatermark(s?.mix_hud_watermark ?? "");
    setMixHudPosition(s?.mix_hud_position ?? "bottom_left");
  }, [
    project.id,
    project.pipeline_settings?.color_grade,
    project.pipeline_settings?.film_grain,
    project.pipeline_settings?.letterbox_aspect,
    project.pipeline_settings?.transition,
    project.pipeline_settings?.transition_seconds,
    project.pipeline_settings?.color_drift_correction,
    project.pipeline_settings?.sync_delay_compensation,
    project.pipeline_settings?.strip_metadata,
    project.pipeline_settings?.encoder,
    project.pipeline_settings?.assembly_workers,
    project.pipeline_settings?.assembly_intercut,
    project.pipeline_settings?.assembly_intercut_min_intensity,
    project.pipeline_settings?.assembly_intercut_anticipation_frames,
    project.pipeline_settings?.mix_visual_source,
    project.pipeline_settings?.mix_visual_pacing,
    project.mix_config?.visual_pacing,
    project.pipeline_settings?.mix_loop_blend,
    project.pipeline_settings?.mix_beat_pulse,
    project.pipeline_settings?.mix_hud_enabled,
    project.pipeline_settings?.mix_hud_show_spectrum,
    project.pipeline_settings?.mix_hud_watermark,
    project.pipeline_settings?.mix_hud_position,
  ]);

  useEffect(() => {
    setAssembling(false);
    setStartingFinal(false);
    setCancellingFinal(false);
    setCleaning(false);
    setError(null);
    setCleanupError(null);
    setAudioQc(null);
    setFinishingSaved(false);
    setCleanupPlan(null);
    setCleanupRetentionDays("");
  }, [project.id]);

  const isMixMode = (manifest?.mode || project.mode) === "mix";
  const usesStillsOnly = Boolean(isMixMode && project.mix_config?.visual_source === "stills");
  const chapters = manifest?.chapters || [];
  const shots = manifest?.shots ?? [];
  const approvedStillCount = shots.filter((s) => project.still_approvals[s.id] === "approved").length;
  const approvedVideoCount = shots.filter((s) => project.video_approvals[s.id] === "approved").length;
  const allVideosApproved =
    shots.length > 0 &&
    shots.every(
      (s) =>
        (usesStillsOnly ? project.still_approvals[s.id] : project.video_approvals[s.id]) ===
        "approved"
    );
  const finalRender = project.final_render ?? null;
  const isFinalRendering =
    finalRender?.status === "queued" || finalRender?.status === "running";

  const persistFinishingSettings = async (): Promise<boolean> => {
    setSavingFinishing(true);
    setFinishingSaved(false);
    try {
      const updated = await api.updateSettings(project.id, {
        color_grade: colorGrade,
        film_grain: filmGrain,
        letterbox_aspect: letterboxAspect,
        transition,
        transition_seconds: transition === "cut" ? 0 : transitionSeconds,
        color_drift_correction: colorDriftCorrection,
        sync_delay_compensation: syncDelayComp,
        strip_metadata: stripMetadata,
        encoder,
        assembly_workers: Math.min(8, Math.max(1, Math.trunc(assemblyWorkers || 1))),
        ...(!isMixMode
          ? {
              assembly_intercut: assemblyIntercut,
              assembly_intercut_min_intensity: Math.min(
                1,
                Math.max(0, Number.isFinite(intercutMinIntensity) ? intercutMinIntensity : 0.7)
              ),
              assembly_intercut_anticipation_frames: Math.min(
                3,
                Math.max(0, Math.trunc(Number.isFinite(intercutAnticipation) ? intercutAnticipation : 1))
              ),
            }
          : {}),
        ...(isMixMode
          ? {
              mix_visual_source: mixVisualSource,
              mix_visual_pacing: mixVisualPacing,
              mix_loop_blend: mixLoopBlend,
              mix_beat_pulse: mixBeatPulse,
              mix_hud_enabled: mixHudEnabled,
              mix_hud_show_spectrum: mixHudSpectrum,
              mix_hud_watermark: mixHudWatermark,
              mix_hud_position: mixHudPosition,
            }
          : {}),
      });
      onUpdated(updated);
      setFinishingSaved(true);
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save finishing settings");
      return false;
    } finally {
      setSavingFinishing(false);
    }
  };

  const handleRunAudioQc = async () => {
    setError(null);
    setRunningAudioQc(true);
    try {
      const report = await api.getAudioQc(project.id);
      setAudioQc(report);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Broadcast Audio QC failed");
    } finally {
      setRunningAudioQc(false);
    }
  };

  const handleAssemble = async (force: boolean, skipPersistFinishing = false) => {
    const targetProjectId = project.id;
    setError(null);
    if (!skipPersistFinishing) {
      const ok = await persistFinishingSettings();
      if (!ok || activeProjectIdRef.current !== targetProjectId) return;
    }
    setAssembling(true);
    try {
      const updated = await api.assembleVideo(
        targetProjectId,
        force,
        true,
        isMixMode
          ? {
              chapters: selectedChapter !== "all" ? [selectedChapter] : undefined,
              rebuild_cache: rebuildCache,
            }
          : undefined
      );
      if (activeProjectIdRef.current === targetProjectId) {
        onUpdated(updated);
      }
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Assembly failed");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setAssembling(false);
      }
    }
  };

  useEffect(() => {
    if (
      !shouldAutoBuildDraftPreview({
        projectId: project.id,
        hasManifest: Boolean(manifest),
        allVideosApproved,
        hasAssembledPreview: Boolean(project.assembled_video_path),
        assembling,
        isFinalRendering,
        lastAutoAttemptProjectId: autoAssembledProjectIdRef.current,
      })
    ) {
      return;
    }
    autoAssembledProjectIdRef.current = project.id;
    void handleAssemble(false, true);
  }, [
    project.id,
    manifest,
    allVideosApproved,
    project.assembled_video_path,
    assembling,
    isFinalRendering,
  ]);

  const handleStartFinalRender = async () => {
    const targetProjectId = project.id;
    setError(null);
    // Request desktop notification permission synchronously inside the user gesture
    // without blocking the render request (Firefox and ignored prompts can leave
    // Notification.requestPermission() pending indefinitely).
    void requestBrowserNotificationPermission().then((perm) => setNotifPermission(perm));
    const ok = await persistFinishingSettings();
    if (!ok || activeProjectIdRef.current !== targetProjectId) return;
    setStartingFinal(true);
    try {
      const updated = await api.startFinalRender(targetProjectId, resolution);
      if (activeProjectIdRef.current !== targetProjectId) return;
      onUpdated(updated);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Failed to start offline final render");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setStartingFinal(false);
      }
    }
  };

  const handleCancelFinalRender = async () => {
    const targetProjectId = project.id;
    setError(null);
    setCancellingFinal(true);
    try {
      const updated = await api.cancelFinalRender(targetProjectId);
      if (activeProjectIdRef.current !== targetProjectId) return;
      onUpdated(updated);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        setError(err instanceof Error ? err.message : "Failed to cancel final render");
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setCancellingFinal(false);
      }
    }
  };

  const handleEnableNotifications = async () => {
    const perm = await requestBrowserNotificationPermission();
    setNotifPermission(perm);
  };

  const handleCleanup = async (execute: boolean) => {
    const targetProjectId = project.id;
    setError(null);
    setCleanupError(null);
    setCleaning(true);
    try {
      const retentionDays = cleanupRetentionDays ? Number(cleanupRetentionDays) : null;
      const plan = execute
        ? await api.runCleanup(targetProjectId, retentionDays)
        : await api.previewCleanup(targetProjectId, retentionDays);
      if (activeProjectIdRef.current !== targetProjectId) return;
      setCleanupPlan(plan);
    } catch (err) {
      if (activeProjectIdRef.current === targetProjectId) {
        const msg = err instanceof Error ? err.message : "Cleanup failed";
        setCleanupError(msg);
        setError(msg);
      }
    } finally {
      if (activeProjectIdRef.current === targetProjectId) {
        setCleaning(false);
      }
    }
  };

  const seekTo = (seconds: number) => {
    if (previewVideoRef.current) {
      previewVideoRef.current.currentTime = seconds;
      previewVideoRef.current.play().catch(() => {});
    }
  };

  const previewUrl = project.assembled_video_path
    ? projectFileUrl(project.id, project.assembled_video_path, assembledPreviewCacheKey(project))
    : null;
  const isDraftCutStale = Boolean(project.assembled_video_stale);
  const staleShotIds = project.assembled_stale_shot_ids ?? [];
  const staleShotIdSet = new Set(staleShotIds);

  const finalMasterUrl =
    finalRender?.status === "completed" && finalRender.output_path
      ? projectFileUrl(
          project.id,
          finalRender.output_path,
          finalRender.finished_at ?? project.updated_at
        )
      : null;

  const firstStillPath = shots
    .map((s) => getActiveAttempt(s.still)?.path ?? null)
    .find((p): p is string => Boolean(p));

  const masterPosterUrl = firstStillPath
    ? projectFileUrl(project.id, firstStillPath, project.updated_at)
    : undefined;

  const renderPercent =
    finalRender && finalRender.total_shots > 0
      ? Math.min(100, Math.round((finalRender.completed_shots / finalRender.total_shots) * 100))
      : 0;

  const sidecarUrl = project.chapters_sidecar_path
    ? projectFileUrl(project.id, project.chapters_sidecar_path, project.updated_at)
    : null;

  const handleCopyYoutubeChapters = async () => {
    if (!project.youtube_chapters_text) return;
    try {
      await navigator.clipboard.writeText(project.youtube_chapters_text);
      setCopiedChapters(true);
      window.setTimeout(() => setCopiedChapters(false), 2000);
    } catch {
      // Ignore clipboard failure in unsupported contexts
    }
  };

  if (!manifest) return null;

  return (
    <div className="max-w-5xl mx-auto space-y-6">
      {/* Header Banner — Stage 6A: Fast Draft Preview Assembly */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] border-l-[3px] border-l-[#F0A500] rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-[#F0A500]">
            Free Draft Preview · No GPU Needed
          </span>
          <h2 className="text-xl font-bold text-[#F4EFE6] mt-0.5">
            {isMixMode
              ? "Watch a quick preview of your mix video"
              : "Watch a quick preview of your video"}
          </h2>
          <p className="text-xs text-[#A8A095] mt-1">
            {isMixMode
              ? "Free local CPU assembly — joins each chapter's loops with the mix and on-screen track names. Unchanged chapters are reused, so a remake is quick."
              : "Free local CPU assembly (no GPU required) — joins your clips with the full song at native clip resolution so you can check timing and cuts before making the final video."}
          </p>
          {isMixMode && (
            <div className="flex flex-wrap items-center gap-3 mt-3">
              <span className="text-[11px] px-2.5 py-1 rounded-full bg-[#2DD4BF]/15 border border-[#2DD4BF]/35 text-[#8EECE1] font-semibold">
                Cached Segments: {project.cached_segments_count ?? 0} / {chapters.length}
              </span>
              {chapters.length > 0 && (
                <select
                  value={selectedChapter}
                  onChange={(e) => setSelectedChapter(e.target.value)}
                  aria-label="Target chapter to re-render"
                  className="px-2.5 py-1 rounded-lg bg-[#12110F] border border-[#3A3630] text-xs text-[#F4EFE6] focus:outline-none focus:border-[#F26430]"
                >
                  <option value="all">Use Segment Cache (All Chapters)</option>
                  {chapters.map((ch) => (
                    <option key={ch.id} value={ch.id}>
                      Force Re-render {ch.id}: {ch.title}
                    </option>
                  ))}
                </select>
              )}
              <label className="flex items-center gap-1.5 text-xs text-[#D8D1C6] cursor-pointer">
                <input
                  type="checkbox"
                  checked={rebuildCache}
                  onChange={(e) => setRebuildCache(e.target.checked)}
                  className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                />
                <span>Rebuild all segments (--rebuild-cache)</span>
              </label>
            </div>
          )}
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          {!allVideosApproved && (
            <button
              type="button"
              disabled={assembling}
              onClick={() => handleAssemble(true)}
              title="Joins the clips you have so far with the full song on CPU (no GPU needed). Shots without a clip hold their still, so you can check pacing before rendering every clip."
              className="px-4 py-2.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#F0A500]/40 text-[#F8C85C] text-xs font-semibold transition cursor-pointer disabled:opacity-50"
            >
              {assembling
                ? "Making free preview..."
                : "Free preview now (pictures fill in missing clips)"}
            </button>
          )}

          <button
            type="button"
            disabled={assembling || !allVideosApproved}
            onClick={() => handleAssemble(false)}
            className="px-6 py-2.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold shadow-lg shadow-[#F26430]/20 flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            <Sparkles className="w-4 h-4" />
            {assembling
              ? "Making free draft preview..."
              : project.assembled_video_path
                ? "Remake free draft preview"
                : "Make free draft preview"}
          </button>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
          {error}
        </div>
      )}

      {/* Color, sound check and encoder options: optional, so folded away by default */}
      <button
        type="button"
        aria-expanded={showFinishing}
        onClick={() => setShowFinishing((prev) => !prev)}
        className="w-full px-4 py-3 rounded-xl bg-[#1D1B18] border border-[#2E2B26] hover:border-[#47423A] text-left flex items-center justify-between gap-3 cursor-pointer transition"
      >
        <span className="text-xs font-semibold text-[#E6DFD3]">
          Color, sound check &amp; advanced options{" "}
          <span className="font-normal text-[#7D766D]">(optional)</span>
        </span>
        <ChevronDown
          className={`w-4 h-4 text-[#A8A095] shrink-0 transition ${showFinishing ? "rotate-180" : ""}`}
        />
      </button>
      {showFinishing && (
        <>
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-8 bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h3 className="text-xs font-bold text-[#F4EFE6] flex items-center gap-1.5">
                  <Sliders className="w-4 h-4 text-[#F0A500]" />
                  {isMixMode
                    ? "Look Packages, Mix HUD & Loop Finishing"
                    : "Color & finishing"}
                </h3>
                <p className="text-[11px] text-[#A8A095] mt-0.5">
                  Pick a 1-click Look Package or customize grade, grain, and transitions underneath.
                </p>
              </div>
              <button
                type="button"
                disabled={savingFinishing}
                onClick={persistFinishingSettings}
                className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[11px] font-semibold text-[#F4EFE6] cursor-pointer disabled:opacity-50"
              >
                {savingFinishing ? "Saving..." : finishingSaved ? "Saved ✓" : "Save Finishing"}
              </button>
            </div>

            {/* Curated 1-Click Look Packages */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              {(
                [
                  {
                    name: "35mm Nocturne",
                    desc: "CineStill · Grain 10 · Blend",
                    dot: "bg-[#3B82F6]",
                    grade: "cinestill_night",
                    grain: 10,
                    trans: "blend",
                    transSec: 0.15,
                    pulse: 0.4,
                  },
                  {
                    name: "Clean Minimal",
                    desc: "Neutral · Grain 0 · Hard Cut",
                    dot: "bg-[#A8A095]",
                    grade: "neutral_film",
                    grain: 0,
                    trans: "cut",
                    transSec: 0,
                    pulse: 0.15,
                  },
                  {
                    name: "Analog Lo-Fi",
                    desc: "Faded Pastel · Grain 16",
                    dot: "bg-[#F0A500]",
                    grade: "faded_pastel",
                    grain: 16,
                    trans: "blend",
                    transSec: 0.2,
                    pulse: 0.25,
                  },
                  {
                    name: "Club Visual",
                    desc: "Portra Dusk · Whip · Pulse",
                    dot: "bg-[#F26430]",
                    grade: "portra_dusk",
                    grain: 6,
                    trans: "whip",
                    transSec: 0.15,
                    pulse: 0.55,
                  },
                ] as Array<{
                  name: string;
                  desc: string;
                  dot: string;
                  grade: ColorGradePreset;
                  grain: number;
                  trans: TransitionMode;
                  transSec: number;
                  pulse: number;
                }>
              ).map((pkg) => (
                <button
                  key={pkg.name}
                  type="button"
                  onClick={() => {
                    setColorGrade(pkg.grade);
                    setFilmGrain(pkg.grain);
                    setTransition(pkg.trans);
                    setTransitionSeconds(pkg.transSec);
                    setMixBeatPulse(pkg.pulse);
                    setFinishingSaved(false);
                  }}
                  className={`p-2.5 rounded-xl border text-left transition cursor-pointer ${
                    colorGrade === pkg.grade && filmGrain === pkg.grain
                      ? "bg-[#26231F] border-[#F0A500]"
                      : "bg-[#12110F] hover:bg-[#221F1B] border-[#2E2B26] hover:border-[#47423A]"
                  }`}
                >
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-[#F4EFE6]">
                    <span className={`w-2 h-2 rounded-full shrink-0 ${pkg.dot}`} />
                    <span className="truncate">{pkg.name}</span>
                  </div>
                  <div className="text-[10px] text-[#A8A095] truncate mt-0.5">{pkg.desc}</div>
                </button>
              ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <label className="space-y-1 text-[11px] text-[#D8D1C6]">
                <span className="block text-[#A8A095]">RGB Color Grade Preset</span>
                <select
                  value={colorGrade}
                  onChange={(e) => setColorGrade(e.target.value as ColorGradePreset)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                >
                  <option value="none">None (Raw)</option>
                  <option value="portra_dusk">Portra Dusk</option>
                  <option value="cinestill_night">CineStill Night</option>
                  <option value="faded_pastel">Faded Pastel</option>
                  <option value="neutral_film">Neutral Film</option>
                  <option value="kodak_2383">Kodak 2383</option>
                  <option value="teal_amber">Teal &amp; Amber</option>
                  <option value="neon_noir">Neon Noir</option>
                  <option value="warm_35mm">Warm 35mm</option>
                  <option value="bleach_bypass">Bleach Bypass</option>
                </select>
              </label>

              <label className="space-y-1 text-[11px] text-[#D8D1C6]">
                <span className="block text-[#A8A095]">
                  Film Grain ({filmGrain.toFixed(0)} / 25)
                </span>
                <input
                  type="range"
                  min={0}
                  max={25}
                  step={1}
                  value={filmGrain}
                  onChange={(e) => setFilmGrain(Number(e.target.value))}
                  className="w-full accent-[#F26430] mt-1.5"
                />
              </label>

              <div className="space-y-1 text-[11px] text-[#D8D1C6]">
                <span className="block text-[#A8A095]">Beat-Preserving Transition</span>
                <div className="flex items-center gap-1.5">
                  <select
                    value={transition}
                    onChange={(e) => {
                      const next = e.target.value as TransitionMode;
                      setTransition(next);
                      if (next !== "cut" && transitionSeconds === 0) {
                        setTransitionSeconds(0.15);
                      }
                    }}
                    className="flex-1 px-2 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                  >
                    <option value="cut">Hard Cut</option>
                    <option value="blend">Cross-Blend</option>
                    <option value="whip">Whip Pan (Left)</option>
                    <option value="whip_right">Whip Pan (Right)</option>
                    <option value="flash">Flash</option>
                    <option value="dip_black">Dip to Black</option>
                  </select>
                  {transition !== "cut" && (
                    <input
                      type="number"
                      min={0.05}
                      max={1.0}
                      step={0.05}
                      value={transitionSeconds}
                      onChange={(e) => setTransitionSeconds(Number(e.target.value) || 0)}
                      title="Overlap seconds (capped to real tail handles)"
                      className="w-16 px-2 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs font-mono text-[#F4EFE6]"
                    />
                  )}
                </div>
              </div>
            </div>

            <div className="flex flex-wrap gap-4 pt-1 text-[11px] text-[#D8D1C6]">
              <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={colorDriftCorrection}
                  onChange={(e) => setColorDriftCorrection(e.target.checked)}
                  className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                />
                <span>Color-drift correction (continue seams)</span>
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={syncDelayComp}
                  onChange={(e) => setSyncDelayComp(e.target.checked)}
                  className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                />
                <span>Lip-sync delay compensation</span>
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={stripMetadata}
                  onChange={(e) => setStripMetadata(e.target.checked)}
                  className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                />
                <span>Strip container metadata</span>
              </label>
              {!isMixMode && (
                <label
                  className="inline-flex items-center gap-1.5 cursor-pointer select-none"
                  title="Beat-lock intercuts contiguous high-intensity non-lipsync shots at assembly time with zero extra GPU renders."
                >
                  <input
                    type="checkbox"
                    checked={assemblyIntercut}
                    onChange={(e) => {
                      setAssemblyIntercut(e.target.checked);
                      setFinishingSaved(false);
                    }}
                    className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                  />
                  <span>Beat-locked assembly intercut</span>
                </label>
              )}
            </div>

            {!isMixMode && assemblyIntercut && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 border-t border-[#2E2B26] text-[11px]">
                <label className="space-y-1 text-[#D8D1C6]">
                  <span className="block text-[#A8A095]">
                    Intercut Min Intensity ({Math.round(intercutMinIntensity * 100)}%)
                  </span>
                  <input
                    type="range"
                    min={0}
                    max={1}
                    step={0.05}
                    value={intercutMinIntensity}
                    onChange={(e) => {
                      setIntercutMinIntensity(Number(e.target.value));
                      setFinishingSaved(false);
                    }}
                    className="w-full accent-[#F26430] mt-1"
                  />
                </label>
                <label className="space-y-1 text-[#D8D1C6]">
                  <span className="block text-[#A8A095]">
                    Beat Anticipation ({intercutAnticipation}f early)
                  </span>
                  <select
                    value={intercutAnticipation}
                    onChange={(e) => {
                      setIntercutAnticipation(Number(e.target.value));
                      setFinishingSaved(false);
                    }}
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                  >
                    <option value={0}>0 frames (exact beat)</option>
                    <option value={1}>1 frame early (recommended)</option>
                    <option value={2}>2 frames early</option>
                    <option value={3}>3 frames early</option>
                  </select>
                </label>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-2 border-t border-[#2E2B26] text-[11px]">
              <label className="space-y-1 text-[#D8D1C6]">
                <span className="block text-[#A8A095]">Cinema Letterbox Bars</span>
                <select
                  aria-label="Cinema Letterbox Bars"
                  value={letterboxAspect}
                  onChange={(e) => {
                    setLetterboxAspect(e.target.value as LetterboxAspect);
                    setFinishingSaved(false);
                  }}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                >
                  <option value="none">None (16:9)</option>
                  <option value="21:9">21:9 Cinemascope</option>
                  <option value="2.39:1">2.39:1 Anamorphic</option>
                </select>
              </label>
              <label className="space-y-1 text-[#D8D1C6]">
                <span className="block text-[#A8A095]">FFmpeg Video Encoder</span>
                <select
                  value={encoder}
                  onChange={(e) => {
                    setEncoder(e.target.value as VideoEncoder);
                    setFinishingSaved(false);
                  }}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                >
                  <option value="libx264">Software H.264 (libx264)</option>
                  <option value="auto">Auto (prefer hardware GPU)</option>
                  <option value="h264_videotoolbox">Apple VideoToolbox (macOS)</option>
                  <option value="h264_nvenc">NVIDIA NVENC</option>
                </select>
              </label>
              <label className="space-y-1 text-[#D8D1C6]">
                <span className="block text-[#A8A095]">
                  Parallel Assembly Workers ({assemblyWorkers})
                </span>
                <input
                  type="range"
                  min={1}
                  max={8}
                  step={1}
                  value={assemblyWorkers}
                  onChange={(e) => {
                    setAssemblyWorkers(Number(e.target.value));
                    setFinishingSaved(false);
                  }}
                  className="w-full accent-[#1FB6A6] mt-1.5"
                />
              </label>
            </div>

            {/* WeaveShift Long-Form Mix HUD & Loop Controls */}
            {isMixMode && (
              <div className="pt-3 border-t border-[#2E2B26] space-y-3 text-[11px]">
                <div className="font-semibold text-[#2DD4BF] uppercase tracking-wider text-[10px]">
                  WeaveShift Mix HUD &amp; Circular Loops
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                  <label className="space-y-1 text-[#D8D1C6]">
                    <span className="block text-[#A8A095]">Visual Pacing</span>
                    <select
                      value={mixVisualPacing}
                      onChange={(e) => {
                        setMixVisualPacing(e.target.value as MixVisualPacing);
                        setFinishingSaved(false);
                      }}
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                    >
                      <option value="visual_acts">Visual Acts (Cohesive Chapters)</option>
                      <option value="living_scene">Living Scene (1 Loop / Track)</option>
                      <option value="unified_pool">Unified Mix Pool (Shuffled)</option>
                      <option value="per_track">Per-Track Loops (Isolated)</option>
                    </select>
                  </label>
                  <label className="space-y-1 text-[#D8D1C6]">
                    <span className="block text-[#A8A095]">Loop Source</span>
                    <select
                      value={mixVisualSource}
                      onChange={(e) => {
                        setMixVisualSource(e.target.value as MixVisualSource);
                        setFinishingSaved(false);
                      }}
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                    >
                      <option value="clips">Animated I2V Loops</option>
                      <option value="stills">Drifting Hero Stills</option>
                    </select>
                  </label>
                  <label className="space-y-1 text-[#D8D1C6]">
                    <span className="block text-[#A8A095]">
                      {mixVisualPacing === "living_scene"
                        ? "Loop Blend (Smoothstep — Living Scene)"
                        : "Loop Blend"}
                    </span>
                    <select
                      disabled={mixVisualPacing === "living_scene"}
                      value={mixVisualPacing === "living_scene" ? "smoothstep" : mixLoopBlend}
                      onChange={(e) => {
                        setMixLoopBlend(e.target.value as MixLoopBlend);
                        setFinishingSaved(false);
                      }}
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] disabled:opacity-60"
                    >
                      <option value="smoothstep">Smoothstep</option>
                      <option value="xfade">Crossfade</option>
                    </select>
                  </label>
                  <label className="space-y-1 text-[#D8D1C6]">
                    <span className="block text-[#A8A095]">
                      BPM Beat Pulse ({Math.round(mixBeatPulse * 100)}%)
                    </span>
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      value={mixBeatPulse}
                      onChange={(e) => {
                        setMixBeatPulse(Number(e.target.value));
                        setFinishingSaved(false);
                      }}
                      className="w-full accent-[#3B82F6] mt-1.5"
                    />
                  </label>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-center">
                  <input
                    type="text"
                    value={mixHudWatermark}
                    onChange={(e) => setMixHudWatermark(e.target.value)}
                    placeholder="HUD Watermark label (optional)"
                    className="px-3 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#6E685F]"
                  />
                  <div className="flex flex-wrap items-center gap-3 text-[#D8D1C6]">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={mixHudEnabled}
                        onChange={(e) => setMixHudEnabled(e.target.checked)}
                        className="rounded border-[#3A3630] bg-[#12110F] accent-[#1FB6A6]"
                      />
                      Track HUD
                    </label>
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={mixHudSpectrum}
                        onChange={(e) => setMixHudSpectrum(e.target.checked)}
                        className="rounded border-[#3A3630] bg-[#12110F] accent-[#1FB6A6]"
                      />
                      Spectrum
                    </label>
                    <select
                      value={mixHudPosition}
                      onChange={(e) => setMixHudPosition(e.target.value as MixHudPosition)}
                      className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                    >
                      <option value="bottom_left">Bottom Left</option>
                      <option value="bottom_right">Bottom Right</option>
                      <option value="top_left">Top Left</option>
                      <option value="top_right">Top Right</option>
                    </select>
                  </div>
                </div>
              </div>
            )}
          </div>

          <div className="lg:col-span-4 bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 flex flex-col justify-between space-y-3">
            <div>
              <h3 className="text-xs font-bold text-[#F4EFE6] flex items-center gap-1.5">
                <Activity className="w-4 h-4 text-[#60A5FA]" />
                Sound check
              </h3>
              <p className="text-[11px] text-[#A8A095] mt-0.5">
                ITU-R BS.1770-4 LUFS loudness, 4× True Peak headroom, and splice-click detection.
              </p>
            </div>

            {(() => {
              const bqa = audioQc ?? project.analysis?.broadcast_qa ?? null;
              if (!bqa) {
                return (
                  <div className="text-[11px] text-[#7D766D]">
                    Run Broadcast Audio QC to measure loudness and peak headroom.
                  </div>
                );
              }
              const problems = audioQc?.problems ?? [];
              return (
                <div className="space-y-1.5 text-xs">
                  <div className="grid grid-cols-3 gap-2">
                    <div className="p-2 rounded-lg bg-[#12110F] border border-[#2E2B26]">
                      <div className="text-[10px] text-[#8E877D]">LUFS</div>
                      <div className="font-mono font-bold text-[#F4EFE6]">
                        {bqa.integrated_lufs.toFixed(1)}
                      </div>
                    </div>
                    <div className="p-2 rounded-lg bg-[#12110F] border border-[#2E2B26]">
                      <div className="text-[10px] text-[#8E877D]">True Peak</div>
                      <div
                        className={`font-mono font-bold ${
                          bqa.true_peak_dbtp > -0.5 ? "text-[#F0A500]" : "text-[#2DD4BF]"
                        }`}
                      >
                        {bqa.true_peak_dbtp.toFixed(2)}
                      </div>
                    </div>
                    <div className="p-2 rounded-lg bg-[#12110F] border border-[#2E2B26]">
                      <div className="text-[10px] text-[#8E877D]">Clicks</div>
                      <div
                        className={`font-mono font-bold ${
                          bqa.splice_clicks.length > 0 ? "text-[#F0A500]" : "text-[#2DD4BF]"
                        }`}
                      >
                        {bqa.splice_clicks.length}
                      </div>
                    </div>
                  </div>
                  {problems.length > 0 && (
                    <div className="text-[11px] text-[#F0A500]">
                      Warnings: {problems.join("; ")}
                    </div>
                  )}
                </div>
              );
            })()}

            <button
              type="button"
              disabled={runningAudioQc}
              onClick={handleRunAudioQc}
              className="w-full px-3 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3B82F6]/35 text-[#93C5FD] text-xs font-semibold transition cursor-pointer disabled:opacity-50"
            >
              {runningAudioQc ? "Measuring Audio QA..." : "Run Broadcast Audio QC"}
            </button>
          </div>
        </div>
        </>
      )}

      {/* Draft Preview Player */}
      {previewUrl ? (
        <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl overflow-hidden shadow-2xl">
          {isDraftCutStale && (
            <div
              role="status"
              className="px-5 py-3 bg-[#F0A500]/12 border-b border-[#F0A500]/35 flex flex-wrap items-center justify-between gap-3"
            >
              <div className="flex items-start gap-2.5 text-xs text-[#F8C85C]">
                <AlertTriangle className="w-4 h-4 text-[#F0A500] shrink-0 mt-0.5" />
                <div>
                  <span className="font-semibold text-[#F4EFE6]">
                    Draft preview is out of date.
                  </span>{" "}
                  {staleShotIds.length > 0
                    ? `Changed since this cut was built: ${staleShotIds.slice(0, 6).map(shotLabel).join(", ")}${staleShotIds.length > 6 ? ` (+${staleShotIds.length - 6} more)` : ""}.`
                    : "One or more shot selections changed after this cut was built."}
                </div>
              </div>
              <button
                type="button"
                disabled={assembling}
                onClick={() => handleAssemble(!allVideosApproved)}
                className="px-3.5 py-1.5 rounded-lg bg-[#F0A500] hover:bg-[#F8C85C] text-[#141311] text-xs font-bold transition cursor-pointer disabled:opacity-50 shrink-0"
              >
                {assembling ? "Rebuilding preview..." : "Rebuild preview"}
              </button>
            </div>
          )}

          <div className="aspect-video bg-[#0D0C0A]">
            <video
              ref={previewVideoRef}
              controls
              playsInline
              preload="metadata"
              poster={masterPosterUrl}
              src={previewUrl}
              className="w-full h-full object-contain"
            />
          </div>

          <div className="p-5 flex flex-wrap items-center justify-between gap-4 border-t border-[#2E2B26]">
            <div className="flex items-center gap-2">
              {isDraftCutStale ? (
                <AlertTriangle className="w-5 h-5 text-[#F0A500]" />
              ) : (
                <CheckCircle2 className="w-5 h-5 text-[#2DD4BF]" />
              )}
              <div>
                <div className="text-sm font-bold text-[#F4EFE6] flex flex-wrap items-center gap-2">
                  <span>{project.title} — Draft Preview Cut</span>
                  <span className="text-[10px] uppercase tracking-wider px-2 py-0.5 rounded-full bg-[#F0A500]/15 border border-[#F0A500]/35 text-[#F8C85C] font-semibold">
                    Preview Res
                  </span>
                  {isDraftCutStale && (
                    <span className="text-[10px] uppercase tracking-wider px-2 py-0.5 rounded-full bg-[#F0A500]/20 border border-[#F0A500]/50 text-[#F8C85C] font-semibold">
                      Out of date
                    </span>
                  )}
                </div>
                <div className="text-xs text-[#A8A095]">
                  {manifest.duration.toFixed(1)}s · {manifest.fps} fps ·{" "}
                  {isMixMode
                    ? `${chapters.length} chapters · ${shots.length} loops`
                    : `${shots.length} shots`}{" "}
                  · {manifest.total_generations} total generations
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {project.chapters_sidecar_path && (
                <a
                  href={projectFileUrl(
                    project.id,
                    project.chapters_sidecar_path,
                    project.updated_at
                  )}
                  download={`${project.title.replace(/\s+/g, "_")}.chapters.txt`}
                  className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#2DD4BF] text-xs font-semibold flex items-center gap-1.5 transition"
                >
                  <Download className="w-3.5 h-3.5" /> YouTube .chapters.txt
                </a>
              )}
              <a
                href={previewUrl}
                download={`${project.title.replace(/\s+/g, "_")}_preview.mp4`}
                className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold flex items-center gap-2 transition"
              >
                <Download className="w-4 h-4 text-[#F0A500]" /> Download Preview MP4
              </a>
            </div>
          </div>

          {/* Interactive Chapter Timeline (Mix Mode) */}
          {isMixMode && chapters.length > 0 && (
            <div className="px-5 pb-4">
              <div className="text-xs font-semibold text-[#2DD4BF] mb-2 flex items-center gap-1.5">
                <Disc3 className="w-3.5 h-3.5" /> Mix Chapter Timeline — Click any chapter to jump:
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                {chapters.map((ch) => (
                  <button
                    key={ch.id}
                    type="button"
                    onClick={() => seekTo(ch.start)}
                    className="p-3 rounded-xl bg-[#12110F] hover:bg-[#26231F] border border-[#2E2B26] hover:border-[#2DD4BF]/55 text-left transition cursor-pointer group"
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-xs font-bold text-[#2DD4BF]">
                        {ch.id} · {ch.title}
                      </span>
                      <Play className="w-3 h-3 text-[#948C82] group-hover:text-[#F26430]" />
                    </div>
                    {ch.artist && (
                      <div className="text-[11px] text-[#A8A095] truncate">{ch.artist}</div>
                    )}
                    <div className="text-[10px] font-mono text-[#948C82] mt-1">
                      {ch.start.toFixed(1)}s – {ch.end.toFixed(1)}s · {ch.bpm.toFixed(0)} BPM
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Interactive Shot Timeline */}
          <div className="px-5 pb-5">
            <div className="text-xs font-semibold text-[#A8A095] mb-2">
              Interactive Timeline — Click any {isMixMode ? "loop unit" : "shot"} to jump to its cut
              point:
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-6 gap-2">
              {shots.map((shot) => {
                const shotLyrics = resolveShotLyrics(shot, project.analysis);
                const isShotStale = staleShotIdSet.has(shot.id);
                return (
                  <button
                    key={shot.id}
                    type="button"
                    title={shotLyrics ? `"${shotLyrics}"` : undefined}
                    onClick={() => seekTo(shot.start)}
                    className={`p-2.5 rounded-xl bg-[#12110F] hover:bg-[#26231F] border ${
                      isShotStale
                        ? "border-[#F0A500]/60 hover:border-[#F0A500]"
                        : "border-[#2E2B26] hover:border-[#F26430]/70"
                    } text-left transition cursor-pointer group`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-xs font-bold text-[#60A5FA]">{shotLabel(shot.id)}</span>
                      {isShotStale ? (
                        <span className="text-[9px] uppercase tracking-wider font-semibold text-[#F8C85C]">
                          Changed
                        </span>
                      ) : (
                        <Play className="w-3 h-3 text-[#7D766D] group-hover:text-[#F26430]" />
                      )}
                    </div>
                    <div className="text-[11px] text-[#E6DFD3] mt-1 flex items-center justify-between gap-1">
                      <span>
                        {shot.start.toFixed(1)}s – {shot.end.toFixed(1)}s
                      </span>
                      {shot.section && (
                        <span className="text-[10px] text-[#A8A095] truncate">{shot.section}</span>
                      )}
                    </div>
                    {shotLyrics && (
                      <div className="text-[10px] italic text-[#93C5FD] line-clamp-2 mt-1 leading-snug">
                        &ldquo;{shotLyrics}&rdquo;
                      </div>
                    )}
                    <div className="text-[10px] text-[#8E877D] truncate mt-0.5">
                      {shot.type} · {shot.framing}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      ) : (
        <div className="bg-[#1D1B18] border border-dashed border-[#38342E] rounded-2xl p-12 text-center space-y-3">
          {assembling ? (
            <>
              <Loader2 className="w-10 h-10 text-[#2DD4BF] mx-auto animate-spin" />
              <h3 className="text-base font-bold text-[#F4EFE6]">Building free draft preview…</h3>
              <p className="text-xs text-[#A8A095] max-w-md mx-auto">
                Joining your approved {usesStillsOnly ? "pictures" : "clips"} with the song on CPU
                (no GPU required). This takes a few seconds.
              </p>
            </>
          ) : (
            <>
              <Film className="w-10 h-10 text-[#2DD4BF] mx-auto" />
              <h3 className="text-base font-bold text-[#F4EFE6]">Your preview will appear here</h3>
              <p className="text-xs text-[#A8A095] max-w-md mx-auto">
                Click &ldquo;Make free draft preview&rdquo; above to join your approved{" "}
                {usesStillsOnly ? "pictures" : "clips"} with the song on CPU and watch the whole
                video before making the final version.
              </p>
            </>
          )}
        </div>
      )}

      {/* YouTube Chapters Sidecar (Long-Form Mix Mode) */}
      {isMixMode && project.youtube_chapters_text && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-6 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-bold text-[#F4EFE6] flex items-center gap-2">
                <ListMusic className="w-4 h-4 text-[#2DD4BF]" /> YouTube Chapters Sidecar (
                <code className="font-mono text-[#2DD4BF] text-xs">.chapters.txt</code>)
              </h3>
              <p className="text-xs text-[#A8A095] mt-0.5">
                Paste directly into your YouTube video description for automatic chapter markers.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleCopyYoutubeChapters()}
                className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer"
              >
                <Copy className="w-3.5 h-3.5" />
                {copiedChapters ? "Copied!" : "Copy Chapters"}
              </button>
              {sidecarUrl && (
                <a
                  href={sidecarUrl}
                  download={`${project.title.replace(/\s+/g, "_")}.chapters.txt`}
                  className="px-3 py-1.5 rounded-lg bg-[#2DD4BF]/12 hover:bg-[#2DD4BF]/20 border border-[#2DD4BF]/35 text-[#8EECE1] text-xs font-semibold flex items-center gap-1.5 transition"
                >
                  <Download className="w-3.5 h-3.5" /> Download .chapters.txt
                </a>
              )}
            </div>
          </div>

          {project.youtube_chapters_warnings && project.youtube_chapters_warnings.length > 0 && (
            <div className="p-3 rounded-xl bg-[#F0A500]/10 border border-[#F0A500]/35 text-[#F8C85C] text-xs space-y-1">
              {project.youtube_chapters_warnings.map((w, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <AlertTriangle className="w-3.5 h-3.5 text-[#F0A500] shrink-0" />
                  <span>{w}</span>
                </div>
              ))}
            </div>
          )}

          <pre className="p-3.5 rounded-xl bg-[#12110F] border border-[#2E2B26] text-xs font-mono text-[#E6DFD3] whitespace-pre-wrap">
            {project.youtube_chapters_text}
          </pre>
        </div>
      )}

      {/* Stage 6B: Offline Final Master Render (720p / 1080p) */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] border-l-[3px] border-l-[#F26430] rounded-2xl p-6 space-y-5">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-[#F26430]">
                Final video
              </span>
              {project.workflow_capabilities && (
                <span
                  className={`text-[10px] font-semibold px-2 py-0.5 rounded-full border ${
                    project.workflow_capabilities.upscale_ready
                      ? "bg-[#2DD4BF]/12 border-[#2DD4BF]/40 text-[#2DD4BF]"
                      : project.workflow_capabilities.upscale_configured
                        ? "bg-[#F0A500]/12 border-[#F0A500]/40 text-[#F0A500]"
                        : "bg-[#26231F] border-[#3A3630] text-[#A8A095]"
                  }`}
                >
                  {project.workflow_capabilities.upscale_ready
                    ? "Fast: sharpens your clips"
                    : "Slower: remakes every clip"}
                </span>
              )}
            </div>
            <h3 className="text-lg font-bold text-[#F4EFE6] flex items-center gap-2">
              <Clapperboard className="w-5 h-5 text-[#F26430]" />
              Make the final video (1080p)
            </h3>
            <p className="text-xs text-[#A8A095] max-w-2xl">
              Happy with the preview? This makes the full-quality version. It can take a while, so
              it runs in the background: you can leave this page, and you&apos;ll get a
              notification and a chime when it&apos;s ready to download.
            </p>
          </div>

          <div className="flex flex-col items-end gap-1.5 shrink-0">
              {(() => {
                const finalDisabledReason =
                  isFinalRendering || startingFinal
                    ? "Final 1080p render is already in progress."
                    : shots.length === 0
                      ? "Generate shots first to unlock the 1080p final render."
                      : usesStillsOnly
                        ? "Approve all storyboard pictures first to unlock the 1080p final render."
                        : "Approve all video clips in Video Clips to unlock the 1080p final render.";
                const finalDisabled = !allVideosApproved || isFinalRendering || startingFinal;
                return (
                  <>
                    <div className="flex flex-wrap items-center gap-2.5">
                      <button
                        type="button"
                        disabled={finalDisabled}
                        title={finalDisabled ? finalDisabledReason : undefined}
                        onClick={handleStartFinalRender}
                        className="px-5 py-2.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold shadow-lg shadow-[#F26430]/20 flex items-center gap-2 transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                      >
                        {isFinalRendering || startingFinal ? (
                          <>
                            <Loader2 className="w-4 h-4 animate-spin" />
                            Making the final video…
                          </>
                        ) : (
                          <>
                            <Sparkles className="w-4 h-4" />
                            {finalRender?.status === "completed"
                              ? "Make the final video again"
                              : "Make the final video"}
                          </>
                        )}
                      </button>
                      {isFinalRendering && (
                        <button
                          type="button"
                          disabled={cancellingFinal}
                          onClick={handleCancelFinalRender}
                          className="px-4 py-2.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#E5534B]/45 text-[#F6A6A1] text-xs font-semibold flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
                        >
                          {cancellingFinal ? "Canceling…" : "Cancel Final Render"}
                        </button>
                      )}
                    </div>
                    {finalDisabled && (
                      <span
                        data-testid="final-disabled-reason"
                        className="text-[11px] text-[#A8A095]"
                      >
                        {finalDisabledReason}
                      </span>
                    )}
                  </>
                );
              })()}
          </div>
        </div>

        {/* Warn when no usable upscale workflow exists: the final render falls back to full-res regeneration */}
        {!project.demo_mode &&
          project.workflow_capabilities &&
          !project.workflow_capabilities.upscale_ready && (
            <div
              role="alert"
              className="rounded-xl bg-[#F0A500]/12 border border-[#F0A500]/40 p-4 flex items-start gap-3 text-xs text-[#F5D58A]"
            >
              <AlertTriangle className="w-4 h-4 text-[#F0A500] shrink-0 mt-0.5" />
              <div className="space-y-1">
                <div className="font-bold text-[#F0A500]">
                  {project.workflow_capabilities.upscale_configured
                    ? "Upscale workflow could not be loaded"
                    : "No upscale workflow selected"}
                </div>
                <p>
                  {project.workflow_capabilities.upscale_configured
                    ? "An upscale workflow is selected, but its bindings file is missing or invalid in this project's workflows folder. "
                    : "This project has no upscale workflow. "}
                  The final render will re-generate every clip at full resolution instead of
                  upscaling your approved clips, which takes much longer and uses more GPU time.
                </p>
                <p className="text-[#A8A095]">
                  {project.workflow_capabilities.available_workflows.includes(
                    "flashvsr_upscale.bindings.json"
                  )
                    ? "Choose flashvsr_upscale.bindings.json under Settings → Upscale workflow to upscale instead."
                    : "Add an upscale .bindings.json to this project's workflows folder and select it under Settings → Upscale workflow."}
                </p>
              </div>
            </div>
          )}

        {/* Active background render progress */}
        {isFinalRendering && finalRender && (
          <div className="rounded-xl bg-[#12110F] border border-[#F26430]/35 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2 font-semibold text-[#F0A500]">
                <Loader2 className="w-4 h-4 animate-spin text-[#F26430]" />
                <span>
                  Rendering {finalRender.resolution} ({finalRender.width}×{finalRender.height}) ·{" "}
                  {finalRender.mode === "upscale"
                    ? "Upscaling approved clips"
                    : "Generating full-res clips"}
                </span>
              </div>
              <span className="font-mono text-[#E6DFD3]">
                {finalRender.completed_shots}/{finalRender.total_shots} shots ({renderPercent}%)
                {finalRender.current_shot_id ? ` · ${finalRender.current_shot_id}` : ""}
              </span>
            </div>

            <div className="w-full h-2 rounded-full bg-[#26231F] overflow-hidden">
              <div
                className="h-full bg-[#F26430] transition-all duration-300"
                style={{ width: `${Math.max(4, renderPercent)}%` }}
              />
            </div>

            <LiveGenerationBar
              projectId={project.id}
              active={isFinalRendering}
              allowInterrupt={!project.demo_mode}
              fallbackLabel={`Rendering final ${finalRender.resolution} master...`}
            />

            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#A8A095]">
              <span>
                Running offline on the server — you can leave this tab open for a completion alert,
                or close it and come back later.
              </span>
              {notifPermission === "default" && (
                <button
                  type="button"
                  onClick={handleEnableNotifications}
                  className="inline-flex items-center gap-1 text-[#60A5FA] hover:text-[#93C5FD] font-semibold cursor-pointer"
                >
                  <Bell className="w-3.5 h-3.5" /> Enable browser notifications
                </button>
              )}
              {notifPermission === "granted" && (
                <span className="inline-flex items-center gap-1 text-[#2DD4BF]">
                  <Bell className="w-3.5 h-3.5" /> Browser alert armed
                </span>
              )}
            </div>
          </div>
        )}

        {/* Canceled render state */}
        {finalRender?.status === "cancelled" && (
          <div className="rounded-xl bg-[#26231F] border border-[#3A3630] p-4 flex items-start gap-3 text-xs text-[#D8D1C6]">
            <AlertTriangle className="w-4 h-4 text-[#F0A500] shrink-0 mt-0.5" />
            <div className="space-y-1">
              <div className="font-bold text-[#F4EFE6]">
                Offline {finalRender.resolution} render canceled
              </div>
              <div className="text-[#A8A095]">
                You can restart the final render at any time.
              </div>
            </div>
          </div>
        )}

        {/* Failed render state */}
        {finalRender?.status === "failed" && (
          <div className="rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 p-4 flex items-start gap-3 text-xs text-[#F6A6A1]">
            <AlertTriangle className="w-4 h-4 text-[#E5534B] shrink-0 mt-0.5" />
            <div className="space-y-1">
              <div className="font-bold text-[#F6A6A1]">
                Offline {finalRender.resolution} render failed
              </div>
              <div className="text-[#F6A6A1]/90">{finalRender.error || "Unknown render error."}</div>
            </div>
          </div>
        )}

        {/* Completed Final Master Player */}
        {finalMasterUrl && finalRender && (
          <div className="bg-[#12110F] border border-[#1FB6A6]/40 rounded-2xl overflow-hidden shadow-xl">
            <div className="aspect-video bg-[#0D0C0A]">
              <video
                controls
                playsInline
                preload="metadata"
                poster={masterPosterUrl}
                src={finalMasterUrl}
                className="w-full h-full object-contain"
              />
            </div>
            <div className="p-4 flex flex-wrap items-center justify-between gap-4 border-t border-[#2E2B26]">
              <div className="flex items-center gap-2.5">
                <CheckCircle2 className="w-5 h-5 text-[#2DD4BF]" />
                <div>
                  <div className="text-sm font-bold text-[#F4EFE6] flex items-center gap-2">
                    <span>{project.title} — Final Master Cut</span>
                    <span className="text-[10px] uppercase tracking-wider px-2 py-0.5 rounded-full bg-[#1FB6A6]/18 border border-[#1FB6A6]/40 text-[#6CE5D7] font-bold">
                      {finalRender.resolution} ({finalRender.width}×{finalRender.height})
                    </span>
                  </div>
                  <div className="text-xs text-[#A8A095]">
                    Rendered offline via{" "}
                    {finalRender.mode === "upscale" ? "ComfyUI upscale" : "full-res generation"}
                  </div>
                </div>
              </div>

              <a
                href={finalMasterUrl}
                download={`${project.title.replace(/\s+/g, "_")}_${finalRender.resolution}.mp4`}
                className="px-4 py-2 rounded-xl bg-[#1FB6A6] hover:bg-[#25CCBA] text-[#141311] text-xs font-bold flex items-center gap-2 shadow transition"
              >
                <Download className="w-4 h-4" /> Download {finalRender.resolution} Master MP4
              </a>
            </div>
          </div>
        )}
      </div>

      {/* Stage 6C: Vertical Shorts / Reels Generator */}
      <ShortsGeneratorPanel project={project} />

      {/* QC Summary Report */}
      {project.qc_report_markdown && (
        <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-6 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-bold text-[#F4EFE6] flex flex-wrap items-center gap-2">
              <BarChart3 className="w-4 h-4 text-[#60A5FA] shrink-0" />
              <span>
                Quality report
              </span>
            </h3>
            {shots.length > 0 && (
              <span className="px-2.5 py-1 rounded-full bg-[#1FB6A6]/12 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7] font-medium">
                Studio approvals: {approvedStillCount}/{shots.length} stills · {approvedVideoCount}/
                {shots.length} clips
              </span>
            )}
          </div>
          <p className="text-[11px] text-[#8E877D]">
            Automated QC metrics below count shots that required a manual QC override in{" "}
            <code className="font-mono">manifest.json</code>; shots whose fallback or retry take
            passed automated QC appear as passed.
          </p>
          <div className="p-4 rounded-xl bg-[#12110F] border border-[#2E2B26] text-xs text-[#D8D1C6]">
            <SimpleMarkdown content={project.qc_report_markdown} />
          </div>
        </div>
      )}

      {/* Storage Cleanup (mvd clean) */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="space-y-1">
          <h3 className="text-sm font-bold text-[#F4EFE6] flex items-center gap-2">
            <Trash2 className="w-4 h-4 text-[#A8A095]" /> Storage Cleanup (
            <code className="font-mono text-[#D8D1C6] text-xs">mvd clean</code>)
          </h3>
          <p className="text-xs text-[#A8A095]">
            Reclaim disk space by removing superseded retry takes and orphaned generations. Selected
            takes, inputs, references, plates, and QC history are kept.
          </p>
          {cleanupError && (
            <div className="p-3 my-1.5 rounded-xl bg-[#E5534B]/15 border border-[#E5534B]/40 text-[#F6A6A1] text-xs font-medium flex items-start gap-2">
              <span className="font-bold text-[#E5534B] uppercase tracking-wide text-[10px] bg-[#E5534B]/20 px-1.5 py-0.5 rounded shrink-0">Cannot Clean</span>
              <span>{cleanupError}</span>
            </div>
          )}
          {cleanupPlan && (
            <p className="text-xs text-[#2DD4BF] pt-1">
              {cleanupPlan.file_count === 0
                ? "Workspace is already clean — no unused takes found."
                : cleanupPlan.deleted
                  ? `Deleted ${cleanupPlan.file_count} file(s) (${(cleanupPlan.size_bytes / (1024 * 1024)).toFixed(2)} MB reclaimed).`
                  : `Found ${cleanupPlan.file_count} removable file(s) (${cleanupPlan.superseded_count} superseded, ${cleanupPlan.orphaned_count} orphaned · ${(cleanupPlan.size_bytes / (1024 * 1024)).toFixed(2)} MB).`}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <select
            aria-label="Cleanup retention age"
            value={cleanupRetentionDays}
            disabled={cleaning}
            onChange={(e) => {
              setCleanupRetentionDays(e.target.value);
              setCleanupPlan(null);
              setCleanupError(null);
            }}
            className="px-2.5 py-2 rounded-xl bg-[#12110F] border border-[#3A3630] text-[#E6DFD3] text-xs font-medium disabled:opacity-50"
          >
            <option value="">All unused takes</option>
            <option value="7">Older than 7 days</option>
            <option value="14">Older than 14 days</option>
            <option value="30">Older than 30 days</option>
          </select>
          <button
            type="button"
            disabled={cleaning}
            onClick={() => handleCleanup(false)}
            className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold transition cursor-pointer disabled:opacity-50"
          >
            {cleaning ? "Scanning..." : "Scan Unused Takes"}
          </button>
          {cleanupPlan && !cleanupPlan.deleted && cleanupPlan.file_count > 0 && (
            <button
              type="button"
              disabled={cleaning}
              onClick={() => handleCleanup(true)}
              className="px-3.5 py-2 rounded-xl bg-[#E5534B] hover:bg-[#F0655E] text-white text-xs font-bold transition cursor-pointer disabled:opacity-50"
            >
              Delete {cleanupPlan.file_count} File(s)
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
