// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useMemo, useRef, useState } from "react";
import { mixApi } from "../../api";
import { useMixJob, type MixPhase } from "../../hooks/useMixJob";
import { useMixTracks } from "../../hooks/useMixTracks";
import { suggestProfile, type MixAttempt } from "../../lib/mixHelpers";
import type {
  MixCapabilities,
  MixJob,
  OutputFormat,
  ProjectDetail,
  ProjectSummary,
  ScoringProfile,
  SetlistMode,
  TwoTrackMode,
  VocalMethod,
} from "../../types";
import { MixHistoryModal } from "./MixHistoryModal";
import { MixStepGenerate } from "./MixStepGenerate";
import { MixStepProfile } from "./MixStepProfile";
import { MixStepResult } from "./MixStepResult";
import { MixStepUpload } from "./MixStepUpload";

export type MixWizardStep = 1 | 2 | 3 | 4;

interface AudioMixStudioProps {
  activeStep: MixWizardStep;
  onStepChange: (step: MixWizardStep) => void;
  historyOpen: boolean;
  onHistoryOpenChange: (open: boolean) => void;
  projects: ProjectSummary[];
  onSentToVideoProject: (project: ProjectDetail) => void;
}

export const AudioMixStudio: React.FC<AudioMixStudioProps> = ({
  activeStep,
  onStepChange,
  historyOpen,
  onHistoryOpenChange,
  projects,
  onSentToVideoProject,
}) => {
  const trackQueue = useMixTracks();
  const mixJob = useMixJob();

  const [profiles, setProfiles] = useState<ScoringProfile[]>([]);
  const [profilesLoading, setProfilesLoading] = useState(true);
  const [profilesError, setProfilesError] = useState<string | null>(null);
  const [capabilities, setCapabilities] = useState<MixCapabilities | null>(null);

  const [profileName, setProfileName] = useState<string>("edm");
  const [useCustomToml, setUseCustomToml] = useState(false);
  const [customToml, setCustomToml] = useState("");
  const [twoTrackMode, setTwoTrackMode] = useState<TwoTrackMode>("all");
  const [setlistMode, setSetlistMode] = useState<SetlistMode>("profile");
  const [vocalMethod, setVocalMethod] = useState<VocalMethod>("heuristic");
  const [outputFormat, setOutputFormat] = useState<OutputFormat>("wav");
  const [resumedTrackCount, setResumedTrackCount] = useState<number | null>(null);
  const prevPhaseRef = useRef<MixPhase>(mixJob.phase);

  useEffect(() => {
    let canceled = false;
    setProfilesLoading(true);
    Promise.all([mixApi.listBuiltinProfiles(), mixApi.getCapabilities()])
      .then(([builtin, caps]) => {
        if (canceled) return;
        setProfiles(builtin);
        setCapabilities(caps);
        setProfilesError(null);
      })
      .catch((err: unknown) => {
        if (canceled) return;
        setProfilesError(err instanceof Error ? err.message : "Could not load mix profiles.");
      })
      .finally(() => {
        if (!canceled) setProfilesLoading(false);
      });
    return () => {
      canceled = true;
    };
  }, []);

  const suggestion = useMemo(
    () => suggestProfile(trackQueue.tracks.map((t) => t.name)),
    [trackQueue.tracks]
  );

  const estimatedDurationSec = useMemo(() => {
    if (resumedTrackCount !== null) return null;
    return trackQueue.readyTracks.reduce((sum, t) => sum + (t.info?.duration_sec ?? 0), 0);
  }, [resumedTrackCount, trackQueue.readyTracks]);

  // Advance to step 4 only on the transition into "done" so stepping back via Header works cleanly.
  useEffect(() => {
    if (prevPhaseRef.current !== "done" && mixJob.phase === "done" && mixJob.outputFileId) {
      onStepChange(4);
    }
    prevPhaseRef.current = mixJob.phase;
  }, [mixJob.phase, mixJob.outputFileId, onStepChange]);

  // Speculatively render a transition preview snippet as soon as planning enters review.
  useEffect(() => {
    if (mixJob.phase !== "reviewing") return;
    if (mixJob.mixMode === "junction" && mixJob.twoTrackPlan?.recommended_name) {
      mixJob.requestPreview(mixJob.twoTrackPlan.recommended_name);
    } else if (mixJob.mixMode === "setlist") {
      mixJob.requestSetlistPreview();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mixJob.phase, mixJob.mixMode, mixJob.twoTrackPlan]);

  const handlePlan = () => {
    if (trackQueue.readyTrackIds.length < 2) return;
    setResumedTrackCount(null);
    const effectiveVocalMethod: VocalMethod =
      capabilities?.demucs_available && vocalMethod === "demucs" ? "demucs" : "heuristic";
    mixJob.start({
      trackIds: trackQueue.readyTrackIds,
      titles: trackQueue.readyTracks.map((t) => t.name.replace(/\.(wav|wave|mp3)$/i, "")),
      profileName,
      profileToml: useCustomToml ? customToml : null,
      twoTrackMode,
      setlistMode,
      vocalMethod: effectiveVocalMethod,
      outputFormat,
    });
  };

  const handleRestart = () => {
    trackQueue.clearAll();
    mixJob.reset();
    setResumedTrackCount(null);
    setUseCustomToml(false);
    setOutputFormat("wav");
    onStepChange(1);
  };

  const handleResumeAttempt = (attempt: MixAttempt<MixJob>) => {
    onHistoryOpenChange(false);
    setProfileName(attempt.profileName ?? "edm");
    setUseCustomToml(false);
    setResumedTrackCount(attempt.trackCount);
    mixJob.resume(attempt.entry);
    onStepChange(attempt.stage === "done" ? 4 : 3);
  };

  return (
    <div className="max-w-5xl mx-auto">
      {historyOpen && (
        <MixHistoryModal
          onClose={() => onHistoryOpenChange(false)}
          onResume={handleResumeAttempt}
        />
      )}

      {activeStep === 1 && (
        <MixStepUpload
          tracks={trackQueue.tracks}
          readyCount={trackQueue.readyTrackIds.length}
          mismatches={trackQueue.mismatches}
          validating={trackQueue.validating}
          loadingSample={trackQueue.loadingSample}
          uploadNotice={trackQueue.uploadNotice}
          onAddFiles={trackQueue.addFiles}
          onLoadSample={() => void trackQueue.loadSampleSetlist()}
          onRemoveTrack={trackQueue.removeTrack}
          onClearAll={trackQueue.clearAll}
          onReorder={trackQueue.reorder}
          onMoveByOffset={trackQueue.moveByOffset}
          onNext={() => onStepChange(2)}
        />
      )}

      {activeStep === 2 && (
        <MixStepProfile
          profiles={profiles}
          loading={profilesLoading}
          loadError={profilesError}
          selectedProfile={profileName}
          useCustomToml={useCustomToml}
          customToml={customToml}
          suggestion={suggestion}
          onSelectProfile={setProfileName}
          onToggleCustomToml={setUseCustomToml}
          onCustomTomlChange={setCustomToml}
          onBack={() => onStepChange(1)}
          onNext={() => {
            if (mixJob.phase === "failed" || mixJob.phase === "done") {
              mixJob.reset();
            }
            onStepChange(3);
          }}
        />
      )}

      {activeStep === 3 && (
        <MixStepGenerate
          trackCount={resumedTrackCount ?? trackQueue.readyTrackIds.length}
          estimatedDurationSec={estimatedDurationSec}
          profileName={profileName}
          useCustomToml={useCustomToml}
          capabilities={capabilities}
          twoTrackMode={twoTrackMode}
          setlistMode={setlistMode}
          vocalMethod={vocalMethod}
          outputFormat={outputFormat}
          phase={mixJob.phase}
          jobStatus={mixJob.jobStatus}
          error={mixJob.error}
          mixMode={mixJob.mixMode}
          twoTrackPlan={mixJob.twoTrackPlan}
          setlistPlan={mixJob.setlistPlan}
          selectedTransition={mixJob.selectedTransition}
          previewsByCandidate={mixJob.previewsByCandidate}
          setlistPreview={mixJob.setlistPreview}
          onTwoTrackModeChange={setTwoTrackMode}
          onSetlistModeChange={setSetlistMode}
          onVocalMethodChange={setVocalMethod}
          onOutputFormatChange={setOutputFormat}
          onSelectTransition={mixJob.selectTransition}
          onRequestPreview={mixJob.requestPreview}
          onPlan={handlePlan}
          onConfirmExecute={() => mixJob.confirmExecute(outputFormat)}
          onReplan={() => {
            mixJob.reset();
            setResumedTrackCount(null);
            if (trackQueue.readyTrackIds.length < 2) {
              onStepChange(1);
            }
          }}
          onViewResult={() => onStepChange(4)}
          onBack={() => {
            if (mixJob.phase !== "idle") {
              mixJob.reset();
              setResumedTrackCount(null);
            }
            onStepChange(2);
          }}
        />
      )}

      {activeStep === 4 && mixJob.outputFileId && (
        <MixStepResult
          key={mixJob.executeJobId ?? mixJob.outputFileId}
          outputFileId={mixJob.outputFileId}
          executeJobId={mixJob.executeJobId}
          planJobId={mixJob.planJobId}
          profileName={profileName}
          mixMode={mixJob.mixMode}
          twoTrackPlan={mixJob.twoTrackPlan}
          setlistPlan={mixJob.setlistPlan}
          selectedTransition={mixJob.selectedTransition}
          transitionSnippetId={mixJob.transitionSnippetId}
          junctionSnippets={mixJob.junctionSnippets}
          cueSheet={mixJob.cueSheet}
          loadingCues={mixJob.loadingCues}
          cuesError={mixJob.cuesError}
          projects={projects}
          onGenerateCues={() => void mixJob.generateCues()}
          onSentToVideoProject={onSentToVideoProject}
          onRestart={handleRestart}
        />
      )}
    </div>
  );
};
