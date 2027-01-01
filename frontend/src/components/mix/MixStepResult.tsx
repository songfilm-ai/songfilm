// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import {
  ChevronRight,
  Clapperboard,
  Download,
  FileSpreadsheet,
  Loader2,
  PartyPopper,
  RotateCcw,
  Sparkles,
} from "lucide-react";
import { mixApi, mixFileUrl } from "../../api";
import { formatCueTime } from "../../lib/mixHelpers";
import type {
  MixVisualPacing,
  ProjectDetail,
  ProjectSummary,
  SetlistPlanResult,
  SnippetInfo,
  TwoTrackPlanResult,
  VideoCueSheet,
  VideoStyle,
} from "../../types";
import { MixAudioPlayer, MixTransitionPreviewPlayer } from "./MixAudioPlayer";
import { MixCandidateCard } from "./MixCandidateCard";

interface MixStepResultProps {
  outputFileId: string;
  executeJobId: string | null;
  planJobId: string | null;
  profileName: string;
  mixMode: "junction" | "setlist" | null;
  twoTrackPlan: TwoTrackPlanResult | null;
  setlistPlan: SetlistPlanResult | null;
  selectedTransition: string | null;
  transitionSnippetId: string | null;
  junctionSnippets: SnippetInfo[];
  cueSheet: VideoCueSheet | null;
  loadingCues: boolean;
  cuesError: string | null;
  projects: ProjectSummary[];
  onGenerateCues: () => void;
  onSentToVideoProject: (project: ProjectDetail) => void;
  onRestart: () => void;
}

