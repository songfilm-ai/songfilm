# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Model-agnostic derived neutral-grey cutout helpers for uploaded reference and prop assets."""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from mvdirector.errors import ConfigError, MVDError
from mvdirector.models import Manifest
from mvdirector.project import Project
from PIL import Image

from songfilm_api.extensions import BackgroundRemovalHook, RequestContext, get_extensions

try:
    from mvdirector.generation import cutout as mvd_cutout
except ImportError:  # pragma: no cover - compatibility with mvdirector without cutout module
    mvd_cutout = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

CUTOUT_UNAVAILABLE_WARNING = (
    "Background cleanup was unavailable; your original photo was saved as-is."
)


def detect_cluttered_background(image: Image.Image) -> bool:
    """Return True when ``image`` has a cluttered scene background rather than a plain backdrop."""
    if mvd_cutout is None:
        return False
    try:
        return bool(mvd_cutout.is_cluttered_background(image))
    except Exception as exc:  # noqa: BLE001 - best-effort intake suggestion
        log.debug("Skipping background clutter analysis: %s", exc)
        return False


def resolve_background_removal_hook(
    project_id: str,
    project: Project,
    *,
    demo_mode: bool,
    ctx: RequestContext,
) -> BackgroundRemovalHook | None:
    """Resolve the registered optional :class:`BackgroundRemovalHook`, if any."""
    if mvd_cutout is None:
        return None
    resolver = getattr(get_extensions(), "background_removal_resolver", None)
    if resolver is None:
        return None
    try:
        hook = resolver.resolve(project_id, project, demo_mode=demo_mode, ctx=ctx)
    except Exception as exc:  # noqa: BLE001 - never fail an upload on cutout backend errors
        log.warning("Background removal resolver unavailable for project %s: %s", project_id, exc)
        return None
    return hook if isinstance(hook, BackgroundRemovalHook) else None


def run_image_cutout(
    image: Image.Image,
    *,
    project_id: str,
    project: Project,
    demo_mode: bool,
    ctx: RequestContext,
    hook: BackgroundRemovalHook | None = None,
) -> tuple[Image.Image | None, str | None]:
    """Generate a neutral-grey cutout from ``image`` via the registered hook."""
    if mvd_cutout is None:
        return None, CUTOUT_UNAVAILABLE_WARNING
    active_hook = hook or resolve_background_removal_hook(
        project_id, project, demo_mode=demo_mode, ctx=ctx
    )
    if active_hook is None:
        return None, CUTOUT_UNAVAILABLE_WARNING
    try:
        return (
            mvd_cutout.apply_background_removal(
                image, active_hook, background_rgb=mvd_cutout.NEUTRAL_GREY_RGB
            ),
            None,
        )
    except Exception as exc:  # noqa: BLE001 - graceful fallback keeps original upload intact
        log.warning(
            "Background removal failed for project %s; preserving original verbatim: %s",
            project_id,
            exc,
        )
        return None, CUTOUT_UNAVAILABLE_WARNING


def build_cutouts_for_images(
    images: Sequence[Image.Image],
    *,
    project_id: str,
    project: Project,
    demo_mode: bool,
    ctx: RequestContext,
) -> tuple[list[Image.Image | None], list[str]]:
    """Run background removal across ``images`` using a single resolved hook."""
    if not images:
        return [], []
    hook = resolve_background_removal_hook(project_id, project, demo_mode=demo_mode, ctx=ctx)
    if hook is None:
        return [None] * len(images), [CUTOUT_UNAVAILABLE_WARNING]
    results: list[Image.Image | None] = []
    warnings: list[str] = []
    for img in images:
        cutout, warn = run_image_cutout(
            img, project_id=project_id, project=project, demo_mode=demo_mode, ctx=ctx, hook=hook
        )
        results.append(cutout)
        if warn and warn not in warnings:
            warnings.append(warn)
    return results, warnings


def stage_cutout_seed_inputs(
    orig_paths: Sequence[Path],
    cutout_images: Sequence[Image.Image | None],
    staging_dir: Path,
) -> list[Path]:
    """Write non-None cutouts into ``staging_dir`` for conditioning, falling back per index."""
    if not any(c is not None for c in cutout_images):
        return list(orig_paths)
    staging_dir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for idx, (orig_p, c_im) in enumerate(zip(orig_paths, cutout_images, strict=True), start=1):
        if c_im is None:
            out.append(orig_p)
            continue
        c_path = staging_dir / f"cutout_{idx:02d}.png"
        tmp = staging_dir / f".tmp_cut_{idx:02d}_{uuid.uuid4().hex[:6]}.png"
        try:
            c_im.save(tmp, format="PNG")
            os.replace(tmp, c_path)
        finally:
            tmp.unlink(missing_ok=True)
        out.append(c_path)
    return out


