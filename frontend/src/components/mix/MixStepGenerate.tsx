// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  Loader2,
  RotateCcw,
  Sliders,
  Wand2,
  XCircle,
} from "lucide-react";
import type { CandidatePreview, MixPhase, SetlistPreview } from "../../hooks/useMixJob";
import { formatAudioDuration, verdictTone } from "../../lib/mixHelpers";
import type {
  MixCapabilities,
  MixJobStatus,
  OutputFormat,
  SetlistMode,
  SetlistPlanResult,
  TwoTrackMode,
  TwoTrackPlanResult,
  VocalMethod,
} from "../../types";
import { MixTransitionPreviewPlayer } from "./MixAudioPlayer";
import { MixCandidateCard } from "./MixCandidateCard";

const PROGRESS_STEPS = [
  { key: "analyzing", label: "Analyzing beats, loudness & vocals" },
  { key: "scoring", label: "Scoring transition candidates" },
  { key: "rendering", label: "Rendering continuous mix" },
  { key: "done", label: "Master ready" },
] as const;

const TWO_TRACK_MODES: Array<{ value: TwoTrackMode; label: string }> = [
  { value: "all", label: "Compare all candidates (Recommended)" },
  { value: "profile", label: "Selected profile only" },
  { value: "vocal_safe", label: "Vocal safe" },
  { value: "beat_aligned", label: "Beat aligned" },
  { value: "smooth", label: "Smooth blend" },
  { value: "quick_cut", label: "Quick cut" },
  { value: "vocal_ducked", label: "Vocal ducked" },
  { value: "long_blend", label: "Long blend" },
];

const SETLIST_MODES: Array<{ value: SetlistMode; label: string }> = [
  { value: "profile", label: "Use selected profile (Recommended)" },
  { value: "recommended", label: "Engine auto-recommended" },
  { value: "smooth", label: "Smooth blend" },
  { value: "vocal_safe", label: "Vocal safe" },
  { value: "beat_aligned", label: "Beat aligned" },
  { value: "quick_cut", label: "Quick cut" },
  { value: "vocal_ducked", label: "Vocal ducked" },
  { value: "long_blend", label: "Long blend" },
  { value: "natural", label: "Natural pause (no crossfade)" },
];

function progressIndex(phase: MixPhase, jobStatus: MixJobStatus | null): number {
  if (phase === "done") return 3;
  if (phase === "executing") return 2;
  if (phase === "planning") {
    if (jobStatus === "scoring") return 1;
    if (jobStatus === "analyzing") return 0;
    return 0;
  }
  return -1;
}

interface MixStepGenerateProps {
  trackCount: number;
  estimatedDurationSec: number | null;
  profileName: string;
  useCustomToml: boolean;
  capabilities: MixCapabilities | null;
  twoTrackMode: TwoTrackMode;
  setlistMode: SetlistMode;
  vocalMethod: VocalMethod;
  outputFormat: OutputFormat;
  phase: MixPhase;
  jobStatus: MixJobStatus | null;
  error: string | null;
  mixMode: "junction" | "setlist" | null;
  twoTrackPlan: TwoTrackPlanResult | null;
  setlistPlan: SetlistPlanResult | null;
  selectedTransition: string | null;
  previewsByCandidate: Record<string, CandidatePreview>;
  setlistPreview: SetlistPreview | null;
  onTwoTrackModeChange: (mode: TwoTrackMode) => void;
  onSetlistModeChange: (mode: SetlistMode) => void;
  onVocalMethodChange: (method: VocalMethod) => void;
  onOutputFormatChange: (fmt: OutputFormat) => void;
  onSelectTransition: (candidateName: string) => void;
  onRequestPreview: (candidateName: string) => void;
  onPlan: () => void;
  onConfirmExecute: () => void;
  onReplan: () => void;
  onViewResult: () => void;
  onBack: () => void;
}

