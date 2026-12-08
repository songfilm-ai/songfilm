# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Phase 2 (M2C) tests: model-preserving LLM cost optimization in SongFilm."""

from __future__ import annotations

import ast
import io
import json
import math
import re
import struct
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    Framing,
    ReferenceSet,
    RetryStrategy,
    SetDesign,
    Shot,
    ShotType,
)
from PIL import Image

from songfilm_api import assistant, schemas, service, style_refs


def _make_png_bytes(color: tuple[int, int, int] = (30, 60, 90)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_png_file(path: Path, color: tuple[int, int, int] = (30, 60, 90)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_make_png_bytes(color))


def _wav_bytes(seconds: float = 1.0, sr: int = 22050) -> bytes:
    frames = max(1, int(seconds * sr))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        samples = bytearray()
        for i in range(frames):
            val = int(8000 * math.sin(2 * math.pi * 220 * i / sr))
            samples += struct.pack("<h", val)
        wf.writeframes(bytes(samples))
    return buf.getvalue()


def _planned_demo_project(client: TestClient) -> tuple[str, str]:
    created = client.post(
        "/api/projects",
        json={
            "title": "Phase2 Cost Studio",
            "music_style": "Atmospheric indie synth, 114 BPM",
            "director_guidance": "Amber streetlamps on wet pavement",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    plan_res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert plan_res.status_code == 200, plan_res.text
    first_shot_id = plan_res.json()["manifest"]["shots"][0]["id"]
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"shot_ids": [first_shot_id], "skip_preflight": True},
    )
    assert stills_res.status_code == 200, stills_res.text
    return pid, first_shot_id


# ---------------------------------------------------------------------------
# 1. Co-Director inspect_media default, caching hints, detail="low" & trimming
# ---------------------------------------------------------------------------


def test_assistant_chat_request_defaults_inspect_media_false() -> None:
    req = schemas.AssistantChatRequest(message="Make lighting warmer.")
    assert req.inspect_media is False
    explicit = schemas.AssistantChatRequest(message="Inspect frame", inspect_media=True)
    assert explicit.inspect_media is True


def test_co_director_chat_omits_images_by_default_and_passes_cache_system_without_model_switch(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, shot_id = _planned_demo_project(client)
    calls: list[dict[str, Any]] = []

    class _RecordingLLM:
        def complete_json(
            self,
            *,
            system: str,
            content: list[dict[str, Any]],
            schema: Any,
            cache_system: bool = False,
        ) -> Any:
            calls.append(
                {
                    "system": system,
                    "content": content,
                    "cache_system": cache_system,
                }
            )
            return schema.model_validate(
                {
                    "on_topic": True,
                    "reply": "Updated shot prompt.",
                    "suggested_fix": {
                        "shot_id": shot_id,
                        "still_prompt": "Warm amber rim-lit portrait.",
                        "target_asset": "prompt_only",
                        "rationale": "Adjusted lighting.",
                    },
                }
            )

    client.patch(f"/api/projects/{pid}/mode", json={"demo_mode": False, "llm_enabled": True})
    seen_purposes: list[str] = []
    orig_build = assistant.build_llm

    def _spy_build_llm(cfg: Any) -> Any:
        seen_purposes.append(f"{cfg.provider}:{cfg.model}")
        return _RecordingLLM()

    monkeypatch.setattr(assistant, "build_llm", _spy_build_llm)
    del orig_build

    # Default turn (omitting inspect_media) -> no images attached, cache_system=True forwarded
    res_default = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Make lighting warmer.", "shot_id": shot_id},
    )
    assert res_default.status_code == 200, res_default.text
    assert len(calls) == 1
    assert calls[0]["cache_system"] is True
    assert not any(b.get("type") == "image" for b in calls[0]["content"])
    assert calls[0]["content"][0].get("cacheable") is True
    assert calls[0]["content"][-1].get("cacheable") is None

    # Explicit inspect_media=True -> attaches generated still
    res_inspect = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Audit this shot.", "shot_id": shot_id, "inspect_media": True},
    )
    assert res_inspect.status_code == 200, res_inspect.text
    assert len(calls) == 2
    assert any(b.get("type") == "image" for b in calls[1]["content"])
    # Same configured model/provider used across turns (no model switching)
    assert len(set(seen_purposes)) == 1


