// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Turn the server's live progress into what a person wants to know while waiting:
 * how many are done, what it is working on, and roughly how long is left. No ComfyUI
 * internals (sampler steps, node ids, queue states).
 */

export interface ProgressSnapshot {
  active: boolean;
  operation?: string | null;
  label?: string | null;
  shot_id?: string | null;
  attempt?: number | null;
  completed_items: number;
  total_items: number;
  comfy_state?: string | null;
  percent?: number | null;
}

export interface ProgressSummary {
  title: string;
  /** e.g. "23 of 92 stills done"; null for single-item work. */
  countText: string | null;
  statusLine: string;
  /** Overall 0–100; null means "unknown yet" (show an indeterminate bar). */
  percent: number | null;
  /** e.g. "about 12 min left"; null until there is enough to estimate from. */
  etaText: string | null;
}

const NOUNS = new Map<string, [string, string]>([
  ["stills", ["still", "stills"]],
  ["review_still", ["still", "stills"]],
  ["repair_still", ["still", "stills"]],
  ["videos", ["clip", "clips"]],
  ["review_video", ["clip", "clips"]],
  ["references", ["sheet", "sheets"]],
  ["plates", ["image", "images"]],
]);

function noun(operation: string | null | undefined, count: number): string {
  const [one, many] = NOUNS.get(operation ?? "") ?? ["item", "items"];
  return count === 1 ? one : many;
}

function finiteOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(finiteOr(seconds, 0)));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

/**
 * Status line shown after "Stop GPU" is pressed. ComfyUI only honours a stop between steps, so a
 * long step (an upscale's decode, a video sample) can keep running for a minute or more; this
 * keeps the screen saying so instead of looking like the click did nothing.
 */
export function describeStopRequest(secondsSinceStop: number): string {
  const secs = Math.max(0, Math.floor(finiteOr(secondsSinceStop, 0)));
  const base = `Stop requested ${secs < 5 ? "just now" : `${formatDuration(secs)} ago`}. ComfyUI finishes its current step before it stops`;
  if (secs < 20) return `${base}, which can take a minute or more.`;
  if (secs < 120) return `${base}. Still waiting for it to finish…`;
  return `${base}. This step is taking a while; it will stop as soon as it ends. No need to click again.`;
}

/** Which shot attempt a stop was aimed at, so the UI can tell when that attempt is over. */
export interface StopTarget {
  shotId: string | null;
  attempt: number | null;
}

/**
 * True once the attempt a stop was aimed at is no longer the one running.
 *
 * A ComfyUI interrupt only aborts the current attempt; mvdirector then retries the same shot or
 * moves on to the next one. Either way the stop has landed and the run is still going, so the
 * "Stopping" state must end and the person must be able to stop it again.
 */
export function stopRequestLanded(
  target: StopTarget | null,
  current: { shot_id?: string | null; attempt?: number | null } | null
): boolean {
  if (!target || !current) return false;
  const shot = current.shot_id ?? null;
  if (target.shotId && shot && shot !== target.shotId) return true;
  const attempt =
    typeof current.attempt === "number" && Number.isFinite(current.attempt) ? current.attempt : null;
  return target.attempt !== null && attempt !== null && attempt !== target.attempt;
}

function formatEta(seconds: number): string | null {
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  if (seconds < 60) return "less than a minute left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} min left`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return `about ${h} h ${m} min left`;
}

/**
 * @param progress latest server snapshot (or null before the first poll)
 * @param completedFloor a client-side lower bound on finished items (e.g. distinct shots seen
 *   minus the current one), used if the server undercounts
 * @param elapsedSeconds time since the user started this work
 * @param fallbackLabel title to show before the server reports anything
 */
export function summarizeProgress(
  progress: ProgressSnapshot | null,
  completedFloor: number,
  elapsedSeconds: number,
  fallbackLabel: string,
  /**
   * A better estimate from ``EtaTracker``: ``{ text }`` to show it, ``null`` while it has too little
   * to go on (shows "estimating time left…"). Leave it out to use the plain elapsed/finished average.
   */
  eta?: { text: string } | null
): ProgressSummary {
  const tracked = Boolean(progress?.active);
  const total = tracked ? Math.max(1, finiteOr(progress?.total_items, 1)) : 1;
  const completed = tracked
    ? Math.min(total, Math.max(0, finiteOr(progress?.completed_items, 0), finiteOr(completedFloor, 0)))
    : 0;
  const op = progress?.operation;
  const title = (tracked && progress?.label) || fallbackLabel;

  const multi = total > 1;
  const countText = multi ? `${completed} of ${total} ${noun(op, total)} done` : null;

  // Overall position only: finished items, plus at most most of the current one.
  const rawPercent =
    typeof progress?.percent === "number" && Number.isFinite(progress.percent)
      ? progress.percent
      : null;
  let percent: number | null = null;
  if (multi) {
    const current = rawPercent !== null ? rawPercent / 100 : 0;
    const partial = completed < total ? Math.min(0.9, Math.max(0, current)) : 0;
    percent = Math.min(100, ((completed + partial) / total) * 100);
  } else if (tracked && rawPercent !== null && rawPercent > 0) {
    percent = Math.min(100, rawPercent);
  }

  let statusLine: string;
  if (tracked && progress?.comfy_state === "restarting") {
    statusLine = progress.shot_id
      ? `Restarting shot ${progress.shot_id} from a new still after video failure`
      : "Restarting from a new still after video failure";
  } else if (
    tracked &&
    completed === 0 &&
    progress?.comfy_state === "queued" &&
    !progress?.shot_id
  ) {
    statusLine = "Waiting for the GPU to start…";
  } else if (tracked && progress?.shot_id) {
    // A later take can be an automatic quality-check retry or a redo the user asked for, so
    // name the take without guessing why.
    const retry =
      typeof progress.attempt === "number" &&
      Number.isFinite(progress.attempt) &&
      progress.attempt > 1
        ? ` (take ${progress.attempt})`
        : "";
    statusLine = `Working on shot ${progress.shot_id}${retry}`;
  } else if (multi) {
    statusLine = `Working on ${noun(op, 1)} ${Math.min(completed + 1, total)}`;
  } else {
    statusLine = "Working…";
  }

  // Time left from the average time per finished item (it includes retries, so it adapts as
  // the run goes). Before the first one finishes there is nothing to go on yet.
  let etaText: string | null = null;
  if (eta !== undefined) {
    if (eta) etaText = eta.text;
    else if (multi && tracked && completed < total) etaText = "estimating time left…";
  } else if (
    multi &&
    completed >= 1 &&
    completed < total &&
    Number.isFinite(elapsedSeconds) &&
    elapsedSeconds >= 0
  ) {
    const perItem = elapsedSeconds / completed;
    etaText = formatEta(perItem * (total - completed));
  } else if (multi && completed === 0 && tracked) {
    etaText = "estimating time left…";
  }

  return { title, countText, statusLine, percent, etaText };
}
