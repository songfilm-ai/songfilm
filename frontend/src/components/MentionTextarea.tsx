// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useMemo, useRef, useState } from "react";
import {
  applyStoryMentionSelection,
  filterStoryElements,
  findActiveMention,
  type MentionMatch,
  type ShotBindingState,
  type StoryElement,
} from "../lib/storyMentions";

export interface MentionTextareaProps {
  value: string;
  onChange: (nextValue: string) => void;
  elements: readonly StoryElement[];
  bindings?: ShotBindingState;
  onMentionSelect?: (result: {
    nextText: string;
    nextCursorPos: number;
    nextBindings: ShotBindingState;
    element: StoryElement;
  }) => void;
  rows?: number;
  placeholder?: string;
  className?: string;
  disabled?: boolean;
  onBlur?: React.FocusEventHandler<HTMLTextAreaElement>;
  variant?: "slate" | "cinema";
  showHint?: boolean;
  ariaLabel?: string;
}

const KIND_LABELS: Record<StoryElement["kind"], string> = {
  character: "Char",
  prop: "Prop",
  setting: "Set",
};

const KIND_BADGE_SLATE: Record<StoryElement["kind"], string> = {
  character: "bg-indigo-500/20 text-indigo-300 border-indigo-500/30",
  prop: "bg-amber-500/20 text-amber-300 border-amber-500/30",
  setting: "bg-emerald-500/20 text-emerald-300 border-emerald-500/30",
};

const KIND_BADGE_CINEMA: Record<StoryElement["kind"], string> = {
  character: "bg-[#F26430]/15 text-[#FFB394] border-[#F26430]/35",
  prop: "bg-[#F0A500]/15 text-[#F8C85C] border-[#F0A500]/35",
  setting: "bg-[#2DD4BF]/15 text-[#8EECE1] border-[#2DD4BF]/35",
};

export const MentionTextarea: React.FC<MentionTextareaProps> = ({
  value,
  onChange,
  elements,
  bindings,
  onMentionSelect,
  rows = 3,
  placeholder,
  className,
  disabled = false,
  onBlur,
  variant = "cinema",
  showHint = true,
  ariaLabel,
}) => {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const [activeMention, setActiveMention] = useState<MentionMatch | null>(null);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const isCinema = variant === "cinema";

  const filtered = useMemo(() => {
    if (!activeMention || elements.length === 0) return [];
    return filterStoryElements(elements, activeMention.query, 8);
  }, [activeMention, elements]);

  const isDropdownOpen = Boolean(activeMention && filtered.length > 0 && !disabled);

  const syncMentionFromCursor = (text: string, cursorPos: number | null) => {
    if (cursorPos === null || elements.length === 0) {
      setActiveMention(null);
      return;
    }
    const match = findActiveMention(text, cursorPos);
    setActiveMention((prev) => {
      if (!match) return null;
      if (!prev || prev.start !== match.start || prev.query !== match.query) {
        setSelectedIndex(0);
      }
      return match;
    });
  };

  const selectElement = (element: StoryElement) => {
    if (!activeMention) return;
    const currentBindings: ShotBindingState = bindings ?? {
      characters: [],
      props: [],
      setting: "",
    };
    const res = applyStoryMentionSelection(value, activeMention, element, currentBindings);
    setActiveMention(null);
    setSelectedIndex(0);
    onChange(res.nextText);
    onMentionSelect?.({
      ...res,
      element,
    });
    requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(res.nextCursorPos, res.nextCursorPos);
    });
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (!isDropdownOpen) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelectedIndex((prev) => (prev + 1) % filtered.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelectedIndex((prev) => (prev - 1 + filtered.length) % filtered.length);
    } else if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault();
      const chosen = filtered[selectedIndex] ?? filtered[0];
      if (chosen) selectElement(chosen);
    } else if (e.key === "Escape") {
      e.preventDefault();
      setActiveMention(null);
    }
  };

  return (
    <div className="relative space-y-1">
      <textarea
        ref={textareaRef}
        rows={rows}
        value={value}
        disabled={disabled}
        aria-label={ariaLabel}
        placeholder={placeholder}
        className={className}
        onChange={(e) => {
          const next = e.target.value;
          onChange(next);
          syncMentionFromCursor(next, e.target.selectionStart);
        }}
        onClick={(e) => {
          syncMentionFromCursor(e.currentTarget.value, e.currentTarget.selectionStart);
        }}
        onKeyUp={(e) => {
          if (
            e.key === "ArrowUp" ||
            e.key === "ArrowDown" ||
            e.key === "Enter" ||
            e.key === "Tab" ||
            e.key === "Escape"
          ) {
            return;
          }
          syncMentionFromCursor(e.currentTarget.value, e.currentTarget.selectionStart);
        }}
        onKeyDown={handleKeyDown}
        onBlur={(e) => {
          setActiveMention(null);
          onBlur?.(e);
        }}
      />

      {isDropdownOpen && (
        <div
          role="listbox"
          aria-label="Story element suggestions"
          className={
            isCinema
              ? "absolute left-0 right-0 z-30 mt-1 rounded-xl border border-[#3A3630] bg-[#1A1815] shadow-2xl overflow-hidden"
              : "absolute left-0 right-0 z-30 mt-1 rounded-xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden"
          }
        >
          <div className="max-h-56 overflow-y-auto divide-y divide-white/5">
            {filtered.map((item, idx) => {
              const active = idx === selectedIndex;
              const badgeCls = isCinema
                ? KIND_BADGE_CINEMA[item.kind]
                : KIND_BADGE_SLATE[item.kind];
              return (
                <button
                  key={`${item.kind}-${item.id}`}
                  type="button"
                  role="option"
                  aria-selected={active}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    selectElement(item);
                  }}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  className={`w-full px-3 py-2 text-left flex items-center gap-2.5 transition cursor-pointer ${
                    active
                      ? isCinema
                        ? "bg-[#2C2721] text-[#F4EFE6]"
                        : "bg-indigo-600/25 text-white"
                      : isCinema
                        ? "text-[#D8D1C6] hover:bg-[#24211C]"
                        : "text-slate-200 hover:bg-slate-800/80"
                  }`}
                >
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wide border shrink-0 ${badgeCls}`}
                  >
                    {KIND_LABELS[item.kind]}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-semibold truncate">{item.displayName}</div>
                    {item.subtitle && (
                      <div
                        className={
                          isCinema
                            ? "text-[11px] text-[#8E867B] truncate"
                            : "text-[11px] text-slate-400 truncate"
                        }
                      >
                        {item.subtitle}
                      </div>
                    )}
                  </div>
                </button>
              );
            })}
          </div>
          <div
            className={
              isCinema
                ? "px-3 py-1.5 bg-[#12110F] border-t border-[#2E2B26] text-[10px] text-[#8E867B]"
                : "px-3 py-1.5 bg-slate-950 border-t border-slate-800 text-[10px] text-slate-400"
            }
          >
            ↑↓ navigate · Enter/Tab insert &amp; auto-bind to shot · Esc close
          </div>
        </div>
      )}

      {showHint && elements.length > 0 && (
        <div
          className={
            isCinema ? "text-[10px] text-[#948C82]" : "text-[10px] text-slate-500"
          }
        >
          Type <code className="font-mono">@</code> to insert &amp; bind characters, props, or sets
        </div>
      )}
    </div>
  );
};
