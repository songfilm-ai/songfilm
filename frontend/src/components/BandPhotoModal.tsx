// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useState } from "react";
import { Check, Plus, Star, Trash2, Users, X } from "lucide-react";
import { api, projectFileUrl } from "../api";
import type { CropBox, DetectBandMembersResponse, ProjectDetail } from "../types";

const ROLE_PRESETS = [
  "Lead Singer",
  "Backup Singer",
  "Guitarist",
  "Bassist",
  "Drummer",
  "Keyboardist",
  "Soprano",
  "Alto",
  "Tenor",
  "Baritone",
  "Rapper",
  "DJ",
];

interface DraftMember {
  key: string;
  id: string;
  name: string;
  crop_box: CropBox;
  is_primary: boolean;
  idEdited: boolean;
}

function slugifyRole(label: string, fallback: string): string {
  const slug = label
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!slug) return fallback;
  return /^[a-z0-9]/.test(slug) ? slug.slice(0, 48) : `m_${slug.slice(0, 46)}`;
}

function uniqueId(base: string, existing: Set<string>): string {
  if (!existing.has(base)) return base;
  let n = 2;
  while (existing.has(`${base}_${n}`)) n += 1;
  return `${base}_${n}`;
}

interface BandPhotoModalProps {
  projectId: string;
  projectUpdatedAt: string;
  detection: DetectBandMembersResponse;
  onClose: () => void;
  onCommitted: (updated: ProjectDetail) => void;
}

