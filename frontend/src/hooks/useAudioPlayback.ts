// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";

// Ensure only one <audio> element plays across the studio at a time.
let activeAudio: HTMLAudioElement | null = null;

export interface AudioPlayback {
  audioRef: React.RefObject<HTMLAudioElement>;
  playing: boolean;
  currentTime: number;
  duration: number;
  error: boolean;
  togglePlay: () => void;
  seek: (seconds: number) => void;
  mediaProps: {
    onLoadedMetadata: (e: React.SyntheticEvent<HTMLAudioElement>) => void;
    onTimeUpdate: (e: React.SyntheticEvent<HTMLAudioElement>) => void;
    onPlay: () => void;
    onPause: () => void;
    onError: () => void;
  };
}

export function useAudioPlayback(src: string): AudioPlayback {
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [error, setError] = useState(false);

  useEffect(() => {
    setPlaying(false);
    setCurrentTime(0);
    setDuration(0);
    setError(false);
  }, [src]);

  useEffect(() => {
    const audio = audioRef.current;
    return () => {
      if (audio) {
        audio.pause();
        if (activeAudio === audio) {
          activeAudio = null;
        }
      }
    };
  }, []);

  const togglePlay = useCallback(() => {
    const audio = audioRef.current;
    if (!audio) return;
    if (audio.paused) {
      if (activeAudio && activeAudio !== audio) {
        activeAudio.pause();
      }
      activeAudio = audio;
      Promise.resolve(audio.play()).catch(() => setError(true));
    } else {
      audio.pause();
    }
  }, []);

  const seek = useCallback((seconds: number) => {
    if (audioRef.current) {
      audioRef.current.currentTime = seconds;
    }
    setCurrentTime(seconds);
  }, []);

  return {
    audioRef,
    playing,
    currentTime,
    duration,
    error,
    togglePlay,
    seek,
    mediaProps: {
      onLoadedMetadata: (e) => setDuration(e.currentTarget.duration),
      onTimeUpdate: (e) => setCurrentTime(e.currentTarget.currentTime),
      onPlay: () => setPlaying(true),
      onPause: () => setPlaying(false),
      onError: () => setError(true),
    },
  };
}