export const MixStepGenerate: React.FC<MixStepGenerateProps> = ({
  trackCount,
  estimatedDurationSec,
  profileName,
  useCustomToml,
  capabilities,
  twoTrackMode,
  setlistMode,
  vocalMethod,
  outputFormat,
  phase,
  jobStatus,
  error,
  mixMode,
  twoTrackPlan,
  setlistPlan,
  selectedTransition,
  previewsByCandidate,
  setlistPreview,
  onTwoTrackModeChange,
  onSetlistModeChange,
  onVocalMethodChange,
  onOutputFormatChange,
  onSelectTransition,
  onRequestPreview,
  onPlan,
  onConfirmExecute,
  onReplan,
  onViewResult,
  onBack,
}) => {
  const isBusy = phase === "planning" || phase === "executing";
  const isSetlist = (mixMode ?? (trackCount > 2 ? "setlist" : "junction")) === "setlist";
  const demucsAvailable = capabilities?.demucs_available ?? false;
  const activeIdx = progressIndex(phase, jobStatus);

  const flaggedJunctions =
    setlistPlan?.junctions.filter((j) => {
      const chosen = j.ranked.find((c) => c.name === j.selected_candidate);
      return chosen && verdictTone(chosen.verdict) === "caution";
    }).length ?? 0;

  return (
    <div className="space-y-6">
      <div className="bg-[#171613] border border-[#2E2B26] border-l-[3px] border-l-[#2DD4BF] rounded-2xl p-6 flex flex-wrap items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-[#2DD4BF]">
            Step 3 · Analyze, Score &amp; Audition Transitions
          </span>
          <h2 className="text-xl font-bold text-[#F4EFE6] mt-0.5">
            {phase === "reviewing" ? "Review & Audition Transitions" : "Configure & Plan Your Mix"}
          </h2>
          <p className="text-xs text-[#A8A095] mt-1">
            {trackCount > 0 ? `${trackCount} tracks` : "Resumed mix"} ·{" "}
            <span className="capitalize text-[#FFB394] font-medium">
              {useCustomToml ? "Custom TOML" : profileName.replace(/_/g, " ")} profile
            </span>
            {estimatedDurationSec !== null && estimatedDurationSec > 0 && (
              <> · {formatAudioDuration(estimatedDurationSec)} total source audio</>
            )}
          </p>
        </div>
        {phase === "reviewing" && (
          <button
            type="button"
            onClick={onReplan}
            className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#F4EFE6] inline-flex items-center gap-1.5 cursor-pointer transition"
          >
            <RotateCcw className="w-3.5 h-3.5" /> Adjust Settings
          </button>
        )}
      </div>

      {/* Idle: Configuration & Plan CTA */}
      {phase === "idle" && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-6 space-y-5">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {/* Transition Mode */}
            <div>
              <label className="block text-xs font-bold text-[#F4EFE6] mb-1.5 flex items-center gap-1.5">
                <Sliders className="w-3.5 h-3.5 text-[#F26430]" />
                Transition Strategy
              </label>
              {isSetlist ? (
                <select
                  value={useCustomToml ? "profile" : setlistMode}
                  disabled={useCustomToml}
                  onChange={(e) => onSetlistModeChange(e.target.value as SetlistMode)}
                  className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#F26430] disabled:opacity-60"
                >
                  {SETLIST_MODES.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
              ) : (
                <select
                  value={useCustomToml ? "profile" : twoTrackMode}
                  disabled={useCustomToml}
                  onChange={(e) => onTwoTrackModeChange(e.target.value as TwoTrackMode)}
                  className="w-full px-3 py-2 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs text-[#F4EFE6] focus:outline-none focus:border-[#F26430] disabled:opacity-60"
                >
                  {TWO_TRACK_MODES.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
              )}
              {useCustomToml ? (
                <p className="text-[11px] text-[#A8A095] mt-1">
                  Custom TOML profiles always score in <code className="font-mono">profile</code>{" "}
                  mode.
                </p>
              ) : (
                !isSetlist &&
                twoTrackMode === "all" && (
                  <p className="text-[11px] text-[#A8A095] mt-1">
                    Ranks all built-in transition styles to compare &amp; audition; pick{" "}
                    <span className="text-[#E6DFD3]">Selected profile only</span> to score strictly
                    with your chosen profile.
                  </p>
                )
              )}
            </div>

            {/* Output Format */}
            <div>
              <span className="block text-xs font-bold text-[#F4EFE6] mb-1.5">Master Output Format</span>
              <div className="grid grid-cols-2 gap-2">
                {(["wav", "mp3"] as const).map((fmt) => (
                  <button
                    key={fmt}
                    type="button"
                    onClick={() => onOutputFormatChange(fmt)}
                    className={`py-2 px-3 rounded-xl text-xs font-semibold border transition cursor-pointer ${
                      outputFormat === fmt
                        ? "bg-[#F26430]/15 border-[#F26430] text-[#F4EFE6]"
                        : "bg-[#12110F] border-[#2E2B26] text-[#A8A095] hover:text-[#F4EFE6] hover:border-[#3A3630]"
                    }`}
                  >
                    {fmt === "wav" ? "WAV (Lossless)" : "MP3 (320 kbps)"}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {/* Vocal Analysis Method */}
          <label
            className={`flex items-start gap-3 p-3.5 rounded-xl border bg-[#12110F] ${
              demucsAvailable
                ? "border-[#3A3630] cursor-pointer"
                : "border-[#2E2B26] opacity-60 cursor-not-allowed"
            }`}
          >
            <input
              type="checkbox"
              checked={vocalMethod === "demucs"}
              disabled={!demucsAvailable}
              onChange={(e) => onVocalMethodChange(e.target.checked ? "demucs" : "heuristic")}
              className="mt-0.5 rounded border-[#3A3630] bg-[#171613] accent-[#F26430]"
            />
            <div className="text-xs space-y-0.5">
              <div className="font-semibold text-[#F4EFE6]">
                Use neural vocal separation (Demucs) for vocal-safety scoring
              </div>
              <div className="text-[11px] text-[#A8A095]">
                {demucsAvailable
                  ? "More accurate vocal collision avoidance (slower than heuristic)."
                  : "Using fast heuristic vocal detection. Set SONGFILM_ALLOW_DEMUCS=true to enable neural Demucs separation."}
              </div>
            </div>
          </label>

          <button
            type="button"
            onClick={onPlan}
            className="w-full py-3 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#12110F] text-xs font-bold inline-flex items-center justify-center gap-2 shadow-md shadow-[#F26430]/20 cursor-pointer transition"
          >
            <Wand2 className="w-4 h-4" />
            Analyze Tracks &amp; Score Transitions
          </button>
        </div>
      )}

      {/* Done banner if user stepped back from Step 4 */}
      {phase === "done" && (
        <div className="bg-[#2DD4BF]/10 border border-[#2DD4BF]/35 rounded-2xl p-6 flex flex-wrap items-center justify-between gap-4">
          <div className="text-xs text-[#8EECE1]">
            This mix has finished rendering. You can return to the Master Mix view or start a fresh
            plan with different settings.
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onReplan}
              className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#F4EFE6] cursor-pointer transition"
            >
              Re-plan With New Settings
            </button>
            <button
              type="button"
              onClick={onViewResult}
              className="px-4 py-2 rounded-xl bg-[#1FB6A6] hover:bg-[#25CCBA] text-xs font-bold text-[#12110F] cursor-pointer transition"
            >
              View Master Mix
            </button>
          </div>
        </div>
      )}

      {/* Progress / Error Stepper */}
      {(phase === "planning" || phase === "executing" || phase === "failed") && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-6 space-y-4">
          {phase === "failed" ? (
            <div className="space-y-3">
              <div className="flex items-start gap-2.5 text-[#F6A6A1] text-xs">
                <XCircle className="w-4 h-4 shrink-0 mt-0.5 text-[#E5534B]" />
                <span>{error ?? "Mix job failed."}</span>
              </div>
              <button
                type="button"
                onClick={onReplan}
                className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#F4EFE6] cursor-pointer transition"
              >
                Try Again
              </button>
            </div>
          ) : (
            <div className="space-y-3">
              {PROGRESS_STEPS.map((s, idx) => {
                const complete = activeIdx > idx;
                const active = activeIdx === idx;
                return (
                  <div key={s.key} className="flex items-center gap-3">
                    <span
                      className={`w-7 h-7 rounded-full flex items-center justify-center text-xs font-bold shrink-0 ${
                        complete
                          ? "bg-[#1FB6A6] text-[#12110F]"
                          : active
                            ? "bg-[#F26430] text-[#12110F] shadow shadow-[#F26430]/35"
                            : "bg-[#12110F] border border-[#2E2B26] text-[#948C82]"
                      }`}
                    >
                      {complete ? (
                        <Check className="w-3.5 h-3.5" />
                      ) : active ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        idx + 1
                      )}
                    </span>
                    <span
                      className={`text-xs ${
                        complete || active ? "font-semibold text-[#F4EFE6]" : "text-[#948C82]"
                      }`}
                    >
                      {s.label}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Two-Track Candidate Review */}
      {phase === "reviewing" && mixMode === "junction" && twoTrackPlan && (
        <div className="space-y-4">
          <p className="text-xs text-[#D8D1C6]">
            WeaveShift ranked {twoTrackPlan.ranked.length} transition{" "}
            {twoTrackPlan.ranked.length === 1 ? "candidate" : "candidates"}. Audition the preview
            snippet or switch to an alternate before rendering the master mix.
          </p>

          <div className="space-y-3">
            {twoTrackPlan.ranked.map((candidate) => (
              <MixCandidateCard
                key={candidate.name}
                candidate={candidate}
                isSelected={candidate.name === (selectedTransition ?? twoTrackPlan.recommended_name)}
                onSelect={() => onSelectTransition(candidate.name)}
                preview={previewsByCandidate[candidate.name]}
                onRequestPreview={() => onRequestPreview(candidate.name)}
              />
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
            <div className="flex items-center gap-2 text-xs text-[#A8A095]">
              <span>Export format:</span>
              {(["wav", "mp3"] as const).map((fmt) => (
                <button
                  key={fmt}
                  type="button"
                  onClick={() => onOutputFormatChange(fmt)}
                  className={`px-2.5 py-1 rounded-lg border text-xs font-semibold cursor-pointer transition ${
                    outputFormat === fmt
                      ? "bg-[#F26430]/15 border-[#F26430] text-[#F4EFE6]"
                      : "bg-[#12110F] border-[#2E2B26] text-[#A8A095] hover:text-[#F4EFE6]"
                  }`}
                >
                  {fmt.toUpperCase()}
                </button>
              ))}
            </div>
            <button
              type="button"
              onClick={onConfirmExecute}
              className="px-6 py-3 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#12110F] text-xs font-bold inline-flex items-center gap-2 shadow-md shadow-[#F26430]/20 cursor-pointer transition"
            >
              <Wand2 className="w-4 h-4" />
              Render Master Mix ({outputFormat.toUpperCase()})
            </button>
          </div>
        </div>
      )}

      {/* N-Track Setlist Junction Review */}
      {phase === "reviewing" && mixMode === "setlist" && setlistPlan && (
        <div className="space-y-4">
          {setlistPreview?.status === "loading" && (
            <p className="flex items-center gap-2 text-xs text-[#A8A095]">
              <Loader2 className="w-3.5 h-3.5 animate-spin text-[#F26430]" />
              Rendering audition previews for every junction…
            </p>
          )}

          {flaggedJunctions > 0 && (
            <div className="p-3.5 rounded-xl bg-[#F0A500]/10 border border-[#F0A500]/35 text-[#F8C85C] text-xs flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-[#F0A500] shrink-0" />
              <span>
                {flaggedJunctions} of {setlistPlan.junctions.length} transitions are flagged for a
                closer listen below.
              </span>
            </div>
          )}

          <div className="space-y-4">
            {setlistPlan.junctions.map((junction) => {
              const snippet = setlistPreview?.snippets.find(
                (s) => s.junction_index === junction.index
              );
              const candidate =
                junction.ranked.find((c) => c.name === junction.selected_candidate) ?? null;
              return (
                <div key={junction.index} className="space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-[#FFB394]">
                      Junction {junction.index}: {junction.from_title} → {junction.to_title}
                    </span>
                    <span className="text-[11px] font-mono text-[#A8A095]">
                      @ {formatAudioDuration(junction.mix_transition_start_sec)}
                    </span>
                  </div>
                  {snippet && (
                    <MixTransitionPreviewPlayer
                      label={`Preview transition #${junction.index}`}
                      fileId={snippet.file_id}
                    />
                  )}
                  {candidate ? (
                    <MixCandidateCard candidate={candidate} />
                  ) : (
                    <div className="rounded-xl border border-[#2E2B26] bg-[#171613] p-3.5 text-xs text-[#D8D1C6] capitalize">
                      {junction.selected_candidate.replace(/_/g, " ")} transition (no scored
                      overlap)
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
            <div className="flex items-center gap-2 text-xs text-[#A8A095]">
              <span>Export format:</span>
              {(["wav", "mp3"] as const).map((fmt) => (
                <button
                  key={fmt}
                  type="button"
                  onClick={() => onOutputFormatChange(fmt)}
                  className={`px-2.5 py-1 rounded-lg border text-xs font-semibold cursor-pointer transition ${
                    outputFormat === fmt
                      ? "bg-[#F26430]/15 border-[#F26430] text-[#F4EFE6]"
                      : "bg-[#12110F] border-[#2E2B26] text-[#A8A095] hover:text-[#F4EFE6]"
                  }`}
                >
                  {fmt.toUpperCase()}
                </button>
              ))}
            </div>
            <button
              type="button"
              onClick={onConfirmExecute}
              className="px-6 py-3 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#12110F] text-xs font-bold inline-flex items-center gap-2 shadow-md shadow-[#F26430]/20 cursor-pointer transition"
            >
              <Wand2 className="w-4 h-4" />
              Render Full Setlist Mix ({outputFormat.toUpperCase()})
            </button>
          </div>
        </div>
      )}

      <div className="flex justify-start">
        <button
          type="button"
          disabled={isBusy}
          onClick={onBack}
          className="px-4 py-2.5 rounded-xl bg-[#1D1B18] hover:bg-[#26231F] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-40 transition"
        >
          <ArrowLeft className="w-4 h-4" /> Back to Profile
        </button>
      </div>
    </div>
  );
};
