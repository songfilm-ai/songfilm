// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useState } from "react";
import { Plus, Folder, Trash2, Sparkles, X, Disc3, Music2 } from "lucide-react";
import type { ProjectMode, ProjectSummary } from "../types";

interface ProjectSidebarProps {
  projects: ProjectSummary[];
  selectedId: string | null;
  showCreateModal: boolean;
  onShowCreateModalChange: (open: boolean) => void;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
  allowDemoMode?: boolean;
  defaultDemoMode?: boolean;
  topSlot?: React.ReactNode;
  bottomSlot?: React.ReactNode;
  onSelect: (projectId: string) => void;
  onCreate: (data: {
    title: string;
    music_style: string;
    director_guidance: string;
    demo_mode: boolean;
    mode?: ProjectMode;
  }) => Promise<void>;
  onDelete: (projectId: string) => Promise<void>;
}

const STAGE_BADGE: Record<string, { label: string; color: string }> = {
  inputs: { label: "Inputs", color: "bg-slate-800 text-slate-300" },
  prompts_review: { label: "Review Prompts", color: "bg-indigo-500/20 text-indigo-300" },
  stills_review: { label: "Review Stills", color: "bg-amber-500/20 text-amber-300" },
  video_prompts_review: { label: "Video Prompts", color: "bg-fuchsia-500/20 text-fuchsia-300" },
  videos_review: { label: "Review Clips", color: "bg-cyan-500/20 text-cyan-300" },
  assembled: { label: "Completed", color: "bg-emerald-500/20 text-emerald-300" },
};

