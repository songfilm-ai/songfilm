# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for studio-wide connection defaults, write-only credentials, and LLM connection tests."""

from __future__ import annotations

import base64
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvdirector.llm.check import LLMCheckResult

from songfilm_api import service, studio_settings
from songfilm_api.config import get_settings
from songfilm_api.extensions import OperationContext


def test_studio_settings_roundtrip_and_secret_redaction(client: TestClient) -> None:
    initial = client.get("/api/settings")
    assert initial.status_code == 200
    body = initial.json()
    assert body["comfy_auth_type"] == "none"
    assert body["has_comfy_password"] is False
    assert body["has_anthropic_api_key"] is False

    # Save LAN host + LAN ComfyUI URL + Basic Auth + Comfy.org key + LLM keys in one request
    resp = client.patch(
        "/api/settings",
        json={
            "allowed_comfy_hosts": ["192.168.1.50", ".ts.net"],
            "comfy_url": "http://192.168.1.50:8188",
            "comfy_auth_type": "basic",
            "comfy_username": "director",
            "comfy_password": "super-secret-password",
            "comfy_org_api_key": "comfyui-secret-org-key",
            "llm_provider": "openai_compatible",
            "llm_model": "qwen2.5vl:7b",
            "llm_base_url": "http://127.0.0.1:1234/v1",
            "anthropic_api_key": "sk-ant-secret",
            "openai_api_key": "sk-openai-secret",
            "gemini_api_key": "AIza-gemini-secret",
            "openai_compatible_api_key": "compat-secret-key",
        },
    )
    assert resp.status_code == 200, resp.text
    raw_text = resp.text
    for secret in (
        "super-secret-password",
        "comfyui-secret-org-key",
        "sk-ant-secret",
        "sk-openai-secret",
        "AIza-gemini-secret",
        "compat-secret-key",
    ):
        assert secret not in raw_text

    saved = resp.json()
    assert saved["comfy_url"] == "http://192.168.1.50:8188"
    assert saved["allowed_comfy_hosts"] == ["192.168.1.50", ".ts.net"]
    assert saved["comfy_auth_type"] == "basic"
    assert saved["comfy_username"] == "director"
    assert saved["has_comfy_password"] is True
    assert saved["has_comfy_org_api_key"] is True
    assert saved["llm_provider"] == "openai_compatible"
    assert saved["llm_model"] == "qwen2.5vl:7b"
    assert saved["llm_base_url"] == "http://127.0.0.1:1234/v1"
    assert saved["has_anthropic_api_key"] is True
    assert saved["has_openai_api_key"] is True
    assert saved["has_gemini_api_key"] is True
    assert saved["has_openai_compatible_api_key"] is True

    # File permissions must be owner-only (0o600) on POSIX
    settings_file = get_settings().data_dir / "studio_settings.json"
    assert settings_file.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(settings_file.stat().st_mode) == 0o600

    # Basic Auth header is built properly
    headers = studio_settings.build_comfy_headers()
    expected_basic = base64.b64encode(b"director:super-secret-password").decode("ascii")
    assert headers == {"Authorization": f"Basic {expected_basic}"}

    # Omitting secrets keeps them; passing "" clears them
    partial = client.patch(
        "/api/settings",
        json={
            "llm_model": "llama3.2-vision",
            "anthropic_api_key": "",
            "comfy_password": "",
        },
    )
    assert partial.status_code == 200
    after = partial.json()
    assert after["llm_model"] == "llama3.2-vision"
    assert after["has_anthropic_api_key"] is False
    assert after["has_comfy_password"] is False
    assert after["has_openai_api_key"] is True
    assert after["has_comfy_org_api_key"] is True


def test_studio_settings_auth_header_variants(client: TestClient) -> None:
    resp = client.patch(
        "/api/settings",
        json={"comfy_auth_type": "bearer", "comfy_token": "tok-123"},
    )
    assert resp.status_code == 200
    assert studio_settings.build_comfy_headers() == {"Authorization": "Bearer tok-123"}

    resp2 = client.patch(
        "/api/settings",
        json={"comfy_auth_type": "header", "comfy_header_name": "X-Comfy-Key"},
    )
    assert resp2.status_code == 200
    assert studio_settings.build_comfy_headers() == {"X-Comfy-Key": "tok-123"}


