// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Headphones,
  Info,
  Loader2,
} from "lucide-react";
import type { CandidatePreview } from "../../hooks/useMixJob";
import {
  explainCandidate,
  INVERTED_SCORE_KEYS,
  SCORE_EXPLANATIONS,
  SCORE_LABELS,
  verdictTone,
  type ComponentScoreMap,
} from "../../lib/mixHelpers";
import type { RankedCandidate } from "../../types";
import { MixTransitionPreviewPlayer } from "./MixAudioPlayer";

interface MixCandidateCardProps {
  candidate: RankedCandidate;
  isSelected?: boolean;
  onSelect?: () => void;
  preview?: CandidatePreview;
  onRequestPreview?: () => void;
}

export const MixCandidateCard: React.FC<MixCandidateCardProps> = ({
  candidate,
  isSelected,
  onSelect,
  preview,
  onRequestPreview,
}) => {
  const tone = verdictTone(candidate.verdict);

  return (
    <div
      className={`rounded-2xl border p-4 space-y-3 transition ${
        isSelected
          ? "bg-[#F26430]/[0.07] border-[#F26430] shadow-md shadow-[#F26430]/10"
          : tone === "caution"
            ? "bg-[#171613] border-[#F0A500]/45"
            : tone === "good"
              ? "bg-[#171613] border-[#2DD4BF]/30"
              : "bg-[#171613] border-[#2E2B26]"
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5 min-w-0">
          {tone === "good" && (
            <CheckCircle2 className="w-4 h-4 text-[#2DD4BF] mt-0.5 shrink-0" />
          )}
          {tone === "caution" && (
            <AlertTriangle className="w-4 h-4 text-[#F0A500] mt-0.5 shrink-0" />
          )}
          {tone === "neutral" && <Info className="w-4 h-4 text-[#A8A095] mt-0.5 shrink-0" />}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold text-[#F4EFE6] capitalize">
                {candidate.name.replace(/_/g, " ")}
              </span>
              <span
                className={`text-[10px] px-2 py-0.5 rounded-full font-semibold border ${
                  candidate.recommendation === "recommended"
                    ? "bg-[#2DD4BF]/12 text-[#8EECE1] border-[#2DD4BF]/35"
                    : "bg-[#26231F] text-[#D8D1C6] border-[#3A3630]"
                }`}
              >
                {candidate.recommendation === "recommended"
                  ? "Recommended"
                  : `Alternate #${candidate.rank}`}
              </span>
              <span className="text-[11px] font-mono tabular-nums text-[#A8A095]">
                Score {candidate.score.toFixed(2)}
              </span>
            </div>
            <p className="text-xs text-[#D8D1C6] mt-0.5">{candidate.verdict}</p>
          </div>
        </div>

        {onSelect && (
          <button
            type="button"
            disabled={isSelected}
            onClick={onSelect}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold shrink-0 transition ${
              isSelected
                ? "bg-[#F26430] text-[#12110F] font-bold cursor-default"
                : "bg-[#26231F] hover:bg-[#332F29] text-[#F4EFE6] border border-[#3A3630] cursor-pointer"
            }`}
          >
            {isSelected ? "Selected" : "Use this"}
          </button>
        )}
      </div>

      {preview?.status === "done" && preview.snippetFileId && (
        <MixTransitionPreviewPlayer
          label="Preview this transition"
          fileId={preview.snippetFileId}
        />
      )}
      {preview?.status === "loading" && (
        <p className="flex items-center gap-1.5 text-xs text-[#A8A095]">
          <Loader2 className="w-3.5 h-3.5 animate-spin text-[#F26430]" />
          Rendering transition preview snippet…
        </p>
      )}
      {(!preview || preview.status === "failed") && onRequestPreview && (
        <button
          type="button"
          onClick={onRequestPreview}
          className="px-3 py-1.5 rounded-lg bg-[#1D1B18] hover:bg-[#26231F] border border-[#3A3630] text-xs font-medium text-[#E6DFD3] inline-flex items-center gap-1.5 cursor-pointer transition"
        >
          <Headphones className="w-3.5 h-3.5 text-[#2DD4BF]" />
          {preview?.status === "failed" ? "Preview failed — retry" : "Preview this transition"}
        </button>
      )}

      <details className="group">
        <summary className="cursor-pointer list-none text-xs font-medium text-[#A8A095] hover:text-[#F4EFE6] inline-flex items-center gap-1">
          <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" />
          Transition details &amp; score breakdown
        </summary>
        <div className="mt-3 pt-3 border-t border-[#2E2B26] space-y-3">
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
            {(
              Object.entries(candidate.component_scores) as Array<[keyof ComponentScoreMap, number]>
            ).map(([key, raw]) => {
              const displayVal = INVERTED_SCORE_KEYS.has(key) ? 1 - raw : raw;
              const pct = Math.round(Math.max(0, Math.min(1, displayVal)) * 100);
              return (
                <div
                  key={key}
                  title={SCORE_EXPLANATIONS[key]}
                  className="rounded-lg bg-[#12110F] border border-[#2E2B26] px-2.5 py-2"
                >
                  <div className="text-[10px] text-[#A8A095] underline decoration-dotted cursor-help">
                    {SCORE_LABELS[key] ?? key}
                  </div>
                  <div className="text-xs font-semibold font-mono text-[#F4EFE6] tabular-nums mt-0.5">
                    {pct}%
                  </div>
                </div>
              );
            })}
          </div>

          <div className="flex flex-wrap gap-2 text-[11px] font-mono text-[#D8D1C6]">
            <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
              Mix handoff: {candidate.transition.new_song_starts_in_mix_timestamp}
            </span>
            <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
              Overlap: {candidate.transition.overlap_sec.toFixed(1)}s
            </span>
            <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
              Track B cue: {candidate.transition.track_b_source_cue_timestamp}
            </span>
            <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
              Track B gain: {candidate.transition.b_gain_db >= 0 ? "+" : ""}
              {candidate.transition.b_gain_db.toFixed(1)} dB
            </span>
          </div>

          <p className="text-xs text-[#D8D1C6] leading-relaxed">{explainCandidate(candidate)}</p>

          {candidate.notes.length > 0 && (
            <ul className="list-disc pl-4 space-y-0.5 text-[11px] text-[#A8A095]">
              {candidate.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </div>
      </details>
    </div>
  );
};