export const ProjectSidebar: React.FC<ProjectSidebarProps> = ({
  projects,
  selectedId,
  showCreateModal,
  onShowCreateModalChange,
  mobileOpen = false,
  onCloseMobile,
  allowDemoMode = true,
  defaultDemoMode = true,
  topSlot,
  bottomSlot,
  onSelect,
  onCreate,
  onDelete,
}) => {
  const initialDemoMode = allowDemoMode ? defaultDemoMode : false;
  const [title, setTitle] = useState("");
  const [musicStyle, setMusicStyle] = useState("");
  const [guidance, setGuidance] = useState("");
  const [projectMode, setProjectMode] = useState<ProjectMode>("standard");
  const [demoMode, setDemoMode] = useState(initialDemoMode);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<ProjectSummary | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  useEffect(() => {
    setDemoMode(allowDemoMode ? defaultDemoMode : false);
  }, [allowDemoMode, defaultDemoMode]);

  const handleConfirmDelete = async () => {
    if (!pendingDelete) return;
    setDeleteError(null);
    setDeleting(true);
    try {
      await onDelete(pendingDelete.id);
      setPendingDelete(null);
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Failed to delete project");
    } finally {
      setDeleting(false);
    }
  };

  const resetAndClose = () => {
    setTitle("");
    setMusicStyle("");
    setGuidance("");
    setProjectMode("standard");
    setDemoMode(allowDemoMode ? defaultDemoMode : false);
    setCreateError(null);
    onShowCreateModalChange(false);
  };

  useEffect(() => {
    if (!showCreateModal && !pendingDelete) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (pendingDelete && !deleting) {
        setDeleteError(null);
        setPendingDelete(null);
      } else if (showCreateModal && !creating) {
        setTitle("");
        setMusicStyle("");
        setGuidance("");
        setProjectMode("standard");
        setDemoMode(allowDemoMode ? defaultDemoMode : false);
        setCreateError(null);
        onShowCreateModalChange(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    showCreateModal,
    pendingDelete,
    deleting,
    creating,
    allowDemoMode,
    defaultDemoMode,
    onShowCreateModalChange,
  ]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    setCreateError(null);
    setCreating(true);
    try {
      await onCreate({
        title: title.trim(),
        music_style: musicStyle.trim(),
        director_guidance: guidance.trim(),
        demo_mode: allowDemoMode ? demoMode : false,
        mode: projectMode,
      });
      resetAndClose();
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Failed to create project");
    } finally {
      setCreating(false);
    }
  };

  return (
    <>
      {mobileOpen && (
        <div
          className="fixed inset-0 bg-black/60 backdrop-blur-xs z-30 md:hidden"
          onClick={onCloseMobile}
          aria-hidden="true"
        />
      )}
      <aside
        className={`fixed inset-y-0 left-0 z-40 w-72 max-w-[85vw] bg-slate-900 border-r border-slate-800 flex flex-col shrink-0 transition-transform duration-200 md:static md:z-auto md:w-64 md:bg-slate-900/60 md:translate-x-0 ${
          mobileOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="p-4 border-b border-slate-800 flex items-center justify-between gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Productions ({projects.length})
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                onCloseMobile?.();
                onShowCreateModalChange(true);
              }}
              className="px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium flex items-center gap-1 transition cursor-pointer shadow"
            >
              <Plus className="w-3.5 h-3.5" /> New
            </button>
            {onCloseMobile && (
              <button
                type="button"
                onClick={onCloseMobile}
                aria-label="Close projects menu"
                className="md:hidden p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            )}
          </div>
        </div>

        {topSlot && <div className="p-3 border-b border-slate-800">{topSlot}</div>}

      <div className="flex-1 overflow-y-auto p-3 space-y-1.5">
        {projects.length === 0 ? (
          <div className="text-center py-10 px-3">
            <Sparkles className="w-7 h-7 text-slate-600 mx-auto mb-2" />
            <p className="text-xs text-slate-400 mb-3">
              No music video projects yet. Start your first production!
            </p>
            <button
              type="button"
              onClick={() => onShowCreateModalChange(true)}
              className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium transition cursor-pointer"
            >
              + Create Project
            </button>
          </div>
        ) : (
          projects.map((p) => {
            const active = p.id === selectedId;
            const badge = STAGE_BADGE[p.stage] || STAGE_BADGE.inputs;
            return (
              <div
                key={p.id}
                onClick={() => {
                  onSelect(p.id);
                  onCloseMobile?.();
                }}
                className={`group p-3 rounded-xl border transition cursor-pointer flex items-start justify-between gap-2 ${
                  active
                    ? "bg-indigo-600/15 border-indigo-500/40 text-white"
                    : "bg-slate-950/40 border-slate-800/70 text-slate-300 hover:bg-slate-800/50"
                }`}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <Folder
                      className={`w-3.5 h-3.5 shrink-0 ${
                        active ? "text-indigo-400" : "text-slate-500"
                      }`}
                    />
                    <span className="text-xs font-semibold truncate">{p.title}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 mt-2">
                    <span className={`text-[10px] px-2 py-0.5 rounded-full font-medium ${badge.color}`}>
                      {badge.label}
                    </span>
                    {p.mode === "mix" && (
                      <span className="text-[10px] px-2 py-0.5 rounded-full font-medium bg-violet-500/20 text-violet-300 border border-violet-500/30">
                        Mix{p.chapter_count ? ` · ${p.chapter_count} ch` : ""}
                      </span>
                    )}
                    {(p.final_render_status === "queued" || p.final_render_status === "running") && (
                      <span className="text-[10px] px-2 py-0.5 rounded-full font-medium bg-amber-500/20 text-amber-300 animate-pulse">
                        Rendering HD…
                      </span>
                    )}
                    {p.final_render_status === "completed" && (
                      <span className="text-[10px] px-2 py-0.5 rounded-full font-medium bg-emerald-500/20 text-emerald-300">
                        HD Ready
                      </span>
                    )}
                    {p.final_render_status === "failed" && (
                      <span className="text-[10px] px-2 py-0.5 rounded-full font-medium bg-rose-500/20 text-rose-300">
                        Render Failed
                      </span>
                    )}
                    {p.shot_count > 0 && (
                      <span className="text-[10px] text-slate-500">
                        {p.shot_count} {p.mode === "mix" ? "loops" : p.shot_count === 1 ? "shot" : "shots"}
                      </span>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  title="Delete project"
                  onClick={(e) => {
                    e.stopPropagation();
                    setPendingDelete(p);
                  }}
                  className="opacity-0 group-hover:opacity-100 p-1 rounded text-slate-500 hover:text-rose-400 transition cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            );
          })
        )}
      </div>
        {bottomSlot && <div className="p-3 border-t border-slate-800">{bottomSlot}</div>}
      </aside>

      {showCreateModal && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="New Music Video Project"
          className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4 z-50"
        >
          <div className="bg-slate-900 border border-slate-800 rounded-2xl max-w-md w-full p-6 shadow-2xl">
            <h2 className="text-base font-bold text-white mb-1">New Music Video Project</h2>
            <p className="text-xs text-slate-400 mb-4">
              Initialize a new mvdirector workspace folder and configuration.
            </p>
            {createError && (
              <div className="mb-3 p-2.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">
                {createError}
              </div>
            )}
            <form onSubmit={handleCreate} className="space-y-4">
              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1.5">
                  Project Mode
                </label>
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => setProjectMode("standard")}
                    className={`p-2.5 rounded-xl border text-left transition cursor-pointer ${
                      projectMode === "standard"
                        ? "bg-indigo-600/20 border-indigo-500 text-white"
                        : "bg-slate-950 border-slate-800 text-slate-400 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center gap-1.5 text-xs font-semibold">
                      <Music2 className="w-3.5 h-3.5 text-indigo-400" />
                      Standard Song
                    </div>
                    <div className="text-[10px] text-slate-400 mt-0.5">
                      Single song with vocals, lip-sync &amp; lyrics
                    </div>
                  </button>
                  <button
                    type="button"
                    onClick={() => setProjectMode("mix")}
                    className={`p-2.5 rounded-xl border text-left transition cursor-pointer ${
                      projectMode === "mix"
                        ? "bg-violet-600/20 border-violet-500 text-white"
                        : "bg-slate-950 border-slate-800 text-slate-400 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center gap-1.5 text-xs font-semibold">
                      <Disc3 className="w-3.5 h-3.5 text-violet-400" />
                      Long-Form Mix
                    </div>
                    <div className="text-[10px] text-slate-400 mt-0.5">
                      DJ set / album mix with chapters, loops &amp; HUD
                    </div>
                  </button>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1">
                  {projectMode === "mix" ? "Mix / Set Title" : "Song Title"}
                </label>
                <input
                  type="text"
                  required
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder={projectMode === "mix" ? "e.g. Midnight Horizon Mix" : "e.g. Electric Horizon"}
                  className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-sm text-white focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1">
                  Initial Music Style
                </label>
                <input
                  type="text"
                  value={musicStyle}
                  onChange={(e) => setMusicStyle(e.target.value)}
                  placeholder="e.g. Cinematic synthwave pop, 120 BPM"
                  className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white focus:outline-none focus:border-indigo-500"
                />
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-300 mb-1">
                  Director Visual Guidance
                </label>
                <textarea
                  rows={2}
                  value={guidance}
                  onChange={(e) => setGuidance(e.target.value)}
                  placeholder="e.g. Anamorphic 35mm film look, neon rain reflections, moody teal and amber lighting"
                  className="w-full px-3 py-2 bg-slate-950 border border-slate-800 rounded-xl text-xs text-white focus:outline-none focus:border-indigo-500"
                />
              </div>

              {allowDemoMode && (
                <label className="flex items-center gap-2.5 p-3 rounded-xl bg-slate-950 border border-slate-800 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={demoMode}
                    onChange={(e) => setDemoMode(e.target.checked)}
                    className="rounded border-slate-700 text-indigo-600 focus:ring-indigo-500"
                  />
                  <div>
                    <div className="text-xs font-semibold text-slate-200">
                      Enable Local Demo Engine (Recommended for local testing)
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Uses in-memory ComfyUI simulation &amp; rule planner when no GPU pod is attached.
                    </div>
                  </div>
                </label>
              )}

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={resetAndClose}
                  className="px-4 py-2 rounded-xl text-xs font-medium text-slate-400 hover:text-white cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={creating || !title.trim()}
                  className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold shadow cursor-pointer disabled:opacity-50"
                >
                  {creating ? "Creating..." : "Create Project"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
      {pendingDelete && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Delete Project"
          className="fixed inset-0 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4 z-50"
        >
          <div className="bg-slate-900 border border-slate-800 rounded-2xl max-w-sm w-full p-6 shadow-2xl space-y-4">
            <div>
              <h2 className="text-base font-bold text-white">Delete Project?</h2>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                This will permanently delete{" "}
                <span className="font-semibold text-white">{pendingDelete.title}</span> and all of
                its uploaded audio, stills, video clips, and assembled renders.
              </p>
            </div>
            {deleteError && (
              <div className="p-2.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-300 text-xs">
                {deleteError}
              </div>
            )}
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                disabled={deleting}
                onClick={() => {
                  setDeleteError(null);
                  setPendingDelete(null);
                }}
                className="px-4 py-2 rounded-xl text-xs font-medium text-slate-400 hover:text-white cursor-pointer disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deleting}
                onClick={handleConfirmDelete}
                className="px-4 py-2 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-semibold shadow cursor-pointer disabled:opacity-50"
              >
                {deleting ? "Deleting..." : "Delete Project"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
};
