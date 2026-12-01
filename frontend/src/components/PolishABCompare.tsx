// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Headphones } from "lucide-react";
import { api, projectFileUrl } from "../api";
import {
  canLoudnessMatch,
  effectiveVolume,
  formatGainDb,
  formatLufs,
  loudnessMatchGains,
  polishCacheKey,
  userVolumeFromElement,
  type CompareSide,
} from "../lib/audioCompare";
import type { ProjectDetail } from "../types";

export interface PolishABCompareProps {
  project: ProjectDetail;
}

const UNITY = { original: 1, polished: 1 };

/**
 * Original / Polished A/B player. Two preloaded <audio> elements share one playhead:
 * switching sides copies the position and play state, so you hear the same moment in each.
 * Optional loudness matching attenuates the louder side so "louder" is not mistaken for "better".
 */
export const PolishABCompare: React.FC<PolishABCompareProps> = ({ project }) => {
  const originalRef = useRef<HTMLAudioElement>(null);
  const polishedRef = useRef<HTMLAudioElement>(null);
  const [active, setActive] = useState<CompareSide>("polished");
  const [matchLoudness, setMatchLoudness] = useState(true);
  const userVolumeRef = useRef(1);

  const originalLufs = project.inputs.audio_original_lufs;
  const polishedLufs = project.inputs.audio_polished_lufs;
  const matchable = canLoudnessMatch(originalLufs, polishedLufs);
  const gains = useMemo(
    () => (matchLoudness && matchable ? loudnessMatchGains(originalLufs, polishedLufs) : UNITY),
    [matchLoudness, matchable, originalLufs, polishedLufs]
  );

  const elementFor = useCallback(
    (side: CompareSide) => (side === "original" ? originalRef.current : polishedRef.current),
    []
  );

  const applyVolumes = useCallback(() => {
    const orig = originalRef.current;
    const pol = polishedRef.current;
    if (orig) orig.volume = effectiveVolume(userVolumeRef.current, gains.original);
    if (pol) pol.volume = effectiveVolume(userVolumeRef.current, gains.polished);
  }, [gains]);

  useEffect(() => {
    applyVolumes();
  }, [applyVolumes]);

  const polishVersion = polishCacheKey(project.inputs);
  const mixPath = project.inputs.mix_path || "inputs/mix.wav";

  // A re-polish or revert changes the sources; stop the hidden side so it never plays unseen.
  useEffect(() => {
    const hidden = elementFor(active === "original" ? "polished" : "original");
    hidden?.pause();
  }, [active, elementFor, polishVersion]);

  const switchTo = useCallback(
    (target: CompareSide) => {
      if (target === active) return;
      const from = elementFor(active);
      const to = elementFor(target);
      if (!from || !to) {
        setActive(target);
        return;
      }
      const wasPlaying = !from.paused && !from.ended;
      const position = from.currentTime;
      from.pause();
      to.muted = from.muted;
      try {
        // Clamp in case the two files differ slightly in length.
        const limit = Number.isFinite(to.duration) ? to.duration : position;
        to.currentTime = Math.min(position, limit);
      } catch {
        // Not seekable yet (metadata still loading); it will start from the top.
      }
      setActive(target);
      if (wasPlaying) {
        void to.play().catch(() => {
          // Autoplay can be refused; the listener can press play on the visible player.
        });
      }
    },
    [active, elementFor]
  );

  // Track the listener's own volume changes on the visible player, net of the match gain.
  const handleVolumeChange = (side: CompareSide) => () => {
    if (side !== active) return;
    const el = elementFor(side);
    if (!el) return;
    const expected = effectiveVolume(userVolumeRef.current, gains[side]);
    if (Math.abs(el.volume - expected) < 0.001) return; // our own programmatic update
    userVolumeRef.current = userVolumeFromElement(el.volume, gains[side]);
    applyVolumes();
  };

  // "A" / "B" keys flip sides while focus is inside the comparer.
  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const key = e.key.toLowerCase();
    if (key === "a") {
      e.preventDefault();
      switchTo("original");
    } else if (key === "b") {
      e.preventDefault();
      switchTo("polished");
    }
  };

  const preset = project.inputs.audio_polish_preset;
  const gainNote = formatGainDb(gains[active]);
  const sides: Array<{ side: CompareSide; label: string; lufs: number | null | undefined }> = [
    { side: "original", label: "A · Original", lufs: originalLufs },
    { side: "polished", label: `B · Polished${preset ? ` (${preset})` : ""}`, lufs: polishedLufs },
  ];

  return (
    <div
      className="space-y-2 rounded-lg border border-[#2E2B26] bg-[#12110F] p-2.5"
      onKeyDown={handleKeyDown}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#D8D1C6]">
          <Headphones className="w-3.5 h-3.5 text-[#2DD4BF]" />
          Compare
        </div>
        <div role="group" aria-label="Choose version to hear" className="inline-flex rounded-lg border border-[#3A3630] overflow-hidden">
          {sides.map(({ side, label, lufs }) => {
            const selected = active === side;
            return (
              <button
                key={side}
                type="button"
                aria-pressed={selected}
                onClick={() => switchTo(side)}
                title={`${label} — ${formatLufs(lufs)}`}
                className={`px-2.5 py-1 text-[11px] font-medium cursor-pointer transition ${
                  selected
                    ? "bg-[#1FB6A6] text-[#141311]"
                    : "bg-[#1A1816] text-[#A8A095] hover:bg-[#26231F]"
                }`}
              >
                {label}
              </button>
            );
          })}
        </div>
      </div>

      <audio
        ref={originalRef}
        controls
        preload="auto"
        hidden={active !== "original"}
        aria-label="Original mix"
        src={api.polishOriginalUrl(project.id, polishVersion)}
        onVolumeChange={handleVolumeChange("original")}
        onLoadedMetadata={applyVolumes}
        className="w-full h-8"
      />
      <audio
        ref={polishedRef}
        controls
        preload="auto"
        hidden={active !== "polished"}
        aria-label="Polished mix"
        src={projectFileUrl(project.id, mixPath, polishVersion)}
        onVolumeChange={handleVolumeChange("polished")}
        onLoadedMetadata={applyVolumes}
        className="w-full h-8"
      />

      <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-[#7D766D]">
        <label
          className={`inline-flex items-center gap-1.5 ${matchable ? "cursor-pointer" : "opacity-60"}`}
          title={
            matchable
              ? "Turn down the louder version so you compare tone, not volume"
              : "Re-polish to measure loudness for matching"
          }
        >
          <input
            type="checkbox"
            checked={matchLoudness && matchable}
            disabled={!matchable}
            onChange={(e) => setMatchLoudness(e.target.checked)}
            className="accent-[#1FB6A6]"
          />
          Match loudness
          {matchable && matchLoudness && gainNote ? (
            <span className="font-mono text-[#A8A095]">({gainNote} on this side)</span>
          ) : null}
          {!matchable ? <span>(re-polish to enable)</span> : null}
        </label>
        <span>Press A / B to flip at the same moment</span>
      </div>
    </div>
  );
};
