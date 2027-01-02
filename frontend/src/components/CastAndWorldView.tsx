// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  Images,
  Layers,
  Lock,
  Package,
  Pencil,
  Plus,
  Sparkles,
  Trash2,
  Upload,
  Users,
  X,
} from "lucide-react";
import { api, projectFileUrl } from "../api";
import {
  BAND_ROLE_PRESETS,
  MAX_ROSTER_MEMBERS,
  extractManifestRoster,
  uniqueMemberId,
} from "../lib/bandRoster";
import {
  MAX_SEED_PHOTOS,
  SEED_ANGLE_LABELS,
  SEED_ANGLE_OPTIONS,
  classifyPlateCandidate,
  defaultSeedAnglesForCount,
  isInternalSeedArtifact,
  orderedPlatePanels,
  orderedReferencePanels,
  safeSeedImageMimeType,
  validateSeedPhotoEntries,
} from "../lib/continuityAssets";
import { classifyPropCandidate, slugifyPropId } from "../lib/propHelpers";
import {
  BASE_REFERENCE_KEY,
  candidateTarget,
  isBaseKey,
  referenceKeyFor,
  type RefCharacter,
} from "../lib/referenceTargets";
import {
  getPrimaryCharacter,
  type DetectBandMembersResponse,
  type ProjectDetail,
  type PropDesign,
  type ReferenceBackground,
  type ReferenceSeedMode,
  type ReferenceSheetLayout,
} from "../types";
import {
  isTurnaroundGenerationAvailable,
  resolveLockedTurnaroundQc,
  resolveSinglePortraitUploadMode,
  resolveTurnaroundPreserveUploadedAngles,
  shouldFallbackToDirectUpload,
} from "../lib/turnaroundQc";
import { useStudioConfig } from "../studio";
import { BandPhotoModal } from "./BandPhotoModal";
import { LiveGenerationBar } from "./LiveGenerationBar";
import { TurnaroundQcBadge } from "./TurnaroundQcBadge";
import { friendlyName } from "../lib/friendlyLabels";

interface CastAndWorldViewProps {
  project: ProjectDetail;
  onUpdated: (project: ProjectDetail, advanceToStoryboard?: boolean) => void;
}

interface StagedSeedPhoto {
  file: File;
  angle: string;
  previewUrl: string;
}

const REFERENCE_LAYOUT_LABELS: Record<ReferenceSheetLayout, string> = {
  row: "Row",
  grid: "Grid",
  columns: "Columns",
  headless_3panel: "Headless 3-Panel",
};

const REFERENCE_BG_LABELS: Record<ReferenceBackground, string> = {
  white: "White studio (default)",
  grey: "18% Mid-Gray flat-lit",
};

function createSafeImagePreviewUrl(file: File): string | null {
  const mime = safeSeedImageMimeType(file);
  if (!mime) return null;
  const rawUrl = URL.createObjectURL(new Blob([file], { type: mime }));
  if (!rawUrl.startsWith("blob:")) {
    URL.revokeObjectURL(rawUrl);
    return null;
  }
  return encodeURI(rawUrl);
}

