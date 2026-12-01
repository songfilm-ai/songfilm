// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import { DollarSign } from "lucide-react";
import { api } from "../api";
import { formatPendingScope, formatRetryBasis, formatUsd } from "../lib/costFormatting";
import type { CostEstimate } from "../types";

export interface CostComparisonCardProps {
  projectId: string;
  dependencyKey: string;
  compact?: boolean;
}

export const CostComparisonCard: React.FC<CostComparisonCardProps> = ({
  projectId,
  dependencyKey,
  compact = false,
}) => {
  const [estimate, setEstimate] = useState<CostEstimate | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const res = await api.fetchCostEstimate(projectId);
        if (!cancelled) setEstimate(res);
      } catch {
        // Hide card silently if estimate cannot be loaded.
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [projectId, dependencyKey]);

  if (!estimate || !estimate.pricing_configured || estimate.shot_count === 0) {
    return null;
  }

  return (
    <div
      className={`bg-[#1D1B18] border border-[#2E2B26] rounded-2xl flex flex-wrap items-center justify-between gap-3 text-xs ${
        compact ? "px-4 py-2.5" : "p-4"
      }`}
    >
      <div className="flex flex-wrap items-center gap-3">
        <span className="inline-flex items-center gap-1.5 font-semibold text-[#F4EFE6]">
          <DollarSign className="w-3.5 h-3.5 text-[#2DD4BF]" />
          Cost Estimate
        </span>
        <span className="text-[#A8A095]">
          First-pass:{" "}
          <span className="font-mono font-semibold text-[#E6DFD3]">
            {formatUsd(estimate.base_usd)}
          </span>
        </span>
        <span className="text-[#A8A095]">
          Expected:{" "}
          <span className="font-mono font-bold text-[#2DD4BF]">
            {formatUsd(estimate.expected_usd)}
          </span>
        </span>
        <span className="text-[#A8A095]">
          p90 range:{" "}
          <span className="font-mono text-[#F8C85C]">
            up to {formatUsd(estimate.p90_usd)} ({estimate.p90_multiplier.toFixed(2)}×)
          </span>
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-[#A8A095]">
        <span className="px-2 py-0.5 rounded-md bg-[#12110F] border border-[#2E2B26] font-mono">
          {formatRetryBasis(estimate)}
        </span>
        {(estimate.total_rejections ?? 0) > 0 && (
          <span className="px-2 py-0.5 rounded-md bg-[#E05A47]/15 border border-[#E05A47]/40 text-[#FCA5A5] font-mono">
            {estimate.total_rejections} rejection{estimate.total_rejections === 1 ? "" : "s"}
          </span>
        )}
        <span className="text-[#7D766D]">{formatPendingScope(estimate)}</span>
      </div>
    </div>
  );
};
