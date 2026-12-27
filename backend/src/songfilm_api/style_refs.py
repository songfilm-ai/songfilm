# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Style reference image management and multimodal style synthesis.

Allows users to optionally upload up to ``SONGFILM_MAX_STYLE_REF_IMAGES`` reference images
per project. Images are validated, normalized to RGB PNGs inside ``inputs/style_references/``,
and synthesized into concrete visual style notes (via a vision-capable LLM in Live Mode, with
a deterministic local color/lighting analyzer as fallback and for Demo Mode). The synthesized
notes are combined with optional text direction into ``inputs/style.md`` for ``mvdirector``.
"""

from __future__ import annotations

import colorsys
import hashlib
import io
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import HTTPException, UploadFile, status
from mvdirector.errors import MVDError
from mvdirector.llm import ContentBlock, build_llm, image_block, text_block
from mvdirector.project import Project
from mvdirector.store import atomic_write
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field

from songfilm_api.extensions import current_request_context, get_extensions

log = logging.getLogger(__name__)

STYLE_REFS_SUBDIR = "inputs/style_references"
_SYNTHESIS_CACHE_NAME = ".synthesis.json"
_DESCRIPTIONS_FILE_NAME = ".descriptions.json"
_SAFE_REF_FILENAME_RE = re.compile(r"^ref_[a-z0-9_]{1,120}\.png$")
_MAX_DESCRIPTION_CHARS = 2000
_MAX_IMAGE_SIDE = 2048
_MIN_IMAGE_SIDE = 8
_MAX_IMAGE_UPLOAD_BYTES = 50 * 1024 * 1024
_MAX_IMAGE_PIXELS = 40_000_000
_ALLOWED_IMAGE_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "MPO"})

_EMPTY_STYLE_FALLBACK = (
    "# Style\nDerive the visual style directly from the song's audio energy, tempo, and lyrics.\n"
)

_STYLE_SYNTHESIS_SYSTEM = (
    "You are a music video director of photography and production designer.\n"
    "Analyze the provided style reference image(s) (and any optional text direction from the "
    "director) to distill a unified, actionable visual style specification for a music video.\n"
    "Focus strictly on visual craft that an image/video generator and shot planner can apply:\n"
    "- visual_style: film stock, medium, camera/lens character, and rendering aesthetic.\n"
    "- color_palette: dominant colors, accent colors, and color grade.\n"
    "- lighting: lighting quality, contrast, key/rim light, shadows, and atmosphere.\n"
    "- mood_and_texture: emotional tone, surface textures, grain, weather, or set motifs.\n"
    "- negative_cues: concise visual traits to avoid so outputs stay faithful to the references.\n"
    "Harmonize across all provided reference images; if text direction is also provided, blend "
    "the visual DNA of the images with the director's written intent."
)


class _StyleSynthesisReply(BaseModel):
    model_config = ConfigDict(extra="ignore")
    visual_style: str = Field(min_length=1)
    color_palette: str = Field(min_length=1)
    lighting: str = Field(min_length=1)
    mood_and_texture: str = ""
    negative_cues: str = ""


def _safe_unlink_file(path: Path) -> None:
    """Unlink ``path`` only if it is a regular non-symlink file, ignoring OSError."""
    with suppress(OSError):
        if path.is_file() and not path.is_symlink():
            path.unlink()


def _safe_style_refs_dir(project: Project) -> Path | None:
    """Return ``inputs/style_references`` only when no path component is a symlink or file."""
    cur = project.root
    try:
        for part in Path(STYLE_REFS_SUBDIR).parts:
            cur = cur / part
            if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
                return None
        resolved_root = project.root.resolve()
        if not cur.resolve().is_relative_to(resolved_root):
            return None
        return cur
    except OSError:
        return None


def _is_safe_sidecar_file(path: Path) -> bool:
    """True when ``path`` is absent or a regular non-symlink file."""
    try:
        return not path.is_symlink() and not (path.exists() and not path.is_file())
    except OSError:
        return False


def require_safe_style_refs_paths(project: Project) -> Path:
    """Validate ``inputs/style_references`` and its JSON sidecars, raising HTTP 400 if unsafe."""
    folder = _safe_style_refs_dir(project)
    if folder is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or symlinked style references directory.",
        )
    for sidecar_name in (_SYNTHESIS_CACHE_NAME, _DESCRIPTIONS_FILE_NAME):
        if not _is_safe_sidecar_file(folder / sidecar_name):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or symlinked style reference metadata file.",
            )
    return folder


def style_refs_dir(project: Project) -> Path:
    return project.path(STYLE_REFS_SUBDIR)


def list_style_references(project: Project) -> list[str]:
    """Return sorted project-relative POSIX paths for all uploaded style reference images."""
    folder = _safe_style_refs_dir(project)
    if folder is None or not folder.is_dir():
        return []
    files = sorted(
        p
        for p in folder.iterdir()
        if p.is_file() and not p.is_symlink() and _SAFE_REF_FILENAME_RE.match(p.name)
    )
    return [project.rel(p) for p in files]


def resolve_style_reference(project: Project, path_or_name: str) -> Path:
    """Resolve a style reference filename or relative path safely within inputs/style_references."""
    cleaned = path_or_name.strip().lstrip("/")
    prefix = f"{STYLE_REFS_SUBDIR}/"
    filename = cleaned[len(prefix) :] if cleaned.startswith(prefix) else cleaned
    if not _SAFE_REF_FILENAME_RE.match(filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid style reference image identifier.",
        )
    safe_dir = _safe_style_refs_dir(project)
    if safe_dir is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or symlinked style references directory.",
        )
    folder = safe_dir.resolve()
    raw_target = safe_dir / filename
    try:
        if raw_target.is_symlink():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Style reference image not found: {filename}",
            )
        target = raw_target.resolve()
        if not target.is_relative_to(folder):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid style reference image path.",
            )
        if not target.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Style reference image not found: {filename}",
            )
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Style reference image not found: {filename}",
        ) from exc
    return target


def read_and_validate_image(
    upload: UploadFile,
    max_upload_bytes: int,
    *,
    label: str = "Style reference image",
) -> Image.Image:
    effective_limit = min(max_upload_bytes, _MAX_IMAGE_UPLOAD_BYTES)
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = upload.file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > effective_limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"{label} exceeds upload size limit.",
            )
        chunks.append(chunk)

    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{label} is empty.",
        )

    try:
        with Image.open(io.BytesIO(raw)) as opened:
            img_format = (opened.format or "").upper()
            if img_format not in _ALLOWED_IMAGE_FORMATS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Uploaded file is not a valid image (supported: PNG, JPEG, WebP).",
                )
            width, height = opened.size
            if width < _MIN_IMAGE_SIDE or height < _MIN_IMAGE_SIDE:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{label} is too small (minimum 8x8 pixels).",
                )
            if width * height > _MAX_IMAGE_PIXELS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{label} resolution exceeds maximum allowed pixel count.",
                )
            transposed = ImageOps.exif_transpose(opened)
            pil = transposed.convert("RGB")
            pil.info.clear()
    except HTTPException:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is not a valid image (supported: PNG, JPEG, WebP).",
        ) from exc

    pil.thumbnail((_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE))
    pil.info.clear()
    return pil


def save_style_references(
    project: Project,
    uploads: list[UploadFile],
    *,
    max_images: int,
    max_upload_bytes: int,
) -> list[str]:
    """Validate and save one or more uploaded style reference images."""
    valid_uploads = [u for u in uploads if u is not None and (u.filename or "").strip()]
    if not valid_uploads:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one image file to upload.",
        )

    existing = list_style_references(project)
    if len(existing) + len(valid_uploads) > max_images:
        remaining = max(0, max_images - len(existing))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Style reference limit is {max_images} images "
                f"(currently {len(existing)}, {remaining} slot(s) remaining)."
            ),
        )

    folder = require_safe_style_refs_paths(project)
    # Validate the entire batch before writing anything to disk.
    decoded_images: list[Image.Image] = []
    try:
        for upload in valid_uploads:
            decoded_images.append(read_and_validate_image(upload, max_upload_bytes))

        folder.mkdir(parents=True, exist_ok=True)
        ts_ms = int(time.time() * 1000)
        saved_paths: list[str] = []

        for idx, pil in enumerate(decoded_images):
            filename = f"ref_{ts_ms}_{idx:02d}_{uuid.uuid4().hex[:6]}.png"
            target = folder / filename
            tmp_path = folder / f".tmp_{uuid.uuid4().hex[:8]}.png"
            try:
                pil.save(tmp_path, format="PNG")
                os.replace(tmp_path, target)
            finally:
                tmp_path.unlink(missing_ok=True)
            saved_paths.append(project.rel(target))
    finally:
        for pil in decoded_images:
            pil.close()

    return saved_paths


def _load_raw_descriptions(project: Project) -> dict[str, str]:
    folder = _safe_style_refs_dir(project)
    if folder is None:
        return {}
    desc_path = folder / _DESCRIPTIONS_FILE_NAME
    if desc_path.is_symlink() or not desc_path.is_file():
        return {}
    try:
        raw = json.loads(desc_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        k: v.strip()[:_MAX_DESCRIPTION_CHARS]
        for k, v in raw.items()
        if isinstance(k, str)
        and _SAFE_REF_FILENAME_RE.match(k)
        and isinstance(v, str)
        and v.strip()
    }


def _save_raw_descriptions(project: Project, descriptions: dict[str, str]) -> None:
    folder = require_safe_style_refs_paths(project)
    desc_path = folder / _DESCRIPTIONS_FILE_NAME
    if not descriptions:
        _safe_unlink_file(desc_path)
        return
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write(desc_path, json.dumps(descriptions, indent=2))


def load_style_reference_descriptions(project: Project) -> dict[str, str]:
    """Return ``{project_rel_path: description}`` for existing style reference images."""
    raw = _load_raw_descriptions(project)
    if not raw:
        return {}
    result: dict[str, str] = {}
    for rel in list_style_references(project):
        name = Path(rel).name
        if name in raw:
            result[rel] = raw[name]
    return result


def update_style_reference_description(
    project: Project,
    filename: str,
    description: str,
) -> str:
    """Persist or clear the director's description for one uploaded style reference image."""
    folder = require_safe_style_refs_paths(project)
    target = resolve_style_reference(project, filename)
    cleaned = description.strip()[:_MAX_DESCRIPTION_CHARS]
    raw = _load_raw_descriptions(project)
    if cleaned:
        raw[target.name] = cleaned
    else:
        raw.pop(target.name, None)
    _save_raw_descriptions(project, raw)
    _safe_unlink_file(folder / _SYNTHESIS_CACHE_NAME)
    return cleaned


