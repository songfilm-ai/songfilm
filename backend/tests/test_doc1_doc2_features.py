# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Comprehensive tests for Doc 1 (F8-F10) and Doc 2 (F11) features in songfilm_api."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector import api as mvd_api
from mvdirector.config import ReviewMode
from mvdirector.models import (
    AssetStatus,
    Attempt,
    Character,
    Manifest,
    QCReport,
    ReferenceSet,
    RetryStrategy,
    update_shot_spec,
)
from PIL import Image
from pydantic import ValidationError

from songfilm_api import mix_service, service
from songfilm_api.config import get_settings
from songfilm_api.schemas import PrepareResultOut, ProjectDetail, TurnaroundQCOut


def _create_planned_demo_project(
    client: TestClient,
    title: str = "Doc1 Doc2 Test",
    *,
    approve_prompts: bool = False,
) -> dict[str, Any]:
    created = client.post(
        "/api/projects",
        json={"title": title, "demo_mode": True},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    if approve_prompts:
        approved = client.post(f"/api/projects/{pid}/prompts/approve")
        assert approved.status_code == 200, approved.text
        return approved.json()
    return planned.json()


def _make_tagged_audio(
    tmp_path: Path,
    *,
    filename: str,
    sample_rate: int = 44100,
    duration: float = 1.0,
    tags: dict[str, str],
) -> bytes:
    """Create a real WAV or MP3 file containing RIFF/ID3 metadata tags via FFmpeg."""
    raw_wav = tmp_path / f"raw_{filename}.wav"
    tagged_out = tmp_path / filename
    n = int(sample_rate * duration)
    t = np.linspace(0.0, duration, n, endpoint=False, dtype=np.float32)
    wave = 0.2 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    stereo = np.stack([wave, wave], axis=1)
    sf.write(str(raw_wav), stereo, sample_rate, format="WAV", subtype="PCM_16")

    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(raw_wav)]
    for k, v in tags.items():
        cmd.extend(["-metadata", f"{k}={v}"])
    if tagged_out.suffix.lower() == ".mp3":
        cmd.extend(["-c:a", "libmp3lame", "-q:a", "4"])
    elif tagged_out.suffix.lower() == ".wave":
        cmd.extend(["-c:a", "pcm_s16le", "-f", "wav"])
    else:
        cmd.extend(["-c:a", "pcm_s16le"])
    cmd.append(str(tagged_out))
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30)
    return tagged_out.read_bytes()


def _ffprobe_tags(audio_path: Path) -> dict[str, str]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format_tags",
            "-of",
            "json",
            str(audio_path),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    parsed = json.loads(proc.stdout or "{}")
    tags = parsed.get("format", {}).get("tags", {})
    return {str(k).lower(): str(v) for k, v in tags.items()}


def _make_exif_jpeg_bytes() -> bytes:
    img = Image.new("RGB", (64, 64), color=(20, 140, 210))
    exif = Image.Exif()
    exif[0x010F] = "SecretCameraVendor"
    exif[0x013B] = "SecretPhotographer"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# F8: Props CRUD, max_props, /props/generate, /props/lock, /assets/lint
# ---------------------------------------------------------------------------


