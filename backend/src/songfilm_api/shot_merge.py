# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Thin adapter over ``mvdirector.shot_edit`` (mvdirector >= 2.15.0) for shot delete/merge.

The timeline invariants (contiguous coverage, neighbor-only video invalidation, reference
cleanup, ``Manifest`` validation) live in mvdirector only; this module just maps its error type
onto the API's HTTP status codes so the service layer does not depend on mvdirector exceptions.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Literal

from mvdirector import shot_edit
from mvdirector.config import ProjectConfig
from mvdirector.models import Manifest

MergeDirection = Literal["prev", "next"]

DEFAULT_MIN_MERGED_SHOT_SECONDS = shot_edit.DEFAULT_MIN_MERGED_SHOT_SECONDS
DEFAULT_MAX_MERGED_SHOT_SECONDS = shot_edit.DEFAULT_MAX_MERGED_SHOT_SECONDS


class ShotMergeCompatError(ValueError):
    """Raised when a shot delete/merge violates timeline or boundary invariants."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ShotMergeCompatResult:
    """Summary of a shot delete/merge (mirrors ``mvdirector.shot_edit.ShotMergeResult``)."""

    deleted_shot_id: str
    merged_into_shot_id: str
    merge_into: MergeDirection
    new_start: float
    new_end: float
    new_duration: float
    remaining_shot_count: int
    video_invalidated_shot_id: str


def resolve_max_merged_shot_seconds(
    config: ProjectConfig | None = None,
    *,
    max_shot_seconds: float | None = None,
) -> float:
    """Resolve the upper duration guard for merged shots."""
    try:
        return float(
            shot_edit.resolve_max_merged_shot_seconds(config, max_shot_seconds=max_shot_seconds)
        )
    except shot_edit.ShotMergeError as exc:
        raise ShotMergeCompatError(str(exc), status=exc.status) from exc


def merge_or_delete_shot_in_manifest_compat(
    manifest: Manifest,
    shot_id: str,
    *,
    merge_into: MergeDirection | None = None,
    min_shot_seconds: float = DEFAULT_MIN_MERGED_SHOT_SECONDS,
    max_shot_seconds: float = DEFAULT_MAX_MERGED_SHOT_SECONDS,
    video_attempt_budget: int | Callable[[float], int] | None = None,
    handle_seconds: float = 0.0,
    frame_multiple: int = 1,
    frame_offset: int = 0,
) -> tuple[Manifest, ShotMergeCompatResult]:
    """Delete ``shot_id`` and fold its span into a neighbor via ``mvdirector.shot_edit``."""
    try:
        updated, res = shot_edit.merge_or_delete_shot_in_manifest(
            manifest,
            shot_id,
            merge_into=merge_into,
            min_shot_seconds=min_shot_seconds,
            max_shot_seconds=max_shot_seconds,
            video_attempt_budget=video_attempt_budget,
            handle_seconds=handle_seconds,
            frame_multiple=frame_multiple,
            frame_offset=frame_offset,
        )
    except shot_edit.ShotMergeError as exc:
        raise ShotMergeCompatError(str(exc), status=exc.status) from exc
    return updated, ShotMergeCompatResult(**asdict(res))
