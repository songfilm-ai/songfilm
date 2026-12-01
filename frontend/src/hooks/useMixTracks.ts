// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, mixApi } from "../api";
import type { MixTrackInfo, TrackMismatch } from "../types";

export interface QueuedMixTrack {
  localId: string;
  name: string;
  status: "uploading" | "done" | "error";
  info?: MixTrackInfo;
  error?: string;
}

function makeLocalId(): string {
  return `track-${Math.random().toString(36).slice(2, 10)}-${Date.now()}`;
}

export function useMixTracks() {
  const [tracks, setTracks] = useState<QueuedMixTrack[]>([]);
  const [mismatches, setMismatches] = useState<TrackMismatch[]>([]);
  const [validating, setValidating] = useState(false);
  const [loadingSample, setLoadingSample] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const validationRunId = useRef(0);

  const addFiles = useCallback((files: File[]) => {
    setUploadNotice(null);
    const accepted = files.filter(
      (f) => /\.(wav|wave|mp3)$/i.test(f.name) || f.type === "audio/wav" || f.type === "audio/mpeg"
    );
    if (accepted.length !== files.length) {
      setUploadNotice("Skipped unsupported files — WeaveShift accepts WAV and MP3 audio.");
    }
    if (accepted.length === 0) return;

    const queued: QueuedMixTrack[] = accepted.map((file) => ({
      localId: makeLocalId(),
      name: file.name,
      status: "uploading",
    }));
    setTracks((prev) => [...prev, ...queued]);

    for (let i = 0; i < accepted.length; i++) {
      const file = accepted[i];
      const item = queued[i];
      mixApi
        .uploadTrack(file)
        .then((info) => {
          setTracks((prev) =>
            prev.map((t) =>
              t.localId === item.localId ? { ...t, name: info.filename, status: "done", info } : t
            )
          );
        })
        .catch((err: unknown) => {
          const message =
            err instanceof ApiError
              ? err.message
              : err instanceof Error
                ? err.message
                : "Upload failed";
          setTracks((prev) =>
            prev.map((t) =>
              t.localId === item.localId ? { ...t, status: "error", error: message } : t
            )
          );
        });
    }
  }, []);

  const loadSampleSetlist = useCallback(async () => {
    setUploadNotice(null);
    setLoadingSample(true);
    try {
      const sampleTracks = await mixApi.loadSampleTracks();
      const items: QueuedMixTrack[] = sampleTracks.map((info) => ({
        localId: makeLocalId(),
        name: info.filename,
        status: "done",
        info,
      }));
      setTracks(items);
    } catch (err) {
      setUploadNotice(
        err instanceof Error ? err.message : "Failed to synthesize sample mix tracks."
      );
    } finally {
      setLoadingSample(false);
    }
  }, []);

  const removeTrack = useCallback((localId: string) => {
    setTracks((prev) => prev.filter((t) => t.localId !== localId));
  }, []);

  const clearAll = useCallback(() => {
    setTracks([]);
    setMismatches([]);
    setUploadNotice(null);
  }, []);

  const reorder = useCallback((fromLocalId: string, toLocalId: string) => {
    setTracks((prev) => {
      const fromIdx = prev.findIndex((t) => t.localId === fromLocalId);
      const toIdx = prev.findIndex((t) => t.localId === toLocalId);
      if (fromIdx === -1 || toIdx === -1 || fromIdx === toIdx) return prev;
      const next = prev.slice();
      const [moved] = next.splice(fromIdx, 1);
      next.splice(toIdx, 0, moved);
      return next;
    });
  }, []);

  const moveByOffset = useCallback((localId: string, delta: -1 | 1) => {
    setTracks((prev) => {
      const idx = prev.findIndex((t) => t.localId === localId);
      const target = idx + delta;
      if (idx === -1 || target < 0 || target >= prev.length) return prev;
      const next = prev.slice();
      const [moved] = next.splice(idx, 1);
      next.splice(target, 0, moved);
      return next;
    });
  }, []);

  const readyTracks = useMemo(
    () => tracks.filter((t) => t.status === "done" && Boolean(t.info)),
    [tracks]
  );

  const readyTrackIds = useMemo(() => readyTracks.map((t) => t.info!.id), [readyTracks]);
  const readyTrackKey = readyTrackIds.join(",");

  useEffect(() => {
    const runId = ++validationRunId.current;
    if (readyTrackIds.length < 2) {
      setMismatches([]);
      setValidating(false);
      return;
    }
    setValidating(true);
    mixApi
      .validateTrackSet(readyTrackIds)
      .then((res) => {
        if (validationRunId.current !== runId) return;
        setMismatches(res.mismatches);
      })
      .catch((err: unknown) => {
        if (validationRunId.current !== runId) return;
        setUploadNotice(
          err instanceof Error ? `Compatibility check failed: ${err.message}` : "Compatibility check failed"
        );
      })
      .finally(() => {
        if (validationRunId.current === runId) setValidating(false);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyTrackKey]);

  return {
    tracks,
    readyTracks,
    readyTrackIds,
    mismatches,
    validating,
    loadingSample,
    uploadNotice,
    addFiles,
    loadSampleSetlist,
    removeTrack,
    clearAll,
    reorder,
    moveByOffset,
  };
}