def delete_style_reference(project: Project, filename: str) -> None:
    """Delete a single uploaded style reference image by filename."""
    folder = require_safe_style_refs_paths(project)
    target = resolve_style_reference(project, filename)
    target.unlink()
    raw = _load_raw_descriptions(project)
    if target.name in raw:
        raw.pop(target.name, None)
        _save_raw_descriptions(project, raw)
    if not list_style_references(project):
        _safe_unlink_file(folder / _SYNTHESIS_CACHE_NAME)
        _safe_unlink_file(folder / _DESCRIPTIONS_FILE_NAME)


def _fingerprint(
    image_paths: list[Path],
    *,
    descriptions: dict[str, str] | None = None,
    music_style: str = "",
    director_guidance: str = "",
) -> str:
    h = hashlib.sha256()
    desc_map = descriptions or {}
    for p in image_paths:
        h.update(p.name.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
        if p.name in desc_map:
            h.update(b"\0desc\0")
            h.update(desc_map[p.name].encode("utf-8"))
    if music_style.strip() or director_guidance.strip():
        h.update(b"\0text\0")
        h.update(music_style.strip().encode("utf-8"))
        h.update(b"\0")
        h.update(director_guidance.strip().encode("utf-8"))
    return h.hexdigest()


def _load_cache(project: Project) -> dict[str, Any] | None:
    folder = _safe_style_refs_dir(project)
    if folder is None:
        return None
    cache_path = folder / _SYNTHESIS_CACHE_NAME
    if cache_path.is_symlink() or not cache_path.is_file():
        return None
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _save_cache(project: Project, payload: dict[str, Any]) -> None:
    folder = _safe_style_refs_dir(project)
    if folder is None:
        return
    cache_path = folder / _SYNTHESIS_CACHE_NAME
    if not _is_safe_sidecar_file(cache_path):
        return
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write(cache_path, json.dumps(payload, indent=2))


def _describe_rgb(r: int, g: int, b: int) -> str:
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    hex_code = f"#{r:02x}{g:02x}{b:02x}"
    if v < 0.16:
        return f"deep charcoal ({hex_code})"
    if s < 0.14:
        if v > 0.85:
            return f"bright ivory ({hex_code})"
        if v > 0.5:
            return f"cool silver-gray ({hex_code})"
        return f"slate gray ({hex_code})"

    deg = h * 360.0
    if deg < 18 or deg >= 342:
        hue_name = "crimson" if v < 0.6 else "red"
    elif deg < 42:
        hue_name = "amber" if v > 0.45 else "rust"
    elif deg < 68:
        hue_name = "gold"
    elif deg < 155:
        hue_name = "emerald" if v < 0.65 else "green"
    elif deg < 200:
        hue_name = "teal" if v < 0.65 else "cyan"
    elif deg < 255:
        hue_name = "navy" if v < 0.45 else "cobalt blue"
    elif deg < 295:
        hue_name = "violet"
    else:
        hue_name = "magenta"

    tone = "deep " if v < 0.4 else ("soft " if s < 0.4 else "")
    return f"{tone}{hue_name} ({hex_code})"


def _analyze_images_locally(image_paths: list[Path]) -> str:
    """Deterministic local color, lighting, and contrast analysis across reference images."""
    lumas: list[float] = []
    contrasts: list[float] = []
    sats: list[float] = []
    temps: list[float] = []
    thumbs: list[Image.Image] = []

    for path in image_paths:
        with Image.open(path) as opened:
            thumb = opened.convert("RGB").resize((128, 128))
            arr = np.asarray(thumb, dtype=np.float32) / 255.0
            luma = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
            lumas.append(float(np.mean(luma)))
            contrasts.append(float(np.std(luma)))
            cmax = np.max(arr, axis=2)
            cmin = np.min(arr, axis=2)
            sat = np.where(cmax > 1e-5, (cmax - cmin) / np.maximum(cmax, 1e-5), 0.0)
            sats.append(float(np.mean(sat)))
            temps.append(float(np.mean(arr[:, :, 0] - arr[:, :, 2])))
            thumbs.append(thumb)

    # Extract dominant palette colors across all reference thumbnails combined.
    strip = Image.new("RGB", (128 * len(thumbs), 128))
    for i, thumb in enumerate(thumbs):
        strip.paste(thumb, (i * 128, 0))
        thumb.close()
    quantized = strip.quantize(colors=6, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette() or []
    color_counts = sorted(quantized.getcolors() or [], reverse=True)
    swatches: list[str] = []
    seen_hex: set[str] = set()
    for _, idx in color_counts:
        if not isinstance(idx, int):
            continue
        base = idx * 3
        if base + 2 < len(palette):
            r, g, b = int(palette[base]), int(palette[base + 1]), int(palette[base + 2])
            hx = f"#{r:02x}{g:02x}{b:02x}"
            if hx not in seen_hex:
                seen_hex.add(hx)
                swatches.append(_describe_rgb(r, g, b))
        if len(swatches) >= 4:
            break
    strip.close()
    quantized.close()

    avg_luma = float(np.mean(lumas))
    avg_contrast = float(np.mean(contrasts))
    avg_sat = float(np.mean(sats))
    avg_temp = float(np.mean(temps))

    if avg_luma < 0.33:
        key_desc = "low-key moody lighting with deep shadows"
    elif avg_luma > 0.66:
        key_desc = "high-key luminous lighting"
    else:
        key_desc = "balanced mid-key lighting"

    if avg_contrast > 0.24:
        contrast_desc = "high contrast"
    elif avg_contrast < 0.14:
        contrast_desc = "soft low-contrast atmosphere"
    else:
        contrast_desc = "moderate cinematic contrast"

    if avg_sat < 0.18:
        sat_desc = "desaturated near-monochrome grading"
    elif avg_sat > 0.45:
        sat_desc = "vivid saturated color grading"
    else:
        sat_desc = "restrained natural color saturation"

    if avg_temp > 0.08:
        temp_desc = "warm color temperature"
    elif avg_temp < -0.08:
        temp_desc = "cool color temperature"
    else:
        temp_desc = "neutral-balanced color temperature"

    count_label = (
        "1 uploaded style reference image"
        if len(image_paths) == 1
        else f"{len(image_paths)} uploaded style reference images"
    )
    palette_line = ", ".join(swatches) if swatches else "balanced tones"
    return (
        f"- Synthesized from {count_label}.\n"
        f"- Color palette: {palette_line}; {sat_desc}, {temp_desc}.\n"
        f"- Lighting & mood: {key_desc}, {contrast_desc}."
    )


def _format_llm_synthesis(reply: _StyleSynthesisReply, count: int) -> str:
    count_label = (
        "1 uploaded style reference image"
        if count == 1
        else f"{count} uploaded style reference images"
    )
    lines = [
        f"- Synthesized from {count_label} (vision analysis).",
        f"- Visual style: {reply.visual_style.strip()}",
        f"- Color palette: {reply.color_palette.strip()}",
        f"- Lighting: {reply.lighting.strip()}",
    ]
    if reply.mood_and_texture.strip():
        lines.append(f"- Mood & texture: {reply.mood_and_texture.strip()}")
    if reply.negative_cues.strip():
        lines.append(f"- Avoid: {reply.negative_cues.strip()}")
    return "\n".join(lines)


def _format_image_descriptions(image_paths: list[Path], descriptions: dict[str, str]) -> str:
    lines: list[str] = []
    for idx, path in enumerate(image_paths, start=1):
        desc = descriptions.get(path.name, "").strip()
        if desc:
            lines.append(f"- Image {idx}: {desc}")
    if not lines:
        return ""
    return "Moodboard image notes:\n" + "\n".join(lines)


def _analyze_images_with_llm(
    project: Project,
    image_paths: list[Path],
    *,
    descriptions: dict[str, str] | None = None,
    music_style: str,
    director_guidance: str,
    project_id: str | None = None,
) -> str | None:
    resolver = get_extensions().llm_provider_resolver
    if resolver is not None:
        llm = resolver.resolve(
            project_id or project.root.name,
            project,
            purpose="style_refs",
            ctx=current_request_context(),
        )
    else:
        llm = build_llm(project.config.llm)
    if llm is None:
        return None
    prompt_lines = [
        f"Analyze these {len(image_paths)} style reference image(s) for a music video titled "
        f"'{project.config.title}'."
    ]
    if music_style.strip():
        prompt_lines.append(f"Optional music style: {music_style.strip()}")
    if director_guidance.strip():
        prompt_lines.append(f"Optional director text guidance: {director_guidance.strip()}")
    prompt_lines.append(
        "Synthesize the shared visual style, palette, lighting, mood/texture, and negative cues."
    )

    desc_map = descriptions or {}
    blocks: list[ContentBlock] = [text_block("\n".join(prompt_lines))]
    for idx, path in enumerate(image_paths, start=1):
        desc = desc_map.get(path.name, "").strip()
        if desc:
            blocks.append(text_block(f"Moodboard Image {idx} description: {desc}"))
        blocks.append(image_block(path))

    try:
        reply = llm.complete_json(
            system=_STYLE_SYNTHESIS_SYSTEM,
            content=blocks,
            schema=_StyleSynthesisReply,
        )
    except (MVDError, OSError, ValueError) as exc:
        log.warning(
            "Vision LLM style reference synthesis failed (%s); falling back to local analysis.",
            exc,
        )
        return None
    return _format_llm_synthesis(reply, len(image_paths))


def synthesize_style_notes(
    project: Project,
    *,
    demo_mode: bool,
    music_style: str = "",
    director_guidance: str = "",
    use_llm: bool = False,
    project_id: str | None = None,
) -> str:
    """Return synthesized visual style notes for the project's uploaded style reference images."""
    folder = _safe_style_refs_dir(project)
    rel_paths = list_style_references(project)
    if not rel_paths or folder is None:
        if folder is not None:
            _safe_unlink_file(folder / _SYNTHESIS_CACHE_NAME)
        return ""

    image_paths = [
        p for rel in rel_paths if (p := folder / Path(rel).name).is_file() and not p.is_symlink()
    ]
    if not image_paths:
        return ""
    descriptions = _load_raw_descriptions(project)
    desc_block = _format_image_descriptions(image_paths, descriptions)
    wants_llm = use_llm and not demo_mode and project.config.llm.enabled
    img_fp = _fingerprint(image_paths, descriptions=descriptions)
    full_fp = _fingerprint(
        image_paths,
        descriptions=descriptions,
        music_style=music_style,
        director_guidance=director_guidance,
    )

    cached = _load_cache(project)
    if (
        cached is not None
        and cached.get("image_fingerprint") == img_fp
        and isinstance(cached.get("notes"), str)
        and (not wants_llm or cached.get("mode") == "llm")
    ):
        return cached["notes"]

    if wants_llm:
        llm_notes = _analyze_images_with_llm(
            project,
            image_paths,
            descriptions=descriptions,
            music_style=music_style,
            director_guidance=director_guidance,
            project_id=project_id,
        )
        if llm_notes:
            combined_llm = f"{llm_notes}\n\n{desc_block}" if desc_block else llm_notes
            _save_cache(
                project,
                {
                    "mode": "llm",
                    "image_fingerprint": img_fp,
                    "full_fingerprint": full_fp,
                    "notes": combined_llm,
                },
            )
            return combined_llm

    local_notes = _analyze_images_locally(image_paths)
    combined_local = f"{local_notes}\n\n{desc_block}" if desc_block else local_notes
    _save_cache(
        project,
        {
            "mode": "local",
            "image_fingerprint": img_fp,
            "full_fingerprint": full_fp,
            "notes": combined_local,
        },
    )
    return combined_local


def compose_style_document(
    music_style: str,
    director_guidance: str,
    style_ref_notes: str = "",
    exclusions: Sequence[str] = (),
) -> str:
    """Combine optional music style, text direction, exclusions, and ref notes into style.md."""
    sections: list[str] = []
    if music_style.strip():
        sections.append(f"# Music Style\n{music_style.strip()}")
    if director_guidance.strip():
        sections.append(f"# Director Guidance\n{director_guidance.strip()}")
    cleaned_exclusions = [" ".join(str(item).split()) for item in exclusions if str(item).strip()]
    if cleaned_exclusions:
        sections.append(f"Never show: {', '.join(cleaned_exclusions)}")
    if style_ref_notes.strip():
        sections.append(f"# Style Reference Images\n{style_ref_notes.strip()}")
    if not sections:
        return _EMPTY_STYLE_FALLBACK
    return "\n\n".join(sections) + "\n"
