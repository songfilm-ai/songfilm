# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for non-QC QA fixes in songfilm_api."""

from __future__ import annotations

from mvdirector.models import (
    AssetState,
    AssetStatus,
    Attempt,
    AudioSlice,
    Character,
    Framing,
    Manifest,
    RetryStrategy,
    Shot,
    ShotType,
    VisualBible,
)

from songfilm_api import assistant, service
from songfilm_api.schemas import PatchInputsRequest, SectionMarkerItem


def _sample_manifest(with_video_attempt: bool = False) -> Manifest:
    video_state = AssetState(
        status=AssetStatus.PASSED if with_video_attempt else AssetStatus.PENDING,
        attempts=(
            [
                Attempt(
                    number=1,
                    path="assets/videos/s001_a01.mp4",
                    seed=1,
                    strategy=RetryStrategy.INITIAL,
                    prompt="Camera holds steady",
                )
            ]
            if with_video_attempt
            else []
        ),
    )
    return Manifest(
        title="Test",
        fps=24,
        duration=6.0,
        visual_bible=VisualBible(style="moody neon night"),
        characters={"lead": Character(name="Lead", appearance="singer")},
        shots=[
            Shot(
                id="s001",
                index=0,
                type=ShotType.LIPSYNC,
                framing=Framing.CLOSE_UP,
                start=0.0,
                end=3.0,
                num_frames=73,
                audio_slice=AudioSlice(
                    path="assets/audio/s001.wav", start=0.0, end=3.0, head_handle=0.0
                ),
                setting="alley",
                still_prompt="Close-up in alley",
                video=video_state,
            )
        ],
    )


def test_patch_inputs_accepts_vocals_and_max_lipsync_share():
    req = PatchInputsRequest(vocals="multi", max_lipsync_share=0.75)
    assert req.vocals == "multi"
    assert req.max_lipsync_share == 0.75


def test_inputs_reject_bool_for_max_lipsync_share():
    import pytest
    from pydantic import ValidationError

    from songfilm_api.schemas import UpdateTextInputsRequest

    with pytest.raises(ValidationError, match="boolean"):
        PatchInputsRequest(max_lipsync_share=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="boolean"):
        PatchInputsRequest(max_lipsync_share=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="boolean"):
        UpdateTextInputsRequest(max_lipsync_share=True)  # type: ignore[arg-type]


def test_section_marker_item_rejects_inverted_bounds_and_over_24h():
    import pytest

    item = SectionMarkerItem(label="Chorus 1", start=12.0, end=30.0)
    assert item.label == "Chorus 1"
    with pytest.raises(ValueError, match="end"):
        SectionMarkerItem(label="Chorus 1", start=30.0, end=12.0)
    with pytest.raises(ValueError):
        SectionMarkerItem(label="Outro", start=0.0, end=86400.1)
    with pytest.raises(ValueError):
        SectionMarkerItem(label="Outro", start=0.0, end=1e308)


def test_preserve_stage_after_still_mutation_keeps_stage4_when_videos_exist():
    # Without videos: video_prompts_review regresses to stills_review
    stage, vpa = service._preserve_stage_after_still_mutation(
        "video_prompts_review", True, _sample_manifest(with_video_attempt=False)
    )
    assert stage == "stills_review"
    assert vpa is False

    # With existing videos: never regress Stage 4
    stage, vpa = service._preserve_stage_after_still_mutation(
        "videos_review", True, _sample_manifest(with_video_attempt=True)
    )
    assert stage == "videos_review"
    assert vpa is True

    # Even if stage was video_prompts_review while clips already exist: preserve Stage 4
    stage, vpa = service._preserve_stage_after_still_mutation(
        "video_prompts_review", True, _sample_manifest(with_video_attempt=True)
    )
    assert stage == "video_prompts_review"
    assert vpa is True

    # Stale assembly steps back to videos_review so Stage 4 stays open without stale assembled flag
    stage, vpa = service._preserve_stage_after_still_mutation(
        "assembled", True, _sample_manifest(with_video_attempt=True)
    )
    assert stage == "videos_review"
    assert vpa is True

    # Early stages with video_prompts_approved=False must NOT jump to videos_review even with clips
    for early_stage in ("stills_review", "prompts_review", "inputs"):
        stage, vpa = service._preserve_stage_after_still_mutation(
            early_stage, False, _sample_manifest(with_video_attempt=True)
        )
        assert stage == "stills_review"
        assert vpa is False


def test_co_director_system_prompt_grounds_real_controls():
    assert "REAL STUDIO CONTROLS" in assistant._CO_DIRECTOR_SYSTEM
    assert "Your Song (Inputs)" in assistant._CO_DIRECTOR_SYSTEM
    assert "Characters & Places" in assistant._CO_DIRECTOR_SYSTEM
    for nonexistent in (
        "Section Boundaries",
        "Directing Style",
        "toggle Singing vs Performance",
        "pick a lead singer",
        "adjust timing/FX/cutaways",
        "Song & Lyrics tab",
        "Stems, Polish & Lyric Sync tab",
    ):
        assert nonexistent not in assistant._CO_DIRECTOR_SYSTEM
    assert "Never tell the user to click a button" in assistant._CO_DIRECTOR_SYSTEM

    # Default build returns exact OSS prompt; host extension injects sanitized extra controls.
    assert assistant.build_co_director_system_prompt(()) == assistant._CO_DIRECTOR_SYSTEM
    extended = assistant.build_co_director_system_prompt(
        (
            "   ",
            "-",
            "-   ",
            "Lyrics & Section Boundaries:\n\x00\u202e adjust Section Boundaries (start/end times).",
            "- Lyrics & Section Boundaries: adjust Section Boundaries (start/end times).",
        )
    )
    assert "- Lyrics & Section Boundaries: adjust Section Boundaries (start/end times)." in extended
    assert extended.count("Lyrics & Section Boundaries:") == 1
    assert "- -" not in extended
    assert "\x00" not in extended and "\u202e" not in extended
    assert extended.index("- Lyrics & Section Boundaries:") < extended.index(
        "Never tell the user to click a button"
    )

    # Bare string (e.g., forgotten comma in a 1-tuple) must NEVER explode into 1-char bullets.
    from_bare_str = assistant.build_co_director_system_prompt("Custom Timing Panel: edit offsets.")
    assert "- Custom Timing Panel: edit offsets." in from_bare_str
    assert "\n- C\n- u\n" not in from_bare_str

    # bytes, bytearray, memoryview, dict/Mapping, and infinite non-string iterables fail safely
    # without crashing, hanging, or leaking mapping keys as fake controls.
    import itertools

    for bad_controls in (
        b"Section Boundaries",
        bytearray(b"Section Boundaries"),
        memoryview(b"Section Boundaries"),
        {"Section Boundaries": "Adjust start/end times"},
        itertools.repeat(None),
    ):
        assert assistant.build_co_director_system_prompt(bad_controls) == (  # type: ignore[arg-type]
            assistant._CO_DIRECTOR_SYSTEM
        )

    # Blank/bullet-only junk must not starve valid controls; accepted cap (32) and char cap (400)
    # apply after stripping leading bullets; duplicates of built-in OSS controls are ignored.
    padded_controls = (
        ["   ", "-", "•  "] * 15
        + [f"Extra Control {i}: {'x' * 500}" for i in range(40)]
        + [assistant._OSS_STUDIO_CONTROLS[0]]
    )
    capped_prompt = assistant.build_co_director_system_prompt(padded_controls)
    assert "- Extra Control 0:" in capped_prompt
    assert "- Extra Control 31:" in capped_prompt
    assert "- Extra Control 32:" not in capped_prompt
    for line in capped_prompt.splitlines():
        if line.startswith("- Extra Control 0:"):
            assert len(line) <= 2 + assistant._MAX_EXTRA_CONTROL_CHARS
    assert capped_prompt.count("Your Song (Inputs):") == 1

    # Misconfigured None or one-shot generator extension values work reliably across repeated turns.
    from songfilm_api.extensions import SongFilmExtensions, get_extensions, set_extensions

    prev_ext = get_extensions()
    try:
        ext_none = SongFilmExtensions()
        ext_none.co_director_extra_controls = None  # type: ignore[assignment]
        set_extensions(ext_none)
        assert assistant.build_co_director_system_prompt() == assistant._CO_DIRECTOR_SYSTEM

        set_extensions(
            SongFilmExtensions(
                co_director_extra_controls=(  # type: ignore[arg-type]
                    c for c in ("Section Boundaries: adjust per-section start/end bounds.",)
                )
            )
        )
        # Turn 1 and Turn 2 both keep the host-registered control (generator materialized once).
        turn1 = assistant.build_co_director_system_prompt()
        turn2 = assistant.build_co_director_system_prompt()
        assert "- Section Boundaries: adjust per-section start/end bounds." in turn1
        assert turn2 == turn1
    finally:
        set_extensions(prev_ext)


def test_chat_with_co_director_forwards_extension_extra_controls_to_llm(client, monkeypatch):
    from dataclasses import replace

    from songfilm_api.extensions import get_extensions, set_extensions

    create = client.post("/api/projects", json={"title": "CoDirector Hook E2E", "demo_mode": False})
    assert create.status_code == 201
    pid = create.json()["id"]

    captured: dict[str, str] = {}

    class _FakeLLM:
        def complete_json(self, system: str, content, schema, **_kwargs):
            del content
            captured["system"] = system
            return schema(on_topic=True, reply="Use Section Boundaries to adjust timing.")

    prev_ext = get_extensions()
    monkeypatch.setattr(assistant, "build_llm", lambda _cfg: _FakeLLM())
    try:
        set_extensions(
            replace(
                prev_ext,
                co_director_extra_controls=(
                    "Lyrics & Section Boundaries: adjust per-section start/end bounds.",
                ),
            )
        )
        res = client.post(
            f"/api/projects/{pid}/assistant/chat",
            json={"message": "How do I adjust chorus lyric timing for my song?"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        reply_text = (body.get("message") or {}).get("content") or body.get("reply") or ""
        assert "Section Boundaries" in reply_text
        assert (
            "- Lyrics & Section Boundaries: adjust per-section start/end bounds."
            in captured["system"]
        )
    finally:
        set_extensions(prev_ext)


def test_inputs_persist_vocals_and_section_markers_api(client):
    create = client.post("/api/projects", json={"title": "Sync Test", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]

    # B1: vocals & max_lipsync_share persist through PATCH /inputs
    patch_res = client.patch(
        f"/api/projects/{pid}/inputs",
        json={
            "lyrics": "[Intro]\nHello\n[Chorus]\nSing loud\n",
            "vocals": "multi",
            "max_lipsync_share": 0.7,
        },
    )
    assert patch_res.status_code == 200
    body = patch_res.json()
    assert body["pipeline_settings"]["vocals"] == "multi"
    assert body["max_lipsync_share"] == 0.7

    # Reload via GET keeps vocals == "multi"
    refreshed = client.get(f"/api/projects/{pid}").json()
    assert refreshed["pipeline_settings"]["vocals"] == "multi"
    assert refreshed["max_lipsync_share"] == 0.7

    # Clearing max_lipsync_share to null ("unlimited") via PATCH, PUT, and multipart FormData
    clear_patch = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"max_lipsync_share": None},
    )
    assert clear_patch.status_code == 200
    assert clear_patch.json()["max_lipsync_share"] is None

    # Set back to 0.6, then clear via PUT /inputs/text
    set_again = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "[Intro]\nHello\n",
            "music_style": "indie",
            "director_guidance": "",
            "max_lipsync_share": 0.6,
        },
    )
    assert set_again.status_code == 200
    assert set_again.json()["max_lipsync_share"] == 0.6

    # Omitting max_lipsync_share keeps 0.6 intact
    omit_patch = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"music_style": "indie rock"},
    )
    assert omit_patch.status_code == 200
    assert omit_patch.json()["max_lipsync_share"] == 0.6

    clear_put = client.put(
        f"/api/projects/{pid}/inputs/text",
        json={
            "lyrics": "[Intro]\nHello\n",
            "music_style": "indie rock",
            "director_guidance": "",
            "max_lipsync_share": None,
        },
    )
    assert clear_put.status_code == 200
    assert clear_put.json()["max_lipsync_share"] is None

    # Set via FormData, then clear via FormData clear_max_lipsync_share=true
    form_set = client.post(
        f"/api/projects/{pid}/inputs",
        data={"lyrics_text": "[Intro]\nHello\n", "max_lipsync_share": "0.55"},
    )
    assert form_set.status_code == 200
    assert form_set.json()["max_lipsync_share"] == 0.55

    form_clear = client.post(
        f"/api/projects/{pid}/inputs",
        data={"lyrics_text": "[Intro]\nHello\n", "clear_max_lipsync_share": "true"},
    )
    assert form_clear.status_code == 200
    assert form_clear.json()["max_lipsync_share"] is None

    # Reject booleans for max_lipsync_share at API boundary
    bad_bool = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"max_lipsync_share": True},
    )
    assert bad_bool.status_code == 422

    # B12: PATCH /section-markers persists and returns section_markers
    sm_res = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={
            "section_markers": [
                {"label": "Intro", "start": 0.0, "end": 10.0},
                {"label": "Chorus", "start": 10.0, "end": 28.5},
            ]
        },
    )
    assert sm_res.status_code == 200
    markers = sm_res.json()["section_markers"]
    assert len(markers) == 2
    assert markers[0]["label"] == "Intro"
    assert markers[1]["end"] == 28.5


