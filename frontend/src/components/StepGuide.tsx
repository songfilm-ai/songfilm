// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import { ArrowRight, Compass } from "lucide-react";
import type { StepGuideInfo } from "../lib/stepGuide";
import { PreviewModeNotice } from "./PreviewModeNotice";

interface StepGuideProps {
  guide: StepGuideInfo;
  /** Project runs in Demo Mode: generated pictures and clips are placeholders. */
  previewMode: boolean;
  onOpenSettings?: () => void;
}

/** "Step 3 of 6 · Storyboard": what this screen is for, what to do now, and what comes next. */
export const StepGuide: React.FC<StepGuideProps> = ({ guide, previewMode, onOpenSettings }) => (
  <div className="max-w-5xl mx-auto mb-4 space-y-2.5">
    <section
      aria-label="What to do on this step"
      className="p-3.5 sm:p-4 rounded-xl bg-[#1D1B18] border border-[#2E2B26] flex flex-col sm:flex-row sm:items-center gap-3"
    >
      <div className="flex items-start gap-3 min-w-0 flex-1">
        <div className="w-8 h-8 rounded-lg bg-[#F26430]/15 border border-[#F26430]/40 text-[#FF8A60] flex items-center justify-center shrink-0">
          <Compass className="w-4 h-4" />
        </div>
        <div className="min-w-0 space-y-0.5">
          <div className="text-[11px] font-semibold uppercase tracking-wider text-[#A8A095]">
            Step {guide.number} of {guide.total}
            <span className="text-[#5C564D]"> · </span>
            <span className="text-[#F4EFE6]">{guide.title}</span>
          </div>
          <p className="text-xs text-[#D8D1C6] leading-relaxed">{guide.what}</p>
          <p className="text-xs text-[#F4EFE6] leading-relaxed">
            <span className="font-semibold text-[#FF8A60]">What to do: </span>
            {guide.todo}
          </p>
        </div>
      </div>
      {guide.next && (
        <div className="shrink-0 text-[11px] text-[#A8A095] inline-flex items-center gap-1.5 sm:pl-3 sm:border-l sm:border-[#2E2B26]">
          Next <ArrowRight className="w-3 h-3" />
          <span className="font-semibold text-[#E6DFD3]">{guide.next}</span>
        </div>
      )}
    </section>
    {previewMode && <PreviewModeNotice compact onOpenSettings={onOpenSettings} />}
  </div>
);
