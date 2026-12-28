# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Band & ensemble group-photo face detection, portrait cropping, and storage."""

from __future__ import annotations

import logging
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from fastapi import HTTPException, status
from mvdirector.errors import DependencyMissing
from mvdirector.project import Project
from mvdirector.qc.faces import MediaPipeFaceAnalyzer
from PIL import Image

log = logging.getLogger(__name__)

GROUP_UPLOAD_SUBDIR = "assets/reference/group_uploads"
_SAFE_UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_MIN_CROP_SIDE = 8


@dataclass(frozen=True)
class DetectedMemberBox:
    index: int
    face_box: tuple[int, int, int, int]
    crop_box: tuple[int, int, int, int]


def group_uploads_dir(project: Project) -> Path:
    return project.path(GROUP_UPLOAD_SUBDIR)


def save_group_upload(project: Project, pil: Image.Image) -> tuple[str, Path]:
    """Save a normalized group photo atomically and return ``(upload_id, path)``."""
    upload_id = uuid.uuid4().hex[:16]
    folder = group_uploads_dir(project)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{upload_id}.png"
    tmp_path = folder / f".tmp_{upload_id}.png"
    try:
        pil.save(tmp_path, format="PNG")
        os.replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)
    return upload_id, target


def resolve_group_upload(project: Project, upload_id: str) -> Path:
    """Resolve an ``upload_id`` safely inside ``assets/reference/group_uploads``."""
    cleaned = upload_id.strip().lower()
    if not _SAFE_UPLOAD_ID_RE.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid group photo upload identifier.",
        )
    folder = group_uploads_dir(project).resolve()
    raw_target = folder / f"{cleaned}.png"
    if raw_target.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Uploaded group photo not found. Upload the photo again.",
        )
    target = raw_target.resolve()
    if not target.is_relative_to(folder) or not target.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Uploaded group photo not found. Upload the photo again.",
        )
    return target


def expand_face_boxes_to_portraits(
    face_boxes: list[tuple[int, int, int, int]],
    width: int,
    height: int,
) -> list[DetectedMemberBox]:
    """Sort faces left-to-right and expand each to a neighbor-aware head-and-shoulders crop."""
    if not face_boxes or width <= 0 or height <= 0:
        return []

    sorted_faces = sorted(face_boxes, key=lambda b: (b[0] + b[2]) / 2.0)
    centers = [(b[0] + b[2]) / 2.0 for b in sorted_faces]
    results: list[DetectedMemberBox] = []

    for idx, (fx1, fy1, fx2, fy2) in enumerate(sorted_faces):
        fw = max(1, fx2 - fx1)
        fh = max(1, fy2 - fy1)
        pad_x = int(round(fw * 0.75))
        pad_top = int(round(fh * 0.65))
        pad_bottom = int(round(fh * 1.45))

        cx1 = max(0, fx1 - pad_x)
        cx2 = min(width, fx2 + pad_x)
        cy1 = max(0, fy1 - pad_top)
        cy2 = min(height, fy2 + pad_bottom)

        # Tighten horizontal bounds against adjacent bandmates so neighbors don't bleed in.
        if idx > 0:
            mid_left = int(round((centers[idx - 1] + centers[idx]) / 2.0))
            cx1 = max(cx1, min(fx1, mid_left))
        if idx + 1 < len(sorted_faces):
            mid_right = int(round((centers[idx] + centers[idx + 1]) / 2.0))
            cx2 = min(cx2, max(fx2, mid_right))

        if cx2 - cx1 < _MIN_CROP_SIDE:
            cx1, cx2 = max(0, fx1), min(width, max(fx2, fx1 + _MIN_CROP_SIDE))
        if cy2 - cy1 < _MIN_CROP_SIDE:
            cy1, cy2 = max(0, fy1), min(height, max(fy2, fy1 + _MIN_CROP_SIDE))

        results.append(
            DetectedMemberBox(
                index=idx + 1,
                face_box=(fx1, fy1, fx2, fy2),
                crop_box=(cx1, cy1, cx2, cy2),
            )
        )
    return results


def detect_faces_in_image(pil: Image.Image) -> tuple[list[tuple[int, int, int, int]], str | None]:
    """Run MediaPipe face detection on an RGB PIL image, returning ``(bboxes, warning)``."""
    rgb = np.asarray(pil.convert("RGB"))
    try:
        with MediaPipeFaceAnalyzer() as analyzer:
            detected = analyzer.faces(rgb)
    except (DependencyMissing, RuntimeError, OSError, ValueError) as exc:
        log.warning("Face detection unavailable for band photo splitting: %s", exc)
        return (
            [],
            "Automatic face detection is unavailable; add member crop boxes manually.",
        )

    boxes = [face.bbox for face in detected if face.bbox is not None]
    if not boxes:
        return (
            [],
            "No faces were detected automatically. Add member crop boxes manually.",
        )
    return boxes, None


