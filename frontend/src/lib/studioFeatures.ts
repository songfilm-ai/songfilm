// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Feature flags controlling studio chrome for open-source vs. hosted enterprise deployments.
 */

export interface StudioFeatures {
  /** Show the Engine & Model Settings popover (ComfyUI URL & LLM provider) in the header. */
  showEngineSettings: boolean;
  /** Allow switching to or creating projects in Local Demo Engine mode. */
  allowDemoMode: boolean;
  /** Initial demo_mode value in the New Project modal (forced false when allowDemoMode is false). */
  defaultDemoMode: boolean;
}

export const DEFAULT_STUDIO_FEATURES: Readonly<StudioFeatures> = Object.freeze({
  showEngineSettings: true,
  allowDemoMode: true,
  defaultDemoMode: true,
});

export function resolveStudioFeatures(
  overrides?: Partial<StudioFeatures>
): StudioFeatures {
  const allowDemoMode = overrides?.allowDemoMode ?? DEFAULT_STUDIO_FEATURES.allowDemoMode;
  const showEngineSettings =
    overrides?.showEngineSettings ?? DEFAULT_STUDIO_FEATURES.showEngineSettings;
  const rawDefaultDemo = overrides?.defaultDemoMode ?? DEFAULT_STUDIO_FEATURES.defaultDemoMode;
  return {
    showEngineSettings,
    allowDemoMode,
    defaultDemoMode: allowDemoMode ? rawDefaultDemo : false,
  };
}
