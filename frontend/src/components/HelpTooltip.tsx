// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useState } from "react";
import { HelpCircle } from "lucide-react";

export interface HelpTooltipProps {
  title: string;
  what: string;
  tip?: string;
}

const POPOVER_WIDTH = 272;
const POPOVER_HEIGHT = 140;

export const PHRASE_SLICING_HELP: HelpTooltipProps = {
  title: "Phrase-Aware Cut Slicing",
  what: "Places camera cuts at natural pauses between lyric lines so shots don't cut away mid-word or mid-sentence.",
  tip: "Recommended: leave ON for songs with vocals.",
};

export const VOCAL_ONSET_HELP: HelpTooltipProps = {
  title: "Align Lip-Sync Cuts to Vocal Onset",
  what: "Times singing shots to start right as the singer begins a line, avoiding awkward silence before they open their mouth.",
  tip: "Recommended: leave ON for lip-sync music videos.",
};

export const FAST_DRAFT_CLIPS_HELP: HelpTooltipProps = {
  title: "Quick preview clips",
  what: "Makes the clips at a lower quality so they're quick to check. The full-quality video is made at the end, in Finish.",
  tip: "Untick to make full-quality clips now (slower).",
};

export const HelpTooltip: React.FC<HelpTooltipProps> = ({ title, what, tip }) => {
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  const openFor = (el: HTMLElement) => {
    const rect = el.getBoundingClientRect();
    let left = rect.right + 8;
    if (left + POPOVER_WIDTH > window.innerWidth - 12) {
      left = Math.max(12, rect.left - POPOVER_WIDTH - 8);
    }
    let top = rect.top - 10;
    if (top + POPOVER_HEIGHT > window.innerHeight - 12) {
      top = Math.max(12, window.innerHeight - POPOVER_HEIGHT - 12);
    }
    setPos({ left, top });
  };

  return (
    <>
      <button
        type="button"
        aria-label={`About ${title}`}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
        }}
        onMouseEnter={(e) => openFor(e.currentTarget)}
        onMouseLeave={() => setPos(null)}
        onFocus={(e) => openFor(e.currentTarget)}
        onBlur={() => setPos(null)}
        className="inline-flex items-center justify-center text-[#8E877D] hover:text-[#60A5FA] focus:text-[#60A5FA] focus:outline-none transition cursor-help"
      >
        <HelpCircle className="w-3.5 h-3.5" />
      </button>

      {pos && (
        <div
          role="tooltip"
          style={{ left: pos.left, top: pos.top, width: POPOVER_WIDTH }}
          className="fixed z-[70] p-3 rounded-xl bg-[#1D1B18] border border-[#60A5FA]/50 shadow-2xl pointer-events-none space-y-1.5 text-xs"
        >
          <div className="font-bold text-[#F4EFE6]">{title}</div>
          <p className="text-[#D8D1C6] leading-relaxed text-[11px]">{what}</p>
          {tip && (
            <p className="pt-1.5 border-t border-[#2E2B26] text-[11px] text-[#2DD4BF] leading-snug">
              {tip}
            </p>
          )}
        </div>
      )}
    </>
  );
};