def test_prepare_project_from_audio_never_leaks_credentials_or_demo_overrides(client, monkeypatch):
    from mvdirector.audio.prepare import PrepareResult

    # Configure studio-level media credentials that _apply_studio_runtime_credentials injects.
    settings_res = client.patch(
        "/api/settings",
        json={
            "allowed_comfy_hosts": ["192.168.1.88"],
            "comfy_url": "http://192.168.1.88:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "super-secret-media-token",
            "comfy_org_api_key": "super-secret-org-key",
            "llm_provider": "openai_compatible",
            "llm_model": "mock-llm",
            "llm_base_url": "http://127.0.0.1:1234/v1",
            "openai_compatible_api_key": "super-secret-llm-key",
        },
    )
    assert settings_res.status_code == 200, settings_res.text

    # 1. Live Mode: clearing inputs.lyrics makes prepare persist lyrics path after exiting scope.
    live_proj = client.post(
        "/api/projects",
        json={"title": "Live Prepare Creds Guard", "demo_mode": False},
    )
    assert live_proj.status_code == 201, live_proj.text
    live_pid = live_proj.json()["id"]
    assert client.post(f"/api/projects/{live_pid}/inputs/sample").status_code == 200

    live_root = service._project_root(live_pid)
    proj_obj = service.open_project(live_pid)
    proj_obj.config.inputs.lyrics = None
    service._write_project_config(live_root, proj_obj.config)
    (live_root / "inputs" / "lyrics.txt").unlink(missing_ok=True)

    def _fake_live_prepare(prep_proj, **_kwargs):
        lyrics_path = prep_proj.root / "inputs" / "lyrics.txt"
        style_path = prep_proj.root / "inputs" / "style.md"
        lyrics_path.write_text("[Verse 1]\nGenerated lyric line\n", encoding="utf-8")
        style_path.write_text("Moody indie synthwave\n", encoding="utf-8")
        return PrepareResult(
            mix_path=prep_proj.root / "inputs" / "mix.wav",
            vocals_path=prep_proj.root / "inputs" / "vocals.wav",
            drums_path=None,
            lyrics_path=lyrics_path,
            style_path=style_path,
            word_timestamps_path=None,
            tempo_bpm=118.0,
            duration=12.0,
            vocal_windows=2,
            transcribed_words=4,
            inferred_with_llm=False,
        )

    monkeypatch.setattr(service.mvd_api, "prepare", _fake_live_prepare)
    monkeypatch.setattr(service, "analyze_audio_with_llm", lambda **_kw: None)

    out_live = service.prepare_project_from_audio(live_pid, overwrite=True, separate_drums=False)
    assert out_live.tempo_bpm == 118.0

    live_yaml = (live_root / "project.yaml").read_text(encoding="utf-8")
    assert "inputs/lyrics.txt" in live_yaml
    assert "super-secret-media-token" not in live_yaml
    assert "super-secret-org-key" not in live_yaml
    assert "super-secret-llm-key" not in live_yaml
    assert "Authorization" not in live_yaml
    reloaded_live = service.open_project(live_pid)
    assert reloaded_live.config.comfy.headers == {}
    assert reloaded_live.config.comfy.api_key_comfy_org is None

    # 2. Demo Mode: Demo overrides (llm.enabled=False, vision_enabled=False, audio_listen='never')
    # must NOT overwrite user-configured project.yaml settings.
    demo_proj = client.post(
        "/api/projects",
        json={"title": "Demo Prepare Override Guard", "demo_mode": True},
    )
    assert demo_proj.status_code == 201, demo_proj.text
    demo_pid = demo_proj.json()["id"]
    assert client.post(f"/api/projects/{demo_pid}/inputs/sample").status_code == 200

    demo_root = service._project_root(demo_pid)
    demo_obj = service.open_project(demo_pid)
    demo_obj.config.inputs.lyrics = None
    demo_obj.config.llm.enabled = True
    demo_obj.config.qc.vision_enabled = True
    demo_obj.config.planning.audio_listen = "always"
    service._write_project_config(demo_root, demo_obj.config)
    (demo_root / "inputs" / "lyrics.txt").unlink(missing_ok=True)

    service.prepare_project_from_audio(demo_pid, overwrite=True, separate_drums=False)
    reloaded_demo = service.open_project(demo_pid)
    assert reloaded_demo.config.inputs.lyrics == "inputs/lyrics.txt"
    assert reloaded_demo.config.llm.enabled is True
    assert reloaded_demo.config.qc.vision_enabled is True
    assert reloaded_demo.config.planning.audio_listen == "always"


def test_remote_delete_objects_called_on_mix_replace_and_section_marker_clear(
    client, monkeypatch, tmp_path
):
    import numpy as np
    import soundfile as sf

    create = client.post("/api/projects", json={"title": "Remote Invalidate", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    root = service._project_root(pid)
    assert (root / "analysis.json").is_file()

    deleted_batches: list[list[str]] = []
    saved_analyses: list[object] = []
    orig_open = service.open_project

    def _spy_open(project_id: str, *, read_only: bool = False):
        proj = orig_open(project_id, read_only=read_only)
        orig_storage = proj.storage

        class _SpyStorage:
            def pull(self) -> None:
                orig_storage.pull()

            def push(self) -> None:
                orig_storage.push()

            def delete_objects(self, rel_paths: list[str]) -> None:
                deleted_batches.append(list(rel_paths))

        orig_save_analysis = proj.state.save_analysis

        def _spy_save_analysis(analysis_obj):
            saved_analyses.append(analysis_obj)
            orig_save_analysis(analysis_obj)

        proj.storage = _SpyStorage()  # type: ignore[assignment]
        proj.state.save_analysis = _spy_save_analysis  # type: ignore[method-assign]
        return proj

    monkeypatch.setattr(service, "open_project", _spy_open)

    # 1. Applying a matching section marker updates analysis via state.save_analysis and deletes
    # the cached fingerprint; adding an unmatched marker reports it without redundant writes.
    first_section = next(
        (ln.section for ln in service.open_project(pid).load_analysis().lyric_lines if ln.section),
        "Verse 1",
    )
    sm_add = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": first_section, "start": 0.0, "end": 4.0}]},
    )
    assert sm_add.status_code == 200
    assert sm_add.json()["unmatched_section_markers"] == []
    assert len(saved_analyses) == 1
    assert any(service._ANALYSIS_FINGERPRINT_FILE in batch for batch in deleted_batches)

    sm_unmatched = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={
            "section_markers": [
                {"label": first_section, "start": 0.0, "end": 4.0},
                {"label": "Nonexistent Section", "start": 5.0, "end": 8.0},
            ]
        },
    )
    assert sm_unmatched.status_code == 200
    assert sm_unmatched.json()["unmatched_section_markers"] == ["Nonexistent Section"]
    assert len(saved_analyses) == 1

    # 2. Clearing section markers invalidates analysis.json + fingerprint locally and remotely
    deleted_batches.clear()
    sm_clear = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": []},
    )
    assert sm_clear.status_code == 200
    assert not (root / "analysis.json").exists()
    assert ["analysis.json", service._ANALYSIS_FINGERPRINT_FILE] in deleted_batches

    # 3. Mix replacement via upload_project_inputs calls remote delete_objects
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert (root / "analysis.json").is_file()
    deleted_batches.clear()
    wav_path = tmp_path / "new_mix.wav"
    sr = 22050
    t = np.linspace(0.0, 2.0, sr * 2, endpoint=False, dtype=np.float32)
    sf.write(wav_path, 0.2 * np.sin(2 * np.pi * 220.0 * t), sr)
    with wav_path.open("rb") as fh:
        up = client.post(
            f"/api/projects/{pid}/inputs",
            files={"mix": ("new_mix.wav", fh, "audio/wav")},
        )
    assert up.status_code == 200, up.text
    assert not (root / "analysis.json").exists()
    assert ["analysis.json", service._ANALYSIS_FINGERPRINT_FILE] in deleted_batches

    # 4. import_local_mix_into_project also calls remote delete_objects
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert (root / "analysis.json").is_file()
    deleted_batches.clear()
    service.import_local_mix_into_project(pid, wav_path)
    assert not (root / "analysis.json").exists()
    assert ["analysis.json", service._ANALYSIS_FINGERPRINT_FILE] in deleted_batches


def test_update_section_markers_returns_400_when_mvdirector_lacks_support(client, monkeypatch):
    from mvdirector import config as mvd_config

    create = client.post("/api/projects", json={"title": "Legacy MVD", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]

    monkeypatch.setattr(mvd_config, "SectionMarkerOverride", None)
    resp = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": "Intro", "start": 0.0, "end": 5.0}]},
    )
    assert resp.status_code == 400


def test_regenerate_shots_batch_pushes_partial_stills_on_mid_batch_exception(client, monkeypatch):
    import pytest

    create = client.post("/api/projects", json={"title": "Batch Push Test", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    for path, body in (
        ("inputs/sample", None),
        ("plan", {}),
        ("prompts/approve", None),
        ("stills/generate", {}),
        ("stills/approve-all", None),
    ):
        res = client.post(f"/api/projects/{pid}/{path}", json=body)
        assert res.status_code == 200, (path, res.text)

    manifest = service.open_project(pid).load_manifest()
    target_ids = [s.id for s in manifest.shots[:2]]
    assert len(target_ids) >= 2

    push_calls: list[str] = []
    orig_open = service.open_project

    def _spy_open(project_id: str, *, read_only: bool = False):
        proj = orig_open(project_id, read_only=read_only)
        orig_push = proj.storage.push

        def _counting_push() -> None:
            push_calls.append(project_id)
            orig_push()

        proj.storage.push = _counting_push  # type: ignore[method-assign]
        return proj

    def _fail_mid_batch(scoped_proj, kinds, **_kwargs):
        del kinds
        # Record a partial attempt on shot 0, then fail before shot 1 finishes.
        with scoped_proj.edit_manifest() as editable:
            s0 = editable.shot(target_ids[0])
            next_num = max((a.number for a in s0.still.attempts), default=0) + 1
            s0.still.attempts.append(
                Attempt(
                    number=next_num,
                    path=f"assets/stills/{target_ids[0]}_a{next_num:02d}.png",
                    seed=42,
                    strategy="initial",
                    prompt=s0.still_prompt,
                )
            )
        push_calls.clear()
        raise RuntimeError("simulated mid-batch GPU failure")

    monkeypatch.setattr(service, "open_project", _spy_open)
    monkeypatch.setattr(service.mvd_api, "generate", _fail_mid_batch)

    with pytest.raises(RuntimeError, match="simulated mid-batch GPU failure"):
        service.regenerate_project_shots_batch(
            pid,
            target="still",
            shot_ids=target_ids,
        )

    assert len(push_calls) >= 1
    meta = service.get_project_row(pid)
    assert meta["still_approvals"][target_ids[0]] == "pending"
    assert meta["still_approvals"][target_ids[1]] == "rejected"


def test_update_section_markers_invokes_policy_hook(client, monkeypatch):
    from fastapi import HTTPException

    create = client.post("/api/projects", json={"title": "Policy Marker Test", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]

    recorded: list[tuple[str, dict[str, object]]] = []
    deny = False
    hook = service.get_extensions().execution_hook

    def _spy_check_policy(action: str, payload, ctx) -> None:
        del ctx
        recorded.append((action, dict(payload)))
        if deny and action == "upload_inputs" and payload.get("kind") == "section_markers":
            raise HTTPException(status_code=403, detail="policy denied")

    monkeypatch.setattr(hook, "check_policy", _spy_check_policy)

    ok = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": "Intro", "start": 0.0, "end": 5.0}]},
    )
    assert ok.status_code == 200
    assert ("upload_inputs", {"project_id": pid, "kind": "section_markers"}) in recorded

    deny = True
    blocked = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 5.0, "end": 12.0}]},
    )
    assert blocked.status_code == 403
    reloaded = service.open_project(pid)
    assert len(reloaded.config.music.section_markers) == 1
    assert reloaded.config.music.section_markers[0].label == "Intro"


def test_update_section_markers_updates_remote_state_store_without_local_analysis(
    client, monkeypatch, tmp_path
):
    from mvdirector.errors import ConfigError

    create = client.post("/api/projects", json={"title": "Remote State Test", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    root = service._project_root(pid)
    analysis_path = root / "analysis.json"
    initial_analysis = service.open_project(pid).load_analysis()
    assert initial_analysis.lyric_lines

    # Remove local analysis.json so only the remote/DB-backed StateStore holds it.
    analysis_path.unlink()
    assert not analysis_path.exists()

    stored_box: dict[str, object] = {"analysis": initial_analysis}
    saved_analyses: list[object] = []
    deleted_batches: list[list[str]] = []
    orig_open = service.open_project

    class _RemoteStateStore:
        """Non-LocalStateStore stub simulating a DB-backed StateStore."""

        def __init__(self, inner) -> None:
            self._inner = inner

        def load_analysis(self):
            current = stored_box["analysis"]
            if current is None:
                raise ConfigError("No analysis stored yet.")
            return current

        def save_analysis(self, analysis_obj) -> None:
            stored_box["analysis"] = analysis_obj
            saved_analyses.append(analysis_obj)

        def load_manifest(self):
            return self._inner.load_manifest()

        def save_manifest(self, manifest) -> None:
            self._inner.save_manifest(manifest)

        def has_manifest(self) -> bool:
            return self._inner.has_manifest()

    def _remote_open(project_id: str, *, read_only: bool = False):
        proj = orig_open(project_id, read_only=read_only)
        orig_storage = proj.storage

        class _SpyStorage:
            def pull(self) -> None:
                orig_storage.pull()

            def push(self) -> None:
                orig_storage.push()

            def delete_objects(self, rel_paths: list[str]) -> None:
                deleted_batches.append(list(rel_paths))

        proj.state = _RemoteStateStore(proj.state)  # type: ignore[assignment]
        proj.storage = _SpyStorage()  # type: ignore[assignment]
        return proj

    monkeypatch.setattr(service, "open_project", _remote_open)

    # 1. With analysis only in remote StateStore (absent on disk), overrides still apply & persist.
    section_label = initial_analysis.lyric_lines[0].section or "Verse 1"
    resp = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": section_label, "start": 2.0, "end": 8.0}]},
    )
    assert resp.status_code == 200, resp.text
    assert len(saved_analyses) == 1
    saved_lines = [line for line in saved_analyses[0].lyric_lines if line.section == section_label]
    assert saved_lines
    assert all(2.0 <= line.start <= 8.0 for line in saved_lines)
    assert analysis_path.is_file()
    assert any(service._ANALYSIS_FINGERPRINT_FILE in batch for batch in deleted_batches)

    # 2. When no analysis exists yet (MVDError from load_analysis), request succeeds cleanly.
    stored_box["analysis"] = None
    saved_analyses.clear()
    analysis_path.unlink(missing_ok=True)
    resp_empty = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": section_label, "start": 1.0, "end": 6.0}]},
    )
    assert resp_empty.status_code == 200, resp_empty.text
    assert saved_analyses == []
    assert not analysis_path.exists()

    # 3. Symlink guard under remote StateStore: remote state still updates cleanly (consistent
    # with GET /projects/{pid}), while the local analysis.json symlink target is NEVER overwritten.
    outside_target = tmp_path / "outside_analysis.json"
    outside_target.write_text('{"sentinel": true}', encoding="utf-8")
    stored_box["analysis"] = initial_analysis
    saved_analyses.clear()
    analysis_path.symlink_to(outside_target)
    try:
        resp_sym = client.patch(
            f"/api/projects/{pid}/section-markers",
            json={"section_markers": [{"label": section_label, "start": 3.0, "end": 9.0}]},
        )
        assert resp_sym.status_code == 200, resp_sym.text
        assert len(saved_analyses) == 1
        updated_lines = [
            line for line in saved_analyses[0].lyric_lines if line.section == section_label
        ]
        assert updated_lines and all(3.0 <= line.start <= 9.0 for line in updated_lines)
        assert outside_target.read_text(encoding="utf-8") == '{"sentinel": true}'
    finally:
        analysis_path.unlink(missing_ok=True)


