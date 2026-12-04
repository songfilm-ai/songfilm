#!/usr/bin/env python3
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Resolve the latest stable mvdirector release tag matching >1.0 and <2.0.

Used by GitHub Actions CI and the SongFilm Dockerfile so builds automatically
pick up compatible 1.x releases (e.g. ``v1.2.0``) without tracking unreleased
commits on ``main`` or jumping to ``v2.0.0``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_REPO_URL = "https://github.com/songfilm-ai/mvdirector.git"
MIN_EXCLUSIVE: tuple[int, int, int] = (1, 0, 0)
MAX_EXCLUSIVE: tuple[int, int, int] = (2, 0, 0)

# Strictly ASCII numeric stable release tags (excludes prerelease/dev/post/build suffixes
# and non-ASCII Unicode digits).
_STABLE_TAG_RE = re.compile(r"^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?$", re.ASCII)
_PKT_LEN_RE = re.compile(rb"^[0-9a-fA-F]{4}$")
# SHA-1 (40 hex) or SHA-256 (64 hex) Git object IDs.
_OID_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$", re.ASCII)
_REF_PREFIX = "refs/tags/"
_ALLOWED_SCHEMES = frozenset({"https", "http", "file", "ssh", "git"})
_GIT_TIMEOUT_SECONDS = 30
_MAX_INFO_REFS_BYTES = 16 * 1024 * 1024  # 16 MiB cap against oversized/malicious payloads


def parse_tag_version(tag: str) -> tuple[int, int, int] | None:
    """Return ``(major, minor, patch)`` for a stable numeric release tag, else ``None``."""
    match = _STABLE_TAG_RE.fullmatch(tag)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def select_latest_tag(
    tags: Iterable[str],
    *,
    min_exclusive: tuple[int, int, int] = MIN_EXCLUSIVE,
    max_exclusive: tuple[int, int, int] = MAX_EXCLUSIVE,
) -> str:
    """Select the highest stable tag satisfying ``min_exclusive < version < max_exclusive``."""
    best: tuple[tuple[int, int, int], int, int, str] | None = None
    for tag in tags:
        version = parse_tag_version(tag)
        if version is None:
            continue
        if not (min_exclusive < version < max_exclusive):
            continue
        # Deterministic tie-breakers if equivalent tags coexist (e.g. v1.2.0 vs v1.2 vs 1.2.0).
        candidate = (version, tag.count("."), int(tag.startswith("v")), tag)
        if best is None or candidate > best:
            best = candidate
    if best is None:
        lo = ".".join(str(x) for x in min_exclusive)
        hi = ".".join(str(x) for x in max_exclusive)
        raise ValueError(f"No stable mvdirector release tag found matching >{lo} and <{hi}.")
    return best[3]


def _extract_tag_from_ref_line(line: str) -> str | None:
    """Return tag name from a strict ``<oid> refs/tags/<name>`` line, else ``None``."""
    parts = line.split()
    if len(parts) != 2:
        return None
    oid, ref = parts
    if _OID_RE.fullmatch(oid) is None:
        return None
    if ref.startswith(_REF_PREFIX) and not ref.endswith("^{}"):
        return ref.removeprefix(_REF_PREFIX)
    return None


def parse_info_refs(data: bytes) -> list[str]:
    """Extract tag names from a Git smart-HTTP ``info/refs?service=git-upload-pack`` body."""
    if not data:
        raise ValueError("Empty git info/refs payload.")
    if len(data) > _MAX_INFO_REFS_BYTES:
        raise ValueError(f"git info/refs payload exceeds {_MAX_INFO_REFS_BYTES} byte limit.")
    tags: list[str] = []
    pos = 0
    total = len(data)
    while pos < total:
        if pos + 4 > total:
            raise ValueError("Truncated git pkt-line length header.")
        header = data[pos : pos + 4]
        if _PKT_LEN_RE.fullmatch(header) is None:
            raise ValueError("Malformed git pkt-line length header.")
        pkt_len = int(header, 16)
        if pkt_len == 0:
            pos += 4
            continue
        if pkt_len < 4 or pos + pkt_len > total:
            raise ValueError("Invalid or truncated git pkt-line frame.")
        payload = data[pos + 4 : pos + pkt_len].rstrip(b"\r\n")
        pos += pkt_len
        if payload.startswith(b"#"):
            continue
        head = payload.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        tag = _extract_tag_from_ref_line(head)
        if tag is not None:
            tags.append(tag)
    return tags


