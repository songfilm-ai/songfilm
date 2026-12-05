# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Guard the default unit-test DSP stubs (tests/conftest.py) against silent drift."""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

_REAL_AUDIO = os.environ.get("SONGFILM_TEST_REAL_AUDIO", "").strip().lower() in {
    "1",
    "true",
    "yes",
}


@pytest.fixture
def _skip_if_real_audio(request: pytest.FixtureRequest) -> None:
    if _REAL_AUDIO or request.config.getoption("--real-audio"):
        pytest.skip("stubs are intentionally disabled in real-audio mode")


@pytest.mark.usefixtures("_skip_if_real_audio")
def test_api_audio_qc_uses_stubbed_broadcast_qa(tmp_path: Path) -> None:
    """``mvdirector.api`` imports ``analyze_broadcast_audio`` by name; it must be stubbed too."""
    from mvdirector import api as mvd_api
    from mvdirector.audio import broadcast_qa

    assert mvd_api.analyze_broadcast_audio is broadcast_qa.analyze_broadcast_audio
    wav = tmp_path / "tone.wav"
    sf.write(wav, np.zeros(44100 * 2, dtype=np.float32), 44100)
    started = time.perf_counter()
    report = mvd_api.analyze_broadcast_audio(wav, boundary_times=None, drum_onset_times=[])
    assert time.perf_counter() - started < 0.5
    assert report.integrated_lufs == -14.0


@pytest.mark.usefixtures("_skip_if_real_audio")
def test_detect_beats_stub_handles_degenerate_inputs() -> None:
    from mvdirector.audio import analysis

    assert analysis.detect_beats(np.zeros(0), sr=22050) == (120.0, [])
    bpm, beats = analysis.detect_beats(np.zeros(22050 * 2), sr=22050, hint_bpm=float("nan"))
    assert bpm == 120.0 and beats == [0.0, 0.5, 1.0, 1.5]
    assert analysis.detect_beats(np.zeros(100), sr=0) == (120.0, [])
    assert analysis.detect_beats(np.zeros(22050), sr=22050, hint_bpm=-5.0)[0] == 120.0


def test_numba_cache_isolated_for_xdist_workers() -> None:
    """Under pytest-xdist, each worker must use its own NUMBA_CACHE_DIR."""
    import conftest

    assert conftest._sanitize_xdist_worker_id("gw3") == "gw3"
    assert conftest._sanitize_xdist_worker_id("../gw0/../../etc") == "gw0etc"
    assert conftest._sanitize_xdist_worker_id("///...") == "worker"

    worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
    if not worker:
        return

    import numba

    cache_dir = os.environ.get("NUMBA_CACHE_DIR", "")
    assert cache_dir, "NUMBA_CACHE_DIR must be set under pytest-xdist"
    assert Path(cache_dir).is_dir()
    assert conftest._sanitize_xdist_worker_id(worker) in Path(cache_dir).name
    assert getattr(numba.config, "CACHE_DIR", "") == cache_dir