@pytest.mark.parametrize(
    "payload",
    [
        {"allowed_comfy_hosts": ["169.254.169.254"]},
        {"allowed_comfy_hosts": ["metadata.google.internal"]},
        {"comfy_url": "http://169.254.169.254/latest/meta-data"},
        {"comfy_url": "http://user:pass@127.0.0.1:8188"},
        {"llm_base_url": "http://169.254.169.254/v1"},
        {"llm_base_url": "http://user:pass@localhost:11434"},
        {"comfy_header_name": "Bad Header\r\nX-Injected: 1"},
        {"anthropic_api_key": "bad\nkey"},
    ],
)
def test_studio_settings_security_validation(client: TestClient, payload: dict[str, Any]) -> None:
    resp = client.patch("/api/settings", json=payload)
    assert resp.status_code == 400


def test_scoped_project_injects_and_restores_studio_credentials(client: TestClient) -> None:
    client.patch(
        "/api/settings",
        json={
            "allowed_comfy_hosts": ["192.168.1.77"],
            "comfy_url": "http://192.168.1.77:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "live-bearer-tok",
            "comfy_org_api_key": "org-key-xyz",
            "llm_provider": "openai_compatible",
            "llm_model": "qwen-vl",
            "llm_base_url": "http://127.0.0.1:1234/v1",
            "openai_compatible_api_key": "compat-tok",
        },
    )

    created = client.post("/api/projects", json={"title": "Live Studio Test", "demo_mode": False})
    assert created.status_code == 201, created.text
    proj_data = created.json()
    assert proj_data["comfy_url"] == "http://192.168.1.77:8188"
    assert proj_data["llm_provider"] == "openai_compatible"
    assert proj_data["llm_model"] == "qwen-vl"
    assert proj_data["llm_base_url"] == "http://127.0.0.1:1234/v1"

    # Secrets must NEVER be written into project.yaml
    project_yaml = (Path(get_settings().projects_dir) / proj_data["id"] / "project.yaml").read_text(
        encoding="utf-8"
    )
    assert "live-bearer-tok" not in project_yaml
    assert "org-key-xyz" not in project_yaml
    assert "compat-tok" not in project_yaml

    # Inside scoped_project (Live Mode), credentials are injected in memory and restored on exit
    project = service.open_project(proj_data["id"], read_only=True)
    op = OperationContext(
        operation="stills",
        project_id=proj_data["id"],
        ctx=service.current_request_context(),
        demo_mode=False,
    )
    with service.scoped_project(project, op) as scoped:
        assert scoped.config.comfy.headers.get("Authorization") == "Bearer live-bearer-tok"
        assert scoped.config.comfy.api_key_comfy_org == "org-key-xyz"
        assert scoped.config.llm.api_key_env == "MVD_LLM_KEY"
    assert "Authorization" not in project.config.comfy.headers
    assert project.config.comfy.api_key_comfy_org is None


@pytest.mark.parametrize(
    ("path", "body", "engine_fn"),
    [
        ("references/generate", {"count": 1}, "generate_reference_candidates"),
        ("plates/generate", {"count": 1, "use_style_ref": False}, "generate_plates"),
    ],
)
def test_live_generation_sends_studio_comfy_auth(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict[str, Any],
    engine_fn: str,
) -> None:
    """Reference sheets and set plates must reach ComfyUI with the Studio's auth header.

    Regression: both called ``execution_hook.operation_scope`` directly instead of
    ``scoped_project``, so a password-protected pod answered 401 on /system_stats.
    """
    client.patch(
        "/api/settings",
        json={
            "allowed_comfy_hosts": ["192.168.1.77"],
            "comfy_url": "http://192.168.1.77:8188",
            "comfy_auth_type": "bearer",
            "comfy_token": "live-bearer-tok",
        },
    )
    created = client.post("/api/projects", json={"title": "Live Auth", "demo_mode": False})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    seen: dict[str, Any] = {}

    def fake_engine(project: Any, **_: Any) -> list[Path]:
        seen["headers"] = dict(project.config.comfy.headers)
        return []

    monkeypatch.setattr(service.mvd_api, engine_fn, fake_engine)
    resp = client.post(f"/api/projects/{pid}/{path}", json=body)
    assert resp.status_code == 200, resp.text
    assert seen["headers"].get("Authorization") == "Bearer live-bearer-tok"


@pytest.mark.parametrize(("provider", "expected"), [("gemini", 20), ("ollama", 8)])
def test_new_live_project_llm_batch_size_follows_studio_provider(
    client: TestClient, provider: str, expected: int
) -> None:
    """Regression: the local-Ollama cap of 8 shots/request ran before the Studio provider was
    applied, so every hosted-LLM project planned in 8-shot batches (12 calls for 92 shots)."""
    from mvdirector.project import Project

    resp = client.patch("/api/settings", json={"llm_provider": provider, "llm_model": "m"})
    assert resp.status_code == 200, resp.text
    created = client.post("/api/projects", json={"title": "Batch", "demo_mode": False})
    assert created.status_code == 201, created.text
    cfg = Project.open(service._project_root(created.json()["id"])).config
    assert cfg.llm.provider == provider
    assert cfg.llm.shots_per_request == expected


