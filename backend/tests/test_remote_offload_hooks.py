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
    monkeypatch.setattr(service, "_reusable_analysis", lambda _p: reusable)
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