def crop_primary_face_panel_with_box(
    pil: Image.Image,
) -> tuple[Image.Image, tuple[int, int, int, int]] | None:
    """Detect the primary face in a single-portrait upload and return ``(crop, pixel_box)``.

    Returns ``None`` when face detection is unavailable, no face is found, or the detected face
    already fills most of the frame (>= 65% of height), in which case a redundant crop adds no
    extra facial detail.
    """
    width, height = pil.size
    if width < 64 or height < 64:
        return None
    boxes, _ = detect_faces_in_image(pil)
    if not boxes:
        return None
    # Face analyzer sorts detections by height_fraction descending; boxes[0] is primary.
    fx1, fy1, fx2, fy2 = boxes[0]
    fw = max(1, fx2 - fx1)
    fh = max(1, fy2 - fy1)
    if fh / float(height) >= 0.65:
        return None
    pad_x = int(round(fw * 0.45))
    pad_top = int(round(fh * 0.55))
    pad_bottom = int(round(fh * 0.45))
    cx1 = max(0, fx1 - pad_x)
    cy1 = max(0, fy1 - pad_top)
    cx2 = min(width, fx2 + pad_x)
    cy2 = min(height, fy2 + pad_bottom)
    if cx2 - cx1 < 32 or cy2 - cy1 < 32:
        return None
    box = (cx1, cy1, cx2, cy2)
    cropped = pil.convert("RGB").crop(box)
    cropped.info.clear()
    return cropped, box


def crop_primary_face_panel(pil: Image.Image) -> Image.Image | None:
    """Detect the primary face in a single-portrait upload and return a tight face-detail crop."""
    result = crop_primary_face_panel_with_box(pil)
    return result[0] if result is not None else None


def derive_face_closeup_panel_with_box(
    pil: Image.Image,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Derive a sharp face close-up crop + box from a front portrait with center-upper fallback.

    Uses the face bounding-box detector when available and a face is found; otherwise falls back
    deterministically to an aspect-safe center-upper headshot crop so direct and verbatim
    turnarounds always populate a clean ``face`` close-up panel without AI synthesis.
    """
    rgb = pil.convert("RGB")
    width, height = rgb.size
    if width < 16 or height < 16:
        out = rgb.copy()
        out.info.clear()
        return out, (0, 0, width, height)

    boxes, _ = detect_faces_in_image(rgb)
    if boxes:
        valid_clamped: list[tuple[int, int, int, int]] = []
        for raw_x1, raw_y1, raw_x2, raw_y2 in boxes:
            fx1 = max(0, min(width, int(raw_x1)))
            fy1 = max(0, min(height, int(raw_y1)))
            fx2 = max(0, min(width, int(raw_x2)))
            fy2 = max(0, min(height, int(raw_y2)))
            if fx2 - fx1 >= 4 and fy2 - fy1 >= 4:
                valid_clamped.append((fx1, fy1, fx2, fy2))
        if valid_clamped:
            cx_mid, cy_mid = width / 2.0, height / 2.0
            fx1, fy1, fx2, fy2 = max(
                valid_clamped,
                key=lambda b: (
                    (b[2] - b[0]) * (b[3] - b[1]),
                    -(((b[0] + b[2]) / 2.0 - cx_mid) ** 2 + ((b[1] + b[3]) / 2.0 - cy_mid) ** 2),
                ),
            )
            fw = fx2 - fx1
            fh = fy2 - fy1
            pad_x = int(round(fw * 0.45))
            pad_top = int(round(fh * 0.55))
            pad_bottom = int(round(fh * 0.45))
            cx1 = max(0, fx1 - pad_x)
            cy1 = max(0, fy1 - pad_top)
            cx2 = min(width, fx2 + pad_x)
            cy2 = min(height, fy2 + pad_bottom)
            min_side = min(32, width, height)
            if cx2 - cx1 >= min_side and cy2 - cy1 >= min_side:
                box = (cx1, cy1, cx2, cy2)
                cropped = rgb.crop(box)
                cropped.info.clear()
                return cropped, box

    # Deterministic center-upper fallback when face detection is unavailable or finds no face.
    side = max(8, min(int(round(width * 0.60)), int(round(height * 0.60)), width, height))
    cx1 = max(0, (width - side) // 2)
    cx2 = min(width, cx1 + side)
    cy1 = max(0, min(height - side, int(round(height * 0.06))))
    cy2 = min(height, cy1 + side)
    box = (cx1, cy1, cx2, cy2)
    fallback = rgb.crop(box)
    fallback.info.clear()
    return fallback, box


def derive_face_closeup_panel(pil: Image.Image) -> Image.Image:
    """Derive a sharp face close-up crop from a front portrait with center-upper fallback."""
    return derive_face_closeup_panel_with_box(pil)[0]


def validate_crop_box(
    box: tuple[int, int, int, int],
    width: int,
    height: int,
    *,
    member_id: str,
) -> tuple[int, int, int, int]:
    """Validate and clamp a pixel crop box ``(x1, y1, x2, y2)`` against image bounds."""
    x1, y1, x2, y2 = box
    cx1 = max(0, min(width, x1))
    cy1 = max(0, min(height, y1))
    cx2 = max(0, min(width, x2))
    cy2 = max(0, min(height, y2))
    if cx2 - cx1 < _MIN_CROP_SIDE or cy2 - cy1 < _MIN_CROP_SIDE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Crop box for '{member_id}' is too small "
                f"(minimum {_MIN_CROP_SIDE}x{_MIN_CROP_SIDE} pixels)."
            ),
        )
    return (cx1, cy1, cx2, cy2)