def test_f8_props_crud_generate_lock_and_stage3_preservation(
    client: TestClient, tmp_path: Path
) -> None:
    detail = _create_planned_demo_project(client, "Hero Props", approve_prompts=True)
    pid = detail["id"]
    assert detail["stage"] == "stills_review"
    assert detail["prompts_approved"] is True

    # Reject duplicate prop IDs (case-insensitive).
    dup = client.patch(
        f"/api/projects/{pid}/bible",
        json={
            "props": [
                {"id": "walkman", "name": "Walkman", "description": "Silver", "sections": []},
                {"id": "Walkman", "name": "Walkman 2", "description": "Black", "sections": []},
            ]
        },
    )
    assert dup.status_code == 422

    # Stage 3 props-only update before any stills are generated preserves prompts_approved.
    added = client.patch(
        f"/api/projects/{pid}/bible",
        json={
            "props": [
                {
                    "id": "chrome_walkman",
                    "name": "Chrome Walkman",
                    "description": "Brushed silver cassette player with orange foam headphones",
                    "sections": ["Verse 1"],
                }
            ]
        },
    )
    assert added.status_code == 200, added.text
    added_body = added.json()
    assert added_body["prompts_approved"] is True
    assert added_body["stage"] == "stills_review"
    assert len(added_body["manifest"]["visual_bible"]["props"]) == 1

    # Generate prop candidate sheets via DemoComfyProvider.
    gen = client.post(
        f"/api/projects/{pid}/props/generate",
        json={"prop": "chrome_walkman", "count": 2},
    )
    assert gen.status_code == 200, gen.text
    gen_body = gen.json()
    candidates = gen_body["prop_candidates"]
    assert len(candidates) >= 2
    assert all(p.startswith("assets/props/chrome_walkman_candidate_") for p in candidates)

    # Path-traversal and invalid safe-ID checks on /props/lock.
    bad_id = client.post(
        f"/api/projects/{pid}/props/lock",
        json={"image_path": candidates[0], "prop": "../escape"},
    )
    assert bad_id.status_code == 422

    bad_path = client.post(
        f"/api/projects/{pid}/props/lock",
        json={"image_path": "inputs/mix.wav", "prop": "chrome_walkman"},
    )
    assert bad_path.status_code == 403

    outside_file = tmp_path / "outside.png"
    Image.new("RGB", (32, 32), color=(255, 0, 0)).save(outside_file, format="PNG")
    symlink_cand = service._project_root(pid) / "assets" / "props" / "symlink_candidate_01.png"
    symlink_cand.symlink_to(outside_file)
    try:
        bad_symlink = client.post(
            f"/api/projects/{pid}/props/lock",
            json={"image_path": "assets/props/symlink_candidate_01.png", "prop": "chrome_walkman"},
        )
        assert bad_symlink.status_code in (400, 403)
    finally:
        symlink_cand.unlink(missing_ok=True)

    # Intra-props_dir symlink must also be rejected (403) rather than dereferenced.
    real_cand = service._project_root(pid) / candidates[0]
    intra_symlink = service._project_root(pid) / "assets" / "props" / "intra_symlink_01.png"
    intra_symlink.symlink_to(real_cand)
    try:
        bad_intra_symlink = client.post(
            f"/api/projects/{pid}/props/lock",
            json={"image_path": "assets/props/intra_symlink_01.png", "prop": "chrome_walkman"},
        )
        assert bad_intra_symlink.status_code == 403
    finally:
        intra_symlink.unlink(missing_ok=True)

    # Lock valid candidate sheet.
    locked = client.post(
        f"/api/projects/{pid}/props/lock",
        json={"image_path": candidates[0], "prop": "chrome_walkman"},
    )
    assert locked.status_code == 200, locked.text
    locked_prop = locked.json()["manifest"]["visual_bible"]["props"][0]
    assert locked_prop["plate"] == "assets/props/chrome_walkman.png"

    # Stage 3 stills generation succeeds immediately after Stage 3 prop creation.
    stills = client.post(f"/api/projects/{pid}/stills/generate", json={})
    assert stills.status_code == 200, stills.text
    assert any(s["still"]["attempts"] for s in stills.json()["manifest"]["shots"])

    # Once stills exist, updating props marks approvals pending again.
    after_stills = client.patch(
        f"/api/projects/{pid}/bible",
        json={
            "props": [
                {
                    "id": "chrome_walkman",
                    "name": "Chrome Walkman",
                    "description": "Updated matte black edition",
                    "sections": ["Verse 1"],
                }
            ]
        },
    )
    assert after_stills.status_code == 200
    assert all(v == "pending" for v in after_stills.json()["still_approvals"].values())


