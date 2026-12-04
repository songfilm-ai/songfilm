// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import { useCallback, useEffect, useRef, useState } from "react";
import { mixApi } from "../api";
import type {
  MixJob,
  MixJobStatus,
  OutputFormat,
  SetlistExecuteResult,
  SetlistMode,
  SetlistPlanResult,
  SnippetInfo,
  TwoTrackExecuteResult,
  TwoTrackMode,
  TwoTrackPlanResult,
  VideoCueSheet,
  VocalMethod,
} from "../types";

export type MixPhase = "idle" | "planning" | "reviewing" | "executing" | "done" | "failed";
export type PreviewStatus = "loading" | "done" | "failed";

export interface CandidatePreview {
  status: PreviewStatus;
  snippetFileId: string | null;
}

export interface SetlistPreview {
  status: PreviewStatus;
  snippets: SnippetInfo[];
}

export interface MixJobState {
  phase: MixPhase;
  jobStatus: MixJobStatus | null;
  error: string | null;
  mixMode: "junction" | "setlist" | null;
  planJobId: string | null;
  executeJobId: string | null;
  outputFileId: string | null;
  outputFormat: OutputFormat;
  transitionSnippetId: string | null;
  junctionSnippets: SnippetInfo[];
  selectedTransition: string | null;
  twoTrackPlan: TwoTrackPlanResult | null;
  setlistPlan: SetlistPlanResult | null;
  previewsByCandidate: Record<string, CandidatePreview>;
  setlistPreview: SetlistPreview | null;
  cueSheet: VideoCueSheet | null;
  loadingCues: boolean;
  cuesError: string | null;
}

const POLL_INTERVAL_MS = 600;

async function pollUntilSettled<TResult>(
  jobId: string,
  isCurrent: () => boolean,
  onStatus: (status: MixJobStatus) => void
): Promise<MixJob<TResult>> {
  for (;;) {
    if (!isCurrent()) throw new Error("canceled");
    const job = await mixApi.getJob<TResult>(jobId);
    if (!isCurrent()) throw new Error("canceled");
    onStatus(job.status);
    if (job.status === "done") return job;
    if (job.status === "failed") throw new Error(job.error ?? "Mix job failed");
    await new Promise((resolve) => window.setTimeout(resolve, POLL_INTERVAL_MS));
  }
}

const INITIAL_STATE: MixJobState = {
  phase: "idle",
  jobStatus: null,
  error: null,
  mixMode: null,
  planJobId: null,
  executeJobId: null,
  outputFileId: null,
  outputFormat: "wav",
  transitionSnippetId: null,
  junctionSnippets: [],
  selectedTransition: null,
  twoTrackPlan: null,
  setlistPlan: null,
  previewsByCandidate: {},
  setlistPreview: null,
  cueSheet: null,
  loadingCues: false,
  cuesError: null,
};

