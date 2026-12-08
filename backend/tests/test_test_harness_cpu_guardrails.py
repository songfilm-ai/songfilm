# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit tests for CPU-safety guardrails and optional ML blocking in SongFilm's pytest harness."""

from __future__ import annotations

import importlib.util
import os
import sys

import pytest

# Import tests/conftest directly (pytest loads conftest by module name "conftest").
_CONFTEST = sys.modules["conftest"]


def test_thread_pool_env_vars_capped_for_test_workers() -> None:
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "NUMBA_NUM_THREADS",
        "OPENCV_NUM_THREADS",
        "TORCH_NUM_THREADS",
    ):
        assert os.environ.get(var) == "1", f"{var} should be capped to 1 in tests"
    assert os.environ.get("NUMBA_THREADING_LAYER") == "workqueue"


def test_default_local_xdist_workers_caps_locally_and_respects_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.delenv("CI", raising=False)

    monkeypatch.setattr(os, "cpu_count", lambda: 14)
    assert _CONFTEST._default_local_xdist_workers() == 4

    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert _CONFTEST._default_local_xdist_workers() == 2

    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    assert _CONFTEST._default_local_xdist_workers() == 1

    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "6")
    assert _CONFTEST._default_local_xdist_workers() is None

    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.setenv("CI", "true")
    assert _CONFTEST._default_local_xdist_workers() is None


def test_optional_ml_packages_blocked_by_default() -> None:
    if os.environ.get("MVD_TEST_ALLOW_ML") == "1":
        pytest.skip("MVD_TEST_ALLOW_ML=1 opts out of ML blocking")
    assert importlib.util.find_spec("faster_whisper") is None
    assert importlib.util.find_spec("transformers") is None
