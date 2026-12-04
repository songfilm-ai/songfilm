# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Pydantic validation and built-in loader for WeaveShift scoring profiles."""

from __future__ import annotations

import math
import tomllib
from typing import Any

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, model_validator
from weaveshift.profiles import BUILTIN_PROFILES, builtin_profile_path

BUILTIN_PROFILE_NAMES: tuple[str, ...] = tuple(BUILTIN_PROFILES)


def _assert_finite_numbers(value: Any, path: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{path} must be a finite number")
    if isinstance(value, dict):
        for k, v in value.items():
            _assert_finite_numbers(v, f"{path}.{k}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _assert_finite_numbers(item, f"{path}[{idx}]")


class _FiniteFloatTable(BaseModel):
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def _reject_non_finite_floats(self) -> _FiniteFloatTable:
        values = {**self.__dict__, **(self.model_extra or {})}
        for key, val in values.items():
            _assert_finite_numbers(val, key)
        return self


class ProfileWeights(_FiniteFloatTable):
    vocal_collision: float = 1.0
    beat_alignment: float = 1.0
    energy: float = 1.0
    loudness: float = 1.0
    compatibility: float = 1.0
    placement: float = 1.0
    overlap_preference: float = 1.0
    gain_penalty: float = 1.0
    tail_trim_penalty: float = 1.0
    cue_depth_penalty: float = 1.0


class ProfilePreferences(_FiniteFloatTable):
    target_overlap_sec: float = 4.0
    preferred_overlap_min_sec: float = 2.0
    preferred_overlap_max_sec: float = 8.0
    prefer_beat_alignment: bool = True
    prefer_vocal_safety: bool = True

    @model_validator(mode="after")
    def _check_overlap_range(self) -> ProfilePreferences:
        if self.preferred_overlap_min_sec > self.preferred_overlap_max_sec:
            raise ValueError("preferred_overlap_min_sec must be <= preferred_overlap_max_sec")
        return self


class ProfileLimits(_FiniteFloatTable):
    max_abs_b_gain_db: float = 4.0
    max_tail_trim_sec: float = 8.0
    max_b_cue_sec: float = 12.0
    min_beat_alignment: float = 0.0
    max_vocal_collision_score: float = 0.35


class ScoringProfileSchema(BaseModel):
    name: str
    description: str = ""
    weights: ProfileWeights = Field(default_factory=ProfileWeights)
    preferences: ProfilePreferences = Field(default_factory=ProfilePreferences)
    limits: ProfileLimits = Field(default_factory=ProfileLimits)

    @classmethod
    def from_toml(cls, toml_text: str) -> ScoringProfileSchema:
        data: dict[str, Any] = tomllib.loads(toml_text)
        _assert_finite_numbers(data, "profile")
        return cls.model_validate(data)

    def to_toml(self) -> str:
        data = self.model_dump(mode="json", exclude_none=True)
        return tomli_w.dumps(data)


def load_builtin_profile(name: str) -> ScoringProfileSchema:
    """Load one of weaveshift's packaged TOML profiles after strict allow-list validation."""
    if name not in BUILTIN_PROFILE_NAMES:
        raise ValueError(
            f"Unknown built-in profile '{name}'. Must be one of: {', '.join(BUILTIN_PROFILE_NAMES)}"
        )
    toml_text = builtin_profile_path(name).read_text(encoding="utf-8")
    return ScoringProfileSchema.from_toml(toml_text)


def list_builtin_profiles() -> list[ScoringProfileSchema]:
    return [load_builtin_profile(name) for name in BUILTIN_PROFILE_NAMES]
