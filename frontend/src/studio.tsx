// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * React context and composition seams for wrapping SongFilm Studio in an enterprise shell.
 */

import React, { createContext, useContext, useMemo } from "react";
import type { StudioStep } from "./components/Header";
import {
  DEFAULT_STUDIO_FEATURES,
  resolveStudioFeatures,
  type StudioFeatures,
} from "./lib/studioFeatures";
import type { ProjectDetail } from "./types";

export interface StudioSlots {
  /** Rendered on the far right of the header bar (e.g. account menu, credits pill, tenant switcher). */
  headerRight?: React.ReactNode;
  /** Rendered at the top of the project sidebar (e.g. workspace switcher or quota gauge). */
  sidebarTop?: React.ReactNode;
  /** Rendered at the bottom of the project sidebar (e.g. billing / plan footer). */
  sidebarBottom?: React.ReactNode;
  /** Rendered above the active stage workspace (e.g. global trial or status notice). */
  topBanner?: React.ReactNode;
  /** Rendered above the active stage when a project is open (e.g. live GPU queue status / cancel). */
  projectBanner?: (project: ProjectDetail) => React.ReactNode;
  /** Optional stage-level summary card (e.g. external cost/credits breakdown in an enterprise shell). */
  stageSummary?: (project: ProjectDetail, step: StudioStep) => React.ReactNode;
}

export interface ProjectSubscriptionCallbacks {
  /** Push a fresh ProjectDetail snapshot directly into studio state (e.g. from SSE/WebSocket). */
  onProjectUpdated: (detail: ProjectDetail) => void;
  /** Request that SongFilm re-fetch the active project and sidebar list. */
  onRefreshRequested: () => void;
}

export type ProjectSubscriber = (
  projectId: string,
  callbacks: ProjectSubscriptionCallbacks
) => (() => void) | void;

export interface StudioConfig {
  brandName?: string;
  brandSubtitle?: string;
  features?: Partial<StudioFeatures>;
  slots?: StudioSlots;
  /** Live update subscription (e.g. SSE or WebSocket backed by Redis Pub/Sub). */
  subscribeToProject?: ProjectSubscriber;
  /** Lifecycle callback invoked when the active project or stage changes (e.g. pool pre-warming). */
  onStageChange?: (project: ProjectDetail, step: StudioStep) => void;
}

export interface ResolvedStudioConfig {
  brandName: string;
  brandSubtitle: string;
  features: StudioFeatures;
  slots: StudioSlots;
  subscribeToProject?: ProjectSubscriber;
  onStageChange?: (project: ProjectDetail, step: StudioStep) => void;
}

const DEFAULT_RESOLVED_CONFIG: ResolvedStudioConfig = {
  brandName: "SongFilm",
  brandSubtitle: "Turn songs into music videos",
  features: { ...DEFAULT_STUDIO_FEATURES },
  slots: {},
};

const StudioContext = createContext<ResolvedStudioConfig>(DEFAULT_RESOLVED_CONFIG);

export function mergeStudioConfig(
  base: ResolvedStudioConfig,
  override?: StudioConfig
): ResolvedStudioConfig {
  if (!override) {
    return base;
  }
  return {
    brandName: override.brandName ?? base.brandName,
    brandSubtitle: override.brandSubtitle ?? base.brandSubtitle,
    features: resolveStudioFeatures({
      ...base.features,
      ...override.features,
    }),
    slots: {
      ...base.slots,
      ...override.slots,
    },
    subscribeToProject: override.subscribeToProject ?? base.subscribeToProject,
    onStageChange: override.onStageChange ?? base.onStageChange,
  };
}

export const StudioProvider: React.FC<{
  config?: StudioConfig;
  children: React.ReactNode;
}> = ({ config, children }) => {
  const parent = useContext(StudioContext);
  const resolved = useMemo(() => mergeStudioConfig(parent, config), [parent, config]);
  return <StudioContext.Provider value={resolved}>{children}</StudioContext.Provider>;
};

export function useStudioConfig(): ResolvedStudioConfig {
  return useContext(StudioContext);
}
