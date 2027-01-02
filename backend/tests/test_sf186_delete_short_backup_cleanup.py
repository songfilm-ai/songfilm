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
            "output/shorts/.sym_orphan.pre_title_card.mp4",  # collides with local symlink -> reject
            "output/shorts/sub/nested.mp4",  # nested subdir -> reject
            "output/shorts/bad\x00name.mp4",  # NUL byte -> reject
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
    assert "output/shorts/sub/nested.mp4" not in deleted_set
    assert "output/shorts/bad\x00name.mp4" not in deleted_set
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


def test_symlinked_output_ancestor_stateless_worker_and_symlinked_meta_guards(
    tmp_path: Path,
) -> None:
    # 1. Symlinked intermediate `output` directory is refused by both delete and clear.
    outside_out = tmp_path / "outside_out"
    (outside_out / "shorts").mkdir(parents=True)
    victim_clip = outside_out / "shorts" / "c1.mp4"
    victim_bak = outside_out / "shorts" / ".c1.pre_title_card.mp4"
    victim_clip.write_bytes(b"victim")
    victim_bak.write_bytes(b"victim-bak")

    deleted_anc: list[list[str]] = []
    proj_anc = _make_fake_project(
        tmp_path / "anc",
        storage=SimpleNamespace(
            list_relative_paths=lambda _p: ["output/shorts/c1.mp4"],
            delete_objects=lambda rels: deleted_anc.append(list(rels)),
        ),
    )
    (proj_anc.root / "output").symlink_to(outside_out)
    (proj_anc.root / shorts.SHORTS_META_FILENAME).write_text(
        json.dumps({"clips": [{"id": "c1"}]}), encoding="utf-8"
    )

    shorts.delete_short_clip(proj_anc, "c1")
    assert victim_clip.is_file()
    assert victim_bak.is_file()
    assert deleted_anc == []

    # 2. Stateless worker where output/shorts does NOT exist locally still purges remote objects.
    deleted_stateless: list[list[str]] = []
    proj_stateless = _make_fake_project(
        tmp_path / "stateless",
        storage=SimpleNamespace(
            list_relative_paths=lambda _p: ["output/shorts/.orphan.pre_title_card.mp4"],
            delete_objects=lambda rels: deleted_stateless.append(list(rels)),
        ),
    )
    (proj_stateless.root / shorts.SHORTS_META_FILENAME).write_text(
        json.dumps({"clips": [{"id": "remote_01"}]}), encoding="utf-8"
    )
    assert not (proj_stateless.root / shorts.SHORTS_OUTPUT_SUBDIR).exists()

    shorts.clear_all_shorts(proj_stateless)
    assert len(deleted_stateless) == 1
    assert set(deleted_stateless[0]) == {
        "output/shorts/remote_01.mp4",
        "output/shorts/remote_01.jpg",
        "output/shorts/.remote_01.pre_title_card.mp4",
        "output/shorts/.orphan.pre_title_card.mp4",
        "shorts.json",
    }

    # 3. Symlinked shorts.json is not unlinked or remotely deleted in clear_all_shorts.
    outside_meta = tmp_path / "outside_shorts.json"
    outside_meta.write_text('{"clips": []}', encoding="utf-8")
    deleted_meta: list[list[str]] = []
    proj_sym_meta = _make_fake_project(
        tmp_path / "sym_meta",
        storage=SimpleNamespace(delete_objects=lambda rels: deleted_meta.append(list(rels))),
    )
    (proj_sym_meta.root / shorts.SHORTS_META_FILENAME).symlink_to(outside_meta)
    shorts.clear_all_shorts(proj_sym_meta)
    assert outside_meta.is_file()
    assert (proj_sym_meta.root / shorts.SHORTS_META_FILENAME).is_symlink()
    assert deleted_meta == []


def test_delete_and_clear_still_clean_up_when_project_root_itself_is_a_symlink(
    tmp_path: Path,
) -> None:
    """A symlinked project root must not silently disable cleanup (regression vs main)."""
    deleted: list[str] = []
    storage = SimpleNamespace(delete_objects=lambda rels: deleted.extend(rels))
    real = _make_fake_project(tmp_path / "real")
    out_dir = _seed_shorts(real, ["short_01", "short_02"], with_backups={"short_01"})
    link_root = tmp_path / "linked_proj"
    link_root.symlink_to(real.root, target_is_directory=True)
    project: Any = SimpleNamespace(root=link_root, storage=storage)

    remaining = shorts.delete_short_clip(project, "short_01")

    assert [c["id"] for c in remaining] == ["short_02"]
    assert not (out_dir / "short_01.mp4").exists()
    assert not (out_dir / "short_01.jpg").exists()
    assert not (out_dir / ".short_01.pre_title_card.mp4").exists()
    assert "output/shorts/.short_01.pre_title_card.mp4" in deleted

    shorts.clear_all_shorts(project)

    assert not any(out_dir.iterdir())
    assert not (real.root / shorts.SHORTS_META_FILENAME).exists()


def test_symlinked_output_dir_under_symlinked_root_still_fails_closed(tmp_path: Path) -> None:
    real = _make_fake_project(tmp_path / "real")
    external = tmp_path / "external_shorts"
    external.mkdir()
    (external / "short_01.mp4").write_bytes(b"outside")
    (real.root / "output").mkdir()
    (real.root / shorts.SHORTS_OUTPUT_SUBDIR).symlink_to(external, target_is_directory=True)
    (real.root / shorts.SHORTS_META_FILENAME).write_text(
        json.dumps({"clips": [{"id": "short_01"}]}), encoding="utf-8"
    )
    link_root = tmp_path / "linked_proj"
    link_root.symlink_to(real.root, target_is_directory=True)
    project: Any = SimpleNamespace(root=link_root, storage=None)

    shorts.delete_short_clip(project, "short_01")
    shorts.clear_all_shorts(project)

    assert (external / "short_01.mp4").read_bytes() == b"outside"
