# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""An assembled cut knows which clip selection it was built from and reports when it is stale."""

from __future__ import annotations

import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from songfilm_api import service


def _assembled_demo_project(client: TestClient) -> str:
    created = client.post("/api/projects", json={"title": "Stale Cut", "demo_mode": True})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/prompts/approve").status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/stills/approve-all").status_code == 200
    assert client.post(f"/api/projects/{pid}/video-prompts/approve").status_code == 200
    gen = client.post(f"/api/projects/{pid}/videos/generate", json={"draft": True})
    assert gen.status_code == 200, gen.text
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200
    assembled = client.post(f"/api/projects/{pid}/assemble", json={"force": False, "draft": True})
    assert assembled.status_code == 200, assembled.text
    body = assembled.json()
    assert body["assembled_video_path"]
    assert body["assembled_video_version"]
    assert body["assembled_video_stale"] is False
    assert body["assembled_stale_shot_ids"] == []
    return pid


def test_take_redo_and_promote_back_toggles_staleness_via_http(client: TestClient) -> None:
    """Black-box HTTP flow: clip redo marks stale, promoting original take back clears it."""
    pid = _assembled_demo_project(client)
    initial = client.get(f"/api/projects/{pid}").json()
    first_version = initial["assembled_video_version"]
    target_shot = initial["manifest"]["shots"][0]
    shot_id = target_shot["id"]
    original_attempt = target_shot["video"]["selected_attempt"]
    assert original_attempt == 1

    # Redo the shot via HTTP review endpoint (generates take #2 and selects it).
    redo = client.post(
        f"/api/projects/{pid}/videos/{shot_id}/review",
        json={
            "decision": "reject",
            "note": "Try alternate framing",
            "regenerate_now": True,
            "draft": True,
        },
    )
    assert redo.status_code == 200, redo.text
    after_redo = redo.json()
    assert after_redo["assembled_video_stale"] is True
    assert after_redo["assembled_stale_shot_ids"] == [shot_id]
    # Cache key stays pinned to the cut, not bumped by project updated_at.
    assert after_redo["assembled_video_version"] == first_version

    redone_shot = next(s for s in after_redo["manifest"]["shots"] if s["id"] == shot_id)
    new_attempt = redone_shot["video"]["selected_attempt"]
    assert new_attempt != original_attempt

    # Promote the original take back via HTTP: the assembled cut matches again!
    promote_back = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/takes/choose",
        json={"kind": "video", "attempt": original_attempt},
    )
    assert promote_back.status_code == 200, promote_back.text
    assert promote_back.json()["assembled_video_stale"] is False
    assert promote_back.json()["assembled_stale_shot_ids"] == []
    assert promote_back.json()["assembled_video_version"] == first_version

    # Promote the newer take again: stale flag returns.
    promote_new = client.post(
        f"/api/projects/{pid}/shots/{shot_id}/takes/choose",
        json={"kind": "video", "attempt": new_attempt},
    )
    assert promote_new.status_code == 200, promote_new.text
    assert promote_new.json()["assembled_video_stale"] is True
    assert promote_new.json()["assembled_stale_shot_ids"] == [shot_id]
    assert promote_new.json()["assembled_video_version"] == first_version

    # Approve and rebuild via HTTP: staleness clears and version advances.
    assert client.post(f"/api/projects/{pid}/videos/approve-all").status_code == 200
    rebuilt = client.post(f"/api/projects/{pid}/assemble", json={"force": False, "draft": True})
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["assembled_video_stale"] is False
    assert rebuilt.json()["assembled_stale_shot_ids"] == []
    assert rebuilt.json()["assembled_video_version"] != first_version


def test_selection_change_after_assembly_marks_cut_stale_until_rebuilt(
    client: TestClient,
) -> None:
    pid = _assembled_demo_project(client)
    first_version = client.get(f"/api/projects/{pid}").json()["assembled_video_version"]

    project = service.open_project(pid)
    with project.edit_manifest() as manifest:
        target = manifest.shots[1]
        target.transition_in = "flash" if target.transition_in != "flash" else "cut"
        changed_id = target.id

    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["assembled_video_stale"] is True
    assert detail["assembled_stale_shot_ids"] == [changed_id]
    assert detail["assembled_video_version"] == first_version

    rebuilt = client.post(f"/api/projects/{pid}/assemble", json={"force": True, "draft": True})
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["assembled_video_stale"] is False
    assert rebuilt.json()["assembled_video_version"] != first_version


