# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""BYOK OpenAI-compatible audio-native analysis adapter.

Sends base64-encoded MP3 audio blocks to a user-configured OpenAI-compatible
``POST {base_url}/chat/completions`` endpoint using ``input_audio`` content blocks.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from songfilm_api.config import redact_data_paths
from songfilm_api.core.providers import AudioAnalysisResult, ConfigFieldSchema, ProviderMetadata

logger = logging.getLogger(__name__)

_MAX_AUDIO_SECONDS = 300
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_AUDIO_ANALYSIS_PROMPT = (
    "You are an expert music producer, audio engineer, and lyric transcriber. "
    "Listen directly to the attached audio track (and isolated vocal stem if attached) and "
    "return ONLY a valid JSON object with exactly three string keys:\n"
    '  "music_style": comma-separated production tags describing the ACTUAL sound you hear '
    "(approximate BPM, sub-genre, instrumentation, bass/drum character, vocal delivery/timbre, "
    "mood/dynamics, plus explicit negative tags like '-guitar, -rock' for major genres/instruments "
    "that are clearly absent). Do NOT guess instruments from lyrics alone.\n"
    '  "lyrics": the complete, accurate sung/whispered lyrics with section headers '
    "([Intro], [Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Bridge], [Outro]). "
    "Use the draft transcript below only as a rough hint—fix misheard words and restore "
    "quiet/whispered lines you hear in the audio.\n"
    '  "director_guidance": 2-4 concise sentences of visual/lighting/cinematography direction '
    "that match the actual sonic mood and dynamics of the track.\n"
    "Output raw JSON only, with no prose or markdown outside the JSON object."
)

OPENAI_COMPAT_AUDIO_METADATA = ProviderMetadata(
    id="openai_compatible_audio",
    display_name="OpenAI-Compatible Audio Endpoint",
    capability="audio_analysis",
    description="User-configured OpenAI-compatible endpoint accepting input_audio blocks.",
    uses_base_url=True,
    requires_base_url=True,
    supports_audio=True,
    config_fields=(
        ConfigFieldSchema(
            key="base_url",
            label="Audio Endpoint Base URL",
            field_type="url",
            required=True,
            placeholder="http://127.0.0.1:1234/v1",
            env_var="SONGFILM_AUDIO_LLM_BASE_URL",
        ),
        ConfigFieldSchema(
            key="model",
            label="Audio Model ID",
            field_type="text",
            required=True,
            placeholder="audio-model-id",
            env_var="SONGFILM_AUDIO_LLM_MODEL",
        ),
        ConfigFieldSchema(
            key="api_key",
            label="Audio Endpoint API Key",
            field_type="secret",
            required=False,
            placeholder="Optional bearer token",
            env_var="SONGFILM_AUDIO_LLM_API_KEY",
        ),
    ),
)


def encode_audio_mp3_base64(audio_path: Path, *, max_seconds: int = _MAX_AUDIO_SECONDS) -> str:
    """Transcode ``audio_path`` to a compact 64 kbps mono MP3 and return base64."""
    resolved = audio_path.resolve()
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-i",
        str(resolved),
        "-t",
        str(max_seconds),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-b:a",
        "64k",
        "-f",
        "mp3",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        stderr = redact_data_paths(proc.stderr.decode("utf-8", errors="replace").strip())
        raise RuntimeError(f"ffmpeg MP3 encode failed for {resolved.name}: {stderr[:200]}")
    return base64.b64encode(proc.stdout).decode("ascii")


def _parse_json_payload(raw_text: str) -> dict[str, Any]:
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip()).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Audio LLM response was not a JSON object.")
    return data


