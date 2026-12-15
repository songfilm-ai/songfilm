# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for remote audio-analysis, assembly, transcription, and storage-cleanup hooks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mvdirector.errors import ComfyCancelledError
from mvdirector.models import Analysis, ProjectMode

from songfilm_api import extensions, service


class _StubStorage:
    def __init__(self) -> None:
        self.pushed: list[str] = []
        self.deleted: list[str] = []

    def push_file(self, rel: str) -> str:
        self.pushed.append(rel)
        return rel

    def delete_object(self, rel: str) -> None:
        self.deleted.append(rel)


def test_clear_vocals_from_mix_marker_deletes_local_and_remote(tmp_path: Path) -> None:
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(parents=True)
    marker = inputs_dir / ".vocals_from_mix"
    marker.write_text("1\n", encoding="utf-8")
    storage = _StubStorage()
    fake_proj = SimpleNamespace(root=tmp_path, storage=storage)

    service._clear_vocals_from_mix_marker(fake_proj)  # type: ignore[arg-type]

    assert not marker.exists()
    assert storage.deleted == ["inputs/.vocals_from_mix"]


def test_run_assemble_with_remote_hook_delegates_and_guards_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_root = tmp_path / "proj"
    out_dir = proj_root / "output"
    out_dir.mkdir(parents=True)
    inside_mp4 = out_dir / "cut.mp4"
    inside_mp4.write_bytes(b"mp4-bytes")
    outside_mp4 = tmp_path / "outside.mp4"
    outside_mp4.write_bytes(b"outside")
    symlink_mp4 = out_dir / "escape.mp4"
    symlink_mp4.symlink_to(outside_mp4)

    fake_proj = SimpleNamespace(root=proj_root)
    local_calls: list[dict[str, Any]] = []

    def _fake_local_assemble(_p: Any, **kw: Any) -> Path:
        local_calls.append(kw)
        return inside_mp4

    monkeypatch.setattr(service.mvd_api, "assemble", _fake_local_assemble)

    class _Hook:
        def __init__(self, result: Any) -> None:
            self._result = result

        def assemble_video(self, **kwargs: Any) -> Any:
            if isinstance(self._result, BaseException):
                raise self._result
            return self._result

    # 1. Valid path inside project root is returned without calling local assemble.
    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(execution_hook=_Hook(inside_mp4)),
    )
    got = service._run_assemble_with_remote_hook(
        "proj_1",
        fake_proj,  # type: ignore[arg-type]
        {"draft": True},
        demo_mode=False,
    )
    assert got == inside_mp4
    assert local_calls == []

    # 2. Outside path and symlink are rejected, falling back to local assemble.
    for bad_path in (outside_mp4, symlink_mp4):
        local_calls.clear()
        monkeypatch.setattr(
            service,
            "get_extensions",
            lambda p=bad_path: SimpleNamespace(execution_hook=_Hook(p)),
        )
        got = service._run_assemble_with_remote_hook(
            "proj_1",
            fake_proj,  # type: ignore[arg-type]
            {"draft": True},
            demo_mode=False,
        )
        assert got == inside_mp4
        assert len(local_calls) == 1

    # 3. User cancellation propagates immediately without falling back to local assemble.
    local_calls.clear()
    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(execution_hook=_Hook(ComfyCancelledError("paused"))),
    )
    with pytest.raises(ComfyCancelledError):
        service._run_assemble_with_remote_hook(
            "proj_1",
            fake_proj,  # type: ignore[arg-type]
            {"draft": True},
            demo_mode=False,
        )
    assert local_calls == []