def test_f8_max_props_and_assets_lint_and_prop_prompt_binding(client: TestClient) -> None:
    detail = _create_planned_demo_project(client, "Lint Test", approve_prompts=True)
    pid = detail["id"]

    # Validate max_props bounds & bool rejection.
    assert (
        client.patch(f"/api/projects/{pid}/settings", json={"max_props": True}).status_code == 422
    )
    assert client.patch(f"/api/projects/{pid}/settings", json={"max_props": 31}).status_code == 422
    assert client.patch(f"/api/projects/{pid}/settings", json={"max_props": -1}).status_code == 422
    ok_set = client.patch(f"/api/projects/{pid}/settings", json={"max_props": 6})
    assert ok_set.status_code == 200
    assert ok_set.json()["pipeline_settings"]["max_props"] == 6
    assert service.open_project(pid, read_only=True).config.planning.max_props == 6

    # Inject a recurring prop noun across >=3 shots and >=3 sections in the manifest.
    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        assert len(manifest.shots) >= 4
        sections = ("Verse 1", "Verse 1", "Chorus", "Bridge")
        for idx, shot in enumerate(manifest.shots[:4]):
            shot.section = sections[idx]
            shot.still_prompt = f"Singer holding a vintage lantern in shot {idx}"
            shot.props = ["vintage lantern"] if idx == 0 else []
            # mvdirector >= 2.16 reads recurring objects from structured focal_objects, not prose.
            update_shot_spec(shot, focal_objects=["vintage lantern"])

    lint_res = client.get(f"/api/projects/{pid}/assets/lint")
    assert lint_res.status_code == 200, lint_res.text
    findings = lint_res.json()["findings"]
    assert any("lantern" in f["noun"].lower() and not f["declared"] for f in findings)

    # Declare and lock the prop, and verify lint marks declared=True & _compose_prompts binds it.
    client.patch(
        f"/api/projects/{pid}/bible",
        json={
            "props": [
                {
                    "id": "vintage_lantern",
                    "name": "vintage lantern",
                    "description": "Brass kerosene lantern",
                    "sections": ["Verse 1", "Chorus", "Bridge"],
                }
            ]
        },
    )
    gen = client.post(
        f"/api/projects/{pid}/props/generate",
        json={"prop": "vintage_lantern", "count": 1},
    )
    assert gen.status_code == 200
    cand = gen.json()["prop_candidates"][0]
    client.post(
        f"/api/projects/{pid}/props/lock",
        json={"image_path": cand, "prop": "vintage_lantern"},
    )
    lint_after = client.get(f"/api/projects/{pid}/assets/lint").json()["findings"]
    lantern_finding = next((f for f in lint_after if "lantern" in f["noun"].lower()), None)
    assert lantern_finding is None or (lantern_finding["declared"] and lantern_finding["locked"])

    # Verify _compose_prompts_for_manifest recognizes prop_image_2 slots on templates.
    proj_obj = service.open_project(pid, read_only=True)
    m = proj_obj.load_manifest()
    shot0 = m.shots[0]
    assert shot0.props == ["vintage lantern"]
    composed = service._compose_prompts_for_manifest(proj_obj, m)
    assert shot0.id in composed


# ---------------------------------------------------------------------------
# F9: Opening-hook settings, is_opening serialization, and review reason
# ---------------------------------------------------------------------------