class OpenAICompatibleAudioAdapter:
    """AudioAnalysisProvider using the OpenAI ``input_audio`` chat-completions wire format."""

    @property
    def metadata(self) -> ProviderMetadata:
        return OPENAI_COMPAT_AUDIO_METADATA

    def analyze_audio(
        self,
        *,
        mix_path: Path,
        vocals_path: Path | None,
        draft_lyrics: str,
        tempo_bpm: float | None,
        base_url: str,
        model: str,
        api_key: str,
        vocal_register_hint: str | None = None,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        audio_encoder: Callable[[Path], str] | None = None,
    ) -> AudioAnalysisResult | None:
        if not base_url.strip() or not model.strip() or not mix_path.is_file():
            return None

        from fastapi import HTTPException

        from songfilm_api import studio_settings

        try:
            validated_base_url = studio_settings.validate_llm_base_url(base_url)
            cleaned_model = studio_settings.validate_llm_model_name(model, "audio_llm_model")
            cleaned_api_key = (
                studio_settings._reject_control_chars(api_key, "audio_llm_api_key").strip()
                if api_key
                else ""
            )
        except HTTPException as exc:
            logger.warning(
                "Audio-native analysis skipped (invalid endpoint config): %s", exc.detail
            )
            return None
        if not cleaned_model:
            return None

        encode = audio_encoder or encode_audio_mp3_base64
        client_factory = http_client_factory or (lambda: httpx.Client(timeout=180.0))

        try:
            mix_b64 = encode(mix_path)
        except Exception as exc:
            logger.warning(
                "Audio-native analysis skipped (encode failed): %s",
                redact_data_paths(str(exc)),
            )
            return None

        content: list[dict[str, Any]] = [
            {"type": "input_audio", "input_audio": {"data": mix_b64, "format": "mp3"}},
        ]
        if (
            vocals_path is not None
            and vocals_path.is_file()
            and vocals_path.resolve() != mix_path.resolve()
        ):
            try:
                vocals_b64 = encode(vocals_path)
                content.append(
                    {"type": "input_audio", "input_audio": {"data": vocals_b64, "format": "mp3"}}
                )
            except Exception as exc:
                logger.debug(
                    "Skipping vocal stem attach for audio-native analysis: %s",
                    redact_data_paths(str(exc)),
                )

        hint_parts = [_AUDIO_ANALYSIS_PROMPT]
        if tempo_bpm:
            hint_parts.append(f"\nMeasured tempo: ~{round(tempo_bpm)} BPM.")
        if vocal_register_hint and vocal_register_hint.strip():
            hint_parts.append(f"\nMeasured vocal register: {vocal_register_hint.strip()}")
        if draft_lyrics.strip():
            hint_parts.append(
                "\nDraft transcript (fix mishearings and restore missed lines):\n"
                f"{draft_lyrics.strip()[:4000]}"
            )
        content.append({"type": "text", "text": "\n".join(hint_parts)})

        headers = {"Content-Type": "application/json"}
        if cleaned_api_key:
            headers["Authorization"] = f"Bearer {cleaned_api_key}"

        payload = {
            "model": cleaned_model,
            "temperature": 0.2,
            "max_tokens": 2048,
            "messages": [{"role": "user", "content": content}],
        }

        backend_name = "local:custom_audio_llm"
        try:
            with client_factory() as client:
                resp = client.post(
                    f"{validated_base_url.rstrip('/')}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
            raw_text = str(body["choices"][0]["message"]["content"] or "")
            parsed = _parse_json_payload(raw_text)
        except Exception as exc:
            logger.warning(
                "Audio-native analysis via %s (%s) unavailable; keeping prepare output: %s",
                backend_name,
                cleaned_model,
                redact_data_paths(str(exc)),
            )
            return None

        music_style = str(parsed.get("music_style") or "").strip()
        lyrics = str(parsed.get("lyrics") or "").strip()
        director_guidance = str(parsed.get("director_guidance") or "").strip()
        if not music_style and not lyrics:
            return None

        logger.info("Audio-native analysis succeeded via %s (%s)", backend_name, model)
        return AudioAnalysisResult(
            music_style=music_style,
            lyrics=lyrics,
            director_guidance=director_guidance,
            backend=backend_name,
        )