export const BandPhotoModal: React.FC<BandPhotoModalProps> = ({
  projectId,
  projectUpdatedAt,
  detection,
  onClose,
  onCommitted,
}) => {
  const [members, setMembers] = useState<DraftMember[]>(() => {
    const used = new Set<string>();
    return detection.members.map((m, i) => {
      const id = uniqueId(m.suggested_id, used);
      used.add(id);
      return {
        key: `m-${m.index}-${i}`,
        id,
        name: m.suggested_name,
        crop_box: { ...m.crop_box },
        is_primary: i === 0,
        idEdited: false,
      };
    });
  });
  const [selectedKey, setSelectedKey] = useState<string | null>(
    () => (detection.members.length > 0 ? `m-${detection.members[0].index}-0` : null)
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const imgW = Math.max(1, detection.image_width);
  const imgH = Math.max(1, detection.image_height);
  const photoUrl = projectFileUrl(projectId, detection.group_image_path, projectUpdatedAt);

  const handleRoleChange = (key: string, nextName: string) => {
    setMembers((prev) => {
      const otherIds = new Set(prev.filter((m) => m.key !== key).map((m) => m.id));
      return prev.map((m) => {
        if (m.key !== key) return m;
        const nextId = m.idEdited
          ? m.id
          : uniqueId(slugifyRole(nextName, m.id), otherIds);
        return { ...m, name: nextName, id: nextId };
      });
    });
  };

  const handleIdChange = (key: string, nextRaw: string) => {
    const cleaned = nextRaw.toLowerCase().replace(/[^a-z0-9_-]/g, "");
    setMembers((prev) =>
      prev.map((m) => (m.key === key ? { ...m, id: cleaned, idEdited: true } : m))
    );
  };

  const handleSetPrimary = (key: string) => {
    setMembers((prev) => prev.map((m) => ({ ...m, is_primary: m.key === key })));
  };

  const handleRemove = (key: string) => {
    setMembers((prev) => {
      const next = prev.filter((m) => m.key !== key);
      if (next.length > 0 && !next.some((m) => m.is_primary)) {
        next[0] = { ...next[0], is_primary: true };
      }
      return next;
    });
    if (selectedKey === key) setSelectedKey(null);
  };

  const handleAddManual = () => {
    const boxW = Math.max(16, Math.round(imgW * 0.28));
    const boxH = Math.max(16, Math.round(imgH * 0.55));
    const offset = (members.length % 4) * Math.round(imgW * 0.14);
    const x1 = Math.min(Math.max(0, Math.round(imgW * 0.1) + offset), Math.max(0, imgW - boxW));
    const y1 = Math.round((imgH - boxH) / 2);
    const used = new Set(members.map((m) => m.id));
    const nextIdx = members.length + 1;
    const id = uniqueId(`member_${nextIdx}`, used);
    const key = `manual-${Date.now()}-${nextIdx}`;
    setMembers((prev) => [
      ...prev,
      {
        key,
        id,
        name: `Band Member ${nextIdx}`,
        crop_box: {
          x1,
          y1,
          x2: Math.min(imgW, x1 + boxW),
          y2: Math.min(imgH, y1 + boxH),
        },
        is_primary: prev.length === 0,
        idEdited: false,
      },
    ]);
    setSelectedKey(key);
  };

  const handleCropShift = (key: string, field: keyof CropBox, pctValue: number) => {
    const limit = field === "x1" || field === "x2" ? imgW : imgH;
    const px = Math.round((Math.max(0, Math.min(100, pctValue)) / 100) * limit);
    setMembers((prev) =>
      prev.map((m) => {
        if (m.key !== key) return m;
        const next = { ...m.crop_box, [field]: px };
        if (next.x2 - next.x1 < 16 || next.y2 - next.y1 < 16) return m;
        return { ...m, crop_box: next };
      })
    );
  };

  const handleCommit = async () => {
    if (members.length === 0) {
      setError("Add at least one band member before locking.");
      return;
    }
    const seen = new Set<string>();
    for (const m of members) {
      if (!m.id.trim() || !m.name.trim()) {
        setError("Every member needs a non-empty role name and ID.");
        return;
      }
      if (seen.has(m.id)) {
        setError(`Duplicate member ID "${m.id}". Give each member a unique ID.`);
        return;
      }
      seen.add(m.id);
    }

    setError(null);
    setSaving(true);
    try {
      const updated = await api.commitBandMembers(projectId, {
        upload_id: detection.upload_id,
        members: members.map((m) => ({
          id: m.id,
          name: m.name.trim(),
          crop_box: m.crop_box,
          is_primary: m.is_primary,
        })),
      });
      onCommitted(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save band members");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-[#1D1B18] border border-[#38342E] rounded-2xl max-w-5xl w-full max-h-[90vh] flex flex-col overflow-hidden shadow-2xl">
        {/* Header */}
        <div className="px-5 py-4 border-b border-[#2E2B26] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Users className="w-5 h-5 text-[#2DD4BF]" />
            <div>
              <h3 className="text-sm font-bold text-[#F4EFE6]">
                Split Band / Group Photo &amp; Tag Members
              </h3>
              <p className="text-[11px] text-[#A8A095]">
                Assign each detected person their role (Lead Singer, Guitarist, Soprano, Alto,
                etc.) to crop and lock individual references. Default up to 5 members per frame
                (hard ceiling 7 in 1536×864 wide shots; larger collectives cut cleanly in
                subgroups).
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#2A2722] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-5 overflow-y-auto grid grid-cols-1 lg:grid-cols-12 gap-5">
          {/* Annotated group photo */}
          <div className="lg:col-span-7 space-y-3">
            {detection.warning && (
              <div className="p-2.5 rounded-xl bg-[#F0A500]/12 border border-[#F0A500]/35 text-[#F6D28B] text-xs">
                {detection.warning}
              </div>
            )}
            {members.length >= 6 && members.length <= 7 && (
              <div className="p-2.5 rounded-xl bg-[#F0A500]/10 border border-[#F0A500]/30 text-[#F6D28B] text-[11px]">
                <strong>{members.length}-member lineup:</strong> Wide group shots automatically
                render at <strong>1536×864</strong> for crisp facial identity (hard ceiling: 7
                simultaneous members per frame; up to 5 recommended for fastest single-row framing
                with full set plate + prop room).
              </div>
            )}
            {members.length > 7 && (
              <div className="p-2.5 rounded-xl bg-[#2DD4BF]/10 border border-[#2DD4BF]/30 text-[#99F6E4] text-[11px]">
                <strong>{members.length}-member collective:</strong> You can lock your entire
                roster here. Simultaneous on-camera members are capped at <strong>7 per frame</strong>{" "}
                (5 recommended; 1536×864 enforced for 6–7 person wide shots), and the shot plan
                cuts cleanly between solos, duets, and 3–5 person subgroups.
              </div>
            )}
            <div className="relative rounded-xl overflow-hidden bg-[#12110F] border border-[#2E2B26]">
              <img
                src={photoUrl}
                alt="Uploaded band photo"
                className="w-full h-auto block select-none"
              />
              {members.map((m, idx) => {
                const isSelected = selectedKey === m.key;
                const left = `${(m.crop_box.x1 / imgW) * 100}%`;
                const top = `${(m.crop_box.y1 / imgH) * 100}%`;
                const width = `${((m.crop_box.x2 - m.crop_box.x1) / imgW) * 100}%`;
                const height = `${((m.crop_box.y2 - m.crop_box.y1) / imgH) * 100}%`;
                return (
                  <button
                    key={m.key}
                    type="button"
                    onClick={() => setSelectedKey(m.key)}
                    style={{ left, top, width, height }}
                    className={`absolute border-2 rounded-md transition cursor-pointer ${
                      isSelected
                        ? "border-[#F26430] bg-[#F26430]/15 shadow-lg"
                        : m.is_primary
                          ? "border-[#2DD4BF] bg-[#2DD4BF]/10"
                          : "border-[#F0A500]/80 bg-[#F0A500]/8 hover:border-[#F26430]"
                    }`}
                  >
                    <span
                      className={`absolute -top-2.5 -left-1 px-1.5 py-0.5 rounded text-[10px] font-bold leading-none ${
                        isSelected
                          ? "bg-[#F26430] text-[#141311]"
                          : m.is_primary
                            ? "bg-[#2DD4BF] text-[#141311]"
                            : "bg-[#F0A500] text-[#141311]"
                      }`}
                    >
                      #{idx + 1} {m.name}
                    </span>
                  </button>
                );
              })}
            </div>
            <div className="flex items-center justify-between text-[11px] text-[#A8A095]">
              <span>
                {members.length} member{members.length === 1 ? "" : "s"} selected
              </span>
              <button
                type="button"
                onClick={handleAddManual}
                disabled={saving || members.length >= 16}
                className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] font-semibold inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
              >
                <Plus className="w-3 h-3 text-[#2DD4BF]" /> Add Member Box
              </button>
            </div>
          </div>

          {/* Member tagging list */}
          <div className="lg:col-span-5 space-y-3">
            {members.length === 0 ? (
              <div className="p-6 rounded-xl border border-dashed border-[#38342E] bg-[#12110F] text-center text-xs text-[#A8A095]">
                No members yet. Click &ldquo;Add Member Box&rdquo; to mark each performer in the
                photo.
              </div>
            ) : (
              members.map((m, idx) => {
                const isSelected = selectedKey === m.key;
                return (
                  <div
                    key={m.key}
                    onClick={() => setSelectedKey(m.key)}
                    className={`p-3 rounded-xl border transition space-y-2.5 ${
                      isSelected
                        ? "bg-[#24211D] border-[#F26430]/70"
                        : "bg-[#151412] border-[#2E2B26]"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="w-5 h-5 rounded-full bg-[#2DD4BF]/20 text-[#2DD4BF] text-[11px] font-bold inline-flex items-center justify-center">
                          {idx + 1}
                        </span>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleSetPrimary(m.key);
                          }}
                          className={`px-2 py-0.5 rounded-full text-[10px] font-semibold inline-flex items-center gap-1 cursor-pointer ${
                            m.is_primary
                              ? "bg-[#2DD4BF]/20 text-[#6CE5D7] border border-[#2DD4BF]/40"
                              : "bg-[#26231F] text-[#A8A095] hover:text-[#E6DFD3]"
                          }`}
                        >
                          <Star className="w-2.5 h-2.5" />
                          {m.is_primary ? "Primary / Lead" : "Set Primary"}
                        </button>
                      </div>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleRemove(m.key);
                        }}
                        title="Remove member"
                        className="p-1 rounded text-[#A8A095] hover:text-[#F6A6A1] hover:bg-[#E5534B]/15 cursor-pointer"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="block text-[10px] text-[#A8A095] mb-1">
                          Role / Label
                        </label>
                        <input
                          type="text"
                          list={`role-presets-${m.key}`}
                          value={m.name}
                          onChange={(e) => handleRoleChange(m.key, e.target.value)}
                          placeholder="e.g. Lead Singer, Alto"
                          className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6]"
                        />
                        <datalist id={`role-presets-${m.key}`}>
                          {ROLE_PRESETS.map((preset) => (
                            <option key={preset} value={preset} />
                          ))}
                        </datalist>
                      </div>
                      <div>
                        <label className="block text-[10px] text-[#A8A095] mb-1">
                          Character ID
                        </label>
                        <input
                          type="text"
                          value={m.id}
                          onChange={(e) => handleIdChange(m.key, e.target.value)}
                          placeholder="lead_singer"
                          className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs font-mono text-[#E6DFD3]"
                        />
                      </div>
                    </div>

                    {isSelected && (
                      <div className="pt-1 border-t border-[#2E2B26] grid grid-cols-2 gap-x-3 gap-y-1.5 text-[10px] text-[#A8A095]">
                        <label className="flex items-center justify-between gap-2">
                          <span>Left</span>
                          <input
                            type="range"
                            min={0}
                            max={95}
                            value={Math.round((m.crop_box.x1 / imgW) * 100)}
                            onChange={(e) => handleCropShift(m.key, "x1", Number(e.target.value))}
                            className="w-24 accent-[#F26430]"
                          />
                        </label>
                        <label className="flex items-center justify-between gap-2">
                          <span>Right</span>
                          <input
                            type="range"
                            min={5}
                            max={100}
                            value={Math.round((m.crop_box.x2 / imgW) * 100)}
                            onChange={(e) => handleCropShift(m.key, "x2", Number(e.target.value))}
                            className="w-24 accent-[#F26430]"
                          />
                        </label>
                        <label className="flex items-center justify-between gap-2">
                          <span>Top</span>
                          <input
                            type="range"
                            min={0}
                            max={95}
                            value={Math.round((m.crop_box.y1 / imgH) * 100)}
                            onChange={(e) => handleCropShift(m.key, "y1", Number(e.target.value))}
                            className="w-24 accent-[#F26430]"
                          />
                        </label>
                        <label className="flex items-center justify-between gap-2">
                          <span>Bottom</span>
                          <input
                            type="range"
                            min={5}
                            max={100}
                            value={Math.round((m.crop_box.y2 / imgH) * 100)}
                            onChange={(e) => handleCropShift(m.key, "y2", Number(e.target.value))}
                            className="w-24 accent-[#F26430]"
                          />
                        </label>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="px-5 py-3.5 border-t border-[#2E2B26] flex flex-wrap items-center justify-between gap-3 bg-[#171512]">
          <div className="text-xs text-[#F6A6A1]">{error || ""}</div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={saving}
              onClick={onClose}
              className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold cursor-pointer disabled:opacity-50"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={saving || members.length === 0}
              onClick={handleCommit}
              className="px-4 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Check className="w-3.5 h-3.5" />
              {saving
                ? "Cropping & Locking..."
                : `Lock ${members.length} Member${members.length === 1 ? "" : "s"}`}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