def test_analyze_project_for_plan_uses_remote_analyze_hook_and_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _StubStorage()
    (tmp_path / ".analysis_fingerprint.json").write_text("{}", encoding="utf-8")
    fake_analysis = Analysis(
        duration=120.0,
        tempo_bpm=100.0,
        beats=[0.0, 0.6],
        bars=[0.0],
        bar_intensity=[0.5],
        vocal_windows=[],
    )
    fake_proj = SimpleNamespace(
        root=tmp_path,
        storage=storage,
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            planning=SimpleNamespace(audio_listen="auto", audio_llm=None),
            music=SimpleNamespace(),
            video=SimpleNamespace(),
            mix=SimpleNamespace(),
            prepare=SimpleNamespace(
                whisper_model="small",
                whisper_language=None,
                whisper_multilingual=False,
                whisper_stall_timeout_seconds=120,
            ),
        ),
    )

    remote_calls: list[dict[str, Any]] = []

    class _Hook:
        def analyze_audio(self, **kwargs: Any) -> Analysis:
            remote_calls.append(kwargs)
            return fake_analysis

    monkeypatch.setattr(service, "_reusable_analysis", lambda _p: False)
    monkeypatch.setattr(service, "_record_analysis_fingerprint", lambda _p: None)
    monkeypatch.setattr(service, "_set_live_progress_stage", lambda *a, **kw: None)
    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(execution_hook=_Hook(), pipeline_stage_hook=None),
    )
    monkeypatch.setattr(
        service.mvd_api,
        "analyze",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("local analyze should not run")),
    )

    op = extensions.OperationContext(
        operation="plan",
        project_id="proj_1",
        ctx=extensions.RequestContext(),
        demo_mode=False,
    )
    res = service._run_analysis_stage(
        "proj_1",
        fake_proj,  # type: ignore[arg-type]
        op,
        {"demo_mode": False},
        apply_tuning=False,
    )
    assert res is fake_analysis
    assert len(remote_calls) == 1
    assert "analysis.json" in storage.pushed
    # A hook that returns only the in-memory Analysis must still leave analysis.json on disk.
    assert Analysis.model_validate_json((tmp_path / "analysis.json").read_text("utf-8")) == (
        fake_analysis
    )


def test_analyze_project_for_plan_forwards_remote_transcribe_hook_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _StubStorage()
    fake_analysis = Analysis(
        duration=60.0,
        tempo_bpm=96.0,
        beats=[0.0],
        bars=[0.0],
        bar_intensity=[0.5],
        vocal_windows=[],
    )
    fake_proj = SimpleNamespace(
        root=tmp_path,
        storage=storage,
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            planning=SimpleNamespace(audio_listen="auto", audio_llm=None),
            music=SimpleNamespace(),
            video=SimpleNamespace(),
            mix=SimpleNamespace(),
            prepare=SimpleNamespace(
                whisper_model="small",
                whisper_language="en",
                whisper_multilingual=False,
                whisper_stall_timeout_seconds=120,
            ),
        ),
    )

    transcribe_calls: list[Path] = []
    captured_kwargs: dict[str, Any] = {}

    class _Hook:
        def transcribe_audio(self, *, audio_path: Path, **kwargs: Any) -> Any:
            transcribe_calls.append(audio_path)
            return SimpleNamespace(words=[])

    def _fake_analyze(
        proj: Any, *, apply_tuning: bool = False, mode: Any = None, transcriber: Any = None
    ) -> Any:
        captured_kwargs["transcriber"] = transcriber
        if transcriber is not None:
            transcriber.transcribe(tmp_path / "inputs" / "vocals.wav")
        return proj, fake_analysis

    monkeypatch.setattr(service, "_reusable_analysis", lambda _p: False)
    monkeypatch.setattr(service, "_record_analysis_fingerprint", lambda _p: None)
    monkeypatch.setattr(service, "_set_live_progress_stage", lambda *a, **kw: None)
    monkeypatch.setattr(service.mvd_api, "analyze", _fake_analyze)
    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(execution_hook=_Hook(), pipeline_stage_hook=None),
    )

    op = extensions.OperationContext(
        operation="plan",
        project_id="proj_2",
        ctx=extensions.RequestContext(),
        demo_mode=False,
    )
    res = service._run_analysis_stage(
        "proj_2",
        fake_proj,  # type: ignore[arg-type]
        op,
        {"demo_mode": False},
        apply_tuning=False,
    )
    assert res is fake_analysis
    assert captured_kwargs["transcriber"] is not None
    assert transcribe_calls == [tmp_path / "inputs" / "vocals.wav"]


