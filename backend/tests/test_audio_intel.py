# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit tests for configurable local/custom audio-native genre & lyric analysis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from songfilm_api.audio_intel import analyze_audio_with_llm, resolve_audio_intel_target
from songfilm_api.config import Settings


def test_resolve_audio_intel_target_local_and_off(tmp_path: Path) -> None:
    # Default (local, no custom endpoint): stays inactive
    local_default = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="local",
    )
    assert resolve_audio_intel_target(local_default) is None

    # Explicit local/custom audio LLM endpoint; API key must not leak in repr(settings)
    local_custom = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="local",
        audio_llm_base_url="http://127.0.0.1:8080/v1/",
        audio_llm_model="Qwen/Qwen2.5-Omni-7B",
        audio_llm_api_key="local_secret",
    )
    assert "local_secret" not in repr(local_custom)
    assert resolve_audio_intel_target(local_custom) == (
        "local:custom_audio_llm",
        "http://127.0.0.1:8080/v1",
        "Qwen/Qwen2.5-Omni-7B",
        "local_secret",
    )

    # Explicitly off
    disabled = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="off",
        audio_llm_base_url="http://127.0.0.1:8080/v1",
        audio_llm_model="Qwen/Qwen2.5-Omni-7B",
    )
    assert resolve_audio_intel_target(disabled) is None


def test_settings_rejects_invalid_audio_intel_mode_and_stem_device(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="SONGFILM_AUDIO_INTEL_MODE"):
        Settings(data_dir=tmp_path / "data", audio_intel_mode="bogus")
    with pytest.raises(ValueError, match="SONGFILM_STEM_DEVICE"):
        Settings(data_dir=tmp_path / "data", stem_device="tpu")
    for bad_url in ("file:///etc/passwd", "ftp://example.com/v1", "http://bad host/v1"):
        with pytest.raises(ValueError, match="SONGFILM_AUDIO_LLM_BASE_URL"):
            Settings(data_dir=tmp_path / "data", audio_llm_base_url=bad_url)

    # Empty audio_llm_model stays inactive rather than sending an empty model string
    missing_model = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="local",
        audio_llm_base_url="http://127.0.0.1:8080/v1",
        audio_llm_model="   ",
    )
    assert resolve_audio_intel_target(missing_model) is None


def test_analyze_audio_with_llm_sends_input_audio_and_parses_json(tmp_path: Path) -> None:
    mix = tmp_path / "mix.wav"
    vocals = tmp_path / "vocals.wav"
    mix.write_bytes(b"fake-mix")
    vocals.write_bytes(b"fake-vocals")

    captured: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append({"url": str(request.url), "body": body})
        reply = {
            "music_style": ("118 bpm, synth-pop, pulsing analog bass, airy lead vocals, -metal"),
            "lyrics": (
                "[Verse 1]\nCity lights flicker across the avenue\nEvery signal fading into blue"
            ),
            "director_guidance": (
                "Crisp cool highlights and moody amber rim light with tight lip-sync."
            ),
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": f"```json\n{json.dumps(reply)}\n```"}}]},
        )

    settings = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="local",
        audio_llm_base_url="http://127.0.0.1:8080/v1",
        audio_llm_model="Qwen/Qwen2.5-Omni-7B",
    )
    result = analyze_audio_with_llm(
        mix_path=mix,
        vocals_path=vocals,
        whisper_lyrics="Every signal fading into blue",
        tempo_bpm=118.0,
        settings=settings,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(_handler)),
        audio_encoder=lambda p: f"b64:{p.name}",
    )
    assert result is not None
    assert result.backend == "local:custom_audio_llm"
    assert "synth-pop" in result.music_style
    assert "City lights flicker across the avenue" in result.lyrics
    assert "amber rim light" in result.director_guidance

    assert len(captured) == 1
    assert captured[0]["url"] == "http://127.0.0.1:8080/v1/chat/completions"
    parts = captured[0]["body"]["messages"][0]["content"]
    audio_parts = [p for p in parts if p["type"] == "input_audio"]
    assert len(audio_parts) == 2
    assert audio_parts[0]["input_audio"] == {"data": "b64:mix.wav", "format": "mp3"}
    assert audio_parts[1]["input_audio"] == {"data": "b64:vocals.wav", "format": "mp3"}


def test_analyze_audio_with_llm_gracefully_falls_back_on_error(tmp_path: Path) -> None:
    mix = tmp_path / "mix.wav"
    mix.write_bytes(b"fake-mix")

    def _error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "input_audio not supported"})

    settings = Settings(
        data_dir=tmp_path / "data",
        audio_intel_mode="local",
        audio_llm_base_url="http://127.0.0.1:8080/v1",
        audio_llm_model="Qwen/Qwen2.5-VL-7B-Instruct",
    )
    result = analyze_audio_with_llm(
        mix_path=mix,
        vocals_path=None,
        whisper_lyrics="draft",
        tempo_bpm=120.0,
        settings=settings,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(_error_handler)),
        audio_encoder=lambda _p: "b64:mix",
    )
    assert result is None
