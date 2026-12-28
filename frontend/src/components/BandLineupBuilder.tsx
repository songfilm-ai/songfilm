// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Plus,
  Trash2,
  Users,
} from "lucide-react";
import { api } from "../api";
import {
  BAND_LINEUP_PRESETS,
  BAND_ROLE_PRESETS,
  MAX_FRAME_MEMBERS,
  MAX_ROSTER_MEMBERS,
  RECOMMENDED_MAX_FRAME_MEMBERS,
  deriveBandLineupCharacterSlugs,
  findPreplanTurnaroundForMember,
  mergeBandLineupIntoGuidance,
  parseBandLineupFromGuidance,
  type BandLineupEntry,
} from "../lib/bandRoster";
import { safeSeedImageMimeType } from "../lib/continuityAssets";
import { shouldFallbackToDirectUpload } from "../lib/turnaroundQc";
import type { PreplanTurnaround, ProjectDetail, ReferenceSeedMode } from "../types";
import { TurnaroundQcBadge } from "./TurnaroundQcBadge";

const MAX_MEMBER_SEED_PHOTOS = 4;

interface BandLineupBuilderProps {
  guidance: string;
  onChangeGuidance: (nextGuidance: string) => void;
  onBlurLineup?: (nextGuidance: string) => void;
  disabled?: boolean;
  /** Optional project id enabling per-member pre-plan photo/multi-angle staging. */
  projectId?: string;
  /** Whether staging mutations are allowed for the active project. */
  canEdit?: boolean;
  /** Whether 4-panel turnaround generation is available for single-photo uploads. */
  canGenerate?: boolean;
  /** Existing pre-plan staged turnarounds keyed by ``character:state``. */
  preplanTurnarounds?: Record<string, PreplanTurnaround>;
  /** Called with updated project detail after a member's turnaround photos are staged. */
  onProjectUpdated?: (project: ProjectDetail) => void;
}