def test_clear_stem_pack_sample_inputs_and_prepare_audio_invalidate_analysis(
    client, monkeypatch, tmp_path
):
    import numpy as np
    import soundfile as sf

    create = client.post(
        "/api/projects", json={"title": "Invalidate All Mix Paths", "demo_mode": True}
    )
    assert create.status_code == 201
    pid = create.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    root = service._project_root(pid)
    assert (root / "analysis.json").is_file()

    deleted_batches: list[list[str]] = []
    orig_open = service.open_project

    def _spy_open(project_id: str, *, read_only: bool = False):
        proj = orig_open(project_id, read_only=read_only)
        orig_storage = proj.storage

        class _SpyStorage:
            def pull(self) -> None:
                orig_storage.pull()

            def push(self) -> None:
                orig_storage.push()

            def delete_objects(self, rel_paths: list[str]) -> None:
                deleted_batches.append(list(rel_paths))

        proj.storage = _SpyStorage()  # type: ignore[assignment]
        return proj

    monkeypatch.setattr(service, "open_project", _spy_open)

    # 1. clear_stem_pack invalidates analysis when .mix_from_stems removes inputs/mix.wav.
    (root / "inputs" / ".mix_from_stems").write_text("1\n", encoding="utf-8")
    deleted_batches.clear()
    res_clear = client.delete(f"/api/projects/{pid}/inputs/stems")
    assert res_clear.status_code == 200, res_clear.text
    assert not (root / "analysis.json").exists()
    assert not (root / service._ANALYSIS_FINGERPRINT_FILE).exists()
    assert ["analysis.json", service._ANALYSIS_FINGERPRINT_FILE] in deleted_batches

    # 2. populate_demo_sample_inputs invalidates stale analysis artifacts.
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert (root / "analysis.json").is_file()
    deleted_batches.clear()
    res_sample = client.post(f"/api/projects/{pid}/inputs/sample")
    assert res_sample.status_code == 200, res_sample.text
    assert not (root / "analysis.json").exists()
    assert not (root / service._ANALYSIS_FINGERPRINT_FILE).exists()
    assert ["analysis.json", service._ANALYSIS_FINGERPRINT_FILE] in deleted_batches

    # 3. prepare_project_audio invalidates stale analysis artifacts.
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert (root / "analysis.json").is_file()
    wav_path = tmp_path / "prepare_mix.wav"
    sr = 22050
    t = np.linspace(0.0, 2.0, sr * 2, endpoint=False, dtype=np.float32)
    sf.write(wav_path, 0.2 * np.sin(2 * np.pi * 330.0 * t), sr)
    deleted_batches.clear()
    with wav_path.open("rb") as fh:
        res_prep = client.post(
            f"/api/projects/{pid}/prepare",
            files={"file": ("prepare_mix.wav", fh, "audio/wav")},
            data={"overwrite": "true"},
        )
    assert res_prep.status_code == 200, res_prep.text
    assert not (root / "analysis.json").exists()
    assert not (root / service._ANALYSIS_FINGERPRINT_FILE).exists()
    assert ["analysis.json", service._ANALYSIS_FINGERPRINT_FILE] in deleted_batches