def test_build_content_blocks_trims_shot_overview_and_uses_low_detail_for_multi_frames(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, first_shot_id = _planned_demo_project(client)
    project = service.open_project(pid)

    ref_rel = "assets/reference/singer_sheet.png"
    plate_rel = "assets/plates/stage_plate.png"
    video_rel = "assets/videos/s004.mp4"
    _make_png_file(project.root / ref_rel, (110, 50, 40))
    _make_png_file(project.root / plate_rel, (40, 110, 50))
    (project.root / video_rel).parent.mkdir(parents=True, exist_ok=True)
    (project.root / video_rel).write_bytes(b"fake-mp4")

    with project.edit_manifest() as manifest:
        base_shot = manifest.shot(first_shot_id)
        shots: list[Shot] = []
        for idx in range(8):
            sid = f"s{idx + 1:03d}"
            shots.append(
                base_shot.model_copy(
                    deep=True,
                    update={
                        "id": sid,
                        "index": idx,
                        "start": float(idx * 4),
                        "end": float((idx + 1) * 4),
                        "type": ShotType.LIPSYNC,
                        "framing": Framing.MEDIUM,
                        "setting": "Stage",
                        "still_prompt": f"Prompt for {sid}",
                        "motion_prompt": f"Motion for {sid}",
                        "still": base_shot.still if idx == 0 else AssetState(),
                        "video": (
                            AssetState(
                                status=AssetStatus.PASSED,
                                selected_attempt=1,
                                attempts=[
                                    Attempt(
                                        number=1,
                                        strategy=RetryStrategy.INITIAL,
                                        prompt=f"Motion for {sid}",
                                        path=video_rel,
                                        seed=42,
                                    )
                                ],
                            )
                            if idx == 3
                            else AssetState()
                        ),
                    },
                )
            )
        manifest.shots = shots
        manifest.visual_bible.settings = [
            SetDesign(name="Stage", description="Moody stage", plate=plate_rel)
        ]
        lead = manifest.character_for(shots[3].character)
        lead.references[lead.reference_key(shots[3].wardrobe)] = ReferenceSet(sheet=ref_rel)

    manifest = project.load_manifest()
    monkeypatch.setattr(
        assistant.media,
        "extract_frames",
        lambda _path, _n=512: [np.zeros((32, 32, 3), dtype=np.uint8) for _ in range(3)],
    )

    # Focused on shot index 3 (s004) -> overview contains only [idx-2 .. idx+2] = s002..s006
    blocks_mid = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shot("s004"),
        history=[],
        user_message="Inspect motion.",
        inspect_media=True,
    )
    overview_section = (
        blocks_mid[0]["text"]
        .split("SHOT LIST OVERVIEW:\n", 1)[1]
        .split("\n\nFOCUSED SHOT SPECIFICATION:", 1)[0]
    )
    overview_ids = re.findall(r"^- (s\d{3}) ", overview_section, flags=re.MULTILINE)
    assert overview_ids == ["s002", "s003", "s004", "s005", "s006"]

    # Static prefix & reference/plate blocks are cacheable; sampled frames use detail="low"
    assert blocks_mid[0].get("cacheable") is True
    assert blocks_mid[-1].get("cacheable") is None
    image_blocks = [b for b in blocks_mid if b.get("type") == "image"]
    # 1 char ref + 1 set plate + 3 sampled video frames = 5 images
    assert len(image_blocks) == 5
    assert image_blocks[0].get("cacheable") is True
    assert image_blocks[1].get("cacheable") is True
    for frame_block in image_blocks[2:]:
        assert frame_block.get("detail") == "low"

    # Single sampled video frame keeps default detail="auto" (omitted on block)
    monkeypatch.setattr(
        assistant.media,
        "extract_frames",
        lambda _path, _n=512: [np.zeros((32, 32, 3), dtype=np.uint8)],
    )
    blocks_single = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shot("s004"),
        history=[],
        user_message="Inspect single frame.",
        inspect_media=True,
    )
    single_imgs = [b for b in blocks_single if b.get("type") == "image"]
    assert len(single_imgs) == 3
    assert "detail" not in single_imgs[-1]

    # Boundary: shot at index 0 -> [s001, s002, s003]; shot is None -> all 8 shots (up to 30)
    blocks_start = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=manifest.shot("s001"),
        history=[],
        user_message="Check opening.",
        inspect_media=False,
    )
    start_section = (
        blocks_start[0]["text"]
        .split("SHOT LIST OVERVIEW:\n", 1)[1]
        .split("\n\nFOCUSED SHOT SPECIFICATION:", 1)[0]
    )
    assert re.findall(r"^- (s\d{3}) ", start_section, flags=re.MULTILINE) == [
        "s001",
        "s002",
        "s003",
    ]

    blocks_none = assistant._build_content_blocks(
        project=project,
        manifest=manifest,
        shot=None,
        history=[],
        user_message="Overall visual style?",
        inspect_media=False,
    )
    none_section = blocks_none[0]["text"].split("SHOT LIST OVERVIEW:\n", 1)[1]
    assert re.findall(r"^- (s\d{3}) ", none_section, flags=re.MULTILINE) == [
        f"s{i + 1:03d}" for i in range(8)
    ]


