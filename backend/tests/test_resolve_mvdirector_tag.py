# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit, security, and stress tests for scripts/resolve_mvdirector_tag.py."""

from __future__ import annotations

import importlib.util
import subprocess
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "scripts" / "resolve_mvdirector_tag.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("resolve_mvdirector_tag", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


resolver = _load_module()


def _pkt_line(payload: bytes) -> bytes:
    return f"{len(payload) + 4:04x}".encode("ascii") + payload


def test_select_latest_tag_picks_highest_semver_in_range() -> None:
    tags = [
        "latest",
        "v0.8.0b4",
        "v1.17.1",
        "v2.0.0",
        "v2.0",
        "v2.0.1",
        "v2.1.0",
        "v2.2.0",
        "v2.10.0",
        "v2.11.0b1",
        "v2.11.0rc1",
        "v2.11.0-alpha.1",
        "v2.11.0+build1",
        "v3.0.0",
        "v3.1.0",
    ]
    assert resolver.select_latest_tag(tags) == "v2.10.0"


def test_select_latest_tag_excludes_pre_2_0_0_and_v3_0_0_boundaries() -> None:
    with pytest.raises(ValueError, match=">=2.0.0 and <3.0.0"):
        resolver.select_latest_tag(["v0.9.0", "v1.17.1", "v2.0.0b1", "v3.0.0", "v3.0", "latest"])


def test_select_latest_tag_accepts_v2_0_0_and_ignores_prereleases() -> None:
    assert resolver.select_latest_tag(["v1.17.1", "v2.0.0", "v2.2.0b1", "v2.2.0-rc1"]) == "v2.0.0"


def test_select_latest_tag_rejects_leading_zero_unicode_digits_and_malformed_tags() -> None:
    tags = [
        "v2.02.0",
        "v2.\uff12.0",  # full-width Unicode digit '２'
        "v2.\u0669.0",  # Arabic-Indic digit '٩'
        "v2.1.0;rm -rf /",
        "v2.1.0",
    ]
    assert resolver.select_latest_tag(tags) == "v2.1.0"


def test_select_latest_tag_tie_breaks_deterministically() -> None:
    assert resolver.select_latest_tag(["2.2", "2.2.0", "v2.2", "v2.2.0"]) == "v2.2.0"


def test_parse_info_refs_extracts_tags_and_ignores_peeled_or_corrupt_refs() -> None:
    body = b"".join(
        [
            _pkt_line(b"# service=git-upload-pack\n"),
            b"0000",
            _pkt_line(b"0" * 40 + b" HEAD\x00multi_ack symref=HEAD:refs/heads/main\n"),
            _pkt_line(b"1" * 40 + b" refs/heads/main\n"),
            _pkt_line(b"2" * 40 + b" refs/tags/latest\n"),
            _pkt_line(b"3" * 40 + b" refs/tags/v1.17.1\n"),
            _pkt_line(b"4" * 40 + b" refs/tags/v1.17.1^{}\n"),
            _pkt_line(b"5" * 40 + b" refs/tags/v2.0.0\n"),
            _pkt_line(b"6" * 40 + b" refs/tags/v2.0.0^{}\n"),
            _pkt_line(b"7" * 64 + b" refs/tags/v2.2.0\n"),  # SHA-256 OID
            _pkt_line(b"not-an-oid refs/tags/v2.9.0\n"),
            _pkt_line(b"8" * 40 + b" refs/tags/v2.9.0 extra-token\n"),
            _pkt_line(b"9" * 40 + b" refs/tags/v3.0.0\n"),
            b"0000",
        ]
    )
    tags = resolver.parse_info_refs(body)
    assert tags == ["latest", "v1.17.1", "v2.0.0", "v2.2.0", "v3.0.0"]
    assert resolver.select_latest_tag(tags) == "v2.2.0"


@pytest.mark.parametrize(
    "bad_payload",
    [
        b"",
        b"<html>500 Error</html>",
        b"0x10hello",
        b" +12hello",
        b"0003",
        b"0020short",
        b"00",
    ],
)
def test_parse_info_refs_rejects_malformed_payloads(bad_payload: bytes) -> None:
    with pytest.raises(ValueError):
        resolver.parse_info_refs(bad_payload)


def test_read_info_refs_file_enforces_size_limit(tmp_path: Path) -> None:
    oversized = tmp_path / "huge-refs"
    oversized.write_bytes(b"0" * 1024)
    with pytest.raises(ValueError, match="byte limit"):
        resolver.read_info_refs_file(oversized, max_bytes=512)


