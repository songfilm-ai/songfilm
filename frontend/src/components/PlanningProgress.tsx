// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import { Check, Loader2 } from "lucide-react";
import { api } from "../api";
import type { LiveProgressInfo } from "../types";

export interface PlanningProgressProps {
  /** Project whose live progress feed to poll; without one only the fallback label shows. */
  projectId?: string | null;
  active: boolean;
  /** Shown until the server reports a stage (and for non-planning work such as uploads). */
  fallbackLabel: string;
  /** Show the Audio → Shot list → Prompts steps (planning only). */
  showStages?: boolean;
  /** Small print under the title, e.g. how long this usually takes. */
  hint?: string;
}

const PLAN_STAGES = ["Audio analysis", "Shot list", "Prompts"] as const;

/**
 * In-place "working on it" panel for planning and other long requests. Rendered next to the
 * button that started the work, and scrolled into view when it appears, so the user always
 * sees that something is happening and which stage it has reached.
 */
export const PlanningProgress: React.FC<PlanningProgressProps> = ({
  projectId,
  active,
  fallbackLabel,
  showStages = false,
  hint,
}) => {
  const [progress, setProgress] = useState<LiveProgressInfo | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!active) {
      setProgress(null);
      setElapsed(0);
      return;
    }
    panelRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });

    let canceled = false;
    let pollTimer: number | null = null;
    const startedAt = Date.now();
    const poll = async () => {
      if (!projectId) return;
      try {
        const latest = await api.getProjectProgress(projectId);
        if (!canceled) setProgress(latest);
      } catch {
        // Transient polling failures are fine; the elapsed timer keeps ticking.
      } finally {
        if (!canceled) {
          pollTimer = window.setTimeout(() => void poll(), 1000);
        }
      }
    };
    pollTimer = window.setTimeout(() => void poll(), 300);
    const tick = window.setInterval(() => {
      if (!canceled) setElapsed(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => {
      canceled = true;
      if (pollTimer !== null) window.clearTimeout(pollTimer);
      window.clearInterval(tick);
    };
  }, [active, projectId]);

  if (!active) return null;

  const planning = progress?.active && progress.operation === "plan" ? progress : null;
  const title = planning?.label || fallbackLabel;
  const stageIndex = planning ? Math.min(planning.completed_items, PLAN_STAGES.length - 1) : -1;
  const minutes = Math.floor(elapsed / 60);
  const elapsedText = minutes > 0 ? `${minutes}m ${elapsed % 60}s` : `${elapsed}s`;

  return (
    <div
      ref={panelRef}
      role="status"
      aria-live="polite"
      className="rounded-xl border border-[#F26430]/45 bg-[#F26430]/[0.06] p-3.5 space-y-2.5"
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 min-w-0">
          <Loader2 className="w-4 h-4 animate-spin text-[#F26430] shrink-0" />
          <span className="text-xs font-semibold text-[#F4EFE6] truncate">{title}</span>
        </div>
        <span className="font-mono text-[11px] text-[#A8A095] shrink-0">{elapsedText}</span>
      </div>

      {showStages && (
        <ol className="grid grid-cols-3 gap-1.5" aria-label="Planning stages">
          {PLAN_STAGES.map((stage, idx) => {
            const done = stageIndex > idx;
            const current = stageIndex === idx || (stageIndex < 0 && idx === 0);
            return (
              <li key={stage} className="space-y-1">
                <div
                  className={`h-1.5 rounded-full overflow-hidden ${
                    done ? "bg-[#F26430]" : "bg-[#12110F] border border-[#2E2B26]"
                  }`}
                >
                  {current && <div className="h-full w-1/2 bg-[#F26430]/70 animate-pulse" />}
                </div>
                <div
                  className={`flex items-center gap-1 text-[10px] ${
                    done
                      ? "text-[#E6DFD3]"
                      : current
                        ? "text-[#F8A27A] font-semibold"
                        : "text-[#7D766D]"
                  }`}
                >
                  {done && <Check className="w-2.5 h-2.5" />}
                  {stage}
                </div>
              </li>
            );
          })}
        </ol>
      )}

      {hint && <p className="text-[10px] text-[#A8A095]">{hint}</p>}
    </div>
  );
};
