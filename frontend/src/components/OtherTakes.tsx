// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useState } from "react";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Layers } from "lucide-react";
import { api, projectFileUrl } from "../api";
import { clipFromOtherFrame, otherTakes, takeVerdict } from "../lib/takes";
import type { ProjectDetail, Shot } from "../types";

interface OtherTakesProps {
  project: ProjectDetail;
  shot: Shot;
  phase: "stills" | "videos";
  /** True while something is generating; choosing waits for the run, so it is disabled. */
  disabled: boolean;
  onUpdated: (project: ProjectDetail) => void;
  onError: (message: string | null) => void;
}

/**
 * Collapsed list of a shot's other takes (QC rejections and replaced renders) with the reason
 * each was turned down and a button to use it instead. Choosing costs no rendering.
 */
export const OtherTakes: React.FC<OtherTakesProps> = ({
  project,
  shot,
  phase,
  disabled,
  onUpdated,
  onError,
}) => {
  const [open, setOpen] = useState(false);
  const [choosing, setChoosing] = useState<number | null>(null);
  const kind = phase === "stills" ? "still" : "video";
  const state = phase === "stills" ? shot.still : shot.video;
  const takes = otherTakes(state);
  if (takes.length === 0) return null;

  const rejectedCount = takes.filter((t) => !takeVerdict(t).passed).length;
  const hasClip = shot.video.attempts.length > 0 || shot.video.status !== "pending";
  const chosenAt = project.still_chosen_at?.[shot.id];

  const choose = async (attempt: number) => {
    onError(null);
    setChoosing(attempt);
    try {
      onUpdated(await api.chooseTake(project.id, shot.id, { kind, attempt }));
    } catch (err) {
      onError(err instanceof Error ? err.message : `Could not use take #${attempt}`);
    } finally {
      setChoosing(null);
    }
  };

  return (
    <div className="border-t border-[#2E2B26] bg-[#141311]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full px-4 py-2.5 flex items-center gap-2 text-xs text-[#A8A095] hover:text-[#F4EFE6] cursor-pointer"
      >
        {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
        <Layers className="w-3.5 h-3.5" />
        <span className="font-semibold">
          Other takes ({takes.length})
        </span>
        {rejectedCount > 0 && (
          <span className="text-[#7D766D]">
            · {rejectedCount} rejected by QC
          </span>
        )}
      </button>

      {open && (
        <div className="px-4 pb-4 space-y-2">
          <p className="text-[11px] text-[#7D766D]">
            Earlier renders of {shot.id}, kept with the reason QC turned them down. Using one
            costs no rendering; you still approve it as usual.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3">
            {takes.map((take) => {
              const verdict = takeVerdict(take);
              const otherFrame =
                kind === "video" && clipFromOtherFrame(take, shot.still, chosenAt);
              const src = projectFileUrl(project.id, take.path as string, `${take.number}`);
              return (
                <div
                  key={take.number}
                  className="rounded-xl border border-[#2E2B26] bg-[#1D1B18] overflow-hidden flex flex-col"
                >
                  <div className="aspect-video bg-black">
                    {kind === "video" ? (
                      <video src={src} controls playsInline preload="metadata" className="w-full h-full object-contain" />
                    ) : (
                      <img
                        src={src}
                        alt={`${shot.id} take ${take.number}`}
                        loading="lazy"
                        className="w-full h-full object-contain"
                      />
                    )}
                  </div>
                  <div className="p-2.5 space-y-1.5 text-[11px] flex-1 flex flex-col">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-[#F4EFE6]">Take #{take.number}</span>
                      {verdict.passed ? (
                        <span className="inline-flex items-center gap-1 text-[#6CE5D7]">
                          <CheckCircle2 className="w-3 h-3" /> Passed QC
                        </span>
                      ) : (
                        <span className="text-[#F8C85C]">Rejected by QC</span>
                      )}
                    </div>
                    {verdict.passed && (
                      <p className="text-[#7D766D]">Passed, but another take is in use.</p>
                    )}
                    {verdict.reasons.length > 0 && (
                      <ul className="space-y-0.5 text-[#D8D1C6]">
                        {verdict.reasons.map((r) => (
                          <li key={`${r.label}:${r.detail}`}>
                            <span className="font-semibold">{r.label}:</span>{" "}
                            <span className="text-[#A8A095]">{r.detail}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {otherFrame && (
                      <p className="flex items-start gap-1 text-[#F8C85C]">
                        <AlertTriangle className="w-3 h-3 mt-0.5 shrink-0" />
                        Made from a different storyboard frame than the current one.
                      </p>
                    )}
                    <div className="mt-auto pt-1.5">
                      <button
                        type="button"
                        disabled={disabled || choosing !== null}
                        onClick={() => void choose(take.number)}
                        className="w-full px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-[11px] font-semibold cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
                      >
                        {choosing === take.number ? "Switching…" : "Use this take instead"}
                      </button>
                      {kind === "still" && hasClip && (
                        <p className="mt-1 text-[10px] text-[#7D766D]">
                          This shot's clip was made from the current frame and will need
                          re-rendering.
                        </p>
                      )}
                      {disabled && (
                        <p className="mt-1 text-[10px] text-[#7D766D]">
                          Available when the current render finishes.
                        </p>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