export const BandLineupBuilder: React.FC<BandLineupBuilderProps> = ({
  guidance,
  onChangeGuidance,
  onBlurLineup,
  disabled = false,
  projectId,
  canEdit = true,
  canGenerate = false,
  preplanTurnarounds,
  onProjectUpdated,
}) => {
  const { lineup: parsedLineup, freeformGuidance } = useMemo(
    () => parseBandLineupFromGuidance(guidance),
    [guidance]
  );
  const lastEmittedGuidanceRef = useRef<string | null>(null);
  const [draftLineup, setDraftLineup] = useState<BandLineupEntry[]>(() => parsedLineup);
  const [expanded, setExpanded] = useState(parsedLineup.length > 0);
  const [stagingSlug, setStagingSlug] = useState<string | null>(null);
  const [stagingError, setStagingError] = useState<string | null>(null);
  const [stagingNotice, setStagingNotice] = useState<string | null>(null);
  const [preferDirect, setPreferDirect] = useState(false);
  const mountedRef = useRef(true);
  const activeProjectIdRef = useRef<string | undefined>(projectId);
  const stagingReqIdRef = useRef(0);
  activeProjectIdRef.current = projectId;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    // Sync from external guidance changes (e.g., switching projects or manual textarea edits),
    // but keep local draft intact across our own keystroke emissions so spaces/empty roles work.
    if (lastEmittedGuidanceRef.current === guidance) {
      return;
    }
    setDraftLineup(parsedLineup);
    if (parsedLineup.length > 0) {
      setExpanded(true);
    }
  }, [guidance, parsedLineup]);

  useEffect(() => {
    stagingReqIdRef.current += 1;
    setStagingSlug(null);
    setStagingError(null);
    setStagingNotice(null);
  }, [projectId]);

  const commitLineup = (nextLineup: BandLineupEntry[], triggerBlurSave = false) => {
    setDraftLineup(nextLineup);
    const nextGuidance = mergeBandLineupIntoGuidance(freeformGuidance, nextLineup);
    lastEmittedGuidanceRef.current = nextGuidance;
    onChangeGuidance(nextGuidance);
    if (triggerBlurSave) {
      onBlurLineup?.(nextGuidance);
    }
  };

  const applyPreset = (members: readonly BandLineupEntry[]) => {
    const cloned = members.map((m) => ({ ...m }));
    setExpanded(cloned.length > 0);
    commitLineup(cloned, true);
  };

  const addMember = () => {
    if (draftLineup.length >= MAX_ROSTER_MEMBERS) return;
    const nextIdx = draftLineup.length + 1;
    const defaultRole =
      BAND_ROLE_PRESETS.find(
        (preset) => !draftLineup.some((m) => m.role.toLowerCase() === preset.toLowerCase())
      ) ?? `Band Member ${nextIdx}`;
    setExpanded(true);
    commitLineup([...draftLineup, { role: defaultRole, look: "" }], true);
  };

  const updateMember = (idx: number, field: keyof BandLineupEntry, value: string) => {
    const next = draftLineup.map((entry, i) => (i === idx ? { ...entry, [field]: value } : entry));
    commitLineup(next, false);
  };

  const removeMember = (idx: number) => {
    const next = draftLineup.filter((_, i) => i !== idx);
    commitLineup(next, true);
  };

  const handleInputBlur = () => {
    const nextGuidance = mergeBandLineupIntoGuidance(freeformGuidance, draftLineup);
    lastEmittedGuidanceRef.current = nextGuidance;
    onBlurLineup?.(nextGuidance);
  };

  const lineup = draftLineup;
  const memberSlugs = useMemo(() => deriveBandLineupCharacterSlugs(lineup), [lineup]);
  const stagingEnabled = Boolean(projectId && canEdit && !disabled);

  const handleStageMemberPhotos = async (
    member: BandLineupEntry,
    memberSlug: string,
    fileList: FileList | null
  ) => {
    if (!projectId || !stagingEnabled) return;
    const picked = Array.from(fileList ?? []);
    if (picked.length === 0) return;

    const validFiles = picked.filter(
      (file) => safeSeedImageMimeType(file) !== null && file.size > 0
    );
    if (validFiles.length === 0) {
      setStagingNotice(null);
      setStagingError("Select PNG, JPEG, or WebP portrait photos.");
      return;
    }
    const accepted = validFiles.slice(0, MAX_MEMBER_SEED_PHOTOS);
    setStagingError(null);
    if (validFiles.length > MAX_MEMBER_SEED_PHOTOS) {
      setStagingNotice(
        `Using the first ${MAX_MEMBER_SEED_PHOTOS} photos for ${member.role || memberSlug}.`
      );
    } else {
      setStagingNotice(null);
    }

    const targetProjectId = projectId;
    const reqId = ++stagingReqIdRef.current;
    const isStale = () =>
      !mountedRef.current ||
      activeProjectIdRef.current !== targetProjectId ||
      stagingReqIdRef.current !== reqId;
    const roleName = member.role.trim() || memberSlug;
    const wardrobeText = member.look.trim() || undefined;
    const effectiveMode: ReferenceSeedMode =
      accepted.length >= 2 || preferDirect || !canGenerate ? "direct" : "generate";

    setStagingSlug(memberSlug);
    try {
      let updated: ProjectDetail;
      if (effectiveMode === "generate") {
        try {
          updated = await api.synthesizeCharacterTurnaround(targetProjectId, accepted, {
            character: memberSlug,
            character_name: roleName,
            wardrobe: wardrobeText,
            mode: "generate",
            preserve_uploaded_angles: true,
            lock: true,
          });
        } catch (synthErr) {
          if (isStale()) return;
          if (!shouldFallbackToDirectUpload(synthErr)) {
            throw synthErr;
          }
          updated = await api.synthesizeCharacterTurnaround(targetProjectId, accepted, {
            character: memberSlug,
            character_name: roleName,
            wardrobe: wardrobeText,
            mode: "direct",
            preserve_uploaded_angles: true,
            lock: true,
          });
        }
      } else {
        updated = await api.synthesizeCharacterTurnaround(targetProjectId, accepted, {
          character: memberSlug,
          character_name: roleName,
          wardrobe: wardrobeText,
          mode: "direct",
          preserve_uploaded_angles: true,
          lock: true,
        });
      }
      if (isStale()) return;
      onProjectUpdated?.(updated);
    } catch (err) {
      if (!isStale()) {
        setStagingNotice(null);
        setStagingError(
          err instanceof Error
            ? err.message
            : `Failed to stage turnaround photos for ${member.role || memberSlug}`
        );
      }
    } finally {
      if (!isStale()) {
        setStagingSlug(null);
      }
    }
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
                disabled={disabled || Boolean(stagingSlug)}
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

          {stagingNotice && (
            <div
              data-testid="band-lineup-staging-notice"
              className="px-2.5 py-1.5 rounded-lg bg-[#F0A500]/10 border border-[#F0A500]/30 text-[11px] text-[#F6D28B]"
            >
              {stagingNotice}
            </div>
          )}

          {stagingError && (
            <div
              role="alert"
              className="px-2.5 py-1.5 rounded-lg bg-[#E5534B]/12 border border-[#E5534B]/35 text-[11px] text-[#F6A6A1]"
            >
              {stagingError}
            </div>
          )}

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
            {lineup.map((member, idx) => {
              const memberSlug = memberSlugs[idx] || `member_${idx + 1}`;
              const staged = findPreplanTurnaroundForMember(preplanTurnarounds, memberSlug);
              const isUploadingThis = stagingSlug === memberSlug;
              const panelCount = Object.keys(staged?.panels ?? {}).length;
              const canStageRow = stagingEnabled && member.role.trim().length > 0 && !stagingSlug;
              return (
                <div key={idx} className="space-y-1">
                  <div className="flex flex-wrap sm:flex-nowrap items-center gap-1.5">
                    <span className="w-5 text-[10px] font-mono text-[#A8A095] text-right shrink-0">
                      #{idx + 1}
                    </span>
                    <input
                      type="text"
                      list={`oss-stage1-band-role-${idx}`}
                      disabled={disabled || Boolean(stagingSlug)}
                      value={member.role}
                      onChange={(e) => updateMember(idx, "role", e.target.value)}
                      onBlur={handleInputBlur}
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
                      disabled={disabled || Boolean(stagingSlug)}
                      value={member.look}
                      onChange={(e) => updateMember(idx, "look", e.target.value)}
                      onBlur={handleInputBlur}
                      placeholder="Optional look / instrument (e.g. leather jacket, sunburst Strat)"
                      className="flex-1 min-w-[160px] px-2.5 py-1.5 rounded-lg bg-[#1A1815] border border-[#3A3630] text-xs text-[#E6DFD3] disabled:opacity-50"
                    />
                    {projectId && (
                      <label
                        data-testid={`band-member-photo-trigger-${memberSlug}`}
                        title={
                          !member.role.trim()
                            ? "Enter a role name before staging photos"
                            : `Upload 1–${MAX_MEMBER_SEED_PHOTOS} photos for ${member.role.trim()} (${memberSlug})`
                        }
                        className={`px-2.5 py-1.5 rounded-lg border text-[11px] font-semibold inline-flex items-center gap-1 shrink-0 transition ${
                          canStageRow
                            ? "bg-[#1D1B18] hover:bg-[#2A2722] border-[#3A3630] text-[#E6DFD3] cursor-pointer"
                            : "bg-[#1A1815] border-[#2E2B26] text-[#7D766D] opacity-55 cursor-not-allowed"
                        }`}
                      >
                        <Camera className="w-3 h-3 text-[#2DD4BF]" />
                        <span>
                          {isUploadingThis
                            ? "Staging..."
                            : staged
                              ? "Update Photos"
                              : "Photos (1–4)"}
                        </span>
                        <input
                          type="file"
                          multiple
                          accept="image/png,image/jpeg,image/webp"
                          disabled={!canStageRow}
                          aria-label={`Stage photos for ${member.role.trim() || `member ${idx + 1}`}`}
                          className="hidden"
                          onChange={(e) => {
                            const files = e.target.files;
                            void handleStageMemberPhotos(member, memberSlug, files).finally(() => {
                              e.target.value = "";
                            });
                          }}
                        />
                      </label>
                    )}
                    {!disabled && (
                      <button
                        type="button"
                        disabled={Boolean(stagingSlug)}
                        onClick={() => removeMember(idx)}
                        title="Remove member from lineup"
                        className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F6A6A1] hover:bg-[#E5534B]/15 cursor-pointer disabled:opacity-45"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                  {staged && (
                    <div className="pl-6 flex flex-wrap items-center gap-2 text-[10px]">
                      <span
                        data-testid={`band-member-staged-status-${memberSlug}`}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[#6CE5D7] font-semibold"
                      >
                        <CheckCircle2 className="w-2.5 h-2.5" />
                        {staged.mode === "direct" ? "Direct Sheet" : "4-Panel Staged"}
                        {panelCount > 0 ? ` (${panelCount} panels)` : ""}
                      </span>
                      {staged.qc && <TurnaroundQcBadge qc={staged.qc} />}
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {!disabled && (
            <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={lineup.length >= MAX_ROSTER_MEMBERS || Boolean(stagingSlug)}
                  onClick={addMember}
                  className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-[11px] font-semibold inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
                >
                  <Plus className="w-3 h-3 text-[#2DD4BF]" />
                  Add Band Member ({lineup.length}/{MAX_ROSTER_MEMBERS})
                </button>
                {stagingEnabled && canGenerate && lineup.length > 0 && (
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-[#A8A095] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={preferDirect}
                      disabled={Boolean(stagingSlug)}
                      onChange={(e) => setPreferDirect(e.target.checked)}
                      className="rounded border-[#3A3630] bg-[#12110F] accent-[#2DD4BF]"
                    />
                    <span>Direct collage for single-photo uploads</span>
                  </label>
                )}
              </div>
              {lineup.length > 0 && (
                <button
                  type="button"
                  disabled={Boolean(stagingSlug)}
                  onClick={() => commitLineup([], true)}
                  className="text-[11px] text-[#A8A095] hover:text-[#F4EFE6] cursor-pointer disabled:opacity-45"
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
