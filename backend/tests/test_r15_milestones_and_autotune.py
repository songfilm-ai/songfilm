# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests for sequential planning milestone emission, pre-analysis
``stem_lyric_sync`` accuracy/hardening, post-analysis backfill (in-memory + hook),
conditional analysis config push, and real unmocked auto-tuned ``max_lipsync_share``
propagation in ``songfilm_api``.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mvdirector.config import CONFIG_FILENAME, load_config
from mvdirector.models import (
    Analysis,
    CutFeatures,
    ProjectMode,
    TimeSpan,
    VideoStyle,
)

from songfilm_api import service
from songfilm_api.extensions import get_extensions


def _wav_bytes(duration_s: float = 4.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def _create_demo_project(client: TestClient, title: str = "Milestone Order Test") -> str:
    res = client.post(
        "/api/projects",
        json={"title": title, "demo_mode": True},
    )
    assert res.status_code == 201, res.text
    pid = str(res.json()["id"])
    prep = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(4.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    return pid


def test_stem_lyric_sync_emits_before_analysis_and_backfills_progress_and_hook(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``stem_lyric_sync`` emits BEFORE analysis runs, never emits a duplicate 5th SSE event,
    and gets backfilled in place (both cached progress AND ``ExecutionHook.on_plan_milestone``
    with ``publish_sse=False``) when analysis discovers vocal windows / word spans."""
    timeline: list[str] = []
    emitted_milestones: list[dict[str, Any]] = []
    hook_calls: list[tuple[str, dict[str, Any], bool | None]] = []
    orig_pub = service._publish_project_event
    orig_analyze_stage = service._run_analysis_stage

    def _spy_pub(project_id: str, event_type: str, payload: Any, ctx: Any) -> None:
        if event_type == "plan_milestone" and isinstance(payload, dict):
            timeline.append(f"milestone:{payload.get('milestone')}")
            emitted_milestones.append(dict(payload))
        orig_pub(project_id, event_type, payload, ctx)

    def _spy_analyze(*args: Any, **kwargs: Any) -> Any:
        timeline.append("stage:analyze_start")
        result = orig_analyze_stage(*args, **kwargs)
        assert result is not None
        # Simulate analysis discovering vocal windows + word spans unavailable before analysis.
        result.vocal_windows = [TimeSpan(start=0.5, end=3.0)]
        result.cut_features = CutFeatures(
            word_spans=[
                TimeSpan(start=0.5, end=0.9),
                TimeSpan(start=1.0, end=1.5),
                TimeSpan(start=1.6, end=2.0),
            ]
        )
        timeline.append("stage:analyze_end")
        return result

    orig_hook = get_extensions().execution_hook

    class _RecordingHook:
        def __getattr__(self, name: str) -> Any:
            return getattr(orig_hook, name)

        def on_plan_milestone(
            self,
            project_id: str,
            key: str,
            payload: dict[str, Any],
            ctx: Any = None,
            *,
            publish_sse: bool | None = None,
        ) -> None:
            hook_calls.append((key, dict(payload), publish_sse))

    monkeypatch.setattr(service, "_publish_project_event", _spy_pub)
    monkeypatch.setattr(service, "_run_analysis_stage", _spy_analyze)
    monkeypatch.setattr(get_extensions(), "execution_hook", _RecordingHook())

    pid = _create_demo_project(client, title="Sequential Milestones")
    proj = service.open_project(pid)
    # Mark vocals as mix fallback and clear lyrics so pre-analysis starts at False/0.
    (proj.root / "inputs" / ".vocals_from_mix").write_text("fallback", encoding="utf-8")
    (proj.root / "inputs" / "lyrics.txt").write_text("", encoding="utf-8")
    (proj.root / "inputs" / "word_timestamps.json").unlink(missing_ok=True)

    res = client.post(f"/api/projects/{pid}/plan", json={"force": True})
    assert res.status_code == 200, res.text

    assert timeline.index("milestone:stem_lyric_sync") < timeline.index("stage:analyze_start")
    assert timeline.index("stage:analyze_end") < timeline.index("milestone:audio_analysis")
    assert timeline.index("milestone:audio_analysis") < timeline.index("milestone:treatment_cast")
    assert timeline.index("milestone:treatment_cast") < timeline.index("milestone:shot_planning")

    # Exactly 4 SSE milestone events emitted (backfill must NOT emit a duplicate 5th SSE event).
    milestone_keys = [m.get("milestone") for m in emitted_milestones]
    assert milestone_keys == [
        "stem_lyric_sync",
        "audio_analysis",
        "treatment_cast",
        "shot_planning",
    ]
    assert emitted_milestones[0]["payload"] == {"has_vocals": False, "word_count": 0}

    # Cached /progress snapshot reflects the backfilled post-analysis values!
    prog_res = client.get(f"/api/projects/{pid}/progress")
    assert prog_res.status_code == 200, prog_res.text
    cached_stem = next(
        m for m in prog_res.json()["milestones"] if m["milestone"] == "stem_lyric_sync"
    )
    assert cached_stem["payload"] == {"has_vocals": True, "word_count": 3}

    # ExecutionHook received the backfill upsert with publish_sse=False.
    backfill_calls = [c for c in hook_calls if c[0] == "stem_lyric_sync" and c[2] is False]
    assert backfill_calls == [("stem_lyric_sync", {"has_vocals": True, "word_count": 3}, False)]


def test_enrich_cached_plan_milestone_overwrite_edge_cases() -> None:
    """Verify ``overwrite=True`` handles None additions and bool/int type distinctions cleanly."""
    pid = "proj_enrich_edge"
    with service._LIVE_PROGRESS_LOCK:
        service._LAST_PLAN_MILESTONES[pid] = [
            {"milestone": "stem_lyric_sync", "payload": {"has_vocals": 0, "word_count": 0}}
        ]
    try:
        # overwrite=True must replace int 0 with bool False AND insert explicit None keys.
        service._enrich_cached_plan_milestone(
            pid,
            "stem_lyric_sync",
            {"has_vocals": False, "note": None},
            overwrite=True,
        )
        with service._LIVE_PROGRESS_LOCK:
            payload = service._LAST_PLAN_MILESTONES[pid][0]["payload"]
        assert payload["has_vocals"] is False
        assert type(payload["has_vocals"]) is bool
        assert "note" in payload and payload["note"] is None
    finally:
        with service._LIVE_PROGRESS_LOCK:
            service._LAST_PLAN_MILESTONES.pop(pid, None)


def test_stem_lyric_sync_payload_edge_cases(client: TestClient, tmp_path: Path) -> None:
    """Verify pre-analysis ``_stem_lyric_sync_milestone_payload`` across edge cases:
    MIX/VISUAL suppression, starter lyrics template skip, instrumental parenthetical cues,
    non-ASCII brackets, inline ``[Verse 1] lyric``, BOM + malformed/nested/symlink/oversized
    files, and minimal ``SimpleNamespace`` config stubs."""
    pid = _create_demo_project(client, title="Stem Payload Edge Cases")
    proj = service.open_project(pid)

    # 1. MIX mode and VISUAL style always report no vocals / 0 words.
    proj.config.mode = ProjectMode.MIX
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }
    proj.config.mode = ProjectMode.STANDARD
    assert service._stem_lyric_sync_milestone_payload(
        proj, None, effective_style=VideoStyle.VISUAL
    ) == {"has_vocals": False, "word_count": 0}

    # 2. Starter placeholder lyrics template must NOT count as real words or vocals.
    (proj.root / "inputs" / ".vocals_from_mix").write_text("fallback", encoding="utf-8")
    from mvdirector import tuning as mvd_tuning

    starter_lyrics = mvd_tuning._starter_template_text("lyrics.txt")
    assert starter_lyrics, "expected mvdirector starter lyrics template"
    lyr_path = proj.root / "inputs" / "lyrics.txt"
    lyr_path.write_text(starter_lyrics + "\n", encoding="utf-8")
    proj.config.inputs.lyrics = "inputs/lyrics.txt"
    proj.config.inputs.word_timestamps = None
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }

    # 2b. Instrumental stage directions, dividers, and non-ASCII section brackets return 0 / False.
    lyr_path.write_text(
        "[Intro]\n(Instrumental intro, slow synth pads)\n(Tempo 96 BPM)\n---\n***\n"
        "【Intro】\n［Verse 1］\n\u200e[Outro]\n",
        encoding="utf-8",
    )
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }

    # 3. Inline "[Verse 1] We walk through rain" counts lyrics after tag AND sets has_vocals=True
    #    even when .vocals_from_mix marker is present (e.g. NARRATIVE or Demucs fallback).
    lyr_path.write_text(
        "\ufeff[Intro]\n[Verse 1] We walk through rain\nCarry the lantern home\n",
        encoding="utf-8",
    )
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": True,
        "word_count": 8,
    }

    # 4. UTF-8 BOM word_timestamps.json filters non-dict and blank entries strictly.
    wt_path = proj.root / "inputs" / "word_timestamps.json"
    wt_path.write_text(
        "\ufeff"
        + json.dumps(
            [
                {"word": "Hold", "start": 0.1, "end": 0.4},
                {"word": "   ", "start": 0.5, "end": 0.6},
                "not_a_dict",
                123,
                {"word": "steady", "start": 0.7, "end": 1.1},
            ]
        ),
        encoding="utf-8",
    )
    proj.config.inputs.word_timestamps = "inputs/word_timestamps.json"
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": True,
        "word_count": 2,
    }

    # 5. Deeply nested JSON triggering RecursionError degrades safely instead of 500.
    wt_path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    lyr_path.unlink(missing_ok=True)
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }

    # 6. Symlink escape, path traversal, and oversized files are rejected safely.
    outside_wt = tmp_path / "secret_words.json"
    outside_wt.write_text(json.dumps([{"word": "secret"}]), encoding="utf-8")
    wt_path.unlink(missing_ok=True)
    wt_path.symlink_to(outside_wt)
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }
    proj.config.inputs.word_timestamps = "../outside.json"
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }
    wt_path.unlink(missing_ok=True)
    wt_path.write_text("[" + '{"word":"a"},' * 200_000 + '{"word":"b"}]', encoding="utf-8")
    proj.config.inputs.word_timestamps = "inputs/word_timestamps.json"
    assert service._stem_lyric_sync_milestone_payload(proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }

    # 7. Minimal SimpleNamespace config stub degrades cleanly without AttributeError.
    stub_proj: Any = SimpleNamespace(
        root=proj.root,
        config=SimpleNamespace(inputs=SimpleNamespace(exclusions=[])),
    )
    assert service._stem_lyric_sync_milestone_payload(stub_proj, None) == {
        "has_vocals": False,
        "word_count": 0,
    }

    # 8. Post-analysis vocal_windows populate has_vocals=True even without lyrics/isolated stem.
    analysis = Analysis(
        duration=4.0,
        tempo_bpm=100.0,
        beats=[0.0, 0.6, 1.2],
        bars=[0.0, 2.4],
        bar_intensity=[0.5, 0.6],
        vocal_windows=[TimeSpan(start=0.5, end=2.5)],
    )
    assert service._stem_lyric_sync_milestone_payload(proj, analysis) == {
        "has_vocals": True,
        "word_count": 0,
    }


def test_run_analysis_stage_only_pushes_config_when_local_tuning_mutates_yaml(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_run_analysis_stage`` pushes ``project.yaml`` ONLY when local ``apply_tuning=True``
    actually reopens a mutated ``Project`` — never on ``apply_tuning=False``, no-op tuning,
    or remote offload."""
    pid = _create_demo_project(client, title="Conditional Analysis Config Push")
    pushed_batches: list[list[str]] = []

    def _spy_push(proj: Any, rel_paths: list[str]) -> None:
        pushed_batches.append(list(rel_paths))

    monkeypatch.setattr(service, "_push_storage_files_best_effort", _spy_push)

    # 1. apply_tuning=False: CONFIG_FILENAME must NOT be pushed.
    res = client.post(f"/api/projects/{pid}/plan", json={"force": True, "apply_tuning": False})
    assert res.status_code == 200, res.text
    assert pushed_batches and CONFIG_FILENAME not in pushed_batches[-1]

    # 2. apply_tuning=True with NO YAML mutation (returns same scoped instance): must NOT push.
    orig_analyze = service.mvd_api.analyze

    def _noop_analyze(proj_dir: Any, **kwargs: Any) -> Any:
        _, analysis_obj = orig_analyze(proj_dir, **kwargs)
        return proj_dir, analysis_obj

    monkeypatch.setattr(service.mvd_api, "analyze", _noop_analyze)
    pushed_batches.clear()
    res_noop = client.post(f"/api/projects/{pid}/plan", json={"force": True, "apply_tuning": True})
    assert res_noop.status_code == 200, res_noop.text
    assert pushed_batches and CONFIG_FILENAME not in pushed_batches[-1]

    # 3. apply_tuning=True with local YAML mutation (returns reopened Project): MUST push.
    def _mutating_analyze(proj_dir: Any, **kwargs: Any) -> Any:
        _, analysis_obj = orig_analyze(proj_dir, **kwargs)
        reopened = service.open_project(pid)
        return reopened, analysis_obj

    monkeypatch.setattr(service.mvd_api, "analyze", _mutating_analyze)
    pushed_batches.clear()
    res2 = client.post(f"/api/projects/{pid}/plan", json={"force": True, "apply_tuning": True})
    assert res2.status_code == 200, res2.text
    assert pushed_batches and CONFIG_FILENAME in pushed_batches[-1]


def test_real_unmocked_plan_autotunes_and_persists_max_lipsync_share_for_rap(
    client: TestClient,
) -> None:
    """End-to-end integration test with real unmocked ``mvdirector.api.plan``:
    planning a rap track with the stock default ``max_lipsync_share`` auto-tunes to ``0.6``,
    returns ``0.6`` in ``POST /plan`` and ``GET /projects/{id}``, and persists ``0.6``
    into ``project.yaml``."""
    import inspect

    from mvdirector.config import PlanningConfig

    if "apply_adjustments_to_yaml" not in inspect.getsource(service.mvd_api.plan):
        pytest.skip("Installed mvdirector predates post-plan max_lipsync_share writeback.")
    default_share = PlanningConfig.model_fields["max_lipsync_share"].default
    pid = _create_demo_project(client, title="Real Rap Auto-Tune Integration")
    rap_lyrics = (
        "[Verse 1]\n"
        "Spit fast bars over heavy kick drums in the midnight rain\n"
        "Every syllable locked to the snare rhythm running down the lane\n"
        "Cadence climbing steady through the concrete echo and the static hum\n"
        "Double time flow never slipping once the booming basslines come\n"
    )
    patch = client.patch(
        f"/api/projects/{pid}/inputs",
        json={
            "music_style": "boom bap hip-hop rap, 94 BPM, gritty underground drums",
            "lyrics": rap_lyrics,
        },
    )
    assert patch.status_code == 200, patch.text

    plan_res = client.post(
        f"/api/projects/{pid}/plan",
        json={"force": True, "max_lipsync_share": default_share},
    )
    assert plan_res.status_code == 200, plan_res.text
    assert plan_res.json()["max_lipsync_share"] == pytest.approx(0.6)

    get_res = client.get(f"/api/projects/{pid}")
    assert get_res.status_code == 200, get_res.text
    assert get_res.json()["max_lipsync_share"] == pytest.approx(0.6)

    reloaded = load_config(service.open_project(pid).root / CONFIG_FILENAME)
    assert reloaded.planning.max_lipsync_share == pytest.approx(0.6)

    # Omitting max_lipsync_share on POST /plan preserves stock defaults and auto-tunes rap to 0.6.
    pid_omitted = _create_demo_project(client, title="Real Rap Omitted Share Auto-Tune")
    patch2 = client.patch(
        f"/api/projects/{pid_omitted}/inputs",
        json={
            "music_style": "boom bap hip-hop rap, 94 BPM, gritty underground drums",
            "lyrics": rap_lyrics,
        },
    )
    assert patch2.status_code == 200, patch2.text
    plan_omitted = client.post(f"/api/projects/{pid_omitted}/plan", json={"force": True})
    assert plan_omitted.status_code == 200, plan_omitted.text
    assert plan_omitted.json()["max_lipsync_share"] == pytest.approx(0.6)
