// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

export interface AutoBuildDraftPreviewInput {
  projectId: string;
  hasManifest: boolean;
  allVideosApproved: boolean;
  hasAssembledPreview: boolean;
  assembling: boolean;
  isFinalRendering: boolean;
  lastAutoAttemptProjectId: string | null;
}

/**
 * Return true when Stage 5 should automatically trigger a free CPU draft preview.
 * Fires at most once per project visit when all shots are approved and no preview exists.
 */
export function shouldAutoBuildDraftPreview(input: AutoBuildDraftPreviewInput): boolean {
  if (!input.projectId || !input.hasManifest) return false;
  if (!input.allVideosApproved || input.hasAssembledPreview) return false;
  if (input.assembling || input.isFinalRendering) return false;
  if (input.lastAutoAttemptProjectId === input.projectId) return false;
  return true;
}

/**
 * Return the cache-busting key for an assembled draft preview URL.
 * Prefers the cut-pinned `assembled_video_version` over `updated_at` so unrelated project edits
 * do not make a stale cut look freshly rebuilt, while in-place rewrites still bust caches.
 */
export function assembledPreviewCacheKey(project: {
  assembled_video_version?: string | null;
  updated_at?: string | null;
}): string | undefined {
  return project.assembled_video_version || project.updated_at || undefined;
}
