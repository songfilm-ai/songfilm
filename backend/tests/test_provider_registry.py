# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Unit tests for the model-agnostic provider registry and generic MockProviders."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from songfilm_api import audio_intel, studio_settings
from songfilm_api.config import Settings
from songfilm_api.core.providers import (
    AudioAnalysisResult,
    ConfigFieldSchema,
    LLMVerificationResult,
    ProviderActionResult,
    ProviderActionSchema,
    ProviderMetadata,
    SelectOption,
)
from songfilm_api.core.registry import (
    ProviderRegistry,
    get_provider_registry,
    set_provider_registry,
)


class MockLLMProvider:
    """Generic mock LLMProvider for core unit tests (no live vendor calls)."""

    def __init__(self, provider_id: str = "mock_llm") -> None:
        self.calls: list[dict[str, Any]] = []
        self._metadata = ProviderMetadata(
            id=provider_id,
            display_name="Mock LLM",
            capability="llm",
            is_local=True,
            uses_base_url=True,
            default_base_url_placeholder="http://127.0.0.1:19999",
            model_placeholder="mock-model-v1",
            supports_streaming=True,
            supports_vision=True,
            config_fields=(
                ConfigFieldSchema(
                    key="api_key",
                    label="Mock API Key",
                    field_type="secret",
                    placeholder="mock-...",
                    env_var="MOCK_LLM_API_KEY",
                    legacy_key="mock_llm_api_key",
                    legacy_has_key="has_mock_llm_api_key",
                    legacy_env_key="env_mock_llm_api_key",
                ),
            ),
            actions=(
                ProviderActionSchema(
                    id="pull_model",
                    label="Pull Model",
                    description="Mock pull action.",
                    input_fields=(
                        ConfigFieldSchema(
                            key="model",
                            label="Model",
                            field_type="text",
                            required=True,
                        ),
                    ),
                ),
            ),
        )

    @property
    def metadata(self) -> ProviderMetadata:
        return self._metadata

    def verify_connection(
        self,
        *,
        model: str,
        base_url: str | None,
        api_key: str | None,
        stream: bool,
        check_vision: bool,
        environ: dict[str, str],
    ) -> LLMVerificationResult:
        self.calls.append(
            {
                "op": "verify",
                "model": model,
                "base_url": base_url,
                "api_key": api_key,
                "stream": stream,
                "check_vision": check_vision,
                "env_key": environ.get("MOCK_LLM_API_KEY"),
            }
        )
        return LLMVerificationResult(
            ok=True,
            provider=self._metadata.id,
            model=model,
            json_ok=True,
            json_detail="mock ok",
            vision="ok" if check_vision else "skipped",
        )

    def prepare_for_media_run(self, *, base_url: str | None) -> None:
        self.calls.append({"op": "prepare", "base_url": base_url})

    def run_action(
        self,
        action_id: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
    ) -> ProviderActionResult:
        self.calls.append(
            {"op": "action", "action_id": action_id, "payload": payload, "base_url": base_url}
        )
        return ProviderActionResult(
            ok=True,
            detail=f"mock {action_id} succeeded",
            data={"model": payload.get("model", "")},
        )


class MockAudioAnalysisProvider:
    """Generic mock AudioAnalysisProvider for core audio_intel tests."""

    def __init__(self) -> None:
        self._metadata = ProviderMetadata(
            id="mock_audio",
            display_name="Mock Audio Analyzer",
            capability="audio_analysis",
            uses_base_url=True,
            supports_audio=True,
        )

    @property
    def metadata(self) -> ProviderMetadata:
        return self._metadata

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
        http_client_factory: Any = None,
        audio_encoder: Any = None,
    ) -> AudioAnalysisResult | None:
        return AudioAnalysisResult(
            music_style="mock synthwave, 120 BPM",
            lyrics=draft_lyrics or "[Verse 1]\nMock line",
            director_guidance="High contrast neon lighting.",
            backend="mock:audio",
        )


class MockTranscriptionProvider:
    """Generic mock TranscriptionProvider."""

    def __init__(self) -> None:
        self._metadata = ProviderMetadata(
            id="mock_transcribe",
            display_name="Mock Transcriber",
            capability="transcription",
            config_fields=(
                ConfigFieldSchema(
                    key="model",
                    label="Model",
                    field_type="select",
                    options=(
                        SelectOption("", "Default"),
                        SelectOption("fast-v1", "Fast v1"),
                    ),
                ),
            ),
        )

    @property
    def metadata(self) -> ProviderMetadata:
        return self._metadata

    def allowed_models(self) -> frozenset[str]:
        return frozenset({"fast-v1"})

    def default_model(self) -> str:
        return "fast-v1"


def test_list_providers_endpoint_returns_schemas(client: TestClient) -> None:
    resp = client.get("/api/settings/providers")
    assert resp.status_code == 200
    items = resp.json()
    assert isinstance(items, list)
    capabilities = {item["capability"] for item in items}
    assert {"llm", "media_engine", "transcription", "audio_analysis"}.issubset(capabilities)
    for item in items:
        assert "id" in item and "display_name" in item and "config_fields" in item