@pytest.mark.parametrize(
    ("phase", "reusable", "expected_apply_tuning"),
    [
        ("shots", True, False),
        ("shots", False, True),
        ("treatment", True, True),
        ("full", True, True),
    ],
)
def test_run_plan_stages_reuses_cached_analysis_in_shots_phase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    reusable: bool,
    expected_apply_tuning: bool,
) -> None:
    from contextlib import contextmanager

    fake_analysis = Analysis(
        duration=180.0,
        tempo_bpm=108.0,
        beats=[0.0, 0.55],
        bars=[0.0],
        bar_intensity=[0.6],
        vocal_windows=[],
    )
    fake_proj = SimpleNamespace(
        root=tmp_path,
        storage=_StubStorage(),
        config=SimpleNamespace(
            mode=ProjectMode.STANDARD,
            llm=SimpleNamespace(enabled=False),
            inputs=SimpleNamespace(exclusions=[]),
            planning=SimpleNamespace(audio_listen="auto", audio_llm=None),
            music=SimpleNamespace(),
            video=SimpleNamespace(),
            mix=SimpleNamespace(),
        ),
        load_analysis=lambda: fake_analysis,
    )

    @contextmanager
    def _fake_scoped(proj: Any, _op: Any) -> Any:
        yield proj

    seen_apply_tuning: list[bool] = []

    class _StopAfterAnalysis(RuntimeError):
        pass

    def _capture_analysis_stage(
        _pid: str,
        _scoped: Any,
        _op: Any,
        _meta: dict[str, Any],
        *,
        apply_tuning: bool,
        ignore_style_for_reuse: bool = False,
    ) -> Analysis:
        seen_apply_tuning.append(apply_tuning)
        raise _StopAfterAnalysis()

    monkeypatch.setattr(service, "scoped_project", _fake_scoped)
    monkeypatch.setattr(service, "_sync_style_document", lambda *a, **kw: None)
    monkeypatch.setattr(service, "_raise_if_plan_paused", lambda *a, **kw: None)
    monkeypatch.setattr(service, "_ensure_isolated_vocals_for_lipsync", lambda *a, **kw: None)
    monkeypatch.setattr(
        service, "_ensure_transcribed_lyrics_for_vocal_track", lambda *a, **kw: None
    )
    monkeypatch.setattr(service, "_reusable_analysis", lambda _p, **_kw: reusable)
    monkeypatch.setattr(service, "_run_analysis_stage", _capture_analysis_stage)

    op = extensions.OperationContext(
        operation="plan",
        project_id="proj_phase2",
        ctx=extensions.RequestContext(),
        demo_mode=False,
    )
    meta = {
        "demo_mode": False,
        "music_style": "indie rock",
        "director_guidance": "",
    }
    with pytest.raises(_StopAfterAnalysis):
        service._run_plan_stages(
            "proj_phase2",
            fake_proj,  # type: ignore[arg-type]
            op,
            meta,
            apply_tuning=True,
            effective_style=next(iter(service.VideoStyle)),
            phase=phase,  # type: ignore[arg-type]
        )

    assert seen_apply_tuning == [expected_apply_tuning]


