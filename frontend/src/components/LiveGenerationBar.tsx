// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import { Loader2, Square } from "lucide-react";
import { api } from "../api";
import { EtaTracker } from "../lib/etaEstimate";
import {
  describeStopRequest,
  formatDuration,
  stopRequestLanded,
  summarizeProgress,
  type StopTarget,
} from "../lib/progressSummary";
import type { LiveProgressInfo } from "../types";

interface LiveGenerationBarProps {
  projectId: string;
  active: boolean;
  fallbackLabel?: string;
  allowInterrupt?: boolean;
}

/**
 * Overall progress for a generation run, in plain language: "23 of 92 stills done", what it
 * is working on, and about how long is left. The bar only moves forward.
 */
export const LiveGenerationBar: React.FC<LiveGenerationBarProps> = ({
  projectId,
  active,
  fallbackLabel = "Generating...",
  allowInterrupt = true,
}) => {
  const [progress, setProgress] = useState<LiveProgressInfo | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [interrupting, setInterrupting] = useState(false);
  const [interruptNotice, setInterruptNotice] = useState<string | null>(null);
  // Set once ComfyUI has accepted a stop. It stays until the run ends: ComfyUI only stops
  // between steps, so a long step keeps the GPU busy for a while and the button must not look idle.
  const [stopRequestedAt, setStopRequestedAt] = useState<number | null>(null);
  const stopTargetRef = useRef<StopTarget | null>(null);
  const noticeTimerRef = useRef<number | null>(null);
  // Distinct shots seen this run: everything before the current one is finished. A floor
  // under the server's count, in case it lags.
  const seenShotsRef = useRef<string[]>([]);
  const maxPercentRef = useRef(0);
  const batchKeyRef = useRef<string | null>(null);
  // Time-left estimate from recent pace; see lib/etaEstimate.ts.
  const etaRef = useRef(new EtaTracker());

  useEffect(() => {
    seenShotsRef.current = [];
    maxPercentRef.current = 0;
    batchKeyRef.current = null;
    etaRef.current.reset();
    if (!active) {
      setProgress(null);
      setElapsed(0);
      setInterrupting(false);
      setInterruptNotice(null);
      setStopRequestedAt(null);
      stopTargetRef.current = null;
      return;
    }

    let canceled = false;
    const startedAt = Date.now();

    const poll = async () => {
      try {
        const latest = await api.getProjectProgress(projectId);
        if (canceled) return;
        const shot = latest.active ? latest.shot_id : null;
        if (shot && !seenShotsRef.current.includes(shot)) {
          seenShotsRef.current = [...seenShotsRef.current, shot];
        }
        // The stop ended that attempt but the run carried on (a retry of the same shot, or the
        // next shot): say so and let the person stop it again rather than sit on "Stopping".
        if (stopRequestLanded(stopTargetRef.current, latest.active ? latest : null)) {
          stopTargetRef.current = null;
          setStopRequestedAt(null);
          setInterruptNotice(
            "That attempt stopped, but the run carried on. Click Stop GPU again to stop it."
          );
        }
        if (latest.active) {
          const nextBatchKey = `${latest.operation ?? ""}:${latest.total_items ?? 0}`;
          if (batchKeyRef.current !== null && batchKeyRef.current !== nextBatchKey) {
            seenShotsRef.current = shot ? [shot] : [];
            maxPercentRef.current = 0;
            etaRef.current.reset();
          }
          batchKeyRef.current = nextBatchKey;
          const authoritativeCompleted =
            typeof latest.completed_items === "number"
              ? latest.completed_items
              : Math.max(0, seenShotsRef.current.length - 1);
          etaRef.current.observe({
            completed: authoritativeCompleted,
            total: latest.total_items ?? 0,
            now: Date.now() / 1000,
            runElapsed: latest.elapsed_seconds,
          });
        }
        setProgress(latest);
      } catch {
        // Ignore transient polling failures while the GPU is busy.
      } finally {
        if (!canceled) {
          pollTimer = window.setTimeout(() => void poll(), 1000);
        }
      }
    };

    let pollTimer: number | null = window.setTimeout(() => void poll(), 200);
    const tickInterval = window.setInterval(() => {
      if (!canceled) setElapsed(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    }, 1000);

    return () => {
      canceled = true;
      if (pollTimer !== null) window.clearTimeout(pollTimer);
      window.clearInterval(tickInterval);
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
        noticeTimerRef.current = null;
      }
    };
  }, [projectId, active]);

  if (!active) return null;

  // The server times the whole run, so this stays right if the page is reopened mid-run.
  const runElapsed = Math.max(
    elapsed,
    progress?.active && typeof progress.elapsed_seconds === "number"
      ? Math.floor(progress.elapsed_seconds)
      : 0
  );
  const clientFloor =
    typeof progress?.completed_items === "number"
      ? 0
      : Math.max(0, seenShotsRef.current.length - 1);
  // Estimate time left from a matching pair: the server's count with the server's run time,
  // or (if the server undercounts) what this page saw with how long this page has watched.
  const serverCountsRun =
    typeof progress?.completed_items === "number" ||
    (progress?.completed_items ?? 0) >= clientFloor;
  const summary = summarizeProgress(
    progress,
    clientFloor,
    serverCountsRun ? runElapsed : elapsed,
    fallbackLabel,
    progress?.active ? etaRef.current.estimate(Date.now() / 1000) : null
  );
  let pct = summary.percent;
  if (pct !== null) {
    pct = Math.max(pct, maxPercentRef.current);
    maxPercentRef.current = pct;
  }

  const handleInterrupt = async () => {
    if (interrupting || stopRequestedAt !== null) return;
    setInterrupting(true);
    setInterruptNotice(null);
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    let accepted = false;
    try {
      const res = await api.interruptComfy(projectId);
      if (res.interrupted) {
        accepted = true;
        stopTargetRef.current = progress?.active
          ? { shotId: progress.shot_id ?? null, attempt: progress.attempt ?? null }
          : null;
        setStopRequestedAt(Date.now());
      } else {
        setInterruptNotice(res.detail || "Nothing to stop right now.");
      }
    } catch {
      setInterruptNotice("Could not reach ComfyUI to stop it. Try again.");
    } finally {
      setInterrupting(false);
      if (!accepted) {
        noticeTimerRef.current = window.setTimeout(() => {
          setInterruptNotice(null);
          noticeTimerRef.current = null;
        }, 8000);
      }
    }
  };

  const stopping = interrupting || stopRequestedAt !== null;
  const stopLine =
    stopRequestedAt !== null
      ? describeStopRequest((Date.now() - stopRequestedAt) / 1000)
      : null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-2xl bg-[#1D1B18] border border-[#F26430]/45 p-4 space-y-2.5 shadow-lg"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-2 min-w-0">
          <Loader2 className="w-4 h-4 animate-spin text-[#F26430] shrink-0" />
          <span className="font-bold text-[#F4EFE6] truncate">{summary.title}</span>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {summary.countText && (
            <span className="font-semibold text-[#F4EFE6]">{summary.countText}</span>
          )}
          {allowInterrupt && (
            <button
              type="button"
              onClick={() => void handleInterrupt()}
              disabled={stopping}
              title={
                stopping
                  ? "Stop requested: waiting for ComfyUI to finish its current step"
                  : "Send an interrupt signal to ComfyUI to stop the active GPU job"
              }
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] font-semibold bg-[#2A2621] hover:bg-[#3A2420] text-[#F4EFE6] border border-[#3E3933] hover:border-[#E05A47]/60 disabled:opacity-50 transition"
            >
              {stopping ? (
                <Loader2 className="w-2.5 h-2.5 animate-spin text-[#F0A500]" />
              ) : (
                <Square className="w-2.5 h-2.5 fill-current text-[#E05A47]" />
              )}
              {stopping ? "Stopping…" : "Stop GPU"}
            </button>
          )}
        </div>
      </div>

      <div
        className="w-full h-2 rounded-full bg-[#12110F] border border-[#2E2B26] overflow-hidden"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct !== null ? Math.round(pct) : undefined}
      >
        {pct !== null && pct > 0 ? (
          <div
            className="h-full bg-[#F26430] transition-all duration-700"
            style={{ width: `${Math.max(3, pct)}%` }}
          />
        ) : (
          <div className="h-full w-1/3 bg-[#F26430]/80 rounded-full animate-pulse" />
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#A8A095]">
        <span className={stopLine ? "text-[#F0A500] font-medium" : undefined}>
          {stopLine ?? interruptNotice ?? summary.statusLine}
        </span>
        <span className="text-[#7D766D]">
          {summary.etaText ? `${summary.etaText} · ` : ""}
          {formatDuration(runElapsed)} so far
        </span>
      </div>
    </div>
  );
};