# ---------------------------------------------------------------------------
# 2. style_refs.py img_fp-only cache key
# ---------------------------------------------------------------------------


def test_style_refs_vision_cache_hits_on_text_edits_and_upgrades_from_local(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Style Cache Test", "demo_mode": False},
    )
    assert created.status_code == 201
    pid = created.json()["id"]
    assert (
        client.post(
            f"/api/projects/{pid}/inputs/style-references",
            files=[("files", ("mood.png", _make_png_bytes((20, 40, 120)), "image/png"))],
        ).status_code
        == 200
    )

    project = service.open_project(pid)

    # 1. Local Demo synthesis caches mode="local"
    local_notes = style_refs.synthesize_style_notes(
        project,
        demo_mode=True,
        music_style="Ambient folk",
        director_guidance="Candlelit cabin",
        use_llm=True,
    )
    assert "Color palette:" in local_notes

    # 2. Switching to Live mode with use_llm=True upgrades local cache -> calls Vision LLM once
    llm_calls = 0

    class _VisionLLM:
        def complete_json(self, *, system: str, content: list[dict[str, Any]], schema: Any) -> Any:
            nonlocal llm_calls
            llm_calls += 1
            return schema(
                visual_style="16mm warm nocturnal film",
                color_palette="Deep cobalt shadows with amber highlights",
                lighting="Practical tungsten key",
            )

    monkeypatch.setattr(style_refs, "build_llm", lambda _cfg: _VisionLLM())
    llm_notes = style_refs.synthesize_style_notes(
        project,
        demo_mode=False,
        music_style="Ambient folk",
        director_guidance="Candlelit cabin",
        use_llm=True,
    )
    assert llm_calls == 1
    assert "16mm warm nocturnal film" in llm_notes

    # 3. Editing music_style and director_guidance hits img_fp cache (0 extra Vision LLM calls)
    cached_after_text_edit = style_refs.synthesize_style_notes(
        project,
        demo_mode=False,
        music_style="Industrial techno 134 BPM",
        director_guidance="Rainy brutalist warehouse",
        use_llm=True,
    )
    assert cached_after_text_edit == llm_notes
    assert llm_calls == 1

    # Cache file records both image_fingerprint and full_fingerprint
    cache_payload = json.loads(
        (style_refs.style_refs_dir(project) / ".synthesis.json").read_text(encoding="utf-8")
    )
    assert cache_payload["mode"] == "llm"
    assert isinstance(cache_payload["image_fingerprint"], str)
    assert isinstance(cache_payload["full_fingerprint"], str)


# ---------------------------------------------------------------------------
# 3. prepare_project_from_audio skip / trim rules
# ---------------------------------------------------------------------------