def test_missing_sidecar_falls_back_to_live_file_version_and_never_flags_stale(
    client: TestClient,
) -> None:
    """Legacy/MIX cuts without a sidecar still get live mtime/size cache-busting."""
    pid = _assembled_demo_project(client)
    project = service.open_project(pid)
    rel = client.get(f"/api/projects/{pid}").json()["assembled_video_path"]
    service._assembly_selection_sidecar(project, rel).unlink()

    detail = client.get(f"/api/projects/{pid}").json()
    fallback_version = detail["assembled_video_version"]
    assert isinstance(fallback_version, str) and "-" in fallback_version
    assert "~" not in fallback_version
    assert detail["assembled_video_stale"] is False
    assert detail["assembled_stale_shot_ids"] == []

    # An in-place post-pass rewrite without a sidecar still busts the cache key.
    out = project.path(rel)
    out.write_bytes(out.read_bytes() + b"\0")
    st = out.stat()
    os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    after = client.get(f"/api/projects/{pid}").json()
    assert after["assembled_video_version"] != fallback_version
    assert after["assembled_video_stale"] is False

    # When both local MP4 and sidecar are absent, version is None and not stale.
    out.unlink()
    missing = client.get(f"/api/projects/{pid}").json()
    assert missing["assembled_video_version"] is None
    assert missing["assembled_video_stale"] is False


def test_in_place_post_pass_rewrite_changes_the_cache_key(client: TestClient) -> None:
    """A post-pass that rewrites the MP4 in place (captions, watermark) must bust the cache."""
    pid = _assembled_demo_project(client)
    detail = client.get(f"/api/projects/{pid}").json()
    before = detail["assembled_video_version"]
    out = service.open_project(pid).path(detail["assembled_video_path"])
    out.write_bytes(out.read_bytes() + b"\0")
    st = out.stat()
    os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    after = client.get(f"/api/projects/{pid}").json()
    assert after["assembled_video_version"] != before
    assert after["assembled_video_stale"] is False


