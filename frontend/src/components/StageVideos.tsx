// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  Video,
  CheckCircle2,
  RotateCcw,
  Sparkles,
  ArrowRight,
  Eye,
  Save,
  FileText,
  Bot,
  Users,
  Volume2,
  Trash2,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import { mergeField } from "../lib/mergeDraft";
import { isOpeningShot } from "../lib/reviewQueue";
import { resolveShotLyrics } from "../lib/shotLyrics";
import {
  formatRetryOverrideChips,
  getActiveAttempt,
  getEffectiveMotionAction,
  mergeRetryOverrides,
  type ComposedShotPrompts,
  type Manifest,
  type ProjectDetail,
  type Shot,
} from "../types";
import { useStudioConfig } from "../studio";
import { QCBadges, RunEventsDrawer } from "./QCBadges";

interface StageVideosProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail, advanceToAssemble?: boolean) => void;
  onAskCoDirector?: (shotId: string) => void;
}

function motionPromptMap(
  manifest: Manifest | null | undefined,
  composedPrompts?: Readonly<Record<string, ComposedShotPrompts>> | null
): Record<string, string> {
  const map: Record<string, string> = {};
  for (const s of manifest?.shots ?? []) {
    map[s.id] = getEffectiveMotionAction(s, composedPrompts);
  }
  return map;
}

