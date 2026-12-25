# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""An assembled cut knows which clip selection it was built from and reports when it is stale."""

from __future__ import annotations

import os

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
    # The cache key follows the cut itself, not manifest/project updated_at.
    assert detail["assembled_video_version"] == first_version

    rebuilt = client.post(f"/api/projects/{pid}/assemble", json={"force": True, "draft": True})
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["assembled_video_stale"] is False
    assert rebuilt.json()["assembled_video_version"] != first_version


def test_cut_without_selection_sidecar_is_not_flagged(client: TestClient) -> None:
    pid = _assembled_demo_project(client)
    project = service.open_project(pid)
    rel = client.get(f"/api/projects/{pid}").json()["assembled_video_path"]
    service._assembly_selection_sidecar(project, rel).unlink()
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["assembled_video_version"] is None
    assert detail["assembled_video_stale"] is False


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