def test_cold_remote_workspace_pulls_sidecar_and_handles_missing_remote(
    client: TestClient,
) -> None:
    """Cold remote workspaces pull missing sidecars via storage.pull_file without crashing."""
    pid = _assembled_demo_project(client)
    detail = client.get(f"/api/projects/{pid}").json()
    rel = detail["assembled_video_path"]
    project = service.open_project(pid)
    sidecar = service._assembly_selection_sidecar(project, rel)
    saved_sidecar_bytes = sidecar.read_bytes()
    saved_assembled_at = json.loads(saved_sidecar_bytes.decode("utf-8"))["assembled_at"]

    # Mutate one shot so staleness should be True once the sidecar is pulled back.
    with project.edit_manifest() as manifest:
        changed_id = manifest.shots[0].id
        manifest.shots[0].transition_in = (
            "flash" if manifest.shots[0].transition_in != "flash" else "cut"
        )

    # Simulate a cold workspace where neither sidecar nor MP4 is cached locally.
    sidecar.unlink()
    project.path(rel).unlink()

    pulled: list[str] = []

    class _RemoteStorage:
        def pull_file(self, rel_path: str) -> None:
            pulled.append(rel_path)
            target = project.path(rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(saved_sidecar_bytes)

    project.storage = _RemoteStorage()  # type: ignore[assignment]
    version, stale, stale_ids = service._assembled_cut_staleness(
        project, rel, project.load_manifest()
    )
    assert len(pulled) == 1 and pulled[0].endswith(".selection.json")
    assert version == saved_assembled_at
    assert stale is True
    assert stale_ids == [changed_id]

    # When remote storage has no sidecar (raises error), fail closed without crashing.
    sidecar.unlink()

    class _MissingRemoteStorage:
        def pull_file(self, rel_path: str) -> None:
            raise FileNotFoundError(rel_path)

    project.storage = _MissingRemoteStorage()  # type: ignore[assignment]
    version2, stale2, stale_ids2 = service._assembled_cut_staleness(
        project, rel, project.load_manifest()
    )
    assert version2 is None
    assert stale2 is False
    assert stale_ids2 == []


def test_toctou_manifest_snapshot_captured_right_before_assembly(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sidecar snapshots manifest inside render claim right before assemble runs."""
    pid = _assembled_demo_project(client)
    project = service.open_project(pid)
    shot0_id = project.load_manifest().shots[0].id
    shot1_id = project.load_manifest().shots[1].id

    real_run = service._run_assemble_with_remote_hook

    def _mutate_during_assemble(
        project_id: str, scoped: Any, assemble_kwargs: Any, *, demo_mode: bool
    ) -> Path:
        out = real_run(project_id, scoped, assemble_kwargs, demo_mode=demo_mode)
        # Simulate a concurrent edit that landed while assembly was encoding shot1's old state.
        with project.edit_manifest() as m:
            m.shot(shot1_id).transition_in = (
                "flash" if m.shot(shot1_id).transition_in != "flash" else "cut"
            )
        return out

    # Mutating BEFORE scoped.load_manifest() runs inside _claim_render_targets:
    # Wrap scoped_project to mutate before the body executes, simulating a race between
    # lock_provider release and entering _claim_render_targets / scoped_project.
    real_scoped = service.scoped_project

    from contextlib import contextmanager

    @contextmanager
    def _racing_scoped(proj: Any, op: Any) -> Any:
        with project.edit_manifest() as m:
            m.shot(shot0_id).transition_in = (
                "flash" if m.shot(shot0_id).transition_in != "flash" else "cut"
            )
        with real_scoped(proj, op) as s:
            yield s

    monkeypatch.setattr(service, "scoped_project", _racing_scoped)
    monkeypatch.setattr(service, "_run_assemble_with_remote_hook", _mutate_during_assemble)

    rebuilt = client.post(f"/api/projects/{pid}/assemble", json={"force": True, "draft": True})
    assert rebuilt.status_code == 200, rebuilt.text
    body = rebuilt.json()
    # shot0 changed BEFORE assembly started -> captured in snapshot -> NOT stale.
    # shot1 changed DURING assembly -> NOT in snapshot -> flagged as stale!
    assert body["assembled_video_stale"] is True
    assert body["assembled_stale_shot_ids"] == [shot1_id]
    # Verify no leftover non-dotfile temp files in output/.
    output_files = [p.name for p in (project.root / "output").iterdir()]
    assert not any(name.endswith(".tmp") for name in output_files)


def test_adversarial_symlink_and_path_traversal_attacks_rejected(
    client: TestClient, tmp_path: Path
) -> None:
    """Reject symlinked sidecar, symlinked MP4, symlinked output dir, and path traversal."""
    pid = _assembled_demo_project(client)
    detail = client.get(f"/api/projects/{pid}").json()
    rel = detail["assembled_video_path"]
    project = service.open_project(pid)
    sidecar = service._assembly_selection_sidecar(project, rel)
    out_file = project.path(rel)

    # 1. Symlinked sidecar pointing to crafted external JSON outside project root.
    evil_sidecar = tmp_path / "evil.selection.json"
    evil_sidecar.write_text(
        json.dumps(
            {
                "version": 1,
                "assembled_at": "1999-01-01T00:00:00Z",
                "output": rel,
                "shots": {"s01": "deadbeef00000000"},
            }
        ),
        encoding="utf-8",
    )
    sidecar.unlink()
    sidecar.symlink_to(evil_sidecar)

    d1 = client.get(f"/api/projects/{pid}").json()
    assert d1["assembled_video_stale"] is False
    assert d1["assembled_stale_shot_ids"] == []
    assert d1["assembled_video_version"] is not None
    assert "1999-01-01" not in d1["assembled_video_version"]
    # Writing sidecar must also refuse symlink target.
    assert service._write_assembly_selection_sidecar(project, rel, project.load_manifest()) is None
    sidecar.unlink()

    # 2. Symlinked MP4 pointing outside project root: must not leak external stat.
    evil_mp4 = tmp_path / "external_secret.bin"
    evil_mp4.write_bytes(b"secret")
    saved_mp4 = out_file.read_bytes()
    out_file.unlink()
    out_file.symlink_to(evil_mp4)

    d2 = client.get(f"/api/projects/{pid}").json()
    assert d2["assembled_video_version"] is None
    assert d2["assembled_video_stale"] is False
    out_file.unlink()
    out_file.write_bytes(saved_mp4)

    # 3. Symlinked output/ directory pointing outside project root.
    evil_out_dir = tmp_path / "evil_output"
    evil_out_dir.mkdir()
    (evil_out_dir / out_file.name).write_bytes(saved_mp4)
    (evil_out_dir / sidecar.name).write_text(
        evil_sidecar.read_text(encoding="utf-8"), encoding="utf-8"
    )
    shutil.rmtree(project.root / "output")
    (project.root / "output").symlink_to(evil_out_dir)

    d3 = client.get(f"/api/projects/{pid}").json()
    assert d3["assembled_video_version"] is None
    assert d3["assembled_video_stale"] is False
    assert service._write_assembly_selection_sidecar(project, rel, project.load_manifest()) is None

    # 4. Path traversal / NUL byte / absolute path inputs fail closed cleanly.
    manifest = project.load_manifest()
    for bad_rel in ("../outside.mp4", "/etc/passwd", "output/cut\x00.mp4", "  output/cut.mp4  "):
        assert service._assembled_cut_staleness(project, bad_rel, manifest) == (None, False, [])
        assert service._write_assembly_selection_sidecar(project, bad_rel, manifest) is None


def test_adversarial_malformed_and_oversized_sidecars_fail_closed(client: TestClient) -> None:
    """Corrupt JSON, bad types, CRLF injection, oversized files, and dirs never crash detail."""
    pid = _assembled_demo_project(client)
    detail = client.get(f"/api/projects/{pid}").json()
    rel = detail["assembled_video_path"]
    project = service.open_project(pid)
    sidecar = service._assembly_selection_sidecar(project, rel)

    bad_payloads: list[bytes] = [
        b"\xff\xfe\x00invalid-utf8",
        b"{broken json",
        b"[]",
        b"null",
        b"12345",
        json.dumps(
            {
                "version": 1,
                "assembled_at": "2026-01-01T00:00:00Z",
                "output": "output/other.mp4",
                "shots": {},
            }
        ).encode(),
        json.dumps(
            {"version": 99, "assembled_at": "2026-01-01T00:00:00Z", "output": rel, "shots": {}}
        ).encode(),
        json.dumps(
            {"version": 1, "assembled_at": "2026-01-01\r\nX-Bad: 1", "output": rel, "shots": {}}
        ).encode(),
        json.dumps(
            {
                "version": 1,
                "assembled_at": "2026-01-01T00:00:00Z",
                "output": rel,
                "shots": ["not-a-dict"],
            }
        ).encode(),
        b"x" * (2 * 1024 * 1024 + 16),
    ]
    for raw in bad_payloads:
        sidecar.write_bytes(raw)
        resp = client.get(f"/api/projects/{pid}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["assembled_video_stale"] is False
        assert body["assembled_stale_shot_ids"] == []
        ver = body["assembled_video_version"]
        assert ver is not None
        assert "\r" not in ver and "\n" not in ver

    # Directory placed at sidecar path must not crash either.
    sidecar.unlink()
    sidecar.mkdir()
    resp = client.get(f"/api/projects/{pid}")
    assert resp.status_code == 200
    assert resp.json()["assembled_video_stale"] is False
    assert resp.json()["assembled_video_version"] is not None


def test_stress_concurrent_sidecar_reads_and_writes(client: TestClient) -> None:
    """Concurrent atomic_write updates and staleness reads never tear JSON or leave temp files."""
    pid = _assembled_demo_project(client)
    rel = client.get(f"/api/projects/{pid}").json()["assembled_video_path"]
    project = service.open_project(pid)
    manifest = project.load_manifest()
    errors: list[BaseException] = []

    def _writer() -> None:
        try:
            for _ in range(30):
                written = service._write_assembly_selection_sidecar(project, rel, manifest)
                assert written is not None
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def _reader() -> None:
        try:
            for _ in range(30):
                version, stale, stale_ids = service._assembled_cut_staleness(project, rel, manifest)
                assert version is not None
                assert stale is False
                assert stale_ids == []
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(_writer) for _ in range(6)] + [
            pool.submit(_reader) for _ in range(6)
        ]
        for f in futures:
            f.result()

    assert not errors, f"Concurrent errors: {errors}"
    leftover_tmps = [p.name for p in (project.root / "output").iterdir() if p.name.endswith(".tmp")]
    assert leftover_tmps == []