def _setup_live_prepare_project(
    client: TestClient,
    *,
    music_style: str,
    director_guidance: str,
    lyrics_text: str,
    style_text: str | None,
) -> tuple[str, Path, Path]:
    created = client.post(
        "/api/projects",
        json={
            "title": "Prepare Cost Gate",
            "demo_mode": False,
            "music_style": music_style,
            "director_guidance": director_guidance,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    proj = service.open_project(pid)
    assert proj.config.inputs.mix is not None
    assert proj.config.inputs.vocals is not None
    assert proj.config.inputs.lyrics is not None
    assert proj.config.inputs.style is not None

    mix_path = proj.path(proj.config.inputs.mix)
    mix_path.parent.mkdir(parents=True, exist_ok=True)
    mix_path.write_bytes(_wav_bytes(1.0))

    vocals_path = proj.path(proj.config.inputs.vocals)
    vocals_path.write_bytes(_wav_bytes(1.0))

    lyrics_path = proj.path(proj.config.inputs.lyrics)
    lyrics_path.write_text(lyrics_text, encoding="utf-8")

    style_path = proj.path(proj.config.inputs.style)
    if style_text is not None:
        style_path.write_text(style_text, encoding="utf-8")
    else:
        style_path.unlink(missing_ok=True)
    return pid, lyrics_path, style_path


def test_prepare_skips_audio_llm_when_both_preserved_and_trims_style_only(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_prepare(scoped: Any, **kwargs: Any) -> Any:
        ly = scoped.write_text(scoped.config.inputs.lyrics, "[Verse 1]\nWhisper fallback\n")
        st = scoped.write_text(
            scoped.config.inputs.style, "Music style: Generic\n\nVisual direction: Generic\n"
        )
        return type(
            "PrepRes",
            (),
            {
                "style_path": st,
                "lyrics_path": ly,
                "tempo_bpm": 120.0,
                "duration": 10.0,
                "vocal_windows": 1,
                "transcribed_words": 2,
                "inferred_with_llm": False,
            },
        )()

    monkeypatch.setattr(service.mvd_api, "prepare", _fake_prepare)
    audio_calls: list[dict[str, Any]] = []

    def _spy_audio_llm(**kwargs: Any) -> Any:
        audio_calls.append(kwargs)
        return service.AudioIntelResult(
            music_style="Warm acoustic indie, 96 BPM",
            lyrics="[Verse 1]\nLLM should not overwrite preserved lyrics\n",
            director_guidance="Golden hour handheld shots.",
            backend="mock:audio",
        )

    monkeypatch.setattr(service, "analyze_audio_with_llm", _spy_audio_llm)

    # Case A: preserve_lyrics=True and preserve_style=True -> skip analyze_audio_with_llm completely
    pid_both, _, _ = _setup_live_prepare_project(
        client,
        music_style="Dark electro",
        director_guidance="Neon alleyway",
        lyrics_text="[Verse 1]\nCustom authored lyrics\n",
        style_text="Music style: Dark electro\n\nVisual direction: Neon alleyway\n",
    )
    service.prepare_project_from_audio(pid_both, overwrite=False, separate_drums=False)
    assert audio_calls == []

    # Case B: preserve_lyrics=True and preserve_style=False -> vocals_path=None & 120s audio_encoder
    pid_style_only, lyrics_path_b, _ = _setup_live_prepare_project(
        client,
        music_style="",
        director_guidance="",
        lyrics_text="[Verse 1]\nKeep my exact chorus lyrics\n",
        style_text=None,
    )
    captured_max_seconds: list[float] = []

    def _spy_audio_block(path: Path, *, max_seconds: float = 360.0) -> dict[str, Any]:
        captured_max_seconds.append(max_seconds)
        return {"type": "audio", "source": {"type": "base64", "data": "bXAz"}}

    monkeypatch.setattr(service, "mvd_audio_block", _spy_audio_block)

    out_b = service.prepare_project_from_audio(
        pid_style_only, overwrite=False, separate_drums=False
    )
    assert len(audio_calls) == 1
    assert audio_calls[0]["vocals_path"] is None
    assert callable(audio_calls[0]["audio_encoder"])
    assert audio_calls[0]["audio_encoder"](Path("dummy.wav")) == "bXAz"
    assert captured_max_seconds == [120.0]
    assert lyrics_path_b.read_text(encoding="utf-8") == "[Verse 1]\nKeep my exact chorus lyrics\n"
    assert out_b.project.music_style == "Warm acoustic indie, 96 BPM"

    # Case C: overwrite=True (preserve_lyrics=False) -> passes vocals_path & audio_encoder=None
    audio_calls.clear()
    service.prepare_project_from_audio(pid_style_only, overwrite=True, separate_drums=False)
    assert len(audio_calls) == 1
    assert audio_calls[0]["vocals_path"] is not None
    assert audio_calls[0].get("audio_encoder") is None
    assert "LLM should not overwrite" in lyrics_path_b.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 4. plan fingerprint memoization
# ---------------------------------------------------------------------------


def test_plan_fingerprint_memoization_reuses_manifest_until_inputs_or_force_change(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post(
        "/api/projects",
        json={"title": "Plan Cache Test", "demo_mode": True},
    )
    assert created.status_code == 201
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200

    real_plan = service.mvd_api.plan
    plan_calls: list[dict[str, Any]] = []
    progress_updates: list[dict[str, Any]] = []
    orig_set_stage = service._set_live_progress_stage

    def _counting_plan(*args: Any, **kwargs: Any) -> Any:
        plan_calls.append(dict(kwargs))
        return real_plan(*args, **kwargs)

    def _spy_stage(
        project_id: str,
        *,
        label: str,
        completed_items: int,
        percent: float | None = None,
    ) -> None:
        progress_updates.append(
            {"label": label, "completed_items": completed_items, "percent": percent}
        )
        orig_set_stage(project_id, label=label, completed_items=completed_items, percent=percent)

    monkeypatch.setattr(service.mvd_api, "plan", _counting_plan)
    monkeypatch.setattr(service, "_set_live_progress_stage", _spy_stage)

    # 1. Initial plan runs mvd_api.plan and writes .plan_fingerprint.json
    first = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert first.status_code == 200, first.text
    assert len(plan_calls) == 1
    first_plan_id = first.json()["plan_id"]
    root = service._project_root(pid)
    assert (root / ".plan_fingerprint.json").is_file()

    # 2. Repeated plan (force=False) with unchanged inputs skips mvd_api.plan & sets 100% progress
    progress_updates.clear()
    second = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert second.status_code == 200, second.text
    assert len(plan_calls) == 1
    assert second.json()["plan_id"] == first_plan_id
    assert any(
        u["completed_items"] == service.PLAN_STAGE_COUNT and u["percent"] == 100.0
        for u in progress_updates
    )

    # 3. Explicit Re-plan (force=True) ALWAYS runs mvd_api.plan
    forced = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert forced.status_code == 200, forced.text
    assert len(plan_calls) == 2
    assert forced.json()["plan_id"] != first_plan_id

    # 4. Changing lyrics.txt invalidates plan fingerprint even with force=False
    lyrics = client.get(f"/api/projects/{pid}").json()["inputs"]["lyrics_text"]
    assert (
        client.put(
            f"/api/projects/{pid}/inputs/text",
            json={
                "lyrics": lyrics + "\nFinal refrain line\n",
                "music_style": "Ambient pop",
                "director_guidance": "Soft twilight dusk",
            },
        ).status_code
        == 200
    )
    after_lyrics = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert after_lyrics.status_code == 200, after_lyrics.text
    assert len(plan_calls) == 3

    # 5. Changing config.planning (e.g. max_lipsync_share) invalidates plan fingerprint
    after_cfg = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": False, "max_lipsync_share": 0.4},
    )
    assert after_cfg.status_code == 200, after_cfg.text
    assert len(plan_calls) == 4

    # 6. Changing analysis.json mtime/content invalidates plan fingerprint
    analysis_path = root / "analysis.json"
    analysis_data = json.loads(analysis_path.read_text(encoding="utf-8"))
    analysis_data["tempo_bpm"] = float(analysis_data.get("tempo_bpm", 120.0)) + 1.0
    analysis_path.write_text(json.dumps(analysis_data), encoding="utf-8")
    after_analysis = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert after_analysis.status_code == 200, after_analysis.text
    assert len(plan_calls) == 5

    # 7. apply_tuning=True always re-runs mvd_api.plan
    after_tuning = client.post(
        f"/api/projects/{pid}/plan", json={"force": False, "apply_tuning": True}
    )
    assert after_tuning.status_code == 200, after_tuning.text
    assert len(plan_calls) == 6

    # 8. Corrupt .plan_fingerprint.json falls back cleanly to re-planning
    (root / ".plan_fingerprint.json").write_text("{bad json", encoding="utf-8")
    after_corrupt = client.post(f"/api/projects/{pid}/plan", json={"force": False})
    assert after_corrupt.status_code == 200, after_corrupt.text
    assert len(plan_calls) == 7


# ---------------------------------------------------------------------------
# 5. Model-agnostic core boundary check (R1)
# ---------------------------------------------------------------------------


def test_phase2_core_modules_remain_strictly_model_agnostic() -> None:
    core_dir = Path(assistant.__file__).resolve().parent
    prohibited_imports = {"openai", "anthropic", "google", "replicate", "fal", "fal_client"}
    prohibited_tokens = re.compile(
        r"\b(openai|anthropic|claude|gemini|chatgpt|gpt-4|gpt-5|qwen|kling|ltx|flux)\b",
        re.IGNORECASE,
    )
    for filename in ("schemas.py", "assistant.py", "style_refs.py", "service.py"):
        src = (core_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in prohibited_imports, (
                        f"Prohibited vendor import {alias.name!r} in {filename}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in prohibited_imports, (
                    f"Prohibited vendor import {node.module!r} in {filename}"
                )
        match = prohibited_tokens.search(src)
        assert match is None, f"Prohibited vendor/model token {match.group(0)!r} in {filename}"
