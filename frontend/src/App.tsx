// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bell, X } from "lucide-react";
import { api } from "./api";
import { AutopilotMonitor } from "./components/AutopilotMonitor";
import { BlueprintView } from "./components/BlueprintView";
import { CastAndWorldView } from "./components/CastAndWorldView";
import { CinemaReviewDesk } from "./components/CinemaReviewDesk";
import { CoDirectorPanel } from "./components/CoDirectorPanel";
import { DropStartView } from "./components/DropStartView";
import { Header, type StudioStep, type StudioWorkspace } from "./components/Header";
import { AudioMixStudio, type MixWizardStep } from "./components/mix/AudioMixStudio";
import { PreviewModeNotice } from "./components/PreviewModeNotice";
import { SettingsModal } from "./components/SettingsModal";
import { StepGuide } from "./components/StepGuide";
import { StageAssemble } from "./components/StageAssemble";
import { notifyRenderFinished } from "./lib/notifications";
import { stepGuide } from "./lib/stepGuide";
import { mergeStudioConfig, useStudioConfig, type StudioConfig } from "./studio";
import type {
  EngineSettingsUpdate,
  PipelineSettingsUpdate,
  ProjectDetail,
  ProjectStage,
  ProjectSummary,
} from "./types";

export interface AppProps {
  config?: StudioConfig;
}

const STEP_ORDER: Record<StudioStep, number> = {
  inputs: 0,
  prompts: 1,
  cast: 2,
  stills: 2,
  videos: 3,
  assemble: 4,
};

function stageToStep(stage: ProjectStage): StudioStep {
  switch (stage) {
    case "inputs":
      return "inputs";
    case "prompts_review":
      return "prompts";
    case "stills_review":
      return "stills";
    case "video_prompts_review":
    case "videos_review":
      return "videos";
    case "assembled":
      return "assemble";
    default:
      return "inputs";
  }
}

function maxUnlockedStep(project: ProjectDetail): StudioStep {
  const fromStage = stageToStep(project.stage);
  const shots = project.manifest?.shots ?? [];
  const hasShots = shots.length > 0;
  const usesStillsOnly =
    (project.manifest?.mode || project.mode) === "mix" &&
    project.mix_config?.visual_source === "stills";
  const allStillsApproved =
    hasShots && shots.every((s) => project.still_approvals[s.id] === "approved");
  const allVideosApproved =
    allStillsApproved &&
    (usesStillsOnly || shots.every((s) => project.video_approvals[s.id] === "approved"));

  let unlocked: StudioStep = "inputs";
  if (allVideosApproved || allStillsApproved) {
    // Finish opens once the stills are approved: its Rough Cut holds each still where a clip
    // is still missing, so you can check pacing before rendering every clip. Final assembly
    // and the final render stay disabled there until every clip is approved.
    unlocked = "assemble";
  } else if (project.prompts_approved) {
    unlocked = "stills";
  } else if (project.manifest) {
    unlocked = "prompts";
  }

  return STEP_ORDER[unlocked] > STEP_ORDER[fromStage] ? unlocked : fromStage;
}