def test_parse_ls_remote_extracts_valid_tags_only() -> None:
    output = (
        f"{'a' * 40}\trefs/tags/latest\n"
        f"{'b' * 40}\trefs/tags/v1.0.0\n"
        f"{'c' * 40}\trefs/tags/v1.1.0\n"
        f"{'d' * 40}\trefs/tags/v1.1.0^{{}}\n"
        f"{'e' * 64}\trefs/tags/v1.2.0\n"
        f"badoid\trefs/tags/v1.9.0\n"
        f"{'f' * 40}\trefs/tags/v1.8.0 trailing\n"
    )
    assert resolver.parse_ls_remote(output) == ["latest", "v1.0.0", "v1.1.0", "v1.2.0"]


def test_cli_from_info_refs_outputs_tag_and_pip_spec(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refs_file = tmp_path / "refs"
    refs_file.write_bytes(
        b"".join(
            [
                _pkt_line(b"# service=git-upload-pack\n"),
                b"0000",
                _pkt_line(b"a" * 40 + b" refs/tags/v2.0.0\n"),
                _pkt_line(b"b" * 40 + b" refs/tags/v2.2.0\n"),
                _pkt_line(b"c" * 40 + b" refs/tags/v3.0.0\n"),
                b"0000",
            ]
        )
    )

    rc = resolver.main(["--from-info-refs", str(refs_file)])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "v2.2.0"

    rc = resolver.main(
        [
            "--from-info-refs",
            str(refs_file),
            "--repo",
            "https://github.com/songfilm-ai/mvdirector.git/",
            "--format",
            "pip-spec",
        ]
    )
    assert rc == 0
    assert (
        capsys.readouterr().out.strip()
        == "git+https://github.com/songfilm-ai/mvdirector.git@v2.2.0"
    )


def test_cli_override_wins_and_rejects_injection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "does-not-exist"
    rc = resolver.main(
        [
            "--from-info-refs",
            str(missing),
            "--override",
            "git+https://github.com/songfilm-ai/mvdirector.git@main",
            "--format",
            "pip-spec",
        ]
    )
    assert rc == 0
    assert (
        capsys.readouterr().out.strip() == "git+https://github.com/songfilm-ai/mvdirector.git@main"
    )

    for bad_override in (
        "--extra-index-url=https://evil.example",
        "pkg\n--index-url=bad",
        "pkg\x1b[31m",
        "pkg\x00tail",
    ):
        rc = resolver.main([f"--override={bad_override}"])
        assert rc == 1
        assert "Invalid MVDIRECTOR_SPEC" in capsys.readouterr().err


def test_fetch_tags_via_git_works_against_local_repo(tmp_path: Path) -> None:
    repo = tmp_path / "mvdirector"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    for tag in ("v1.17.1", "v2.0.0", "v2.2.0", "v2.3.0b1", "v3.0.0", "latest"):
        subprocess.run(["git", "tag", tag], cwd=repo, check=True)

    tags = resolver.fetch_tags_via_git(repo.as_uri())
    assert resolver.select_latest_tag(tags) == "v2.2.0"


def test_cli_surfaces_git_stderr_on_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_repo = (tmp_path / "nonexistent-repo").as_uri()
    rc = resolver.main(["--repo", missing_repo])
    assert rc == 1
    err = capsys.readouterr().err
    assert "resolve_mvdirector_tag:" in err
    assert "does not appear to be a git repository" in err or "not found" in err.lower()


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "--upload-pack=evil",
        "/local/path",
        "https://",
        "https://github.com",
        "https://github.com/songfilm-ai/mvdirector.git?foo=1",
        "https://github.com/songfilm-ai/mvdirector.git#egg=evil",
        "https://example.com/repo bad",
        "https://example.com/repo\nline2",
        "file://",
    ],
)
def test_validate_repo_url_rejects_disallowed_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        resolver.validate_repo_url(bad_url)


def test_stress_large_tag_catalog_parses_quickly() -> None:
    frames = [_pkt_line(b"# service=git-upload-pack\n"), b"0000"]
    oid = b"a" * 40
    for minor in range(1, 201):
        for patch in range(100):
            frames.append(_pkt_line(oid + f" refs/tags/v2.{minor}.{patch}\n".encode("ascii")))
    frames.append(_pkt_line(oid + b" refs/tags/v3.0.0\n"))
    frames.append(b"0000")
    payload = b"".join(frames)

    started = time.monotonic()
    tags = resolver.parse_info_refs(payload)
    winner = resolver.select_latest_tag(tags)
    elapsed = time.monotonic() - started

    assert len(tags) == 20_001
    assert winner == "v2.200.99"
    assert elapsed < 2.0


def _refs_body(*lines: bytes) -> bytes:
    return b"".join(
        [_pkt_line(b"# service=git-upload-pack\n"), b"0000", *map(_pkt_line, lines), b"0000"]
    )


_LATEST_SHA = "e" * 40
_RELEASE_REFS = (
    b"a" * 40 + b" refs/tags/v2.0.0\n",
    b"b" * 40 + b" refs/tags/v2.2.0\n",
    b"c" * 40 + b" refs/tags/v3.0.0\n",
)
_MVD = "https://github.com/songfilm-ai/mvdirector.git"


