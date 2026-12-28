// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { describeTurnaroundQcBadge, type TurnaroundQcLike } from "../lib/turnaroundQc";

interface TurnaroundQcBadgeProps {
  qc: TurnaroundQcLike;
  testId?: string;
}

export const TurnaroundQcBadge: React.FC<TurnaroundQcBadgeProps> = ({ qc, testId }) => {
  const badge = describeTurnaroundQcBadge(qc);
  const isPass = badge.tone === "pass";
  return (
    <span
      data-testid={testId}
      title={badge.tooltip}
      className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold inline-flex items-center gap-1 ${
        isPass
          ? "bg-[#1FB6A6]/15 border-[#1FB6A6]/40 text-[#6CE5D7]"
          : "bg-[#F0A500]/15 border-[#F0A500]/40 text-[#F8C85C]"
      }`}
    >
      {isPass ? (
        <CheckCircle2 className="w-3 h-3 shrink-0" />
      ) : (
        <AlertTriangle className="w-3 h-3 shrink-0" />
      )}
      <span>{badge.label}</span>
    </span>
  );
};
