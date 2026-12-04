# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""FastAPI routes for the WeaveShift Audio Mix Studio."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import ValidationError

from songfilm_api import mix_service
from songfilm_api.config import redact_data_paths
from songfilm_api.ffmpeg_check import require_compatible_ffmpeg
from songfilm_api.mix_profiles import (
    ScoringProfileSchema,
    list_builtin_profiles,
    load_builtin_profile,
)
from songfilm_api.mix_schemas import (
    ExecuteSetlistRequest,
    ExecuteTwoTrackRequest,
    GenerateCuesRequest,
    MixCapabilities,
    MixJobOut,
    MixTrackInfo,
    PlanSetlistRequest,
    PlanTwoTrackRequest,
    PreviewTwoTrackRequest,
    ProfileTomlRequest,
    SendMixToVideoRequest,
    ValidateTrackSetRequest,
    ValidateTrackSetResponse,
    VideoCueSheetResponse,
)
from songfilm_api.routers.projects import _bind_request_context
from songfilm_api.schemas import ProjectDetail

# Same AuthProvider gate as /api/projects: send-to-video creates/imports into projects, and
# uploads/jobs consume disk and CPU, so none of these may run without an authenticated context.
router = APIRouter(
    prefix="/api/mix",
    tags=["audio-mix"],
    dependencies=[Depends(_bind_request_context)],
)


@router.get("/capabilities", response_model=MixCapabilities)
def get_capabilities() -> MixCapabilities:
    return mix_service.get_capabilities()


# --- Profiles -----------------------------------------------------------------


@router.get("/profiles/builtin", response_model=list[ScoringProfileSchema])
def get_builtin_profiles() -> list[ScoringProfileSchema]:
    return list_builtin_profiles()


@router.get("/profiles/builtin/{name}", response_model=ScoringProfileSchema)
def get_builtin_profile(name: str) -> ScoringProfileSchema:
    try:
        return load_builtin_profile(name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/profiles/validate", response_model=ScoringProfileSchema)
def validate_profile(req: ProfileTomlRequest) -> ScoringProfileSchema:
    try:
        return ScoringProfileSchema.from_toml(req.toml)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=json.loads(exc.json(include_input=False)),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=redact_data_paths(str(exc)),
        ) from exc


@router.get("/profiles/schema")
def get_profile_schema() -> dict[str, Any]:
    return ScoringProfileSchema.model_json_schema()


# --- Tracks & Generated Audio Files -------------------------------------------


@router.post("/tracks/upload", response_model=MixTrackInfo)
def upload_track(file: UploadFile = File(...)) -> MixTrackInfo:
    return mix_service.upload_track(file)


@router.post("/tracks/sample", response_model=list[MixTrackInfo])
def load_sample_tracks() -> list[MixTrackInfo]:
    return mix_service.load_sample_tracks()


@router.post("/tracks/validate-set", response_model=ValidateTrackSetResponse)
def validate_track_set(req: ValidateTrackSetRequest) -> ValidateTrackSetResponse:
    return mix_service.validate_track_set(req.track_ids)


@router.get("/tracks/{track_id}", response_model=MixTrackInfo)
def get_track(track_id: str) -> MixTrackInfo:
    return mix_service.get_track(track_id)


@router.get("/tracks/{track_id}/stream")
def stream_track(track_id: str) -> FileResponse:
    resolved, download_name, media_type = mix_service.resolve_mix_file(track_id)
    return FileResponse(
        resolved,
        filename=download_name,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/tracks/{track_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_track(track_id: str) -> Response:
    mix_service.delete_track(track_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Plan / Preview / Execute Jobs --------------------------------------------


@router.post("/jobs/plan", response_model=MixJobOut)
def create_plan_two_track(req: PlanTwoTrackRequest) -> MixJobOut:
    return mix_service.create_plan_two_track_job(req)


@router.post(
    "/jobs/{plan_job_id}/preview",
    response_model=MixJobOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def create_preview_two_track(plan_job_id: str, req: PreviewTwoTrackRequest) -> MixJobOut:
    return mix_service.create_preview_two_track_job(plan_job_id, req)


@router.post(
    "/jobs/{plan_job_id}/execute",
    response_model=MixJobOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def create_execute_two_track(plan_job_id: str, req: ExecuteTwoTrackRequest) -> MixJobOut:
    return mix_service.create_execute_two_track_job(plan_job_id, req)


@router.post("/jobs/setlist/plan", response_model=MixJobOut)
def create_plan_setlist(req: PlanSetlistRequest) -> MixJobOut:
    return mix_service.create_plan_setlist_job(req)


@router.post(
    "/jobs/{plan_job_id}/preview-setlist",
    response_model=MixJobOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def create_preview_setlist(plan_job_id: str) -> MixJobOut:
    return mix_service.create_preview_setlist_job(plan_job_id)


@router.post(
    "/jobs/{plan_job_id}/execute-setlist",
    response_model=MixJobOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def create_execute_setlist(plan_job_id: str, req: ExecuteSetlistRequest) -> MixJobOut:
    return mix_service.create_execute_setlist_job(plan_job_id, req)


@router.get("/jobs", response_model=list[MixJobOut])
def list_jobs() -> list[MixJobOut]:
    return mix_service.list_mix_jobs()


@router.get("/jobs/{job_id}", response_model=MixJobOut)
def get_job(job_id: str) -> MixJobOut:
    return mix_service.get_mix_job(job_id)


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job(job_id: str) -> Response:
    mix_service.delete_mix_job(job_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Video Cue Sheet & SongFilm Project Bridge --------------------------------


@router.post("/jobs/{plan_job_id}/cues", response_model=VideoCueSheetResponse)
def generate_cues(
    plan_job_id: str, req: GenerateCuesRequest | None = None
) -> VideoCueSheetResponse:
    candidate_name = req.candidate_name if req is not None else None
    return mix_service.generate_video_cues(plan_job_id, candidate_name=candidate_name)


@router.post("/jobs/{execute_job_id}/send-to-video", response_model=ProjectDetail)
def send_to_video_project(execute_job_id: str, req: SendMixToVideoRequest) -> ProjectDetail:
    return mix_service.send_mix_to_video_project(execute_job_id, req)