def test_select_tag_commit_handles_lightweight_annotated_missing_and_invalid_tags() -> None:
    assert resolver.select_tag_commit([(_LATEST_SHA, "refs/tags/latest")]) == _LATEST_SHA
    annotated = [("f" * 40, "refs/tags/latest^{}"), ("1" * 40, "refs/tags/latest")]
    assert resolver.select_tag_commit(annotated) == "f" * 40
    assert resolver.select_tag_commit(list(reversed(annotated))) == "f" * 40
    assert resolver.select_tag_commit([("ABCDEF" + "0" * 34, "refs/tags/latest")]) == (
        "abcdef" + "0" * 34
    )
    assert resolver.select_tag_commit([(_LATEST_SHA, "refs/tags/latest-old")]) is None
    assert resolver.select_tag_commit([]) is None
    with pytest.raises(ValueError, match="SHA-1"):
        resolver.select_tag_commit([("6" * 64, "refs/tags/latest")])


def test_cli_default_track_installs_newest_release_tag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refs_file = tmp_path / "refs"
    refs_file.write_bytes(_refs_body(*_RELEASE_REFS, _LATEST_SHA.encode() + b" refs/tags/latest\n"))

    # SongFilm installs a tagged mvdirector release by default, even when `latest` exists.
    assert resolver.main(["--from-info-refs", str(refs_file)]) == 0
    assert capsys.readouterr().out.strip() == "v2.2.0"
    args = ["--from-info-refs", str(refs_file), "--repo", _MVD, "--format", "pip-spec"]
    assert resolver.main(args) == 0
    assert capsys.readouterr().out.strip() == f"git+{_MVD}@v2.2.0"
    # An empty --track (unset build arg) still means release.
    assert resolver.main([*args, "--track", ""]) == 0
    assert capsys.readouterr().out.strip() == f"git+{_MVD}@v2.2.0"
    # An explicit override still wins.
    assert resolver.main([*args, "--override", f"git+{_MVD}@v2.0.0"]) == 0
    assert capsys.readouterr().out.strip() == f"git+{_MVD}@v2.0.0"


def test_cli_latest_track_follows_latest_tag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refs_file = tmp_path / "refs"
    refs_file.write_bytes(_refs_body(*_RELEASE_REFS, _LATEST_SHA.encode() + b" refs/tags/latest\n"))

    # Tag format prints the tag name for `git clone --branch latest`.
    assert resolver.main(["--from-info-refs", str(refs_file), "--track", "latest"]) == 0
    assert capsys.readouterr().out.strip() == "latest"
    # pip-spec pins the immutable commit SHA so Docker caches bust when `latest` moves.
    args = ["--from-info-refs", str(refs_file), "--repo", _MVD, "--format", "pip-spec"]
    assert resolver.main([*args, "--track", "latest"]) == 0
    assert capsys.readouterr().out.strip() == f"git+{_MVD}@{_LATEST_SHA}"


def test_cli_latest_track_falls_back_to_release_tag_with_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refs_file = tmp_path / "refs"
    refs_file.write_bytes(_refs_body(*_RELEASE_REFS))

    assert resolver.main(["--from-info-refs", str(refs_file), "--track", "latest"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == "v2.2.0"
    assert "no 'latest' tag found" in captured.err


@pytest.mark.parametrize("bad_track", ["main", "LATEST; rm -rf /", "releases"])
def test_cli_rejects_unknown_track(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_track: str
) -> None:
    refs_file = tmp_path / "refs"
    refs_file.write_bytes(_refs_body(*_RELEASE_REFS))

    assert resolver.main(["--from-info-refs", str(refs_file), "--track", bad_track]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Invalid --track" in captured.err


def test_cli_latest_track_rejects_sha256_latest_tag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    refs_file = tmp_path / "refs"
    refs_file.write_bytes(_refs_body(*_RELEASE_REFS, b"6" * 64 + b" refs/tags/latest\n"))

    assert resolver.main(["--from-info-refs", str(refs_file), "--track", "latest"]) == 1
    assert "SHA-1" in capsys.readouterr().err


def test_fetch_tag_refs_via_git_resolves_annotated_latest_tag(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "ci@test.local"],
        ["config", "user.name", "CI"],
        ["commit", "-q", "--allow-empty", "-m", "one"],
        ["tag", "v2.2.0"],
        ["commit", "-q", "--allow-empty", "-m", "two"],
        ["tag", "-a", "latest", "-m", "latest"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    refs = resolver.fetch_tag_refs_via_git(repo.as_uri())
    assert resolver.select_tag_commit(refs) == head
    assert sorted(resolver.fetch_tags_via_git(repo.as_uri())) == ["latest", "v2.2.0"]
