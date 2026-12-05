// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Plus, Trash2, Users } from "lucide-react";
import {
  BAND_LINEUP_PRESETS,
  BAND_ROLE_PRESETS,
  MAX_FRAME_MEMBERS,
  MAX_ROSTER_MEMBERS,
  RECOMMENDED_MAX_FRAME_MEMBERS,
  mergeBandLineupIntoGuidance,
  parseBandLineupFromGuidance,
  type BandLineupEntry,
} from "../lib/bandRoster";

interface BandLineupBuilderProps {
  guidance: string;
  onChangeGuidance: (nextGuidance: string) => void;
  disabled?: boolean;
  onMemberCountChange?: (count: number) => void;
}

export const BandLineupBuilder: React.FC<BandLineupBuilderProps> = ({
  guidance,
  onChangeGuidance,
  disabled = false,
  onMemberCountChange,
}) => {
  const { lineup, freeformGuidance } = useMemo(
    () => parseBandLineupFromGuidance(guidance),
    [guidance]
  );
  const [expanded, setExpanded] = useState(lineup.length > 0);

  const commitLineup = (nextLineup: BandLineupEntry[]) => {
    onChangeGuidance(mergeBandLineupIntoGuidance(freeformGuidance, nextLineup));
    onMemberCountChange?.(nextLineup.length);
  };

  const applyPreset = (members: readonly BandLineupEntry[]) => {
    const cloned = members.map((m) => ({ ...m }));
    setExpanded(cloned.length > 1);
    commitLineup(cloned);
  };

  const addMember = () => {
    if (lineup.length >= MAX_ROSTER_MEMBERS) return;
    const nextIdx = lineup.length + 1;
    const defaultRole =
      BAND_ROLE_PRESETS.find(
        (preset) => !lineup.some((m) => m.role.toLowerCase() === preset.toLowerCase())
      ) ?? `Band Member ${nextIdx}`;
    setExpanded(true);
    commitLineup([...lineup, { role: defaultRole, look: "" }]);
  };

  const updateMember = (idx: number, field: keyof BandLineupEntry, value: string) => {
    const next = lineup.map((entry, i) => (i === idx ? { ...entry, [field]: value } : entry));
    commitLineup(next);
  };

  const removeMember = (idx: number) => {
    const next = lineup.filter((_, i) => i !== idx);
    commitLineup(next);
  };

  return (
    <div className="rounded-xl bg-[#12110F] border border-[#2E2B26] overflow-hidden">
      <div className="px-3 py-2.5 flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex items-center gap-2 text-xs font-semibold text-[#F4EFE6] cursor-pointer"
        >
          {expanded ? (
            <ChevronDown className="w-3.5 h-3.5 text-[#A8A095]" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 text-[#A8A095]" />
          )}
          <Users className="w-3.5 h-3.5 text-[#F0A500]" />
          <span>Band / Cast Lineup (Pre-Plan)</span>
          {lineup.length > 0 && (
            <span className="px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-[#F0A500]/15 text-[#F8C85C] border border-[#F0A500]/35">
              {lineup.length} member{lineup.length === 1 ? "" : "s"}
            </span>
          )}
        </button>

        <div className="flex flex-wrap items-center gap-1">
          {BAND_LINEUP_PRESETS.map((preset) => {
            const active = lineup.length === preset.members.length && lineup.length > 0;
            return (
              <button
                key={preset.id}
                type="button"
                disabled={disabled}
                onClick={() => applyPreset(preset.members)}
                className={`px-2 py-0.5 rounded-lg text-[10px] font-medium border transition cursor-pointer disabled:opacity-50 ${
                  active
                    ? "bg-[#F26430]/20 text-[#FF936A] border-[#F26430]/45"
                    : "bg-[#1D1B18] text-[#A8A095] border-[#2E2B26] hover:text-[#F4EFE6]"
                }`}
              >
                {preset.label}
              </button>
            );
          })}
        </div>
      </div>

      {expanded && (
        <div className="px-3 pb-3 pt-1 border-t border-[#2E2B26] space-y-2.5">
          <p className="text-[11px] text-[#A8A095]">
            Declare your lineup before planning so the Visual Bible and shots cast every member.
            Defaults to up to <strong>{RECOMMENDED_MAX_FRAME_MEMBERS} members per frame</strong>{" "}
            (fast, rock-solid identity, full room for set plate + props), hard ceiling{" "}
            <strong>{MAX_FRAME_MEMBERS}</strong> in <strong>1536×864</strong> wide shots. Larger
            collectives cut cleanly between solos, duets, and 3–5 person subgroups.
          </p>

          {lineup.length >= 6 && lineup.length <= MAX_FRAME_MEMBERS && (
            <div className="px-2.5 py-1.5 rounded-lg bg-[#F0A500]/10 border border-[#F0A500]/30 text-[11px] text-[#F6D28B]">
              <strong>{lineup.length}-member band:</strong> Full-band shots will use wide framing at{" "}
              <strong>1536×864</strong>; closer shots will cut to solos, duets, and 3–5 person
              subgroups.
            </div>
          )}
          {lineup.length > MAX_FRAME_MEMBERS && (
            <div className="px-2.5 py-1.5 rounded-lg bg-[#2DD4BF]/10 border border-[#2DD4BF]/30 text-[11px] text-[#99F6E4]">
              <strong>{lineup.length}-member collective:</strong> Every member stays in your cast
              roster while shots stay within {MAX_FRAME_MEMBERS} simultaneous members per frame (≤
              {RECOMMENDED_MAX_FRAME_MEMBERS} recommended).
            </div>
          )}

          <div className="space-y-1.5">
            {lineup.map((member, idx) => (
              <div key={idx} className="flex flex-wrap sm:flex-nowrap items-center gap-1.5">
                <span className="w-5 text-[10px] font-mono text-[#A8A095] text-right shrink-0">
                  #{idx + 1}
                </span>
                <input
                  type="text"
                  list={`oss-stage1-band-role-${idx}`}
                  disabled={disabled}
                  value={member.role}
                  onChange={(e) => updateMember(idx, "role", e.target.value)}
                  placeholder="Role (e.g. Lead Singer, Guitarist)"
                  className="w-40 sm:w-44 px-2.5 py-1.5 rounded-lg bg-[#1A1815] border border-[#3A3630] text-xs text-[#F4EFE6] disabled:opacity-50"
                />
                <datalist id={`oss-stage1-band-role-${idx}`}>
                  {BAND_ROLE_PRESETS.map((preset) => (
                    <option key={preset} value={preset} />
                  ))}
                </datalist>
                <input
                  type="text"
                  disabled={disabled}
                  value={member.look}
                  onChange={(e) => updateMember(idx, "look", e.target.value)}
                  placeholder="Optional look / instrument (e.g. leather jacket, sunburst Strat)"
                  className="flex-1 min-w-[160px] px-2.5 py-1.5 rounded-lg bg-[#1A1815] border border-[#3A3630] text-xs text-[#E6DFD3] disabled:opacity-50"
                />
                {!disabled && (
                  <button
                    type="button"
                    onClick={() => removeMember(idx)}
                    title="Remove member from lineup"
                    className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F6A6A1] hover:bg-[#E5534B]/15 cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            ))}
          </div>

          {!disabled && (
            <div className="flex items-center justify-between pt-0.5">
              <button
                type="button"
                disabled={lineup.length >= MAX_ROSTER_MEMBERS}
                onClick={addMember}
                className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-[11px] font-semibold inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
              >
                <Plus className="w-3 h-3 text-[#2DD4BF]" />
                Add Band Member ({lineup.length}/{MAX_ROSTER_MEMBERS})
              </button>
              {lineup.length > 0 && (
                <button
                  type="button"
                  onClick={() => commitLineup([])}
                  className="text-[11px] text-[#A8A095] hover:text-[#F4EFE6] cursor-pointer"
                >
                  Clear lineup
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
