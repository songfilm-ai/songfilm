// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import { Check, Loader2, X } from "lucide-react";
import { api, projectFileUrl } from "../api";
import type { ProjectDetail } from "../types";

export interface MoodboardListProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail) => void;
  onError?: (message: string) => void;
  compact?: boolean;
}

export const MoodboardList: React.FC<MoodboardListProps> = ({
  project,
  onUpdated,
  onError,
  compact = false,
}) => {
  const styleRefs = project.inputs.style_references ?? [];
  const serverDescriptions = project.inputs.style_reference_descriptions ?? {};

  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [savingPath, setSavingPath] = useState<string | null>(null);
  const [savedPath, setSavedPath] = useState<string | null>(null);
  const [deletingPath, setDeletingPath] = useState<string | null>(null);
  const [previewPath, setPreviewPath] = useState<string | null>(null);

  useEffect(() => {
    setDrafts((prev) => {
      const next: Record<string, string> = {};
      for (const refPath of styleRefs) {
        next[refPath] =
          refPath in prev && prev[refPath] !== (serverDescriptions[refPath] ?? "")
            ? prev[refPath]
            : (serverDescriptions[refPath] ?? "");
      }
      return next;
    });
    // Re-sync when project or its uploaded refs/descriptions change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id, project.updated_at]);

  useEffect(() => {
    setPreviewPath(null);
  }, [project.id]);

  useEffect(() => {
    if (previewPath && !styleRefs.includes(previewPath)) {
      setPreviewPath(null);
    }
  }, [previewPath, styleRefs]);

  useEffect(() => {
    if (!previewPath) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPreviewPath(null);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [previewPath]);

  if (styleRefs.length === 0) return null;

  const saveDescription = async (refPath: string) => {
    const filename = refPath.split("/").pop();
    if (!filename) return;
    const draftValue = (drafts[refPath] ?? "").trim();
    const serverValue = (serverDescriptions[refPath] ?? "").trim();
    if (draftValue === serverValue) return;

    setSavingPath(refPath);
    try {
      const updated = await api.updateStyleReferenceDescription(project.id, filename, draftValue);
      onUpdated(updated);
      setSavedPath(refPath);
      window.setTimeout(() => {
        setSavedPath((cur) => (cur === refPath ? null : cur));
      }, 2000);
    } catch (err) {
      onError?.(err instanceof Error ? err.message : "Failed to save image description");
    } finally {
      setSavingPath(null);
    }
  };

  const handleDelete = async (refPath: string) => {
    const filename = refPath.split("/").pop();
    if (!filename) return;
    setDeletingPath(refPath);
    try {
      const updated = await api.deleteStyleReference(project.id, filename);
      setPreviewPath((cur) => (cur === refPath ? null : cur));
      onUpdated(updated);
    } catch (err) {
      onError?.(err instanceof Error ? err.message : "Failed to remove style reference");
    } finally {
      setDeletingPath(null);
    }
  };

  return (
    <div className="space-y-2.5">
      {styleRefs.map((refPath, idx) => {
        const draftValue = drafts[refPath] ?? serverDescriptions[refPath] ?? "";
        const serverValue = serverDescriptions[refPath] ?? "";
        const isDirty = draftValue.trim() !== serverValue.trim();
        const isSaving = savingPath === refPath;
        const isSaved = savedPath === refPath && !isDirty;

        return (
          <div
            key={refPath}
            className="flex flex-col sm:flex-row gap-3 p-2.5 rounded-xl bg-[#1D1B18] border border-[#2E2B26]"
          >
            <div
              className={`relative shrink-0 rounded-lg overflow-hidden border border-[#3A3630] bg-[#12110F] ${
                compact ? "w-28 h-20" : "w-36 h-24 sm:w-40 sm:h-24"
              }`}
            >
              <button
                type="button"
                onClick={() => setPreviewPath(refPath)}
                title="Click to enlarge reference image"
                className="w-full h-full block cursor-zoom-in focus:outline-none focus:ring-2 focus:ring-[#F0A500]"
              >
                <img
                  src={projectFileUrl(project.id, refPath, project.updated_at)}
                  alt={`Moodboard image ${idx + 1}`}
                  className="w-full h-full object-contain"
                />
              </button>
              <span className="absolute bottom-1 left-1 px-1.5 py-0.5 rounded bg-black/75 text-[10px] font-semibold text-[#F4EFE6] pointer-events-none">
                Image {idx + 1}
              </span>
              <button
                type="button"
                aria-label={`Remove moodboard image ${idx + 1}`}
                title="Remove image"
                disabled={deletingPath === refPath}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => void handleDelete(refPath)}
                className="absolute top-1 right-1 p-1 rounded-full bg-black/75 hover:bg-[#E5534B] text-white transition cursor-pointer disabled:opacity-50"
              >
                <X className="w-3 h-3" />
              </button>
            </div>

            <div className="flex-1 min-w-0 flex flex-col gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-semibold text-[#E6DFD3]">
                  Image {idx + 1} Description{" "}
                  <span className="font-normal text-[#8E877D]">(optional — guides the AI)</span>
                </span>
                <div className="flex items-center gap-1.5 text-[10px]">
                  {isSaving && (
                    <span className="inline-flex items-center gap-1 text-[#60A5FA]">
                      <Loader2 className="w-3 h-3 animate-spin" /> Saving...
                    </span>
                  )}
                  {isSaved && (
                    <span className="inline-flex items-center gap-0.5 text-[#2DD4BF]">
                      <Check className="w-3 h-3" /> Saved
                    </span>
                  )}
                  {isDirty && !isSaving && (
                    <button
                      type="button"
                      onClick={() => void saveDescription(refPath)}
                      className="px-2 py-0.5 rounded-md bg-[#F26430] hover:bg-[#FF7847] text-[#141311] font-bold cursor-pointer transition"
                    >
                      Save
                    </button>
                  )}
                </div>
              </div>
              <textarea
                rows={compact ? 2 : 3}
                maxLength={2000}
                value={draftValue}
                onChange={(e) =>
                  setDrafts((prev) => ({
                    ...prev,
                    [refPath]: e.target.value,
                  }))
                }
                onBlur={() => void saveDescription(refPath)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    void saveDescription(refPath);
                  }
                }}
                placeholder={
                  idx === 0
                    ? "e.g. Lead performer portrait — close-up framing, moody rim lighting, minimalist dark studio"
                    : "Describe what this image represents (setting, character, mood, lighting, or song section)..."
                }
                className="w-full px-2.5 py-2 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#F4EFE6] placeholder-[#6E685F] leading-relaxed resize-y focus:outline-none focus:border-[#2DD4BF]"
              />
            </div>
          </div>
        );
      })}

      {previewPath && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Reference image preview"
          onClick={() => setPreviewPath(null)}
          className="fixed inset-0 z-50 bg-black/85 backdrop-blur-sm flex items-center justify-center p-4"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="relative max-w-4xl max-h-[88vh] flex flex-col items-center gap-2"
          >
            <button
              type="button"
              aria-label="Close image preview"
              onClick={() => setPreviewPath(null)}
              className="absolute -top-3 -right-3 p-1.5 rounded-full bg-[#1D1B18] border border-[#3A3630] text-[#F4EFE6] hover:bg-[#2E2B26] cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
            <img
              src={projectFileUrl(project.id, previewPath, project.updated_at)}
              alt="Enlarged style reference"
              className="max-w-full max-h-[82vh] object-contain rounded-xl border border-[#3A3630] bg-[#12110F]"
            />
          </div>
        </div>
      )}
    </div>
  );
};
