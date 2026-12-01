// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import { Info, Settings } from "lucide-react";

interface PreviewModeNoticeProps {
  /** One line, for use above each step; the full version explains more on the start screen. */
  compact?: boolean;
  /** Opens Settings, where a video generator (ComfyUI) is connected. Hidden when absent. */
  onOpenSettings?: () => void;
}

/**
 * Says plainly that Demo Mode makes placeholder pictures and clips, so a first-time user does not
 * mistake the preview output for the real result.
 */
export const PreviewModeNotice: React.FC<PreviewModeNoticeProps> = ({ compact, onOpenSettings }) => (
  <div
    role="note"
    className="p-3 rounded-xl bg-[#F0A500]/10 border border-[#F0A500]/35 text-[#F8C85C] text-xs flex flex-wrap items-center justify-between gap-2.5"
  >
    <div className="flex items-start gap-2 min-w-0 flex-1">
      <Info className="w-4 h-4 shrink-0 mt-px" />
      <span className="leading-relaxed">
        <span className="font-semibold">Preview mode.</span>{" "}
        {compact
          ? "Pictures and clips are simple placeholders so you can try every step for free."
          : "No video generator is connected yet, so you can try every step for free, but the pictures and clips will be simple placeholders. Connect a generator to make the real video."}
      </span>
    </div>
    {onOpenSettings && (
      <button
        type="button"
        onClick={onOpenSettings}
        className="px-3 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#F0A500]/45 text-[#F8C85C] font-semibold inline-flex items-center gap-1.5 cursor-pointer transition shrink-0"
      >
        <Settings className="w-3.5 h-3.5" />
        Connect a video generator
      </button>
    )}
  </div>
);
