# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for age-based retention_days parameter on project cleanup endpoints."""

from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from songfilm_api import service


def test_cleanup_retention_days_validation(client: TestClient) -> None:
    created = client.post("/api/projects", json={"title": "Cleanup Validation", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]

    # Reject out-of-range, non-integer, and boolean query values.
    for bad in ("-1", "3651", "abc", "true", "1.5", "NaN"):
        assert client.get(f"/api/projects/{pid}/cleanup?retention_days={bad}").status_code == 422
        assert client.post(f"/api/projects/{pid}/cleanup?retention_days={bad}").status_code == 422


def test_cleanup_retention_days_real_filesystem_prunes_only_expired_files(
    client: TestClient, tmp_path: Path
) -> None:
    created = client.post("/api/projects", json={"title": "Cleanup E2E", "demo_mode": True})
    assert created.status_code in (200, 201)
    pid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/inputs/sample").status_code == 200
    assert client.post(f"/api/projects/{pid}/plan", json={}).status_code == 200

    project = service.open_project(pid)
    stills_dir = project.root / "assets" / "stills"
    stills_dir.mkdir(parents=True, exist_ok=True)

    old_orphan = stills_dir / "s999_a01.png"
    new_orphan = stills_dir / "s999_a02.png"
    old_orphan.write_bytes(b"old-data")
    new_orphan.write_bytes(b"new-data")
    twenty_days_ago = time.time() - 20 * 86400
    os.utime(old_orphan, (twenty_days_ago, twenty_days_ago))

    # A symlink escaping the project root must never be deleted or dereferenced.
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("keep-me", encoding="utf-8")
    escape_link = stills_dir / "s999_a03.png"
    escape_link.symlink_to(outside_secret)

    # Preview with retention_days=7 finds only the 20-day-old orphan.
    preview = client.get(f"/api/projects/{pid}/cleanup?retention_days=7")
    assert preview.status_code == 200
    body = preview.json()
    assert body["deleted"] is False
    assert body["files"] == ["assets/stills/s999_a01.png"]
    assert old_orphan.exists()

    # Delete with retention_days=7 removes only the expired orphan; recent + outside survive.
    deleted = client.post(f"/api/projects/{pid}/cleanup?retention_days=7")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert deleted.json()["file_count"] == 1
    assert not old_orphan.exists()
    assert new_orphan.exists()
    assert outside_secret.exists()

    # Without retention_days, the recent orphan is now included in the scan.
    preview_all = client.get(f"/api/projects/{pid}/cleanup")
    assert preview_all.status_code == 200
    assert preview_all.json()["files"] == ["assets/stills/s999_a02.png"]