def test_live_progress_updates_emit_host_hook_on_shot_and_comfy_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[tuple[str, dict[str, Any] | None]] = []

    class _Hook:
        def on_live_progress(self, project_id: str, snapshot: dict[str, Any] | None) -> None:
            emitted.append((project_id, snapshot))

    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(
            execution_hook=_Hook(),
            metadata_store=SimpleNamespace(get_project=lambda *_a, **_kw: {"id": "proj_stress"}),
        ),
    )

    with service._track_live_progress(
        "proj_lp", operation="videos", label="Generating clips", total_items=19
    ):
        assert emitted[-1][1] is not None
        assert emitted[-1][1]["completed_items"] == 0

        service._update_comfy_progress(
            "proj_lp",
            service.ComfyProgress(
                prompt_id="prompt_1", state="running", step=4, total_steps=16, percent=25.0
            ),
        )
        assert emitted[-1][1] is not None
        assert emitted[-1][1]["comfy_state"] == "running"
        assert emitted[-1][1]["percent"] == 25.0

        service._update_live_progress_from_event(
            "proj_lp", {"shot_id": "s01", "attempt": 1, "kind": "asset_passed"}
        )
        assert emitted[-1][1] is not None
        assert emitted[-1][1]["completed_items"] == 1
        assert emitted[-1][1]["shot_id"] == "s01"

        service._update_live_progress_from_event(
            "proj_lp", {"shot_id": "s02", "attempt": 1, "kind": "asset_passed"}
        )
        assert emitted[-1][1] is not None
        assert emitted[-1][1]["completed_items"] == 2

    # Exiting _track_live_progress clears the remote progress entry.
    assert emitted[-1] == ("proj_lp", None)


def test_analysis_fingerprint_reusable_across_style_md_update_but_invalidated_by_lyrics(
    tmp_path: Path,
) -> None:
    from mvdirector.config import ProjectConfig
    from mvdirector.project import Project

    proj_dir = tmp_path / "proj_fp"
    (proj_dir / "inputs").mkdir(parents=True, exist_ok=True)
    proj = Project(root=proj_dir, config=ProjectConfig(title="Fingerprint Track"))
    (proj.root / "inputs" / "mix.wav").write_bytes(b"RIFF-audio-bytes")
    (proj.root / "inputs" / "lyrics.txt").write_text("[Verse 1]\nLine one\n", encoding="utf-8")
    proj.config.inputs.mix = "inputs/mix.wav"
    proj.config.inputs.lyrics = "inputs/lyrics.txt"
    proj.config.inputs.style = "inputs/style.md"

    fake_analysis = Analysis(
        duration=120.0,
        tempo_bpm=100.0,
        beats=[0.0, 0.6],
        bars=[0.0],
        bar_intensity=[0.5],
        vocal_windows=[],
    )
    proj.save_analysis(fake_analysis)
    service._record_analysis_fingerprint(proj)

    assert service._reusable_analysis(proj) is True
    assert service._reusable_analysis(proj, ignore_style=True) is True

    # Creating inputs/style.md between Phase 1 and Phase 2 invalidates full fingerprint
    # (for explicit tuning) but keeps audio_fingerprint reusable for Phase 2 ("shots").
    (proj.root / "inputs" / "style.md").write_text(
        "# Music Style\ncinematic contemporary\n", encoding="utf-8"
    )
    assert service._reusable_analysis(proj, ignore_style=False) is False
    assert service._reusable_analysis(proj, ignore_style=True) is True

    # Changing lyrics MUST invalidate both fingerprints.
    (proj.root / "inputs" / "lyrics.txt").write_text(
        "[Verse 1]\nChanged lyrics\n", encoding="utf-8"
    )
    assert service._reusable_analysis(proj, ignore_style=True) is False


def test_analysis_fingerprint_ignores_video_dimensions_but_tracks_fps(tmp_path: Path) -> None:
    from mvdirector.config import ProjectConfig
    from mvdirector.project import Project

    proj_dir = tmp_path / "proj_dims"
    (proj_dir / "inputs").mkdir(parents=True, exist_ok=True)
    proj = Project(root=proj_dir, config=ProjectConfig(title="Dims Track"))
    (proj.root / "inputs" / "mix.wav").write_bytes(b"RIFF-audio-bytes")
    proj.config.inputs.mix = "inputs/mix.wav"

    fake_analysis = Analysis(
        duration=120.0,
        tempo_bpm=100.0,
        beats=[0.0, 0.6],
        bars=[0.0],
        bar_intensity=[0.5],
        vocal_windows=[],
    )
    proj.save_analysis(fake_analysis)
    service._record_analysis_fingerprint(proj)

    # Cloud scoper or user overrides to pixel dimensions never affect audio DSP analysis.
    proj.config.video.draft_width = 960
    proj.config.video.draft_height = 544
    proj.config.video.width = 1920
    proj.config.video.height = 1080
    assert service._reusable_analysis(proj) is True
    assert service._reusable_analysis(proj, ignore_style=True) is True

    # fps feeds the scored cutter's frame snapping, so it MUST still invalidate the cache.
    original_fps = proj.config.video.fps
    proj.config.video.fps = original_fps + 6
    assert service._reusable_analysis(proj, ignore_style=True) is False
    proj.config.video.fps = original_fps
    assert service._reusable_analysis(proj, ignore_style=True) is True

    # Changing beats_per_bar MUST still invalidate the cached analysis.
    proj.config.video.beats_per_bar = 3
    assert service._reusable_analysis(proj, ignore_style=True) is False