export const App: React.FC<AppProps> = ({ config }) => {
  const parentStudioConfig = useStudioConfig();
  const studio = useMemo(
    () => mergeStudioConfig(parentStudioConfig, config),
    [parentStudioConfig, config]
  );
  const defaultDocumentTitle = `${studio.brandName} — AI Music Video Director Studio`;

  const [booting, setBooting] = useState(true);
  const [workspace, setWorkspace] = useState<StudioWorkspace>("video");
  const [mixStep, setMixStep] = useState<MixWizardStep>(1);
  const [mixHistoryOpen, setMixHistoryOpen] = useState(false);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [activeProject, setActiveProject] = useState<ProjectDetail | null>(null);
  const [activeStep, setActiveStep] = useState<StudioStep>("inputs");
  const [showAutopilotView, setShowAutopilotView] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsVersion, setSettingsVersion] = useState(0);
  const [coDirectorOpen, setCoDirectorOpen] = useState(false);
  const [focusedShotId, setFocusedShotId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [renderBanner, setRenderBanner] = useState<{
    projectId: string;
    title: string;
    resolution: string;
    status: "completed" | "failed";
    error?: string | null;
  } | null>(null);
  const selectReqIdRef = useRef(0);
  const activeProjectIdRef = useRef<string | null>(null);
  const activeProjectRef = useRef<ProjectDetail | null>(null);
  const prevRenderRef = useRef<{ projectId: string; status: string | null }>({
    projectId: "",
    status: null,
  });
  const mainScrollRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    activeProjectIdRef.current = activeProject?.id ?? null;
    activeProjectRef.current = activeProject;
  }, [activeProject]);

  useEffect(() => {
    mainScrollRef.current?.scrollTo({ top: 0 });
  }, [workspace, mixStep, activeStep, activeProject?.id]);

  // Notify enterprise host when the active project or stage changes (e.g. GPU pool pre-warming).
  const onStageChange = studio.onStageChange;
  useEffect(() => {
    if (!activeProject?.id || !onStageChange || !activeProjectRef.current) {
      return;
    }
    onStageChange(activeProjectRef.current, activeStep);
  }, [activeProject?.id, activeStep, onStageChange]);

  const openCoDirectorForShot = useCallback((shotId: string) => {
    setFocusedShotId(shotId);
    setCoDirectorOpen(true);
  }, []);

  const refreshProjectsList = useCallback(async () => {
    const list = await api.listProjects();
    setProjects(list);
    return list;
  }, []);

  // The sidebar list is secondary to the operation that just succeeded: a failed refresh must
  // not turn a successful create/save into an error, so it is reported separately.
  const refreshSidebar = useCallback(async () => {
    try {
      await refreshProjectsList();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not refresh the project list");
    }
  }, [refreshProjectsList]);

  // Poll the active project while an offline final render or Autopilot job is in flight.
  const activeRenderStatus = activeProject?.final_render?.status ?? null;
  const activeAutopilotStatus = activeProject?.autopilot?.status ?? null;
  const activeProjectId = activeProject?.id ?? null;

  useEffect(() => {
    const renderActive = activeRenderStatus === "queued" || activeRenderStatus === "running";
    const autopilotActive =
      activeAutopilotStatus === "queued" || activeAutopilotStatus === "running";
    if (!activeProjectId || (!renderActive && !autopilotActive)) {
      return;
    }
    let canceled = false;
    let timer: number | null = null;
    const delayMs = autopilotActive ? 1500 : 3000;
    const poll = async () => {
      try {
        const latest = await api.getProject(activeProjectId);
        if (canceled || activeProjectIdRef.current !== activeProjectId) return;
        setActiveProject(latest);
        if (
          latest.final_render?.status === "completed" ||
          latest.final_render?.status === "failed" ||
          latest.autopilot?.status === "completed" ||
          latest.autopilot?.status === "failed" ||
          latest.autopilot?.status === "paused"
        ) {
          refreshSidebar();
        }
      } catch {
        // Ignore transient polling errors while background job is running.
      } finally {
        if (!canceled) {
          timer = window.setTimeout(() => void poll(), delayMs);
        }
      }
    };
    timer = window.setTimeout(() => void poll(), delayMs);
    return () => {
      canceled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [activeProjectId, activeRenderStatus, activeAutopilotStatus, refreshSidebar]);

  // Optional live subscription seam (e.g. SSE / WebSocket backed by Redis Pub/Sub).
  const subscribeToProject = studio.subscribeToProject;
  useEffect(() => {
    if (!activeProjectId || !subscribeToProject) {
      return;
    }
    let disposed = false;
    const unsubscribe = subscribeToProject(activeProjectId, {
      onProjectUpdated: (detail) => {
        if (disposed || activeProjectIdRef.current !== detail.id) return;
        setActiveProject(detail);
        void refreshSidebar();
      },
      onRefreshRequested: () => {
        if (disposed || activeProjectIdRef.current !== activeProjectId) return;
        void api
          .getProject(activeProjectId)
          .then((latest) => {
            if (disposed || activeProjectIdRef.current !== activeProjectId) return;
            setActiveProject(latest);
            void refreshSidebar();
          })
          .catch(() => {
            // Ignore transient refresh failures triggered by live subscriptions.
          });
      },
    });
    return () => {
      disposed = true;
      if (typeof unsubscribe === "function") {
        unsubscribe();
      }
    };
  }, [activeProjectId, subscribeToProject, refreshSidebar]);

  // Update browser tab title and fire standalone notification + chime on render completion.
  useEffect(() => {
    const job = activeProject?.final_render ?? null;
    const currProjectId = activeProject?.id ?? "";
    const currStatus = job?.status ?? null;
    const prev = prevRenderRef.current;

    if (
      prev.projectId === currProjectId &&
      (prev.status === "queued" || prev.status === "running") &&
      (currStatus === "completed" || currStatus === "failed") &&
      job &&
      activeProject
    ) {
      notifyRenderFinished(activeProject.title, job.resolution, currStatus, job.error);
      setRenderBanner({
        projectId: activeProject.id,
        title: activeProject.title,
        resolution: job.resolution,
        status: currStatus,
        error: job.error,
      });
      document.title =
        currStatus === "completed"
          ? `✓ ${job.resolution} Ready — ${studio.brandName}`
          : `⚠ Render Failed — ${studio.brandName}`;
    } else if (job && (currStatus === "queued" || currStatus === "running")) {
      document.title = `⏳ ${job.completed_shots}/${job.total_shots} (${job.resolution}) — ${studio.brandName}`;
    } else {
      document.title = defaultDocumentTitle;
    }

    prevRenderRef.current = { projectId: currProjectId, status: currStatus };
  }, [activeProject, defaultDocumentTitle, studio.brandName]);

  useEffect(() => {
    const resetTitleOnFocus = () => {
      if (activeRenderStatus !== "queued" && activeRenderStatus !== "running") {
        document.title = defaultDocumentTitle;
      }
    };
    window.addEventListener("focus", resetTitleOnFocus);
    return () => {
      window.removeEventListener("focus", resetTitleOnFocus);
      document.title = defaultDocumentTitle;
    };
  }, [activeRenderStatus, defaultDocumentTitle]);

  const selectProject = useCallback(async (projectId: string) => {
    const reqId = ++selectReqIdRef.current;
    setError(null);
    try {
      const detail = await api.getProject(projectId);
      if (reqId !== selectReqIdRef.current) return;
      activeProjectIdRef.current = detail.id;
      setActiveProject(detail);
      setActiveStep(stageToStep(detail.stage));
      setShowAutopilotView(
        detail.autopilot?.status === "queued" || detail.autopilot?.status === "running"
      );
      setFocusedShotId(null);
    } catch (err) {
      if (reqId !== selectReqIdRef.current) return;
      setError(err instanceof Error ? err.message : "Failed to load project");
    }
  }, []);

  useEffect(() => {
    refreshProjectsList()
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : "Failed to connect to SongFilm API");
      })
      .finally(() => {
        setBooting(false);
      });
  }, [refreshProjectsList]);

  const handleStartNewProject = useCallback(() => {
    selectReqIdRef.current += 1;
    activeProjectIdRef.current = null;
    setActiveProject(null);
    setActiveStep("inputs");
    setShowAutopilotView(false);
    setFocusedShotId(null);
    setError(null);
  }, []);

  const handleProjectCreated = useCallback(
    (created: ProjectDetail) => {
      selectReqIdRef.current += 1;
      activeProjectIdRef.current = created.id;
      setActiveProject(created);
      setActiveStep("inputs");
      setShowAutopilotView(false);
      setFocusedShotId(null);
      void refreshSidebar();
    },
    [refreshSidebar]
  );

  const handleDeleteProject = async (projectId: string) => {
    await api.deleteProject(projectId);
    // The delete succeeded; if re-listing fails, fall back to filtering the local list.
    let remaining: ProjectSummary[];
    try {
      remaining = await refreshProjectsList();
    } catch {
      remaining = projects.filter((p) => p.id !== projectId);
      setProjects(remaining);
    }
    if (activeProjectIdRef.current === projectId) {
      handleStartNewProject();
    }
  };

  const handleProjectUpdated = async (
    updated: ProjectDetail,
    advanceStep?: StudioStep
  ) => {
    // Ignore responses for a project the user has since navigated away from.
    if (activeProjectIdRef.current === updated.id) {
      setActiveProject(updated);
      if (advanceStep) {
        setActiveStep(advanceStep);
      } else {
        const maxAllowedStep = maxUnlockedStep(updated);
        setActiveStep((prev) =>
          STEP_ORDER[prev] > STEP_ORDER[maxAllowedStep] ? maxAllowedStep : prev
        );
      }
    }
    await refreshSidebar();
  };

  const handleUpdateEngineSettings = async (data: EngineSettingsUpdate) => {
    if (!activeProject) return;
    const projectId = activeProject.id;
    const updated = await api.updateMode(projectId, data);
    if (activeProjectIdRef.current === projectId) {
      setActiveProject(updated);
    }
    await refreshSidebar();
  };

  const handleMixSentToVideoProject = useCallback(
    async (project: ProjectDetail) => {
      selectReqIdRef.current += 1;
      activeProjectIdRef.current = project.id;
      setActiveProject(project);
      setActiveStep(stageToStep(project.stage));
      setShowAutopilotView(false);
      setFocusedShotId(null);
      setWorkspace("video");
      await refreshSidebar();
    },
    [refreshSidebar]
  );

  const handleRenameProject = async (title: string) => {
    if (!activeProject) return;
    const projectId = activeProject.id;
    setError(null);
    try {
      const updated = await api.renameProject(projectId, title);
      if (activeProjectIdRef.current === projectId) {
        setActiveProject(updated);
      }
      await refreshSidebar();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not rename project");
      throw err;
    }
  };

  const handleUpdatePipelineSettings = async (data: PipelineSettingsUpdate) => {
    if (!activeProject) return;
    const projectId = activeProject.id;
    const updated = await api.updateSettings(projectId, data);
    if (activeProjectIdRef.current === projectId) {
      setActiveProject(updated);
    }
    await refreshSidebar();
  };

  const openSettings = studio.features.showEngineSettings ? () => setSettingsOpen(true) : undefined;
  const activeIsMix = (activeProject?.manifest?.mode || activeProject?.mode) === "mix";
  const activeGuide = activeProject
    ? stepGuide(activeStep, {
        isMix: activeIsMix,
        showCast: activeProject.video_style !== "visual",
        stillsOnly: activeIsMix && activeProject.mix_config?.visual_source === "stills",
      })
    : null;

  if (booting) {
    return (
      <div className="min-h-screen bg-[#12110F] flex items-center justify-center text-[#A8A095] text-sm">
        Loading {studio.brandName} Studio...
      </div>
    );
  }

  return (
    <div className="h-screen overflow-hidden studio-canvas-bg text-[#F4EFE6] flex flex-col">
      <Header
        workspace={workspace}
        onSelectWorkspace={setWorkspace}
        mixStep={mixStep}
        onSelectMixStep={setMixStep}
        onOpenMixHistory={() => setMixHistoryOpen(true)}
        project={activeProject}
        activeStep={activeStep}
        onSelectStep={(step) => {
          setShowAutopilotView(false);
          setActiveStep(step);
        }}
        onNewProject={handleStartNewProject}
        onRenameProject={handleRenameProject}
        onOpenSettings={() => setSettingsOpen(true)}
        coDirectorOpen={coDirectorOpen}
        onToggleCoDirector={() => setCoDirectorOpen((prev) => !prev)}
        onToggleMobileSidebar={handleStartNewProject}
        brandName={studio.brandName}
        brandSubtitle={studio.brandSubtitle}
        showEngineSettings={studio.features.showEngineSettings}
        rightSlot={studio.slots.headerRight}
      />

      <div className="flex-1 flex min-h-0">
        <main ref={mainScrollRef} className="flex-1 min-w-0 overflow-y-auto overflow-x-hidden p-3 sm:p-6">
          {studio.slots.topBanner && (
            <div className="max-w-5xl mx-auto mb-4">{studio.slots.topBanner}</div>
          )}
          <div className={workspace === "mix" ? "" : "hidden"}>
            <AudioMixStudio
              activeStep={mixStep}
              onStepChange={setMixStep}
              historyOpen={mixHistoryOpen}
              onHistoryOpenChange={setMixHistoryOpen}
              projects={projects}
              onSentToVideoProject={(proj) => {
                void handleMixSentToVideoProject(proj);
              }}
            />
          </div>

          {workspace === "video" && (
            <>
              {activeProject && studio.slots.projectBanner && (
                <div className="max-w-5xl mx-auto mb-4">
                  {studio.slots.projectBanner(activeProject)}
                </div>
              )}
              {renderBanner && (
                <div
                  className={`max-w-5xl mx-auto mb-4 p-4 rounded-xl border flex flex-wrap items-center justify-between gap-3 text-xs ${
                    renderBanner.status === "completed"
                      ? "bg-[#1FB6A6]/12 border-[#1FB6A6]/35 text-[#8EECE1]"
                      : "bg-[#E5534B]/12 border-[#E5534B]/35 text-[#F6A6A1]"
                  }`}
                >
                  <div className="flex items-center gap-2.5">
                    <Bell className="w-4 h-4 shrink-0" />
                    <span>
                      {renderBanner.status === "completed"
                        ? `${renderBanner.title} (${renderBanner.resolution}) finished rendering offline and is ready to watch or download.`
                        : `${renderBanner.title} (${renderBanner.resolution}) offline render failed: ${renderBanner.error || "Unknown error"}`}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    {renderBanner.status === "completed" &&
                      (renderBanner.projectId !== activeProject?.id || activeStep !== "assemble") && (
                        <button
                          type="button"
                          onClick={() => {
                            if (renderBanner.projectId !== activeProject?.id) {
                              void selectProject(renderBanner.projectId);
                            } else {
                              setActiveStep("assemble");
                            }
                            setRenderBanner(null);
                          }}
                          className="px-3 py-1.5 rounded-lg bg-[#1FB6A6] hover:bg-[#25CCBA] text-[#141311] font-bold cursor-pointer transition"
                        >
                          View Final Master
                        </button>
                      )}
                    <button
                      type="button"
                      aria-label="Dismiss render notification"
                      onClick={() => setRenderBanner(null)}
                      className="p-1 rounded hover:bg-white/10 cursor-pointer"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>
                </div>
              )}
              {error && (
                <div className="max-w-5xl mx-auto mb-4 p-4 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
                  {error}
                </div>
              )}

              {!activeProject || (activeStep === "inputs" && !showAutopilotView) ? (
                <DropStartView
                  project={activeProject}
                  projects={projects}
                  defaultDemoMode={studio.features.defaultDemoMode}
                  onSelectProject={selectProject}
                  onDeleteProject={handleDeleteProject}
                  onProjectCreated={handleProjectCreated}
                  onOpenSettings={openSettings}
                  settingsVersion={settingsVersion}
                  onUpdated={(proj, next) => {
                    if (next === "autopilot") {
                      if (activeProjectIdRef.current === proj.id) {
                        setShowAutopilotView(true);
                      }
                      void handleProjectUpdated(proj);
                    } else {
                      if (activeProjectIdRef.current === proj.id) {
                        setShowAutopilotView(false);
                      }
                      void handleProjectUpdated(proj, next);
                    }
                  }}
                />
              ) : showAutopilotView && activeProject.autopilot ? (
                <>
                  {activeProject.demo_mode && (
                    <div className="max-w-5xl mx-auto mb-4">
                      <PreviewModeNotice compact onOpenSettings={openSettings} />
                    </div>
                  )}
                  <AutopilotMonitor
                    project={activeProject}
                    onUpdated={(proj) => void handleProjectUpdated(proj)}
                    onTakeControl={() => {
                      setShowAutopilotView(false);
                      setActiveStep(stageToStep(activeProject.stage));
                    }}
                    onGoToFinish={() => {
                      setShowAutopilotView(false);
                      setActiveStep("assemble");
                    }}
                  />
                </>
              ) : (
                <div key={activeProject.id}>
                  {activeGuide && (
                    <StepGuide
                      guide={activeGuide}
                      previewMode={activeProject.demo_mode}
                      onOpenSettings={openSettings}
                    />
                  )}
                  {activeStep === "prompts" && (
                    <BlueprintView
                      project={activeProject}
                      onUpdated={(proj, advance) => {
                        if (advance === "autopilot") {
                          if (activeProjectIdRef.current === proj.id) {
                            setShowAutopilotView(true);
                          }
                          void handleProjectUpdated(proj);
                        } else if (advance === "next") {
                          const nextStep: StudioStep =
                            proj.mode !== "mix" && proj.video_style !== "visual" ? "cast" : "stills";
                          void handleProjectUpdated(proj, nextStep);
                        } else {
                          void handleProjectUpdated(proj);
                        }
                      }}
                      onAskCoDirector={openCoDirectorForShot}
                    />
                  )}
                  {activeStep === "cast" && (
                    <CastAndWorldView
                      project={activeProject}
                      onUpdated={(proj, advance) =>
                        handleProjectUpdated(proj, advance ? "stills" : undefined)
                      }
                    />
                  )}
                  {activeStep === "stills" && (
                    <CinemaReviewDesk
                      project={activeProject}
                      phase="stills"
                      onUpdated={(proj, advance) => {
                        const stillsOnly =
                          (proj.manifest?.mode || proj.mode) === "mix" &&
                          proj.mix_config?.visual_source === "stills";
                        void handleProjectUpdated(
                          proj,
                          advance ? (stillsOnly ? "assemble" : "videos") : undefined
                        );
                      }}
                    />
                  )}
                  {activeStep === "videos" && (
                    <CinemaReviewDesk
                      project={activeProject}
                      phase="videos"
                      onUpdated={(proj, advance) =>
                        handleProjectUpdated(proj, advance ? "assemble" : undefined)
                      }
                    />
                  )}
                  {activeStep === "assemble" && (
                    <StageAssemble
                      project={activeProject}
                      onUpdated={(proj) => handleProjectUpdated(proj)}
                    />
                  )}
                </div>
              )}
            </>
          )}
        </main>

        <SettingsModal
          open={settingsOpen}
          project={activeProject}
          allowDemoMode={studio.features.allowDemoMode}
          onClose={() => {
            setSettingsOpen(false);
            setSettingsVersion((v) => v + 1);
          }}
          onUpdateEngineSettings={handleUpdateEngineSettings}
          onUpdatePipelineSettings={handleUpdatePipelineSettings}
        />

        {workspace === "video" && activeProject && coDirectorOpen && (
          <CoDirectorPanel
            key={activeProject.id}
            project={activeProject}
            focusedShotId={focusedShotId}
            onSelectShot={setFocusedShotId}
            onClose={() => setCoDirectorOpen(false)}
            onProjectUpdated={(proj) => handleProjectUpdated(proj)}
          />
        )}
      </div>
    </div>
  );
};

export default App;
