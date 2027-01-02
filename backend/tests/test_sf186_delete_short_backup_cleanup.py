# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit tests for SF-186: cleanup of orphaned .pre_title_card.mp4 backups on short deletion."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from songfilm_api import shorts


def _make_fake_project(tmp_path: Path, storage: Any = None) -> Any:
    root = tmp_path / "proj_shorts"
    root.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(root=root, storage=storage)


def _seed_shorts(
    project: Any,
    clip_ids: list[str],
    *,
    with_backups: set[str] | None = None,
) -> Path:
    out_dir = project.root / shorts.SHORTS_OUTPUT_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    backups = with_backups or set()
    clips_meta = []
    for cid in clip_ids:
        (out_dir / f"{cid}.mp4").write_bytes(b"mp4-data")
        (out_dir / f"{cid}.jpg").write_bytes(b"jpg-data")
        if cid in backups:
            (out_dir / f".{cid}.pre_title_card.mp4").write_bytes(b"clean-backup")
        clips_meta.append({"id": cid, "title": f"Clip {cid}"})
    (project.root / shorts.SHORTS_META_FILENAME).write_text(
        json.dumps({"clips": clips_meta}, indent=2),
        encoding="utf-8",
    )
    return out_dir


def test_delete_short_clip_removes_backup_locally_and_remotely_preserving_siblings(
    tmp_path: Path,
) -> None:
    deleted_batches: list[list[str]] = []
    storage = SimpleNamespace(delete_objects=lambda rels: deleted_batches.append(list(rels)))
    project = _make_fake_project(tmp_path, storage=storage)
    out_dir = _seed_shorts(project, ["short_01", "short_02"], with_backups={"short_01", "short_02"})

    remaining = shorts.delete_short_clip(project, "short_01")

    assert [c["id"] for c in remaining] == ["short_02"]
    assert not (out_dir / "short_01.mp4").exists()
    assert not (out_dir / "short_01.jpg").exists()
    assert not (out_dir / ".short_01.pre_title_card.mp4").exists()

    # Sibling clip and its backup remain intact.
    assert (out_dir / "short_02.mp4").is_file()
    assert (out_dir / "short_02.jpg").is_file()
    assert (out_dir / ".short_02.pre_title_card.mp4").is_file()

    assert deleted_batches == [
        [
            "output/shorts/short_01.mp4",
            "output/shorts/short_01.jpg",
            "output/shorts/.short_01.pre_title_card.mp4",
        ]
    ]


def test_delete_short_clip_missing_backup_noop_locally_and_supports_single_delete_hooks(
    tmp_path: Path,
) -> None:
    # 1. Storage exposing delete_object (single-item API) when backup is absent locally.
    deleted_obj: list[str] = []
    proj_obj = _make_fake_project(
        tmp_path / "obj",
        storage=SimpleNamespace(delete_object=deleted_obj.append),
    )
    out_dir = _seed_shorts(proj_obj, ["clip_a"], with_backups=set())
    assert not (out_dir / ".clip_a.pre_title_card.mp4").exists()

    remaining = shorts.delete_short_clip(proj_obj, "clip_a")
    assert remaining == []
    assert deleted_obj == [
        "output/shorts/clip_a.mp4",
        "output/shorts/clip_a.jpg",
        "output/shorts/.clip_a.pre_title_card.mp4",
    ]

    # 2. Storage exposing delete_file fallback.
    deleted_files: list[str] = []
    proj_file = _make_fake_project(
        tmp_path / "file",
        storage=SimpleNamespace(delete_file=deleted_files.append),
    )
    _seed_shorts(proj_file, ["clip_b"], with_backups={"clip_b"})
    shorts.delete_short_clip(proj_file, "clip_b")
    assert deleted_files == [
        "output/shorts/clip_b.mp4",
        "output/shorts/clip_b.jpg",
        "output/shorts/.clip_b.pre_title_card.mp4",
    ]

    # 3. Unknown short_id raises 404; traversal short_id raises ValueError.
    with pytest.raises(HTTPException) as exc_info:
        shorts.delete_short_clip(proj_file, "missing_clip")
    assert exc_info.value.status_code == 404
    with pytest.raises(ValueError):
        shorts.delete_short_clip(proj_file, "../escape")


