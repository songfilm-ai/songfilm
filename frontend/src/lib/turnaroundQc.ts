// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

/**
 * Pure helpers for character turnaround generation availability, portrait upload routing,
 * and turnaround Vision QC badge presentation.
 * Kept free of imports from ../types or ../api so tsconfig.test.json compiles cleanly.
 */

export type TurnaroundSeedModeLike = "direct" | "generate";

export interface TurnaroundProjectLike {
  demo_mode?: boolean;
  comfy_url?: string | null;
}

export interface TurnaroundGenerationOptions {
  /** Studio feature flag: false when hosted/enterprise disables demo mode. */
  allowDemoMode?: boolean;
  /** Optional probe result from studio settings when comfy_url on the project is unset. */
  studioMediaConfigured?: boolean | null;
}

export interface TurnaroundQcLike {
  passed: boolean;
  score: number;
  issues?: string[];
  reason?: string;
  attempts?: number | null;
  source_photo_audit?: "applied" | "skipped_identity_disabled" | "not_applicable" | null;
  source_photo_count?: number;
  panels_replaced_post_audit?: boolean;
  replaced_panels?: string[];
  post_composition_audit?: "passed" | "warning" | "unverified" | "skipped" | null;
  post_composition_passed?: boolean | null;
}

export interface LockedReferenceLike {
  sheet?: string | null;
  video?: string | null;
  turnaround_qc?: TurnaroundQcLike | null;
}

export interface TurnaroundQcBadgePresentation {
  label: string;
  tone: "pass" | "warn";
  sourceAuditState: "verified" | "gated_off" | "none";
  tooltip: string;
  warningDetail?: string;
}

const SOURCE_PHOTO_CONSENT_OFF_TOOLTIP =
  "Panel consistency was checked, but visual likeness comparison against your uploaded source photo was skipped.";

/**
 * Return true when live character turnaround synthesis is available for ``project``.
 * Returns false in Demo/Preview mode or when no generation worker/provider is configured.
 * Honors an explicit ``studioMediaConfigured === false`` before trusting default ``comfy_url``.
 */
export function isTurnaroundGenerationAvailable(
  project: TurnaroundProjectLike | null | undefined,
  options?: TurnaroundGenerationOptions
): boolean {
  if (!project || project.demo_mode) {
    return false;
  }
  if (options?.studioMediaConfigured === false) {
    return false;
  }
  if (options?.allowDemoMode === false) {
    return true;
  }
  if (options?.studioMediaConfigured === true) {
    return true;
  }
  if (typeof project.comfy_url === "string" && project.comfy_url.trim().length > 0) {
    return true;
  }
  return false;
}

/**
 * Return true when a failed turnaround synthesis error indicates an unconfigured or unreachable
 * generation worker/provider (or unsupported workflow conditioning) rather than a user-input,
 * permission, or quota error, so single-photo uploads can fall back cleanly to direct lock.
 */
export function shouldFallbackToDirectUpload(err: unknown): boolean {
  if (!err || typeof err !== "object") {
    return false;
  }
  const status =
    "status" in err && typeof (err as { status?: unknown }).status === "number"
      ? (err as { status: number }).status
      : null;
  if (
    status === 401 ||
    status === 402 ||
    status === 403 ||
    status === 413 ||
    status === 415 ||
    status === 422 ||
    status === 429
  ) {
    return false;
  }
  if (status === 502 || status === 503 || status === 504) {
    return true;
  }
  const message =
    "message" in err && typeof (err as { message?: unknown }).message === "string"
      ? (err as { message: string }).message
      : "";
  return /(?:econnrefused|unreachable|connect(?:ion)?\s*(?:refused|failed|error)|timed?\s*out|no\s+(?:media|generation|comfy|worker|provider)|not\s+configured|does\s+not\s+accept\s+reference_image)/i.test(
    message
  );
}

/**
 * Resolve upload routing mode for post-plan single portrait uploads.
 * Defaults to "generate" when generation is available unless the user explicitly chose "direct".
 */
export function resolveSinglePortraitUploadMode(
  canGenerate: boolean,
  selectedMode?: TurnaroundSeedModeLike | null
): TurnaroundSeedModeLike {
  if (!canGenerate) {
    return "direct";
  }
  return selectedMode === "direct" ? "direct" : "generate";
}

/**
 * Resolve ``preserve_uploaded_angles`` for turnaround uploads:
 * - ``"direct"`` performs zero AI synthesis, so uploaded angles stay verbatim (``true``).
 * - ``"generate"`` omits the override (``undefined``) so backend Auto decides based on
 *   the project's visual style and wardrobe state.
 */
export function resolveTurnaroundPreserveUploadedAngles(
  mode: TurnaroundSeedModeLike
): boolean | undefined {
  return mode === "direct" ? true : undefined;
}

/**
 * Resolve the TurnaroundQC entry for a locked character reference set, checking the embedded
 * field first and then falling back to project.turnaround_qc by sheet or video path.
 */
