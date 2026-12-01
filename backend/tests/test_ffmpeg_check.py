# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for FFmpeg version/capability preflight checks and generation gating."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from songfilm_api import ffmpeg_check


@pytest.fixture(autouse=True)
def _reset_ffmpeg_cache() -> Iterator[None]:
    ffmpeg_check.reset_ffmpeg_check_cache()
    yield
    ffmpeg_check.reset_ffmpeg_check_cache()


def test_check_ffmpeg_detects_missing_binaries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ffmpeg_check.shutil, "which", lambda _name: None)

    report = ffmpeg_check.check_ffmpeg_compatibility()
    assert report.ok is False
    assert report.ffmpeg_installed is False
    assert report.ffprobe_installed is False
    assert report.missing_capabilities == ("ffmpeg", "ffprobe")
    assert report.error is not None
    assert "not found on PATH" in report.error
    assert "FFmpeg 7.0+" in report.error


def test_check_ffmpeg_detects_outdated_showfreqs_without_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ffmpeg_check.shutil, "which", lambda name: f"/usr/bin/{name}")

    def _fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == ["ffmpeg", "-version"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="ffmpeg version 5.1.6-0+deb12u1 Copyright (c) 2000-2024\n"
            )
        if args == ["ffmpeg", "-hide_banner", "-h", "filter=showfreqs"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=(
                    "Filter showfreqs\n"
                    "showfreqs AVOptions:\n"
                    "   size              <image_size> ..FV....... set video size\n"
                    "   mode              <int>        ..FV....... set display mode\n"
                ),
            )
        if args == ["ffmpeg", "-hide_banner", "-h", "filter=xfade"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=(
                    "Filter xfade\n"
                    "xfade AVOptions:\n"
                    "   transition        <int>        ..FV....... set transition\n"
                ),
            )
        raise AssertionError(f"Unexpected subprocess call: {args}")

    monkeypatch.setattr(ffmpeg_check.subprocess, "run", _fake_run)

    report = ffmpeg_check.check_ffmpeg_compatibility()
    assert report.ok is False
    assert report.ffmpeg_installed is True
    assert report.ffprobe_installed is True
    assert report.version == "5.1.6-0+deb12u1"
    assert report.missing_capabilities == ("showfreqs:rate", "xfade:expr")
    assert report.error is not None
    assert "5.1.6-0+deb12u1" in report.error
    assert "showfreqs:rate" in report.error
    assert "Upgrade FFmpeg" in report.error


def test_check_ffmpeg_passes_when_required_filter_options_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ffmpeg_check.shutil, "which", lambda name: f"/usr/local/bin/{name}")

    def _fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == ["ffmpeg", "-version"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="ffmpeg version 7.1.1 Copyright (c) 2000-2025\n"
            )
        if args == ["ffmpeg", "-hide_banner", "-h", "filter=showfreqs"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=(
                    "Filter showfreqs\n"
                    "showfreqs AVOptions:\n"
                    '   rate              <video_rate> ..FV....... set video rate (default "25")\n'
                ),
            )
        if args == ["ffmpeg", "-hide_banner", "-h", "filter=xfade"]:
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=(
                    "Filter xfade\n"
                    "xfade AVOptions:\n"
                    "   expr              <string>     ..FV....... set custom expression\n"
                ),
            )
        raise AssertionError(f"Unexpected subprocess call: {args}")

    monkeypatch.setattr(ffmpeg_check.subprocess, "run", _fake_run)

    report = ffmpeg_check.check_ffmpeg_compatibility()
    assert report.ok is True
    assert report.version == "7.1.1"
    assert report.missing_capabilities == ()
    assert report.error is None


def test_generation_endpoints_reject_before_starting_when_ffmpeg_incompatible(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post("/api/projects", json={"title": "FFmpeg Gate Test", "demo_mode": True})
    assert created.status_code == 201
    pid = created.json()["id"]

    bad_report = ffmpeg_check.FfmpegCompatibilityReport(
        ffmpeg_installed=True,
        ffprobe_installed=True,
        version="5.1.6",
        missing_capabilities=("showfreqs:rate",),
        error=(
            "Installed FFmpeg (version 5.1.6) is incompatible and does not support required "
            "filter option(s): showfreqs:rate. Upgrade FFmpeg to 7.0+ before generating."
        ),
    )
    monkeypatch.setattr(ffmpeg_check, "check_ffmpeg_compatibility", lambda: bad_report)

    # All generation/rendering endpoints must reject immediately with 424 Failed Dependency.
    for path, payload in [
        (f"/api/projects/{pid}/plan", {}),
        (f"/api/projects/{pid}/stills/generate", {}),
        (f"/api/projects/{pid}/videos/generate", {}),
        (f"/api/projects/{pid}/assemble", {"draft": True}),
        (f"/api/projects/{pid}/autopilot", {"draft": True}),
    ]:
        res = client.post(path, json=payload)
        assert res.status_code == 424, f"{path} returned {res.status_code}: {res.text}"
        detail = res.json()["detail"]
        assert "5.1.6" in detail
        assert "Upgrade FFmpeg" in detail

    # Non-generation read endpoints and /api/environment remain accessible and report the issue.
    env_res = client.get("/api/environment")
    assert env_res.status_code == 200
    env_data = env_res.json()
    assert env_data["ffmpeg_compatible"] is False
    assert env_data["tools_ok"] is False
    assert env_data["ffmpeg_version"] == "5.1.6"
    assert "Upgrade FFmpeg" in env_data["ffmpeg_error"]