export const StageVideos: React.FC<StageVideosProps> = ({
  project,
  onUpdated,
  onAskCoDirector,
}) => {
  const { slots } = useStudioConfig();
  const manifest = project.manifest;
  const serverMotionRef = useRef<Record<string, string>>(
    motionPromptMap(manifest, project.composed_prompts)
  );
  const [motionPrompts, setMotionPrompts] = useState<Record<string, string>>(
    serverMotionRef.current
  );
  const [selectedChapter, setSelectedChapter] = useState<string>("all");
  const [expandedShotId, setExpandedShotId] = useState<string | null>(null);
  const [savingPrompts, setSavingPrompts] = useState(false);
  const [generatingVideos, setGeneratingVideos] = useState(false);
  const [draftMode, setDraftMode] = useState(true);
  const [busyShotId, setBusyShotId] = useState<string | null>(null);
  const [approvingAll, setApprovingAll] = useState(false);
  const [editingClipId, setEditingClipId] = useState<string | null>(null);
  const [rejectNotes, setRejectNotes] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  // Fresh server data (Co-Director fixes, approvals, saves) must not wipe unsaved motion-prompt
  // edits: only prompts the user has not touched adopt the new server value.
  useEffect(() => {
    if (!manifest) return;
    const next = motionPromptMap(manifest, project.composed_prompts);
    const prev = serverMotionRef.current;
    serverMotionRef.current = next;
    setMotionPrompts((local) => {
      const merged: Record<string, string> = {};
      for (const [id, value] of Object.entries(next)) {
        merged[id] = id in prev ? mergeField(local[id] ?? prev[id], prev[id], value) : value;
      }
      return merged;
    });
  }, [manifest, project.composed_prompts]);

  // Poll project status while video clips are generating so completed clips & QC badges appear live.
  useEffect(() => {
    if (!generatingVideos) return;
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
  }, [generatingVideos, project.id, onUpdated]);

  if (!manifest) return null;

  const isMixMode = (manifest.mode || project.mode) === "mix";
  const usesStillsOnly = Boolean(isMixMode && project.mix_config?.visual_source === "stills");
  const chapters = manifest.chapters || [];
  const shots = manifest.shots;
  const visibleShots =
    isMixMode && selectedChapter !== "all"
      ? shots.filter((s) => s.chapter_id === selectedChapter)
      : shots;
  const hasAnyVideos = shots.some((s) => s.video.attempts.length > 0);
  const generatedClipCount = shots.filter((s) => s.video.status !== "pending").length;
  const approvedClipCount = shots.filter(
    (s) => project.video_approvals[s.id] === "approved"
  ).length;
  const allClipsApproved = shots.length > 0 && approvedClipCount === shots.length;

  const handleSaveMotionPrompts = async (): Promise<ProjectDetail | null> => {
    setError(null);
    const dirtyShots = shots
      .map((s) => {
        const current = motionPrompts[s.id] ?? getEffectiveMotionAction(s, project.composed_prompts);
        const baseline =
          serverMotionRef.current[s.id] ?? getEffectiveMotionAction(s, project.composed_prompts);
        return current !== baseline ? { id: s.id, motion_prompt: current } : null;
      })
      .filter((entry): entry is { id: string; motion_prompt: string } => entry !== null);
    if (dirtyShots.length === 0) {
      return project;
    }
    setSavingPrompts(true);
    try {
      const updated = await api.updatePrompts(project.id, {
        shots: dirtyShots,
      });
      onUpdated(updated, false);
      return updated;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save video prompts");
      return null;
    } finally {
      setSavingPrompts(false);
    }
  };

  const handleApprovePromptsAndGenerateVideos = async () => {
    setError(null);
    const saved = await handleSaveMotionPrompts();
    if (!saved) return;
    setGeneratingVideos(true);
    try {
      await api.approveVideoPrompts(project.id);
      const generated = await api.generateVideos(project.id, {
        draft: draftMode,
        chapters:
          isMixMode && selectedChapter !== "all" ? [selectedChapter] : undefined,
      });
      onUpdated(generated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate video clips");
    } finally {
      setGeneratingVideos(false);
    }
  };

  const handleRegenerateClip = async (shotId: string) => {
    setError(null);
    setBusyShotId(shotId);
    try {
      if (!project.video_prompts_approved) {
        await api.approveVideoPrompts(project.id);
      }
      const updated = await api.generateVideos(project.id, {
        shot_ids: [shotId],
        draft: draftMode,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to regenerate clip ${shotId}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleApproveClip = async (shotId: string) => {
    setError(null);
    setBusyShotId(shotId);
    try {
      const updated = await api.reviewVideo(project.id, shotId, { decision: "approve" });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to approve clip ${shotId}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleRejectClip = async (shot: Shot) => {
    setError(null);
    setBusyShotId(shot.id);
    try {
      const currentDraft = (
        motionPrompts[shot.id] ?? getEffectiveMotionAction(shot, project.composed_prompts)
      ).trim();
      const serverBaseline = (
        serverMotionRef.current[shot.id] ?? getEffectiveMotionAction(shot, project.composed_prompts)
      ).trim();
      const promptOverride =
        currentDraft && currentDraft !== serverBaseline ? currentDraft : undefined;
      const updated = await api.reviewVideo(project.id, shot.id, {
        decision: "reject",
        note: rejectNotes[shot.id] || "Smooth out camera motion and improve lip sync.",
        prompt_override: promptOverride,
        regenerate_now: true,
        draft: draftMode,
      });
      setEditingClipId(null);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to regenerate clip ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleUploadShotSfx = async (shot: Shot, file: File | null) => {
    if (!file) return;
    setError(null);
    setBusyShotId(shot.id);
    try {
      const updated = await api.uploadShotSfx(project.id, shot.id, file, {
        gain_db: shot.sfx_gain_db ?? 0.0,
        duck_db: shot.sfx_duck_db ?? -6.0,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to attach SFX to ${shot.id}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleClearShotSfx = async (shotId: string) => {
    setError(null);
    setBusyShotId(shotId);
    try {
      const updated = await api.clearShotSfx(project.id, shotId);
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to remove SFX from ${shotId}`);
    } finally {
      setBusyShotId(null);
    }
  };

  const handleUpdateShotSfxLevels = async (
    shotId: string,
    sfx_gain_db: number,
    sfx_duck_db: number
  ) => {
    setError(null);
    try {
      const updated = await api.updatePrompts(project.id, {
        shots: [{ id: shotId, sfx_gain_db, sfx_duck_db }],
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to update SFX levels on ${shotId}`);
    }
  };

  const handleApproveAllClips = async () => {
    setError(null);
    setApprovingAll(true);
    try {
      const targetChapters =
        isMixMode && selectedChapter !== "all" ? [selectedChapter] : undefined;
      const updated = await api.approveAllVideos(project.id, targetChapters);
      const updatedShots = updated.manifest?.shots || [];
      const canAdvance =
        !targetChapters &&
        updatedShots.length > 0 &&
        updatedShots.every((s) => updated.video_approvals[s.id] === "approved");
      if (!targetChapters && !canAdvance) {
        setError(
          "Some shots do not have generated video clips yet. Generate or review remaining clips before assembling."
        );
      }
      onUpdated(updated, canAdvance);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to approve video clips");
    } finally {
      setApprovingAll(false);
    }
  };

  if (usesStillsOnly) {
    return (
      <div className="max-w-4xl mx-auto bg-slate-900/90 border border-slate-800 rounded-2xl p-8 text-center space-y-4">
        <Sparkles className="w-10 h-10 text-violet-400 mx-auto" />
        <h2 className="text-xl font-bold text-white">
          Hero Stills + Camera Drift Mode Enabled
        </h2>
        <p className="text-xs text-slate-400 max-w-lg mx-auto leading-relaxed">
          This long-form mix project is configured with{" "}
          <code className="text-violet-300 font-mono">visual_source: &quot;stills&quot;</code>.
          mvdirector animates your approved hero stills directly with subpixel camera drift and
          beat-synced pulse during Stage 5 assembly—no video clip generation is required.
        </p>
        <button
          type="button"
          onClick={() => onUpdated(project, true)}
          className="px-6 py-3 rounded-xl bg-gradient-to-r from-emerald-600 to-teal-600 hover:from-emerald-500 hover:to-teal-500 text-white text-xs font-bold shadow-lg inline-flex items-center gap-2 transition cursor-pointer"
        >
          Proceed to Stage 5: Final Cut Assembly <ArrowRight className="w-4 h-4" />
        </button>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto space-y-6">
      {/* Stage Banner */}
      <div className="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-fuchsia-400">
            Stage 4 · Video Motion Prompts &amp; Generated Video Clips
          </span>
          <h2 className="text-xl font-bold text-white mt-0.5">
            {!project.video_prompts_approved || !hasAnyVideos
              ? "Step 4A: Review & Approve Video Generation Prompts"
              : `Step 4B: Review Generated Video Clips (${generatedClipCount}/${shots.length} rendered · ${approvedClipCount} approved)`}
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            {!project.video_prompts_approved || !hasAnyVideos
              ? "Review the motion prompt used to animate each approved still image. Draft Mode generates fast lower-resolution clips for quick review; render 720p/1080p offline after assembly."
              : "Inspect each generated video clip alongside its first-frame still and QC breakdown. Approve clips or send any clip back for regeneration."}
          </p>
          <label className="mt-2.5 inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={draftMode}
              onChange={(e) => setDraftMode(e.target.checked)}
              className="rounded border-slate-600 bg-slate-950 text-fuchsia-500 focus:ring-fuchsia-500"
            />
            <span className="font-semibold text-fuchsia-300">Draft Mode (Fast Preview)</span>
            <span className="text-[11px] text-slate-400">
              — half-res clips for fast iteration before offline 720p/1080p render
            </span>
          </label>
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
            disabled={savingPrompts || generatingVideos}
            onClick={handleSaveMotionPrompts}
            className="px-3.5 py-2.5 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer"
          >
            <Save className="w-3.5 h-3.5" /> {savingPrompts ? "Saving..." : "Save Motion Prompts"}
          </button>

          <button
            type="button"
            disabled={generatingVideos}
            onClick={handleApprovePromptsAndGenerateVideos}
            className="px-5 py-2.5 rounded-xl bg-gradient-to-r from-indigo-600 to-fuchsia-600 hover:from-indigo-500 hover:to-fuchsia-500 text-white text-xs font-bold shadow-lg flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
          >
            <Sparkles className="w-4 h-4" />
            {generatingVideos
              ? draftMode
                ? "Generating Draft Clips..."
                : "Generating Full-Res Clips..."
              : selectedChapter !== "all"
                ? `Generate ${selectedChapter} Clips`
                : hasAnyVideos
                  ? draftMode
                    ? "Re-run Pending Draft Clips"
                    : "Re-run Pending Video Clips"
                  : draftMode
                    ? "Approve Prompts & Generate Draft Videos"
                    : "Approve Prompts & Generate Full-Res Videos"}
          </button>

          {hasAnyVideos && (
            <button
              type="button"
              disabled={approvingAll}
              onClick={handleApproveAllClips}
              className="px-5 py-2.5 rounded-xl bg-gradient-to-r from-emerald-600 to-teal-600 hover:from-emerald-500 hover:to-teal-500 text-white text-xs font-bold shadow-lg flex items-center gap-2 transition cursor-pointer disabled:opacity-50"
            >
              {approvingAll ? (
                "Approving..."
              ) : selectedChapter !== "all" ? (
                <>
                  Approve {selectedChapter} Clips <CheckCircle2 className="w-4 h-4" />
                </>
              ) : allClipsApproved ? (
                <>
                  Proceed to Final Assembly <ArrowRight className="w-4 h-4" />
                </>
              ) : (
                <>
                  Approve All Clips &amp; Assemble <ArrowRight className="w-4 h-4" />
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

      {slots.stageSummary?.(project, "videos")}

      <RunEventsDrawer events={project.last_events} />

      {/* Shot Cards: Shows Approved Still, Editable Video Prompt, and Generated Video Clip */}
      <div className="space-y-4">
        {visibleShots.map((shot) => {
          const stillAttempt = getActiveAttempt(shot.still);
          const videoAttempt = getActiveAttempt(shot.video);
          const videoNeedsRegen = shot.video.status === "pending";
          const composed = project.composed_prompts[shot.id];
          const isExpanded = expandedShotId === shot.id;
          const clipApproval = project.video_approvals[shot.id] || "pending";
          const isBusy = busyShotId === shot.id;
          const isEditing = editingClipId === shot.id;
          const shotLyrics = resolveShotLyrics(shot, project.analysis);

          return (
            <div
              key={shot.id}
              className={`bg-slate-900/90 border rounded-2xl p-5 space-y-4 transition ${
                clipApproval === "approved"
                  ? "border-emerald-500/50"
                  : clipApproval === "rejected"
                    ? "border-rose-500/50"
                    : "border-slate-800"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="px-2.5 py-1 rounded-lg bg-fuchsia-500/20 border border-fuchsia-500/30 text-fuchsia-300 font-mono text-xs font-bold">
                    {shot.id}
                  </span>
                  {isOpeningShot(shot, project.pipeline_settings?.opening_seconds ?? 8.0) && (
                    <span className="text-[11px] px-2 py-0.5 rounded bg-orange-500/20 border border-orange-500/40 text-orange-200 font-semibold">
                      Opening
                    </span>
                  )}
                  {shot.chapter_id && (
                    <span className="text-[11px] px-2 py-0.5 rounded bg-violet-500/20 border border-violet-500/30 text-violet-300 font-mono">
                      {shot.chapter_id}
                    </span>
                  )}
                  <span className="text-xs font-medium text-slate-300">
                    {shot.start.toFixed(2)}s – {shot.end.toFixed(2)}s · {shot.num_frames} frames @{" "}
                    {manifest.fps}fps
                  </span>
                  {shot.section && (
                    <span className="text-[11px] px-2 py-0.5 rounded bg-slate-800 text-slate-200">
                      [{shot.section}]
                    </span>
                  )}
                  <span className="text-[11px] px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                    {shot.type} · {shot.framing}
                  </span>
                  {shot.singers && shot.singers.length > 0 && (
                    <span className="text-[11px] px-2 py-0.5 rounded bg-cyan-500/15 border border-cyan-500/30 text-cyan-300 flex items-center gap-1">
                      <Users className="w-3 h-3" /> {shot.singers.join(" + ")}
                    </span>
                  )}
                  {shot.audio_slice.mute_spans && shot.audio_slice.mute_spans.length > 0 && (
                    <span
                      title="Duet stem isolation: partner vocal turns muted on this shot's lip-sync driver slice."
                      className="text-[11px] px-2 py-0.5 rounded bg-indigo-500/15 border border-indigo-500/30 text-indigo-300"
                    >
                      Duet isolated ({shot.audio_slice.mute_spans.length} mute span
                      {shot.audio_slice.mute_spans.length === 1 ? "" : "s"})
                    </span>
                  )}
                  {shot.continuity && shot.continuity !== "cut" && (
                    <span
                      title="mvdirector 0.8+ shot continuity chaining"
                      className="text-[11px] px-2 py-0.5 rounded bg-cyan-500/15 border border-cyan-500/40 text-cyan-300 font-medium"
                    >
                      {shot.continuity}
                    </span>
                  )}
                  {videoAttempt &&
                    videoAttempt.sync_delay_seconds !== undefined &&
                    Math.abs(videoAttempt.sync_delay_seconds) >= 0.005 && (
                      <span
                        title="Measured per-take lip-sync lag offset (compensated during assembly when enabled)"
                        className="text-[11px] px-2 py-0.5 rounded bg-indigo-500/15 border border-indigo-500/40 text-indigo-200 font-mono"
                      >
                        sync {videoAttempt.sync_delay_seconds >= 0 ? "+" : ""}
                        {(videoAttempt.sync_delay_seconds * 1000).toFixed(0)}ms
                      </span>
                    )}
                  {videoAttempt?.strategy === "handoff" && (
                    <span className="text-[11px] px-2 py-0.5 rounded bg-teal-500/15 border border-teal-500/40 text-teal-300 font-medium">
                      handoff
                    </span>
                  )}
                  {shot.fallback_from && (
                    <span
                      title="mvdirector converted this shot after exhausting video retries."
                      className="text-[11px] px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/40 text-amber-300 font-medium"
                    >
                      Fallback: {shot.fallback_from} → {shot.type}
                    </span>
                  )}
                  {shot.review.reasons.includes("lipsync") && (
                    <span
                      title="Lip-sync QC flagged this take: a low sync score, or the mouth follows a time-shifted copy of the vocal as well as the real one. Play it and check the mouth movement."
                      className="text-[11px] px-2 py-0.5 rounded bg-rose-500/15 border border-rose-500/40 text-rose-300 font-medium"
                    >
                      Check lip-sync
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-2">
                  {onAskCoDirector && (
                    <button
                      type="button"
                      onClick={() => onAskCoDirector(shot.id)}
                      className="px-2.5 py-1 rounded-lg bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-500/40 text-indigo-300 text-xs font-semibold inline-flex items-center gap-1.5 transition cursor-pointer"
                    >
                      <Bot className="w-3.5 h-3.5" /> Ask AI Co-Director to Fix Clip
                    </button>
                  )}
                  {videoAttempt && (
                    <div>
                      {videoNeedsRegen ? (
                        <span className="px-2.5 py-1 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/30 text-xs font-semibold">
                          Clip Needs Regeneration
                        </span>
                      ) : clipApproval === "approved" ? (
                        <span className="px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 text-xs font-bold inline-flex items-center gap-1">
                          <CheckCircle2 className="w-3.5 h-3.5" /> Clip Approved
                        </span>
                      ) : (
                        <span className="px-2.5 py-1 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/30 text-xs font-semibold">
                          Clip Awaiting Review · Attempt #{videoAttempt.number}
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {shotLyrics && (
                <div className="text-xs italic text-fuchsia-200 bg-fuchsia-500/10 border border-fuchsia-500/30 rounded-xl px-3 py-1.5">
                  &ldquo;{shotLyrics}&rdquo;
                </div>
              )}

              <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
                {/* Left: Approved Still Image */}
                <div className="lg:col-span-4 space-y-1.5">
                  <div className="text-[11px] font-semibold text-slate-400">
                    Approved First-Frame Still
                  </div>
                  <div className="aspect-video bg-slate-950 rounded-xl overflow-hidden border border-slate-800">
                    {stillAttempt?.path ? (
                      <img
                        src={projectFileUrl(project.id, stillAttempt.path, project.updated_at)}
                        alt={`Still ${shot.id}`}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-xs text-slate-500">
                        No still
                      </div>
                    )}
                  </div>
                </div>

                {/* Middle: Video / Motion Prompt Editor */}
                <div className={videoAttempt ? "lg:col-span-4 space-y-2.5" : "lg:col-span-8 space-y-2.5"}>
                  <label className="block text-[11px] font-semibold text-slate-300 flex items-center gap-1.5">
                    <FileText className="w-3.5 h-3.5 text-fuchsia-400" />
                    Video / Motion Prompt (<code className="font-mono text-fuchsia-300">shot.motion_prompt</code>)
                  </label>
                  <textarea
                    rows={3}
                    value={
                      motionPrompts[shot.id] ??
                      getEffectiveMotionAction(shot, project.composed_prompts)
                    }
                    onChange={(e) =>
                      setMotionPrompts((prev) => ({ ...prev, [shot.id]: e.target.value }))
                    }
                    className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white focus:outline-none focus:border-indigo-500"
                  />

                  {(() => {
                    const effectiveVideoOv = mergeRetryOverrides(
                      shot.still?.retry_override,
                      shot.video?.retry_override
                    );
                    const retryChips = formatRetryOverrideChips(effectiveVideoOv);
                    const hasRetryProse = Boolean(shot.video?.prompt_override?.trim());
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
                          <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-fuchsia-500/15 text-fuchsia-200 border border-fuchsia-500/30">
                            Retry motion prose active
                          </span>
                        )}
                      </div>
                    );
                  })()}

                  {composed && (
                    <div>
                      <button
                        type="button"
                        onClick={() => setExpandedShotId(isExpanded ? null : shot.id)}
                        className="text-[11px] text-indigo-400 hover:text-indigo-300 flex items-center gap-1 cursor-pointer"
                      >
                        <Eye className="w-3 h-3" />
                        {isExpanded
                          ? "Hide full composed mvdirector video prompt"
                          : "Show full composed mvdirector video prompt (with framing & motion guards)"}
                      </button>
                      {isExpanded && (
                        <div className="mt-1.5 p-2.5 rounded-xl bg-slate-950 border border-slate-800 text-[11px] font-mono text-slate-300">
                          {composed.composed_motion_prompt}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Per-Shot Diegetic SFX / Foley (mvdirector 0.8+) */}
                  <div className="pt-2 border-t border-slate-800/80 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-semibold text-slate-400 inline-flex items-center gap-1.5">
                        <Volume2 className="w-3.5 h-3.5 text-cyan-400" />
                        Diegetic SFX / Foley
                      </span>
                      <div className="flex items-center gap-1.5">
                        {shot.sfx_path && (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleClearShotSfx(shot.id)}
                            title="Remove shot SFX"
                            className="p-1 rounded bg-slate-950 hover:bg-rose-950/60 border border-slate-800 text-slate-400 hover:text-rose-300 cursor-pointer disabled:opacity-50"
                          >
                            <Trash2 className="w-3 h-3" />
                          </button>
                        )}
                        <label className="px-2 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-[10px] font-semibold text-cyan-200 cursor-pointer">
                          {shot.sfx_path ? "Replace SFX" : "Attach SFX"}
                          <input
                            type="file"
                            accept="audio/*"
                            disabled={isBusy}
                            className="hidden"
                            onChange={(e) => {
                              void handleUploadShotSfx(shot, e.target.files?.[0] ?? null);
                              e.target.value = "";
                            }}
                          />
                        </label>
                      </div>
                    </div>
                    {shot.sfx_path && (
                      <div className="space-y-1.5">
                        <audio
                          controls
                          preload="metadata"
                          src={projectFileUrl(project.id, shot.sfx_path, project.updated_at)}
                          className="w-full h-7"
                        />
                        <div className="grid grid-cols-2 gap-2 text-[10px] text-slate-400">
                          <label className="flex items-center justify-between gap-1 bg-slate-950 border border-slate-800 rounded px-2 py-1">
                            <span>Gain (dB)</span>
                            <input
                              key={`${shot.id}_gain_${shot.sfx_gain_db ?? 0}`}
                              type="number"
                              step="1"
                              min="-40"
                              max="24"
                              defaultValue={shot.sfx_gain_db ?? 0}
                              onBlur={(e) => {
                                const parsed = Number(e.target.value);
                                const currentGain = shot.sfx_gain_db ?? 0;
                                if (
                                  Number.isFinite(parsed) &&
                                  parsed >= -40 &&
                                  parsed <= 24 &&
                                  parsed !== currentGain
                                ) {
                                  void handleUpdateShotSfxLevels(
                                    shot.id,
                                    parsed,
                                    shot.sfx_duck_db ?? -6
                                  );
                                }
                              }}
                              className="w-12 bg-transparent text-right font-mono text-slate-200 focus:outline-none"
                            />
                          </label>
                          <label className="flex items-center justify-between gap-1 bg-slate-950 border border-slate-800 rounded px-2 py-1">
                            <span>Music Duck (dB)</span>
                            <input
                              key={`${shot.id}_duck_${shot.sfx_duck_db ?? -6}`}
                              type="number"
                              step="1"
                              min="-40"
                              max="0"
                              defaultValue={shot.sfx_duck_db ?? -6}
                              onBlur={(e) => {
                                const parsed = Number(e.target.value);
                                const currentDuck = shot.sfx_duck_db ?? -6;
                                if (
                                  Number.isFinite(parsed) &&
                                  parsed >= -40 &&
                                  parsed <= 0 &&
                                  parsed !== currentDuck
                                ) {
                                  void handleUpdateShotSfxLevels(
                                    shot.id,
                                    shot.sfx_gain_db ?? 0,
                                    parsed
                                  );
                                }
                              }}
                              className="w-12 bg-transparent text-right font-mono text-slate-200 focus:outline-none"
                            />
                          </label>
                        </div>
                      </div>
                    )}
                  </div>
                </div>

                {/* Right: Generated Video Clip Player & Review Controls */}
                {videoAttempt && (
                  <div className="lg:col-span-4 space-y-3">
                    <div className="text-[11px] font-semibold text-slate-400 flex items-center gap-1.5">
                      <Video className="w-3.5 h-3.5 text-cyan-400" />
                      Generated Video Clip (Attempt #{videoAttempt.number})
                    </div>
                    <div className="aspect-video bg-slate-950 rounded-xl overflow-hidden border border-slate-800">
                      {videoAttempt.path ? (
                        <video
                          controls
                          playsInline
                          preload="metadata"
                          poster={
                            stillAttempt?.path
                              ? projectFileUrl(project.id, stillAttempt.path, project.updated_at)
                              : undefined
                          }
                          src={projectFileUrl(
                            project.id,
                            videoAttempt.path,
                            `${videoAttempt.number}_${project.updated_at}`
                          )}
                          className="w-full h-full object-cover"
                        />
                      ) : (
                        <div className="w-full h-full flex items-center justify-center text-xs text-slate-500">
                          Clip pending
                        </div>
                      )}
                    </div>

                    {shotLyrics && (
                      <div className="text-[11px] italic text-fuchsia-200 bg-slate-950 border border-slate-800 rounded-lg px-2.5 py-1.5 leading-snug">
                        &ldquo;{shotLyrics}&rdquo;
                      </div>
                    )}

                    <QCBadges qc={videoAttempt.qc} />

                    {isEditing && (
                      <input
                        type="text"
                        value={rejectNotes[shot.id] || ""}
                        onChange={(e) =>
                          setRejectNotes((prev) => ({ ...prev, [shot.id]: e.target.value }))
                        }
                        placeholder="Director feedback for video regeneration..."
                        className="w-full px-3 py-2 bg-slate-950 border border-slate-700 rounded-xl text-xs text-white"
                      />
                    )}

                    <div className="flex items-center gap-2">
                      {videoNeedsRegen ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleRegenerateClip(shot.id)}
                          className="flex-1 py-2 px-3 rounded-xl bg-amber-600 hover:bg-amber-500 text-white text-xs font-bold flex items-center justify-center gap-1.5 transition cursor-pointer disabled:opacity-40 shadow"
                        >
                          <RotateCcw className="w-3.5 h-3.5" />
                          {isBusy ? "Regenerating..." : "Regenerate Clip"}
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleApproveClip(shot.id)}
                          className={`flex-1 py-2 px-3 rounded-xl text-xs font-bold flex items-center justify-center gap-1.5 transition cursor-pointer disabled:opacity-40 ${
                            clipApproval === "approved"
                              ? "bg-emerald-600/20 border border-emerald-500/40 text-emerald-300"
                              : "bg-emerald-600 hover:bg-emerald-500 text-white shadow"
                          }`}
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          {clipApproval === "approved" ? "Approved" : "Approve Clip"}
                        </button>
                      )}

                      {!isEditing ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => setEditingClipId(shot.id)}
                          className="py-2 px-3 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer"
                        >
                          <RotateCcw className="w-3.5 h-3.5" /> Redo Clip
                        </button>
                      ) : (
                        <>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleRejectClip(shot)}
                            className="py-2 px-3 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-bold flex items-center gap-1.5 transition cursor-pointer"
                          >
                            <RotateCcw className="w-3.5 h-3.5" />
                            {isBusy ? "Regenerating..." : "Confirm Redo"}
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingClipId(null)}
                            className="py-2 px-2 text-xs text-slate-400 hover:text-white cursor-pointer"
                          >
                            Cancel
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