def test_generate_project_stills_zero_mutation_preserves_later_stages(client, monkeypatch):
    from types import SimpleNamespace

    import pytest

    create = client.post("/api/projects", json={"title": "Zero Mutation Guard", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    for path, body in (
        ("inputs/sample", None),
        ("plan", {}),
        ("prompts/approve", None),
        ("stills/generate", {}),
        ("stills/approve-all", None),
    ):
        res = client.post(f"/api/projects/{pid}/{path}", json=body)
        assert res.status_code == 200, (path, res.text)

    def _fail_without_mutation(scoped_proj, kinds, **_kwargs):
        del scoped_proj, kinds
        raise RuntimeError("simulated zero-mutation GPU failure")

    monkeypatch.setattr(service.mvd_api, "generate", _fail_without_mutation)

    # 1. Zero-mutation failure in assembled must NOT demote to videos_review.
    service._save_project_meta(pid, stage="assembled", video_prompts_approved=True)
    with pytest.raises(RuntimeError, match="zero-mutation"):
        service.generate_project_stills(pid)
    meta = service.get_project_row(pid)
    assert meta["stage"] == "assembled"
    assert meta["video_prompts_approved"] is True

    # 2. Zero-mutation failure in video_prompts_review (no videos) must NOT demote to stills_review.
    service._save_project_meta(pid, stage="video_prompts_review", video_prompts_approved=False)
    with pytest.raises(RuntimeError, match="zero-mutation"):
        service.generate_project_stills(pid)
    meta = service.get_project_row(pid)
    assert meta["stage"] == "video_prompts_review"
    assert meta["video_prompts_approved"] is False

    # 3. Zero-mutation success (no-op) in assembled preserves assembled; in prompts_review advances.
    def _noop_generate(scoped_proj, kinds, **_kwargs):
        del kinds
        return SimpleNamespace(manifest=scoped_proj.load_manifest())

    monkeypatch.setattr(service.mvd_api, "generate", _noop_generate)
    service._save_project_meta(pid, stage="assembled", video_prompts_approved=True)
    service.generate_project_stills(pid)
    meta = service.get_project_row(pid)
    assert meta["stage"] == "assembled"
    assert meta["video_prompts_approved"] is True

    service._save_project_meta(pid, stage="prompts_review", video_prompts_approved=False)
    service.generate_project_stills(pid)
    meta = service.get_project_row(pid)
    assert meta["stage"] == "stills_review"
    assert meta["video_prompts_approved"] is False

    # 4. Real mutation on failure DOES step assembled back to videos_review.
    manifest = service.open_project(pid).load_manifest()
    first_id = manifest.shots[0].id

    def _mutate_then_fail(scoped_proj, kinds, **_kwargs):
        del kinds
        with scoped_proj.edit_manifest() as editable:
            shot = editable.shot(first_id)
            next_num = max((a.number for a in shot.still.attempts), default=0) + 1
            shot.still.attempts.append(
                Attempt(
                    number=next_num,
                    path=f"assets/stills/{first_id}_a{next_num:02d}.png",
                    seed=7,
                    strategy="initial",
                    prompt=shot.still_prompt,
                )
            )
        raise RuntimeError("simulated mid-run failure after mutation")

    monkeypatch.setattr(service.mvd_api, "generate", _mutate_then_fail)
    service._save_project_meta(pid, stage="assembled", video_prompts_approved=True)
    with pytest.raises(RuntimeError, match="after mutation"):
        service.generate_project_stills(pid)
    meta = service.get_project_row(pid)
    assert meta["stage"] == "videos_review"
    assert meta["video_prompts_approved"] is True


def test_still_mutation_fallbacks_use_fresh_meta_and_reset_video_prompts_approved(
    client, monkeypatch
):
    from types import SimpleNamespace

    import pytest

    create = client.post("/api/projects", json={"title": "Fresh Meta Fallback", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    for path, body in (
        ("inputs/sample", None),
        ("plan", {}),
        ("prompts/approve", None),
        ("stills/generate", {}),
    ):
        res = client.post(f"/api/projects/{pid}/{path}", json=body)
        assert res.status_code == 200, (path, res.text)

    manifest = service.open_project(pid).load_manifest()
    shot_id = manifest.shots[0].id

    # 1. review_project_still exception block uses fresh_meta["stage"] and resets vpa=False.
    service._save_project_meta(pid, stage="stills_review", video_prompts_approved=True)

    def _concurrent_stage_change_then_fail(scoped_proj, kinds, **_kwargs):
        del scoped_proj, kinds
        service._save_project_meta(pid, stage="prompts_review", video_prompts_approved=True)
        raise RuntimeError("simulated redo failure")

    monkeypatch.setattr(service.mvd_api, "generate", _concurrent_stage_change_then_fail)
    with pytest.raises(RuntimeError, match="simulated redo failure"):
        service.review_project_still(pid, shot_id, decision="reject", regenerate_now=True)
    meta = service.get_project_row(pid)
    assert meta["stage"] == "prompts_review"
    assert meta["video_prompts_approved"] is False

    # 2. regenerate_project_shots_batch exception AND success blocks use fresh_meta["stage"].
    service._save_project_meta(pid, stage="stills_review", video_prompts_approved=True)
    with pytest.raises(RuntimeError, match="simulated redo failure"):
        service.regenerate_project_shots_batch(pid, target="still", shot_ids=[shot_id])
    meta = service.get_project_row(pid)
    assert meta["stage"] == "prompts_review"
    assert meta["video_prompts_approved"] is False

    def _concurrent_stage_change_then_succeed(scoped_proj, kinds, **_kwargs):
        del kinds
        service._save_project_meta(pid, stage="prompts_review", video_prompts_approved=True)
        return SimpleNamespace(manifest=scoped_proj.load_manifest())

    monkeypatch.setattr(service.mvd_api, "generate", _concurrent_stage_change_then_succeed)
    service._save_project_meta(pid, stage="stills_review", video_prompts_approved=True)
    service.regenerate_project_shots_batch(pid, target="still", shot_ids=[shot_id])
    meta = service.get_project_row(pid)
    assert meta["stage"] == "prompts_review"
    assert meta["video_prompts_approved"] is False

    # 3. repair_project_still resets video_prompts_approved=False on partial failure and success
    # when stage is outside ("video_prompts_review", "videos_review", "assembled").
    repair_shot_id = manifest.shots[1].id if len(manifest.shots) > 1 else shot_id

    def _append_still_attempt(scoped_proj, target_shot_id: str) -> None:
        with scoped_proj.edit_manifest() as editable:
            shot = editable.shot(target_shot_id)
            next_num = max((a.number for a in shot.still.attempts), default=0) + 1
            rel_path = f"assets/stills/{target_shot_id}_a{next_num:02d}.png"
            img_path = scoped_proj.path(rel_path)
            img_path.parent.mkdir(parents=True, exist_ok=True)
            img_path.write_bytes(b"fake-png")
            shot.still.attempts.append(
                Attempt(
                    number=next_num,
                    path=rel_path,
                    seed=99,
                    strategy=RetryStrategy.INITIAL,
                    prompt=shot.still_prompt,
                )
            )
            shot.still.selected_attempt = next_num
            shot.still.status = AssetStatus.PASSED

    def _repair_partial_fail(scoped_proj, target_shot_id, **_kwargs):
        _append_still_attempt(scoped_proj, target_shot_id)
        raise RuntimeError("simulated partial repair failure")

    monkeypatch.setattr(service.mvd_api, "repair_still", _repair_partial_fail)
    service._save_project_meta(pid, stage="stills_review", video_prompts_approved=True)
    with pytest.raises(RuntimeError, match="partial repair failure"):
        service.repair_project_still(pid, repair_shot_id, instruction="adjust framing")
    meta = service.get_project_row(pid)
    assert meta["stage"] == "stills_review"
    assert meta["video_prompts_approved"] is False

    def _repair_succeed(scoped_proj, target_shot_id, **_kwargs):
        _append_still_attempt(scoped_proj, target_shot_id)
        return SimpleNamespace(manifest=scoped_proj.load_manifest(), budget_message=None)

    monkeypatch.setattr(service.mvd_api, "repair_still", _repair_succeed)
    service._save_project_meta(pid, stage="stills_review", video_prompts_approved=True)
    service.repair_project_still(pid, repair_shot_id, instruction="adjust framing")
    meta = service.get_project_row(pid)
    assert meta["stage"] == "stills_review"
    assert meta["video_prompts_approved"] is False

    # And a zero-mutation repair (not repaired) leaves video_prompts_approved untouched.
    def _repair_noop(scoped_proj, target_shot_id, **_kwargs):
        del target_shot_id
        return SimpleNamespace(manifest=scoped_proj.load_manifest(), budget_message=None)

    monkeypatch.setattr(service.mvd_api, "repair_still", _repair_noop)
    service._save_project_meta(pid, stage="stills_review", video_prompts_approved=True)
    service.repair_project_still(pid, repair_shot_id, instruction="adjust framing")
    meta = service.get_project_row(pid)
    assert meta["stage"] == "stills_review"
    assert meta["video_prompts_approved"] is True


def test_section_markers_clear_stale_alignment_warnings_and_report_unmatched(client):
    from mvdirector.models import AlignmentWarning, Analysis, LyricLine, TimeSpan

    create = client.post("/api/projects", json={"title": "Marker Audit Test", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]

    # Seed analysis.json with aligned lines (including an intra-section pause) + a stale warning.
    project = service.open_project(pid)
    seeded_analysis = Analysis(
        duration=60.0,
        tempo_bpm=120.0,
        beats=[0.5 * i for i in range(120)],
        bars=[2.0 * i for i in range(30)],
        bar_intensity=[0.5] * 30,
        vocal_windows=[TimeSpan(start=10.0, end=25.0)],
        lyric_lines=[
            LyricLine(
                text="Short line",
                section="Chorus",
                start=10.0,
                end=12.0,
                timing_source="aligned",
            ),
            LyricLine(
                text="Longer second line with more words",
                section="Chorus",
                start=14.0,
                end=20.0,
                timing_source="aligned",
            ),
        ],
        alignment_warnings=[
            AlignmentWarning(
                kind="unvoiced_lyric",
                start=10.0,
                end=12.0,
                detail="Pre-edit timing drift warning",
            )
        ],
    )
    project.state.save_analysis(seeded_analysis)

    # 1. Matched marker shifts affinely (preserving 2.0s pause), marks timing_source="manual",
    # clears stale alignment_warnings, and returns unmatched_section_markers=[].
    res = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 10.5, "end": 20.5}]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["unmatched_section_markers"] == []
    assert body["analysis"]["alignment_warnings"] == []
    lines = body["analysis"]["lyric_lines"]
    assert lines[0]["start"] == 10.5 and lines[0]["end"] == 12.5
    assert lines[1]["start"] == 14.5 and lines[1]["end"] == 20.5
    assert all(ln["timing_source"] == "manual" for ln in lines)

    # 2. Unmatched marker label (e.g. "Bridge" missing from lyrics) is reported explicitly.
    res_unmatched = client.patch(
        f"/api/projects/{pid}/section-markers",
        json={
            "section_markers": [
                {"label": "Chorus", "start": 10.5, "end": 20.5},
                {"label": "Bridge", "start": 30.0, "end": 42.0},
            ]
        },
    )
    assert res_unmatched.status_code == 200, res_unmatched.text
    assert res_unmatched.json()["unmatched_section_markers"] == ["Bridge"]

    # 3. Project with plain lyrics (no [Section] headers) reports every marker as unmatched.
    plain_create = client.post("/api/projects", json={"title": "Plain Lyrics", "demo_mode": True})
    plain_pid = plain_create.json()["id"]
    client.patch(
        f"/api/projects/{plain_pid}/inputs",
        json={"lyrics": "Line without any section header\nSecond plain line\n"},
    )
    plain_res = client.patch(
        f"/api/projects/{plain_pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 5.0, "end": 15.0}]},
    )
    assert plain_res.status_code == 200, plain_res.text
    assert plain_res.json()["unmatched_section_markers"] == ["Chorus"]

    # 4. Editing lyrics_text on an already-analyzed project immediately updates
    # unmatched_section_markers without waiting for a full re-analyze.
    plain_proj = service.open_project(plain_pid)
    plain_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Line without any section header",
                    section=None,
                    start=5.0,
                    end=15.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    added_hdr = client.patch(
        f"/api/projects/{plain_pid}/inputs",
        json={"lyrics": "[Chorus]\nLine with section header now\n"},
    )
    assert added_hdr.status_code == 200
    assert added_hdr.json()["unmatched_section_markers"] == []

    stripped_hdr = client.patch(
        f"/api/projects/{plain_pid}/inputs",
        json={"lyrics": "Header removed again\n"},
    )
    assert stripped_hdr.status_code == 200
    assert stripped_hdr.json()["unmatched_section_markers"] == ["Chorus"]

    # Tag-only/instrumental lyrics validly parse to [] and must not fall back to stale analysis.
    plain_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Old line",
                    section="Chorus",
                    start=5.0,
                    end=15.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    tag_only = client.patch(
        f"/api/projects/{plain_pid}/inputs",
        json={"lyrics": "[Instrumental]\n"},
    )
    assert tag_only.status_code == 200
    assert tag_only.json()["unmatched_section_markers"] == ["Chorus"]

    # 5. Saving section markers after editing lyric headers invalidates stale analysis.json
    # instead of silently keeping stale section labels alongside unmatched_section_markers=[].
    edit_create = client.post(
        "/api/projects", json={"title": "Stale Analysis Markers", "demo_mode": True}
    )
    assert edit_create.status_code == 201
    edit_pid = edit_create.json()["id"]
    client.patch(
        f"/api/projects/{edit_pid}/inputs",
        json={"lyrics": "[Verse 1]\nOriginal verse line\n"},
    )
    edit_proj = service.open_project(edit_pid)
    edit_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Original verse line",
                    section="Verse 1",
                    start=2.0,
                    end=8.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    # User renames [Verse 1] -> [Chorus] without re-analyzing: PATCH /inputs invalidates
    # analysis.json immediately (no split-brain ProjectDetail), and Chorus marker stays clean.
    rename_inputs_res = client.patch(
        f"/api/projects/{edit_pid}/inputs",
        json={"lyrics": "[Chorus]\nRenamed chorus line\n"},
    )
    assert rename_inputs_res.status_code == 200, rename_inputs_res.text
    assert rename_inputs_res.json()["analysis"] is None
    assert not (edit_proj.root / "analysis.json").exists()
    stale_res = client.patch(
        f"/api/projects/{edit_pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 10.0, "end": 22.0}]},
    )
    assert stale_res.status_code == 200, stale_res.text
    stale_body = stale_res.json()
    assert stale_body["unmatched_section_markers"] == []
    assert stale_body["analysis"] is None
    assert not (edit_proj.root / "analysis.json").exists()

    # 6. Replacing lyrics with tag-only [Instrumental] after analysis also invalidates stale
    # analysis.json instead of patching old Chorus timings.
    edit_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Renamed chorus line",
                    section="Chorus",
                    start=10.0,
                    end=22.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    client.patch(f"/api/projects/{edit_pid}/inputs", json={"lyrics": "[Instrumental]\n"})
    cleared_res = client.patch(
        f"/api/projects/{edit_pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 12.0, "end": 24.0}]},
    )
    assert cleared_res.status_code == 200, cleared_res.text
    assert cleared_res.json()["analysis"] is None
    assert cleared_res.json()["unmatched_section_markers"] == ["Chorus"]
    assert not (edit_proj.root / "analysis.json").exists()

    # 7. Text-only lyric edits (same [Chorus] header & line count, different words) also
    # invalidate stale analysis.json instead of stamping stale words as manual.
    client.patch(
        f"/api/projects/{edit_pid}/inputs",
        json={"lyrics": "[Chorus]\nShort\nVery long second line with many words\n"},
    )
    edit_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Short",
                    section="Chorus",
                    start=10.0,
                    end=12.0,
                    timing_source="aligned",
                ),
                LyricLine(
                    text="Very long second line with many words",
                    section="Chorus",
                    start=12.0,
                    end=22.0,
                    timing_source="aligned",
                ),
            ],
        )
    )
    client.patch(
        f"/api/projects/{edit_pid}/inputs",
        json={"lyrics": "[Chorus]\nRewritten long first line with new lyrics\nDone\n"},
    )
    text_edit_res = client.patch(
        f"/api/projects/{edit_pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 11.0, "end": 23.0}]},
    )
    assert text_edit_res.status_code == 200, text_edit_res.text
    assert text_edit_res.json()["analysis"] is None
    assert text_edit_res.json()["unmatched_section_markers"] == []
    assert not (edit_proj.root / "analysis.json").exists()

    # 8. Explicitly clearing lyrics to "" via PATCH /inputs invalidates stale analysis.json
    # immediately so deleted lyrics are never resurrected as manual section timings.
    edit_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Rewritten long first line with new lyrics",
                    section="Chorus",
                    start=11.0,
                    end=23.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    clear_inputs_res = client.patch(f"/api/projects/{edit_pid}/inputs", json={"lyrics": ""})
    assert clear_inputs_res.status_code == 200, clear_inputs_res.text
    assert clear_inputs_res.json()["analysis"] is None
    assert not (edit_proj.root / "analysis.json").exists()
    after_clear_markers = client.patch(
        f"/api/projects/{edit_pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 12.0, "end": 24.0}]},
    )
    assert after_clear_markers.status_code == 200, after_clear_markers.text
    assert after_clear_markers.json()["analysis"] is None
    assert after_clear_markers.json()["unmatched_section_markers"] == ["Chorus"]

    # 9. Instrumental/visual/mix projects with untouched 0-byte inputs/lyrics.txt and cached
    # analysis.json (lyric_lines=[]) MUST preserve analysis.json on unrelated PUT /inputs/text
    # edits (e.g., director_guidance) sending lyrics="".
    inst_create = client.post(
        "/api/projects",
        json={"title": "Instrumental Visual Project", "demo_mode": True, "video_style": "visual"},
    )
    assert inst_create.status_code == 201
    inst_pid = inst_create.json()["id"]
    inst_proj = service.open_project(inst_pid)
    inst_proj.state.save_analysis(
        Analysis(
            duration=90.0,
            tempo_bpm=128.0,
            beats=[0.5, 1.0],
            bars=[0.0, 2.0],
            bar_intensity=[0.5],
            vocal_windows=[],
            lyric_lines=[],
        )
    )
    guidance_res = client.put(
        f"/api/projects/{inst_pid}/inputs/text",
        json={"lyrics": "", "director_guidance": "Moody ocean twilight palette"},
    )
    assert guidance_res.status_code == 200, guidance_res.text
    assert guidance_res.json()["analysis"] is not None
    assert guidance_res.json()["analysis"]["tempo_bpm"] == 128.0
    assert (inst_proj.root / "analysis.json").is_file()

    # 10. Pre-existing cleared lyrics ("\n") stays idempotent on unrelated PUT /inputs/text edits
    # (preserving cached instrumental analysis & fingerprint), while still invalidating stale
    # sung analysis.json on both PATCH /inputs {"lyrics": ""} and direct PATCH /section-markers.
    edit_proj.write_text("inputs/lyrics.txt", "\n")
    edit_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[],
        )
    )
    idempotent_res = client.put(
        f"/api/projects/{edit_pid}/inputs/text",
        json={"lyrics": "", "director_guidance": "Warm sunset film look"},
    )
    assert idempotent_res.status_code == 200, idempotent_res.text
    assert idempotent_res.json()["analysis"] is not None
    assert (edit_proj.root / "inputs" / "lyrics.txt").read_text("utf-8") == "\n"

    for trigger in ("patch_inputs", "patch_section_markers"):
        edit_proj.write_text("inputs/lyrics.txt", "\n")
        edit_proj.state.save_analysis(
            Analysis(
                duration=60.0,
                tempo_bpm=120.0,
                beats=[],
                bars=[],
                bar_intensity=[],
                vocal_windows=[],
                lyric_lines=[
                    LyricLine(
                        text="Ghost line",
                        section="Chorus",
                        start=5.0,
                        end=15.0,
                        timing_source="aligned",
                    )
                ],
            )
        )
        if trigger == "patch_inputs":
            res_stale_nl = client.patch(f"/api/projects/{edit_pid}/inputs", json={"lyrics": ""})
            assert res_stale_nl.status_code == 200, res_stale_nl.text
            assert res_stale_nl.json()["analysis"] is None
        else:
            res_stale_nl = client.patch(
                f"/api/projects/{edit_pid}/section-markers",
                json={"section_markers": [{"label": "Chorus", "start": 10.0, "end": 20.0}]},
            )
            assert res_stale_nl.status_code == 200, res_stale_nl.text
            assert res_stale_nl.json()["analysis"] is None
            assert res_stale_nl.json()["unmatched_section_markers"] == ["Chorus"]

    # 11. In-root symlink on inputs/lyrics.txt (e.g., -> ../project.yaml) is rejected before
    # Path.resolve() across both update_project_section_markers and build_project_detail, AND
    # a symlinked analysis.json is never followed by _invalidate_analysis_if_lyrics_stale.
    sym_create = client.post(
        "/api/projects", json={"title": "Symlink Lyrics Guard", "demo_mode": True}
    )
    assert sym_create.status_code == 201
    sym_pid = sym_create.json()["id"]
    sym_proj = service.open_project(sym_pid)
    sym_lyrics = sym_proj.root / "inputs" / "lyrics.txt"
    sym_lyrics.unlink(missing_ok=True)
    sym_lyrics.symlink_to(sym_proj.root / "project.yaml")
    assert service._resolve_project_file_no_symlink(sym_proj, "inputs/lyrics.txt") is None
    from mvdirector.models import TrackProfile

    sym_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            track_profile=TrackProfile(languages=["en"]),
            lyric_lines=[
                LyricLine(
                    text="Real line",
                    section="Chorus",
                    start=5.0,
                    end=15.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    sym_res = client.patch(
        f"/api/projects/{sym_pid}/section-markers",
        json={"section_markers": [{"label": "Chorus", "start": 8.0, "end": 18.0}]},
    )
    assert sym_res.status_code == 200, sym_res.text
    sym_body = sym_res.json()
    assert sym_body["analysis"] is not None
    assert sym_body["analysis"]["lyric_lines"][0]["start"] == 8.0
    assert sym_body["inputs"]["lyrics_text"] == ""
    assert sym_body["unmatched_section_markers"] == []

    # Symlinked inputs/lyrics.txt must also be rejected on write paths (PUT /inputs/text,
    # PATCH /inputs, and POST /brief) so project.yaml can never be overwritten.
    original_yaml = (sym_proj.root / "project.yaml").read_text(encoding="utf-8")
    put_sym = client.put(
        f"/api/projects/{sym_pid}/inputs/text",
        json={"lyrics": "", "director_guidance": "Warm twilight"},
    )
    assert put_sym.status_code == 400, put_sym.text
    patch_sym = client.patch(
        f"/api/projects/{sym_pid}/inputs",
        json={"lyrics": "OVERWRITE=1\n"},
    )
    assert patch_sym.status_code == 400, patch_sym.text
    brief_sym = client.post(
        f"/api/projects/{sym_pid}/brief",
        json={"idea": "Twilight rooftop", "duration": 60.0, "exclusions": ["fog"]},
    )
    assert brief_sym.status_code == 400, brief_sym.text
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == original_yaml
    # Prepare (JSON + multipart) and demo sample inputs also reject symlinked lyrics up front
    # without overwriting project.yaml or mutating existing audio/analysis.
    import io
    import wave

    wav_buf = io.BytesIO()
    with wave.open(wav_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 8000)
    tiny_wav = wav_buf.getvalue()
    sample_sym = client.post(f"/api/projects/{sym_pid}/inputs/sample")
    assert sample_sym.status_code == 400, sample_sym.text
    prep_json_sym = client.post(f"/api/projects/{sym_pid}/prepare", json={})
    assert prep_json_sym.status_code == 400, prep_json_sym.text
    prep_mp_sym = client.post(
        f"/api/projects/{sym_pid}/prepare",
        files={"file": ("song.wav", tiny_wav, "audio/wav")},
    )
    assert prep_mp_sym.status_code == 400, prep_mp_sym.text
    inputs_mp_sym = client.post(
        f"/api/projects/{sym_pid}/inputs",
        data={"lyrics_text": "[Chorus]\nBad\n"},
        files={"mix": ("mix.wav", tiny_wav, "audio/wav")},
    )
    assert inputs_mp_sym.status_code == 400, inputs_mp_sym.text
    assert not (sym_proj.root / "inputs" / "mix.wav").exists()
    assert (sym_proj.root / "analysis.json").is_file()
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == original_yaml

    # Directory paths ('.' or 'inputs') in inputs.lyrics fail closed (None / HTTP 400, never 500).
    assert service._resolve_project_file_no_symlink(sym_proj, ".") is None
    assert service._resolve_project_file_no_symlink(sym_proj, "inputs") is None

    # POST /inputs/sample must also reject symlinked/directory inputs/style.md and
    # inputs/word_timestamps.json with HTTP 400 BEFORE mutating mix.wav or project.yaml.
    import pytest

    from songfilm_api import demo as demo_mod

    sym_lyrics.unlink()
    sym_lyrics.write_text("[Chorus]\nReal line\n", encoding="utf-8")
    style_path = sym_proj.root / "inputs" / "style.md"
    style_path.unlink(missing_ok=True)
    style_path.symlink_to(sym_proj.root / "project.yaml")
    res_style_sym = client.post(f"/api/projects/{sym_pid}/inputs/sample")
    assert res_style_sym.status_code == 400, res_style_sym.text
    assert not (sym_proj.root / "inputs" / "mix.wav").exists()
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == original_yaml
    style_path.unlink()

    wt_path = sym_proj.root / "inputs" / "word_timestamps.json"
    wt_path.unlink(missing_ok=True)
    wt_path.symlink_to(sym_proj.root / "project.yaml")
    res_wt_sym = client.post(f"/api/projects/{sym_pid}/inputs/sample")
    assert res_wt_sym.status_code == 400, res_wt_sym.text
    assert not (sym_proj.root / "inputs" / "mix.wav").exists()
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == original_yaml
    # Also verify _clear_stale_word_timestamps never overwrites/deletes symlinked project.yaml
    # on lyrics edits in either demo_mode=True or demo_mode=False.
    sym_proj.config.inputs.word_timestamps = "inputs/word_timestamps.json"
    service._write_project_config(sym_proj.root, sym_proj.config)
    yaml_with_wt = (sym_proj.root / "project.yaml").read_text(encoding="utf-8")
    assert service._clear_stale_word_timestamps(sym_proj, demo_mode=True) is False
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == yaml_with_wt
    assert service._clear_stale_word_timestamps(sym_proj, demo_mode=False) is True
    assert (sym_proj.root / "project.yaml").is_file()
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == yaml_with_wt
    wt_path.unlink()

    # Symlinked inputs/style.md -> ../project.yaml must never leak style_text over GET or
    # overwrite project.yaml on PUT /inputs/text or POST /brief.
    style_path.symlink_to(sym_proj.root / "project.yaml")
    get_style_sym = client.get(f"/api/projects/{sym_pid}")
    assert get_style_sym.status_code == 200, get_style_sym.text
    assert get_style_sym.json()["inputs"]["style_text"] == ""
    put_style_sym = client.put(
        f"/api/projects/{sym_pid}/inputs/text",
        json={"lyrics": "", "director_guidance": "Warm twilight"},
    )
    assert put_style_sym.status_code == 400, put_style_sym.text
    brief_style_sym = client.post(
        f"/api/projects/{sym_pid}/brief",
        json={"idea": "Twilight rooftop", "duration": 60.0},
    )
    assert brief_style_sym.status_code == 400, brief_style_sym.text
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == yaml_with_wt
    style_path.unlink()

    # Regular-file ancestor component (e.g. 'inputs' is a regular file) fails closed as None.
    reg_anc_root = sym_proj.root.parent / "reg_ancestor_proj"
    reg_anc_root.mkdir(exist_ok=True)
    (reg_anc_root / "inputs").write_text("not a dir", encoding="utf-8")
    from mvdirector.config import ProjectConfig
    from mvdirector.project import Project

    reg_anc_proj = Project(reg_anc_root, ProjectConfig())
    assert service._resolve_project_file_no_symlink(reg_anc_proj, "inputs/lyrics.txt") is None
    (reg_anc_root / "inputs").unlink()
    reg_anc_root.rmdir()

    # Direct synthesize_demo_inputs rejects symlinked inputs/ directory before writing anything.
    ext_dir = sym_proj.root.parent / "outside_demo_dir"
    ext_dir.mkdir(exist_ok=True)
    fake_root = sym_proj.root.parent / "fake_demo_root"
    fake_root.mkdir(exist_ok=True)
    (fake_root / "inputs").symlink_to(ext_dir)
    with pytest.raises(ValueError, match="unsafe inputs directory"):
        demo_mod.synthesize_demo_inputs(fake_root, "Demo", "", "")
    assert list(ext_dir.iterdir()) == []
    (fake_root / "inputs").unlink()
    fake_root.rmdir()
    ext_dir.rmdir()

    # Unstripped whitespace paths (e.g. 'inputs/style.md ') must fail closed so validation and
    # Project.path() can never target different files; symlinked .vocals_from_mix is also rejected.
    assert service._resolve_project_file_no_symlink(sym_proj, "inputs/style.md ") is None
    vm_path = sym_proj.root / "inputs" / ".vocals_from_mix"
    vm_path.unlink(missing_ok=True)
    vm_path.symlink_to(sym_proj.root / "project.yaml")
    res_vm_sym = client.post(
        f"/api/projects/{sym_pid}/inputs",
        files={"mix": ("mix.wav", tiny_wav, "audio/wav")},
    )
    assert res_vm_sym.status_code == 400, res_vm_sym.text
    assert (sym_proj.root / "project.yaml").read_text(encoding="utf-8") == yaml_with_wt
    vm_path.unlink()

    # Symlinked analysis.json outside root must never be read or returned over HTTP,
    # nor loaded by _reusable_analysis (with a valid fingerprint marker!) or Co-Director
    # assistant._build_content_blocks (with track_profile populated in external_analysis.json!).
    from songfilm_api import assistant as oss_assistant

    service._record_analysis_fingerprint(sym_proj)
    assert service._reusable_analysis(sym_proj) is True
    blocks_before = oss_assistant._build_content_blocks(
        sym_proj, None, None, [], "hello", inspect_media=False
    )
    assert any("TRACK PROFILE:" in str(b) for b in blocks_before)
    ext_analysis = sym_proj.root.parent / "external_analysis.json"
    ext_analysis.write_text((sym_proj.root / "analysis.json").read_text("utf-8"), encoding="utf-8")
    (sym_proj.root / "analysis.json").unlink()
    (sym_proj.root / "analysis.json").symlink_to(ext_analysis)
    assert service._invalidate_analysis_if_lyrics_stale(sym_proj, "[Chorus]\nEdited\n") is False
    assert service._load_analysis_safe(sym_proj) is None
    assert service._reusable_analysis(sym_proj) is False
    blocks = oss_assistant._build_content_blocks(
        sym_proj, None, None, [], "hello", inspect_media=False
    )
    assert blocks and not any("TRACK PROFILE:" in str(b) for b in blocks)
    get_sym = client.get(f"/api/projects/{sym_pid}")
    assert get_sym.status_code == 200, get_sym.text
    assert get_sym.json()["analysis"] is None
    patch_ext = client.patch(
        f"/api/projects/{sym_pid}/inputs",
        json={"lyrics": "[Chorus]\nEdited\n"},
    )
    assert patch_ext.status_code == 200, patch_ext.text
    assert patch_ext.json()["analysis"] is None
    assert (sym_proj.root / "analysis.json").is_symlink()
    ext_analysis.unlink(missing_ok=True)

    # Aborted prepare_project_from_audio with untouched 0-byte lyrics must keep valid analysis.json.
    prep_create = client.post(
        "/api/projects", json={"title": "Aborted Prepare Keeps Analysis", "demo_mode": True}
    )
    assert prep_create.status_code == 201
    prep_pid = prep_create.json()["id"]
    prep_proj = service.open_project(prep_pid)
    (prep_proj.root / "inputs" / "lyrics.txt").write_text("", encoding="utf-8")
    prep_proj.state.save_analysis(
        Analysis(
            duration=60.0,
            tempo_bpm=120.0,
            beats=[],
            bars=[],
            bar_intensity=[],
            vocal_windows=[],
            lyric_lines=[
                LyricLine(
                    text="Existing sung line",
                    section="Chorus",
                    start=5.0,
                    end=15.0,
                    timing_source="aligned",
                )
            ],
        )
    )
    assert (
        service._invalidate_analysis_if_lyrics_stale(prep_proj, "", skip_if_untouched_empty=True)
        is False
    )
    assert (prep_proj.root / "analysis.json").is_file()


def test_clearing_unset_section_markers_keeps_analysis(client):
    create = client.post("/api/projects", json={"title": "Idle Marker Save", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    root = service._project_root(pid)
    assert (root / "analysis.json").is_file()

    # No markers were ever set: an empty save must not delete analysis.json (which would force a
    # full re-analysis on every idle save).
    resp = client.patch(f"/api/projects/{pid}/section-markers", json={"section_markers": []})
    assert resp.status_code == 200
    assert resp.json()["section_markers"] == []
    assert (root / "analysis.json").is_file()

    # Removing markers that *were* set still invalidates so automatic timing is recomputed.
    section = next(
        ln.section for ln in service.open_project(pid).load_analysis().lyric_lines if ln.section
    )
    assert (
        client.patch(
            f"/api/projects/{pid}/section-markers",
            json={"section_markers": [{"label": section, "start": 0.0, "end": 4.0}]},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/projects/{pid}/section-markers", json={"section_markers": []}
        ).status_code
        == 200
    )
    assert not (root / "analysis.json").exists()


def test_r9_prepare_inferred_markers_tracklist_import_and_stem_pack_symlink_guards(
    client, tmp_path
):
    import io
    import wave

    import pytest
    from fastapi import HTTPException

    def _wav_bytes(freq_hz: float = 440.0) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(b"\x00\x00" * 1600)
        return buf.getvalue()

    wav_data = _wav_bytes()
    wav_file = tmp_path / "local_mix.wav"
    wav_file.write_bytes(wav_data)

    create = client.post("/api/projects", json={"title": "R9 Symlink Guards", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    root = service._project_root(pid)
    inputs_dir = root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    assert (
        client.post(
            f"/api/projects/{pid}/inputs",
            files={"mix": ("mix.wav", wav_data, "audio/wav")},
        ).status_code
        == 200
    )
    yaml_snapshot = (root / "project.yaml").read_text(encoding="utf-8")

    # 1. POST /prepare rejects symlinked/directory .lyrics.txt.inferred.json,
    # .style.md.inferred.json, and symlinked inputs/stems before touching disk.
    for marker_name in (".lyrics.txt.inferred.json", ".style.md.inferred.json"):
        marker_path = inputs_dir / marker_name
        marker_path.unlink(missing_ok=True)
        marker_path.symlink_to(root / "project.yaml")
        res = client.post(f"/api/projects/{pid}/prepare", json={"overwrite": True})
        assert res.status_code == 400, (marker_name, res.text)
        assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_snapshot
        marker_path.unlink()

    dir_marker = inputs_dir / ".lyrics.txt.inferred.json"
    dir_marker.mkdir()
    res_dir_marker = client.post(f"/api/projects/{pid}/prepare", json={"overwrite": True})
    assert res_dir_marker.status_code == 400, res_dir_marker.text
    dir_marker.rmdir()

    outside_stems = tmp_path / "outside_stems"
    outside_stems.mkdir()
    stems_link = inputs_dir / "stems"
    stems_link.symlink_to(outside_stems)
    assert client.post(f"/api/projects/{pid}/prepare", json={"overwrite": True}).status_code == 400
    stems_link.unlink()

    # 2. _save_tracklist_input / PATCH /inputs / upload_tracklist guard dirs & symlinks.
    tl_txt = inputs_dir / "tracklist.txt"
    tl_txt.mkdir()
    res_tl_dir = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"tracklist_text": "00:00 Track A\n02:00 Track B"},
    )
    assert res_tl_dir.status_code == 400, res_tl_dir.text
    res_tl_clear_dir = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"tracklist_text": ""},
    )
    assert res_tl_clear_dir.status_code == 200, res_tl_clear_dir.text
    assert tl_txt.is_dir()
    tl_txt.rmdir()

    tl_txt.symlink_to(root / "project.yaml")
    res_tl_sym = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"tracklist_text": "00:00 Track A\n02:00 Track B"},
    )
    assert res_tl_sym.status_code == 400, res_tl_sym.text
    assert tl_txt.is_symlink()
    assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_snapshot
    res_tl_clear_sym = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"tracklist_text": ""},
    )
    assert res_tl_clear_sym.status_code == 200, res_tl_clear_sym.text
    assert tl_txt.is_symlink()
    res_tl_json_upload = client.post(
        f"/api/projects/{pid}/inputs/tracklist",
        files={
            "file": (
                "tracklist.json",
                b'{"tracks":[{"title":"Track A","start":0.0,"end":60.0}]}',
                "application/json",
            )
        },
    )
    assert res_tl_json_upload.status_code == 200, res_tl_json_upload.text
    assert tl_txt.is_symlink()
    assert "mode: mix" in (root / "project.yaml").read_text(encoding="utf-8")
    tl_txt.unlink()
    (inputs_dir / "tracklist.json").unlink(missing_ok=True)

    # 3. import_local_mix_into_project validates inputs.style upfront with zero partial mutation.
    mix_backup = (inputs_dir / "mix.wav").read_bytes()
    analysis_sentinel = '{"sentinel": "keep"}'
    (root / "analysis.json").write_text(analysis_sentinel, encoding="utf-8")
    style_link = inputs_dir / "style.md"
    style_link.unlink(missing_ok=True)
    style_link.symlink_to(root / "project.yaml")
    yaml_before_import = (root / "project.yaml").read_text(encoding="utf-8")
    with pytest.raises(HTTPException) as exc_info:
        service.import_local_mix_into_project(
            pid,
            wav_file,
            music_style="Progressive House",
            tracklist_entries=[{"title": "Intro", "start": 0.0, "end": 30.0}],
        )
    assert exc_info.value.status_code == 400
    assert (root / "analysis.json").read_text(encoding="utf-8") == analysis_sentinel
    assert (inputs_dir / "mix.wav").read_bytes() == mix_backup
    assert not (inputs_dir / "tracklist.json").exists()
    assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_before_import
    style_link.unlink()
    (root / "analysis.json").unlink(missing_ok=True)

    # 4. upload_stem_pack and clear_stem_pack reject symlinks/dirs without mutating targets.
    vocals_path = inputs_dir / "vocals.wav"
    vocals_path.unlink(missing_ok=True)
    vocals_path.symlink_to(root / "project.yaml")
    res_stem_voc = client.post(
        f"/api/projects/{pid}/inputs/stems",
        files=[("files", ("vocals.wav", wav_data, "audio/wav"))],
    )
    assert res_stem_voc.status_code == 400, res_stem_voc.text
    assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_before_import

    # clear_stem_pack with symlinked vocals.wav and real .vocals_from_stems must not delete
    # project.yaml.
    (inputs_dir / ".vocals_from_stems").write_text("1\n", encoding="utf-8")
    res_clear_sym = client.delete(f"/api/projects/{pid}/inputs/stems")
    assert res_clear_sym.status_code == 200, res_clear_sym.text
    assert (root / "project.yaml").is_file()
    assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_before_import
    vocals_path.unlink()

    outside_marker = tmp_path / "outside_marker.txt"
    outside_marker.write_text("untouched", encoding="utf-8")
    marker_link = inputs_dir / ".vocals_from_stems"
    marker_link.unlink(missing_ok=True)
    marker_link.symlink_to(outside_marker)
    res_stem_marker = client.post(
        f"/api/projects/{pid}/inputs/stems",
        files=[("files", ("vocals.wav", wav_data, "audio/wav"))],
    )
    assert res_stem_marker.status_code == 400, res_stem_marker.text
    assert outside_marker.read_text(encoding="utf-8") == "untouched"
    marker_link.unlink()

    stems_link.symlink_to(outside_stems)
    assert (
        client.post(
            f"/api/projects/{pid}/inputs/stems",
            files=[("files", ("vocals.wav", wav_data, "audio/wav"))],
        ).status_code
        == 400
    )
    assert client.delete(f"/api/projects/{pid}/inputs/stems").status_code == 400
    assert list(outside_stems.iterdir()) == []
    stems_link.unlink()

    # Directory collision inside inputs/stems/ returns 400 without clearing existing stems.
    stems_dir = inputs_dir / "stems"
    stems_dir.mkdir(exist_ok=True)
    existing_stem = stems_dir / "bass.wav"
    existing_stem.write_bytes(wav_data)
    colliding_dir = stems_dir / "vocals.wav"
    colliding_dir.mkdir()
    res_stem_dir = client.post(
        f"/api/projects/{pid}/inputs/stems",
        files=[("files", ("vocals.wav", wav_data, "audio/wav"))],
    )
    assert res_stem_dir.status_code == 400, res_stem_dir.text
    assert existing_stem.is_file()
    colliding_dir.rmdir()