export function useMixJob() {
  const [state, setState] = useState<MixJobState>(INITIAL_STATE);
  const runId = useRef(0);

  useEffect(() => {
    return () => {
      runId.current += 1;
    };
  }, []);

  const reset = useCallback(() => {
    runId.current += 1;
    setState(INITIAL_STATE);
  }, []);

  const selectTransition = useCallback((candidateName: string) => {
    setState((s) => ({ ...s, selectedTransition: candidateName }));
  }, []);

  const start = useCallback(
    (params: {
      trackIds: string[];
      titles?: string[];
      profileName: string;
      profileToml?: string | null;
      twoTrackMode?: TwoTrackMode;
      setlistMode?: SetlistMode;
      vocalMethod?: VocalMethod;
      outputFormat?: OutputFormat;
      transitionOverrides?: Array<Record<string, unknown>> | null;
    }) => {
      const myRun = ++runId.current;
      const isCurrent = () => runId.current === myRun;
      const mixMode = params.trackIds.length === 2 ? "junction" : "setlist";
      const outputFormat = params.outputFormat ?? "wav";

      setState({
        ...INITIAL_STATE,
        phase: "planning",
        jobStatus: "queued",
        mixMode,
        outputFormat,
      });

      const onStatus = (jobStatus: MixJobStatus) => {
        if (isCurrent()) setState((s) => ({ ...s, jobStatus }));
      };

      async function run() {
        try {
          if (mixMode === "junction") {
            const planJob = await mixApi.planTwoTrack({
              trackAId: params.trackIds[0],
              trackBId: params.trackIds[1],
              profileName: params.profileName,
              profileToml: params.profileToml,
              mode: params.twoTrackMode ?? "all",
              vocalMethod: params.vocalMethod ?? "heuristic",
            });
            const settled = await pollUntilSettled<TwoTrackPlanResult>(
              planJob.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            setState((s) => ({
              ...s,
              phase: "reviewing",
              planJobId: planJob.id,
              twoTrackPlan: settled.result,
              selectedTransition: settled.result?.recommended_name ?? null,
            }));
          } else {
            const planJob = await mixApi.planSetlist({
              trackIds: params.trackIds,
              titles: params.titles,
              profileName: params.profileName,
              profileToml: params.profileToml,
              transitionMode: params.setlistMode ?? "profile",
              vocalMethod: params.vocalMethod ?? "heuristic",
              transitionOverrides: params.transitionOverrides,
            });
            const settled = await pollUntilSettled<SetlistPlanResult>(
              planJob.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            setState((s) => ({
              ...s,
              phase: "reviewing",
              planJobId: planJob.id,
              setlistPlan: settled.result,
            }));
          }
        } catch (err) {
          if (!isCurrent()) return;
          const message = err instanceof Error ? err.message : "Mix planning failed";
          if (message === "canceled") return;
          setState((s) => ({ ...s, phase: "failed", jobStatus: "failed", error: message }));
        }
      }

      void run();
    },
    []
  );

  const confirmExecute = useCallback(
    (overrideFormat?: OutputFormat) => {
      const { phase, planJobId, mixMode, selectedTransition, outputFormat } = state;
      if (planJobId === null || mixMode === null || phase === "executing") return;
      const fmt = overrideFormat ?? outputFormat;
      const myRun = runId.current;
      const isCurrent = () => runId.current === myRun;

      setState((s) => ({ ...s, phase: "executing", jobStatus: "queued", outputFormat: fmt }));

      const onStatus = (jobStatus: MixJobStatus) => {
        if (isCurrent()) setState((s) => ({ ...s, jobStatus }));
      };

      async function run() {
        try {
          if (mixMode === "junction") {
            const execJob = await mixApi.executeTwoTrack(planJobId!, selectedTransition!, fmt);
            const settled = await pollUntilSettled<TwoTrackExecuteResult>(
              execJob.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            setState((s) => ({
              ...s,
              phase: "done",
              jobStatus: "done",
              executeJobId: execJob.id,
              outputFileId: settled.result!.output_file_id,
              transitionSnippetId: settled.result!.snippet_file_id ?? null,
            }));
          } else {
            const execJob = await mixApi.executeSetlist(planJobId!, fmt, true);
            const settled = await pollUntilSettled<SetlistExecuteResult>(
              execJob.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            setState((s) => ({
              ...s,
              phase: "done",
              jobStatus: "done",
              executeJobId: execJob.id,
              outputFileId: settled.result!.output_file_id,
              junctionSnippets: settled.result!.snippets ?? [],
            }));
          }
        } catch (err) {
          if (!isCurrent()) return;
          const message = err instanceof Error ? err.message : "Mix render failed";
          if (message === "canceled") return;
          setState((s) => ({ ...s, phase: "failed", jobStatus: "failed", error: message }));
        }
      }

      void run();
    },
    [state]
  );

  const requestPreview = useCallback(
    (candidateName: string) => {
      const { planJobId, mixMode, previewsByCandidate } = state;
      if (planJobId === null || mixMode !== "junction") return;
      const existing = previewsByCandidate[candidateName];
      if (existing && existing.status !== "failed") return;

      const myRun = runId.current;
      const isCurrent = () => runId.current === myRun;

      setState((s) => ({
        ...s,
        previewsByCandidate: {
          ...s.previewsByCandidate,
          [candidateName]: { status: "loading", snippetFileId: null },
        },
      }));

      async function run() {
        try {
          const previewJob = await mixApi.previewTwoTrack(planJobId!, candidateName);
          const settled = await pollUntilSettled<TwoTrackExecuteResult>(
            previewJob.id,
            isCurrent,
            () => {}
          );
          if (!isCurrent()) return;
          setState((s) => ({
            ...s,
            previewsByCandidate: {
              ...s.previewsByCandidate,
              [candidateName]: {
                status: "done",
                snippetFileId: settled.result!.snippet_file_id,
              },
            },
          }));
        } catch (err) {
          if (!isCurrent() || (err instanceof Error && err.message === "canceled")) return;
          setState((s) => ({
            ...s,
            previewsByCandidate: {
              ...s.previewsByCandidate,
              [candidateName]: { status: "failed", snippetFileId: null },
            },
          }));
        }
      }

      void run();
    },
    [state]
  );

  const requestSetlistPreview = useCallback(() => {
    const { planJobId, mixMode, setlistPreview } = state;
    if (planJobId === null || mixMode !== "setlist") return;
    if (setlistPreview && setlistPreview.status !== "failed") return;

    const myRun = runId.current;
    const isCurrent = () => runId.current === myRun;

    setState((s) => ({ ...s, setlistPreview: { status: "loading", snippets: [] } }));

    async function run() {
      try {
        const previewJob = await mixApi.previewSetlist(planJobId!);
        const settled = await pollUntilSettled<SetlistExecuteResult>(
          previewJob.id,
          isCurrent,
          () => {}
        );
        if (!isCurrent()) return;
        setState((s) => ({
          ...s,
          setlistPreview: { status: "done", snippets: settled.result!.snippets ?? [] },
        }));
      } catch (err) {
        if (!isCurrent() || (err instanceof Error && err.message === "canceled")) return;
        setState((s) => ({ ...s, setlistPreview: { status: "failed", snippets: [] } }));
      }
    }

    void run();
  }, [state]);

  const generateCues = useCallback(async () => {
    const { planJobId, selectedTransition } = state;
    if (!planJobId) return;
    const myRun = runId.current;
    setState((s) => ({ ...s, loadingCues: true, cuesError: null }));
    try {
      const sheet = await mixApi.generateCues(planJobId, selectedTransition);
      if (runId.current !== myRun) return;
      setState((s) => ({ ...s, cueSheet: sheet, loadingCues: false }));
    } catch (err) {
      if (runId.current !== myRun) return;
      setState((s) => ({
        ...s,
        loadingCues: false,
        cuesError: err instanceof Error ? err.message : "Could not generate video cue sheet.",
      }));
    }
  }, [state]);

  const resume = useCallback((entry: MixJob) => {
    const myRun = ++runId.current;
    const isCurrent = () => runId.current === myRun;
    const mixMode =
      entry.kind === "plan_setlist" || entry.kind === "execute_setlist" ? "setlist" : "junction";
    const isPlanKind = entry.kind === "plan_two_track" || entry.kind === "plan_setlist";

    if (entry.status === "failed") {
      setState({
        ...INITIAL_STATE,
        phase: "failed",
        jobStatus: "failed",
        mixMode,
        error: entry.error,
      });
      return;
    }

    if (entry.status === "done" && !isPlanKind) {
      if (!entry.result) {
        setState({
          ...INITIAL_STATE,
          phase: "failed",
          jobStatus: "failed",
          mixMode,
          error: "Completed mix job is missing its result payload.",
        });
        return;
      }
      if (mixMode === "junction") {
        const result = entry.result as unknown as TwoTrackExecuteResult;
        setState({
          ...INITIAL_STATE,
          phase: "done",
          jobStatus: "done",
          mixMode,
          planJobId: entry.plan_job_id,
          executeJobId: entry.id,
          outputFileId: result.output_file_id,
          outputFormat: result.output_format ?? "wav",
          transitionSnippetId: result.snippet_file_id ?? null,
          selectedTransition: result.candidate_name ?? null,
        });
      } else {
        const result = entry.result as unknown as SetlistExecuteResult;
        setState({
          ...INITIAL_STATE,
          phase: "done",
          jobStatus: "done",
          mixMode,
          planJobId: entry.plan_job_id,
          executeJobId: entry.id,
          outputFileId: result.output_file_id,
          outputFormat: result.output_format ?? "wav",
          junctionSnippets: result.snippets ?? [],
        });
      }
      if (entry.plan_job_id) {
        mixApi
          .getJob(entry.plan_job_id)
          .then((planJob) => {
            if (!isCurrent() || !planJob.result) return;
            if (mixMode === "junction") {
              const planRes = planJob.result as unknown as TwoTrackPlanResult;
              setState((s) => ({
                ...s,
                twoTrackPlan: planRes,
                selectedTransition: s.selectedTransition ?? planRes.recommended_name,
              }));
            } else {
              setState((s) => ({
                ...s,
                setlistPlan: planJob.result as unknown as SetlistPlanResult,
              }));
            }
          })
          .catch(() => {
            // Plan details are supplemental when opening a finished render.
          });
      }
      return;
    }

    if (entry.status === "done" && isPlanKind) {
      if (!entry.result) {
        setState({
          ...INITIAL_STATE,
          phase: "failed",
          jobStatus: "failed",
          mixMode,
          error: "Completed plan job is missing its result payload.",
        });
        return;
      }
      if (mixMode === "junction") {
        const planRes = entry.result as unknown as TwoTrackPlanResult;
        setState({
          ...INITIAL_STATE,
          phase: "reviewing",
          planJobId: entry.id,
          mixMode,
          twoTrackPlan: planRes,
          selectedTransition: planRes.recommended_name,
        });
      } else {
        setState({
          ...INITIAL_STATE,
          phase: "reviewing",
          planJobId: entry.id,
          mixMode,
          setlistPlan: entry.result as unknown as SetlistPlanResult,
        });
      }
      return;
    }

    setState({
      ...INITIAL_STATE,
      phase: isPlanKind ? "planning" : "executing",
      jobStatus: entry.status,
      mixMode,
      planJobId: isPlanKind ? entry.id : entry.plan_job_id,
    });

    const onStatus = (jobStatus: MixJobStatus) => {
      if (isCurrent()) setState((s) => ({ ...s, jobStatus }));
    };

    async function run() {
      try {
        if (isPlanKind) {
          if (mixMode === "junction") {
            const settled = await pollUntilSettled<TwoTrackPlanResult>(
              entry.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            setState((s) => ({
              ...s,
              phase: "reviewing",
              twoTrackPlan: settled.result,
              selectedTransition: settled.result?.recommended_name ?? null,
            }));
          } else {
            const settled = await pollUntilSettled<SetlistPlanResult>(
              entry.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            setState((s) => ({ ...s, phase: "reviewing", setlistPlan: settled.result }));
          }
        } else {
          if (mixMode === "junction") {
            const settled = await pollUntilSettled<TwoTrackExecuteResult>(
              entry.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            if (!settled.result) {
              throw new Error("Mix render finished without an output file.");
            }
            setState((s) => ({
              ...s,
              phase: "done",
              jobStatus: "done",
              executeJobId: entry.id,
              outputFileId: settled.result!.output_file_id,
              transitionSnippetId: settled.result!.snippet_file_id ?? null,
            }));
          } else {
            const settled = await pollUntilSettled<SetlistExecuteResult>(
              entry.id,
              isCurrent,
              onStatus
            );
            if (!isCurrent()) return;
            if (!settled.result) {
              throw new Error("Setlist render finished without an output file.");
            }
            setState((s) => ({
              ...s,
              phase: "done",
              jobStatus: "done",
              executeJobId: entry.id,
              outputFileId: settled.result!.output_file_id,
              junctionSnippets: settled.result!.snippets ?? [],
            }));
          }
        }
      } catch (err) {
        if (!isCurrent()) return;
        const message = err instanceof Error ? err.message : "Mix job failed";
        if (message === "canceled") return;
        setState((s) => ({ ...s, phase: "failed", jobStatus: "failed", error: message }));
      }
    }

    void run();
  }, []);

  return {
    ...state,
    start,
    confirmExecute,
    selectTransition,
    requestPreview,
    requestSetlistPreview,
    generateCues,
    reset,
    resume,
  };
}