export function resolveLockedTurnaroundQc<T extends TurnaroundQcLike>(
  lockedRef: {
    sheet?: string | null;
    video?: string | null;
    turnaround_qc?: T | null;
  } | null | undefined,
  turnaroundQcMap: Readonly<Record<string, T>> | null | undefined
): T | null {
  if (!lockedRef) return null;
  if (lockedRef.turnaround_qc) return lockedRef.turnaround_qc;
  if (!turnaroundQcMap) return null;
  if (lockedRef.sheet && turnaroundQcMap[lockedRef.sheet]) {
    return turnaroundQcMap[lockedRef.sheet];
  }
  if (lockedRef.video && turnaroundQcMap[lockedRef.video]) {
    return turnaroundQcMap[lockedRef.video];
  }
  return null;
}

/**
 * Format a turnaround Vision QC verdict for badge rendering across Cast & World and Storyboard.
 */
export function describeTurnaroundQcBadge(qc: TurnaroundQcLike): TurnaroundQcBadgePresentation {
  const panelsReplaced = Boolean(qc.panels_replaced_post_audit);
  const postCompStatus = qc.post_composition_audit ?? null;
  const postCompVerifiedPass =
    !panelsReplaced ||
    (qc.post_composition_passed === true &&
      (postCompStatus === null || postCompStatus === "passed")) ||
    (qc.post_composition_passed == null && postCompStatus === "passed");
  const effectivePassed = Boolean(qc.passed) && postCompVerifiedPass;

  const issueText = Array.isArray(qc.issues)
    ? qc.issues
        .filter((i): i is string => typeof i === "string" && i.trim().length > 0)
        .join(" · ")
    : "";
  const cleanReason =
    typeof qc.reason === "string" && qc.reason.trim() ? qc.reason.trim() : issueText;

  if (
    panelsReplaced &&
    !effectivePassed &&
    (postCompStatus === "unverified" ||
      postCompStatus === "skipped" ||
      (postCompStatus === null && qc.post_composition_passed == null))
  ) {
    const panelNames = Array.isArray(qc.replaced_panels)
      ? qc.replaced_panels.filter((p): p is string => typeof p === "string" && p.trim().length > 0)
      : [];
    const panelNote = panelNames.length > 0 ? ` (${panelNames.join(", ")})` : "";
    const fallbackNote = `Panels${panelNote} were replaced verbatim after candidate Vision QC and have not passed post-composition verification.`;
    const detail = cleanReason || fallbackNote;
    return {
      label: "QC Unverified · Panels Replaced",
      tone: "warn",
      sourceAuditState: qc.source_photo_audit === "skipped_identity_disabled" ? "gated_off" : "none",
      tooltip: detail,
      warningDetail: detail,
    };
  }

  const finiteScore = Number.isFinite(qc.score);
  const clampedScore = finiteScore ? Math.max(0, Math.min(1, qc.score)) : null;
  const pct = clampedScore !== null ? Math.round(clampedScore * 100) : null;
  const pctSuffix = pct !== null ? ` · ${pct}%` : "";
  const baseLabel = effectivePassed ? `QC Pass${pctSuffix}` : `QC Warning${pctSuffix}`;

  const audit = qc.source_photo_audit ?? null;
  if (audit === "skipped_identity_disabled") {
    const tooltip = cleanReason
      ? `${cleanReason} — ${SOURCE_PHOTO_CONSENT_OFF_TOOLTIP}`
      : SOURCE_PHOTO_CONSENT_OFF_TOOLTIP;
    return {
      label: `${baseLabel} · Source Check Off`,
      tone: "warn",
      sourceAuditState: "gated_off",
      tooltip,
      warningDetail: !effectivePassed && cleanReason ? cleanReason : undefined,
    };
  }

  if (audit === "applied") {
    const count =
      typeof qc.source_photo_count === "number" &&
      Number.isFinite(qc.source_photo_count) &&
      qc.source_photo_count > 0
        ? Math.floor(qc.source_photo_count)
        : 1;
    const defaultTooltip = `Visually verified against ${count} uploaded source photo${count === 1 ? "" : "s"}.`;
    return {
      label: effectivePassed ? `${baseLabel} · Verified` : baseLabel,
      tone: effectivePassed ? "pass" : "warn",
      sourceAuditState: "verified",
      tooltip: cleanReason || defaultTooltip,
      warningDetail: !effectivePassed && cleanReason ? cleanReason : undefined,
    };
  }

  const fallbackTooltip =
    cleanReason ||
    (effectivePassed
      ? `Turnaround Vision QC passed${clampedScore !== null ? ` (score ${clampedScore.toFixed(2)})` : ""}`
      : `Turnaround Vision QC warning${clampedScore !== null ? ` (score ${clampedScore.toFixed(2)})` : ""}`);

  return {
    label: baseLabel,
    tone: effectivePassed ? "pass" : "warn",
    sourceAuditState: "none",
    tooltip: fallbackTooltip,
    warningDetail: !effectivePassed && cleanReason ? cleanReason : undefined,
  };
}