def test_r10_sample_stems_detail_polish_whitespace_transcribe_and_style_ref_guards(
    client, tmp_path, monkeypatch
):
    import io
    import wave
    from pathlib import Path

    from mvdirector.models import VideoStyle

    from songfilm_api import audio_polish

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 1600)
    wav_data = buf.getvalue()

    create = client.post("/api/projects", json={"title": "R10 Guards", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    root = service._project_root(pid)
    inputs_dir = root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    # 1. populate_demo_sample_inputs rejects symlinked inputs/stems before writing/wiping
    # in-root directories, and tolerates directory markers (.mix_from_stems/) without HTTP 500.
    wf_dir = root / "workflows"
    wf_dir.mkdir(exist_ok=True)
    wf_sentinel = wf_dir / "keep.json"
    wf_sentinel.write_text('{"keep": true}', encoding="utf-8")
    stems_link = inputs_dir / "stems"
    stems_link.symlink_to(wf_dir)
    res_sample_sym = client.post(f"/api/projects/{pid}/inputs/sample")
    assert res_sample_sym.status_code == 400, res_sample_sym.text
    assert wf_sentinel.is_file() and wf_sentinel.read_text(encoding="utf-8") == '{"keep": true}'
    assert not (inputs_dir / "mix.wav").exists()
    stems_link.unlink()

    # 2. GET /api/projects/{pid} handles outside-root and in-root inputs/stems symlinks cleanly.
    outside_stems = tmp_path / "outside_stems_r10"
    outside_stems.mkdir()
    (outside_stems / "vocals.wav").write_bytes(wav_data)
    stems_link.symlink_to(outside_stems)
    get_out = client.get(f"/api/projects/{pid}")
    assert get_out.status_code == 200, get_out.text
    assert get_out.json()["inputs"]["stems"] == []
    stems_link.unlink()

    (inputs_dir / "mix.wav").write_bytes(wav_data)
    stems_link.symlink_to(inputs_dir)
    get_in = client.get(f"/api/projects/{pid}")
    assert get_in.status_code == 200, get_in.text
    assert get_in.json()["inputs"]["stems"] == []
    stems_link.unlink()

    # Directory .mix_from_stems and directory .mix_original.wav must never cause HTTP 500
    # or skip analysis.json invalidation during sample population or mix upload.
    (root / "analysis.json").write_text('{"stale": true}', encoding="utf-8")
    dir_mfs = inputs_dir / ".mix_from_stems"
    dir_mfs.mkdir()
    dir_orig = inputs_dir / ".mix_original.wav"
    dir_orig.mkdir()
    res_sample_dirs = client.post(f"/api/projects/{pid}/inputs/sample")
    assert res_sample_dirs.status_code == 200, res_sample_dirs.text
    assert not (root / "analysis.json").exists()
    assert dir_mfs.is_dir() and dir_orig.is_dir()
    dir_mfs.rmdir()

    (root / "analysis.json").write_text('{"stale": true}', encoding="utf-8")
    res_mix_dir_orig = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", wav_data, "audio/wav")},
    )
    assert res_mix_dir_orig.status_code == 200, res_mix_dir_orig.text
    assert not (root / "analysis.json").exists()
    dir_orig.rmdir()

    # 3. clear_polish_backup never fails on escaping inputs.mix symlink or deletes symlink targets.
    outside_mix = tmp_path / "outside_mix.wav"
    outside_mix.write_bytes(wav_data)
    (inputs_dir / "mix.wav").unlink(missing_ok=True)
    (inputs_dir / "mix.wav").symlink_to(outside_mix)
    (inputs_dir / ".mix_original.wav").symlink_to(root / "project.yaml")
    proj = service.open_project(pid)
    audio_polish.clear_polish_backup(proj)
    assert (root / "project.yaml").is_file()
    (inputs_dir / ".mix_original.wav").unlink()
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").write_bytes(wav_data)

    # 4. Pre-stripping config paths must NOT bypass unstripped-whitespace guards on lyrics/vocals.
    proj_ws = service.open_project(pid)
    orig_lyrics_cfg = proj_ws.config.inputs.lyrics
    orig_style_cfg = proj_ws.config.inputs.style
    proj_ws.config.inputs.lyrics = "inputs/lyrics.txt "
    proj_ws.config.inputs.style = "inputs/style.md "
    service._write_project_config(root, proj_ws.config)
    res_ws_patch = client.patch(
        f"/api/projects/{pid}/inputs",
        json={"lyrics": "[Chorus]\nTrailing space must fail\n"},
    )
    assert res_ws_patch.status_code == 400, res_ws_patch.text
    get_ws = client.get(f"/api/projects/{pid}")
    assert get_ws.status_code == 200
    assert get_ws.json()["inputs"]["lyrics_text"] == ""
    assert get_ws.json()["inputs"]["style_text"] == ""
    # Whitespace-only inputs.lyrics must fail upfront on POST /prepare before writing project.yaml.
    proj_ws.config.inputs.lyrics = "   "
    proj_ws.config.inputs.style = orig_style_cfg
    proj_ws.config.inputs.word_timestamps = None
    service._write_project_config(root, proj_ws.config)
    yaml_before_ws_prep = (root / "project.yaml").read_text(encoding="utf-8")
    res_ws_prep = client.post(f"/api/projects/{pid}/prepare", json={})
    assert res_ws_prep.status_code == 400, res_ws_prep.text
    assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_before_ws_prep
    proj_ws.config.inputs.lyrics = orig_lyrics_cfg
    service._write_project_config(root, proj_ws.config)

    # 5. _ensure_transcribed_lyrics_for_vocal_track never follows in-root vocals/mix symlinks
    # and never writes .auto_transcribe_attempted.json outside project.root via symlinked inputs/.
    live_proj = service.open_project(pid)
    (inputs_dir / "lyrics.txt").write_text("", encoding="utf-8")
    (inputs_dir / "vocals.wav").unlink(missing_ok=True)
    (inputs_dir / "vocals.wav").symlink_to(root / "project.yaml")
    (inputs_dir / "mix.wav").unlink(missing_ok=True)
    (inputs_dir / "mix.wav").symlink_to(root / "project.yaml")
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            live_proj,
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id=pid,
        )
        is False
    )
    (inputs_dir / "vocals.wav").unlink()
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").write_bytes(wav_data)

    # Also verify symlinked inputs/ and directory .auto_transcribe_attempted.json never write
    # outside root or raise IsADirectoryError when remote transcription returns empty words.
    from mvdirector.audio.lyrics import Transcript

    outside_marker_dir = tmp_path / "outside_transcribe_dir"
    outside_marker_dir.mkdir()
    tr_proj_create = client.post(
        "/api/projects", json={"title": "R10 Transcribe Marker", "demo_mode": False}
    )
    assert tr_proj_create.status_code == 201
    tr_pid = tr_proj_create.json()["id"]
    tr_proj = service.open_project(tr_pid)
    (tr_proj.root / "lyrics.txt").write_text("", encoding="utf-8")
    (tr_proj.root / "mix.wav").write_bytes(wav_data)
    tr_proj.config.inputs.lyrics = "lyrics.txt"
    tr_proj.config.inputs.mix = "mix.wav"
    tr_proj.config.inputs.vocals = None
    tr_inputs = tr_proj.root / "inputs"
    if tr_inputs.exists():
        import shutil as _shutil

        _shutil.rmtree(tr_inputs)
    tr_inputs.symlink_to(outside_marker_dir)
    hook = service.get_extensions().execution_hook
    monkeypatch.setattr(
        hook, "transcribe_audio", lambda **_kw: Transcript(words=[], segments=[]), raising=False
    )
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            tr_proj,
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id=tr_pid,
        )
        is False
    )
    assert list(outside_marker_dir.iterdir()) == []
    tr_inputs.unlink()
    tr_inputs.mkdir()
    (tr_inputs / service._AUTO_TRANSCRIBE_MARKER).mkdir()
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            tr_proj,
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id=tr_pid,
        )
        is False
    )
    assert (tr_inputs / service._AUTO_TRANSCRIBE_MARKER).is_dir()

    # 6. Style-reference endpoints reject symlinked inputs/style.md BEFORE mutating style refs.
    from PIL import Image

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(64, 128, 192)).save(img_buf, format="PNG")
    png_16x16 = img_buf.getvalue()
    up_ok = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[("files", ("ref.png", png_16x16, "image/png"))],
    )
    assert up_ok.status_code == 200, up_ok.text
    ref_files_before = [Path(p).name for p in service.style_refs.list_style_references(live_proj)]
    assert ref_files_before
    style_path = inputs_dir / "style.md"
    style_path.unlink(missing_ok=True)
    style_path.symlink_to(root / "project.yaml")
    del_blocked = client.delete(
        f"/api/projects/{pid}/inputs/style-references/{ref_files_before[0]}"
    )
    assert del_blocked.status_code == 400, del_blocked.text
    assert [
        Path(p).name for p in service.style_refs.list_style_references(live_proj)
    ] == ref_files_before
    style_path.unlink()

    # 7. _clear_stale_word_timestamps creates missing parent dir atomically instead of 500.
    live_proj.config.inputs.word_timestamps = "inputs/nested_wt/word_timestamps.json"
    assert service._clear_stale_word_timestamps(live_proj, demo_mode=True) is False
    assert (inputs_dir / "nested_wt" / "word_timestamps.json").read_text(encoding="utf-8") == "[]\n"

    # 8. _safe_unlink_file suppresses OSError even if is_file() raises PermissionError.
    def _raise_perm(_self) -> bool:
        raise PermissionError("EACCES")

    monkeypatch.setattr(Path, "is_file", _raise_perm)
    service._safe_unlink_file(inputs_dir / "nonexistent_perm.txt")


