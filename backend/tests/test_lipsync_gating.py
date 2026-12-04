# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""How lip-sync QC gates a take, per backend and per installed mvdirector.

MediaPipe is always advisory. SyncNet is advisory with decoy scoring when mvdirector supports it
(``qc.video.lipsync_decoy_shifts``), and blocks at ``lipsync_min`` on older mvdirector releases.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from mvdirector.config import ProjectConfig

from songfilm_api import service

needs_decoys = pytest.mark.skipif(
    not service.lipsync_decoys_supported(),
    reason="installed mvdirector predates qc.video.lipsync_decoy_shifts",
)
DECOYS = list(service.LIPSYNC_DECOY_SHIFTS)


@pytest.fixture
def no_decoys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Behave like an mvdirector release without decoy scoring, whatever is installed."""
    monkeypatch.setattr(service, "lipsync_decoys_supported", lambda: False)


def _decoy_shifts(config: ProjectConfig) -> list[float]:
    return list(getattr(config.qc.video, "lipsync_decoy_shifts"))  # noqa: B009


# --------------------------------------------------------------------------- without decoys


@pytest.mark.usefixtures("no_decoys")
def test_without_decoys_only_syncnet_blocks() -> None:
    config = ProjectConfig()
    config.qc.lipsync_backend = "mediapipe"
    config.qc.video.lipsync_blocking = True
    service._apply_lipsync_gating(config)
    assert config.qc.video.lipsync_blocking is False

    config.qc.lipsync_backend = "stable_syncnet"
    service._apply_lipsync_gating(config)
    assert config.qc.video.lipsync_blocking is True


@pytest.mark.usefixtures("no_decoys")
def test_without_decoys_syncnet_projects_keep_blocking_at_runtime(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    created = client.post("/api/projects", json={"title": "SyncNet", "demo_mode": False})
    project = service.open_project(created.json()["id"])
    project.config.qc.lipsync_backend = "stable_syncnet"
    project.config.qc.video.lipsync_blocking = False

    with service._apply_studio_runtime_credentials(project, demo_mode=False) as scoped:
        assert scoped.config.qc.lipsync_backend == "stable_syncnet"
        assert scoped.config.qc.video.lipsync_blocking is True
    assert project.config.qc.video.lipsync_blocking is False


# --------------------------------------------------------------------------- with decoys


@needs_decoys
def test_with_decoys_syncnet_is_advisory_and_mediapipe_gets_none() -> None:
    config = ProjectConfig()
    config.qc.lipsync_backend = "stable_syncnet"
    config.qc.video.lipsync_blocking = True
    service._apply_lipsync_gating(config)
    assert config.qc.video.lipsync_blocking is False
    assert _decoy_shifts(config) == DECOYS

    config.qc.lipsync_backend = "mediapipe"
    service._apply_lipsync_gating(config)
    assert config.qc.video.lipsync_blocking is False and _decoy_shifts(config) == []


@needs_decoys
def test_with_decoys_a_saved_shift_list_is_kept() -> None:
    config = ProjectConfig()
    config.qc.lipsync_backend = "stable_syncnet"
    config.qc.video.lipsync_decoy_shifts = [0.8, 1.6]  # type: ignore[attr-defined,unused-ignore]
    service._apply_lipsync_gating(config)
    assert _decoy_shifts(config) == [0.8, 1.6]


@needs_decoys
def test_with_decoys_shifts_inside_a_raised_lag_window_are_left_out() -> None:
    config = ProjectConfig()
    config.qc.lipsync_backend = "stable_syncnet"
    config.qc.video.lipsync_max_lag_seconds = 1.0
    service._apply_lipsync_gating(config)
    assert _decoy_shifts(config) == [1.2, 1.5]
    # The saved project.yaml must still load: mvdirector rejects shifts inside the lag window.
    ProjectConfig.model_validate(config.model_dump(mode="json"))


@needs_decoys
def test_with_decoys_runtime_applies_them_and_restores_the_saved_config(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    created = client.post("/api/projects", json={"title": "Decoys", "demo_mode": False})
    project = service.open_project(created.json()["id"])
    project.config.qc.lipsync_backend = "stable_syncnet"
    project.config.qc.video.lipsync_blocking = True
    project.config.qc.video.lipsync_decoy_shifts = []  # type: ignore[attr-defined,unused-ignore]

    with service._apply_studio_runtime_credentials(project, demo_mode=False) as scoped:
        assert scoped.config.qc.video.lipsync_blocking is False
        assert _decoy_shifts(scoped.config) == DECOYS
    assert project.config.qc.video.lipsync_blocking is True
    assert _decoy_shifts(project.config) == []


@needs_decoys
def test_with_decoys_new_syncnet_projects_save_them(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    created = client.post("/api/projects", json={"title": "New", "demo_mode": False})
    project = service.open_project(created.json()["id"])
    assert project.config.qc.lipsync_backend == "stable_syncnet"
    assert project.config.qc.video.lipsync_blocking is False
    assert _decoy_shifts(project.config) == DECOYS


# --------------------------------------------------------------------------- either way


def test_saved_mediapipe_projects_run_advisory_without_rewriting_their_config(
    client: TestClient,
) -> None:
    created = client.post("/api/projects", json={"title": "Old Blocking", "demo_mode": False})
    assert created.status_code in (200, 201)
    project = service.open_project(created.json()["id"])
    # A project saved before MediaPipe went advisory.
    project.config.qc.lipsync_backend = "mediapipe"
    project.config.qc.video.lipsync_blocking = True

    with service._apply_studio_runtime_credentials(project, demo_mode=False) as scoped:
        assert scoped.config.qc.video.lipsync_blocking is False
    assert project.config.qc.video.lipsync_blocking is True  # restored after the run


@pytest.mark.parametrize(
    ("torch_installed", "expected"), [(True, "stable_syncnet"), (False, "mediapipe")]
)
def test_new_live_projects_default_to_syncnet_when_pytorch_is_installed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, torch_installed: bool, expected: str
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: torch_installed)
    created = client.post("/api/projects", json={"title": "Default", "demo_mode": False})
    assert created.status_code in (200, 201)
    project = service.open_project(created.json()["id"])
    assert project.config.qc.lipsync_backend == expected
    blocks = expected == "stable_syncnet" and not service.lipsync_decoys_supported()
    assert project.config.qc.video.lipsync_blocking is blocks


def test_syncnet_project_without_pytorch_runs_on_mediapipe(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "No Torch", "demo_mode": False})
    project = service.open_project(created.json()["id"])
    project.config.qc.lipsync_backend = "stable_syncnet"
    project.config.qc.video.lipsync_blocking = True

    with service._apply_studio_runtime_credentials(project, demo_mode=False) as scoped:
        assert scoped.config.qc.lipsync_backend == "mediapipe"
        assert scoped.config.qc.video.lipsync_blocking is False
    assert project.config.qc.lipsync_backend == "stable_syncnet"  # the saved choice is kept
    assert project.config.qc.video.lipsync_blocking is True


def test_going_live_picks_the_default_but_keeps_a_live_projects_choice(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    demo = client.post("/api/projects", json={"title": "Demo", "demo_mode": True}).json()
    live = service.update_project_mode(demo["id"], demo_mode=False, auto_optimize=False)
    assert live.lipsync_backend == "stable_syncnet"

    # A Live project that chose MediaPipe keeps it on later mode updates.
    chosen = service.update_project_mode(
        demo["id"], demo_mode=False, lipsync_backend="mediapipe", auto_optimize=False
    )
    assert chosen.lipsync_backend == "mediapipe"
    again = service.update_project_mode(demo["id"], demo_mode=False, auto_optimize=False)
    assert again.lipsync_backend == "mediapipe"


def test_runtime_credentials_restores_syncnet_compensation_confidence_and_ltx_offset(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    created = client.post("/api/projects", json={"title": "Restore Runtime", "demo_mode": False})
    assert created.status_code == 201
    project = service.open_project(created.json()["id"])
    project.config.qc.lipsync_backend = "stable_syncnet"
    project.config.comfy.workflows["lipsync"] = "ltx_lipsync.bindings.json"
    project.config.video.sync_delay_compensation = False
    project.config.qc.video.lipsync_min_confidence = 0.0
    project.config.video.audio_vae_offset_seconds = 0.0

    with service._apply_studio_runtime_credentials(project, demo_mode=False) as scoped:
        assert scoped.config.video.sync_delay_compensation is True
        assert scoped.config.qc.video.lipsync_min_confidence == pytest.approx(0.2)
        assert scoped.config.video.audio_vae_offset_seconds == pytest.approx(0.046)
        # Runtime-mutated config must remain schema-valid against mvdirector ProjectConfig.
        ProjectConfig.model_validate(scoped.config.model_dump(mode="json"))

    assert project.config.video.sync_delay_compensation is False
    assert project.config.qc.video.lipsync_min_confidence == pytest.approx(0.0)
    assert project.config.video.audio_vae_offset_seconds == pytest.approx(0.0)


def test_runtime_lipsync_preserves_custom_confidence_and_falls_back_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "syncnet_available", lambda: True)
    custom = ProjectConfig()
    custom.qc.lipsync_backend = "stable_syncnet"
    custom.qc.video.lipsync_min_confidence = 0.5
    service._apply_runtime_lipsync_backend(custom)
    assert custom.video.sync_delay_compensation is True
    assert custom.qc.video.lipsync_min_confidence == pytest.approx(0.5)
    ProjectConfig.model_validate(custom.model_dump(mode="json"))

    # Without PyTorch, stable_syncnet falls back to mediapipe and does not enable SyncNet defaults.
    monkeypatch.setattr(service, "syncnet_available", lambda: False)
    fallback = ProjectConfig()
    fallback.qc.lipsync_backend = "stable_syncnet"
    fallback.video.sync_delay_compensation = False
    fallback.qc.video.lipsync_min_confidence = 0.0
    service._apply_runtime_lipsync_backend(fallback)
    assert fallback.qc.lipsync_backend == "mediapipe"
    assert fallback.video.sync_delay_compensation is False
    assert fallback.qc.video.lipsync_min_confidence == pytest.approx(0.0)
    ProjectConfig.model_validate(fallback.model_dump(mode="json"))