def crop_cutout_to_match_box(
    cutout: Image.Image,
    orig_size: tuple[int, int],
    box: tuple[int, int, int, int],
) -> Image.Image:
    """Crop ``cutout`` to the scaled pixel region matching ``box`` on ``orig_size``."""
    ow, oh = max(1, orig_size[0]), max(1, orig_size[1])
    cw, ch = cutout.size
    x1, y1, x2, y2 = box
    sx, sy = cw / float(ow), ch / float(oh)
    cx1 = max(0, min(cw - 1, int(round(x1 * sx))))
    cy1 = max(0, min(ch - 1, int(round(y1 * sy))))
    cx2 = max(cx1 + 1, min(cw, int(round(x2 * sx))))
    cy2 = max(cy1 + 1, min(ch, int(round(y2 * sy))))
    cropped = cutout.crop((cx1, cy1, cx2, cy2))
    cropped.info.clear()
    return cropped


def _delete_remote_file(project: Project, path: Path) -> None:
    delete_remote = getattr(project.storage, "delete_object", None) or getattr(
        project.storage, "delete_file", None
    )
    if callable(delete_remote):
        with suppress(Exception):
            delete_remote(project.rel(path))


def sync_asset_cutout(
    project: Project,
    asset_path: Path,
    cutout_image: Image.Image | None,
) -> Path | None:
    """Persist ``cutout_image`` as a derived cutout for ``asset_path``, or clear local + remote."""
    if mvd_cutout is None:
        return None
    if cutout_image is None:
        validated = mvd_cutout._validated_asset_and_cutout_paths(project.root, asset_path)
        mvd_cutout.remove_derived_cutout(project.root, asset_path)
        if validated is not None:
            # Always issue idempotent remote delete so stateless workers clear stale R2 cutouts.
            _delete_remote_file(project, validated[1])
        return None
    return mvd_cutout.save_derived_cutout(
        project.root, asset_path, cutout_image, background_rgb=mvd_cutout.NEUTRAL_GREY_RGB
    )


def copy_or_clear_derived_cutout(
    project: Project,
    src_asset_path: Path,
    dst_asset_path: Path,
) -> Path | None:
    """Copy a contained derived cutout alongside a promoted asset, or clear stale destination."""
    if mvd_cutout is None:
        return None
    validated_src = mvd_cutout._validated_asset_and_cutout_paths(project.root, src_asset_path)
    if validated_src is None:
        return sync_asset_cutout(project, dst_asset_path, None)
    _, src_cutout = validated_src
    pull_file = getattr(project.storage, "pull_file", None)
    if callable(pull_file) and not src_cutout.is_file() and not src_cutout.parent.is_symlink():
        with suppress(Exception):
            pull_file(project.rel(src_cutout))
    resolved_src = mvd_cutout.resolve_conditioning_asset_path(project, src_asset_path)
    if resolved_src == src_asset_path or not resolved_src.is_file():
        return sync_asset_cutout(project, dst_asset_path, None)
    try:
        validated_dst = mvd_cutout._validated_asset_and_cutout_paths(project.root, dst_asset_path)
        if validated_dst is None:
            return None
        _, dst_cutout = validated_dst
        dst_cutout.parent.mkdir(parents=True, exist_ok=True)
        if dst_cutout.parent.is_symlink() or dst_cutout.is_symlink():
            return None
        tmp = dst_cutout.parent / f".tmp_cutout_{uuid.uuid4().hex[:8]}.png"
        try:
            tmp.write_bytes(resolved_src.read_bytes())
            os.replace(tmp, dst_cutout)
        finally:
            tmp.unlink(missing_ok=True)
        return dst_cutout
    except (ConfigError, MVDError, OSError):
        return sync_asset_cutout(project, dst_asset_path, None)


def lookup_derived_cutout_rel(project: Project, rel_asset_path: str | None) -> str | None:
    """Return the project-relative derived cutout path for ``rel_asset_path`` when present."""
    if mvd_cutout is None or not isinstance(rel_asset_path, str) or not rel_asset_path.strip():
        return None
    try:
        asset_path = project.path(rel_asset_path)
    except (MVDError, ValueError, OSError):
        return None
    resolved = mvd_cutout.resolve_conditioning_asset_path(project, asset_path)
    if resolved == asset_path:
        return None
    try:
        return project.rel(resolved)
    except (MVDError, ValueError):
        return None


def collect_project_cutouts(
    project: Project,
    manifest: Manifest | None,
    preplan_turnarounds: Mapping[str, Any],
) -> dict[str, str]:
    """Collect a mapping of ``original_rel_path -> derived_cutout_rel_path`` for a project."""
    if mvd_cutout is None:
        return {}
    results: dict[str, str] = {}

    def _record(rel_path: str | None) -> None:
        if (
            rel_path
            and rel_path not in results
            and (cutout_rel := lookup_derived_cutout_rel(project, rel_path))
        ):
            results[rel_path] = cutout_rel

    if manifest is not None:
        for ch in (manifest.character, *manifest.characters.values()):
            for ref in ch.references.values():
                _record(ref.sheet)
                for panel_rel in ref.panels.values():
                    _record(panel_rel)
        for prop in manifest.visual_bible.props:
            _record(prop.plate)
    for item in preplan_turnarounds.values():
        sheet = getattr(item, "sheet", None)
        _record(sheet if isinstance(sheet, str) else None)
        panels = getattr(item, "panels", None)
        if isinstance(panels, Mapping):
            for panel_rel in panels.values():
                _record(panel_rel if isinstance(panel_rel, str) else None)
    return results