def test_r11_polish_style_refs_defaults_transcribe_fingerprints_and_nested_dirs(
    client, tmp_path, monkeypatch
):
    import io
    import shutil as _shutil
    import wave

    from mvdirector.audio.lyrics import Transcript, TranscriptSegment, Word
    from mvdirector.models import VideoStyle
    from PIL import Image

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 1600)
    wav_data = buf.getvalue()

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(32, 96, 160)).save(img_buf, format="PNG")
    png_16x16 = img_buf.getvalue()

    create = client.post("/api/projects", json={"title": "R11 Guards", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    root = service._project_root(pid)
    inputs_dir = root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    # 1. audio_polish: reject in-root symlinks on polish/revert, directory .polish_meta.json,
    # and return 404 (not 400) on GET /inputs/polish/original when mix.wav escapes root.
    (inputs_dir / "lyrics.txt").write_text("[Verse 1]\nKeep my lyrics\n", encoding="utf-8")
    (inputs_dir / ".mix_original.wav").write_bytes(wav_data)
    (inputs_dir / "mix.wav").symlink_to(inputs_dir / "lyrics.txt")
    rev_sym = client.post(f"/api/projects/{pid}/inputs/polish/revert")
    assert rev_sym.status_code == 400, rev_sym.text
    assert (inputs_dir / "lyrics.txt").read_text(encoding="utf-8") == "[Verse 1]\nKeep my lyrics\n"
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / ".mix_original.wav").unlink()

    (inputs_dir / "vocals.wav").write_bytes(wav_data)
    (inputs_dir / "mix.wav").symlink_to(inputs_dir / "vocals.wav")
    pol_sym = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert pol_sym.status_code == 400, pol_sym.text
    assert (inputs_dir / "vocals.wav").read_bytes() == wav_data
    (inputs_dir / "mix.wav").unlink()

    (inputs_dir / "mix.wav").write_bytes(wav_data)
    meta_dir = inputs_dir / ".polish_meta.json"
    meta_dir.mkdir()
    pol_dir = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert pol_dir.status_code == 400, pol_dir.text
    assert not (inputs_dir / ".mix_original.wav").exists()
    meta_dir.rmdir()

    outside_mix = tmp_path / "outside_mix_r11.wav"
    outside_mix.write_bytes(wav_data)
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").symlink_to(outside_mix)
    orig_get = client.get(f"/api/projects/{pid}/inputs/polish/original")
    assert orig_get.status_code == 404, orig_get.text
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").write_bytes(wav_data)

    # 2. style_refs: file/symlink/dir collisions must never cause 500s, in-root writes, or GET DoS.
    sr_path = inputs_dir / "style_references"
    sr_path.write_text("regular file", encoding="utf-8")
    res_sr_file = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", wav_data, "audio/wav")},
        data={"director_guidance": "Moody neon rain"},
    )
    assert res_sr_file.status_code == 200, res_sr_file.text
    sr_path.unlink()

    wf_dir = root / "workflows"
    wf_dir.mkdir(exist_ok=True)
    wf_before = sorted(p.name for p in wf_dir.iterdir())
    sr_path.symlink_to(wf_dir)
    res_sr_inroot = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[("files", ("ref.png", png_16x16, "image/png"))],
    )
    assert res_sr_inroot.status_code == 400, res_sr_inroot.text
    assert sorted(p.name for p in wf_dir.iterdir()) == wf_before
    sr_path.unlink()

    outside_sr = tmp_path / "outside_sr_r11"
    outside_sr.mkdir()
    sr_path.symlink_to(outside_sr)
    get_sr_out = client.get(f"/api/projects/{pid}")
    assert get_sr_out.status_code == 200, get_sr_out.text
    assert get_sr_out.json()["inputs"]["style_references"] == []
    sr_path.unlink()

    sr_path.mkdir()
    (sr_path / ".synthesis.json").mkdir()
    res_sr_meta_dir = client.post(
        f"/api/projects/{pid}/inputs/style-references",
        files=[("files", ("ref.png", png_16x16, "image/png"))],
    )
    assert res_sr_meta_dir.status_code == 400, res_sr_meta_dir.text
    assert [p.name for p in sr_path.iterdir()] == [".synthesis.json"]
    (sr_path / ".synthesis.json").rmdir()
    sr_path.rmdir()

    # 3. _apply_mode_input_defaults & analyze_audio_only reject dangling/dir word_timestamps
    # and in-root symlinked mix.wav without creating outside-root files or HTTP 500s.
    outside_wt = tmp_path / "outside_created_wt.json"
    wt_link = inputs_dir / "word_timestamps.json"
    wt_link.unlink(missing_ok=True)
    wt_link.symlink_to(outside_wt)
    res_an_wt = client.post(f"/api/projects/{pid}/analyze")
    assert res_an_wt.status_code == 400, res_an_wt.text
    assert not outside_wt.exists()
    wt_link.unlink()

    wt_link.mkdir()
    res_an_wt_dir = client.post(f"/api/projects/{pid}/analyze")
    assert res_an_wt_dir.status_code == 400, res_an_wt_dir.text
    wt_link.rmdir()

    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").symlink_to(inputs_dir / "lyrics.txt")
    res_an_mix_sym = client.post(f"/api/projects/{pid}/analyze")
    assert res_an_mix_sym.status_code == 409, res_an_mix_sym.text
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").write_bytes(wav_data)

    # 4. _ensure_transcribed_lyrics_for_vocal_track never pushes inputs/.auto_transcribe_attempted
    # through symlinked inputs/ on non-empty words, and rejects unsafe wt_rel BEFORE transcribing.
    outside_tr = tmp_path / "outside_tr_r11"
    outside_tr.mkdir()
    (outside_tr / service._AUTO_TRANSCRIBE_MARKER).write_text('{"secret": 1}', encoding="utf-8")
    tr_create = client.post("/api/projects", json={"title": "R11 Transcribe", "demo_mode": False})
    assert tr_create.status_code == 201
    tr_pid = tr_create.json()["id"]
    tr_proj = service.open_project(tr_pid)
    (tr_proj.root / "lyrics.txt").write_text("", encoding="utf-8")
    (tr_proj.root / "mix.wav").write_bytes(wav_data)
    tr_proj.config.inputs.lyrics = "lyrics.txt"
    tr_proj.config.inputs.mix = "mix.wav"
    tr_proj.config.inputs.vocals = None
    tr_proj.config.inputs.word_timestamps = "word_timestamps.json"
    tr_inputs = tr_proj.root / "inputs"
    if tr_inputs.exists():
        _shutil.rmtree(tr_inputs)
    tr_inputs.symlink_to(outside_tr)
    pushed: list[str] = []
    monkeypatch.setattr(tr_proj.storage, "push_file", pushed.append, raising=False)
    transcribe_calls: list[int] = []
    hook = service.get_extensions().execution_hook

    def _nonempty_transcribe(**_kw):
        transcribe_calls.append(1)
        return Transcript(
            words=[Word(word="hello", start=0.05, end=0.15)],
            segments=[TranscriptSegment(text="hello", start=0.05, end=0.15)],
        )

    monkeypatch.setattr(hook, "transcribe_audio", _nonempty_transcribe, raising=False)
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            tr_proj,
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id=tr_pid,
        )
        is True
    )
    assert f"inputs/{service._AUTO_TRANSCRIBE_MARKER}" not in pushed
    assert "lyrics.txt" in pushed

    # Unsafe wt_rel must abort BEFORE calling transcribe_audio or writing the attempt cache.
    tr_inputs.unlink()
    tr_inputs.mkdir()
    (tr_proj.root / "lyrics.txt").write_text("", encoding="utf-8")
    (tr_proj.root / "word_timestamps.json").unlink(missing_ok=True)
    (tr_proj.root / "word_timestamps.json").symlink_to(tr_proj.root / "project.yaml")
    transcribe_calls.clear()
    assert (
        service._ensure_transcribed_lyrics_for_vocal_track(
            tr_proj,
            demo_mode=False,
            effective_style=VideoStyle.LIPSYNC,
            project_id=tr_pid,
        )
        is False
    )
    assert transcribe_calls == []
    assert not (tr_inputs / service._AUTO_TRANSCRIBE_MARKER).exists()
    (tr_proj.root / "word_timestamps.json").unlink()

    # 5. _analysis_fingerprint & _plan_fingerprint never dereference in-root symlinks.
    fp_proj = service.open_project(pid)
    (inputs_dir / "lyrics.txt").unlink(missing_ok=True)
    (inputs_dir / "lyrics.txt").symlink_to(root / "project.yaml")
    (inputs_dir / "style.md").unlink(missing_ok=True)
    (inputs_dir / "style.md").symlink_to(root / "project.yaml")
    afp_before = service._analysis_fingerprint(fp_proj)
    pfp_before = service._plan_fingerprint(
        fp_proj, effective_style=VideoStyle.LIPSYNC, demo_mode=True
    )
    (root / "project.yaml").write_text(
        (root / "project.yaml").read_text(encoding="utf-8") + "# benign comment\n",
        encoding="utf-8",
    )
    afp_after = service._analysis_fingerprint(fp_proj)
    pfp_after = service._plan_fingerprint(
        fp_proj, effective_style=VideoStyle.LIPSYNC, demo_mode=True
    )
    assert afp_before == afp_after
    assert pfp_before == pfp_after
    (inputs_dir / "lyrics.txt").unlink()
    (inputs_dir / "style.md").unlink()

    # 6. Nested missing parent dirs in inputs.vocals are created atomically (no HTTP 500).
    nested_proj = service.open_project(pid)
    nested_proj.config.inputs.vocals = "inputs/nested_v/vocals.wav"
    service._write_project_config(root, nested_proj.config)
    res_nested = client.post(
        f"/api/projects/{pid}/inputs",
        files={"mix": ("mix.wav", wav_data, "audio/wav")},
    )
    assert res_nested.status_code == 200, res_nested.text
    assert (inputs_dir / "nested_v" / "vocals.wav").is_file()

    # 7. _clear_stale_word_timestamps refuses word_timestamps='inputs' when inputs/ doesn't exist.
    no_inp_create = client.post("/api/projects", json={"title": "R11 No Inputs", "demo_mode": True})
    assert no_inp_create.status_code == 201
    no_inp_proj = service.open_project(no_inp_create.json()["id"])
    no_inp_dir = no_inp_proj.root / "inputs"
    if no_inp_dir.exists():
        _shutil.rmtree(no_inp_dir)
    no_inp_proj.config.inputs.word_timestamps = "inputs"
    assert service._clear_stale_word_timestamps(no_inp_proj, demo_mode=True) is False
    assert not no_inp_dir.exists()


