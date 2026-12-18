// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Time-left estimate for a run made of many similar items (shots, stills, upscales).
 *
 * "Total elapsed / items finished x items left" is easy to fool: elapsed time already includes
 * part of the item still running, one-off start-up costs (model loads, cold starts) get repeated
 * for every remaining item, and a few slow items at the start weigh on the average for the whole
 * run. This estimator instead:
 *
 * - times each item from when the previous one finished (so it also works with parallel workers),
 * - leaves out the first item of a run, which carries the start-up cost,
 * - uses the median of the most recent items, so it follows the current pace,
 * - counts the item in progress by how long it has already been running,
 * - gives a range from the spread of recent items instead of a falsely exact number, and
 * - says nothing until it has something real to go on.
 */

/** How many of the most recent item timings the estimate is based on. */
const WINDOW = 8;
/** Gaps shorter than this are skipped or reused items, not real work. */
const MIN_ITEM_SECONDS = 0.5;

export interface EtaEstimate {
  /** Best guess, in seconds. */
  seconds: number;
  low: number;
  high: number;
  /** Plain-language text such as "about 20 to 30 min left". */
  text: string;
}

interface Sample {
  seconds: number;
  /** The first item of a run: includes one-off start-up cost, so it is not used for the pace. */
  warmup: boolean;
}

interface Pace {
  est: number;
  lo: number;
  hi: number;
}

function finite(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function quantile(sorted: number[], q: number): number {
  const pos = (sorted.length - 1) * q;
  const base = Math.floor(pos);
  const next = Math.min(sorted.length - 1, base + 1);
  return sorted[base] + (sorted[next] - sorted[base]) * (pos - base);
}

function sortedCopy(values: number[]): number[] {
  return [...values].sort((a, b) => a - b);
}

function roundMinutes(minutes: number): number {
  if (minutes < 10) return Math.max(1, Math.round(minutes));
  if (minutes < 60) return Math.round(minutes / 5) * 5;
  return Math.round(minutes / 10) * 10;
}

function formatMinutes(minutes: number): string {
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

/** "about 25 min left", "about 20 to 30 min left", "about 1 h 10 min to 1 h 40 min left". */
export function formatEtaRange(lowSeconds: number, highSeconds: number): string | null {
  if (!Number.isFinite(lowSeconds) || !Number.isFinite(highSeconds) || highSeconds < 0) return null;
  const low = Math.max(0, Math.min(lowSeconds, highSeconds));
  if (highSeconds < 60) return "less than a minute left";
  const a = roundMinutes(low / 60);
  const b = roundMinutes(highSeconds / 60);
  if (a === b || (b - a) / b < 0.2) {
    return `about ${formatMinutes(roundMinutes((low + highSeconds) / 2 / 60))} left`;
  }
  if (b < 60) return `about ${a} to ${b} min left`;
  return `about ${formatMinutes(a)} to ${formatMinutes(b)} left`;
}

export class EtaTracker {
  private samples: Sample[] = [];
  private lastCompleted: number | null = null;
  /** When the item now running most likely started (the previous one finished). */
  private lastCompletionAt: number | null = null;
  private startedFromZero = false;
  private total = 0;
  private completed = 0;
  private runElapsed: number | null = null;

  reset(): void {
    this.samples = [];
    this.lastCompleted = null;
    this.lastCompletionAt = null;
    this.startedFromZero = false;
    this.total = 0;
    this.completed = 0;
    this.runElapsed = null;
  }

  /**
   * Feed one progress reading. ``now`` and ``runElapsed`` are in seconds; ``runElapsed`` is how
   * long the server says the run has been going (it stays right if the page is reopened).
   */
  observe(input: {
    completed: number;
    total: number;
    now: number;
    runElapsed?: number | null;
  }): void {
    const completed = Math.max(0, Math.floor(finite(input.completed) ?? 0));
    const total = Math.max(0, Math.floor(finite(input.total) ?? 0));
    const elapsed = finite(input.runElapsed);

    if (this.lastCompleted === null || completed < this.lastCompleted) {
      // First reading, or the count went backwards: a new run.
      this.reset();
      this.startedFromZero = completed === 0;
      // Opened mid-run, the start of the running item is unknown, so wait for the next finish.
      this.lastCompletionAt = completed === 0 ? input.now - (elapsed ?? 0) : null;
    } else if (completed > this.lastCompleted) {
      const jump = completed - this.lastCompleted;
      // Several finishing between two readings (skipped or reused items) tells nothing about pace.
      if (jump === 1 && this.lastCompletionAt !== null) {
        const seconds = input.now - this.lastCompletionAt;
        if (seconds >= MIN_ITEM_SECONDS) {
          this.samples.push({
            seconds,
            warmup: this.startedFromZero && this.lastCompleted === 0,
          });
        }
      }
      this.lastCompletionAt = input.now;
    }
    this.lastCompleted = completed;
    this.completed = completed;
    this.total = total;
    this.runElapsed = elapsed;
  }

  private pace(): Pace | null {
    const steady = this.samples
      .filter((s) => !s.warmup)
      .slice(-WINDOW)
      .map((s) => s.seconds);
    if (steady.length >= 1) {
      const sorted = sortedCopy(steady);
      const est = quantile(sorted, 0.5);
      let lo = steady.length >= 4 ? quantile(sorted, 0.25) : est * 0.7;
      let hi = steady.length >= 4 ? quantile(sorted, 0.75) : est * 1.4;
      lo = Math.min(lo, est * 0.9);
      hi = Math.max(hi, est * 1.1);
      return { est, lo, hi };
    }
    // Opened mid-run with no timings yet: a rough average, deliberately wide.
    if (this.samples.length === 0 && this.completed >= 2 && this.runElapsed !== null) {
      const est = this.runElapsed / (this.completed + 0.5);
      return { est, lo: est * 0.5, hi: est * 1.5 };
    }
    return null;
  }

  /** The estimate at time ``now`` (seconds), or ``null`` while there is not enough to go on. */
  estimate(now: number): EtaEstimate | null {
    const remaining = this.total - this.completed;
    if (this.total < 2 || remaining <= 0) return null;
    const pace = this.pace();
    if (pace === null) return null;
    const running = this.lastCompletionAt === null ? null : Math.max(0, now - this.lastCompletionAt);
    // When the final item is retrying or escalating well past normal pace, drop the stale
    // "less than a minute left" estimate instead of repeating it indefinitely.
    if (remaining === 1 && running !== null && running > Math.max(pace.hi * 1.5, 60)) {
      return null;
    }
    const left = (per: number): number => {
      // The item in progress: what is typical minus how long it has already run, never nothing.
      const current = running === null ? per * 0.5 : Math.max(per * 0.2, per - running);
      return current + Math.max(0, remaining - 1) * per;
    };
    const seconds = left(pace.est);
    const low = left(pace.lo);
    const high = left(pace.hi);
    const text = formatEtaRange(low, high);
    return text === null ? null : { seconds, low, high, text };
  }
}
