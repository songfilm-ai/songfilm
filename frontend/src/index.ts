// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Public library exports for embedding or wrapping SongFilm Studio in an enterprise frontend.
 */

export { App, App as SongFilmStudio, type AppProps } from "./App";
export {
  ApiError,
  api,
  configureApiClient,
  projectFileUrl,
  resetApiClientConfig,
  type ApiClientConfig,
  type ApiErrorContext,
} from "./api";
export {
  DEFAULT_STUDIO_FEATURES,
  resolveStudioFeatures,
  type StudioFeatures,
} from "./lib/studioFeatures";
export {
  addExclusionItems,
  parseExclusionsInput,
  removeExclusionItem,
} from "./lib/exclusions";
export {
  applyStoryMentionSelection,
  extractStoryElements,
  filterStoryElements,
  findActiveMention,
  mergeShotBindings,
  type MentionMatch,
  type ShotBindingState,
  type StoryElement,
  type StoryElementKind,
  type StoryManifestLike,
} from "./lib/storyMentions";
export {
  MAX_SEED_PHOTOS,
  PLATE_ANGLE_LABELS,
  PLATE_ANGLE_ORDER,
  SEED_ANGLE_LABELS,
  SEED_ANGLE_OPTIONS,
  classifyPlateCandidate,
  defaultSeedAnglesForCount,
  isInternalSeedArtifact,
  orderedPlatePanels,
  orderedReferencePanels,
  plateSlug,
  validateSeedPhotoEntries,
  validateSketchFile,
  type ContinuityValidationResult,
  type OrderedPanel,
  type PlateCandidateClassification,
  type PlateCandidateKind,
  type SeedPhotoEntryLike,
} from "./lib/continuityAssets";
export {
  isOpeningShot,
  orderShotsForReview,
  type OpeningShotLike,
} from "./lib/reviewQueue";
export {
  buildPropFromFinding,
  classifyPropCandidate,
  slugifyPropId,
  type PropCandidateClassification,
  type PropLike,
} from "./lib/propHelpers";
export {
  formatPendingScope,
  formatRetryBasis,
  formatUsd,
  type CostEstimateLike,
} from "./lib/costFormatting";
export {
  StudioProvider,
  mergeStudioConfig,
  useStudioConfig,
  type ProjectSubscriber,
  type ProjectSubscriptionCallbacks,
  type ResolvedStudioConfig,
  type StudioConfig,
  type StudioSlots,
} from "./studio";
export { AutopilotMonitor } from "./components/AutopilotMonitor";
export { BlueprintView } from "./components/BlueprintView";
export { CastAndWorldView } from "./components/CastAndWorldView";
export { CinemaReviewDesk } from "./components/CinemaReviewDesk";
export { CoDirectorPanel } from "./components/CoDirectorPanel";
export { CostComparisonCard, type CostComparisonCardProps } from "./components/CostComparisonCard";
export { CoverageLintCard, type CoverageLintCardProps } from "./components/CoverageLintCard";
export { DropStartView } from "./components/DropStartView";
export { ExclusionsInput, type ExclusionsInputProps } from "./components/ExclusionsInput";
export { Header, type StudioStep } from "./components/Header";
export { MentionTextarea, type MentionTextareaProps } from "./components/MentionTextarea";
export { ProjectSidebar } from "./components/ProjectSidebar";
export { QCBadges } from "./components/QCBadges";
export { SettingsModal } from "./components/SettingsModal";
export { StageAssemble } from "./components/StageAssemble";
export { StageInputs } from "./components/StageInputs";
export { StagePrompts } from "./components/StagePrompts";
export { StageStills } from "./components/StageStills";
export { StageVideos } from "./components/StageVideos";
export * from "./types";
