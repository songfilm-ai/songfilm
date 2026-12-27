// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clapperboard,
  Loader2,
  Pause,
  Play,
  Sparkles,
  Zap,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import { getActiveAttempt, type ProjectDetail } from "../types";
import { LiveGenerationBar } from "./LiveGenerationBar";
import { friendlyName, shotLabel } from "../lib/friendlyLabels";
import { assembledPreviewCacheKey } from "../lib/draftPreviewUtils";
import { resolveShotLyrics } from "../lib/shotLyrics";

interface AutopilotMonitorProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail) => void;
  onTakeControl: () => void;
  onGoToFinish: () => void;
}

const STEPS = [
  { key: "plan", label: "Analyze & Direct Plan" },
  { key: "approve_prompts", label: "Approve shot plan" },
  { key: "stills", label: "Render & QC Stills" },
  { key: "videos", label: "Render & QC Clips" },
  { key: "assemble", label: "Assemble Fast Draft" },
];

export const AutopilotMonitor: React.FC<AutopilotMonitorProps> = ({
  project,
  onUpdated,
  onTakeControl,
  onGoToFinish,
}) => {
  const [pausing, setPausing] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [upgrading, setUpgrading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const job = project.autopilot;
  if (!job) return null;

  const isRunning = job.status === "queued" || job.status === "running";
  const isCompleted = job.status === "completed";
  const isPaused = job.status === "paused";
  const isFailed = job.status === "failed";

  const pct = isCompleted
    ? 100
    : Math.min(96, Math.max(6, Math.round((job.step_index / Math.max(1, job.total_steps)) * 100)));

  const shots = project.manifest?.shots ?? [];
  const previewUrl =
    isCompleted && project.assembled_video_path
      ? projectFileUrl(project.id, project.assembled_video_path, assembledPreviewCacheKey(project))
      : null;

  const handlePause = async () => {
    setError(null);
    setPausing(true);
    try {
      const updated = await api.pauseAutopilot(project.id);
      onUpdated(updated);
      onTakeControl();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not pause Autopilot");
    } finally {
      setPausing(false);
    }
  };

  const handleResume = async () => {
    setError(null);
    setResuming(true);
    try {
      const updated = await api.startAutopilot(project.id, { draft: job.draft });
      onUpdated(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not resume Autopilot");
    } finally {
      setResuming(false);
    }
  };

  const handleUpgrade1080p = async () => {
    setError(null);
    setUpgrading(true);
    try {
      const updated = await api.startFinalRender(project.id, "1080p");
      onUpdated(updated);
      onGoToFinish();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start 1080p master render");
    } finally {
      setUpgrading(false);
    }
  };

  return (
    <div className="max-w-5xl mx-auto space-y-6">
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-6 space-y-5 shadow-2xl shadow-black/40">
        {/* Top Row */}
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[#F0A500]">
              {isRunning && <Loader2 className="w-3.5 h-3.5 animate-spin text-[#F26430]" />}
              {isCompleted && <CheckCircle2 className="w-3.5 h-3.5 text-[#2DD4BF]" />}
              {isFailed && <AlertTriangle className="w-3.5 h-3.5 text-[#E5534B]" />}
              <span>
                {isRunning
                  ? "Autopilot Running · Fast Draft Preview"
                  : isCompleted
                    ? "Fast Draft Preview Ready"
                    : isPaused
                      ? "Autopilot Paused"
                      : "Autopilot Failed"}
              </span>
            </div>
            <h2 className="text-xl font-bold text-[#F4EFE6] mt-1">
              {project.title}
              {isRunning && job.total_shots > 0 && (
                <span className="ml-2 text-sm font-normal text-[#A8A095]">
                  ({job.completed_shots}/{job.total_shots} shots)
                </span>
              )}
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {isRunning && (
              <button
                type="button"
                disabled={pausing}
                onClick={handlePause}
                className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
              >
                <Pause className="w-3.5 h-3.5 text-[#F0A500]" />
                {pausing ? "Pausing..." : "Pause & Take Control"}
              </button>
            )}

            {(isPaused || isFailed) && (
              <>
                <button
                  type="button"
                  onClick={onTakeControl}
                  className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold transition cursor-pointer"
                >
                  Continue in Guided Mode
                </button>
                <button
                  type="button"
                  disabled={resuming}
                  onClick={handleResume}
                  className="px-4 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
                >
                  <Play className="w-3.5 h-3.5" />
                  {resuming ? "Resuming..." : "Resume Autopilot"}
                </button>
              </>
            )}

            {isCompleted && (
              <>
                <button
                  type="button"
                  onClick={onTakeControl}
                  className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold flex items-center gap-1.5 transition cursor-pointer"
                >
                  <Clapperboard className="w-3.5 h-3.5 text-[#F0A500]" />
                  Edit Any Shot
                </button>
                <button
                  type="button"
                  disabled={upgrading}
                  onClick={handleUpgrade1080p}
                  className="px-5 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold shadow-lg shadow-[#F26430]/20 flex items-center gap-1.5 transition cursor-pointer disabled:opacity-50"
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  {upgrading ? "Starting 1080p Render..." : "Upgrade to 1080p Master"}
                </button>
              </>
            )}
          </div>
        </div>

        {(error || job.error) && (
          <div className="p-3.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
            {error || job.error}
          </div>
        )}

        {/* Progress Bar + Stage Pills */}
        <div className="space-y-3">
          <div className="w-full h-2.5 rounded-full bg-[#12110F] border border-[#2E2B26] overflow-hidden">
            <div
              className="h-full bg-[#F26430] transition-all duration-500"
              style={{ width: `${pct}%` }}
            />
          </div>
          <LiveGenerationBar
            projectId={project.id}
            active={isRunning}
            fallbackLabel="Running Autopilot generation..."
            allowInterrupt={false}
          />
          <div className="flex flex-wrap gap-2">
            {STEPS.map((st, idx) => {
              const stepNum = idx + 1;
              const done = isCompleted || job.step_index > stepNum;
              const active = isRunning && job.step_index === stepNum;
              return (
                <span
                  key={st.key}
                  className={`px-2.5 py-1 rounded-lg text-xs border flex items-center gap-1.5 ${
                    done
                      ? "bg-[#1FB6A6]/12 border-[#1FB6A6]/35 text-[#6CE5D7]"
                      : active
                        ? "bg-[#F26430]/15 border-[#F26430]/50 text-[#F4EFE6] font-semibold"
                        : "bg-[#12110F] border-[#2E2B26] text-[#7D766D]"
                  }`}
                >
                  <Zap className="w-3 h-3" />
                  {st.label}
                </span>
              );
            })}
          </div>
        </div>

        {/* Completed Preview Player */}
        {previewUrl && (
          <div className="rounded-2xl overflow-hidden border border-[#2E2B26] bg-[#0D0C0A]">
            {project.assembled_video_stale && (
              <div
                role="status"
                className="px-4 py-2.5 bg-[#F0A500]/12 border-b border-[#F0A500]/35 flex items-center gap-2 text-xs text-[#F8C85C]"
              >
                <AlertTriangle className="w-3.5 h-3.5 text-[#F0A500] shrink-0" />
                <span>
                  Draft preview is out of date — rebuild in Finish to include your latest clip
                  changes.
                </span>
              </div>
            )}
            <div className="aspect-video">
              <video
                src={previewUrl}
                controls
                playsInline
                preload="metadata"
                className="w-full h-full"
              />
            </div>
          </div>
        )}

        {/* Live Filling Storyboard Grid */}
        {shots.length > 0 && (
          <div className="space-y-2.5 pt-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-[#F4EFE6]">
                Live Storyboard ({shots.length} shots)
              </span>
              <span className="text-[#A8A095]">
                Click any frame to pause &amp; edit in Guided Mode
              </span>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              {shots.map((shot) => {
                const still = getActiveAttempt(shot.still);
                const video = getActiveAttempt(shot.video);
                const shotLyrics = resolveShotLyrics(shot, project.analysis);
                return (
                  <button
                    key={shot.id}
                    type="button"
                    title={shotLyrics ? `"${shotLyrics}"` : undefined}
                    onClick={isRunning ? handlePause : onTakeControl}
                    className="rounded-xl overflow-hidden border border-[#2E2B26] hover:border-[#F26430]/70 bg-[#12110F] text-left transition cursor-pointer"
                  >
                    <div className="aspect-video bg-[#191714] relative flex items-center justify-center">
                      {still?.path ? (
                        <img
                          src={projectFileUrl(
                            project.id,
                            still.path,
                            `${still.number}_${project.updated_at}`
                          )}
                          alt={shot.id}
                          className="w-full h-full object-cover"
                        />
                      ) : (
                        <span className="text-[11px] text-[#7D766D]">Queued</span>
                      )}
                      {video?.path && (
                        <span className="absolute top-1.5 right-1.5 px-1.5 py-0.5 rounded bg-[#1FB6A6] text-[#141311] text-[10px] font-bold">
                          Clip ✓
                        </span>
                      )}
                    </div>
                    <div className="p-2 space-y-0.5">
                      <div className="flex items-center justify-between text-[11px] gap-1.5">
                        <span className="font-semibold text-[#60A5FA] shrink-0">
                          {shotLabel(shot.id)}
                        </span>
                        <span className="text-[10px] text-[#A8A095] tabular-nums truncate">
                          {shot.start.toFixed(1)}s–{shot.end.toFixed(1)}s · {friendlyName(shot.type)}
                        </span>
                      </div>
                      {shotLyrics ? (
                        <div className="text-[10px] italic text-[#93C5FD] truncate">
                          &ldquo;{shotLyrics}&rdquo;
                        </div>
                      ) : shot.section ? (
                        <div className="text-[10px] text-[#7D766D] truncate">{shot.section}</div>
                      ) : null}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