export const MixStepResult: React.FC<MixStepResultProps> = ({
  outputFileId,
  executeJobId,
  planJobId,
  profileName,
  mixMode,
  twoTrackPlan,
  setlistPlan,
  selectedTransition,
  transitionSnippetId,
  junctionSnippets,
  cueSheet,
  loadingCues,
  cuesError,
  projects,
  onGenerateCues,
  onSentToVideoProject,
  onRestart,
}) => {
  const defaultTitle = `${profileName.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())} Mix Video`;
  const [bridgeMode, setBridgeMode] = useState<"new" | "existing">("new");
  const [projectTitle, setProjectTitle] = useState(defaultTitle);
  const [targetProjectId, setTargetProjectId] = useState(projects[0]?.id ?? "");
  const [videoStyle, setVideoStyle] = useState<VideoStyle>("visual");
  const [visualPacing, setVisualPacing] = useState<MixVisualPacing>("visual_acts");
  const [demoMode, setDemoMode] = useState(true);
  const [includeTimeline, setIncludeTimeline] = useState(true);
  const [sending, setSending] = useState(false);
  const [bridgeError, setBridgeError] = useState<string | null>(null);

  useEffect(() => {
    if (projects.length === 0) {
      setTargetProjectId("");
      if (bridgeMode === "existing") setBridgeMode("new");
      return;
    }
    if (!projects.some((p) => p.id === targetProjectId)) {
      setTargetProjectId(projects[0].id);
    }
  }, [projects, targetProjectId, bridgeMode]);

  const chosenCandidate =
    mixMode === "junction" && twoTrackPlan
      ? twoTrackPlan.ranked.find((c) => c.name === selectedTransition) ?? null
      : null;

  const handleSendToVideo = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!executeJobId) return;
    if (bridgeMode === "existing" && !targetProjectId) return;
    setBridgeError(null);
    setSending(true);
    try {
      const updated = await mixApi.sendToVideoProject(executeJobId, {
        target_project_id: bridgeMode === "existing" ? targetProjectId : null,
        title: bridgeMode === "new" ? projectTitle.trim() || defaultTitle : undefined,
        demo_mode: demoMode,
        video_style: videoStyle,
        include_timeline_in_guidance: includeTimeline,
        mix_config: { visual_pacing: visualPacing },
      });
      onSentToVideoProject(updated);
    } catch (err) {
      setBridgeError(
        err instanceof Error ? err.message : "Could not send mix to Music Video Studio."
      );
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="bg-[#171613] border border-[#2DD4BF]/35 border-l-[3px] border-l-[#2DD4BF] rounded-2xl p-6 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-[#2DD4BF]/15 border border-[#2DD4BF]/35 flex items-center justify-center text-[#2DD4BF]">
            <PartyPopper className="w-5 h-5" />
          </div>
          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wider text-[#2DD4BF]">
              Step 4 · Master Render Ready
            </span>
            <h2 className="text-xl font-bold text-[#F4EFE6]">Your Continuous Mix Is Ready</h2>
            <p className="text-xs text-[#A8A095]">
              Audition the master mix and per-transition clips, export a video cue sheet, or launch
              directly into SongFilm&apos;s Music Video Director.
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onRestart}
          className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#F4EFE6] inline-flex items-center gap-1.5 cursor-pointer transition"
        >
          <RotateCcw className="w-3.5 h-3.5" /> Start New Mix
        </button>
      </div>

      {/* Full Master Player */}
      <MixAudioPlayer fileId={outputFileId} label="Full Master Mix" />

      {/* Bridge to SongFilm Music Video Studio */}
      {executeJobId && (
        <form
          onSubmit={handleSendToVideo}
          className="bg-[#171613] border border-[#2E2B26] border-l-[3px] border-l-[#F26430] rounded-2xl p-6 space-y-4"
        >
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="w-9 h-9 rounded-xl bg-[#F26430]/15 border border-[#F26430]/35 flex items-center justify-center text-[#F26430] shrink-0">
                <Clapperboard className="w-4 h-4" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-[#F4EFE6]">
                  Turn This Mix Into a Music Video (SongFilm Bridge)
                </h3>
                <p className="text-xs text-[#A8A095]">
                  Import this master mix directly into Stage 1 with its WeaveShift transition
                  timestamps attached to your visual direction.
                </p>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="flex gap-1.5 bg-[#12110F] p-1 rounded-xl border border-[#2E2B26]">
              <button
                type="button"
                onClick={() => setBridgeMode("new")}
                className={`flex-1 py-1.5 px-2.5 rounded-lg text-xs font-semibold cursor-pointer transition ${
                  bridgeMode === "new"
                    ? "bg-[#F26430] text-[#12110F] font-bold"
                    : "text-[#A8A095] hover:text-[#F4EFE6]"
                }`}
              >
                Create New Video Project
              </button>
              <button
                type="button"
                disabled={projects.length === 0}
                onClick={() => {
                  setBridgeMode("existing");
                  if (!targetProjectId && projects[0]) setTargetProjectId(projects[0].id);
                }}
                className={`flex-1 py-1.5 px-2.5 rounded-lg text-xs font-semibold cursor-pointer disabled:opacity-40 transition ${
                  bridgeMode === "existing"
                    ? "bg-[#F26430] text-[#12110F] font-bold"
                    : "text-[#A8A095] hover:text-[#F4EFE6]"
                }`}
              >
                Load Into Existing ({projects.length})
              </button>
            </div>

            {bridgeMode === "new" ? (
              <input
                type="text"
                value={projectTitle}
                onChange={(e) => setProjectTitle(e.target.value)}
                placeholder="Music video project title"
                className="px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] placeholder-[#948C82] focus:outline-none focus:border-[#F26430]"
              />
            ) : (
              <select
                value={targetProjectId}
                onChange={(e) => setTargetProjectId(e.target.value)}
                className="px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#F26430]"
              >
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.title}
                  </option>
                ))}
              </select>
            )}
          </div>

          {bridgeMode === "new" && (
            <div className="flex flex-wrap items-center gap-4 text-xs text-[#D8D1C6]">
              <label className="flex items-center gap-2">
                <span className="text-[#A8A095]">Video style:</span>
                <select
                  value={videoStyle}
                  onChange={(e) => setVideoStyle(e.target.value as VideoStyle)}
                  className="px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6]"
                >
                  <option value="visual">Visual (B-roll / DJ set — no vocals required)</option>
                  <option value="narrative">Narrative (recurring characters, no lip-sync)</option>
                  <option value="lipsync">Lip-Sync (singer performance + cutaways)</option>
                </select>
              </label>

              <label className="flex items-center gap-2">
                <span className="text-[#A8A095]">Visual pacing:</span>
                <select
                  value={visualPacing}
                  onChange={(e) => setVisualPacing(e.target.value as MixVisualPacing)}
                  className="px-2.5 py-1.5 bg-[#12110F] border border-[#3A3630] rounded-lg text-xs text-[#F4EFE6]"
                >
                  <option value="visual_acts">Visual Acts (Recommended — 3–4 cohesive chapters)</option>
                  <option value="living_scene">Living Scene (1 locked-camera loop/track)</option>
                  <option value="unified_pool">Unified Mix Pool (Shuffled across mix)</option>
                  <option value="per_track">Per-Track Loops (Classic isolated)</option>
                </select>
              </label>

              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={demoMode}
                  onChange={(e) => setDemoMode(e.target.checked)}
                  className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
                />
                <span>Start in Local Demo Engine</span>
              </label>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3">
            <label className="flex items-center gap-2 text-xs text-[#D8D1C6] cursor-pointer">
              <input
                type="checkbox"
                checked={includeTimeline}
                onChange={(e) => setIncludeTimeline(e.target.checked)}
                className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
              />
              <span>Include WeaveShift tracklist &amp; transition timestamps in Director Guidance</span>
            </label>

            <button
              type="submit"
              disabled={sending || (bridgeMode === "existing" && !targetProjectId)}
              className="px-5 py-2.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] disabled:opacity-50 text-[#12110F] text-xs font-bold inline-flex items-center gap-2 shadow-md shadow-[#F26430]/20 cursor-pointer transition"
            >
              {sending ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" /> Importing Mix…
                </>
              ) : (
                <>
                  <Sparkles className="w-4 h-4" /> Open in Music Video Studio
                </>
              )}
            </button>
          </div>

          {bridgeError && (
            <div className="p-3 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
              {bridgeError}
            </div>
          )}
        </form>
      )}

      {/* Video Cue Sheet Generator (weaveshift.cues) */}
      {planJobId && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-xs font-bold text-[#F4EFE6] flex items-center gap-1.5">
                <FileSpreadsheet className="w-4 h-4 text-[#2DD4BF]" />
                Video Cue Sheet (Energy Lifts, Drops &amp; Breakdowns)
              </h3>
              <p className="text-[11px] text-[#A8A095] mt-0.5">
                Analyze every track with <code className="font-mono text-[#2DD4BF]">weaveshift.cues</code>{" "}
                to map first lift, main peak, second peak, and breakdown timestamps onto the final mix
                timeline.
              </p>
            </div>
            <div className="flex items-center gap-2">
              {cueSheet && (
                <a
                  href={mixFileUrl(cueSheet.csv_file_id)}
                  download
                  className="px-3 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#2DD4BF] inline-flex items-center gap-1.5 transition"
                >
                  <Download className="w-3.5 h-3.5" /> Download CSV
                </a>
              )}
              <button
                type="button"
                disabled={loadingCues}
                onClick={onGenerateCues}
                className="px-3.5 py-2 rounded-xl bg-[#2DD4BF]/12 hover:bg-[#2DD4BF]/20 border border-[#2DD4BF]/35 text-[#8EECE1] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50 transition"
              >
                {loadingCues ? (
                  <>
                    <Loader2 className="w-3.5 h-3.5 animate-spin" /> Analyzing Cues…
                  </>
                ) : cueSheet ? (
                  "Regenerate Cues"
                ) : (
                  "Generate Video Cue Sheet"
                )}
              </button>
            </div>
          </div>

          {cuesError && (
            <div className="p-3 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
              {cuesError}
            </div>
          )}

          {cueSheet && (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs border-collapse">
                <thead>
                  <tr className="border-b border-[#2E2B26] text-[11px] text-[#A8A095]">
                    <th className="py-2 pr-3 font-semibold">Track</th>
                    <th className="py-2 px-2 font-semibold">BPM</th>
                    <th className="py-2 px-2 font-semibold">Mix Start</th>
                    <th className="py-2 px-2 font-semibold">First Lift</th>
                    <th className="py-2 px-2 font-semibold">Main Peak</th>
                    <th className="py-2 px-2 font-semibold">Breakdown</th>
                    <th className="py-2 px-2 font-semibold">Transition Out</th>
                    <th className="py-2 pl-2 font-semibold">Confidence</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#2E2B26]/70">
                  {cueSheet.cues.map((row, idx) => (
                    <tr key={`${row.title}-${idx}`} className="text-[#E6DFD3]">
                      <td className="py-2 pr-3 font-medium text-[#F4EFE6] max-w-[180px] truncate">
                        {row.title}
                      </td>
                      <td className="py-2 px-2 font-mono tabular-nums text-[#2DD4BF]">
                        {row.bpm_detected ? row.bpm_detected.toFixed(0) : "—"}
                      </td>
                      <td className="py-2 px-2 font-mono tabular-nums">
                        {formatCueTime(row.final_start_sec)}
                      </td>
                      <td className="py-2 px-2 font-mono tabular-nums">
                        {formatCueTime(row.first_lift_final_sec ?? row.first_lift_sec)}
                      </td>
                      <td className="py-2 px-2 font-mono tabular-nums text-[#F26430] font-semibold">
                        {formatCueTime(row.main_peak_final_sec ?? row.main_peak_sec)}
                      </td>
                      <td className="py-2 px-2 font-mono tabular-nums">
                        {formatCueTime(row.breakdown_final_sec ?? row.breakdown_sec)}
                      </td>
                      <td className="py-2 px-2 font-mono tabular-nums text-[#60A5FA]">
                        {formatCueTime(row.transition_out_sec)}
                      </td>
                      <td className="py-2 pl-2 capitalize text-[#A8A095]">{row.confidence}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Transition Previews & Verdict Recaps */}
      {mixMode === "junction" && (transitionSnippetId || chosenCandidate) && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-5 space-y-3">
          <h3 className="text-xs font-bold text-[#F4EFE6]">Transition Audition &amp; Reasoning</h3>
          {transitionSnippetId && (
            <MixTransitionPreviewPlayer label="Just this transition" fileId={transitionSnippetId} />
          )}
          {chosenCandidate && (
            <details className="group">
              <summary className="cursor-pointer list-none text-xs font-medium text-[#A8A095] hover:text-[#F4EFE6] inline-flex items-center gap-1">
                <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" />
                Why this transition was chosen
              </summary>
              <div className="mt-2.5">
                <MixCandidateCard candidate={chosenCandidate} />
              </div>
            </details>
          )}
        </div>
      )}

      {mixMode === "setlist" && setlistPlan && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
          <h3 className="text-xs font-bold text-[#F4EFE6]">
            Every Transition ({setlistPlan.junctions.length})
          </h3>
          <div className="space-y-3">
            {setlistPlan.junctions.map((junction) => {
              const snippet = junctionSnippets.find((s) => s.junction_index === junction.index);
              const candidate =
                junction.ranked.find((c) => c.name === junction.selected_candidate) ?? null;
              const label = `${junction.index}. ${junction.from_title} → ${junction.to_title}`;
              return (
                <div key={junction.index} className="space-y-2">
                  {snippet ? (
                    <MixTransitionPreviewPlayer label={label} fileId={snippet.file_id} />
                  ) : (
                    <p className="text-xs font-medium text-[#D8D1C6]">{label}</p>
                  )}
                  {candidate && (
                    <details className="group">
                      <summary className="cursor-pointer list-none text-[11px] font-medium text-[#A8A095] hover:text-[#F4EFE6] inline-flex items-center gap-1">
                        <ChevronRight className="w-3 h-3 transition-transform group-open:rotate-90" />
                        Why this transition
                      </summary>
                      <div className="mt-2">
                        <MixCandidateCard candidate={candidate} />
                      </div>
                    </details>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