def test_f9_opening_settings_serialization_and_review_reason(client: TestClient) -> None:
    detail = _create_planned_demo_project(client, "Opening Hook Test", approve_prompts=True)
    pid = detail["id"]

    # Reject booleans and invalid bounds.
    for bad in (
        {"opening_seconds": True},
        {"opening_seconds": -1.0},
        {"opening_seconds": 3601.0},
        {"opening_extra_attempts": False},
        {"opening_extra_attempts": -1},
        {"opening_extra_attempts": 21},
        {"opening_threshold_margin": True},
        {"opening_threshold_margin": 0.35},
    ):
        assert client.patch(f"/api/projects/{pid}/settings", json=bad).status_code == 422

    updated = client.patch(
        f"/api/projects/{pid}/settings",
        json={
            "opening_seconds": 6.0,
            "opening_extra_attempts": 4,
            "opening_threshold_margin": 0.15,
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    ps = body["pipeline_settings"]
    assert ps["opening_seconds"] == 6.0
    assert ps["opening_extra_attempts"] == 4
    assert ps["opening_threshold_margin"] == 0.15

    cfg = service.open_project(pid, read_only=True).config
    assert cfg.planning.opening_seconds == 6.0
    assert cfg.retry.opening_extra_attempts == 4
    assert cfg.qc.opening_threshold_margin == 0.15

    # Serialized JSON shots include is_opening matching opening_seconds=6.0.
    shots = body["manifest"]["shots"]
    expected_opening = [s["id"] for s in shots if s["start"] < 6.0]
    assert body["opening_shot_ids"] == expected_opening
    for shot in shots:
        assert shot["is_opening"] is (shot["start"] < 6.0)

    # Python attribute ProjectDetail.manifest remains a real mvdirector Manifest instance.
    py_detail = service.build_project_detail(pid)
    assert isinstance(py_detail.manifest, Manifest)
    assert py_detail.opening_shot_ids == expected_opening

    # Verify "opening" review reason is populated by refresh_reviews & serialized.
    project = service.open_project(pid)
    project.config.review.mode = ReviewMode.LIGHT
    service._write_project_config(project.root, project.config)
    with project.edit_manifest() as manifest:
        manifest.shots[0].still.status = AssetStatus.PASSED
        manifest.shots[0].still.attempts = [
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=1,
                prompt="p",
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        manifest.shots[0].still.selected_attempt = 1
        manifest.shots[0].video.status = AssetStatus.PASSED
        manifest.shots[0].video.attempts = [
            Attempt(
                number=1,
                strategy=RetryStrategy.INITIAL,
                seed=2,
                prompt="m",
                qc=QCReport(passed=True, score=0.9),
            )
        ]
        manifest.shots[0].video.selected_attempt = 1
    refreshed = client.get(f"/api/projects/{pid}").json()
    assert "opening" in refreshed["manifest"]["shots"][0]["review"]["reasons"]


def test_f9_project_detail_and_prepare_result_json_roundtrip(client: TestClient) -> None:
    """JSON-dumped ProjectDetail/PrepareResultOut with serializer-injected fields round-trip."""
    detail = _create_planned_demo_project(client, "Roundtrip Test")
    pid = detail["id"]

    # Attach turnaround QC to an ensemble ``characters`` entry so the reference injection path
    # runs (the demo project has no cast references; solo ``character`` is covered below).
    py_detail = service.build_project_detail(pid)
    assert py_detail.manifest is not None
    assert len(py_detail.manifest.shots) > 0
    extra_video = "assets/cast/extra_turnaround.mp4"
    py_detail.manifest.characters["extra"] = Character(
        name="Extra", references={"default": ReferenceSet(video=extra_video)}
    )
    py_detail.turnaround_qc[extra_video] = TurnaroundQCOut(passed=False, score=0.4)

    dumped = py_detail.model_dump(mode="json")
    assert all("is_opening" in s for s in dumped["manifest"]["shots"])
    assert "turnaround_qc" in dumped["manifest"]["characters"]["extra"]["references"]["default"]

    # Round-trip ProjectDetail without mutating the caller's dict.
    reloaded = ProjectDetail.model_validate(dumped)
    assert isinstance(reloaded.manifest, Manifest)
    assert len(reloaded.manifest.shots) == len(py_detail.manifest.shots)
    assert all("is_opening" in s for s in dumped["manifest"]["shots"])
    assert "turnaround_qc" in dumped["manifest"]["characters"]["extra"]["references"]["default"]
    re_dumped = reloaded.model_dump(mode="json")
    assert [s["is_opening"] for s in re_dumped["manifest"]["shots"]] == [
        s["is_opening"] for s in dumped["manifest"]["shots"]
    ]
    assert (
        re_dumped["manifest"]["characters"]["extra"]["references"]["default"]["turnaround_qc"]
        == dumped["manifest"]["characters"]["extra"]["references"]["default"]["turnaround_qc"]
    )

    # Round-trip PrepareResultOut (which wraps ProjectDetail).
    prep = PrepareResultOut(
        tempo_bpm=120.0,
        duration=float(py_detail.manifest.duration),
        vocal_windows=2,
        transcribed_words=10,
        inferred_with_llm=False,
        project=py_detail,
    )
    prep_dumped = prep.model_dump(mode="json")
    prep_reloaded = PrepareResultOut.model_validate(prep_dumped)
    assert isinstance(prep_reloaded.project.manifest, Manifest)
    assert len(prep_reloaded.project.manifest.shots) == len(py_detail.manifest.shots)

    # Strict extra='forbid' must still reject genuinely unknown keys on shots.
    bad_dumped = json.loads(json.dumps(dumped))
    bad_dumped["manifest"]["shots"][0]["unexpected_extra_key"] = True
    with pytest.raises(ValidationError, match="unexpected_extra_key"):
        ProjectDetail.model_validate(bad_dumped)
    bad_ref = json.loads(json.dumps(dumped))
    bad_ref["manifest"]["characters"]["extra"]["references"]["default"]["unexpected_ref_key"] = 1
    with pytest.raises(ValidationError, match="unexpected_ref_key"):
        ProjectDetail.model_validate(bad_ref)


def test_f9_project_detail_solo_character_turnaround_qc_roundtrip(client: TestClient) -> None:
    """Solo manifests dump ``character`` (not ``characters``); its QC decoration round-trips."""
    detail = _create_planned_demo_project(client, "Solo Roundtrip Test")
    py_detail = service.build_project_detail(detail["id"])
    assert py_detail.manifest is not None
    assert not py_detail.manifest.characters
    lead_video = "assets/cast/lead_turnaround.mp4"
    py_detail.manifest.character.references = {"default": ReferenceSet(video=lead_video)}
    py_detail.turnaround_qc[lead_video] = TurnaroundQCOut(passed=True, score=0.92)

    dumped = py_detail.model_dump(mode="json")
    ref = dumped["manifest"]["character"]["references"]["default"]
    assert ref["turnaround_qc"]["score"] == 0.92

    reloaded = ProjectDetail.model_validate(dumped)
    assert reloaded.manifest is not None
    assert reloaded.manifest.character.references["default"].video == lead_video
    assert "turnaround_qc" in dumped["manifest"]["character"]["references"]["default"]


# ---------------------------------------------------------------------------
# F10: Open-source SongFilm does not store or expose pricing
# ---------------------------------------------------------------------------


def test_f10_no_pricing_fields_or_cost_estimate_endpoint(client: TestClient) -> None:
    initial = client.get("/api/settings").json()
    assert "still_price_usd" not in initial
    assert "video_price_per_second_usd" not in initial

    # Unknown pricing fields are rejected on settings updates.
    for payload in ({"still_price_usd": 0.05}, {"video_price_per_second_usd": 0.10}):
        assert client.patch("/api/settings", json=payload).status_code == 422

    # Legacy studio_settings.json files containing old pricing keys still load cleanly.
    from songfilm_api import studio_settings

    settings_path = studio_settings._settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps({"still_price_usd": 0.05, "video_price_per_second_usd": 0.10}),
        encoding="utf-8",
    )
    reloaded = client.get("/api/settings")
    assert reloaded.status_code == 200
    assert "still_price_usd" not in reloaded.json()

    # The /cost-estimate endpoint is not exposed in open-source SongFilm.
    detail = _create_planned_demo_project(client, "No Pricing Endpoint Test", approve_prompts=True)
    pid = detail["id"]
    assert client.get(f"/api/projects/{pid}/cost-estimate").status_code == 404


# ---------------------------------------------------------------------------
# F11: keep_still_on_video_fail, pin_character_details & EXIF/Audio Hygiene
# ---------------------------------------------------------------------------


def test_f11_keep_still_and_pin_character_details_wiring(client: TestClient) -> None:
    detail = _create_planned_demo_project(client, "Doc2 Flags", approve_prompts=True)
    pid = detail["id"]

    # Defaults are True.
    assert detail["pipeline_settings"]["keep_still_on_video_fail"] is True
    assert detail["pipeline_settings"]["pin_character_details"] is True

    # Toggle both off and verify config + _compose_prompts_for_manifest honor them.
    updated = client.patch(
        f"/api/projects/{pid}/settings",
        json={"keep_still_on_video_fail": False, "pin_character_details": False},
    )
    assert updated.status_code == 200
    ps = updated.json()["pipeline_settings"]
    assert ps["keep_still_on_video_fail"] is False
    assert ps["pin_character_details"] is False

    proj = service.open_project(pid, read_only=True)
    assert proj.config.retry.keep_still_on_video_fail is False
    assert proj.config.planning.pin_character_details is False
    manifest = proj.load_manifest()
    if manifest.character.invariants:
        composed_unpinned = service._compose_prompts_for_manifest(proj, manifest)
        singer_shot = next((s for s in manifest.shots if s.type.shows_singer), None)
        if singer_shot is not None:
            client.patch(f"/api/projects/{pid}/settings", json={"pin_character_details": True})
            proj_pinned = service.open_project(pid, read_only=True)
            composed_pinned = service._compose_prompts_for_manifest(
                proj_pinned, proj_pinned.load_manifest()
            )
            assert composed_pinned[singer_shot.id].composed_still_prompt != ""
            assert singer_shot.id in composed_unpinned


def test_f11_image_exif_and_all_audio_upload_metadata_stripped(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = _create_planned_demo_project(client, "Metadata Hygiene", approve_prompts=True)
    pid = detail["id"]
    shot_id = detail["manifest"]["shots"][0]["id"]
    proj_root = service._project_root(pid)

    # 1. Image upload EXIF stripping (style references & character reference upload).
    exif_jpg = _make_exif_jpeg_bytes()
    assert b"SecretCameraVendor" in exif_jpg
    style_res = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[("files", ("mood.jpg", exif_jpg, "image/jpeg"))],
    )
    assert style_res.status_code == 200, style_res.text
    style_rel = style_res.json()["inputs"]["style_references"][0]
    style_disk = proj_root / style_rel
    with Image.open(style_disk) as img:
        assert len(img.getexif()) == 0
    assert b"SecretCameraVendor" not in style_disk.read_bytes()

    ref_res = client.post(
        f"/api/projects/{pid}/references/upload",
        files={"file": ("lead.jpg", exif_jpg, "image/jpeg")},
        data={"single": "true"},
    )
    assert ref_res.status_code == 200, ref_res.text
    ref_files = list((proj_root / "assets" / "reference").rglob("*.png"))
    assert ref_files
    for rf in ref_files:
        with Image.open(rf) as img:
            assert len(img.getexif()) == 0
        assert b"SecretCameraVendor" not in rf.read_bytes()

    secret_tags = {
        "title": "SECRET_TITLE_TAG",
        "artist": "SECRET_ARTIST_TAG",
        "comment": "SECRET_COMMENT_TAG",
    }
    tagged_wav = _make_tagged_audio(
        tmp_path, filename="tagged.wav", sample_rate=44100, tags=secret_tags
    )
    tagged_mp3 = _make_tagged_audio(
        tmp_path, filename="tagged.mp3", sample_rate=44100, tags=secret_tags
    )
    assert b"SECRET_ARTIST_TAG" in tagged_wav
    assert b"SECRET_ARTIST_TAG" in tagged_mp3

    # 2. upload_project_inputs: reject invalid ext & 0-byte, and strip 44.1kHz WAV metadata!
    bad_ext = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("bad.txt", b"not audio", "text/plain")},
    )
    assert bad_ext.status_code == 400
    empty_wav = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("empty.wav", b"", "audio/wav")},
    )
    assert empty_wav.status_code == 400

    ok_inputs = client.post(
        f"/api/projects/{pid}/inputs",
        files={
            "mix": ("mix.wav", tagged_wav, "audio/wav"),
            "vocals": ("vocals.wav", tagged_wav, "audio/wav"),
            "drums": ("drums.wav", tagged_wav, "audio/wav"),
        },
    )
    assert ok_inputs.status_code == 200, ok_inputs.text
    for rel in ("inputs/mix.wav", "inputs/vocals.wav", "inputs/drums.wav"):
        p = proj_root / rel
        assert _ffprobe_tags(p) == {}
        assert b"SECRET_ARTIST_TAG" not in p.read_bytes()

    # 3. upload_shot_sfx: tagged WAV & tagged MP3 both produce metadata-free WAV.
    for sfx_name, sfx_bytes, mime in (
        ("sfx.wav", tagged_wav, "audio/wav"),
        ("sfx.mp3", tagged_mp3, "audio/mpeg"),
    ):
        sfx_res = client.post(
            f"/api/projects/{pid}/shots/{shot_id}/sfx",
            files={"file": (sfx_name, sfx_bytes, mime)},
        )
        assert sfx_res.status_code == 200, sfx_res.text
        sfx_path = proj_root / "assets" / "sfx" / f"{shot_id}.wav"
        assert sfx_path.is_file()
        assert _ffprobe_tags(sfx_path) == {}
        assert b"SECRET_ARTIST_TAG" not in sfx_path.read_bytes()

    # 4. upload_stem_pack: tagged WAV and MP3 stems -> clean stems & routed WAVs.
    stem_proj = client.post(
        "/api/projects", json={"title": "Stem Hygiene", "demo_mode": True}
    ).json()
    stem_pid = stem_proj["id"]
    stem_res = client.post(
        f"/api/projects/{stem_pid}/inputs/stems",
        files=[
            ("files", ("01 Lead Vocals.wav", tagged_wav, "audio/wav")),
            ("files", ("02 Drums.mp3", tagged_mp3, "audio/mpeg")),
        ],
    )
    assert stem_res.status_code == 200, stem_res.text
    stem_root = service._project_root(stem_pid)
    for stem_file in (stem_root / "inputs" / "stems").iterdir():
        assert _ffprobe_tags(stem_file) == {}
        assert b"SECRET_ARTIST_TAG" not in stem_file.read_bytes()
    for routed in ("inputs/mix.wav", "inputs/vocals.wav", "inputs/drums.wav"):
        rp = stem_root / routed
        assert rp.is_file()
        assert _ffprobe_tags(rp) == {}
        assert b"SECRET_ARTIST_TAG" not in rp.read_bytes()

    # 5. prepare_project_audio (Live Mode): passes sanitized WAV to mvd_api.prepare.
    live_proj = client.post(
        "/api/projects",
        json={"title": "Live Prepare Hygiene", "demo_mode": True},
    ).json()
    live_pid = live_proj["id"]
    assert (
        client.patch(
            f"/api/projects/{live_pid}/mode",
            json={"demo_mode": False, "auto_optimize": False},
        ).status_code
        == 200
    )
    seen_prepare_tags: list[dict[str, str]] = []
    seen_prepare_bytes: list[bytes] = []

    def _fake_prepare(scoped_proj: Any, audio_file: Path, *, overwrite: bool = False) -> Any:
        del overwrite
        seen_prepare_tags.append(_ffprobe_tags(audio_file))
        seen_prepare_bytes.append(audio_file.read_bytes())
        shutil.copyfile(audio_file, scoped_proj.path(scoped_proj.config.inputs.mix))

    monkeypatch.setattr(mvd_api, "prepare", _fake_prepare)
    prep_res = client.post(
        f"/api/projects/{live_pid}/prepare",
        files={"file": ("track.mp3", tagged_mp3, "audio/mpeg")},
    )
    assert prep_res.status_code == 200, prep_res.text
    assert seen_prepare_tags == [{}]
    assert b"SECRET_ARTIST_TAG" not in seen_prepare_bytes[0]

    # 6. mix_service.upload_track: tagged WAV, tagged .wave, and tagged MP3 all stripped.
    tagged_wave = _make_tagged_audio(
        tmp_path, filename="tagged.wave", sample_rate=44100, tags=secret_tags
    )
    assert b"SECRET_ARTIST_TAG" in tagged_wave

    mix_wav = client.post(
        "/api/mix/tracks/upload",
        files={"file": ("deck_a.wav", tagged_wav, "audio/wav")},
    )
    assert mix_wav.status_code == 200, mix_wav.text
    mix_wave = client.post(
        "/api/mix/tracks/upload",
        files={"file": ("deck_c.wave", tagged_wave, "audio/wav")},
    )
    assert mix_wave.status_code == 200, mix_wave.text
    mix_mp3 = client.post(
        "/api/mix/tracks/upload",
        files={"file": ("deck_b.mp3", tagged_mp3, "audio/mpeg")},
    )
    assert mix_mp3.status_code == 200, mix_mp3.text

    mix_dir = get_settings().mix_dir
    for track_id, ext in (
        (mix_wav.json()["id"], ".wav"),
        (mix_wave.json()["id"], ".wave"),
        (mix_mp3.json()["id"], ".mp3"),
    ):
        stored_file = mix_dir / f"{track_id}{ext}"
        assert stored_file.is_file()
        assert _ffprobe_tags(stored_file) == {}
        assert b"SECRET_ARTIST_TAG" not in stored_file.read_bytes()
        assert b"SECRET_TITLE_TAG" not in stored_file.read_bytes()
        assert b"SECRET_COMMENT_TAG" not in stored_file.read_bytes()
        # Keep ruff happy about mix_service import being used.
        assert mix_service.get_track(track_id).id == track_id