def test_live_progress_concurrent_stress_emits_monotonically_without_lock_deadlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import concurrent.futures

    emitted: list[dict[str, Any] | None] = []
    emit_lock = service.threading.Lock()

    class _Hook:
        def on_live_progress(self, _project_id: str, snapshot: dict[str, Any] | None) -> None:
            # Re-entering get_project_progress inside the hook must never deadlock.
            _ = service.get_project_progress("proj_stress")
            with emit_lock:
                emitted.append(snapshot)

    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(
            execution_hook=_Hook(),
            metadata_store=SimpleNamespace(get_project=lambda *_a, **_kw: {"id": "proj_stress"}),
        ),
    )

    with service._track_live_progress(
        "proj_stress", operation="videos", label="Generating clips", total_items=40
    ):

        def _worker(i: int) -> None:
            service._update_comfy_progress(
                "proj_stress",
                service.ComfyProgress(
                    prompt_id=f"p_{i}", state="running", step=i % 16, total_steps=16, percent=50.0
                ),
            )
            service._update_live_progress_from_event(
                "proj_stress", {"shot_id": f"s{i:02d}", "attempt": 1, "kind": "asset_passed"}
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_worker, range(40)))

        snap = service.get_project_progress("proj_stress")
        assert snap.active is True
        assert snap.completed_items == 40

    assert emitted[-1] is None
    completed_values = [s["completed_items"] for s in emitted if s is not None]
    assert max(completed_values) == 40
    # Snapshots must reach the host hook in order: a concurrent emitter may never publish
    # an older completed_items count after a newer one.
    assert completed_values == sorted(completed_values)


def test_live_progress_emit_racing_teardown_never_overwrites_cleared_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ComfyUI-thread emit racing the end of an operation must not resurrect ``active``."""
    import threading

    emitted: list[dict[str, Any] | None] = []
    in_hook = threading.Event()
    release = threading.Event()

    class _Hook:
        def on_live_progress(self, _project_id: str, snapshot: dict[str, Any] | None) -> None:
            if (
                snapshot is not None
                and snapshot.get("comfy_state") == "running"
                and threading.current_thread().name == "comfy-poll"
            ):
                in_hook.set()
                assert release.wait(timeout=5.0)
            emitted.append(snapshot)

    monkeypatch.setattr(
        service,
        "get_extensions",
        lambda: SimpleNamespace(execution_hook=_Hook()),
    )

    tracker = service._track_live_progress(
        "proj_race", operation="videos", label="Generating clips", total_items=2
    )
    tracker.__enter__()

    comfy = threading.Thread(
        name="comfy-poll",
        target=service._update_comfy_progress,
        args=(
            "proj_race",
            service.ComfyProgress(prompt_id="p1", state="running", step=8, total_steps=16),
        ),
    )
    comfy.start()
    assert in_hook.wait(timeout=5.0)

    closer = threading.Thread(target=tracker.__exit__, args=(None, None, None))
    closer.start()
    closer.join(timeout=0.2)  # teardown runs while the ComfyUI emit is still in flight
    release.set()
    comfy.join(timeout=5.0)
    closer.join(timeout=5.0)
    assert not comfy.is_alive() and not closer.is_alive()

    assert emitted[-1] is None, "stale active snapshot overwrote the cleared progress entry"
    assert "proj_race" not in service._LIVE_PROGRESS
