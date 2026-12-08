// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

const VISUAL_DIAGNOSTIC_PATTERNS: readonly RegExp[] = [
  /^\s*(?:audit|inspect|diagnose|check)\b/i,
  /\b(?:audit|inspect|diagnose)\s+(?:this|the)\s+(?:shot|scene|clip|still|frame|frames|picture|image|video)\b/i,
  /\bdescribe\s+(?:how\s+)?(?:(?:this|the)\s+(?:shot|scene|clip|still|frame|frames|picture|image|video)|(?:this|it)\s+looks)\b/i,
  /\bwhat(?:'s|\s+is|\s+looks)\s+(?:wrong|off|weird|broken|bad|happening)\b/i,
  /\bwhy\s+does\s+(?:this|the|it)(?:\s+(?:shot|scene|clip|still|frame|picture|image|video|face|skin|lighting|mouth))?\s+look\b/i,
  /\bcheck\s+(?:the\s+)?(?:frames?|still|clip|image|picture|visuals?|continuity|hands|fingers|teeth|eyelines?|skin|shadows?|lipsync|lip-sync|artifacts?|tells)\b/i,
  /\blook(?:ing)?\s+at\s+(?:this|the)\s+(?:shot|scene|clip|still|frame|frames|picture|image|video)\b/i,
  /\bdoes\s+(?:this|the)\s+(?:face|character|singer|person|outfit|wardrobe|set|background|still|frame|clip)\s+(?:look|match)\b/i,
  /\b(?:ai\s+tells|visual\s+(?:defects?|issues?|artifacts?|problems?)|what\s+do\s+you\s+see)\b/i,
];

export function buildShotInspectionKey(
  shotId: string | null | undefined,
  stillAttemptNumber: number | null | undefined,
  videoAttemptNumber: number | null | undefined
): string | null {
  const cleaned = typeof shotId === "string" ? shotId.trim() : "";
  if (!cleaned) {
    return null;
  }
  const stillNum =
    typeof stillAttemptNumber === "number" && Number.isFinite(stillAttemptNumber)
      ? stillAttemptNumber
      : 0;
  const videoNum =
    typeof videoAttemptNumber === "number" && Number.isFinite(videoAttemptNumber)
      ? videoAttemptNumber
      : 0;
  return `${cleaned}:${stillNum}:${videoNum}`;
}

export function isVisualDiagnosticPrompt(message: string): boolean {
  const trimmed = message.trim();
  if (!trimmed) {
    return false;
  }
  return VISUAL_DIAGNOSTIC_PATTERNS.some((pattern) => pattern.test(trimmed));
}

export interface ResolveInspectMediaOptions {
  attachFrames: boolean;
  message: string;
  inspectionKey: string | null;
  inspectedKeys: ReadonlySet<string> | Readonly<Record<string, boolean>>;
}

export function resolveInspectMedia({
  attachFrames,
  message,
  inspectionKey,
  inspectedKeys,
}: ResolveInspectMediaOptions): boolean {
  if (attachFrames) {
    return true;
  }
  if (!inspectionKey || !isVisualDiagnosticPrompt(message)) {
    return false;
  }
  const alreadyInspected =
    inspectedKeys instanceof Set
      ? inspectedKeys.has(inspectionKey)
      : Object.prototype.hasOwnProperty.call(inspectedKeys, inspectionKey) &&
        Boolean((inspectedKeys as Readonly<Record<string, boolean>>)[inspectionKey]);
  return !alreadyInspected;
}
