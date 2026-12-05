// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import { Mic, Plus, X } from "lucide-react";
import { MAX_FRAME_MEMBERS, toggleShotCharacter } from "../lib/bandRoster";

export interface CastRosterOption {
  id: string;
  name: string;
}

interface ShotCastPickerProps {
  characters: readonly string[];
  singers?: readonly string[];
  roster: readonly CastRosterOption[];
  framing: string;
  canEdit: boolean;
  onChangeCharacters: (nextCharacters: string[]) => void;
  onPromoteWide?: () => void;
}

export const ShotCastPicker: React.FC<ShotCastPickerProps> = ({
  characters,
  singers = [],
  roster,
  framing,
  canEdit,
  onChangeCharacters,
  onPromoteWide,
}) => {
  const singerSet = new Set(singers);
  const rosterNameById = new Map(roster.map((entry) => [entry.id, entry.name]));
  const unselected = roster.filter((entry) => !characters.includes(entry.id));
  const atCeiling = characters.length >= MAX_FRAME_MEMBERS;

  if (characters.length === 0 && (!canEdit || roster.length <= 1)) {
    return null;
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {characters.map((cid) => {
        const isSinging = singerSet.has(cid);
        const label = rosterNameById.get(cid) || cid;
        return (
          <span
            key={`char-${cid}`}
            title={
              isSinging
                ? `${label} (${cid}) — actively singing in this shot`
                : `${label} (${cid}) — visible in frame`
            }
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#F26430]/15 text-[#FFB394] border border-[#F26430]/35"
          >
            {isSinging && <Mic className="w-2.5 h-2.5 text-[#2DD4BF]" />}
            <span>{label}</span>
            {canEdit && (
              <button
                type="button"
                onClick={() =>
                  onChangeCharacters(toggleShotCharacter(characters, cid, MAX_FRAME_MEMBERS))
                }
                aria-label={`Unbind character ${cid}`}
                className="hover:text-white cursor-pointer"
              >
                <X className="w-2.5 h-2.5" />
              </button>
            )}
          </span>
        );
      })}

      {canEdit &&
        roster.length > 1 &&
        unselected.map((member) => (
          <button
            key={`add-char-${member.id}`}
            type="button"
            disabled={atCeiling}
            onClick={() =>
              onChangeCharacters(toggleShotCharacter(characters, member.id, MAX_FRAME_MEMBERS))
            }
            title={
              atCeiling
                ? `Hard ceiling: at most ${MAX_FRAME_MEMBERS} simultaneous members per frame`
                : `Add ${member.name} to this shot`
            }
            className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#1A1815] text-[#A8A095] border border-dashed border-[#3A3630] hover:text-[#F4EFE6] hover:border-[#2DD4BF]/50 cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <Plus className="w-2.5 h-2.5 text-[#2DD4BF]" />
            <span>{member.name}</span>
          </button>
        ))}

      {characters.length >= 6 && characters.length <= MAX_FRAME_MEMBERS && (
        framing === "wide" ? (
          <span
            title="6–7 simultaneous members render at 1536×864 for crisp facial identity."
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium border bg-[#2DD4BF]/12 text-[#99F6E4] border-[#2DD4BF]/35"
          >
            Wide 1536×864
          </span>
        ) : onPromoteWide && canEdit ? (
          <button
            type="button"
            onClick={onPromoteWide}
            title="Switch framing to wide so 1536×864 resolution is enforced for 6–7 members."
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium border bg-[#F0A500]/12 text-[#F6D28B] border-[#F0A500]/35 hover:bg-[#F0A500]/22 cursor-pointer"
          >
            Use wide framing (1536×864)
          </button>
        ) : (
          <span
            title="6–7 simultaneous members should use wide framing (1536×864)."
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium border bg-[#F0A500]/12 text-[#F6D28B] border-[#F0A500]/35"
          >
            Use wide framing (1536×864)
          </span>
        )
      )}

      {characters.length > MAX_FRAME_MEMBERS && (
        <span
          title="Hard ceiling is 7 simultaneous members per frame (5 recommended). Split larger collectives across solos, duets, and 3–5 person subgroups."
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-[#E5534B]/15 text-[#F6A6A1] border border-[#E5534B]/40"
        >
          Max {MAX_FRAME_MEMBERS} per frame
        </span>
      )}
    </div>
  );
};
