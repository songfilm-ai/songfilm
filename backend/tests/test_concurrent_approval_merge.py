# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regression tests verifying concurrent shot approvals are preserved across renders."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from songfilm_api import service
from songfilm_api.service import _save_project_meta, get_project_row


def _wav_bytes(duration_s: float = 6.0, sr: int = 22050) -> bytes:
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False, dtype=np.float32)
    wave = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, wave, sr, format="WAV")
    return buf.getvalue()


def test_regenerate_batch_preserves_concurrent_approval_on_unrelated_shot(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Approving Shot B while Shot A regenerates must survive batch completion."""
    created = client.post(
        "/api/projects",
        json={
            "title": "Concurrent Merge Track",
            "music_style": "Ambient electronic",
            "director_guidance": "Minimal geometric stage lighting",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])

    prep = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(6.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    shots = [str(s["id"]) for s in planned.json()["manifest"]["shots"]]
    assert len(shots) >= 2
    shot_a, shot_b = shots[0], shots[1]

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills = client.post(f"/api/projects/{pid}/stills/generate", json={"draft": True})
    assert stills.status_code == 200, stills.text

    # Simulate an out-of-band concurrent approval of Shot B occurring mid-generation of Shot A
    orig_generate = service.mvd_api.generate

    def _generate_with_concurrent_approval(*args: Any, **kwargs: Any) -> Any:
        proj_arg = args[0] if args else service.open_project(pid)
        service._mark_stills_reviewer_approved(proj_arg, [shot_b])
        row = get_project_row(pid)
        updated_approvals = dict(row["still_approvals"])
        updated_approvals[shot_b] = "approved"
        _save_project_meta(pid, still_approvals=updated_approvals)
        return orig_generate(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "generate", _generate_with_concurrent_approval)

    res = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={"target": "still", "shot_ids": [shot_a]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    # Shot A resets to pending for review, while Shot B's concurrent approval MUST survive!
    assert body["still_approvals"][shot_a] == "pending"
    assert body["still_approvals"][shot_b] == "approved"


def test_fast_patch_reject_persists_escalated_shot_types(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fast-patch rejection must forward newly escalated ShotTypes to merge_shot_updates."""
    created = client.post(
        "/api/projects",
        json={
            "title": "Escalated Patch Track",
            "music_style": "Ambient synth",
            "director_guidance": "Minimal geometric studio lighting",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])

    prep = client.post(
        f"/api/projects/{pid}/prepare",
        files={"file": ("track.wav", _wav_bytes(6.0), "audio/wav")},
    )
    assert prep.status_code == 200, prep.text
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    shots = [str(s["id"]) for s in planned.json()["manifest"]["shots"]]
    shot_a = shots[0]

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    stills_res = client.post(f"/api/projects/{pid}/stills/generate", json={"draft": True})
    assert stills_res.status_code == 200

    # Attach a stub patch_shots to LocalStateStore so service enters the fast-patch branch,
    # while still persisting via the fallback path (returning False, None) and recording args.
    from mvdirector.store import LocalStateStore

    seen_escalated: list[list[str]] = []

    def _spy_patch_shots(
        self: Any,
        shot_field_updates: Any,
        *,
        total_generations_delta: int = 0,
        refresh_reviews_for: Any = None,
        add_escalated_types: Any = None,
        config: Any = None,
        return_manifest: bool = True,
    ) -> tuple[bool, Any]:
        del self, shot_field_updates, total_generations_delta, refresh_reviews_for, config
        del return_manifest
        if add_escalated_types:
            seen_escalated.append(list(add_escalated_types))
        return False, None

    monkeypatch.setattr(LocalStateStore, "patch_shots", _spy_patch_shots, raising=False)

    # Reject without regenerating immediately so escalated_types can be inspected directly.
    rej = client.post(
        f"/api/projects/{pid}/stills/{shot_a}/review",
        json={"decision": "reject", "note": "Need wider framing", "regenerate_now": False},
    )
    assert rej.status_code == 200, rej.text
    detail = rej.json()
    shot_type = detail["manifest"]["shots"][0]["type"]
    assert shot_type in detail["manifest"]["escalated_types"]
    import inspect

    from mvdirector.project import Project

    if "add_escalated_types" in inspect.signature(Project.merge_shot_updates).parameters:
        assert seen_escalated == [[shot_type]]

    # Fast-patch rejection must also preserve human-review prompt-outcome telemetry.
    proj = service.open_project(pid)
    outcomes_path = proj.root / "assets" / "prompt_outcomes.jsonl"
    assert outcomes_path.is_file()
    lines = [ln for ln in outcomes_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(f'"shot_id":"{shot_a}"' in ln and '"rejected"' in ln for ln in lines)


def test_shot_aware_progress_wrapper_forwards_asset_kind_and_pool_limit() -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    from mvdirector.config import ProjectConfig

    lease_calls: list[tuple[str, str]] = []
    limit_calls: list[tuple[str, str]] = []

    class _InnerProvider:
        @contextmanager
        def lease(self, _project: Any) -> Any:
            yield object()

        @contextmanager
        def lease_for_shot(
            self,
            _project: Any,
            *,
            shot_id: str,
            profile_id: str | None = None,
            vram_class: str = "",
            asset_kind: str = "",
        ) -> Any:
            del profile_id, vram_class
            lease_calls.append((shot_id, asset_kind))
            yield object()

        def shot_pool_limit(self, shot_id: str, asset_kind: str = "") -> tuple[str, int] | None:
            limit_calls.append((shot_id, asset_kind))
            return ("batch:0", 2)

    wrapped = service._wrap_progress_comfy_provider("proj-1", _InnerProvider())  # type: ignore[arg-type]
    assert isinstance(wrapped, service._ShotAwareProgressTrackingComfyProvider)
    fake_proj = SimpleNamespace(config=ProjectConfig())
    with wrapped.lease_for_shot(fake_proj, shot_id="s001", asset_kind="still"):  # type: ignore[arg-type]
        pass
    assert lease_calls == [("s001", "still")]
    assert wrapped.shot_pool_limit("s001", asset_kind="video") == ("batch:0", 2)
    assert limit_calls == [("s001", "video")]


def test_merge_project_approvals_or_save_forwards_prompts_approved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []

    class _FakeMetaStore:
        def merge_project_approvals(
            self,
            project_id: str,
            *,
            still_updates: Any = None,
            video_updates: Any = None,
            extra_fields: Any = None,
            ctx: Any = None,
        ) -> None:
            captured.append(
                {
                    "project_id": project_id,
                    "still_updates": still_updates,
                    "video_updates": video_updates,
                    "extra_fields": extra_fields,
                    "ctx": ctx,
                }
            )

    orig_ext = service.get_extensions()
    monkeypatch.setattr(orig_ext, "metadata_store", _FakeMetaStore())
    service._merge_project_approvals_or_save(
        "proj-1",
        stage="prompts_review",
        prompts_approved=False,
        video_prompts_approved=False,
        still_updates={"s001": "pending"},
    )
    assert len(captured) == 1
    assert captured[0]["extra_fields"] == {
        "stage": "prompts_review",
        "prompts_approved": False,
        "video_prompts_approved": False,
    }


def test_shot_only_progress_wrapper_does_not_claim_lease_for_profile() -> None:
    """A shot-only provider must not inherit lease_for_profile when inner does not implement it."""
    from contextlib import contextmanager

    class _ShotOnlyProvider:
        @contextmanager
        def lease(self, _project: Any) -> Any:
            yield object()

        @contextmanager
        def lease_for_shot(self, _project: Any, *, shot_id: str, **_kwargs: Any) -> Any:
            del shot_id
            yield object()

    class _ShotAndProfileProvider(_ShotOnlyProvider):
        @contextmanager
        def lease_for_profile(self, _project: Any, *, profile_id: str, vram_class: str) -> Any:
            del profile_id, vram_class
            yield object()

    wrapped_shot_only = service._wrap_progress_comfy_provider("p1", _ShotOnlyProvider())  # type: ignore[arg-type]
    assert callable(getattr(wrapped_shot_only, "lease_for_shot", None))
    assert not hasattr(wrapped_shot_only, "lease_for_profile")

    wrapped_both = service._wrap_progress_comfy_provider("p1", _ShotAndProfileProvider())  # type: ignore[arg-type]
    assert callable(getattr(wrapped_both, "lease_for_shot", None))
    assert callable(getattr(wrapped_both, "lease_for_profile", None))


def test_regenerate_video_batch_preserves_concurrent_still_approval_on_target_shot(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Video-only batch regen must never revert a concurrent still approval on the target shot."""
    created = client.post(
        "/api/projects",
        json={
            "title": "Video Batch Still Approval Preservation",
            "music_style": "Instrumental synth",
            "director_guidance": "Abstract monochrome prisms",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])

    assert (
        client.post(
            f"/api/projects/{pid}/prepare",
            files={"file": ("track.wav", _wav_bytes(6.0), "audio/wav")},
        ).status_code
        == 200
    )
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    shots = [str(s["id"]) for s in planned.json()["manifest"]["shots"]]
    shot_a = shots[0]

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert (
        client.post(f"/api/projects/{pid}/stills/generate", json={"draft": True}).status_code == 200
    )
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    assert (
        client.post(f"/api/projects/{pid}/videos/generate", json={"draft": True}).status_code == 200
    )

    # Set shot_a's still_approvals to pending, then approve it concurrently mid-video-regen.
    row0 = get_project_row(pid)
    still_map = dict(row0["still_approvals"])
    still_map[shot_a] = "pending"
    _save_project_meta(pid, still_approvals=still_map)

    orig_generate = service.mvd_api.generate

    def _generate_with_concurrent_still_approve(*args: Any, **kwargs: Any) -> Any:
        cur = get_project_row(pid)
        upd = dict(cur["still_approvals"])
        upd[shot_a] = "approved"
        _save_project_meta(pid, still_approvals=upd)
        return orig_generate(*args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "generate", _generate_with_concurrent_still_approve)
    res = client.post(
        f"/api/projects/{pid}/shots/regenerate",
        json={"target": "video", "shot_ids": [shot_a]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["video_approvals"][shot_a] == "pending"
    # Concurrent still approval on shot_a MUST NOT be reverted back to stale "pending"!
    assert body["still_approvals"][shot_a] == "approved"


def test_push_cancelled_shot_storage_uses_targeted_push_paths_only(tmp_path: Any) -> None:
    """Cancel storage sync must push only target shot attempts when push_paths is available."""
    from mvdirector import api as mvd_api
    from mvdirector.models import (
        AssetState,
        AssetStatus,
        Attempt,
        AudioSlice,
        Manifest,
        RetryStrategy,
        Shot,
        ShotType,
    )
    from mvdirector.project import Project

    mvd_api.init_project(tmp_path)
    proj = Project.open(tmp_path)
    proj.save_manifest(
        Manifest(
            title="Cancel Push Test",
            duration=8.0,
            fps=24,
            shots=[
                Shot(
                    id="s001",
                    index=0,
                    start=0.0,
                    end=4.0,
                    audio_slice=AudioSlice(
                        path="assets/audio_slices/s001.wav",
                        start=0.0,
                        end=4.0,
                        head_handle=0.0,
                    ),
                    num_frames=97,
                    type=ShotType.PERFORMANCE,
                    section="Verse",
                    intensity=0.5,
                    still=AssetState(
                        status=AssetStatus.PASSED,
                        selected_attempt=1,
                        attempts=[
                            Attempt(
                                number=1,
                                strategy=RetryStrategy.INITIAL,
                                seed=1,
                                prompt="p",
                                path="assets/stills/s001_a01.png",
                            )
                        ],
                    ),
                )
            ],
        )
    )

    class _TargetedStorage:
        def __init__(self) -> None:
            self.targeted: list[list[str]] = []
            self.full_pushes = 0

        def pull(self) -> None:
            return None

        def push(self) -> None:
            self.full_pushes += 1

        def push_paths(self, paths: list[str]) -> bool:
            self.targeted.append(list(paths))
            return True

    st = _TargetedStorage()
    scoped = Project.open(tmp_path, storage=st)
    service._push_cancelled_shot_storage(scoped, "s001")
    assert st.targeted == [["assets/stills/s001_a01.png"]]
    assert st.full_pushes == 0


def test_scoped_generate_stills_does_not_reset_concurrent_attempt_on_untargeted_shot(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scoped generate_project_stills(shot_ids=[A]) must not reset shot B's concurrent approval."""
    from mvdirector.models import Attempt, RetryStrategy

    created = client.post(
        "/api/projects",
        json={
            "title": "Scoped Still Parallel Approval Test",
            "music_style": "Ambient electronic",
            "director_guidance": "Minimal monochrome architectural shadows",
            "demo_mode": True,
        },
    )
    assert created.status_code == 201, created.text
    pid = str(created.json()["id"])

    assert (
        client.post(
            f"/api/projects/{pid}/prepare",
            files={"file": ("track.wav", _wav_bytes(6.0), "audio/wav")},
        ).status_code
        == 200
    )
    planned = client.post(f"/api/projects/{pid}/plan", json={})
    assert planned.status_code == 200, planned.text
    shots = [str(s["id"]) for s in planned.json()["manifest"]["shots"]]
    assert len(shots) >= 2
    shot_a, shot_b = shots[0], shots[1]

    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    # Generate shot_b first, leaving shot_a pending.
    assert (
        client.post(
            f"/api/projects/{pid}/stills/generate",
            json={"shot_ids": [shot_b], "draft": True},
        ).status_code
        == 200
    )

    orig_generate = service.mvd_api.generate

    def _generate_a_while_b_updates_and_approves(project: Any, *args: Any, **kwargs: Any) -> Any:
        # Simulate parallel Worker B adding a new attempt on shot_b and user approving shot_b!
        with project.edit_manifest() as m:
            sb = m.shot(shot_b)
            sb.still.attempts.append(
                Attempt(
                    number=len(sb.still.attempts) + 1,
                    strategy=RetryStrategy.NEW_SEED,
                    seed=777,
                    prompt="concurrent sibling attempt",
                    path=f"assets/stills/{shot_b}_a99.png",
                )
            )
            service._stamp_asset_approval_metadata(sb.still, sb.type)
        row = get_project_row(pid)
        upd = dict(row["still_approvals"])
        upd[shot_b] = "approved"
        _save_project_meta(pid, still_approvals=upd)
        return orig_generate(project, *args, **kwargs)

    monkeypatch.setattr(service.mvd_api, "generate", _generate_a_while_b_updates_and_approves)
    res = client.post(
        f"/api/projects/{pid}/stills/generate",
        json={"shot_ids": [shot_a], "draft": True},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["still_approvals"][shot_a] == "pending"
    # Untargeted shot_b's approval MUST survive even though shot_b gained a new attempt mid-run!
    assert body["still_approvals"][shot_b] == "approved"


def test_fast_reject_shot_in_manifest_wraps_validation_errors_as_mvd_error(tmp_path: Path) -> None:
    """Fast-patch reject must raise MVDError (HTTP 400), never raw KeyError/ValueError (500)."""
    from mvdirector import api as mvd_api
    from mvdirector.errors import MVDError
    from mvdirector.models import AssetKind, AudioSlice, Manifest, Shot, ShotType

    proj_root = tmp_path / "fast_reject_err"
    mvd_api.init_project(proj_root)
    proj = mvd_api.open_project(proj_root)
    manifest = Manifest(
        title="Fast Reject Validation",
        duration=4.0,
        fps=24,
        shots=[
            Shot(
                id="s001",
                index=0,
                start=0.0,
                end=4.0,
                audio_slice=AudioSlice(
                    path="assets/audio_slices/s001.wav",
                    start=0.0,
                    end=4.0,
                    head_handle=0.0,
                ),
                num_frames=97,
                type=ShotType.BROLL,
                section="Verse",
                intensity=0.5,
            )
        ],
    )

    with pytest.raises(MVDError):
        service._fast_reject_shot_in_manifest(
            proj, manifest, "s001", "invalid\x00note", AssetKind.STILL, attempts=2
        )
    with pytest.raises(MVDError):
        service._fast_reject_shot_in_manifest(
            proj, manifest, "s999", "missing shot", AssetKind.STILL, attempts=2
        )