def test_core_flows_work_with_isolated_mock_providers(client: TestClient, tmp_path: Path) -> None:
    prev_registry = get_provider_registry()
    mock_llm = MockLLMProvider()
    mock_audio = MockAudioAnalysisProvider()
    mock_transcribe = MockTranscriptionProvider()
    reg = ProviderRegistry()
    reg.register(mock_llm)
    reg.register(mock_audio)
    reg.register(mock_transcribe)
    set_provider_registry(reg)
    try:
        # 1) Provider schemas reflect only the registered MockProviders.
        prov_resp = client.get("/api/settings/providers")
        assert prov_resp.status_code == 200
        ids = {p["id"] for p in prov_resp.json()}
        assert ids == {"mock_llm", "mock_audio", "mock_transcribe"}

        # 2) Generic provider_configs and write-only provider_secrets persist & redact.
        patch_resp = client.patch(
            "/api/settings",
            json={
                "llm_provider": "mock_llm",
                "llm_model": "mock-model-v1",
                "provider_configs": {"mock_transcribe": {"model": "fast-v1"}},
                "provider_secrets": {"mock_llm": {"api_key": "secret-token-123"}},
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        data = patch_resp.json()
        assert data["llm_provider"] == "mock_llm"
        assert data["provider_configs"]["mock_transcribe"]["model"] == "fast-v1"
        assert data["has_secrets"]["mock_llm"]["api_key"] is True
        assert "secret-token-123" not in json.dumps(data)

        # 3) Test LLM endpoint routes cleanly through MockLLMProvider without live calls.
        test_resp = client.post(
            "/api/settings/test-llm",
            json={"provider": "mock_llm", "model": "mock-model-v1", "check_vision": True},
        )
        assert test_resp.status_code == 200
        body = test_resp.json()
        assert body["ok"] is True
        assert body["provider"] == "mock_llm"
        assert mock_llm.calls[-1]["op"] == "verify"
        assert mock_llm.calls[-1]["env_key"] == "secret-token-123"

        # 4) Generic provider action endpoint routes through MockLLMProvider.run_action.
        act_resp = client.post(
            "/api/settings/providers/mock_llm/actions/pull_model",
            json={"payload": {"model": "mock-model-v2"}},
        )
        assert act_resp.status_code == 200
        assert act_resp.json()["ok"] is True
        assert mock_llm.calls[-1]["op"] == "action"
        assert mock_llm.calls[-1]["payload"] == {"model": "mock-model-v2"}

        # 5) Audio analysis core facade routes through MockAudioAnalysisProvider.
        mix_file = tmp_path / "song.wav"
        mix_file.write_bytes(b"RIFF0000WAVE")
        cfg = Settings(
            data_dir=tmp_path / "data",
            audio_llm_base_url="http://127.0.0.1:19999/v1",
            audio_llm_model="mock-audio-v1",
        )
        res = audio_intel.analyze_audio_with_llm(
            mix_path=mix_file,
            vocals_path=None,
            whisper_lyrics="Draft line",
            tempo_bpm=120.0,
            settings=cfg,
        )
        assert res is not None
        assert res.backend == "mock:audio"
        assert res.music_style == "mock synthwave, 120 BPM"

        # 6) Clearing secret removes it cleanly.
        clr_resp = client.patch(
            "/api/settings",
            json={"provider_secrets": {"mock_llm": {"api_key": ""}}},
        )
        assert clr_resp.status_code == 200
        assert clr_resp.json()["has_secrets"]["mock_llm"]["api_key"] is False
    finally:
        set_provider_registry(prev_registry)
        studio_settings.sync_process_env(studio_settings.StudioSettings())


def test_origin_change_invalidates_secrets_even_with_null_legacy_secret(client: TestClient) -> None:
    r1 = client.patch(
        "/api/settings",
        json={
            "comfy_url": "http://127.0.0.1:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "tok-origin-1",
        },
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["has_secrets"]["comfyui"]["token"] is True

    # Sending explicit null for comfy_token with a new origin must NOT bypass invalidation.
    r2 = client.patch(
        "/api/settings",
        json={
            "comfy_url": "http://127.0.0.1:8189",
            "comfy_token": None,
        },
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["has_secrets"]["comfyui"]["token"] is False
    assert r2.json()["has_comfy_token"] is False


def test_provider_configs_and_actions_reject_malformed_inputs(client: TestClient) -> None:
    # String instead of list for allowed_hosts must be rejected (400/422), not iterated per char.
    bad_hosts_str = client.patch(
        "/api/settings",
        json={"provider_configs": {"comfyui": {"allowed_hosts": "localhost"}}},
    )
    assert bad_hosts_str.status_code in (400, 422)

    bad_hosts_int = client.patch(
        "/api/settings",
        json={"provider_configs": {"comfyui": {"allowed_hosts": [123]}}},
    )
    assert bad_hosts_int.status_code in (400, 422)

    # Control-char-only URL must fail validation instead of silently clearing.
    bad_ctrl_url = client.patch(
        "/api/settings",
        json={"provider_configs": {"comfyui": {"base_url": "\n"}}},
    )
    assert bad_ctrl_url.status_code == 400

    # Invalid capability query parameter returns 400.
    bad_cap = client.get("/api/settings/providers?capability=not_a_capability")
    assert bad_cap.status_code == 400

    # Unknown action payload keys and non-string values are rejected.
    bad_action_key = client.post(
        "/api/settings/providers/ollama/actions/pull_model",
        json={"payload": {"model": "llama3", "extra": "nope"}},
    )
    assert bad_action_key.status_code == 400

    bad_action_type = client.post(
        "/api/settings/providers/ollama/actions/pull_model",
        json={"payload": {"model": ["not-a-string"]}},
    )
    assert bad_action_type.status_code == 400


def test_comfy_header_auth_default_name_and_secret_repr_redaction() -> None:
    from songfilm_api.adapters.media_comfyui import ComfyUIMediaAdapter

    adapter = ComfyUIMediaAdapter()
    headers = adapter.build_headers({"auth_type": "header"}, {"token": "hdr-secret-99"})
    assert headers == {"X-API-Key": "hdr-secret-99"}
    assert adapter.build_headers({"auth_type": "header"}, {}) == {}

    stored = studio_settings.StudioSettings(
        provider_secrets={"openai": {"api_key": "super-secret-value-xyz"}}
    )
    assert "super-secret-value-xyz" not in repr(stored)
