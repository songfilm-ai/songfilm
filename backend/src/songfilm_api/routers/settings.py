# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""REST endpoints for studio-wide connection defaults, credentials, and connection tests."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from songfilm_api import service
from songfilm_api.routers.projects import _bind_request_context
from songfilm_api.schemas import (
    ProviderActionRequest,
    ProviderActionResponse,
    ProviderMetadataOut,
    PullOllamaModelRequest,
    PullOllamaModelResponse,
    StudioSettingsOut,
    TestLlmRequest,
    TestLlmResponse,
    UpdateStudioSettingsRequest,
)

router = APIRouter(
    prefix="/api/settings",
    tags=["settings"],
    dependencies=[Depends(_bind_request_context)],
)


@router.get("/providers", response_model=list[ProviderMetadataOut])
def list_providers(capability: str | None = None) -> list[ProviderMetadataOut]:
    return service.list_providers(capability=capability)


@router.post(
    "/providers/{provider_id}/actions/{action_id}",
    response_model=ProviderActionResponse,
)
def run_provider_action(
    provider_id: str,
    action_id: str,
    req: ProviderActionRequest | None = None,
) -> ProviderActionResponse:
    return service.run_provider_action(provider_id, action_id, req or ProviderActionRequest())


@router.get("", response_model=StudioSettingsOut)
def get_studio_settings() -> StudioSettingsOut:
    return service.get_studio_settings()


@router.patch("", response_model=StudioSettingsOut)
def update_studio_settings(req: UpdateStudioSettingsRequest) -> StudioSettingsOut:
    return service.update_studio_settings(req)


@router.post("/test-llm", response_model=TestLlmResponse)
def test_llm_connection(req: TestLlmRequest | None = None) -> TestLlmResponse:
    return service.test_llm_connection(req or TestLlmRequest())


@router.post("/pull-ollama-model", response_model=PullOllamaModelResponse)
def pull_ollama_model(req: PullOllamaModelRequest) -> PullOllamaModelResponse:
    return service.pull_ollama_model(req)