def test_r12_analyze_plan_demo_workflows_polish_fingerprint_and_autopilot_guards(
    client, tmp_path, monkeypatch
):
    import io
    import shutil as _shutil
    import wave

    import pytest
    from fastapi import HTTPException

    from songfilm_api import audio_polish
    from songfilm_api.extensions import LocalWorkspaceProvider, RequestContext

    def _make_wav(amplitude: int = 0) -> bytes:
        buf = io.BytesIO()
        sample = amplitude.to_bytes(2, "little", signed=True)
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(sample * 1600)
        return buf.getvalue()

    wav_a = _make_wav(0)
    wav_b = _make_wav(500)

    create = client.post("/api/projects", json={"title": "R12 Guards", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    root = service._project_root(pid)
    inputs_dir = root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    (inputs_dir / "mix.wav").write_bytes(wav_a)
    (inputs_dir / "vocals.wav").write_bytes(wav_a)

    # 1a. Symlinked inputs/lyrics.txt -> ../.env must be blocked upfront in POST /analyze and /plan.
    (root / ".env").write_text("API_SECRET=top-secret-123\n", encoding="utf-8")
    (inputs_dir / "lyrics.txt").unlink(missing_ok=True)
    (inputs_dir / "lyrics.txt").symlink_to(root / ".env")
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 400
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 400
    (inputs_dir / "lyrics.txt").unlink()

    # 1b. Symlinked inputs/style.md must fail upfront in POST /analyze BEFORE
    # _apply_mode_input_defaults creates word_timestamps.json or mutates project.yaml, and before
    # _sync_style_document calls style_refs.synthesize_style_notes.
    proj = service.open_project(pid)
    proj.config.inputs.word_timestamps = None
    service._write_project_config(root, proj.config)
    (inputs_dir / "word_timestamps.json").unlink(missing_ok=True)
    (inputs_dir / "style.md").unlink(missing_ok=True)
    (inputs_dir / "style.md").symlink_to(root / "project.yaml")
    yaml_before = (root / "project.yaml").read_text(encoding="utf-8")
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 400
    assert not (inputs_dir / "word_timestamps.json").exists()
    assert (root / "project.yaml").read_text(encoding="utf-8") == yaml_before

    synth_calls: list[int] = []
    orig_synth = service.style_refs.synthesize_style_notes
    monkeypatch.setattr(
        service.style_refs,
        "synthesize_style_notes",
        lambda *a, **kw: (synth_calls.append(1), orig_synth(*a, **kw))[1],
    )
    with pytest.raises(HTTPException) as sync_exc:
        service._sync_style_document(
            service.open_project(pid),
            demo_mode=False,
            music_style="Synthwave",
            director_guidance="Neon",
            use_llm=True,
        )
    assert sync_exc.value.status_code == 400
    assert synth_calls == []
    monkeypatch.setattr(service.style_refs, "synthesize_style_notes", orig_synth)
    (inputs_dir / "style.md").unlink()

    # 2. demo.ensure_demo_workflows rejects symlinked workflows/ and symlinked workflow files.
    live_create = client.post("/api/projects", json={"title": "R12 Mode", "demo_mode": False})
    assert live_create.status_code == 201
    live_pid = live_create.json()["id"]
    live_root = service._project_root(live_pid)
    outside_wf = tmp_path / "outside_wf_r12"
    outside_wf.mkdir()
    _shutil.rmtree(live_root / "workflows")
    (live_root / "workflows").symlink_to(outside_wf)
    mode_sym_dir = client.patch(f"/api/projects/{live_pid}/mode", json={"demo_mode": True})
    assert mode_sym_dir.status_code == 400, mode_sym_dir.text
    assert list(outside_wf.iterdir()) == []
    (live_root / "workflows").unlink()
    (live_root / "workflows").mkdir()
    live_yaml = (live_root / "project.yaml").read_text(encoding="utf-8")
    (live_root / "workflows" / "demo_graph.api.json").symlink_to(live_root / "project.yaml")
    mode_sym_file = client.patch(f"/api/projects/{live_pid}/mode", json={"demo_mode": True})
    assert mode_sym_file.status_code == 400, mode_sym_file.text
    assert (live_root / "project.yaml").read_text(encoding="utf-8") == live_yaml

    # 3. _analysis_fingerprint: inputs/style.md -> inputs/mix.wav must NOT drop mix.wav from
    # include_style=False fingerprint, and a self-loop symlink must not raise ELOOP/RuntimeError.
    (inputs_dir / "style.md").symlink_to(inputs_dir / "mix.wav")
    fp_proj = service.open_project(pid)
    fp1 = service._analysis_fingerprint(fp_proj, include_style=False)
    (inputs_dir / "mix.wav").write_bytes(wav_b)
    fp2 = service._analysis_fingerprint(fp_proj, include_style=False)
    assert fp1 != fp2
    (inputs_dir / "style.md").unlink()
    (inputs_dir / "style.md").symlink_to(inputs_dir / "style.md")
    assert isinstance(service._analysis_fingerprint(fp_proj), str)
    (inputs_dir / "style.md").unlink()

    # 4. LocalWorkspaceProvider.build_file_response & is_polish_original_rel_path must never serve
    # a decoy .mix_original.wav from another dir via symlinked inputs/mix.wav, and
    # inputs.mix='inputs' (existing dir) must fail closed.
    assets_dir = root / "assets"
    assets_dir.mkdir(exist_ok=True)
    (assets_dir / "decoy.wav").write_bytes(wav_a)
    (assets_dir / ".mix_original.wav").write_bytes(b"WRONG_DIR_PAYLOAD")
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").symlink_to(assets_dir / "decoy.wav")
    p_decoy = service.open_project(pid)
    assert audio_polish.is_polish_original_rel_path(p_decoy, "inputs/.mix_original.wav") is False
    provider = LocalWorkspaceProvider()
    with pytest.raises(HTTPException) as bfr_exc:
        provider.build_file_response(pid, "inputs/.mix_original.wav", RequestContext())
    assert bfr_exc.value.status_code == 403
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").write_bytes(wav_a)
    (inputs_dir / ".mix_original.wav").symlink_to(assets_dir / ".mix_original.wav")
    with pytest.raises(HTTPException) as sym_orig_exc:
        provider.build_file_response(pid, "inputs/.mix_original.wav", RequestContext())
    assert sym_orig_exc.value.status_code == 404
    (inputs_dir / ".mix_original.wav").unlink()
    p_dir_mix = service.open_project(pid)
    p_dir_mix.config.inputs.mix = "inputs"
    assert audio_polish._safe_polish_inputs_dir(p_dir_mix) is None
    assert audio_polish.is_polish_original_rel_path(p_dir_mix, ".mix_original.wav") is False

    # 5. polish_project_audio rejects symlinked mix.wav BEFORE invoking _measure_audio_qc_safe.
    qc_calls: list[int] = []
    orig_qc = service._measure_audio_qc_safe
    monkeypatch.setattr(
        service,
        "_measure_audio_qc_safe",
        lambda *a, **kw: (qc_calls.append(1), orig_qc(*a, **kw))[1],
    )
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").symlink_to(inputs_dir / "vocals.wav")
    pol_res = client.post(f"/api/projects/{pid}/inputs/polish", json={"preset": "streaming"})
    assert pol_res.status_code == 400, pol_res.text
    assert qc_calls == []
    monkeypatch.setattr(service, "_measure_audio_qc_safe", orig_qc)
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").write_bytes(wav_a)

    # 6. _stem_lyric_sync_milestone_payload handles outside-root and in-root vocals.wav symlinks.
    outside_voc = tmp_path / "outside_voc_r12.wav"
    outside_voc.write_bytes(wav_a)
    (inputs_dir / "vocals.wav").unlink()
    (inputs_dir / "vocals.wav").symlink_to(outside_voc)
    ms_out = service._stem_lyric_sync_milestone_payload(service.open_project(pid), None)
    assert ms_out == {"has_vocals": False, "word_count": 0}
    (inputs_dir / "vocals.wav").unlink()
    (inputs_dir / "vocals.wav").symlink_to(root / "project.yaml")
    ms_in = service._stem_lyric_sync_milestone_payload(service.open_project(pid), None)
    assert ms_in == {"has_vocals": False, "word_count": 0}
    (inputs_dir / "vocals.wav").unlink()

    # 7. _clear_vocals_from_mix_marker & _clear_auto_transcribe_marker never follow symlinked
    # inputs/.
    outside_markers = tmp_path / "outside_markers_r12"
    outside_markers.mkdir()
    ext_vfm = outside_markers / ".vocals_from_mix"
    ext_at = outside_markers / service._AUTO_TRANSCRIBE_MARKER
    ext_vfm.write_text("1\n", encoding="utf-8")
    ext_at.write_text("{}", encoding="utf-8")
    m_create = client.post("/api/projects", json={"title": "R12 Markers", "demo_mode": True})
    m_proj = service.open_project(m_create.json()["id"])
    if (m_proj.root / "inputs").exists():
        _shutil.rmtree(m_proj.root / "inputs")
    (m_proj.root / "inputs").symlink_to(outside_markers)
    service._clear_vocals_from_mix_marker(m_proj)
    service._clear_auto_transcribe_marker(m_proj)
    assert ext_vfm.is_file() and ext_at.is_file()
    (m_proj.root / "inputs").unlink()

    # 8. start_autopilot rejects in-root symlinked inputs/mix.wav -> lyrics.txt with HTTP 400.
    (inputs_dir / "lyrics.txt").write_text("[Verse 1]\nHello\n", encoding="utf-8")
    (inputs_dir / "mix.wav").unlink()
    (inputs_dir / "mix.wav").symlink_to(inputs_dir / "lyrics.txt")
    ap_res = client.post(f"/api/projects/{pid}/autopilot", json={})
    assert ap_res.status_code == 400, ap_res.text


def test_r13_serve_file_manifest_backup_seed_workflows_tune_and_audio_qc_guards(client, tmp_path):
    import io
    import shutil as _shutil
    import wave

    def _make_wav() -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(b"\x00\x00" * 1600)
        return buf.getvalue()

    create = client.post("/api/projects", json={"title": "R13 Guards", "demo_mode": True})
    assert create.status_code == 201
    pid = create.json()["id"]
    root = service._project_root(pid)

    # 1a. In-root directory symlink `inputs -> .` must NOT bypass ALLOWED_SERVE_PREFIXES.
    if (root / "inputs").exists():
        _shutil.rmtree(root / "inputs")
    (root / "inputs").symlink_to(root)
    assert client.get(f"/api/projects/{pid}/files/inputs/project.yaml").status_code == 403
    (root / "inputs").unlink()
    (root / "inputs").mkdir()

    # 1b. Poisoning `output -> .` + file symlink `inputs/leak.txt -> ../project.yaml` -> 403.
    if (root / "output").exists():
        _shutil.rmtree(root / "output")
    (root / "output").symlink_to(root)
    (root / "inputs" / "leak.txt").symlink_to(root / "project.yaml")
    assert client.get(f"/api/projects/{pid}/files/inputs/leak.txt").status_code == 403
    (root / "inputs" / "leak.txt").unlink()
    (root / "output").unlink()
    (root / "output").mkdir()

    # Valid regular file inside inputs/ still serves 200 via _open_local_file_response.
    (root / "inputs" / "notes.txt").write_text("hello", encoding="utf-8")
    ok_file = client.get(f"/api/projects/{pid}/files/inputs/notes.txt")
    assert ok_file.status_code == 200 and ok_file.text == "hello"

    # 2. Symlinked/directory manifest.backup.json -> 400 (no outside overwrite, no 500),
    # and symlinked manifest.json must NOT be exfiltrated by GET /api/projects/{pid}.
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 200
    assert (root / "manifest.json").is_file()

    outside_victim = tmp_path / "outside_manifest_victim.txt"
    outside_victim.write_text("DO_NOT_OVERWRITE", encoding="utf-8")
    (root / "manifest.backup.json").unlink(missing_ok=True)
    (root / "manifest.backup.json").symlink_to(outside_victim)
    res_bak_sym = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert res_bak_sym.status_code == 400, res_bak_sym.text
    assert outside_victim.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"
    (root / "manifest.backup.json").unlink()

    (root / "manifest.backup.json").mkdir()
    res_bak_dir = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert res_bak_dir.status_code == 400, res_bak_dir.text
    (root / "manifest.backup.json").rmdir()

    ext_manifest = tmp_path / "external_manifest.json"
    ext_manifest.write_bytes((root / "manifest.json").read_bytes())
    (root / "manifest.json").unlink()
    (root / "manifest.json").symlink_to(ext_manifest)
    detail_res = client.get(f"/api/projects/{pid}")
    assert detail_res.status_code == 200
    assert detail_res.json()["manifest"] is None
    assert client.post(f"/api/projects/{pid}/plan", json={"force": True}).status_code == 400
    (root / "manifest.json").unlink()

    # 3. PATCH /mode demo_mode=False rejects symlinked/regular-file workflows/ (no outside write,
    # no 500) and ignores symlinked inputs/word_timestamps.json.
    shared_wf = service.get_settings().data_dir / "workflows"
    shared_wf.mkdir(parents=True, exist_ok=True)
    (shared_wf / "live_t2i.bindings.json").write_text('{"test": true}\n', encoding="utf-8")

    m_create = client.post("/api/projects", json={"title": "R13 Live Mode", "demo_mode": True})
    assert m_create.status_code == 201
    m_pid = m_create.json()["id"]
    m_root = service._project_root(m_pid)

    outside_wf = tmp_path / "outside_wf_r13"
    outside_wf.mkdir()
    _shutil.rmtree(m_root / "workflows")
    (m_root / "workflows").symlink_to(outside_wf)
    live_sym_res = client.patch(f"/api/projects/{m_pid}/mode", json={"demo_mode": False})
    assert live_sym_res.status_code == 400, live_sym_res.text
    assert list(outside_wf.iterdir()) == []
    (m_root / "workflows").unlink()

    (m_root / "workflows").write_text("not a dir", encoding="utf-8")
    live_file_res = client.patch(f"/api/projects/{m_pid}/mode", json={"demo_mode": False})
    assert live_file_res.status_code == 400, live_file_res.text
    (m_root / "workflows").unlink()
    (m_root / "workflows").mkdir()

    # Symlinked word_timestamps.json is not dereferenced when switching demo -> live.
    m_proj = service.open_project(m_pid)
    m_proj.config.inputs.word_timestamps = "inputs/word_timestamps.json"
    service._write_project_config(m_root, m_proj.config)
    (m_root / "inputs").mkdir(exist_ok=True)
    ext_wt = tmp_path / "outside_wt.json"
    ext_wt.write_text('[{"word": "secret", "start": 0.0, "end": 0.5}]', encoding="utf-8")
    (m_root / "inputs" / "word_timestamps.json").unlink(missing_ok=True)
    (m_root / "inputs" / "word_timestamps.json").symlink_to(ext_wt)
    live_ok = client.patch(f"/api/projects/{m_pid}/mode", json={"demo_mode": False})
    assert live_ok.status_code == 200, live_ok.text
    assert service.open_project(m_pid).config.inputs.word_timestamps is None

    # 4. POST /tune and GET /audio-qc reject symlinked lyrics/mix/analysis.json.
    t_create = client.post("/api/projects", json={"title": "R13 Tune QC", "demo_mode": True})
    assert t_create.status_code == 201
    t_pid = t_create.json()["id"]
    t_root = service._project_root(t_pid)
    t_inputs = t_root / "inputs"
    t_inputs.mkdir(exist_ok=True)
    (t_inputs / "mix.wav").write_bytes(_make_wav())
    (t_inputs / "vocals.wav").write_bytes(_make_wav())

    (t_root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (t_inputs / "lyrics.txt").unlink(missing_ok=True)
    (t_inputs / "lyrics.txt").symlink_to(t_root / ".env")
    assert client.post(f"/api/projects/{t_pid}/tune", json={"apply": False}).status_code == 400
    (t_inputs / "lyrics.txt").unlink()

    ext_an = tmp_path / "outside_an_r13.json"
    ext_an.write_text("{}", encoding="utf-8")
    (t_root / "analysis.json").unlink(missing_ok=True)
    (t_root / "analysis.json").symlink_to(ext_an)
    assert client.post(f"/api/projects/{t_pid}/tune", json={"apply": False}).status_code == 400
    assert client.get(f"/api/projects/{t_pid}/audio-qc").status_code == 400
    assert service._measure_audio_qc_safe(service.open_project(t_pid)) is None
    (t_root / "analysis.json").unlink()

    (t_inputs / "mix.wav").unlink()
    (t_inputs / "mix.wav").symlink_to(t_inputs / "vocals.wav")
    assert client.get(f"/api/projects/{t_pid}/audio-qc").status_code == 400
    assert service._measure_audio_qc_safe(service.open_project(t_pid)) is None


def test_r14_manifest_symlink_across_endpoints_seed_workflows_atomic_and_enametoolong(
    client, tmp_path
):
    import json

    # Prepare a valid external manifest file from a donor project.
    donor = client.post("/api/projects", json={"title": "R14 Donor", "demo_mode": True})
    assert donor.status_code == 201
    donor_id = donor.json()["id"]
    assert client.post(f"/api/projects/{donor_id}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{donor_id}/plan", json={"force": True}).status_code == 200
    donor_manifest = service._project_root(donor_id) / "manifest.json"
    donor_data = json.loads(donor_manifest.read_text(encoding="utf-8"))
    donor_shot_id = donor_data["shots"][0]["id"]
    external_manifest = tmp_path / "outside_r14_manifest.json"
    external_manifest.write_bytes(donor_manifest.read_bytes())

    # Target project with symlinked manifest.json -> outside_r14_manifest.json.
    target = client.post("/api/projects", json={"title": "R14 Target", "demo_mode": True})
    assert target.status_code == 201
    pid = target.json()["id"]
    root = service._project_root(pid)
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    (root / "manifest.json").unlink(missing_ok=True)
    (root / "manifest.json").symlink_to(external_manifest)

    # 1. Assistant chat must NOT leak external symlinked manifest details; apply-fix -> 400.
    chat_res = client.post(
        f"/api/projects/{pid}/assistant/chat",
        json={"message": "Review my video shots"},
    )
    assert chat_res.status_code == 200, chat_res.text
    assert donor_shot_id not in chat_res.text

    fix_res = client.post(
        f"/api/projects/{pid}/assistant/apply-fix",
        json={"shot_id": donor_shot_id, "still_prompt": "Hijack"},
    )
    assert fix_res.status_code == 400, fix_res.text
    assert (root / "manifest.json").is_symlink()

    # 2. analyze_audio_only, start_autopilot, get_qc_report, calibrate_project_qc -> 400.
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 400
    assert client.post(f"/api/projects/{pid}/autopilot", json={}).status_code == 400
    assert client.get(f"/api/projects/{pid}/qc-report").status_code == 400
    assert client.post(f"/api/projects/{pid}/qc/calibrate", json={}).status_code == 400

    # 3. _sync_approvals_for_visual_source never reads symlinked manifest.json.
    service._sync_approvals_for_visual_source(pid, service.open_project(pid))
    assert service.get_project_row(pid)["video_approvals"] == {}
    (root / "manifest.json").unlink()

    # 4. _seed_studio_workflows validates ALL target files upfront (zero partial writes).
    shared_wf = service.get_settings().data_dir / "workflows"
    shared_wf.mkdir(parents=True, exist_ok=True)
    (shared_wf / "a_first_r14.bindings.json").write_text('{"a": 1}\n', encoding="utf-8")
    (shared_wf / "z_second_r14.bindings.json").write_text('{"z": 2}\n', encoding="utf-8")
    p_wf = client.post("/api/projects", json={"title": "R14 Atomic WF", "demo_mode": True})
    wf_pid = p_wf.json()["id"]
    wf_root = service._project_root(wf_pid)
    (wf_root / "workflows" / "a_first_r14.bindings.json").unlink(missing_ok=True)
    (wf_root / "workflows" / "z_second_r14.bindings.json").unlink(missing_ok=True)
    (wf_root / "workflows" / "z_second_r14.bindings.json").symlink_to(wf_root / "project.yaml")
    mode_res = client.patch(f"/api/projects/{wf_pid}/mode", json={"demo_mode": False})
    assert mode_res.status_code == 400, mode_res.text
    assert not (wf_root / "workflows" / "a_first_r14.bindings.json").exists()

    # 5. Overlong filename (ENAMETOOLONG) returns 404 rather than 500.
    long_res = client.get(f"/api/projects/{pid}/files/inputs/{'a' * 300}")
    assert long_res.status_code == 404, long_res.text

    # 6. R15: overlong style-ref filename -> 400 (not ENAMETOOLONG 500), overlong stem upload
    # filename -> 400 (not ENAMETOOLONG 500), FIFO manifest.json -> 400, and concurrent manifest
    # disappearance in get_qc_report -> 400 (no AssertionError).
    import os as _os

    assert (
        client.delete(
            f"/api/projects/{pid}/inputs/style-references/ref_{'a' * 300}.png"
        ).status_code
        == 400
    )
    long_stem_res = client.post(
        f"/api/projects/{pid}/inputs/stems",
        files=[("files", ("a" * 300 + ".wav", b"RIFF\x24\x00\x00\x00WAVE", "audio/wav"))],
    )
    assert long_stem_res.status_code == 400, long_stem_res.text

    if hasattr(_os, "mkfifo"):
        fifo_path = root / "manifest.json"
        fifo_path.unlink(missing_ok=True)
        _os.mkfifo(fifo_path)
        try:
            proj_fifo = service.open_project(pid, read_only=True)
            assert service._is_unsafe_local_state_file(proj_fifo, "manifest.json") is True
            assert service._has_safe_manifest(proj_fifo) is False
            assert client.post(f"/api/projects/{pid}/analyze").status_code == 400
        finally:
            fifo_path.unlink(missing_ok=True)