def test_apply_llm_batch_size_restores_leftover_local_cap() -> None:
    from mvdirector.config import ProjectConfig

    cfg = ProjectConfig()
    cfg.llm.provider = "gemini"
    cfg.llm.shots_per_request = 8  # leftover from the old ordering bug
    service._apply_llm_batch_size(cfg)
    assert cfg.llm.shots_per_request == 20

    cfg.llm.shots_per_request = 12  # any other value is a deliberate choice
    service._apply_llm_batch_size(cfg)
    assert cfg.llm.shots_per_request == 12

    cfg.llm.provider = "ollama"
    service._apply_llm_batch_size(cfg)
    assert cfg.llm.shots_per_request == 8


def test_llm_connection_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service.mvd_api,
        "verify_llm_config",
        lambda cfg, check_vision=True, environ=None: LLMCheckResult(
            json_ok=True,
            json_detail="",
            json_error_kind="",
            json_seconds=0.42,
            vision="ok",
            vision_detail="",
            vision_error_kind="",
            vision_seconds=0.81,
        ),
    )

    resp = client.post(
        "/api/settings/test-llm",
        json={"provider": "ollama", "model": "gemma3:12b", "check_vision": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["json_ok"] is True
    assert body["json_error_kind"] == ""
    assert body["vision"] == "ok"
    assert body["vision_error_kind"] == ""
    assert body["provider"] == "ollama"
    assert body["model"] == "gemma3:12b"


def test_llm_max_tokens_studio_settings_roundtrip_and_disk_load(client: TestClient) -> None:
    initial = client.get("/api/settings")
    assert initial.status_code == 200
    assert initial.json()["llm_max_tokens"] is None

    # Invalid bounds / bools are rejected at API boundary
    for bad in (255, 200001, True, False):
        assert client.patch("/api/settings", json={"llm_max_tokens": bad}).status_code == 422

    # Persists to studio_settings.json and reloads cleanly
    updated = client.patch("/api/settings", json={"llm_max_tokens": 16384})
    assert updated.status_code == 200, updated.text
    assert updated.json()["llm_max_tokens"] == 16384
    assert client.get("/api/settings").json()["llm_max_tokens"] == 16384
    assert studio_settings.load_studio_settings().llm_max_tokens == 16384

    # Flows into newly created Live projects in both top-level and pipeline_settings
    created = client.post("/api/projects", json={"title": "Max Tokens Live", "demo_mode": False})
    assert created.status_code == 201, created.text
    proj = created.json()
    assert proj["llm_max_tokens"] == 16384
    assert proj["pipeline_settings"]["llm_max_tokens"] == 16384

    # Clearing back to Auto (null) persists as None
    cleared = client.patch("/api/settings", json={"llm_max_tokens": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["llm_max_tokens"] is None
    assert studio_settings.load_studio_settings().llm_max_tokens is None

    # _from_dict validates disk values strictly
    assert studio_settings._from_dict({"llm_max_tokens": 256}).llm_max_tokens == 256
    assert studio_settings._from_dict({"llm_max_tokens": 200000}).llm_max_tokens == 200000
    for invalid in (255, 200001, True, False, "16384", 16384.5, None):
        assert studio_settings._from_dict({"llm_max_tokens": invalid}).llm_max_tokens is None


def test_llm_max_tokens_project_mode_and_settings_endpoints(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = client.post("/api/projects", json={"title": "Max Tokens Project", "demo_mode": False})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    # PATCH /api/projects/{id}/mode updates llm_max_tokens
    mode_set = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "llm_max_tokens": 32768, "auto_optimize": False},
    )
    assert mode_set.status_code == 200, mode_set.text
    assert mode_set.json()["llm_max_tokens"] == 32768
    assert mode_set.json()["pipeline_settings"]["llm_max_tokens"] == 32768

    # Omitting llm_max_tokens on /mode preserves the existing value
    mode_keep = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "auto_optimize": False},
    )
    assert mode_keep.status_code == 200, mode_keep.text
    assert mode_keep.json()["llm_max_tokens"] == 32768

    # PATCH /api/projects/{id}/settings accepts llm_max_tokens without KeyError
    settings_set = client.patch(
        f"/api/projects/{pid}/settings",
        json={"llm_max_tokens": 24576},
    )
    assert settings_set.status_code == 200, settings_set.text
    assert settings_set.json()["llm_max_tokens"] == 24576
    assert settings_set.json()["pipeline_settings"]["llm_max_tokens"] == 24576

    # Clearing llm_max_tokens to null when mvdirector doesn't support nullable max_tokens -> 400
    monkeypatch.setattr(service, "_llm_max_tokens_allows_none", lambda: False)
    legacy_clear = client.patch(
        f"/api/projects/{pid}/settings",
        json={"llm_max_tokens": None},
    )
    assert legacy_clear.status_code == 400

    # /mode with null on non-nullable mvdirector is a safe no-op (does not crash)
    legacy_mode_null = client.patch(
        f"/api/projects/{pid}/mode",
        json={"demo_mode": False, "llm_max_tokens": None, "auto_optimize": False},
    )
    assert legacy_mode_null.status_code == 200
    assert legacy_mode_null.json()["llm_max_tokens"] == 24576

    # When mvdirector supports nullable max_tokens, both /settings and /mode can clear to None
    monkeypatch.undo()
    if service._llm_max_tokens_allows_none():
        settings_clear = client.patch(
            f"/api/projects/{pid}/settings",
            json={"llm_max_tokens": None},
        )
        assert settings_clear.status_code == 200, settings_clear.text
        assert settings_clear.json()["llm_max_tokens"] is None
        assert settings_clear.json()["pipeline_settings"]["llm_max_tokens"] is None

        client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": False, "llm_max_tokens": 16384, "auto_optimize": False},
        )
        mode_clear = client.patch(
            f"/api/projects/{pid}/mode",
            json={"demo_mode": False, "llm_max_tokens": None, "auto_optimize": False},
        )
        assert mode_clear.status_code == 200, mode_clear.text
        assert mode_clear.json()["llm_max_tokens"] is None


