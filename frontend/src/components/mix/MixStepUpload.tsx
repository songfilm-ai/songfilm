// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowRight,
  ArrowUp,
  GripVertical,
  Loader2,
  Music,
  Sparkles,
  Trash2,
  UploadCloud,
} from "lucide-react";
import type { QueuedMixTrack } from "../../hooks/useMixTracks";
import { formatAudioDuration } from "../../lib/mixHelpers";
import type { TrackMismatch } from "../../types";

interface MixStepUploadProps {
  tracks: QueuedMixTrack[];
  readyCount: number;
  mismatches: TrackMismatch[];
  validating: boolean;
  loadingSample: boolean;
  uploadNotice: string | null;
  onAddFiles: (files: File[]) => void;
  onLoadSample: () => void;
  onRemoveTrack: (localId: string) => void;
  onClearAll: () => void;
  onReorder: (fromLocalId: string, toLocalId: string) => void;
  onMoveByOffset: (localId: string, delta: -1 | 1) => void;
  onNext: () => void;
}

export const MixStepUpload: React.FC<MixStepUploadProps> = ({
  tracks,
  readyCount,
  mismatches,
  validating,
  loadingSample,
  uploadNotice,
  onAddFiles,
  onLoadSample,
  onRemoveTrack,
  onClearAll,
  onReorder,
  onMoveByOffset,
  onNext,
}) => {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [draggingOver, setDraggingOver] = useState(false);
  const [draggedId, setDraggedId] = useState<string | null>(null);

  const canContinue = readyCount >= 2 && mismatches.length === 0 && !validating;
  const modeLabel =
    readyCount > 2
      ? `${readyCount} tracks ready · ${readyCount}-track continuous setlist`
      : readyCount === 2
        ? "2 tracks ready · two-track transition mix"
        : "Add at least two WAV or MP3 files to start mixing.";

  const handleFiles = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    onAddFiles(Array.from(fileList));
  };

  return (
    <div className="space-y-6">
      {/* Banner */}
      <div className="bg-[#171613] border border-[#2E2B26] border-l-[3px] border-l-[#2DD4BF] rounded-2xl p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wider text-[#2DD4BF]">
            Step 1 · Track Queue &amp; Format Parity
          </span>
          <h2 className="text-xl font-bold text-[#F4EFE6] mt-0.5">Add &amp; Order Your Tracks</h2>
          <p className="text-xs text-[#A8A095] mt-1">
            Upload WAV or MP3 masters in playback order. WeaveShift validates sample rate, channels,
            and lossless bit depth up front — zero silent resampling.
          </p>
        </div>
        <button
          type="button"
          disabled={loadingSample}
          onClick={onLoadSample}
          className="px-4 py-2.5 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold inline-flex items-center gap-2 shrink-0 cursor-pointer disabled:opacity-50 transition"
        >
          <Sparkles className="w-4 h-4 text-[#F0A500]" />
          {loadingSample ? "Synthesizing 3 Tracks..." : "Load Sample Setlist (3 Tracks)"}
        </button>
      </div>

      {uploadNotice && (
        <div className="p-3.5 rounded-xl bg-[#F0A500]/10 border border-[#F0A500]/35 text-[#F8C85C] text-xs flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 text-[#F0A500]" />
          <span>{uploadNotice}</span>
        </div>
      )}

      {/* Dropzone */}
      <div
        role="button"
        tabIndex={0}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDraggingOver(true);
        }}
        onDragLeave={() => setDraggingOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDraggingOver(false);
          handleFiles(e.dataTransfer.files);
        }}
        className={`rounded-2xl border-2 border-dashed px-6 py-10 text-center cursor-pointer transition ${
          draggingOver
            ? "border-[#F26430] bg-[#F26430]/10"
            : "border-[#3A3630] bg-[#171613] hover:border-[#F26430]/60 hover:bg-[#1D1B18]"
        }`}
      >
        <div className="w-12 h-12 rounded-2xl bg-[#26231F] border border-[#3A3630] flex items-center justify-center mx-auto mb-3 text-[#2DD4BF]">
          <UploadCloud className="w-6 h-6" />
        </div>
        <p className="text-sm font-semibold text-[#F4EFE6]">
          Drop WAV or MP3 tracks here, or{" "}
          <span className="text-[#F26430] underline underline-offset-4">browse files</span>
        </p>
        <p className="text-xs text-[#A8A095] mt-1">{modeLabel}</p>
        <input
          ref={inputRef}
          type="file"
          accept=".wav,.wave,.mp3,audio/wav,audio/mpeg"
          multiple
          className="hidden"
          onChange={(e) => {
            handleFiles(e.target.files);
            e.target.value = "";
          }}
        />
      </div>

      {/* Track Queue */}
      {tracks.length > 0 && (
        <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-bold text-[#F4EFE6] flex items-center gap-1.5">
              <Music className="w-4 h-4 text-[#2DD4BF]" />
              Playback Order ({tracks.length} {tracks.length === 1 ? "track" : "tracks"})
            </span>
            <button
              type="button"
              onClick={onClearAll}
              className="text-xs text-[#A8A095] hover:text-[#F6A6A1] cursor-pointer transition"
            >
              Clear all
            </button>
          </div>

          <div className="space-y-2">
            {tracks.map((track, idx) => (
              <div
                key={track.localId}
                draggable
                onDragStart={() => setDraggedId(track.localId)}
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  if (draggedId && draggedId !== track.localId) {
                    onReorder(draggedId, track.localId);
                  }
                  setDraggedId(null);
                }}
                onDragEnd={() => setDraggedId(null)}
                className={`flex items-center gap-3 rounded-xl border px-3.5 py-2.5 transition ${
                  track.status === "error"
                    ? "bg-[#E5534B]/10 border-[#E5534B]/40"
                    : draggedId === track.localId
                      ? "bg-[#F26430]/12 border-[#F26430]/60 opacity-70"
                      : "bg-[#12110F] border-[#2E2B26]"
                }`}
              >
                <span
                  title="Drag to reorder"
                  className="text-[#948C82] hover:text-[#E6DFD3] cursor-grab shrink-0"
                >
                  <GripVertical className="w-4 h-4" />
                </span>
                <span className="w-6 h-6 rounded-full bg-[#26231F] border border-[#3A3630] text-[#E6DFD3] text-[11px] font-mono font-bold flex items-center justify-center shrink-0">
                  {idx + 1}
                </span>

                <div className="min-w-0 flex-1">
                  <div className="text-xs font-semibold text-[#F4EFE6] truncate">{track.name}</div>
                  {track.status === "uploading" && (
                    <div className="text-[11px] text-[#FFB394] flex items-center gap-1 mt-0.5">
                      <Loader2 className="w-3 h-3 animate-spin" /> Uploading &amp; validating…
                    </div>
                  )}
                  {track.status === "done" && track.info && (
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-[#A8A095] mt-0.5">
                      <span>{formatAudioDuration(track.info.duration_sec)}</span>
                      <span>·</span>
                      <span>{(track.info.samplerate / 1000).toFixed(1)} kHz</span>
                      <span>·</span>
                      <span>{track.info.channels === 2 ? "Stereo" : `${track.info.channels}ch`}</span>
                      <span>·</span>
                      <span className="font-mono text-[#D8D1C6]">{track.info.subtype}</span>
                    </div>
                  )}
                  {track.status === "error" && (
                    <div className="text-[11px] text-[#F6A6A1] mt-0.5">{track.error}</div>
                  )}
                </div>

                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    disabled={idx === 0}
                    aria-label={`Move ${track.name} up`}
                    onClick={() => onMoveByOffset(track.localId, -1)}
                    className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#26231F] disabled:opacity-30 cursor-pointer transition"
                  >
                    <ArrowUp className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={idx === tracks.length - 1}
                    aria-label={`Move ${track.name} down`}
                    onClick={() => onMoveByOffset(track.localId, 1)}
                    className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#F4EFE6] hover:bg-[#26231F] disabled:opacity-30 cursor-pointer transition"
                  >
                    <ArrowDown className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label={`Remove ${track.name}`}
                    onClick={() => onRemoveTrack(track.localId)}
                    className="p-1.5 rounded-lg text-[#A8A095] hover:text-[#E5534B] hover:bg-[#26231F] cursor-pointer transition"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>

          {validating && (
            <p className="text-xs text-[#A8A095] flex items-center gap-1.5 pt-1">
              <Loader2 className="w-3.5 h-3.5 animate-spin text-[#F26430]" />
              Checking format parity across tracks…
            </p>
          )}

          {!validating && mismatches.length > 0 && (
            <div className="p-4 rounded-xl bg-[#E5534B]/10 border border-[#E5534B]/35 text-[#F6A6A1] text-xs space-y-2">
              <div className="font-semibold flex items-center gap-1.5 text-[#F6A6A1]">
                <AlertTriangle className="w-4 h-4 shrink-0 text-[#E5534B]" />
                Audio format mismatch detected
              </div>
              <ul className="list-disc pl-5 space-y-0.5 text-[#F6A6A1]/90">
                {mismatches.map((m, i) => (
                  <li key={`${m.track_id}-${m.field}-${i}`}>
                    <span className="font-mono">{m.field}</span>: {String(m.first_value)} vs{" "}
                    {String(m.value)}
                  </li>
                ))}
              </ul>
              <p className="text-[#F6A6A1]/80">
                All tracks in a mix must share sample rate and channel count (and subtype for all-WAV
                sets). Re-export the mismatched track or remove it to proceed.
              </p>
            </div>
          )}
        </div>
      )}

      <div className="flex justify-end">
        <button
          type="button"
          disabled={!canContinue}
          onClick={onNext}
          className="px-5 py-2.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] disabled:opacity-40 text-[#12110F] text-xs font-bold inline-flex items-center gap-2 shadow-md shadow-[#F26430]/20 cursor-pointer disabled:cursor-not-allowed transition"
        >
          Continue to Profile
          <ArrowRight className="w-4 h-4" />
        </button>
      </div>
    </div>
  );
};
