// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import { CheckCircle2, XCircle, MinusCircle, ChevronDown, ChevronUp, Terminal, AlertTriangle } from "lucide-react";
import type { QCReport, RunEventItem } from "../types";

interface QCBadgesProps {
  qc?: QCReport | null;
}

export const RunEventsDrawer: React.FC<{ events: RunEventItem[] }> = ({ events }) => {
  const errorCount = events ? events.filter((ev) => Boolean(ev.error)).length : 0;
  const [open, setOpen] = useState(errorCount > 0);

  useEffect(() => {
    if (errorCount > 0) {
      setOpen(true);
    }
  }, [errorCount]);

  if (!events || events.length === 0) return null;

  return (
    <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className="w-full px-5 py-3 flex items-center justify-between text-left hover:bg-[#26231F] transition cursor-pointer"
      >
        <span className="flex items-center gap-2 text-xs font-semibold text-[#E6DFD3]">
          <Terminal className="w-3.5 h-3.5 text-[#60A5FA]" />
          Latest mvdirector Generation &amp; QC Events ({events.length})
          {errorCount > 0 && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-[#E5534B]/15 border border-[#E5534B]/35 text-[#F6A6A1]">
              <AlertTriangle className="w-2.5 h-2.5" />
              {errorCount} {errorCount === 1 ? "error" : "errors"}
            </span>
          )}
        </span>
        {open ? (
          <ChevronUp className="w-4 h-4 text-[#A8A095]" />
        ) : (
          <ChevronDown className="w-4 h-4 text-[#A8A095]" />
        )}
      </button>
      {open && (
        <div className="px-5 py-3 border-t border-[#2E2B26] bg-[#12110F] max-h-60 overflow-y-auto space-y-2 font-mono text-[11px]">
          {events.map((ev, idx) => (
            <div key={`${ev.shot_id}_${ev.attempt}_${idx}`} className="space-y-0.5">
              <div className="flex items-center gap-2 text-[#E6DFD3]">
                <span className="text-[#60A5FA] shrink-0">[{ev.shot_id || ev.asset}]</span>
                <span className="text-[#A8A095] shrink-0">{ev.kind}</span>
                <span className="truncate">{ev.message || ev.strategy}</span>
                {ev.score !== null && ev.score !== undefined && (
                  <span
                    className={`ml-auto shrink-0 ${
                      ev.passed ? "text-[#2DD4BF]" : "text-[#F0A500]"
                    }`}
                  >
                    QC {(ev.score * 100).toFixed(0)}%
                  </span>
                )}
              </div>
              {ev.error && (
                <div className="pl-3 text-[#F6A6A1] whitespace-pre-wrap break-words">
                  {ev.error}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

export const QCBadges: React.FC<QCBadgesProps> = ({ qc }) => {
  if (!qc) {
    return <span className="text-[11px] text-[#7D766D]">No QC report yet</span>;
  }

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-xs">
        <span className="text-[#A8A095] font-medium">Automatic quality check</span>
        <span
          className={`px-2 py-0.5 rounded-full font-semibold text-[11px] ${
            qc.passed
              ? "bg-[#1FB6A6]/15 text-[#6CE5D7] border border-[#1FB6A6]/35"
              : "bg-[#F0A500]/15 text-[#F8C85C] border border-[#F0A500]/35"
          }`}
        >
          {(qc.score * 100).toFixed(0)}% · {qc.passed ? "PASSED" : "NEEDS REVIEW"}
        </span>
      </div>

      <div className="flex flex-wrap gap-1">
        {qc.checks.map((c) => {
          const isPass = c.status === "passed";
          const isFail = c.status === "failed";
          return (
            <span
              key={c.name}
              title={c.detail || `${c.name}: ${c.status}`}
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-medium border ${
                isPass
                  ? "bg-[#1FB6A6]/12 border-[#1FB6A6]/35 text-[#6CE5D7]"
                  : isFail
                    ? "bg-[#F0A500]/12 border-[#F0A500]/35 text-[#F8C85C]"
                    : "bg-[#1D1B18] border-[#2E2B26] text-[#A8A095]"
              }`}
            >
              {isPass ? (
                <CheckCircle2 className="w-2.5 h-2.5 text-[#2DD4BF]" />
              ) : isFail ? (
                <XCircle className="w-2.5 h-2.5 text-[#F0A500]" />
              ) : (
                <MinusCircle className="w-2.5 h-2.5 text-[#7D766D]" />
              )}
              {c.name}
              {c.score !== null && c.score !== undefined && ` (${c.score.toFixed(2)})`}
            </span>
          );
        })}
      </div>
    </div>
  );
};