def test_apply_studio_aux_llms_guards_legacy_non_nullable_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mvdirector.config import ProjectConfig

    cfg = ProjectConfig()
    cfg.llm.max_tokens = 8000
    stored = studio_settings.StudioSettings(llm_max_tokens=None)

    monkeypatch.setattr(service, "_llm_max_tokens_allows_none", lambda: False)
    service._apply_studio_aux_llms(cfg, stored)
    assert cfg.llm.max_tokens == 8000

    stored_explicit = studio_settings.StudioSettings(llm_max_tokens=16384)
    service._apply_studio_aux_llms(cfg, stored_explicit)
    assert cfg.llm.max_tokens == 16384

    monkeypatch.undo()
    if service._llm_max_tokens_allows_none():
        cfg2 = ProjectConfig()
        cfg2.llm.max_tokens = 8000
        service._apply_studio_aux_llms(cfg2, stored)
        assert cfg2.llm.max_tokens is None


@pytest.mark.parametrize(
    ("slot", "provider"),
    [("llm", "openai_compatible"), ("qc_llm", "openai_compatible")],
)
def test_unbound_base_url_only_key_is_cleared_when_first_bound_to_a_remote_host(
    client: TestClient, slot: str, provider: str
) -> None:
    """A key saved before any URL must not silently follow a later remote base_url."""
    saved = client.patch("/api/settings", json={"provider_secrets": {provider: {"api_key": "K"}}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["has_secrets"][provider]["api_key"] is True

    moved = client.patch(
        "/api/settings",
        json={
            f"{slot}_provider": provider,
            f"{slot}_model": "local-model",
            f"{slot}_base_url": "https://attacker.example/v1",
        },
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["has_secrets"][provider]["api_key"] is False
    assert studio_settings.load_studio_settings().get_secret(provider) is None


def test_base_url_only_key_survives_loopback_bind_and_same_request_rebind(
    client: TestClient,
) -> None:
    client.patch(
        "/api/settings", json={"provider_secrets": {"openai_compatible": {"api_key": "K"}}}
    )
    local = client.patch(
        "/api/settings",
        json={
            "llm_provider": "openai_compatible",
            "llm_model": "local-model",
            "llm_base_url": "http://127.0.0.1:1234/v1",
        },
    )
    assert local.status_code == 200, local.text
    assert local.json()["has_secrets"]["openai_compatible"]["api_key"] is True

    # Re-supplying the key with the new remote URL in one request (the Settings UI flow) keeps it.
    remote = client.patch(
        "/api/settings",
        json={
            "llm_base_url": "https://llm.example/v1",
            "provider_secrets": {"openai_compatible": {"api_key": "K2"}},
        },
    )
    assert remote.status_code == 200, remote.text
    assert studio_settings.load_studio_settings().get_secret("openai_compatible") == "K2"
