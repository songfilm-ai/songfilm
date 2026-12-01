// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import React, { useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  Code2,
  Disc3,
  Film,
  Heart,
  Loader2,
  Music2,
  Sparkles,
  Wand2,
  Waves,
  Wind,
} from "lucide-react";
import { mixApi } from "../../api";
import type { ProfileSuggestion } from "../../lib/mixHelpers";
import type { ScoringProfile } from "../../types";

interface ProfileTheme {
  accentBar: string;
  iconBg: string;
  icon: React.ComponentType<{ className?: string }>;
}

const PROFILE_THEMES: Record<string, ProfileTheme> = {
  edm: {
    accentBar: "bg-[#F26430]",
    iconBg: "bg-[#F26430]/15 text-[#F26430] border border-[#F26430]/30",
    icon: Sparkles,
  },
  smooth: {
    accentBar: "bg-[#2DD4BF]",
    iconBg: "bg-[#2DD4BF]/15 text-[#2DD4BF] border border-[#2DD4BF]/30",
    icon: Wind,
  },
  vocal_trance: {
    accentBar: "bg-[#60A5FA]",
    iconBg: "bg-[#3B82F6]/15 text-[#60A5FA] border border-[#3B82F6]/30",
    icon: Waves,
  },
  vocal_trance_strict: {
    accentBar: "bg-[#3B82F6]",
    iconBg: "bg-[#3B82F6]/15 text-[#93C5FD] border border-[#3B82F6]/30",
    icon: Waves,
  },
  lounge: {
    accentBar: "bg-[#F0A500]",
    iconBg: "bg-[#F0A500]/15 text-[#F0A500] border border-[#F0A500]/30",
    icon: Disc3,
  },
  jazz: {
    accentBar: "bg-[#2DD4BF]",
    iconBg: "bg-[#2DD4BF]/15 text-[#6CE5D7] border border-[#2DD4BF]/30",
    icon: Music2,
  },
  heart: {
    accentBar: "bg-[#F26430]",
    iconBg: "bg-[#F26430]/15 text-[#FFB394] border border-[#F26430]/30",
    icon: Heart,
  },
  cinematic: {
    accentBar: "bg-[#F0A500]",
    iconBg: "bg-[#F0A500]/15 text-[#F8C85C] border border-[#F0A500]/30",
    icon: Film,
  },
};

const DEFAULT_CUSTOM_TOML = `name = "custom_mix"
description = "Custom WeaveShift scoring profile"

[weights]
vocal_collision = 1.2
beat_alignment = 1.0
energy = 1.0
loudness = 1.0
compatibility = 1.0

[preferences]
target_overlap_sec = 4.0
preferred_overlap_min_sec = 2.0
preferred_overlap_max_sec = 8.0
prefer_beat_alignment = true
prefer_vocal_safety = true

[limits]
max_abs_b_gain_db = 4.0
max_tail_trim_sec = 8.0
max_b_cue_sec = 10.0
max_vocal_collision_score = 0.30
`;

interface MixStepProfileProps {
  profiles: ScoringProfile[];
  loading: boolean;
  loadError: string | null;
  selectedProfile: string;
  useCustomToml: boolean;
  customToml: string;
  suggestion: ProfileSuggestion | null;
  onSelectProfile: (name: string) => void;
  onToggleCustomToml: (enabled: boolean) => void;
  onCustomTomlChange: (toml: string) => void;
  onBack: () => void;
  onNext: () => void;
}