export const CastAndWorldView: React.FC<CastAndWorldViewProps> = ({ project, onUpdated }) => {
  const { features } = useStudioConfig();
  const [studioMediaConfigured, setStudioMediaConfigured] = useState<boolean | null>(
    features.allowDemoMode ? null : true
  );
  const canGenerateTurnaround = isTurnaroundGenerationAvailable(project, {
    allowDemoMode: features.allowDemoMode,
    studioMediaConfigured,
  });
  const manifest = project.manifest;
  const [selectedCharacter, setSelectedCharacter] = useState("");
  const [selectedWardrobe, setSelectedWardrobe] = useState("");
  const [selectedSet, setSelectedSet] = useState("");
  const [selectedProp, setSelectedProp] = useState("");
  const [propFormOpen, setPropFormOpen] = useState(false);
  const [editingPropId, setEditingPropId] = useState<string | null>(null);
  const [propNameInput, setPropNameInput] = useState("");
  const [propIdInput, setPropIdInput] = useState("");
  const [propDescInput, setPropDescInput] = useState("");
  const [propSectionsInput, setPropSectionsInput] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [bandDetection, setBandDetection] = useState<DetectBandMembersResponse | null>(null);
  const [showAddMember, setShowAddMember] = useState(false);
  const [newMemberRole, setNewMemberRole] = useState("");
  const [newMemberAppearance, setNewMemberAppearance] = useState("");
  const [savingMember, setSavingMember] = useState(false);
  const [stagedPhotos, setStagedPhotos] = useState<StagedSeedPhoto[]>([]);
  const [seedMode, setSeedMode] = useState<ReferenceSeedMode>(() =>
    canGenerateTurnaround ? "generate" : "direct"
  );
  const [seedIncludeBack, setSeedIncludeBack] = useState(true);
  const [editingPlateSet, setEditingPlateSet] = useState<string | null>(null);
  const [plateEditInstruction, setPlateEditInstruction] = useState("");
  const uploadInputRef = useRef<HTMLInputElement | null>(null);
  const multiUploadInputRef = useRef<HTMLInputElement | null>(null);
  const bandUploadInputRef = useRef<HTMLInputElement | null>(null);
  const stagedUrlsRef = useRef<string[]>([]);
  const userTouchedSeedModeRef = useRef(false);
  const mountedRef = useRef(true);
  const activeProjectIdRef = useRef(project.id);
  const refUploadReqIdRef = useRef(0);
  activeProjectIdRef.current = project.id;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!features.allowDemoMode) {
      setStudioMediaConfigured(true);
      return;
    }
    if (project.demo_mode) {
      setStudioMediaConfigured(false);
      return;
    }
    let canceled = false;
    const targetProjectId = project.id;
    api
      .getStudioSettings()
      .then((studio) => {
        if (canceled || activeProjectIdRef.current !== targetProjectId) return;
        const mediaUrl = String(
          studio.provider_configs?.[studio.media_engine_id]?.base_url ?? ""
        ).trim();
        setStudioMediaConfigured(Boolean(mediaUrl));
      })
      .catch(() => {
        if (canceled || activeProjectIdRef.current !== targetProjectId) return;
        setStudioMediaConfigured(false);
      });
    return () => {
      canceled = true;
    };
  }, [features.allowDemoMode, project.id, project.demo_mode]);

  useEffect(() => {
    refUploadReqIdRef.current += 1;
    userTouchedSeedModeRef.current = false;
    setSeedMode(canGenerateTurnaround ? "generate" : "direct");
    setBusy((prev) => (prev === "upload-ref" || prev === "upload-multi" ? null : prev));
    setError(null);
  }, [project.id]);

  useEffect(() => {
    if (!userTouchedSeedModeRef.current) {
      setSeedMode(canGenerateTurnaround ? "generate" : "direct");
    }
  }, [canGenerateTurnaround]);

  const effectiveSeedMode: ReferenceSeedMode = canGenerateTurnaround ? seedMode : "direct";

  useEffect(() => {
    stagedUrlsRef.current = stagedPhotos.map((p) => p.previewUrl);
  }, [stagedPhotos]);

  useEffect(() => {
    return () => {
      for (const url of stagedUrlsRef.current) {
        URL.revokeObjectURL(url);
      }
    };
  }, []);

  useEffect(() => {
    const chars = manifest?.characters;
    if (!selectedCharacter) return;
    if (!chars || !(selectedCharacter in chars)) {
      setSelectedCharacter("");
      setSelectedWardrobe("");
    }
  }, [project.id, manifest?.characters, selectedCharacter]);

  if (!manifest) return null;

  const characterEntries = Object.entries(manifest.characters || {});
  const rosterOptions = extractManifestRoster(manifest).map((m) => ({
    id: m.id,
    name: m.name || m.id,
  }));
  const primaryCharacter = getPrimaryCharacter(manifest);
  const activeCharacter =
    (selectedCharacter && manifest.characters?.[selectedCharacter]) || primaryCharacter;
  const wardrobeStates = activeCharacter?.wardrobe || [];
  const wardrobeIds = wardrobeStates.map((w) => w.id);
  const settings = manifest.visual_bible.settings || [];

  // Which character + outfit each candidate file belongs to (from its filename).
  const refCharacters: RefCharacter[] =
    characterEntries.length > 0
      ? characterEntries.map(([id, ch]) => ({
          id,
          wardrobeIds: (ch.wardrobe || []).map((w) => w.id),
        }))
      : primaryCharacter
        ? [{ id: null, wardrobeIds: (primaryCharacter.wardrobe || []).map((w) => w.id) }]
        : [];
  const primaryCharacterId =
    characterEntries.find(([, ch]) => ch === primaryCharacter)?.[0] ?? null;
  const activeCharacterId = selectedCharacter || primaryCharacterId;

  // The outfit being worked on. The first outfit is the base look; "" selects it.
  const activeRefKey = referenceKeyFor(wardrobeIds, selectedWardrobe);
  const activeIsBase = isBaseKey(wardrobeIds, activeRefKey);
  const activeLockedRef = activeCharacter?.references?.[activeRefKey] ?? null;
  const activeRefPanels = orderedReferencePanels(activeLockedRef?.panels);
  const baseRefLocked = Boolean(activeCharacter?.references?.[referenceKeyFor(wardrobeIds, null)]);

  const refTargets = new Map(
    project.reference_candidates.map((p) => [p, candidateTarget(p, refCharacters)] as const)
  );
  // Only this outfit's candidates; files whose outfit can't be told from the name stay visible.
  // Omit the active locked composite sheet when it is already shown in Locked Turnaround Panels above.
  const activeLockedSheetPath =
    activeLockedRef && (activeLockedRef.sheet || activeRefPanels.length > 0)
      ? activeLockedRef.sheet
      : null;
  const visibleRefCandidates = project.reference_candidates.filter((p) => {
    if (isInternalSeedArtifact(p)) return false;
    if (activeLockedSheetPath && p === activeLockedSheetPath) return false;
    const target = refTargets.get(p);
    return !target || (target.characterId === activeCharacterId && target.stateKey === activeRefKey);
  });

  const lockedRefLabels = new Map<string, string>();
  const allCharacters =
    characterEntries.length > 0
      ? characterEntries
      : primaryCharacter
        ? [["primary", primaryCharacter] as const]
        : [];
  for (const [cid, ch] of allCharacters) {
    for (const ref of Object.values(ch.references || {})) {
      if (ref.sheet) {
        lockedRefLabels.set(ref.sheet, ch.name || cid);
      }
    }
  }
  const lockedRefPaths = new Set(lockedRefLabels.keys());

  const lockedPlatePaths = new Set(
    settings.map((s) => s.plate).filter((p): p is string => Boolean(p))
  );
  const lockedPlateSheetPaths = new Set(
    settings.map((s) => s.sheet).filter((p): p is string => Boolean(p))
  );
  const visiblePlateCandidates = project.plate_candidates.filter((platePath) => {
    const info = classifyPlateCandidate(platePath, settings);
    if (info.kind === "single_locked" && lockedPlatePaths.has(platePath)) return false;
    if (info.kind === "turnaround_sheet" && lockedPlateSheetPaths.has(platePath)) return false;
    return true;
  });

  const propsList: PropDesign[] = manifest.visual_bible.props ?? [];
  const propCandidates = project.prop_candidates ?? [];
  const lockedPropPaths = new Set(
    propsList.map((p) => p.plate).filter((p): p is string => Boolean(p))
  );
  const visiblePropCandidates = propCandidates.filter((p) => {
    if (isInternalSeedArtifact(p)) return false;
    if (lockedPropPaths.has(p)) return false;
    return true;
  });

  const openAddPropForm = () => {
    setEditingPropId(null);
    setPropNameInput("");
    setPropIdInput("");
    setPropDescInput("");
    setPropSectionsInput("");
    setPropFormOpen(true);
  };

  const openEditPropForm = (prop: PropDesign) => {
    setEditingPropId(prop.id);
    setPropNameInput(prop.name);
    setPropIdInput(prop.id);
    setPropDescInput(prop.description);
    setPropSectionsInput((prop.sections ?? []).join(", "));
    setPropFormOpen(true);
  };

  const handleSaveProp = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = propNameInput.trim();
    if (!cleanName) {
      setError("Prop name is required.");
      return;
    }
    const parsedSections = Array.from(
      new Set(
        propSectionsInput
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean)
      )
    );
    setError(null);
    setBusy("props-save");
    try {
      let nextProps: PropDesign[];
      if (editingPropId) {
        nextProps = propsList.map((p) =>
          p.id === editingPropId
            ? {
                ...p,
                name: cleanName,
                description: propDescInput.trim(),
                sections: parsedSections,
              }
            : p
        );
      } else {
        const nextId = slugifyPropId(
          propIdInput.trim() || cleanName,
          propsList.map((p) => p.id)
        );
        nextProps = [
          ...propsList,
          {
            id: nextId,
            name: cleanName,
            description: propDescInput.trim(),
            sections: parsedSections,
          },
        ];
      }
      const updated = await api.updateBible(project.id, { props: nextProps });
      onUpdated(updated, false);
      setPropFormOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save prop");
    } finally {
      setBusy(null);
    }
  };

  const handleDeleteProp = async (propId: string) => {
    setError(null);
    setBusy("props-save");
    try {
      const nextProps = propsList.filter((p) => p.id !== propId);
      const updated = await api.updateBible(project.id, { props: nextProps });
      onUpdated(updated, false);
      if (selectedProp === propId) setSelectedProp("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove prop");
    } finally {
      setBusy(null);
    }
  };

  const handleGenerateProps = async () => {
    setError(null);
    setBusy("props");
    try {
      const updated = await api.generateProps(project.id, {
        prop: selectedProp || undefined,
        count: 2,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate prop sheets");
    } finally {
      setBusy(null);
    }
  };

  const handleLockProp = async (imagePath: string, propId: string) => {
    setError(null);
    setBusy(imagePath);
    try {
      const updated = await api.lockProp(project.id, {
        image_path: imagePath,
        prop: propId,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to lock prop sheet");
    } finally {
      setBusy(null);
    }
  };

  const handleAddBandMember = async () => {
    if (savingMember || busy) return;
    const trimmedRole = newMemberRole.trim();
    if (!trimmedRole) {
      setError("Enter a role or name for the band member (e.g. Guitarist, Drummer).");
      return;
    }
    const existingIds = new Set(rosterOptions.map((m) => m.id));
    const memberId = uniqueMemberId(trimmedRole, existingIds);
    setError(null);
    setSavingMember(true);
    try {
      const updated = await api.upsertCharacter(project.id, {
        id: memberId,
        name: trimmedRole,
        appearance: newMemberAppearance.trim(),
        invariants: "",
        is_primary: rosterOptions.length === 0,
      });
      onUpdated(updated);
      setSelectedCharacter(memberId);
      setSelectedWardrobe("");
      setNewMemberRole("");
      setNewMemberAppearance("");
      setShowAddMember(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add band member");
    } finally {
      setSavingMember(false);
    }
  };

  const handleDeleteBandMember = async (memberId: string, memberName: string) => {
    if (savingMember || busy || characterEntries.length <= 1) return;
    if (
      typeof window !== "undefined" &&
      !window.confirm(
        `Remove "${memberName}" from the project roster? Their locked references and shot assignments will be removed.`
      )
    ) {
      return;
    }
    setError(null);
    setSavingMember(true);
    try {
      const updated = await api.deleteCharacter(project.id, memberId);
      onUpdated(updated);
      if (selectedCharacter === memberId) {
        setSelectedCharacter("");
        setSelectedWardrobe("");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove band member");
    } finally {
      setSavingMember(false);
    }
  };

  const handleGenerateRefs = async () => {
    setError(null);
    setBusy("refs");
    try {
      const updated = await api.generateReferences(project.id, {
        count: 3,
        character: selectedCharacter || undefined,
        state: selectedWardrobe || undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate cast reference sheets");
    } finally {
      setBusy(null);
    }
  };

  const handleLockRef = async (imagePath: string) => {
    setError(null);
    setBusy(imagePath);
    try {
      // Lock under the outfit the image was generated for, not whatever the dropdown shows.
      const target = refTargets.get(imagePath);
      const updated = await api.lockReference(project.id, {
        image_path: imagePath,
        character: target ? (target.characterId ?? undefined) : selectedCharacter || undefined,
        state: target
          ? target.stateKey === BASE_REFERENCE_KEY
            ? undefined
            : target.stateKey
          : selectedWardrobe || undefined,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to lock reference sheet");
    } finally {
      setBusy(null);
    }
  };

  const handleUploadRef = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const targetProjectId = project.id;
    const reqId = ++refUploadReqIdRef.current;
    const isStale = () =>
      !mountedRef.current ||
      activeProjectIdRef.current !== targetProjectId ||
      refUploadReqIdRef.current !== reqId;
    const charArg = selectedCharacter || undefined;
    const stateArg = selectedWardrobe || undefined;
    setError(null);
    setBusy("upload-ref");
    try {
      const uploadMode = resolveSinglePortraitUploadMode(canGenerateTurnaround, effectiveSeedMode);
      let updated: ProjectDetail;
      if (uploadMode === "generate") {
        try {
          updated = await api.synthesizeCharacterTurnaround(targetProjectId, [file], {
            character: charArg,
            state: stateArg,
            mode: "generate",
            lock: true,
          });
        } catch (synthErr) {
          if (isStale()) return;
          if (!shouldFallbackToDirectUpload(synthErr)) {
            throw synthErr;
          }
          updated = await api.uploadReference(targetProjectId, file, {
            character: charArg,
            state: stateArg,
            single: true,
          });
        }
      } else {
        updated = await api.uploadReference(targetProjectId, file, {
          character: charArg,
          state: stateArg,
          single: true,
        });
      }
      if (isStale()) return;
      onUpdated(updated, false);
    } catch (err) {
      if (!isStale()) {
        setError(err instanceof Error ? err.message : "Failed to upload reference photo");
      }
    } finally {
      if (!isStale()) {
        setBusy(null);
      }
    }
  };

  const clearStagedPhotos = () => {
    setStagedPhotos((prev) => {
      for (const item of prev) {
        URL.revokeObjectURL(item.previewUrl);
      }
      return [];
    });
  };

  const handleQueueMultiPhotos = (e: React.ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(e.target.files || []);
    e.target.value = "";
    if (picked.length === 0) return;
    setError(null);
    const remainingSlots = Math.max(0, MAX_SEED_PHOTOS - stagedPhotos.length);
    if (remainingSlots === 0) {
      setError(`At most ${MAX_SEED_PHOTOS} photos can be staged at once.`);
      return;
    }
    const validPicked = picked.filter((file) => safeSeedImageMimeType(file) !== null);
    if (validPicked.length === 0) {
      setError("Unsupported image format. Use PNG, JPEG, or WebP.");
      return;
    }
    const accepted = validPicked.slice(0, remainingSlots);
    if (validPicked.length < picked.length) {
      setError("Skipped unsupported files. Only PNG, JPEG, and WebP photos are supported.");
    } else if (validPicked.length > remainingSlots) {
      setError(`Only the first ${MAX_SEED_PHOTOS} photos were queued.`);
    }
    const stagedAdditions: StagedSeedPhoto[] = [];
    for (const file of accepted) {
      const previewUrl = createSafeImagePreviewUrl(file);
      if (previewUrl) {
        stagedAdditions.push({ file, angle: "", previewUrl });
      }
    }
    if (stagedAdditions.length === 0) return;
    setStagedPhotos((prev) => {
      const combined = [...prev, ...stagedAdditions];
      if (combined.length > 5) {
        return combined.map((item) => ({ ...item, angle: "" }));
      }
      const defaults = defaultSeedAnglesForCount(
        combined.length,
        effectiveSeedMode === "generate" && seedIncludeBack ? "columns" : "grid"
      );
      const used = new Set(prev.map((p) => p.angle).filter(Boolean));
      const allPrevAuto = prev.every((p) => Boolean(p.angle)) || prev.length === 0;
      if (allPrevAuto) {
        return combined.map((item, idx) => ({
          ...item,
          angle: item.angle || defaults.find((d) => !used.has(d) && Boolean(used.add(d))) || defaults[idx] || "",
        }));
      }
      return combined;
    });
  };

  const handleRemoveStagedPhoto = (index: number) => {
    setStagedPhotos((prev) => {
      const target = prev[index];
      if (target) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((_, idx) => idx !== index);
    });
  };

  const handleChangeStagedAngle = (index: number, nextAngle: string) => {
    setStagedPhotos((prev) =>
      prev.map((item, idx) => (idx === index ? { ...item, angle: nextAngle } : item))
    );
  };

  const handleSubmitMultiPhotos = async () => {
    const check = validateSeedPhotoEntries(
      stagedPhotos.map((p) => ({
        name: p.file.name,
        type: p.file.type,
        size: p.file.size,
        angle: stagedPhotos.length > 5 ? "" : p.angle,
      }))
    );
    if (!check.ok) {
      setError(check.error);
      return;
    }
    const targetProjectId = project.id;
    const reqId = ++refUploadReqIdRef.current;
    const isStale = () =>
      !mountedRef.current ||
      activeProjectIdRef.current !== targetProjectId ||
      refUploadReqIdRef.current !== reqId;
    setError(null);
    setBusy("upload-multi");
    try {
      const angles =
        stagedPhotos.length <= 5 ? stagedPhotos.map((p) => p.angle.trim()) : undefined;
      const updated = await api.uploadReferencesMulti(
        targetProjectId,
        stagedPhotos.map((p) => p.file),
        {
          angles,
          character: selectedCharacter || undefined,
          state: selectedWardrobe || undefined,
          mode: effectiveSeedMode,
          include_back: effectiveSeedMode === "generate" ? seedIncludeBack : true,
          lock: true,
          preserve_uploaded_angles: resolveTurnaroundPreserveUploadedAngles(effectiveSeedMode),
        }
      );
      if (isStale()) return;
      clearStagedPhotos();
      onUpdated(updated, false);
    } catch (err) {
      if (!isStale()) {
        setError(err instanceof Error ? err.message : "Failed to seed reference sheet from photos");
      }
    } finally {
      if (!isStale()) {
        setBusy(null);
      }
    }
  };

  const handleGeneratePlateTurnaround = async (setName: string) => {
    setError(null);
    setBusy(`turnaround:${setName}`);
    try {
      const updated = await api.generatePlateTurnaround(project.id, setName, {
        count: 1,
        lock: true,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : `Failed to generate 4-view turnaround for ${setName}`
      );
    } finally {
      setBusy(null);
    }
  };

  const handleEditPlateInPlace = async (setName: string) => {
    const instruction = plateEditInstruction.trim();
    if (!instruction) return;
    setError(null);
    setBusy(`edit-plate:${setName}`);
    try {
      const updated = await api.editPlate(project.id, setName, {
        instruction,
        count: 1,
        lock: true,
      });
      onUpdated(updated, false);
      setEditingPlateSet(null);
      setPlateEditInstruction("");
    } catch (err) {
      setError(
        err instanceof Error ? err.message : `Failed to edit plate in place for ${setName}`
      );
    } finally {
      setBusy(null);
    }
  };

  const handleUploadBandPhoto = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setError(null);
    setBusy("band-detect");
    try {
      const detected = await api.detectBandMembers(project.id, file);
      setBandDetection(detected);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to detect band members in photo");
    } finally {
      setBusy(null);
    }
  };

  const handleGeneratePlates = async () => {
    setError(null);
    setBusy("plates");
    try {
      const updated = await api.generatePlates(project.id, {
        count: 2,
        set_name: selectedSet || undefined,
        use_style_ref: true,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate set plates");
    } finally {
      setBusy(null);
    }
  };

  const handleLockPlate = async (imagePath: string, setName: string) => {
    setError(null);
    setBusy(imagePath);
    try {
      const updated = await api.lockPlate(project.id, {
        image_path: imagePath,
        set_name: setName,
      });
      onUpdated(updated, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to lock set plate");
    } finally {
      setBusy(null);
    }
  };

  const handleAutoLockAndContinue = async () => {
    setError(null);
    setBusy("autolock");
    try {
      let current = project;
      if (lockedRefPaths.size === 0) {
        // Only a primary character's base-look candidate may become the base sheet.
        const primaryWardrobe = (primaryCharacter?.wardrobe || []).map((w) => w.id);
        const findBaseCandidate = (proj: ProjectDetail) =>
          proj.reference_candidates.find((p) => {
            const t = candidateTarget(p, refCharacters);
            return (
              t !== null &&
              t.kind === "candidate" &&
              t.characterId === primaryCharacterId &&
              isBaseKey(primaryWardrobe, t.stateKey)
            );
          });
        let pick = findBaseCandidate(current);
        if (!pick) {
          current = await api.generateReferences(project.id, { count: 1 });
          pick = findBaseCandidate(current);
        }
        if (pick) {
          current = await api.lockReference(project.id, { image_path: pick });
        }
      }
      onUpdated(current, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not auto-lock cast sheet");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="max-w-5xl mx-auto space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-[#2DD4BF]">
            Characters &amp; Places (Optional)
          </span>
          <h2 className="text-xl font-bold text-[#F4EFE6] mt-0.5">
            Choose how your characters and places look
          </h2>
          <p className="text-xs text-[#A8A095] mt-0.5">
            Lock the look you like and your singer&apos;s face, outfits and places stay the same in
            every shot. Optional: skip it and the AI decides.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={Boolean(busy)}
            onClick={handleAutoLockAndContinue}
            className="px-4 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold cursor-pointer disabled:opacity-50"
          >
            {busy === "autolock" ? "Picking..." : "Let the AI pick & continue"}
          </button>
          <button
            type="button"
            disabled={Boolean(busy)}
            onClick={() => onUpdated(project, true)}
            className="px-5 py-2 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold shadow-lg shadow-[#F26430]/20 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            Continue to Storyboard <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {error && (
        <div className="p-3.5 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
          {error}
        </div>
      )}

      <LiveGenerationBar
        projectId={project.id}
        active={
          busy === "refs" ||
          busy === "plates" ||
          busy === "props" ||
          busy === "autolock" ||
          ((busy === "upload-multi" || busy === "upload-ref") && effectiveSeedMode === "generate") ||
          Boolean(busy?.startsWith("turnaround:"))
        }
        allowInterrupt={!project.demo_mode}
        fallbackLabel={
          busy === "plates" || busy?.startsWith("turnaround:")
            ? "Generating empty set plates & 4-view turnaround..."
            : busy === "props"
              ? "Generating two-angle prop reference sheets..."
              : "Generating character reference sheets..."
        }
      />

      {/* Cast Reference Sheets */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Users className="w-4 h-4 text-[#2DD4BF]" />
            <h3 className="text-sm font-bold text-[#F4EFE6]">Characters</h3>
            {lockedRefPaths.size > 0 && (
              <span className="px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7] font-semibold">
                {lockedRefPaths.size} locked
              </span>
            )}
            <span className="px-2 py-0.5 rounded-full bg-[#12110F] border border-[#2E2B26] text-[10px] text-[#A8A095]">
              {REFERENCE_BG_LABELS[project.pipeline_settings?.reference_background ?? "white"]}
            </span>
            <span className="px-2 py-0.5 rounded-full bg-[#12110F] border border-[#2E2B26] text-[10px] text-[#A8A095]">
              {REFERENCE_LAYOUT_LABELS[project.pipeline_settings?.reference_layout ?? "row"]}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              aria-label="Sheet background"
              title="Reference sheet studio background"
              value={project.pipeline_settings?.reference_background ?? "white"}
              disabled={Boolean(busy)}
              onChange={async (e) => {
                const nextBg = e.target.value as ReferenceBackground;
                setError(null);
                setBusy("ref-settings");
                try {
                  const updated = await api.updateProjectSettings(project.id, {
                    reference_background: nextBg,
                  });
                  onUpdated(updated);
                } catch (err) {
                  setError(
                    err instanceof Error ? err.message : "Failed to update sheet background"
                  );
                } finally {
                  setBusy(null);
                }
              }}
              className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
            >
              <option value="white">White studio (default)</option>
              <option value="grey">18% Mid-Gray flat-lit</option>
            </select>
            <select
              aria-label="Sheet layout"
              title="Reference sheet panel layout"
              value={project.pipeline_settings?.reference_layout ?? "row"}
              disabled={Boolean(busy)}
              onChange={async (e) => {
                const nextLayout = e.target.value as ReferenceSheetLayout;
                setError(null);
                setBusy("ref-settings");
                try {
                  const updated = await api.updateProjectSettings(project.id, {
                    reference_layout: nextLayout,
                  });
                  onUpdated(updated);
                } catch (err) {
                  setError(err instanceof Error ? err.message : "Failed to update sheet layout");
                } finally {
                  setBusy(null);
                }
              }}
              className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
            >
              <option value="row">Row</option>
              <option value="grid">Grid</option>
              <option value="columns">Columns</option>
              <option value="headless_3panel">Headless 3-Panel</option>
            </select>
            {characterEntries.length > 1 && (
              <select
                value={selectedCharacter}
                onChange={(e) => {
                  setSelectedCharacter(e.target.value);
                  setSelectedWardrobe("");
                }}
                className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
              >
                <option value="">Primary Singer</option>
                {characterEntries.map(([id, ch]) => (
                  <option key={id} value={id}>
                    {ch.name || id}
                  </option>
                ))}
              </select>
            )}
            {wardrobeStates.length > 0 && (
              <select
                aria-label="Outfit"
                value={activeRefKey}
                onChange={(e) => setSelectedWardrobe(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
              >
                {wardrobeStates.map((w, idx) => {
                  const locked = Boolean(activeCharacter?.references?.[w.id]);
                  return (
                    <option key={w.id} value={w.id}>
                      {friendlyName(w.id)}
                      {idx === 0 ? " (main outfit)" : ""}
                      {locked ? " ✓" : ""}
                    </option>
                  );
                })}
              </select>
            )}
            <input
              ref={uploadInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              onChange={handleUploadRef}
              className="hidden"
            />
            <input
              ref={multiUploadInputRef}
              type="file"
              multiple
              accept="image/png,image/jpeg,image/webp"
              onChange={handleQueueMultiPhotos}
              className="hidden"
            />
            <input
              ref={bandUploadInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              onChange={handleUploadBandPhoto}
              className="hidden"
            />
            <button
              type="button"
              disabled={Boolean(busy)}
              onClick={() => bandUploadInputRef.current?.click()}
              title="Upload one photo of your whole band and the AI finds each member's face"
              className="px-3.5 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Users className="w-3.5 h-3.5 text-[#F0A500]" />
              {busy === "band-detect" ? "Finding faces..." : "Band photo"}
            </button>
            <button
              type="button"
              disabled={Boolean(busy)}
              onClick={() => multiUploadInputRef.current?.click()}
              className="px-3.5 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Images className="w-3.5 h-3.5 text-[#60A5FA]" />
              <span title="Upload 1–10 photos of the same person to build their look">
                Several photos (1–10)
              </span>
            </button>
            <button
              type="button"
              disabled={Boolean(busy)}
              onClick={() => uploadInputRef.current?.click()}
              title={
                effectiveSeedMode === "generate"
                  ? "Upload a portrait to synthesize and lock a 4-panel turnaround sheet"
                  : "Upload a portrait and lock it directly as the character reference"
              }
              className="px-3.5 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Upload className="w-3.5 h-3.5 text-[#2DD4BF]" />
              {busy === "upload-ref"
                ? effectiveSeedMode === "generate"
                  ? "Synthesizing..."
                  : "Uploading..."
                : effectiveSeedMode === "generate"
                  ? "Upload Photo (4-Panel)"
                  : "Upload Photo (Direct)"}
            </button>
            {canGenerateTurnaround && (
              <select
                aria-label="Portrait upload mode"
                title="Choose whether uploaded portraits synthesize a 4-panel turnaround sheet or lock directly"
                value={effectiveSeedMode}
                disabled={Boolean(busy)}
                onChange={(e) => {
                  userTouchedSeedModeRef.current = true;
                  setSeedMode(e.target.value as ReferenceSeedMode);
                }}
                className="px-2 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#E6DFD3]"
              >
                <option value="generate">Auto 4-Panel</option>
                <option value="direct">Direct Lock</option>
              </select>
            )}
            <button
              type="button"
              disabled={Boolean(busy)}
              onClick={handleGenerateRefs}
              className="px-3.5 py-1.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] text-[#141311] font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Sparkles className="w-3.5 h-3.5" />
              {busy === "refs" ? "Generating..." : "Make 3 options"}
            </button>
          </div>
        </div>

        {/* Cast / Band Roster Quick Strip */}
        <div className="p-2.5 rounded-xl bg-[#191714] border border-[#2E2B26] space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-semibold text-[#A8A095] mr-1">
                Cast Roster ({Math.max(1, rosterOptions.length)}):
              </span>
              {rosterOptions.map((member, idx) => {
                const charObj =
                  manifest.characters?.[member.id] ?? (idx === 0 ? primaryCharacter : undefined);
                const hasLockedRef = Object.keys(charObj?.references || {}).length > 0;
                const isSelected =
                  selectedCharacter === member.id || (!selectedCharacter && idx === 0);
                return (
                  <span
                    key={member.id}
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium border transition ${
                      isSelected
                        ? "bg-[#F26430]/18 text-[#FFB394] border-[#F26430]/50"
                        : "bg-[#12110F] text-[#E6DFD3] border-[#2E2B26]"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedCharacter(
                          idx === 0 && characterEntries.length === 0 ? "" : member.id
                        );
                        setSelectedWardrobe("");
                      }}
                      className="inline-flex items-center gap-1 cursor-pointer"
                    >
                      <span
                        className={`w-1.5 h-1.5 rounded-full ${
                          hasLockedRef ? "bg-[#2DD4BF]" : "bg-[#7D766D]"
                        }`}
                        title={hasLockedRef ? "Reference locked" : "No reference locked yet"}
                      />
                      <span>{member.name}</span>
                    </button>
                    {characterEntries.length > 1 && (
                      <button
                        type="button"
                        disabled={savingMember || Boolean(busy)}
                        onClick={() => void handleDeleteBandMember(member.id, member.name)}
                        title={`Remove ${member.name} from roster`}
                        className="text-[#A8A095] hover:text-[#F6A6A1] cursor-pointer disabled:opacity-40"
                      >
                        <X className="w-2.5 h-2.5" />
                      </button>
                    )}
                  </span>
                );
              })}
            </div>
            {rosterOptions.length < MAX_ROSTER_MEMBERS && (
              <button
                type="button"
                onClick={() => setShowAddMember((v) => !v)}
                className="px-2 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-[11px] font-semibold inline-flex items-center gap-1 cursor-pointer"
              >
                <Plus className="w-3 h-3 text-[#2DD4BF]" />
                {showAddMember ? "Close" : "Add Band Member"}
              </button>
            )}
          </div>

          {showAddMember && (
            <div className="pt-2 border-t border-[#2E2B26] flex flex-wrap items-center gap-2">
              <input
                type="text"
                list="oss-cast-role-presets"
                value={newMemberRole}
                onChange={(e) => setNewMemberRole(e.target.value)}
                placeholder="Role (e.g. Guitarist, Drummer)"
                className="w-44 px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#3A3630] text-xs text-[#F4EFE6]"
              />
              <datalist id="oss-cast-role-presets">
                {BAND_ROLE_PRESETS.map((preset) => (
                  <option key={preset} value={preset} />
                ))}
              </datalist>
              <input
                type="text"
                value={newMemberAppearance}
                onChange={(e) => setNewMemberAppearance(e.target.value)}
                placeholder="Optional appearance / instrument note..."
                className="flex-1 min-w-[180px] px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#3A3630] text-xs text-[#E6DFD3]"
              />
              <button
                type="button"
                disabled={savingMember || !newMemberRole.trim()}
                onClick={() => void handleAddBandMember()}
                className="px-3 py-1.5 rounded-lg bg-[#F26430] hover:bg-[#FF7847] text-[#141311] text-xs font-bold cursor-pointer disabled:opacity-50"
              >
                {savingMember ? "Adding..." : "Add & Select"}
              </button>
            </div>
          )}
        </div>

        {stagedPhotos.length > 0 && (
          <div className="p-4 rounded-xl bg-[#141311] border border-[#3B82F6]/40 space-y-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Images className="w-4 h-4 text-[#60A5FA]" />
                <span className="font-semibold text-[#F4EFE6]">
                  Multi-Photo Character Seeding ({stagedPhotos.length}/{MAX_SEED_PHOTOS})
                </span>
                {stagedPhotos.length > 5 && (
                  <span className="px-2 py-0.5 rounded-full bg-[#3B82F6]/15 text-[#93C5FD] text-[10px]">
                    Auto-assigned collage
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={Boolean(busy) || stagedPhotos.length >= MAX_SEED_PHOTOS}
                  onClick={() => multiUploadInputRef.current?.click()}
                  className="px-2.5 py-1 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] cursor-pointer disabled:opacity-45"
                >
                  + Add More
                </button>
                <button
                  type="button"
                  disabled={Boolean(busy)}
                  onClick={clearStagedPhotos}
                  className="px-2.5 py-1 rounded-lg text-[#A8A095] hover:text-[#F6A6A1] cursor-pointer"
                >
                  Clear
                </button>
              </div>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
              {stagedPhotos.map((item, idx) => (
                <div
                  key={`${item.file.name}-${idx}`}
                  className="rounded-lg bg-[#1D1B18] border border-[#2E2B26] overflow-hidden flex flex-col"
                >
                  <div className="relative aspect-square bg-[#0D0C0A]">
                    <img
                      src={item.previewUrl}
                      alt={item.file.name}
                      className="w-full h-full object-cover"
                    />
                    <button
                      type="button"
                      disabled={Boolean(busy)}
                      onClick={() => handleRemoveStagedPhoto(idx)}
                      aria-label={`Remove ${item.file.name}`}
                      className="absolute top-1 right-1 p-1 rounded-md bg-black/75 text-[#E6DFD3] hover:text-[#E5534B] cursor-pointer"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                  <div className="p-2 space-y-1.5">
                    <div className="text-[10px] text-[#A8A095] truncate" title={item.file.name}>
                      {item.file.name}
                    </div>
                    {stagedPhotos.length <= 5 ? (
                      <select
                        value={item.angle}
                        disabled={Boolean(busy)}
                        onChange={(e) => handleChangeStagedAngle(idx, e.target.value)}
                        aria-label={`Angle for ${item.file.name}`}
                        className="w-full px-1.5 py-1 rounded bg-[#12110F] border border-[#2E2B26] text-[11px] text-[#E6DFD3]"
                      >
                        <option value="">Auto / Unassigned</option>
                        {SEED_ANGLE_OPTIONS.map((angleOpt) => (
                          <option key={angleOpt} value={angleOpt}>
                            {SEED_ANGLE_LABELS[angleOpt] || angleOpt}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <div className="text-[10px] text-[#93C5FD] font-medium">Auto angle</div>
                    )}
                  </div>
                </div>
              ))}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1 border-t border-[#2E2B26]">
              <div className="flex flex-wrap items-center gap-3">
                <label className="inline-flex items-center gap-1.5 text-[#D8D1C6]">
                  <span>Mode:</span>
                  <select
                    value={effectiveSeedMode}
                    disabled={Boolean(busy)}
                    onChange={(e) => {
                      userTouchedSeedModeRef.current = true;
                      setSeedMode(e.target.value as ReferenceSeedMode);
                    }}
                    className="px-2 py-1 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
                  >
                    <option value="direct">Direct Collage &amp; Panels (Instant, No GPU)</option>
                    {canGenerateTurnaround && (
                      <option value="generate">Make a character sheet from my photos</option>
                    )}
                  </select>
                </label>
                {effectiveSeedMode === "generate" && (
                  <label className="inline-flex items-center gap-1.5 text-[#D8D1C6] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={seedIncludeBack}
                      disabled={Boolean(busy)}
                      onChange={(e) => setSeedIncludeBack(e.target.checked)}
                      className="rounded border-[#3A3630] bg-[#12110F] accent-[#2DD4BF]"
                    />
                    <span>Include inferred back view</span>
                  </label>
                )}
              </div>
              <button
                type="button"
                disabled={Boolean(busy)}
                onClick={() => void handleSubmitMultiPhotos()}
                className="px-4 py-1.5 rounded-xl bg-[#3B82F6] hover:bg-[#2563EB] text-white font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Sparkles className="w-3.5 h-3.5" />
                {busy === "upload-multi"
                  ? "Building Sheet..."
                  : effectiveSeedMode === "generate"
                    ? "Synthesize Locked Sheet"
                    : "Build Reference Sheet"}
              </button>
            </div>
          </div>
        )}

        {!(activeLockedRef && (activeLockedRef.sheet || activeRefPanels.length > 0)) && (
          <div className="p-4 rounded-xl bg-[#12110F] border border-dashed border-[#38342E] text-xs text-[#A8A095] space-y-1">
            <div className="font-semibold text-[#E6DFD3]">
              {activeCharacter?.name || "Primary"} · {friendlyName(activeRefKey)}: not locked yet
            </div>
            {activeIsBase ? (
              <p>
                This is the character&apos;s main look. Make options (or upload photos), then lock
                the one you like. Their other outfits are based on it.
              </p>
            ) : baseRefLocked ? (
              <p>
                Options for this outfit are made by editing the locked main outfit, so the face
                stays the same. Make options, then lock the one you like.
              </p>
            ) : (
              <p className="text-[#F0A500]">
                Lock the main outfit ({friendlyName(referenceKeyFor(wardrobeIds, null))}) first.
                Other outfits are made by editing it.
              </p>
            )}
          </div>
        )}

        {activeLockedRef && (activeLockedRef.sheet || activeRefPanels.length > 0) && (
          <div className="p-4 rounded-xl bg-[#12110F] border border-[#1FB6A6]/35 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-[#6CE5D7] inline-flex items-center gap-1.5">
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  Locked Turnaround Panels ({activeCharacter?.name || "Primary"} · {activeRefKey || "base"})
                </span>
                {(() => {
                  const lockedQc = resolveLockedTurnaroundQc(
                    activeLockedRef,
                    project.turnaround_qc
                  );
                  return lockedQc ? <TurnaroundQcBadge qc={lockedQc} /> : null;
                })()}
              </div>
              {activeLockedRef.sheet && (
                <span className="text-[11px] font-mono text-[#A8A095] truncate">
                  {activeLockedRef.sheet}
                </span>
              )}
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-6 gap-2.5">
              {activeLockedRef.sheet && (
                <div className="col-span-2 sm:col-span-2 rounded-lg overflow-hidden border border-[#2E2B26] bg-[#191714] flex flex-col">
                  <img
                    src={projectFileUrl(project.id, activeLockedRef.sheet, project.updated_at)}
                    alt="Locked turnaround sheet"
                    className="w-full flex-1 min-h-[140px] aspect-video object-contain bg-[#12110F]"
                  />
                  <div className="px-2 py-1 text-[10px] text-[#A8A095] font-medium shrink-0">
                    Composite Sheet
                  </div>
                </div>
              )}
              {activeRefPanels.map((panel) => (
                <div
                  key={panel.angle}
                  className="rounded-lg overflow-hidden border border-[#2E2B26] bg-[#191714] flex flex-col"
                >
                  <img
                    src={projectFileUrl(project.id, panel.path, project.updated_at)}
                    alt={`${panel.label} panel`}
                    className="w-full aspect-[3/4] object-contain bg-[#12110F]"
                  />
                  <div className="px-2 py-1 text-[10px] text-[#E6DFD3] font-medium truncate shrink-0">
                    {panel.label}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {visibleRefCandidates.length === 0 ? (
          <div className="p-8 rounded-xl border border-dashed border-[#38342E] bg-[#12110F] text-center text-xs text-[#A8A095]">
            {project.reference_candidates.length > 0 ? (
              <>
                No options for {friendlyName(activeRefKey)} yet. Click
                &ldquo;Make 3 options&rdquo; to make some for this outfit.
              </>
            ) : (
              <>
                Upload 1–10 photos of your lead singer, click &ldquo;Make 3 options&rdquo; to
                preview character reference sheets, or click &ldquo;Let the AI pick &amp;
                continue&rdquo; to skip straight to Storyboard.
              </>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            {visibleRefCandidates.map((candPath, idx) => {
              const isLocked = lockedRefPaths.has(candPath);
              const isSheetFile = candPath.endsWith("_sheet.png");
              const isVideoFile = candPath.toLowerCase().endsWith(".mp4");
              const candQc = project.turnaround_qc?.[candPath];
              const target = refTargets.get(candPath);
              const candidateLabel = target
                ? `${target.stateKey} · ${
                    target.number !== null ? `Candidate #${target.number}` : "Sheet"
                  }${target.kind === "seed" ? " (from photos)" : ""}`
                : `Unsorted #${idx + 1}`;
              const cardClassName = `rounded-xl overflow-hidden border-2 text-left transition bg-[#12110F] ${
                isLocked
                  ? "border-[#1FB6A6] cursor-default"
                  : isVideoFile
                    ? "border-[#2E2B26] cursor-default"
                    : "border-[#2E2B26] hover:border-[#F0A500]/70 cursor-pointer"
              }`;
              const cardContent = (
                <>
                  <div className="aspect-[16/7] bg-[#191714] overflow-hidden relative">
                    {isVideoFile ? (
                      <video
                        src={projectFileUrl(project.id, candPath, project.updated_at)}
                        muted
                        loop
                        playsInline
                        controls
                        className="w-full h-full object-contain"
                      />
                    ) : (
                      <img
                        src={projectFileUrl(project.id, candPath, project.updated_at)}
                        alt={isSheetFile ? "Locked cast reference" : `Cast candidate ${idx + 1}`}
                        className="w-full h-full object-contain"
                      />
                    )}
                    {candQc && (
                      <div className="absolute top-2 right-2">
                        <TurnaroundQcBadge qc={candQc} />
                      </div>
                    )}
                  </div>
                  <div className="p-2.5 flex items-center justify-between gap-2 text-xs">
                    <span className="font-medium text-[#E6DFD3] truncate">
                      {isLocked
                        ? `${lockedRefLabels.get(candPath) || "Locked"} · ${
                            target?.stateKey ?? "reference"
                          }`
                        : isSheetFile && !target
                          ? "Locked Reference"
                          : candidateLabel}
                    </span>
                    <span
                      className={`inline-flex items-center gap-1 font-semibold shrink-0 ${
                        isLocked ? "text-[#2DD4BF]" : isVideoFile ? "text-[#A8A095]" : "text-[#F0A500]"
                      }`}
                    >
                      {isLocked ? (
                        <>
                          <CheckCircle2 className="w-3.5 h-3.5" /> Locked
                        </>
                      ) : isVideoFile ? (
                        "Turnaround"
                      ) : (
                        <>
                          <Lock className="w-3 h-3" /> Lock
                        </>
                      )}
                    </span>
                  </div>
                </>
              );
              return isVideoFile || isLocked ? (
                <div key={candPath} className={cardClassName}>
                  {cardContent}
                </div>
              ) : (
                <button
                  key={candPath}
                  type="button"
                  disabled={Boolean(busy)}
                  onClick={() => {
                    void handleLockRef(candPath);
                  }}
                  className={cardClassName}
                >
                  {cardContent}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Empty Set Plates */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Layers className="w-4 h-4 text-[#2DD4BF]" />
            <h3 className="text-sm font-bold text-[#F4EFE6]">Places</h3>
            {lockedPlatePaths.size > 0 && (
              <span className="px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7] font-semibold">
                {lockedPlatePaths.size} locked
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            {settings.length > 0 && (
              <select
                value={selectedSet}
                onChange={(e) => setSelectedSet(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#E6DFD3]"
              >
                <option value="">All Sets</option>
                {settings.map((s) => (
                  <option key={s.name} value={s.name}>
                    {s.name}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              disabled={Boolean(busy)}
              onClick={handleGeneratePlates}
              className="px-3.5 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Sparkles className="w-3.5 h-3.5 text-[#2DD4BF]" />
              {busy === "plates" ? "Generating..." : "Make place pictures"}
            </button>
          </div>
        </div>

        {settings.length > 0 && (
          <div className="space-y-3">
            {settings.map((s) => {
              const panels = orderedPlatePanels(s.panels);
              const isTurning = busy === `turnaround:${s.name}`;
              return (
                <div
                  key={s.name}
                  className="p-3.5 rounded-xl bg-[#141311] border border-[#2E2B26] space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-[#F4EFE6]">{s.name}</span>
                      {s.plate ? (
                        <span className="px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[10px] text-[#6CE5D7] font-semibold">
                          Primary Plate Locked
                        </span>
                      ) : (
                        <span className="px-2 py-0.5 rounded-full bg-[#26231F] text-[10px] text-[#A8A095]">
                          Lock a picture of this place first
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={Boolean(busy) || !s.plate}
                        onClick={() => {
                          setEditingPlateSet(editingPlateSet === s.name ? null : s.name);
                          setPlateEditInstruction("");
                        }}
                        title={
                          !s.plate
                            ? "Lock a primary set plate first"
                            : "Edit this locked plate in place without regenerating the whole set"
                        }
                        className="px-3 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-45"
                      >
                        {busy === `edit-plate:${s.name}` ? "Editing..." : "Edit Plate (In-Place)"}
                      </button>
                      <button
                        type="button"
                        disabled={Boolean(busy) || !s.plate}
                        onClick={() => void handleGeneratePlateTurnaround(s.name)}
                        title={
                          !s.plate
                            ? "Lock a primary set plate first"
                            : "Generate 4-angle location turnaround sheet (wide, reverse, side, detail)"
                        }
                        className="px-3 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-45"
                      >
                        <Layers className="w-3.5 h-3.5 text-[#2DD4BF]" />
                        {isTurning ? "Making 4 angles..." : "Show this place from 4 angles"}
                      </button>
                    </div>
                  </div>

                  {s.set_dressing && s.set_dressing.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-[#A8A095]">
                      <span className="font-semibold text-[#C8C0B4]">Set dressing:</span>
                      {s.set_dressing.map((item) => (
                        <span
                          key={item}
                          className="px-2 py-0.5 rounded-full bg-[#1E1C18] border border-[#2E2B26]"
                        >
                          {item}
                        </span>
                      ))}
                    </div>
                  )}

                  {editingPlateSet === s.name && (
                    <div className="flex flex-col sm:flex-row gap-2 pt-1">
                      <input
                        type="text"
                        value={plateEditInstruction}
                        onChange={(e) => setPlateEditInstruction(e.target.value)}
                        placeholder="e.g. Move the tabletop lamps closer to the foreground edge"
                        maxLength={800}
                        className="flex-1 px-3 py-1.5 rounded-lg bg-[#191714] border border-[#3A3630] text-xs text-[#F4EFE6] placeholder-[#7C756B]"
                      />
                      <button
                        type="button"
                        disabled={Boolean(busy) || !plateEditInstruction.trim()}
                        onClick={() => void handleEditPlateInPlace(s.name)}
                        className="px-3 py-1.5 rounded-lg bg-[#1FB6A6] hover:bg-[#17A293] text-[#0E0D0B] text-xs font-semibold cursor-pointer disabled:opacity-45"
                      >
                        Apply In-Place Edit
                      </button>
                    </div>
                  )}

                  {(s.plate || s.sheet || panels.length > 0) && (
                    <div className="grid grid-cols-2 sm:grid-cols-6 gap-2.5">
                      {s.plate && (
                        <div className="rounded-lg overflow-hidden border border-[#1FB6A6]/50 bg-[#191714]">
                          <img
                            src={projectFileUrl(project.id, s.plate, project.updated_at)}
                            alt={`${s.name} locked primary plate`}
                            className="w-full aspect-video object-cover"
                          />
                          <div className="px-2 py-1 text-[10px] text-[#6CE5D7] font-semibold truncate">
                            Primary Plate (Locked)
                          </div>
                        </div>
                      )}
                      {s.sheet && (
                        <div className="rounded-lg overflow-hidden border border-[#2E2B26] bg-[#191714]">
                          <img
                            src={projectFileUrl(project.id, s.sheet, project.updated_at)}
                            alt={`${s.name} 2x2 turnaround sheet`}
                            className="w-full aspect-video object-cover"
                          />
                          <div className="px-2 py-1 text-[10px] text-[#A8A095] font-medium">
                            2×2 Turnaround Sheet
                          </div>
                        </div>
                      )}
                      {panels.map((panel) => (
                        <div
                          key={panel.angle}
                          className="rounded-lg overflow-hidden border border-[#1FB6A6]/30 bg-[#191714]"
                        >
                          <img
                            src={projectFileUrl(project.id, panel.path, project.updated_at)}
                            alt={`${s.name} ${panel.label}`}
                            className="w-full aspect-video object-cover"
                          />
                          <div className="px-2 py-1 text-[10px] text-[#6CE5D7] font-semibold truncate">
                            {panel.label}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {visiblePlateCandidates.length === 0 ? (
          <div className="p-6 rounded-xl border border-dashed border-[#38342E] bg-[#12110F] text-center text-xs text-[#A8A095]">
            {lockedPlatePaths.size > 0
              ? "Locked place pictures are shown above. Make more if you want other angles."
              : "Optional: make a picture of each place so it looks the same in every shot."}
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            {visiblePlateCandidates.map((platePath, idx) => {
              const info = classifyPlateCandidate(platePath, settings);
              const matchedSet = info.setName;
              const isLocked = lockedPlatePaths.has(platePath);
              const canLockSingle = info.lockableSingle;
              return (
                <button
                  key={platePath}
                  type="button"
                  disabled={Boolean(busy) || !canLockSingle}
                  onClick={() => {
                    if (canLockSingle) void handleLockPlate(platePath, matchedSet);
                  }}
                  className={`rounded-xl overflow-hidden border-2 text-left transition bg-[#12110F] ${
                    isLocked
                      ? "border-[#1FB6A6] cursor-default"
                      : canLockSingle
                        ? "border-[#2E2B26] hover:border-[#2DD4BF]/70 cursor-pointer"
                        : "border-[#2E2B26] cursor-default opacity-90"
                  }`}
                >
                  <div className="aspect-video bg-[#191714] overflow-hidden">
                    <img
                      src={projectFileUrl(project.id, platePath, project.updated_at)}
                      alt={`${matchedSet} plate ${idx + 1}`}
                      className="w-full h-full object-cover"
                    />
                  </div>
                  <div className="p-2.5 flex items-center justify-between text-xs">
                    <span className="font-medium text-[#E6DFD3] truncate">{matchedSet}</span>
                    <span
                      className={`inline-flex items-center gap-1 font-semibold ${
                        isLocked
                          ? "text-[#2DD4BF]"
                          : canLockSingle
                            ? "text-[#60A5FA]"
                            : "text-[#A8A095]"
                      }`}
                    >
                      {isLocked
                        ? "Locked ✓"
                        : info.kind === "turnaround_sheet"
                          ? "Turnaround Sheet"
                          : info.kind === "turnaround_candidate"
                            ? "Turnaround Candidate"
                            : "Lock"}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Hero Props */}
      <div className="bg-[#1D1B18] border border-[#2E2B26] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Package className="w-4 h-4 text-[#F0A500]" />
            <h3 className="text-sm font-bold text-[#F4EFE6]">Key objects</h3>
            {lockedPropPaths.size > 0 && (
              <span className="px-2 py-0.5 rounded-full bg-[#1FB6A6]/15 border border-[#1FB6A6]/35 text-[11px] text-[#6CE5D7] font-semibold">
                {lockedPropPaths.size} locked
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={Boolean(busy)}
              onClick={openAddPropForm}
              className="px-3 py-1.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Plus className="w-3.5 h-3.5 text-[#F0A500]" />
              Add Prop
            </button>
            {propsList.length > 0 && (
              <>
                <select
                  aria-label="Filter prop to generate"
                  value={selectedProp}
                  onChange={(e) => setSelectedProp(e.target.value)}
                  className="px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-xs text-[#E6DFD3]"
                >
                  <option value="">All Props</option>
                  {propsList.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={Boolean(busy)}
                  onClick={() => void handleGenerateProps()}
                  className="px-3.5 py-1.5 rounded-xl bg-[#F0A500] hover:bg-[#FFB82B] text-[#141311] text-xs font-bold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  {busy === "props" ? "Generating..." : "Make object pictures"}
                </button>
              </>
            )}
          </div>
        </div>

        {propFormOpen && (
          <form
            onSubmit={(e) => void handleSaveProp(e)}
            className="p-4 rounded-xl bg-[#141311] border border-[#3A3630] space-y-3 text-xs"
          >
            <div className="flex items-center justify-between">
              <span className="font-semibold text-[#F4EFE6]">
                {editingPropId ? `Edit Prop (${editingPropId})` : "New Hero Prop"}
              </span>
              <button
                type="button"
                onClick={() => setPropFormOpen(false)}
                className="text-[#A8A095] hover:text-white cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              <label className="space-y-1">
                <span className="text-[11px] text-[#A8A095]">Prop Name</span>
                <input
                  type="text"
                  required
                  placeholder="e.g. Chrome Walkman"
                  value={propNameInput}
                  onChange={(e) => setPropNameInput(e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[11px] text-[#A8A095]">Prop ID (safe identifier)</span>
                <input
                  type="text"
                  disabled={Boolean(editingPropId)}
                  placeholder="auto-slugified (e.g. chrome_walkman)"
                  value={propIdInput}
                  onChange={(e) => setPropIdInput(e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6] font-mono disabled:opacity-60"
                />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="text-[11px] text-[#A8A095]">Visual Description</span>
              <textarea
                rows={2}
                placeholder="Brushed silver cassette player with orange foam headphones..."
                value={propDescInput}
                onChange={(e) => setPropDescInput(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-[11px] text-[#A8A095]">Sections (comma-separated)</span>
              <input
                type="text"
                placeholder="Verse 1, Chorus"
                value={propSectionsInput}
                onChange={(e) => setPropSectionsInput(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-lg bg-[#12110F] border border-[#2E2B26] text-[#F4EFE6]"
              />
            </label>
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setPropFormOpen(false)}
                className="px-3 py-1.5 rounded-lg text-[#A8A095] hover:text-white cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={Boolean(busy)}
                className="px-4 py-1.5 rounded-xl bg-[#1FB6A6] hover:bg-[#25CCBA] text-[#141311] font-bold cursor-pointer disabled:opacity-50"
              >
                {busy === "props-save" ? "Saving..." : editingPropId ? "Save Prop" : "Create Prop"}
              </button>
            </div>
          </form>
        )}

        {propsList.length === 0 ? (
          <div className="p-5 rounded-xl border border-dashed border-[#38342E] bg-[#12110F] text-center text-xs text-[#A8A095]">
            No key objects yet. Add one that appears in several shots (like a guitar or a car) to
            keep it looking the same. The AI adds up to{" "}
            {project.pipeline_settings?.max_props ?? 3} on its own.
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {propsList.map((prop) => (
              <div
                key={prop.id}
                className="p-3.5 rounded-xl bg-[#141311] border border-[#2E2B26] flex gap-3 items-start text-xs"
              >
                {prop.plate ? (
                  <img
                    src={projectFileUrl(project.id, prop.plate, project.updated_at)}
                    alt={`${prop.name} locked sheet`}
                    className="w-24 aspect-video rounded-lg object-cover border border-[#1FB6A6]/50 shrink-0"
                  />
                ) : (
                  <div className="w-24 aspect-video rounded-lg bg-[#191714] border border-dashed border-[#38342E] flex items-center justify-center text-[10px] text-[#7D766D] shrink-0 text-center px-1">
                    Not locked yet
                  </div>
                )}
                <div className="flex-1 min-w-0 space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#F4EFE6] truncate">{prop.name}</span>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        disabled={Boolean(busy)}
                        aria-label={`Edit ${prop.name}`}
                        onClick={() => openEditPropForm(prop)}
                        className="p-1 rounded hover:bg-[#26231F] text-[#A8A095] hover:text-white cursor-pointer"
                      >
                        <Pencil className="w-3.5 h-3.5" />
                      </button>
                      <button
                        type="button"
                        disabled={Boolean(busy)}
                        aria-label={`Delete ${prop.name}`}
                        onClick={() => void handleDeleteProp(prop.id)}
                        className="p-1 rounded hover:bg-[#E5534B]/15 text-[#A8A095] hover:text-[#F6A6A1] cursor-pointer"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                  <div className="text-[10px] font-mono text-[#7D766D]">@{prop.id}</div>
                  {prop.description && (
                    <p className="text-[11px] text-[#A8A095] line-clamp-2">{prop.description}</p>
                  )}
                  {prop.sections && prop.sections.length > 0 && (
                    <div className="text-[10px] text-[#2DD4BF]">{prop.sections.join(" · ")}</div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {visiblePropCandidates.length > 0 && (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-2">
            {visiblePropCandidates.map((candPath, idx) => {
              const info = classifyPropCandidate(candPath, propsList);
              return (
                <button
                  key={candPath}
                  type="button"
                  disabled={Boolean(busy) || !info.lockable}
                  onClick={() => {
                    if (info.lockable) void handleLockProp(candPath, info.propId);
                  }}
                  className={`rounded-xl overflow-hidden border-2 text-left transition bg-[#12110F] ${
                    info.lockable
                      ? "border-[#2E2B26] hover:border-[#F0A500]/75 cursor-pointer"
                      : "border-[#2E2B26] cursor-default opacity-80"
                  }`}
                >
                  <div className="aspect-video bg-[#191714] overflow-hidden">
                    <img
                      src={projectFileUrl(project.id, candPath, project.updated_at)}
                      alt={`${info.propName} candidate ${idx + 1}`}
                      className="w-full h-full object-cover"
                    />
                  </div>
                  <div className="p-2.5 flex items-center justify-between text-xs">
                    <span className="font-medium text-[#E6DFD3] truncate">{info.propName}</span>
                    <span className="font-semibold text-[#F0A500]">
                      {info.lockable ? "Lock" : "Candidate"}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {bandDetection && (
        <BandPhotoModal
          projectId={project.id}
          projectUpdatedAt={project.updated_at}
          detection={bandDetection}
          onClose={() => setBandDetection(null)}
          onCommitted={(updated) => {
            setBandDetection(null);
            onUpdated(updated, false);
          }}
        />
      )}
    </div>
  );
};
