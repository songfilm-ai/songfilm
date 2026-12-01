// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React from "react";
import { AlertCircle, Download, Pause, Play } from "lucide-react";
import { mixFileUrl } from "../../api";
import { useAudioPlayback } from "../../hooks/useAudioPlayback";
import { formatAudioDuration } from "../../lib/mixHelpers";

interface MixAudioPlayerProps {
  fileId: string;
  label?: string;
}

export const MixAudioPlayer: React.FC<MixAudioPlayerProps> = ({ fileId, label }) => {
  const src = mixFileUrl(fileId);
  const { audioRef, playing, currentTime, duration, error, togglePlay, seek, mediaProps } =
    useAudioPlayback(src);

  return (
    <div className="rounded-2xl border border-[#2DD4BF]/30 bg-[#171613] p-5 space-y-3">
      <audio ref={audioRef} src={src} preload="metadata" {...mediaProps} />
      {label && <div className="text-xs font-semibold text-[#2DD4BF]">{label}</div>}

      {error ? (
        <div className="flex items-center gap-2 text-xs text-[#F6A6A1]">
          <AlertCircle className="w-4 h-4 shrink-0 text-[#E5534B]" />
          <span>This mix audio could not be loaded.</span>
        </div>
      ) : (
        <div className="flex flex-wrap sm:flex-nowrap items-center gap-4">
          <button
            type="button"
            onClick={togglePlay}
            aria-label={playing ? "Pause mix" : "Play mix"}
            className="w-11 h-11 rounded-full bg-[#F26430] hover:bg-[#FF7847] text-[#12110F] flex items-center justify-center shadow-md shadow-[#F26430]/20 shrink-0 cursor-pointer transition"
          >
            {playing ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4 ml-0.5" />}
          </button>

          <div className="flex-1 min-w-[180px] space-y-1.5">
            <input
              type="range"
              min={0}
              max={duration || 0}
              step={0.1}
              value={currentTime}
              onChange={(e) => seek(Number(e.target.value))}
              aria-label="Seek mix playback"
              className="w-full h-1.5 rounded-full bg-[#26231F] accent-[#2DD4BF] cursor-pointer"
            />
            <div className="flex justify-between text-[11px] font-mono tabular-nums text-[#A8A095]">
              <span>{formatAudioDuration(currentTime)}</span>
              <span>{formatAudioDuration(duration)}</span>
            </div>
          </div>

          <a
            href={src}
            download
            className="px-3.5 py-2 rounded-xl bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-[#F4EFE6] text-xs font-semibold inline-flex items-center gap-1.5 shrink-0 transition"
          >
            <Download className="w-3.5 h-3.5 text-[#2DD4BF]" />
            Download
          </a>
        </div>
      )}
    </div>
  );
};

interface MixTransitionPreviewPlayerProps {
  label: string;
  fileId: string;
}

export const MixTransitionPreviewPlayer: React.FC<MixTransitionPreviewPlayerProps> = ({
  label,
  fileId,
}) => {
  const src = mixFileUrl(fileId);
  const { audioRef, playing, currentTime, duration, error, togglePlay, seek, mediaProps } =
    useAudioPlayback(src);

  return (
    <div className="flex items-center gap-3 rounded-xl border border-[#2E2B26] bg-[#12110F] px-3 py-2.5">
      <audio ref={audioRef} src={src} preload="none" {...mediaProps} />
      <button
        type="button"
        onClick={togglePlay}
        disabled={error}
        aria-label={playing ? `Pause ${label}` : `Play ${label}`}
        className="w-8 h-8 rounded-full bg-[#26231F] hover:bg-[#F26430] border border-[#3A3630] hover:border-[#F26430] text-[#F4EFE6] hover:text-[#12110F] flex items-center justify-center shrink-0 cursor-pointer disabled:opacity-40 transition"
      >
        {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5 ml-0.5" />}
      </button>

      <div className="min-w-0 flex-1 space-y-1">
        <p className="truncate text-xs font-medium text-[#E6DFD3]">{label}</p>
        {error ? (
          <p className="text-[11px] text-[#F6A6A1] flex items-center gap-1">
            <AlertCircle className="w-3 h-3 shrink-0 text-[#E5534B]" /> Preview unavailable
          </p>
        ) : (
          <input
            type="range"
            min={0}
            max={duration || 0}
            step={0.1}
            value={currentTime}
            onChange={(e) => seek(Number(e.target.value))}
            aria-label={`Seek ${label}`}
            className="w-full h-1 rounded-full bg-[#26231F] accent-[#F26430] cursor-pointer"
          />
        )}
      </div>

      {!error && (
        <span className="text-[11px] font-mono tabular-nums text-[#A8A095] shrink-0">
          {formatAudioDuration(currentTime)} / {formatAudioDuration(duration)}
        </span>
      )}
    </div>
  );
};