export const MixStepProfile: React.FC<MixStepProfileProps> = ({
  profiles,
  loading,
  loadError,
  selectedProfile,
  useCustomToml,
  customToml,
  suggestion,
  onSelectProfile,
  onToggleCustomToml,
  onCustomTomlChange,
  onBack,
  onNext,
}) => {
  const [validatingToml, setValidatingToml] = useState(false);
  const [tomlValidation, setTomlValidation] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);

  const handleValidateToml = async () => {
    setValidatingToml(true);
    setTomlValidation(null);
    try {
      const parsed = await mixApi.validateProfileToml(customToml);
      setTomlValidation({
        ok: true,
        message: `Valid profile "${parsed.name}" (target overlap ${parsed.preferences.target_overlap_sec}s).`,
      });
    } catch (err) {
      setTomlValidation({
        ok: false,
        message: err instanceof Error ? err.message : "Invalid profile TOML.",
      });
    } finally {
      setValidatingToml(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="bg-[#171613] border border-[#2E2B26] border-l-[3px] border-l-[#2DD4BF] rounded-2xl p-6">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-[#2DD4BF]">
          Step 2 · Transition Scoring Profile
        </span>
        <h2 className="text-xl font-bold text-[#F4EFE6] mt-0.5">Choose a Mixing Vibe</h2>
        <p className="text-xs text-[#A8A095] mt-1">
          Profiles tune how WeaveShift weighs vocal safety, beat alignment, overlap length, energy
          matching, and tail trimming — or supply your own TOML profile below.
        </p>
      </div>

      {suggestion && (
        <div className="p-3.5 rounded-xl bg-[#F0A500]/10 border border-[#F0A500]/35 text-[#F8C85C] text-xs flex items-start gap-2.5">
          <Wand2 className="w-4 h-4 text-[#F0A500] mt-0.5 shrink-0" />
          <span>
            Suggested starting profile:{" "}
            <strong className="capitalize text-[#F4EFE6]">
              {suggestion.profileName.replace(/_/g, " ")}
            </strong>{" "}
            ({suggestion.reason}). Feel free to pick any profile below.
          </span>
        </div>
      )}

      {loading && (
        <div className="flex items-center gap-2 text-xs text-[#A8A095] py-6">
          <Loader2 className="w-4 h-4 animate-spin text-[#F26430]" />
          Loading built-in WeaveShift profiles…
        </div>
      )}

      {loadError && (
        <div className="p-4 rounded-xl bg-[#E5534B]/12 border border-[#E5534B]/35 text-[#F6A6A1] text-xs">
          Failed to load profiles: {loadError}
        </div>
      )}

      {!loading && !loadError && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {profiles.map((profile) => {
            const isSelected = !useCustomToml && profile.name === selectedProfile;
            const isSuggested = suggestion?.profileName === profile.name;
            const theme = PROFILE_THEMES[profile.name] ?? {
              accentBar: "bg-[#A8A095]",
              iconBg: "bg-[#26231F] text-[#E6DFD3] border border-[#3A3630]",
              icon: Disc3,
            };
            const Icon = theme.icon;

            return (
              <button
                key={profile.name}
                type="button"
                onClick={() => {
                  onToggleCustomToml(false);
                  onSelectProfile(profile.name);
                }}
                className={`relative text-left rounded-2xl border p-4 overflow-hidden transition cursor-pointer flex flex-col justify-between gap-3 ${
                  isSelected
                    ? "bg-[#F26430]/[0.08] border-[#F26430] shadow-md shadow-[#F26430]/10"
                    : "bg-[#171613] border-[#2E2B26] hover:border-[#4A443C] hover:bg-[#1D1B18]"
                }`}
              >
                <div
                  className={`absolute inset-x-0 top-0 h-0.5 ${
                    isSelected ? "bg-[#F26430]" : theme.accentBar
                  }`}
                />
                <div className="space-y-2 pt-1">
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={`w-8 h-8 rounded-xl flex items-center justify-center shrink-0 ${theme.iconBg}`}
                    >
                      <Icon className="w-4 h-4" />
                    </span>
                    <div className="flex items-center gap-1.5">
                      {isSuggested && (
                        <span className="px-2 py-0.5 rounded-full bg-[#F0A500]/15 border border-[#F0A500]/35 text-[#F8C85C] text-[10px] font-semibold">
                          Suggested
                        </span>
                      )}
                      {isSelected && (
                        <span className="w-5 h-5 rounded-full bg-[#F26430] text-[#12110F] flex items-center justify-center">
                          <Check className="w-3 h-3" />
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="text-sm font-bold text-[#F4EFE6] capitalize">
                    {profile.name.replace(/_/g, " ")}
                  </div>
                  <p className="text-[11px] text-[#A8A095] leading-relaxed line-clamp-3">
                    {profile.description || "Built-in WeaveShift transition profile."}
                  </p>
                </div>

                <div className="flex flex-wrap gap-1.5 text-[10px] font-mono text-[#D8D1C6]">
                  <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
                    overlap ~{String(profile.preferences.target_overlap_sec ?? 4)}s
                  </span>
                  <span className="px-2 py-0.5 rounded bg-[#12110F] border border-[#2E2B26]">
                    vocal safety {profile.preferences.prefer_vocal_safety ? "on" : "off"}
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      )}

      {/* Optional Custom Profile TOML Editor */}
      <div className="bg-[#171613] border border-[#2E2B26] rounded-2xl p-5 space-y-3">
        <label className="flex items-center justify-between gap-3 cursor-pointer">
          <div className="flex items-center gap-2">
            <Code2 className="w-4 h-4 text-[#F26430]" />
            <div>
              <div className="text-xs font-bold text-[#F4EFE6]">Use Custom Scoring Profile (TOML)</div>
              <div className="text-[11px] text-[#A8A095]">
                Override built-in weights, overlap preferences, and vocal/gain limits directly.
              </div>
            </div>
          </div>
          <input
            type="checkbox"
            checked={useCustomToml}
            onChange={(e) => {
              const checked = e.target.checked;
              onToggleCustomToml(checked);
              if (checked && !customToml.trim()) {
                onCustomTomlChange(DEFAULT_CUSTOM_TOML);
              }
            }}
            className="rounded border-[#3A3630] bg-[#12110F] accent-[#F26430]"
          />
        </label>

        {useCustomToml && (
          <div className="space-y-2.5 pt-2">
            <textarea
              rows={10}
              value={customToml}
              onChange={(e) => {
                onCustomTomlChange(e.target.value);
                setTomlValidation(null);
              }}
              spellCheck={false}
              className="w-full px-3.5 py-2.5 bg-[#12110F] border border-[#3A3630] rounded-xl text-xs font-mono text-[#E6DFD3] focus:outline-none focus:border-[#F26430]"
            />
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                disabled={validatingToml || !customToml.trim()}
                onClick={handleValidateToml}
                className="px-3.5 py-1.5 rounded-lg bg-[#26231F] hover:bg-[#332F29] border border-[#3A3630] text-xs font-semibold text-[#F4EFE6] cursor-pointer disabled:opacity-50 transition"
              >
                {validatingToml ? "Validating..." : "Validate Profile TOML"}
              </button>
              {tomlValidation && (
                <span
                  className={`text-xs flex items-center gap-1.5 ${
                    tomlValidation.ok ? "text-[#2DD4BF]" : "text-[#F6A6A1]"
                  }`}
                >
                  {tomlValidation.ok && <CheckCircle2 className="w-3.5 h-3.5" />}
                  {tomlValidation.message}
                </span>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="flex items-center justify-between">
        <button
          type="button"
          onClick={onBack}
          className="px-4 py-2.5 rounded-xl bg-[#1D1B18] hover:bg-[#26231F] border border-[#3A3630] text-[#E6DFD3] text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer transition"
        >
          <ArrowLeft className="w-4 h-4" /> Back
        </button>
        <button
          type="button"
          disabled={!selectedProfile && !useCustomToml}
          onClick={onNext}
          className="px-5 py-2.5 rounded-xl bg-[#F26430] hover:bg-[#FF7847] disabled:opacity-40 text-[#12110F] text-xs font-bold inline-flex items-center gap-2 shadow-md shadow-[#F26430]/20 cursor-pointer transition"
        >
          Continue to Plan &amp; Review
          <ArrowRight className="w-4 h-4" />
        </button>
      </div>
    </div>
  );
};
