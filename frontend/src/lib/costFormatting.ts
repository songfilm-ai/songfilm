// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure formatting helpers for rejection-aware cost comparison (Doc 1 Idea 4).
 * Kept free of `../types` imports so `tsconfig.test.json` compiles it standalone.
 */

export interface CostEstimateLike {
  pricing_configured: boolean;
  base_usd: number;
  expected_usd: number;
  p90_usd: number;
  remaining_base_usd: number;
  remaining_expected_usd: number;
  remaining_p90_usd: number;
  retry_overhead: number;
  p90_multiplier: number;
  settled_count: number;
  retry_overhead_source: "project" | "default";
  pending_stills: number;
  pending_videos: number;
  pending_video_seconds: number;
}

export function formatUsd(amount: number): string {
  if (!Number.isFinite(amount) || amount < 0) return "$0.00";
  if (amount > 0 && amount < 0.01) return `$${amount.toFixed(4)}`;
  return `$${amount.toFixed(2)}`;
}

export function formatRetryBasis(
  estimate: Pick<CostEstimateLike, "retry_overhead" | "settled_count" | "retry_overhead_source">
): string {
  const mult = `${estimate.retry_overhead.toFixed(2)}×`;
  if (estimate.retry_overhead_source === "project") {
    return `${mult} · ${estimate.settled_count} settled takes`;
  }
  return `${mult} · default (${estimate.settled_count}/20 settled)`;
}

export function formatPendingScope(
  estimate: Pick<CostEstimateLike, "pending_stills" | "pending_video_seconds">
): string {
  const stillsLabel = `${estimate.pending_stills} ${estimate.pending_stills === 1 ? "still" : "stills"}`;
  const videoSecs = Math.max(0, estimate.pending_video_seconds);
  return `${stillsLabel} · ${videoSecs.toFixed(0)}s video pending`;
}
