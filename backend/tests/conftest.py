# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Shared pytest fixtures for the SongFilm backend tests."""

from __future__ import annotations

import importlib.util
import math
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

# Cap BLAS/Accelerate/OpenMP/Numba/OpenCV/Torch thread pools unconditionally before importing
# NumPy/SciPy/Numba so parallel pytest workers never oversubscribe local or CI runner cores.
for _var in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "NUMBA_NUM_THREADS",
    "OPENCV_NUM_THREADS",
    "TORCH_NUM_THREADS",
):
    os.environ.setdefault(_var, "1")
os.environ.setdefault("NUMBA_THREADING_LAYER", "workqueue")

# Lower scheduling priority on local developer machines so test runs stay responsive for
# interactive apps without slowing down CI runners.
if hasattr(os, "nice") and os.environ.get("CI", "").strip().lower() not in {"1", "true", "yes"}:
    try:
        _nice_delta = 10 - os.nice(0)
        if _nice_delta > 0:
            os.nice(_nice_delta)
    except OSError:
        pass

# Block heavy optional ML/DSP extras during unit tests unless explicitly allowed via
# ``MVD_TEST_ALLOW_ML=1`` or stubbed in ``sys.modules``.
_OPTIONAL_ML_PACKAGES = frozenset(
    {
        "beat_this",
        "blind_rt60",
        "faster_whisper",
        "mosqito",
        "silero_vad",
        "torchcrepe",
        "transformers",
    }
)


class _OptionalMLBlocker:
    """Block imports of heavy optional ML/DSP packages unless explicitly stubbed in sys.modules."""

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        if fullname.split(".", 1)[0] in _OPTIONAL_ML_PACKAGES:
            raise ModuleNotFoundError(f"Blocked optional ML package in tests: {fullname}")
        return None


if os.environ.get("MVD_TEST_ALLOW_ML") != "1":
    if not any(type(f).__name__ == "_OptionalMLBlocker" for f in sys.meta_path):
        sys.meta_path.insert(0, _OptionalMLBlocker())
    if not getattr(importlib.util.find_spec, "_mvd_ml_filtered", False):
        _orig_find_spec = importlib.util.find_spec

        def _filtered_find_spec(name: str, package: str | None = None) -> Any:
            top = name.split(".", 1)[0]
            if top in _OPTIONAL_ML_PACKAGES and name not in sys.modules and top not in sys.modules:
                return None
            return _orig_find_spec(name, package)

        _filtered_find_spec._mvd_ml_filtered = True  # type: ignore[attr-defined]
        importlib.util.find_spec = _filtered_find_spec  # type: ignore[assignment]

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from songfilm_api.config import Settings, set_settings  # noqa: E402
from songfilm_api.db import init_db  # noqa: E402
from songfilm_api.extensions import set_extensions  # noqa: E402
from songfilm_api.main import create_app  # noqa: E402

_NUMBA_WORKER_CACHE_DIR: Path | None = None
_WORKER_ID_DISALLOWED_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _sanitize_xdist_worker_id(worker: str) -> str:
    cleaned = _WORKER_ID_DISALLOWED_RE.sub("", worker)[:32]
    return cleaned or "worker"