def parse_ls_remote(output: str) -> list[str]:
    """Extract tag names from ``git ls-remote --tags --refs`` stdout."""
    tags: list[str] = []
    for line in output.splitlines():
        tag = _extract_tag_from_ref_line(line)
        if tag is not None:
            tags.append(tag)
    return tags


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_repo_url(repo_url: str) -> str:
    """Validate and normalize a git repository URL."""
    normalized = repo_url.strip().rstrip("/")
    if not normalized or _has_control_chars(normalized) or any(ch.isspace() for ch in normalized):
        raise ValueError("Repository URL must be a non-empty single token without control chars.")
    parsed = urlsplit(normalized)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        allowed = ", ".join(sorted(_ALLOWED_SCHEMES))
        raise ValueError(f"Repository URL scheme must be one of: {allowed}.")
    if parsed.query or parsed.fragment:
        raise ValueError("Repository URL must not include a query string or fragment.")
    if parsed.scheme == "file":
        if not parsed.path:
            raise ValueError("file:// repository URL must include a path.")
    elif not parsed.netloc or not parsed.path:
        raise ValueError("Repository URL must include a host and repository path.")
    return normalized


def validate_override_spec(override: str) -> str | None:
    """Validate an explicit pip spec override, returning ``None`` when blank."""
    cleaned = override.strip()
    if not cleaned:
        return None
    if _has_control_chars(cleaned) or cleaned.startswith("-"):
        raise ValueError("Invalid MVDIRECTOR_SPEC override.")
    return cleaned


def read_info_refs_file(path: Path, *, max_bytes: int = _MAX_INFO_REFS_BYTES) -> bytes:
    """Read an info/refs file while enforcing a strict byte-size limit."""
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"git info/refs file exceeds {max_bytes} byte limit.")
    return data


def fetch_tags_via_git(repo_url: str) -> list[str]:
    """Query remote repository tags using ``git ls-remote --tags --refs``."""
    validated_url = validate_repo_url(repo_url)
    proc = subprocess.run(
        ["git", "ls-remote", "--tags", "--refs", "--", validated_url],
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_SECONDS,
    )
    return parse_ls_remote(proc.stdout)


def format_output(tag: str, *, repo_url: str, output_format: str) -> str:
    """Format the resolved tag either as a bare tag name or a ``pip`` git URL spec."""
    if output_format == "tag":
        return tag
    if output_format == "pip-spec":
        return f"git+{validate_repo_url(repo_url)}@{tag}"
    raise ValueError(f"Unsupported output format: {output_format}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Resolve the latest stable mvdirector release tag (>1.0 and <2.0)."
    )
    parser.add_argument(
        "--repo",
        default=DEFAULT_REPO_URL,
        help="Git repository URL for mvdirector (default: %(default)s).",
    )
    parser.add_argument(
        "--from-info-refs",
        type=Path,
        default=None,
        help="Read Git smart-HTTP info/refs bytes from this file instead of running git.",
    )
    parser.add_argument(
        "--override",
        default="",
        help="Explicit pip spec override; when non-empty, returned verbatim after validation.",
    )
    parser.add_argument(
        "--format",
        choices=("tag", "pip-spec"),
        default="tag",
        help="Output either the bare tag name or a pip git+URL@tag spec.",
    )
    args = parser.parse_args(argv)

    try:
        override = validate_override_spec(args.override)
        if override is not None:
            print(override)
            return 0

        if args.from_info_refs is not None:
            tags = parse_info_refs(read_info_refs_file(args.from_info_refs))
        else:
            tags = fetch_tags_via_git(args.repo)

        tag = select_latest_tag(tags)
        print(format_output(tag, repo_url=args.repo, output_format=args.format))
        return 0
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip()
        msg = f"{exc}: {detail}" if detail else str(exc)
        print(f"resolve_mvdirector_tag: {msg}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"resolve_mvdirector_tag: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
