// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import { CheckCircle2, Loader2, RotateCcw, Sparkles } from "lucide-react";
import { api } from "../api";
import type { AudioPolishPreset, AudioPolishResult, ProjectDetail } from "../types";
import { PolishABCompare } from "./PolishABCompare";

export interface AudioPolishPanelProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail) => void;
  onError?: (message: string) => void;
  compact?: boolean;
}

const PRESETS: Array<{ value: AudioPolishPreset; label: string; desc: string }> = [
  {
    value: "streaming",
    label: "Streaming Master (-14 LUFS)",
    desc: "Clean EBU R128 loudness normalization & -1.0 dBTP ceiling for YouTube / Spotify",
  },
  {
    value: "punchy",
    label: "Punchy Pop / EDM (-11 LUFS)",
    desc: "Gentle sub & air lift, subtle bus compression, louder club/pop master",
  },
  {
    value: "warm",
    label: "Warm & Clear (-14 LUFS)",
    desc: "Subtle low-mid warmth and vocal clarity with smooth high-end",
  },
];

export const AudioPolishPanel: React.FC<AudioPolishPanelProps> = ({
  project,
  onUpdated,
  onError,
  compact = false,
}) => {
  const [preset, setPreset] = useState<AudioPolishPreset>(
    project.inputs.audio_polish_preset ?? "streaming"
  );
  const [polishing, setPolishing] = useState(false);
  const [reverting, setReverting] = useState(false);
  const [lastResult, setLastResult] = useState<AudioPolishResult | null>(null);
  const activeProjectIdRef = useRef(project.id);
  activeProjectIdRef.current = project.id;

  useEffect(() => {
    setPreset(project.inputs.audio_polish_preset ?? "streaming");
    setLastResult(null);
    setPolishing(false);
    setReverting(false);
    // Only reset local before/after readout when switching to a different project.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id]);

  if (!project.inputs.has_mix) return null;

  const isPolished = Boolean(project.inputs.audio_polished);
  const activePresetInfo = PRESETS.find((p) => p.value === preset) ?? PRESETS[0];

  const handlePolish = async () => {
    const targetId = project.id;
    setPolishing(true);
    try {
      const res = await api.polishAudio(targetId, preset);
      if (activeProjectIdRef.current !== targetId) return;
      setLastResult(res);
      onUpdated(res.project);
    } catch (err) {
      if (activeProjectIdRef.current !== targetId) return;
      onError?.(err instanceof Error ? err.message : "Failed to polish audio track");
    } finally {
      if (activeProjectIdRef.current === targetId) {
        setPolishing(false);
      }
    }
  };

  const handleRevert = async () => {
    const targetId = project.id;
    setReverting(true);
    try {
      const updated = await api.revertPolishAudio(targetId);
      if (activeProjectIdRef.current !== targetId) return;
      setLastResult(null);
      onUpdated(updated);
    } catch (err) {
      if (activeProjectIdRef.current !== targetId) return;
      onError?.(err instanceof Error ? err.message : "Failed to revert audio polish");
    } finally {
      if (activeProjectIdRef.current === targetId) {
        setReverting(false);
      }
    }
  };

  return (
    <div
      className={`rounded-xl border border-[#2E2B26] bg-[#161412] ${
        compact ? "p-3 space-y-2" : "p-3.5 space-y-2.5"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-[#F4EFE6]">
          <Sparkles className="w-3.5 h-3.5 text-[#2DD4BF]" />
          <span>Polish Track (Broadcast Master)</span>
          {isPolished && (
            <span className="px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[10px] font-medium text-[#6CE5D7] inline-flex items-center gap-1">
              <CheckCircle2 className="w-2.5 h-2.5" />
              Polished
              {project.inputs.audio_polish_preset ? ` (${project.inputs.audio_polish_preset})` : ""}
            </span>
          )}
        </div>
        {isPolished && (
          <button
            type="button"
            disabled={polishing || reverting}
            onClick={() => void handleRevert()}
            className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[11px] font-medium text-[#D8D1C6] inline-flex items-center gap-1 cursor-pointer transition disabled:opacity-50"
          >
            {reverting ? (
              <Loader2 className="w-3 h-3 animate-spin" />
            ) : (
              <RotateCcw className="w-3 h-3" />
            )}
            Revert to Original
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="Audio polish preset"
          value={preset}
          disabled={polishing || reverting}
          onChange={(e) => setPreset(e.target.value as AudioPolishPreset)}
          className="flex-1 min-w-[200px] px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#3A3630] text-xs text-[#F4EFE6] focus:outline-none focus:border-[#1FB6A6]"
        >
          {PRESETS.map((p) => (
            <option key={p.value} value={p.value}>
              {p.label}
            </option>
          ))}
        </select>
        <button
          type="button"
          disabled={polishing || reverting}
          onClick={() => void handlePolish()}
          className="px-3.5 py-1.5 rounded-lg bg-[#1FB6A6] hover:bg-[#2DD4BF] text-[#141311] text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer transition disabled:opacity-50"
        >
          {polishing ? (
            <>
              <Loader2 className="w-3.5 h-3.5 animate-spin" /> Polishing...
            </>
          ) : (
            <>
              <Sparkles className="w-3.5 h-3.5" /> {isPolished ? "Re-Polish" : "Polish Track"}
            </>
          )}
        </button>
      </div>

      <p className="text-[11px] text-[#9B9388] leading-snug">
        {activePresetInfo.desc}. Non-destructive — your original upload is kept so you can revert
        anytime.
      </p>

      {isPolished && <PolishABCompare project={project} />}

      {lastResult && (lastResult.before || lastResult.after) && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1 text-[11px] font-mono">
          {lastResult.before && (
            <div className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#A8A095]">
              <span className="text-[10px] uppercase tracking-wider text-[#7D766D] block">
                Before
              </span>
              {lastResult.before.integrated_lufs.toFixed(1)} LUFS ·{" "}
              {lastResult.before.true_peak_dbtp.toFixed(2)} dBTP
            </div>
          )}
          {lastResult.after && (
            <div className="px-2.5 py-1.5 rounded-lg bg-[#1FB6A6]/10 border border-[#1FB6A6]/35 text-[#CCFBF1]">
              <span className="text-[10px] uppercase tracking-wider text-[#2DD4BF] block">
                After ({lastResult.preset_label})
              </span>
              {lastResult.after.integrated_lufs.toFixed(1)} LUFS ·{" "}
              {lastResult.after.true_peak_dbtp.toFixed(2)} dBTP
            </div>
          )}
        </div>
      )}
    </div>
  );
};