def _default_local_xdist_workers() -> int | None:
    """Cap ``pytest -n auto`` locally so full runs leave cores free for interactive apps."""
    if os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS", "").strip():
        return None
    if os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}:
        return None
    cpus = os.cpu_count() or 2
    return max(1, min(4, cpus // 2))


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    del config
    return _default_local_xdist_workers()


def pytest_configure(config: pytest.Config) -> None:
    """Isolate Numba's on-disk cache per pytest-xdist worker.

    Numba writes ``@guvectorize`` wrapper (``guf-*``) and kernel cache files via separate
    non-transactional renames. When xdist workers import/compile ``librosa`` concurrently into
    the shared ``site-packages`` ``__pycache__``, interleaved writes can leave mismatched ABI
    tags on disk and trigger a ``SIGSEGV`` in ``numba/np/ufunc/gufunc.py`` on load/call.
    """
    del config
    global _NUMBA_WORKER_CACHE_DIR
    worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
    if not worker or _NUMBA_WORKER_CACHE_DIR is not None:
        return
    safe_worker = _sanitize_xdist_worker_id(worker)
    cache_dir = Path(tempfile.mkdtemp(prefix=f"songfilm-numba-{safe_worker}-"))
    _NUMBA_WORKER_CACHE_DIR = cache_dir
    os.environ["NUMBA_CACHE_DIR"] = str(cache_dir)
    numba_config = sys.modules.get("numba.core.config")
    if numba_config is not None and hasattr(numba_config, "reload_config"):
        numba_config.reload_config()


def pytest_unconfigure(config: pytest.Config) -> None:
    del config
    global _NUMBA_WORKER_CACHE_DIR
    cache_dir = _NUMBA_WORKER_CACHE_DIR
    _NUMBA_WORKER_CACHE_DIR = None
    if cache_dir is not None:
        shutil.rmtree(cache_dir, ignore_errors=True)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--real-audio",
        action="store_true",
        default=False,
        help="Run real mvdirector audio DSP instead of lightweight unit-test stubs.",
    )


def _use_real_audio_dsp(request: pytest.FixtureRequest) -> bool:
    env_flag = os.environ.get("SONGFILM_TEST_REAL_AUDIO", "").strip().lower()
    return bool(request.config.getoption("--real-audio")) or env_flag in {"1", "true", "yes"}


def _stub_detect_beats(
    samples: np.ndarray,
    sr: int = 22050,
    *,
    hint_bpm: float | None = None,
    **_kwargs: Any,
) -> tuple[float, list[float]]:
    bpm = (
        float(hint_bpm)
        if hint_bpm is not None and math.isfinite(hint_bpm) and hint_bpm > 0.0
        else 120.0
    )
    duration = (len(samples) / float(sr)) if sr > 0 else 0.0
    step = 60.0 / bpm
    count = max(0, int(duration / step))
    return bpm, [round(i * step, 3) for i in range(count)]


@pytest.fixture(autouse=True)
def _stub_comfy_probe_by_default() -> Iterator[None]:
    """Avoid 6s HTTP retry sleeps when tests hit an unreachable ComfyUI server."""
    from mvdirector import setup as mvd_setup
    from mvdirector.comfy.client import ComfyClient

    original_probe = mvd_setup.probe_comfy
    original_init = ComfyClient.__init__

    def _fast_probe(base_url: str, *_args: Any, **_kwargs: Any) -> Any:
        return mvd_setup.ComfyProbe(
            url=str(base_url),
            reachable=False,
            error="ComfyUI probe stubbed in unit tests",
        )

    def _fast_comfy_init(self: Any, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("sleep", lambda _seconds: None)
        original_init(self, *args, **kwargs)

    mvd_setup.probe_comfy = _fast_probe  # type: ignore[assignment]
    ComfyClient.__init__ = _fast_comfy_init  # type: ignore[method-assign]
    try:
        yield
    finally:
        mvd_setup.probe_comfy = original_probe  # type: ignore[assignment]
        ComfyClient.__init__ = original_init  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def _stub_heavy_audio_dsp_by_default(request: pytest.FixtureRequest) -> Iterator[None]:
    """Stub expensive mvdirector audio DSP (HPSS, beat tracking, STFT/chroma, BS.1770) by default.

    Pass ``--real-audio`` or set ``SONGFILM_TEST_REAL_AUDIO=1`` (used by the nightly real-audio
    workflow) to execute the full DSP pipeline.
    """
    if _use_real_audio_dsp(request):
        yield
        return

    from mvdirector import api as mvd_api
    from mvdirector.audio import (
        analysis as mvd_analysis,
    )
    from mvdirector.audio import (
        blind_gut as mvd_blind_gut,
    )
    from mvdirector.audio import (
        broadcast_qa as mvd_broadcast_qa,
    )
    from mvdirector.audio import (
        cues as mvd_cues,
    )
    from mvdirector.audio import (
        cut_features as mvd_cut_features,
    )
    from mvdirector.audio import (
        downbeats as mvd_downbeats,
    )
    from mvdirector.audio import (
        harmony as mvd_harmony,
    )
    from mvdirector.audio import (
        mix_analysis as mvd_mix_analysis,
    )
    from mvdirector.audio import (
        stem_autopsy as mvd_stem_autopsy,
    )
    from mvdirector.models import (
        AudioCues,
        BlindGutProfile,
        CutFeatures,
        MusicalFeatures,
        StemAutopsyReport,
    )

    patches: list[tuple[Any, str, Any]] = []

    def _swap(module: Any, attr: str, replacement: Any) -> None:
        # Fail loudly if mvdirector renames/moves a hook: a silently skipped stub would
        # quietly put the full DSP pipeline back into every unit test.
        if not hasattr(module, attr):
            raise AttributeError(
                f"audio DSP stub target {module.__name__}.{attr} no longer exists; "
                "update tests/conftest.py"
            )
        patches.append((module, attr, getattr(module, attr)))
        setattr(module, attr, replacement)

    def _stub_musical_features(*_args: Any, **_kwargs: Any) -> MusicalFeatures:
        return MusicalFeatures(
            key="A minor",
            mode="minor",
            camelot="8A",
            brightness="balanced",
            percussiveness="rhythmic",
            dynamic_range="moderate",
            summary="Stubbed musical features for unit tests",
        )

    def _stub_stem_autopsy(*_args: Any, **kwargs: Any) -> StemAutopsyReport:
        return StemAutopsyReport(
            track_id=str(kwargs.get("track_id", "")),
            bpm=float(kwargs.get("bpm", 120.0)),
            target_fps=int(kwargs.get("target_fps", 24)),
        )

    def _stub_broadcast_qa(*_args: Any, **_kwargs: Any) -> Any:
        return mvd_broadcast_qa.BroadcastAudioReport(
            integrated_lufs=-14.0,
            true_peak_dbtp=-1.0,
            splice_clicks=[],
        )

    def _stub_beat_chroma(
        _samples: np.ndarray, _sr: int, beats: Sequence[float]
    ) -> tuple[np.ndarray, np.ndarray]:
        n = len(beats)
        return np.zeros((12, n), dtype=np.float32), np.zeros(n, dtype=np.float32)

    _swap(mvd_analysis, "detect_beats", _stub_detect_beats)
    _swap(mvd_mix_analysis, "detect_beats", _stub_detect_beats)
    _swap(mvd_analysis, "analyze_musical_features", _stub_musical_features)
    _swap(mvd_stem_autopsy, "analyze_stem_autopsy", _stub_stem_autopsy)
    _swap(mvd_broadcast_qa, "analyze_broadcast_audio", _stub_broadcast_qa)
    # ``mvdirector.api`` binds this name at import (``from ... import analyze_broadcast_audio``),
    # so ``api.audio_qc`` (Studio audio QC + polish before/after) needs its own patch.
    _swap(mvd_api, "analyze_broadcast_audio", _stub_broadcast_qa)
    _swap(mvd_blind_gut, "analyze_blind_gut", lambda *_a, **_kw: BlindGutProfile())
    _swap(mvd_cues, "detect_audio_cues", lambda *_a, **_kw: AudioCues())
    _swap(mvd_mix_analysis, "detect_audio_cues", lambda *_a, **_kw: AudioCues())
    _swap(mvd_cut_features, "compute_cut_features", lambda *_a, **_kw: CutFeatures())
    _swap(mvd_harmony, "beat_chroma", _stub_beat_chroma)
    _swap(mvd_downbeats, "measure_cues", lambda *_a, **_kw: {})

    try:
        yield
    finally:
        for module, attr, original in reversed(patches):
            setattr(module, attr, original)


@pytest.fixture(autouse=True)
def _no_syncnet_by_default() -> Iterator[None]:
    """Pin PyTorch as unavailable so lip-sync defaults match CI whatever is installed locally.

    Tests of the SyncNet default patch ``service.syncnet_available`` back to True. This restores
    the attribute itself instead of requesting ``monkeypatch``: an autouse fixture that requests
    it would set it up before ``client`` and so undo every test's patches after ``client``'s
    teardown, which still calls into some of them.
    """
    from songfilm_api import service

    original = service.syncnet_available
    service.syncnet_available = lambda: False  # type: ignore[assignment]
    try:
        yield
    finally:
        service.syncnet_available = original  # type: ignore[assignment]


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(data_dir=tmp_path / "songfilm_data")
    set_settings(settings)
    set_extensions(None)
    init_db()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    set_extensions(None)
    set_settings(None)
