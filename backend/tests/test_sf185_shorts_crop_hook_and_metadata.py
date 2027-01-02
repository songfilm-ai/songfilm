# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for SF-185: single-pass shorts render hook and persisted framing/safe-zone metadata."""

from __future__ import annotations

import json
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from songfilm_api import schemas, service, shorts


def _create_split_color_video(dest: Path, duration: float = 12.0) -> None:
    """Create a 16:9 (640x360) video whose left half is bright red and right half is bright blue."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=red:s=320x360:r=24:d={duration}",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s=320x360:r=24:d={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-filter_complex",
            "[0:v][1:v]hstack=inputs=2[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(dest),
        ],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )


def _create_overlay_png(dest: Path, width: int = 1080, height: int = 1920) -> Path:
    """Create a transparent RGBA overlay with a solid green marker box in the top-left corner."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    for y in range(20, 120):
        for x in range(20, 120):
            img.putpixel((x, y), (0, 235, 0, 255))
    img.save(dest, format="PNG")
    return dest


def _sample_video_rgb(video_path: Path, timestamp: float, x: int, y: int) -> tuple[int, int, int]:
    """Decode one frame at ``timestamp`` via FFmpeg and return RGB pixel at ``(x, y)``."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ],
        check=True,
        capture_output=True,
        shell=False,
    )
    frame = Image.open(BytesIO(proc.stdout)).convert("RGB")
    px = frame.getpixel((x, y))
    assert isinstance(px, tuple) and len(px) == 3
    return int(px[0]), int(px[1]), int(px[2])


def _probe_dimensions(video_path: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(video_path),
        ],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
    )
    stream = json.loads(proc.stdout)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def _setup_project_with_split_video(client: TestClient, duration: float = 12.0) -> str:
    create_resp = client.post(
        "/api/projects",
        json={"title": "Single-Pass Reframe Demo", "demo_mode": True, "mode": "standard"},
    )
    assert create_resp.status_code == 201
    project_id = str(create_resp.json()["id"])
    project = service.open_project(project_id)
    final_mp4 = project.root / "output" / "final_preview.mp4"
    _create_split_color_video(final_mp4, duration=duration)
    service._save_project_meta(
        project_id,
        assembled_video_path="output/final_preview.mp4",
        stage="assembled",
    )
    return project_id


def test_default_shorts_generation_remains_backward_compatible(client: TestClient) -> None:
    project_id = _setup_project_with_split_video(client, duration=10.0)
    req = schemas.GenerateShortsRequest(
        aspect_ratio="9:16",
        reframe_mode="crop",
        clips=[
            schemas.CustomShortClipSpec(
                start=0.5,
                end=4.0,
                title="Default Clip",
                category="highlight",
            )
        ],
    )
    state = service.generate_project_shorts(project_id, req)
    assert len(state.clips) == 1
    assert state.crop_center_x is None
    assert state.crop_x_ratio is None
    assert state.face_detected is None
    assert state.safe_zone_ok is None
    assert state.safe_zone_warnings == []
    assert state.safe_zone_targets == []

    clip = state.clips[0]
    assert clip.crop_center_x is None
    assert clip.crop_center_y is None
    assert clip.face_detected is None
    assert clip.safe_zone_ok is None
    assert clip.safe_zone_warnings == []

    reloaded = client.get(f"/api/projects/{project_id}/shorts")
    assert reloaded.status_code == 200
    body = reloaded.json()
    assert len(body["clips"]) == 1
    assert body["crop_center_x"] is None
    assert body["safe_zone_warnings"] == []


def test_single_pass_clip_hook_applies_distinct_filters_overlay_and_persists_metadata(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = _setup_project_with_split_video(client, duration=12.0)
    overlay_png = _create_overlay_png(tmp_path / "overlay_badge.png")

    ffmpeg_calls: list[list[str]] = []
    real_run_ffmpeg = shorts._run_ffmpeg

    def _spy_run_ffmpeg(args: list[str]) -> None:
        ffmpeg_calls.append(list(args))
        real_run_ffmpeg(args)

    monkeypatch.setattr(shorts, "_run_ffmpeg", _spy_run_ffmpeg)

    seen_contexts: list[shorts.ShortsRenderContext] = []
    post_render_calls: list[tuple[Path, Path | None, str]] = []

    def _post_render(mp4_path: Path, jpg_path: Path | None, clip_id: str) -> None:
        assert mp4_path.is_file()
        assert jpg_path is not None and jpg_path.is_file()
        post_render_calls.append((mp4_path, jpg_path, clip_id))

    warning_right_edge = {
        "platform": "tiktok",
        "platform_name": "TikTok",
        "edge": "right",
        "inset_pct": 14.0,
        "message": "Subject sits close to the right action rail.",
    }

    def _clip_hook(ctx: shorts.ShortsRenderContext) -> shorts.ShortClipRenderPlan:
        seen_contexts.append(ctx)
        if ctx.clip_index == 0:
            # Piecewise cut-aware crop: left (red) for t < 1.8s, right (blue) for t >= 1.8s,
            # plus composited RGBA overlay in the exact same FFmpeg pass.
            vf = (
                "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                "crop=1080:1920:'if(lt(t,1.8),0,iw-1080)':(ih-1920)/2,setsar=1"
            )
            return shorts.ShortClipRenderPlan(
                video_filter=vf,
                overlay_image_path=overlay_png,
                post_render=_post_render,
                crop_center_x=0.25,
                crop_center_y=0.48,
                face_detected=True,
                safe_zone_ok=False,
                safe_zone_warnings=[warning_right_edge],
            )
        # Second clip: distinct right-aligned crop (blue), no overlay, safe zones clean.
        vf = (
            "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
            "crop=1080:1920:iw-1080:(ih-1920)/2,setsar=1"
        )
        return shorts.ShortClipRenderPlan(
            video_filter=vf,
            post_render=_post_render,
            crop_center_x=0.75,
            crop_center_y=0.5,
            face_detected=True,
            safe_zone_ok=True,
            safe_zone_warnings=[],
        )

    def _batch_hook(_clips: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "safe_zone_targets": ["tiktok", "youtube_shorts", "instagram_reels"],
        }

    req = schemas.GenerateShortsRequest(
        aspect_ratio="9:16",
        reframe_mode="crop",
        clips=[
            schemas.CustomShortClipSpec(
                start=0.5,
                end=4.5,
                title="Piecewise Cut Clip",
                category="vocal_hook",
            ),
            schemas.CustomShortClipSpec(
                start=5.5,
                end=9.0,
                title="Right-Biased Clip",
                category="drop",
            ),
        ],
    )
    state = service.generate_project_shorts(
        project_id,
        req,
        clip_render_hook=_clip_hook,
        batch_metadata_hook=_batch_hook,
    )

    # Hook called once per clip with accurate context.
    assert len(seen_contexts) == 2
    assert [c.clip_id for c in seen_contexts] == ["short_01", "short_02"]
    assert [c.clip_index for c in seen_contexts] == [0, 1]
    assert all(c.total_clips == 2 for c in seen_contexts)
    assert all(c.aspect_ratio == "9:16" and c.reframe_mode == "crop" for c in seen_contexts)
    assert all(c.has_audio is True for c in seen_contexts)

    # Single-pass invariant: exactly 1 libx264 encode + 1 poster extraction per clip (no re-encode).
    encode_calls = [args for args in ffmpeg_calls if "libx264" in args]
    poster_calls = [args for args in ffmpeg_calls if "-frames:v" in args]
    assert len(encode_calls) == 2
    assert len(poster_calls) == 2
    assert "if(lt(t,1.8),0,iw-1080)" in " ".join(encode_calls[0])
    assert "overlay=0:0:format=auto" in " ".join(encode_calls[0])
    assert "iw-1080:(ih-1920)/2" in " ".join(encode_calls[1])
    assert "overlay=0:0:format=auto" not in " ".join(encode_calls[1])

    # Post-render hook invoked once per clip.
    assert [cid for _, _, cid in post_render_calls] == ["short_01", "short_02"]

    # Verify real rendered pixels from the single-pass MP4 files.
    project = service.open_project(project_id)
    clip1_mp4 = project.path(state.clips[0].video_path)
    clip2_mp4 = project.path(state.clips[1].video_path)
    assert _probe_dimensions(clip1_mp4) == (1080, 1920)
    assert _probe_dimensions(clip2_mp4) == (1080, 1920)

    # Clip 1 at t=0.5s: red background + green overlay marker at (60, 60).
    r0, g0, b0 = _sample_video_rgb(clip1_mp4, 0.5, 540, 960)
    assert r0 > 180 and b0 < 60, f"Expected red left half at t=0.5s, got {(r0, g0, b0)}"
    or0, og0, ob0 = _sample_video_rgb(clip1_mp4, 0.5, 60, 60)
    assert og0 > 170 and or0 < 80, f"Expected green overlay at (60,60), got {(or0, og0, ob0)}"

    # Clip 1 at t=2.8s: piecewise crop switched to right half (blue).
    r1, g1, b1 = _sample_video_rgb(clip1_mp4, 2.8, 540, 960)
    assert b1 > 180 and r1 < 60, f"Expected blue right half at t=2.8s, got {(r1, g1, b1)}"

    # Clip 2 at t=1.0s: right half (blue), no green overlay at (60, 60).
    r2, g2, b2 = _sample_video_rgb(clip2_mp4, 1.0, 540, 960)
    assert b2 > 180 and r2 < 60, f"Expected blue right half in clip 2, got {(r2, g2, b2)}"
    or2, og2, ob2 = _sample_video_rgb(clip2_mp4, 1.0, 60, 60)
    assert ob2 > 180 and og2 < 60, f"Expected no overlay in clip 2, got {(or2, og2, ob2)}"

    # Metadata persisted in shorts.json and returned verbatim on reload via GET /shorts.
    assert state.crop_center_x == 0.5
    assert state.crop_x_ratio == 0.5
    assert state.face_detected is True
    assert state.safe_zone_ok is False
    assert len(state.safe_zone_warnings) == 1
    assert state.safe_zone_warnings[0].platform == "tiktok"
    assert state.safe_zone_targets == ["tiktok", "youtube_shorts", "instagram_reels"]

    reload_resp = client.get(f"/api/projects/{project_id}/shorts")
    assert reload_resp.status_code == 200
    reloaded = reload_resp.json()
    assert reloaded["crop_center_x"] == 0.5
    assert reloaded["crop_x_ratio"] == 0.5
    assert reloaded["face_detected"] is True
    assert reloaded["safe_zone_ok"] is False
    assert reloaded["safe_zone_targets"] == ["tiktok", "youtube_shorts", "instagram_reels"]
    assert len(reloaded["safe_zone_warnings"]) == 1
    assert reloaded["safe_zone_warnings"][0]["edge"] == "right"
    assert reloaded["clips"][0]["crop_center_x"] == 0.25
    assert reloaded["clips"][0]["crop_center_y"] == 0.48
    assert reloaded["clips"][0]["face_detected"] is True
    assert reloaded["clips"][0]["safe_zone_ok"] is False
    assert len(reloaded["clips"][0]["safe_zone_warnings"]) == 1
    assert reloaded["clips"][1]["crop_center_x"] == 0.75
    assert reloaded["clips"][1]["safe_zone_ok"] is True
    assert reloaded["clips"][1]["safe_zone_warnings"] == []

    # Deleting short_01 (the warning clip) refreshes batch metadata from short_02.
    del_resp = client.delete(f"/api/projects/{project_id}/shorts/short_01")
    assert del_resp.status_code == 200
    after_del = del_resp.json()
    assert len(after_del["clips"]) == 1
    assert after_del["crop_center_x"] == 0.75
    assert after_del["crop_x_ratio"] == 0.75
    assert after_del["face_detected"] is True
    assert after_del["safe_zone_ok"] is True
    assert after_del["safe_zone_warnings"] == []
    assert after_del["safe_zone_targets"] == ["tiktok", "youtube_shorts", "instagram_reels"]

    # Deleting the final clip clears batch framing metadata cleanly.
    del_last = client.delete(f"/api/projects/{project_id}/shorts/short_02")
    assert del_last.status_code == 200
    empty_state = del_last.json()
    assert empty_state["clips"] == []
    assert empty_state["crop_center_x"] is None
    assert empty_state["crop_x_ratio"] is None
    assert empty_state["face_detected"] is None
    assert empty_state["safe_zone_ok"] is None
    assert empty_state["safe_zone_warnings"] == []
    assert empty_state["safe_zone_targets"] == []


def test_medley_single_pass_segment_filters_and_overlay(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = _setup_project_with_split_video(client, duration=12.0)
    overlay_png = _create_overlay_png(tmp_path / "medley_badge.png")

    encode_calls: list[list[str]] = []
    real_run_ffmpeg = shorts._run_ffmpeg

    def _spy_run_ffmpeg(args: list[str]) -> None:
        if "libx264" in args:
            encode_calls.append(list(args))
        real_run_ffmpeg(args)

    monkeypatch.setattr(shorts, "_run_ffmpeg", _spy_run_ffmpeg)

    def _medley_hook(_ctx: shorts.ShortsRenderContext) -> shorts.ShortClipRenderPlan:
        left_vf = (
            "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
            "crop=1080:1920:0:(ih-1920)/2,setsar=1"
        )
        right_vf = (
            "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
            "crop=1080:1920:iw-1080:(ih-1920)/2,setsar=1"
        )
        return shorts.ShortClipRenderPlan(
            segment_video_filters=[left_vf, right_vf],
            overlay_image_path=overlay_png,
            crop_center_x=0.42,
            face_detected=True,
            safe_zone_ok=True,
        )

    req = schemas.GenerateShortsRequest(
        aspect_ratio="9:16",
        reframe_mode="crop",
        clips=[
            schemas.CustomShortClipSpec(
                start=0.5,
                end=7.5,
                title="Two-Part Medley",
                category="mini_medley",
                segments=[
                    schemas.ShortSegmentSpec(start=0.5, end=3.0, label="Part A"),
                    schemas.ShortSegmentSpec(start=5.5, end=8.0, label="Part B"),
                ],
            )
        ],
    )
    state = service.generate_project_shorts(project_id, req, clip_render_hook=_medley_hook)
    assert len(encode_calls) == 1
    assert len(state.clips) == 1

    project = service.open_project(project_id)
    medley_mp4 = project.path(state.clips[0].video_path)
    assert _probe_dimensions(medley_mp4) == (1080, 1920)

    # First segment (~1.0s): red left crop + green overlay.
    r0, _, b0 = _sample_video_rgb(medley_mp4, 1.0, 540, 960)
    assert r0 > 180 and b0 < 60
    or0, og0, _ = _sample_video_rgb(medley_mp4, 1.0, 60, 60)
    assert og0 > 170 and or0 < 80

    # Second segment (~3.5s): blue right crop + green overlay.
    r1, _, b1 = _sample_video_rgb(medley_mp4, 3.5, 540, 960)
    assert b1 > 180 and r1 < 60
    or1, og1, _ = _sample_video_rgb(medley_mp4, 3.5, 60, 60)
    assert og1 > 170 and or1 < 80


def test_legacy_and_malformed_shorts_json_reload_gracefully(client: TestClient) -> None:
    project_id = _setup_project_with_split_video(client, duration=8.0)
    project = service.open_project(project_id)
    out_dir = project.root / "output" / "shorts"
    out_dir.mkdir(parents=True, exist_ok=True)
    dummy_mp4 = out_dir / "short_01.mp4"
    dummy_mp4.write_bytes(b"mp4-placeholder")

    # 1. Legacy shorts.json without any framing or safe-zone keys.
    legacy_clip: dict[str, Any] = {
        "id": "short_01",
        "title": "Legacy Clip",
        "category": "highlight",
        "category_label": "Highlight",
        "reason": "Legacy",
        "start": 0.0,
        "end": 4.0,
        "duration": 4.0,
        "score": 1.0,
        "aspect_ratio": "9:16",
        "reframe_mode": "crop",
        "video_path": "output/shorts/short_01.mp4",
        "thumbnail_path": None,
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    legacy_payload: dict[str, Any] = {
        "profile": "single_song",
        "source_kind": "draft_preview",
        "source_video_path": "output/final_preview.mp4",
        "source_duration": 8.0,
        "aspect_ratio": "9:16",
        "reframe_mode": "crop",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "clips": [legacy_clip],
    }
    shorts.shorts_meta_path(project).write_text(json.dumps(legacy_payload), encoding="utf-8")

    resp = client.get(f"/api/projects/{project_id}/shorts")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["clips"]) == 1
    assert data["crop_center_x"] is None
    assert data["face_detected"] is None
    assert data["safe_zone_warnings"] == []
    assert data["clips"][0]["crop_center_x"] is None

    # 2. Malformed optional framing fields must not hide valid rendered clips.
    noisy_payload: dict[str, Any] = dict(legacy_payload)
    noisy_payload["crop_center_x"] = 4.2  # out-of-range -> ignored
    noisy_payload["safe_zone_warnings"] = [
        {"platform": "tiktok", "bad_key": True},
        {
            "platform": "tiktok",
            "platform_name": "TikTok",
            "edge": "right",
            "inset_pct": True,
            "message": "Boolean inset_pct must be rejected.",
        },
        "not-a-dict",
        {
            "platform": "youtube_shorts",
            "platform_name": "YouTube Shorts",
            "edge": "bottom",
            "inset_pct": 18.5,
            "message": "Subject overlaps bottom caption bar.",
        },
    ]
    noisy_clip = dict(legacy_clip)
    noisy_clip["crop_center_x"] = "invalid"
    noisy_clip["safe_zone_warnings"] = [{"incomplete": 1}]
    noisy_payload["clips"] = [noisy_clip]
    shorts.shorts_meta_path(project).write_text(json.dumps(noisy_payload), encoding="utf-8")

    resp2 = client.get(f"/api/projects/{project_id}/shorts")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert len(data2["clips"]) == 1
    assert data2["crop_center_x"] is None
    assert len(data2["safe_zone_warnings"]) == 1
    assert data2["safe_zone_warnings"][0]["platform"] == "youtube_shorts"
    assert data2["clips"][0]["crop_center_x"] is None
    assert data2["clips"][0]["safe_zone_warnings"] == []


def test_render_plan_validation_and_post_render_failure_cleanup(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = _setup_project_with_split_video(client, duration=8.0)
    req = schemas.GenerateShortsRequest(
        aspect_ratio="9:16",
        reframe_mode="crop",
        clips=[
            schemas.CustomShortClipSpec(
                start=0.5,
                end=3.5,
                title="Validation Clip",
                category="highlight",
            )
        ],
    )

    # Validation failures must raise BEFORE invoking FFmpeg.
    ffmpeg_invoked = False

    def _fail_if_called(_args: list[str]) -> None:
        nonlocal ffmpeg_invoked
        ffmpeg_invoked = True
        raise AssertionError("FFmpeg should not be invoked for invalid render plans")

    monkeypatch.setattr(shorts, "_run_ffmpeg", _fail_if_called)

    bad_symlink = tmp_path / "symlink_overlay.png"
    target_png = _create_overlay_png(tmp_path / "real_overlay.png")
    bad_symlink.symlink_to(target_png)

    invalid_plans = [
        shorts.ShortClipRenderPlan(video_filter="scale=1080:1920\x00bad"),
        shorts.ShortClipRenderPlan(
            video_filter="scale=1080:1920",
            filter_complex="[0:v]null[vout]",
        ),
        shorts.ShortClipRenderPlan(filter_complex="[0:v]null[wrong]"),
        shorts.ShortClipRenderPlan(overlay_image_path=bad_symlink),
        shorts.ShortClipRenderPlan(overlay_image_path=tmp_path / "missing.png"),
        shorts.ShortClipRenderPlan(overlay_image_path=Path("bad\noverlay.png")),
        shorts.ShortClipRenderPlan(crop_center_x=float("nan")),
        shorts.ShortClipRenderPlan(crop_center_x=1.25),
    ]

    def _return_plan(
        plan: shorts.ShortClipRenderPlan,
    ) -> shorts.ShortClipRenderHook:
        def _hook(_ctx: shorts.ShortsRenderContext) -> shorts.ShortClipRenderPlan:
            return plan

        return _hook

    for bad_plan in invalid_plans:
        with pytest.raises(ValueError):
            service.generate_project_shorts(
                project_id,
                req,
                clip_render_hook=_return_plan(bad_plan),
            )
    assert ffmpeg_invoked is False

    # Medley clip with filter_complex must raise ValueError instead of silently ignoring it.
    medley_req = schemas.GenerateShortsRequest(
        aspect_ratio="9:16",
        reframe_mode="crop",
        clips=[
            schemas.CustomShortClipSpec(
                start=0.5,
                end=6.0,
                title="Invalid Medley Filter Complex",
                category="mini_medley",
                segments=[
                    schemas.ShortSegmentSpec(start=0.5, end=3.0, label="A"),
                    schemas.ShortSegmentSpec(start=3.5, end=6.0, label="B"),
                ],
            )
        ],
    )
    with pytest.raises(ValueError, match="filter_complex is not supported"):
        service.generate_project_shorts(
            project_id,
            medley_req,
            clip_render_hook=_return_plan(
                shorts.ShortClipRenderPlan(filter_complex="[0:v]null[vout]")
            ),
        )
    assert ffmpeg_invoked is False

    # Post-render failure cleans up the rendered MP4/JPG and does not publish shorts.json.
    monkeypatch.undo()

    # Trailing semicolon in filter_complex + overlay_image_path still renders cleanly.
    semi_state = service.generate_project_shorts(
        project_id,
        req,
        clip_render_hook=lambda _ctx: shorts.ShortClipRenderPlan(
            filter_complex=(
                "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920:0:0,setsar=1[vout];"
            ),
            overlay_image_path=target_png,
        ),
    )
    assert len(semi_state.clips) == 1
    shorts.clear_all_shorts(service.open_project(project_id))

    def _failing_post_render(_mp4: Path, _jpg: Path | None, _clip_id: str) -> None:
        raise RuntimeError("simulated post-render failure")

    with pytest.raises(RuntimeError, match="simulated post-render failure"):
        service.generate_project_shorts(
            project_id,
            req,
            clip_render_hook=lambda _ctx: shorts.ShortClipRenderPlan(
                post_render=_failing_post_render
            ),
        )

    project = service.open_project(project_id)
    assert not (project.root / "output" / "shorts" / "short_01.mp4").exists()
    assert not (project.root / "output" / "shorts" / "short_01.jpg").exists()
    assert not shorts.shorts_meta_path(project).exists()


def test_blur_pad_mode_with_overlay_renders_in_single_pass(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = _setup_project_with_split_video(client, duration=8.0)
    overlay_png = _create_overlay_png(tmp_path / "blur_pad_overlay.png")

    encode_calls: list[list[str]] = []
    real_run_ffmpeg = shorts._run_ffmpeg

    def _spy_run_ffmpeg(args: list[str]) -> None:
        if "libx264" in args:
            encode_calls.append(list(args))
        real_run_ffmpeg(args)

    monkeypatch.setattr(shorts, "_run_ffmpeg", _spy_run_ffmpeg)

    req = schemas.GenerateShortsRequest(
        aspect_ratio="9:16",
        reframe_mode="blur_pad",
        clips=[
            schemas.CustomShortClipSpec(
                start=0.5,
                end=3.5,
                title="Blur Pad With Overlay",
                category="highlight",
            )
        ],
    )
    state = service.generate_project_shorts(
        project_id,
        req,
        clip_render_hook=lambda _ctx: shorts.ShortClipRenderPlan(
            overlay_image_path=overlay_png,
            face_detected=False,
            safe_zone_ok=True,
        ),
    )
    assert len(encode_calls) == 1
    assert len(state.clips) == 1
    project = service.open_project(project_id)
    mp4 = project.path(state.clips[0].video_path)
    assert _probe_dimensions(mp4) == (1080, 1920)
    or0, og0, _ = _sample_video_rgb(mp4, 1.0, 60, 60)
    assert og0 > 170 and or0 < 80