def test_delete_short_clip_refuses_symlinked_backup_and_symlinked_output_dir(
    tmp_path: Path,
) -> None:
    # 1. Symlinked backup pointing outside project must NEVER be unlinked or deleted remotely.
    outside_secret = tmp_path / "outside_important.mp4"
    outside_secret.write_bytes(b"keep-me")
    deleted_batches: list[list[str]] = []
    project = _make_fake_project(
        tmp_path / "p1",
        storage=SimpleNamespace(delete_objects=lambda rels: deleted_batches.append(list(rels))),
    )
    out_dir = _seed_shorts(project, ["clip_sym"], with_backups=set())
    sym_backup = out_dir / ".clip_sym.pre_title_card.mp4"
    sym_backup.symlink_to(outside_secret)

    shorts.delete_short_clip(project, "clip_sym")

    assert outside_secret.is_file()
    assert sym_backup.is_symlink()
    assert not (out_dir / "clip_sym.mp4").exists()
    assert deleted_batches == [
        [
            "output/shorts/clip_sym.mp4",
            "output/shorts/clip_sym.jpg",
        ]
    ]

    # 2. Symlinked output/shorts directory pointing outside project must NEVER be touched.
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    outside_clip = outside_dir / "clip_dir.mp4"
    outside_bak = outside_dir / ".clip_dir.pre_title_card.mp4"
    outside_clip.write_bytes(b"outside-clip")
    outside_bak.write_bytes(b"outside-bak")

    deleted_batches_2: list[list[str]] = []
    project2 = _make_fake_project(
        tmp_path / "p2",
        storage=SimpleNamespace(delete_objects=lambda rels: deleted_batches_2.append(list(rels))),
    )
    (project2.root / "output").mkdir(parents=True)
    (project2.root / "output" / "shorts").symlink_to(outside_dir)
    (project2.root / shorts.SHORTS_META_FILENAME).write_text(
        json.dumps({"clips": [{"id": "clip_dir"}]}), encoding="utf-8"
    )

    shorts.delete_short_clip(project2, "clip_dir")

    assert outside_clip.is_file()
    assert outside_bak.is_file()
    assert deleted_batches_2 == []


def test_clear_all_shorts_cleans_local_orphans_remote_objects_and_tolerates_remote_error(
    tmp_path: Path,
) -> None:
    deleted_batches: list[list[str]] = []

    def _list_remote(prefix: str) -> list[str]:
        assert prefix == "output/shorts"
        return [
            "output/shorts/.remote_only_orphan.pre_title_card.mp4",
            "output/shorts/../escape.mp4",  # must be rejected
            "other/unrelated.mp4",  # outside shorts prefix -> must be rejected
        ]

    storage = SimpleNamespace(
        list_relative_paths=_list_remote,
        delete_objects=lambda rels: deleted_batches.append(list(rels)),
    )
    project = _make_fake_project(tmp_path / "clear_ok", storage=storage)
    out_dir = _seed_shorts(project, ["s1", "s2"], with_backups={"s1"})
    # Orphaned backup on disk whose clip is no longer in shorts.json.
    local_orphan = out_dir / ".stale_deleted.pre_title_card.mp4"
    local_orphan.write_bytes(b"stale")
    # Symlinked backup must be preserved.
    outside_keep = tmp_path / "keep_clear.mp4"
    outside_keep.write_bytes(b"safe")
    sym_bak = out_dir / ".sym_orphan.pre_title_card.mp4"
    sym_bak.symlink_to(outside_keep)

    shorts.clear_all_shorts(project)

    assert not (out_dir / "s1.mp4").exists()
    assert not (out_dir / ".s1.pre_title_card.mp4").exists()
    assert not (out_dir / "s2.mp4").exists()
    assert not local_orphan.exists()
    assert not (project.root / shorts.SHORTS_META_FILENAME).exists()
    assert outside_keep.is_file()
    assert sym_bak.is_symlink()

    assert len(deleted_batches) == 1
    deleted_set = set(deleted_batches[0])
    assert {
        "output/shorts/s1.mp4",
        "output/shorts/s1.jpg",
        "output/shorts/.s1.pre_title_card.mp4",
        "output/shorts/s2.mp4",
        "output/shorts/s2.jpg",
        "output/shorts/.s2.pre_title_card.mp4",
        "output/shorts/.stale_deleted.pre_title_card.mp4",
        "output/shorts/.remote_only_orphan.pre_title_card.mp4",
        "shorts.json",
    }.issubset(deleted_set)
    assert "output/shorts/.sym_orphan.pre_title_card.mp4" not in deleted_set
    assert "output/shorts/../escape.mp4" not in deleted_set
    assert "other/unrelated.mp4" not in deleted_set

    # Remote storage exception must not break local cleanup.
    def _boom(_rels: list[str]) -> None:
        raise RuntimeError("transient R2 failure")

    project_err = _make_fake_project(
        tmp_path / "clear_err",
        storage=SimpleNamespace(delete_objects=_boom),
    )
    out_dir_err = _seed_shorts(project_err, ["s9"], with_backups={"s9"})
    shorts.clear_all_shorts(project_err)
    assert not (out_dir_err / "s9.mp4").exists()
    assert not (out_dir_err / ".s9.pre_title_card.mp4").exists()
    assert not (project_err.root / shorts.SHORTS_META_FILENAME).exists()
