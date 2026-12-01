// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useState } from "react";
import { Ban, Plus, X } from "lucide-react";
import { addExclusionItems, removeExclusionItem } from "../lib/exclusions";

export interface ExclusionsInputProps {
  value: string[];
  onChange: (next: string[]) => void;
  onBlurCommit?: (next: string[]) => void;
  variant?: "slate" | "cinema";
  label?: string;
  placeholder?: string;
  helperText?: string;
  disabled?: boolean;
}

export const ExclusionsInput: React.FC<ExclusionsInputProps> = ({
  value,
  onChange,
  onBlurCommit,
  variant = "cinema",
  label = "Keep out of the video",
  placeholder = "e.g. logos, phones (press Enter to add)",
  helperText = "Nothing on this list will appear in any shot.",
  disabled = false,
}) => {
  const [draft, setDraft] = useState("");
  const isCinema = variant === "cinema";

  const commitText = (raw: string): string[] => {
    if (!raw.trim()) return value;
    const next = addExclusionItems(value, raw);
    if (next.length !== value.length || next.some((item, i) => item !== value[i])) {
      onChange(next);
    }
    setDraft("");
    return next;
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (disabled) return;
    if (e.key === "Enter" || e.key === "," || e.key === ";") {
      if (draft.trim()) {
        e.preventDefault();
        commitText(draft);
      } else if (e.key === "," || e.key === ";") {
        e.preventDefault();
      }
    } else if (e.key === "Backspace" && !draft && value.length > 0) {
      e.preventDefault();
      onChange(removeExclusionItem(value, value.length - 1));
    }
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLInputElement>) => {
    if (disabled) return;
    const pasted = e.clipboardData.getData("text");
    if (/[,;\n\r]/.test(pasted)) {
      e.preventDefault();
      commitText(draft ? `${draft}, ${pasted}` : pasted);
    }
  };

  const handleBlur = () => {
    const next = draft.trim() ? commitText(draft) : value;
    onBlurCommit?.(next);
  };

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <label
          className={
            isCinema
              ? "text-[11px] font-semibold uppercase tracking-wider text-[#A8A095] flex items-center gap-1.5"
              : "text-xs font-bold text-white flex items-center gap-1.5"
          }
        >
          <Ban className={isCinema ? "w-3.5 h-3.5 text-[#E5534B]" : "w-3.5 h-3.5 text-rose-400"} />
          {label}
          <span
            className={
              isCinema
                ? "text-[10px] font-normal normal-case text-[#948C82]"
                : "text-[10px] font-normal text-slate-400"
            }
          >
            (Optional)
          </span>
        </label>
        {value.length > 0 && (
          <span
            className={
              isCinema
                ? "text-[10px] px-2 py-0.5 rounded-full bg-[#26231F] text-[#E6DFD3]"
                : "text-[10px] px-2 py-0.5 rounded-full bg-slate-800 text-slate-300"
            }
          >
            {value.length} rule{value.length === 1 ? "" : "s"}
          </span>
        )}
      </div>

      {value.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {value.map((item, idx) => (
            <span
              key={`${item.toLowerCase()}-${idx}`}
              className={
                isCinema
                  ? "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-[#2B1919] text-[#F4B4B0] border border-[#5E2A28]"
                  : "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-rose-500/15 text-rose-200 border border-rose-500/30"
              }
            >
              <span>{item}</span>
              <button
                type="button"
                disabled={disabled}
                onClick={() => onChange(removeExclusionItem(value, idx))}
                aria-label={`Remove ${item}`}
                className="hover:text-white disabled:opacity-40 cursor-pointer"
              >
                <X className="w-3 h-3" />
              </button>
            </span>
          ))}
        </div>
      )}

      <div className="flex gap-1.5">
        <input
          type="text"
          value={draft}
          disabled={disabled}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          onBlur={handleBlur}
          placeholder={placeholder}
          className={
            isCinema
              ? "flex-1 min-w-0 px-3 py-2 rounded-xl bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#948C82] focus:outline-none focus:border-[#F26430] disabled:opacity-50"
              : "flex-1 min-w-0 px-3 py-2 rounded-xl bg-slate-950 border border-slate-800 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-rose-500 disabled:opacity-50"
          }
        />
        <button
          type="button"
          disabled={disabled || !draft.trim()}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => commitText(draft)}
          className={
            isCinema
              ? "px-2.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#E6DFD3] disabled:opacity-40 inline-flex items-center gap-1 cursor-pointer shrink-0"
              : "px-2.5 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-semibold text-slate-200 disabled:opacity-40 inline-flex items-center gap-1 cursor-pointer shrink-0"
          }
        >
          <Plus className="w-3.5 h-3.5" />
          Add
        </button>
      </div>

      {helperText && (
        <p className={isCinema ? "text-[11px] text-[#948C82]" : "text-[11px] text-slate-400"}>
          {helperText}
        </p>
      )}
    </div>
  );
};
