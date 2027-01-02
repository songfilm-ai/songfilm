# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Project management and mvdirector studio pipeline endpoints."""

from __future__ import annotations

import functools
import inspect
import json
from collections.abc import AsyncIterator
from typing import Literal

import anyio
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from mvdirector.models import ProjectMode, VideoStyle, normalize_exclusions
from starlette.datastructures import UploadFile as StarletteUploadFile

from songfilm_api import assistant, service
from songfilm_api.body_limit import is_multipart_form_data
from songfilm_api.extensions import RequestContext, get_extensions, use_request_context
from songfilm_api.ffmpeg_check import require_compatible_ffmpeg
from songfilm_api.schemas import (
    MAX_DIRECTOR_GUIDANCE_CHARS,
    MAX_TRACKLIST_CHARS,
    ApplySuggestedFixRequest,
    ApproveBatchRequest,
    AssembleRequest,
    AssetCoverageLintOut,
    AssistantChatRequest,
    AssistantChatResponse,
    AsyncJobAcceptedOut,
    AudioPolishRequest,
    AudioPolishResultOut,
    AutoOptimizeRequest,
    AutoOptimizeResultOut,
    BatchRegenerateShotsRequest,
    BriefRequest,
    BroadcastAudioReportOut,
    CalibrateQcOut,
    CalibrateQcRequest,
    CharacterEntryUpdate,
    ChatMessageOut,
    ChooseTakeRequest,
    CleanupPlanOut,
    ComfyWiringReportOut,
    CommitBandMembersRequest,
    CreateProjectRequest,
    DetectBandMembersResponse,
    EditPlateRequest,
    GenerateDraftGridRequest,
    GeneratePlatesRequest,
    GeneratePlateTurnaroundRequest,
    GeneratePropsRequest,
    GenerateReferenceRequest,
    GenerateShortsRequest,
    GenerateStillsRequest,
    GenerateVideosRequest,
    InterruptComfyResponse,
    LiveProgressOut,
    LockPlateRequest,
    LockPropRequest,
    LockReferenceRequest,
    MergeOrDeleteShotRequest,
    PatchInputsRequest,
    PlanProjectRequest,
    PlanShortsRequest,
    PrepareAllCastingRequest,
    PrepareProjectRequest,
    PrepareResultOut,
    ProjectDetail,
    ProjectProfilesOut,
    ProjectRoutingConfigOut,
    ProjectSummary,
    QcReportOut,
    RenameProjectRequest,
    RepairStillRequest,
    ResumeAutopilotRequest,
    ShortsPlanOut,
    ShortsStateOut,
    ShotDecisionRequest,
    StartAutopilotRequest,
    StartFinalRenderRequest,
    TuneProjectRequest,
    TuneResultOut,
    UpdatePipelineSettingsRequest,
    UpdateProjectModeRequest,
    UpdateProjectRoutingRequest,
    UpdatePromptsRequest,
    UpdateSectionMarkersRequest,
    UpdateStyleReferenceRequest,
    UpdateTextInputsRequest,
    VisualBibleUpdate,
    validate_exclusions_list,
)


def parse_form_exclusions(
    exclusions: list[str] | None,
    do_not_show: list[str] | None = None,
) -> list[str] | None:
    """Parse multipart ``exclusions``/``do_not_show`` fields (JSON arrays or comma lists).

    Item-level rules (count, NUL bytes, length) are shared with the JSON request schemas via
    :func:`validate_exclusions_list` so both transports accept exactly the same values.
    """
    if exclusions is None and do_not_show is None:
        return None
    raw_items = [*(exclusions or []), *(do_not_show or [])]
    total_chars = sum(len(item) for item in raw_items)
    if total_chars > 10_000:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Exclusions payload exceeds 10,000 characters.",
        )
    collected: list[str] = []
    try:
        for raw in raw_items:
            if "\x00" in raw:
                raise ValueError("Exclusion items must not contain NUL bytes.")
            stripped = raw.strip()
            if stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except ValueError as exc:
                    raise ValueError("Invalid JSON array in exclusions form field.") from exc
                if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
                    raise ValueError("Exclusions JSON array must contain strings.")
                collected.extend(parsed)
            else:
                collected.extend(normalize_exclusions(raw))
        return validate_exclusions_list(collected)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


_parse_form_exclusions = parse_form_exclusions


async def bind_request_context(request: Request) -> AsyncIterator[RequestContext]:
    """Authenticate the request via ``AuthProvider`` and bind its :class:`RequestContext`."""
    resolved = get_extensions().auth_provider.authenticate(request)
    ctx = await resolved if inspect.isawaitable(resolved) else resolved
    if not isinstance(ctx, RequestContext):
        raise TypeError(f"AuthProvider.authenticate() must return RequestContext, got {type(ctx)}")
    request.state.request_context = ctx
    with use_request_context(ctx):
        yield ctx


_bind_request_context = bind_request_context


router = APIRouter(
    prefix="/api/projects",
    tags=["projects"],
    dependencies=[Depends(bind_request_context)],
)


@router.get("", response_model=list[ProjectSummary])
def list_projects() -> list[ProjectSummary]:
    return service.list_projects()


@router.post("", response_model=ProjectDetail, status_code=status.HTTP_201_CREATED)
def create_project(req: CreateProjectRequest) -> ProjectDetail:
    return service.create_project(
        title=req.title,
        music_style=req.music_style,
        director_guidance=req.director_guidance,
        exclusions=req.exclusions,
        demo_mode=req.demo_mode,
        mode=req.mode,
        video_style=req.video_style,
        is_realistic_style=req.is_realistic_style,
    )


@router.get("/{project_id}", response_model=ProjectDetail)
def get_project(project_id: str) -> ProjectDetail:
    return service.build_project_detail(project_id)


@router.get("/{project_id}/progress", response_model=LiveProgressOut)
def get_project_progress(project_id: str) -> LiveProgressOut:
    return service.get_project_progress(project_id)


@router.patch("/{project_id}", response_model=ProjectDetail)
def rename_project(project_id: str, req: RenameProjectRequest) -> ProjectDetail:
    return service.rename_project(project_id=project_id, title=req.title)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: str) -> Response:
    service.delete_project(project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{project_id}/mode", response_model=ProjectDetail)
def update_mode(project_id: str, req: UpdateProjectModeRequest) -> ProjectDetail:
    return service.update_project_mode(
        project_id=project_id,
        demo_mode=req.demo_mode,
        mode=req.mode,
        auto_tune=req.auto_tune,
        comfy_url=req.comfy_url,
        llm_provider=req.llm_provider,
        llm_model=req.llm_model,
        llm_base_url=req.llm_base_url,
        llm_enabled=req.llm_enabled,
        llm_stream=req.llm_stream,
        llm_max_tokens=req.llm_max_tokens,
        update_llm_max_tokens="llm_max_tokens" in req.model_fields_set,
        auto_optimize=req.auto_optimize,
        lipsync_backend=req.lipsync_backend,
        mix_config=req.mix_config,
    )


@router.patch("/{project_id}/settings", response_model=ProjectDetail)
def update_settings(project_id: str, req: UpdatePipelineSettingsRequest) -> ProjectDetail:
    return service.update_pipeline_settings(project_id=project_id, req=req)


@router.get("/{project_id}/profiles", response_model=ProjectProfilesOut)
def list_project_profiles(
    project_id: str,
    modality: Literal["image", "video"] | None = Query(default=None),
    include_bundled: bool = Query(default=False),
) -> ProjectProfilesOut:
    return service.list_project_profiles(
        project_id,
        modality=modality,
        include_bundled=include_bundled,
    )


@router.get("/{project_id}/routing", response_model=ProjectRoutingConfigOut)
def get_project_routing(project_id: str) -> ProjectRoutingConfigOut:
    return service.get_project_routing_config(project_id)


@router.put("/{project_id}/routing", response_model=ProjectRoutingConfigOut)
def update_project_routing(
    project_id: str, req: UpdateProjectRoutingRequest
) -> ProjectRoutingConfigOut:
    return service.update_project_routing_config(project_id, req)


@router.get("/{project_id}/qc-report", response_model=QcReportOut)
def get_qc_report(
    project_id: str,
    by_profile: bool = Query(default=True),
) -> QcReportOut:
    return service.get_qc_report(project_id, by_profile=by_profile)


@router.post("/{project_id}/qc/calibrate", response_model=CalibrateQcOut)
def calibrate_qc(
    project_id: str,
    req: CalibrateQcRequest | None = Body(default=None),
) -> CalibrateQcOut:
    payload = req or CalibrateQcRequest()
    return service.calibrate_project_qc(project_id, by_profile=payload.by_profile)


@router.get("/{project_id}/comfy-wiring", response_model=ComfyWiringReportOut)
def get_comfy_wiring(project_id: str) -> ComfyWiringReportOut:
    return service.check_project_comfy_wiring(project_id)


@router.post("/{project_id}/auto-optimize", response_model=AutoOptimizeResultOut)
def auto_optimize(
    project_id: str,
    req: AutoOptimizeRequest | None = Body(default=None),
) -> AutoOptimizeResultOut:
    return service.auto_optimize_project(project_id, req or AutoOptimizeRequest())


@router.get("/{project_id}/audio-qc", response_model=BroadcastAudioReportOut)
def get_audio_qc(project_id: str) -> BroadcastAudioReportOut:
    return service.run_audio_qc(project_id)


@router.post(
    "/{project_id}/inputs/polish",
    response_model=AudioPolishResultOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def polish_audio(
    project_id: str,
    req: AudioPolishRequest | None = Body(default=None),
) -> AudioPolishResultOut:
    body = req or AudioPolishRequest()
    return service.polish_project_audio(project_id, preset=body.preset)


@router.get("/{project_id}/inputs/polish/original")
def get_polish_original(project_id: str) -> Response:
    """Pre-polish original mix audio, for Original / Polished A/B listening."""
    return service.serve_polish_original(project_id)


@router.post("/{project_id}/inputs/polish/revert", response_model=ProjectDetail)
def revert_polish_audio(project_id: str) -> ProjectDetail:
    return service.revert_project_audio_polish(project_id)


@router.post(
    "/{project_id}/inputs",
    response_model=ProjectDetail,
    form_limits={"max_part_size": service.MAX_TRACKLIST_BYTES},
)
def upload_inputs(
    project_id: str,
    mix: UploadFile | None = File(default=None),
    vocals: UploadFile | None = File(default=None),
    drums: UploadFile | None = File(default=None),
    lyrics_file: UploadFile | None = File(default=None),
    tracklist_file: UploadFile | None = File(default=None),
    style_references: list[UploadFile] | None = File(default=None),
    lyrics_text: str | None = Form(default=None, max_length=50000),
    tracklist_text: str | None = Form(default=None, max_length=MAX_TRACKLIST_CHARS),
    tracklist_format: str | None = Form(default=None, max_length=16),
    music_style: str | None = Form(default=None, max_length=2000),
    director_guidance: str | None = Form(default=None, max_length=MAX_DIRECTOR_GUIDANCE_CHARS),
    exclusions: list[str] | None = Form(default=None),
    do_not_show: list[str] | None = Form(default=None),
    mode: ProjectMode | None = Form(default=None),
    video_style: VideoStyle | None = Form(default=None),
    vocals_mode: Literal["auto", "solo", "multi"] | None = Form(default=None),
    max_lipsync_share: float | None = Form(default=None, ge=0.0, le=1.0, allow_inf_nan=False),
    clear_max_lipsync_share: bool = Form(default=False),
    max_broll_share: float | None = Form(default=None, ge=0.0, le=1.0, allow_inf_nan=False),
    clear_max_broll_share: bool = Form(default=False),
) -> ProjectDetail:
    parsed_exclusions = _parse_form_exclusions(exclusions, do_not_show)
    return service.upload_project_inputs(
        project_id=project_id,
        mix_file=mix,
        vocals_file=vocals,
        drums_file=drums,
        lyrics_file=lyrics_file,
        lyrics_text=lyrics_text,
        tracklist_file=tracklist_file,
        tracklist_text=tracklist_text,
        tracklist_format=tracklist_format,
        music_style=music_style,
        director_guidance=director_guidance,
        exclusions=parsed_exclusions,
        style_reference_files=style_references,
        mode=mode,
        video_style=video_style,
        vocals_mode=vocals_mode,
        max_lipsync_share=None if clear_max_lipsync_share else max_lipsync_share,
        update_max_lipsync_share=clear_max_lipsync_share or (max_lipsync_share is not None),
        max_broll_share=None if clear_max_broll_share else max_broll_share,
        update_max_broll_share=clear_max_broll_share or (max_broll_share is not None),
    )


@router.post("/{project_id}/inputs/stems", response_model=ProjectDetail)
def upload_stem_pack(
    project_id: str,
    files: list[UploadFile] = File(...),
) -> ProjectDetail:
    return service.upload_stem_pack(project_id, files)


@router.delete("/{project_id}/inputs/stems", response_model=ProjectDetail)
def clear_stem_pack(project_id: str) -> ProjectDetail:
    return service.clear_stem_pack(project_id)


@router.post("/{project_id}/prepare", response_model=ProjectDetail | PrepareResultOut)
async def prepare_project(
    project_id: str,
    request: Request,
) -> ProjectDetail | PrepareResultOut:
    if is_multipart_form_data(request.headers.get("content-type", "")):
        form = await request.form()
        try:
            uploaded = form.get("file")
            if not isinstance(uploaded, StarletteUploadFile):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Missing 'file' upload in multipart form.",
                )
            raw_overwrite = str(form.get("overwrite", "false")).strip().lower()
            overwrite = raw_overwrite in {"1", "true", "yes", "on"}
            return await anyio.to_thread.run_sync(
                functools.partial(
                    service.prepare_project_audio,
                    project_id,
                    uploaded,  # type: ignore[arg-type]
                    overwrite=overwrite,
                )
            )
        finally:
            await form.close()

    raw_body = await request.body()
    if raw_body.strip():
        try:
            body = PrepareProjectRequest.model_validate_json(raw_body)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
    else:
        body = PrepareProjectRequest()
    return await anyio.to_thread.run_sync(
        functools.partial(
            service.prepare_project_from_audio,
            project_id,
            overwrite=body.overwrite,
            separate_drums=body.separate_drums,
        )
    )


@router.post("/{project_id}/inputs/tracklist", response_model=ProjectDetail)
def upload_tracklist(
    project_id: str,
    file: UploadFile = File(...),
) -> ProjectDetail:
    return service.upload_tracklist(project_id, file)


@router.delete("/{project_id}/inputs/tracklist", response_model=ProjectDetail)
def clear_tracklist(project_id: str) -> ProjectDetail:
    return service.clear_tracklist(project_id)


@router.post("/{project_id}/inputs/style-references", response_model=ProjectDetail)
def upload_style_references(
    project_id: str,
    files: list[UploadFile] = File(...),
) -> ProjectDetail:
    return service.upload_style_references(project_id, files)


@router.patch("/{project_id}/inputs/style-references/{filename}", response_model=ProjectDetail)
def update_style_reference(
    project_id: str,
    filename: str,
    req: UpdateStyleReferenceRequest,
) -> ProjectDetail:
    return service.update_style_reference_description(project_id, filename, req.description)


@router.delete("/{project_id}/inputs/style-references/{filename}", response_model=ProjectDetail)
def delete_style_reference(
    project_id: str,
    filename: str,
) -> ProjectDetail:
    return service.delete_style_reference(project_id, filename)


@router.put("/{project_id}/inputs/text", response_model=ProjectDetail)
def update_text_inputs(project_id: str, req: UpdateTextInputsRequest) -> ProjectDetail:
    return service.upload_project_inputs(
        project_id=project_id,
        lyrics_text=req.lyrics,
        tracklist_text=req.tracklist_text,
        tracklist_format=req.tracklist_format,
        music_style=req.music_style,
        director_guidance=req.director_guidance,
        exclusions=req.exclusions,
        mode=req.mode,
        auto_tune=req.auto_tune,
        mix_config=req.mix_config,
        video_style=req.video_style,
        vocals_mode=req.vocals,
        max_lipsync_share=req.max_lipsync_share,
        update_max_lipsync_share="max_lipsync_share" in req.model_fields_set,
        max_broll_share=req.max_broll_share,
        update_max_broll_share="max_broll_share" in req.model_fields_set,
        is_realistic_style=req.is_realistic_style,
        update_is_realistic_style="is_realistic_style" in req.model_fields_set,
    )


@router.patch("/{project_id}/inputs", response_model=ProjectDetail)
def patch_inputs(project_id: str, req: PatchInputsRequest) -> ProjectDetail:
    return service.upload_project_inputs(
        project_id=project_id,
        lyrics_text=req.lyrics,
        tracklist_text=req.tracklist_text,
        tracklist_format=req.tracklist_format,
        music_style=req.music_style,
        director_guidance=req.director_guidance,
        exclusions=req.exclusions,
        mode=req.mode,
        auto_tune=req.auto_tune,
        mix_config=req.mix_config,
        video_style=req.video_style,
        vocals_mode=req.vocals,
        max_lipsync_share=req.max_lipsync_share,
        update_max_lipsync_share="max_lipsync_share" in req.model_fields_set,
        max_broll_share=req.max_broll_share,
        update_max_broll_share="max_broll_share" in req.model_fields_set,
        is_realistic_style=req.is_realistic_style,
        update_is_realistic_style="is_realistic_style" in req.model_fields_set,
    )


@router.patch("/{project_id}/section-markers", response_model=ProjectDetail)
def update_section_markers(project_id: str, req: UpdateSectionMarkersRequest) -> ProjectDetail:
    return service.update_project_section_markers(project_id, req.section_markers)


@router.post("/{project_id}/inputs/sample", response_model=ProjectDetail)
def load_sample_inputs(project_id: str) -> ProjectDetail:
    return service.populate_demo_sample_inputs(project_id)


@router.post("/{project_id}/tune", response_model=TuneResultOut)
def tune_project(
    project_id: str,
    req: TuneProjectRequest | None = Body(default=None),
) -> TuneResultOut:
    body = req or TuneProjectRequest()
    return service.tune_project(
        project_id,
        apply=body.apply,
        force=body.force,
    )


@router.post("/{project_id}/brief", response_model=ProjectDetail)
def draft_brief(project_id: str, req: BriefRequest) -> ProjectDetail:
    return service.run_brief_draft(
        project_id=project_id,
        idea=req.idea,
        vibe=req.vibe,
        duration=req.duration,
        exclusions=req.exclusions,
    )


@router.post(
    "/{project_id}/plan",
    response_model=ProjectDetail | AsyncJobAcceptedOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def plan_project(
    project_id: str,
    req: PlanProjectRequest | None = Body(default=None),
    async_mode: bool | None = Query(default=None),
) -> ProjectDetail | JSONResponse:
    effective_async = async_mode if async_mode is not None else bool(req and req.async_mode)
    call = functools.partial(
        service.analyze_and_plan_prompts,
        project_id,
        force=bool(req and req.force),
        phase=req.phase if req is not None else "full",
        max_lipsync_share=req.max_lipsync_share if req is not None else None,
        update_max_lipsync_share=bool(
            req is not None and "max_lipsync_share" in req.model_fields_set
        ),
        max_broll_share=req.max_broll_share if req is not None else None,
        update_max_broll_share=bool(req is not None and "max_broll_share" in req.model_fields_set),
        mode=req.mode if req is not None else None,
        apply_tuning=bool(req and req.apply_tuning),
        auto_tune=req.auto_tune if req is not None else None,
        video_style=req.video_style if req is not None else None,
        vocals=req.vocals if req is not None else None,
        phrase_dp_slicing=req.phrase_dp_slicing if req is not None else None,
        prefer_vocal_onset=req.prefer_vocal_onset if req is not None else None,
        broll_min_clip_seconds=req.broll_min_clip_seconds if req is not None else None,
        update_broll_min_clip_seconds=bool(
            req is not None and "broll_min_clip_seconds" in req.model_fields_set
        ),
        audio_listen=req.audio_listen if req is not None else None,
        director_guidance=req.director_guidance if req is not None else None,
        exclusions=req.exclusions if req is not None else None,
        auto_prepare_cast_after_plan=bool(req and req.auto_prepare_cast_after_plan),
    )
    if effective_async:
        accepted = service._launch_oss_background_job(
            project_id,
            "plan",
            call,
            service.current_request_context(),
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=accepted.model_dump(mode="json"),
        )
    return call()


@router.post(
    "/{project_id}/analyze",
    response_model=ProjectDetail | AsyncJobAcceptedOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def analyze_project_audio(
    project_id: str,
    async_mode: bool | None = Query(default=None),
) -> ProjectDetail | JSONResponse:
    """Analyze the uploaded song (beats, sections, vocals) without planning shots.

    The result is cached, so a later ``/plan`` reuses it when the audio, lyrics, style and title
    are unchanged.
    """
    call = functools.partial(service.analyze_audio_only, project_id)
    if async_mode:
        accepted = service._launch_oss_background_job(
            project_id,
            "analyze",
            call,
            service.current_request_context(),
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=accepted.model_dump(mode="json"),
        )
    return call()


@router.put("/{project_id}/prompts", response_model=ProjectDetail)
def update_prompts(project_id: str, req: UpdatePromptsRequest) -> ProjectDetail:
    return service.update_prompts(project_id, req)


@router.patch("/{project_id}/bible", response_model=ProjectDetail)
def update_bible(project_id: str, req: VisualBibleUpdate) -> ProjectDetail:
    return service.update_bible(project_id, req)


@router.post("/{project_id}/shots/{shot_id}/sfx", response_model=ProjectDetail)
def upload_shot_sfx(
    project_id: str,
    shot_id: str,
    file: UploadFile = File(...),
    gain_db: float | None = Form(default=None, ge=-40.0, le=24.0, allow_inf_nan=False),
    duck_db: float | None = Form(default=None, ge=-40.0, le=0.0, allow_inf_nan=False),
) -> ProjectDetail:
    return service.upload_shot_sfx(
        project_id=project_id,
        shot_id=shot_id,
        file=file,
        gain_db=gain_db,
        duck_db=duck_db,
    )


@router.delete("/{project_id}/shots/{shot_id}/sfx", response_model=ProjectDetail)
def clear_shot_sfx(project_id: str, shot_id: str) -> ProjectDetail:
    return service.clear_shot_sfx(project_id=project_id, shot_id=shot_id)


@router.post("/{project_id}/shots/{shot_id}/driving-video", response_model=ProjectDetail)
def upload_shot_driving_video(
    project_id: str,
    shot_id: str,
    file: UploadFile = File(...),
    lock_mouth: bool = Form(default=True),
) -> ProjectDetail:
    return service.upload_shot_driving_video(
        project_id=project_id,
        shot_id=shot_id,
        file=file,
        lock_mouth=lock_mouth,
    )


@router.delete("/{project_id}/shots/{shot_id}/driving-video", response_model=ProjectDetail)
def clear_shot_driving_video(project_id: str, shot_id: str) -> ProjectDetail:
    return service.clear_shot_driving_video(project_id=project_id, shot_id=shot_id)


@router.post("/{project_id}/shots/{shot_id}/sketch", response_model=ProjectDetail)
def upload_shot_sketch(
    project_id: str,
    shot_id: str,
    file: UploadFile = File(...),
    analyze_with_llm: bool = Form(default=False),
    reset_still: bool = Form(default=False),
) -> ProjectDetail:
    return service.upload_shot_sketch(
        project_id=project_id,
        shot_id=shot_id,
        file=file,
        analyze_with_llm=analyze_with_llm,
        reset_still=reset_still,
    )


@router.delete("/{project_id}/shots/{shot_id}/sketch", response_model=ProjectDetail)
def clear_shot_sketch(
    project_id: str,
    shot_id: str,
    reset_still: bool = False,
) -> ProjectDetail:
    return service.clear_shot_sketch(
        project_id=project_id,
        shot_id=shot_id,
        reset_still=reset_still,
    )


@router.post("/{project_id}/shots/{shot_id}/recolor-mask", response_model=ProjectDetail)
def upload_shot_recolor_mask(
    project_id: str,
    shot_id: str,
    file: UploadFile = File(...),
    recolor_hex: str | None = Form(default=None, max_length=16),
) -> ProjectDetail:
    return service.upload_shot_recolor_mask(
        project_id=project_id,
        shot_id=shot_id,
        file=file,
        recolor_hex=recolor_hex,
    )


@router.delete("/{project_id}/shots/{shot_id}/recolor-mask", response_model=ProjectDetail)
def clear_shot_recolor_mask(
    project_id: str,
    shot_id: str,
    clear_hex: bool = False,
) -> ProjectDetail:
    return service.clear_shot_recolor_mask(
        project_id=project_id,
        shot_id=shot_id,
        clear_hex=clear_hex,
    )


@router.post("/{project_id}/prompts/approve", response_model=ProjectDetail)
def approve_prompts(project_id: str) -> ProjectDetail:
    return service.approve_still_prompts(project_id)


@router.post(
    "/{project_id}/references/generate",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_references(project_id: str, req: GenerateReferenceRequest) -> ProjectDetail:
    return service.generate_reference_sheets(
        project_id=project_id,
        state=req.state,
        character=req.character,
        count=req.count,
    )


@router.post("/{project_id}/references/lock", response_model=ProjectDetail)
def lock_reference(project_id: str, req: LockReferenceRequest) -> ProjectDetail:
    return service.lock_reference_sheet(
        project_id=project_id,
        image_path=req.image_path,
        state=req.state,
        character=req.character,
        single=req.single,
        layout=req.layout,
    )


@router.post("/{project_id}/references/upload", response_model=ProjectDetail)
def upload_reference(
    project_id: str,
    file: UploadFile = File(...),
    state: str | None = Form(default=None, max_length=128),
    character: str | None = Form(default=None, max_length=128),
    single: bool = Form(default=True),
    layout: Literal["row", "grid", "columns", "headless_3panel"] | None = Form(default=None),
    clean_background: bool = Form(default=False),
) -> ProjectDetail:
    if service.is_plan_active(project_id):
        return service.stage_early_character_portrait(
            project_id,
            [file],
            character=character,
            state=state,
            single=single,
            layout=layout,
            is_multi=False,
            clean_background=clean_background,
        )
    return service.upload_reference_sheet(
        project_id=project_id,
        file=file,
        state=state,
        character=character,
        single=single,
        layout=layout,
        clean_background=clean_background,
    )


@router.post("/{project_id}/references/upload-multi", response_model=ProjectDetail)
def upload_multi_references(
    project_id: str,
    files: list[UploadFile] = File(...),
    angles: list[str] | None = Form(default=None),
    state: str | None = Form(default=None, max_length=64),
    character: str | None = Form(default=None, max_length=64),
    mode: Literal["direct", "generate"] = Form(default="direct"),
    layout: Literal["row", "grid", "columns", "headless_3panel"] | None = Form(default=None),
    include_back: bool = Form(default=True),
    count: int = Form(default=1, ge=1, le=8),
    lock: bool = Form(default=True),
    preserve_uploaded_angles: bool | None = Form(default=None),
    clean_background: bool = Form(default=False),
) -> ProjectDetail:
    if service.is_plan_active(project_id):
        return service.stage_early_character_portrait(
            project_id,
            files,
            character=character,
            state=state,
            angles=angles,
            single=False,
            mode=mode,
            layout=layout,
            include_back=include_back,
            count=count,
            lock=lock,
            is_multi=True,
            preserve_uploaded_angles=preserve_uploaded_angles,
            clean_background=clean_background,
        )
    return service.upload_multi_reference_photos(
        project_id=project_id,
        files=files,
        angles=angles,
        state=state,
        character=character,
        mode=mode,
        layout=layout,
        include_back=include_back,
        count=count,
        lock=lock,
        preserve_uploaded_angles=preserve_uploaded_angles,
        clean_background=clean_background,
    )


@router.post("/{project_id}/references/synthesize-turnaround", response_model=ProjectDetail)
def synthesize_character_turnaround(
    project_id: str,
    files: list[UploadFile] = File(...),
    angles: list[str] | None = Form(default=None),
    character: str | None = Form(default=None, max_length=64),
    character_name: str | None = Form(default=None, max_length=120),
    appearance: str | None = Form(default=None, max_length=1000),
    wardrobe: str | None = Form(default=None, max_length=600),
    state: str | None = Form(default=None, max_length=64),
    mode: Literal["direct", "generate"] = Form(default="generate"),
    preserve_uploaded_angles: bool | None = Form(default=None),
    layout: Literal["row", "grid", "columns", "headless_3panel"] | None = Form(default=None),
    include_back: bool = Form(default=False),
    count: int = Form(default=1, ge=1, le=4),
    lock: bool = Form(default=True),
    clean_background: bool = Form(default=False),
    is_realistic_style: bool | None = Form(default=None),
) -> ProjectDetail:
    return service.synthesize_character_turnaround(
        project_id=project_id,
        files=files,
        angles=angles,
        character=character,
        character_name=character_name,
        appearance=appearance,
        wardrobe=wardrobe,
        state=state,
        mode=mode,
        preserve_uploaded_angles=preserve_uploaded_angles,
        layout=layout,
        include_back=include_back,
        count=count,
        lock=lock,
        clean_background=clean_background,
        is_realistic_style=is_realistic_style,
    )


@router.post("/{project_id}/references/replace-panel", response_model=ProjectDetail)
def replace_reference_panel(
    project_id: str,
    file: UploadFile = File(...),
    angle: Literal["front", "three_quarter", "profile", "face", "back"] = Form(...),
    character: str | None = Form(default=None, max_length=64),
    state: str | None = Form(default=None, max_length=64),
    clean_background: bool = Form(default=False),
) -> ProjectDetail:
    if service.is_plan_active(project_id):
        return service.stage_early_reference_panel(
            project_id=project_id,
            file=file,
            angle=angle,
            character=character,
            state=state,
            clean_background=clean_background,
        )
    return service.replace_reference_panel(
        project_id=project_id,
        file=file,
        angle=angle,
        character=character,
        state=state,
        clean_background=clean_background,
    )


@router.post("/{project_id}/references/detect-members", response_model=DetectBandMembersResponse)
def detect_band_members(
    project_id: str,
    file: UploadFile = File(...),
) -> DetectBandMembersResponse:
    return service.detect_band_members(project_id=project_id, file=file)


@router.post("/{project_id}/references/commit-members", response_model=ProjectDetail)
def commit_band_members(
    project_id: str,
    req: CommitBandMembersRequest,
) -> ProjectDetail:
    return service.commit_band_members(
        project_id=project_id,
        upload_id=req.upload_id,
        members=req.members,
        clean_background=req.clean_background,
    )


@router.post("/{project_id}/characters", response_model=ProjectDetail)
def upsert_character(
    project_id: str,
    req: CharacterEntryUpdate,
) -> ProjectDetail:
    return service.upsert_character(project_id=project_id, req=req)


@router.delete("/{project_id}/characters/{character_id}", response_model=ProjectDetail)
def delete_character(
    project_id: str,
    character_id: str,
) -> ProjectDetail:
    return service.delete_character(project_id=project_id, character_id=character_id)


@router.post(
    "/{project_id}/plates/generate",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_plates(project_id: str, req: GeneratePlatesRequest) -> ProjectDetail:
    return service.generate_set_plates(
        project_id=project_id,
        set_name=req.set_name,
        count=req.count,
        style_ref_path=req.style_ref_path,
        use_style_ref=req.use_style_ref,
    )


@router.post("/{project_id}/plates/lock", response_model=ProjectDetail)
def lock_plate(project_id: str, req: LockPlateRequest) -> ProjectDetail:
    return service.lock_set_plate(
        project_id=project_id,
        image_path=req.image_path,
        set_name=req.set_name,
    )


@router.post(
    "/{project_id}/casting/prepare-all",
    response_model=ProjectDetail | AsyncJobAcceptedOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def prepare_all_casting(
    project_id: str,
    req: PrepareAllCastingRequest | None = Body(default=None),
    async_mode: bool | None = Query(default=None),
) -> ProjectDetail | JSONResponse:
    body = req or PrepareAllCastingRequest()
    effective_async = async_mode if async_mode is not None else body.async_mode
    call = functools.partial(
        service.prepare_all_casting,
        project_id=project_id,
        include_plates=body.include_plates,
        include_characters=body.include_characters,
        count=body.count,
    )
    if effective_async:
        service.validate_prepare_all_casting(project_id)
        accepted = service._launch_oss_background_job(
            project_id,
            "casting",
            call,
            service.current_request_context(),
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=accepted.model_dump(mode="json"),
        )
    return call()


@router.post(
    "/{project_id}/plates/{set_name}/turnaround",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_plate_turnaround(
    project_id: str,
    set_name: str,
    req: GeneratePlateTurnaroundRequest | None = Body(default=None),
) -> ProjectDetail:
    body = req or GeneratePlateTurnaroundRequest()
    return service.generate_set_plate_turnaround(
        project_id=project_id,
        set_name=set_name,
        count=body.count,
        lock=body.lock,
        inset=body.inset,
        preserve_uploaded_angles=body.preserve_uploaded_angles,
    )


@router.post(
    "/{project_id}/plates/{set_name}/edit",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def edit_plate_in_place(
    project_id: str,
    set_name: str,
    req: EditPlateRequest,
) -> ProjectDetail:
    return service.edit_set_plate(
        project_id=project_id,
        set_name=set_name,
        instruction=req.instruction,
        angle=req.angle,
        count=req.count,
        lock=req.lock,
    )


@router.post(
    "/{project_id}/props/generate",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_props(
    project_id: str,
    req: GeneratePropsRequest | None = Body(default=None),
) -> ProjectDetail:
    body = req or GeneratePropsRequest()
    return service.generate_prop_sheets(
        project_id=project_id,
        prop=body.prop,
        count=body.count,
    )


@router.post("/{project_id}/props/lock", response_model=ProjectDetail)
def lock_prop(project_id: str, req: LockPropRequest) -> ProjectDetail:
    return service.lock_prop_sheet(
        project_id=project_id,
        image_path=req.image_path,
        prop=req.prop,
        clean_background=req.clean_background,
    )


@router.get("/{project_id}/assets/lint", response_model=AssetCoverageLintOut)
def lint_assets(
    project_id: str,
    min_shots: int = Query(default=3, ge=1, le=50),
    min_sections: int = Query(default=2, ge=1, le=20),
) -> AssetCoverageLintOut:
    return service.lint_project_assets(
        project_id=project_id,
        min_shots=min_shots,
        min_sections=min_sections,
    )


@router.post(
    "/{project_id}/draft-grid",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_draft_grid(
    project_id: str,
    req: GenerateDraftGridRequest | None = Body(default=None),
) -> ProjectDetail:
    return service.generate_project_draft_grid(
        project_id=project_id,
        req=req or GenerateDraftGridRequest(),
    )


@router.post(
    "/{project_id}/stills/generate",
    response_model=ProjectDetail | AsyncJobAcceptedOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_stills(
    project_id: str,
    req: GenerateStillsRequest,
    async_mode: bool | None = Query(default=None),
) -> ProjectDetail | JSONResponse:
    effective_async = async_mode if async_mode is not None else req.async_mode
    call = functools.partial(
        service.generate_project_stills,
        project_id=project_id,
        shot_ids=req.shot_ids,
        chapter_id=req.chapter_id,
        chapters=req.chapters,
        skip_preflight=req.skip_preflight,
        draft=req.draft,
    )
    if effective_async:
        accepted = service._launch_oss_background_job(
            project_id,
            "stills",
            call,
            service.current_request_context(),
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=accepted.model_dump(mode="json"),
        )
    return call()


@router.post("/{project_id}/stills/{shot_id}/review", response_model=ProjectDetail)
def review_still(project_id: str, shot_id: str, req: ShotDecisionRequest) -> ProjectDetail:
    return service.review_project_still(
        project_id=project_id,
        shot_id=shot_id,
        decision=req.decision,
        note=req.note,
        prompt_override=req.prompt_override,
        regenerate_now=req.regenerate_now,
        rejection_reason=req.rejection_reason,
    )


@router.post(
    "/{project_id}/shots/regenerate",
    response_model=ProjectDetail | AsyncJobAcceptedOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def regenerate_shots_batch(
    project_id: str,
    req: BatchRegenerateShotsRequest,
    async_mode: bool | None = Query(default=None),
) -> ProjectDetail | JSONResponse:
    effective_async = async_mode if async_mode is not None else req.async_mode
    call = functools.partial(
        service.regenerate_project_shots_batch,
        project_id=project_id,
        target=req.target,
        shot_ids=req.shot_ids,
        draft=req.draft,
        notes_by_shot=req.notes_by_shot,
        prompt_overrides_by_shot=req.prompt_overrides_by_shot,
        rejection_reasons_by_shot=req.rejection_reasons_by_shot,
    )
    if effective_async:
        service.validate_batch_regenerate_inputs(
            project_id,
            target=req.target,
            shot_ids=req.shot_ids,
            notes_by_shot=req.notes_by_shot,
            prompt_overrides_by_shot=req.prompt_overrides_by_shot,
        )
        accepted = service._launch_oss_background_job(
            project_id,
            "batch_fix",
            call,
            service.current_request_context(),
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=accepted.model_dump(mode="json"),
        )
    return call()


@router.post("/{project_id}/shots/{shot_id}/takes/choose", response_model=ProjectDetail)
def choose_take(project_id: str, shot_id: str, req: ChooseTakeRequest) -> ProjectDetail:
    return service.choose_project_take(
        project_id=project_id, shot_id=shot_id, kind=req.kind, attempt=req.attempt
    )


@router.post("/{project_id}/shots/{shot_id}/merge", response_model=ProjectDetail)
def merge_or_delete_shot(
    project_id: str,
    shot_id: str,
    req: MergeOrDeleteShotRequest | None = Body(default=None),
) -> ProjectDetail:
    body = req or MergeOrDeleteShotRequest()
    return service.merge_or_delete_project_shot(
        project_id=project_id,
        shot_id=shot_id,
        merge_into=body.merge_into,
    )


@router.post(
    "/{project_id}/shots/{shot_id}/repair-still",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def repair_still(
    project_id: str,
    shot_id: str,
    req: RepairStillRequest | None = Body(default=None),
) -> ProjectDetail:
    body = req or RepairStillRequest()
    return service.repair_project_still(
        project_id=project_id,
        shot_id=shot_id,
        instruction=body.instruction,
        prompt_override=body.prompt_override,
        attempts=body.attempts,
        draft=body.draft,
    )


@router.post("/{project_id}/stills/approve-all", response_model=ProjectDetail)
def approve_all_stills(
    project_id: str,
    req: ApproveBatchRequest | None = Body(default=None),
) -> ProjectDetail:
    return service.approve_all_stills(
        project_id,
        chapters=req.chapters if req is not None else None,
    )


@router.post("/{project_id}/video-prompts/approve", response_model=ProjectDetail)
def approve_video_prompts(project_id: str) -> ProjectDetail:
    return service.approve_video_prompts(project_id)


@router.post(
    "/{project_id}/videos/generate",
    response_model=ProjectDetail | AsyncJobAcceptedOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_videos(
    project_id: str,
    req: GenerateVideosRequest,
    async_mode: bool | None = Query(default=None),
) -> ProjectDetail | JSONResponse:
    effective_async = async_mode if async_mode is not None else req.async_mode
    call = functools.partial(
        service.generate_project_videos,
        project_id=project_id,
        shot_ids=req.shot_ids,
        chapter_id=req.chapter_id,
        chapters=req.chapters,
        draft=req.draft,
        canary=req.canary,
    )
    if effective_async:
        accepted = service._launch_oss_background_job(
            project_id,
            "videos",
            call,
            service.current_request_context(),
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=accepted.model_dump(mode="json"),
        )
    return call()


@router.post("/{project_id}/videos/{shot_id}/review", response_model=ProjectDetail)
def review_video(project_id: str, shot_id: str, req: ShotDecisionRequest) -> ProjectDetail:
    return service.review_project_video(
        project_id=project_id,
        shot_id=shot_id,
        decision=req.decision,
        note=req.note,
        prompt_override=req.prompt_override,
        regenerate_now=req.regenerate_now,
        draft=req.draft,
        rejection_reason=req.rejection_reason,
    )


@router.post("/{project_id}/videos/approve-all", response_model=ProjectDetail)
def approve_all_videos(
    project_id: str,
    req: ApproveBatchRequest | None = Body(default=None),
) -> ProjectDetail:
    return service.approve_all_videos(
        project_id,
        chapters=req.chapters if req is not None else None,
    )


@router.post(
    "/{project_id}/assemble",
    response_model=ProjectDetail,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def assemble_video(project_id: str, req: AssembleRequest) -> ProjectDetail:
    return service.assemble_project_video(
        project_id=project_id,
        force=req.force,
        draft=req.draft,
        chapters=req.chapters,
        rebuild_cache=req.rebuild_cache,
    )


@router.post(
    "/{project_id}/final-render",
    response_model=ProjectDetail,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def start_final_render(project_id: str, req: StartFinalRenderRequest) -> ProjectDetail:
    return service.start_final_render(
        project_id=project_id,
        resolution=req.resolution,
        force_upscale=req.force_upscale,
    )


@router.post("/{project_id}/final-render/cancel", response_model=ProjectDetail)
def cancel_final_render(project_id: str) -> ProjectDetail:
    return service.cancel_final_render(project_id)


@router.get("/{project_id}/shorts", response_model=ShortsStateOut)
def get_shorts(project_id: str) -> ShortsStateOut:
    return service.get_project_shorts(project_id)


@router.post("/{project_id}/shorts/plan", response_model=ShortsPlanOut)
def plan_shorts(
    project_id: str,
    req: PlanShortsRequest | None = Body(default=None),
) -> ShortsPlanOut:
    return service.plan_project_shorts(project_id, req or PlanShortsRequest())


@router.post(
    "/{project_id}/shorts/generate",
    response_model=ShortsStateOut,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def generate_shorts(
    project_id: str,
    req: GenerateShortsRequest | None = Body(default=None),
) -> ShortsStateOut:
    return service.generate_project_shorts(project_id, req or GenerateShortsRequest())


@router.delete("/{project_id}/shorts/{short_id}", response_model=ShortsStateOut)
def delete_short(project_id: str, short_id: str) -> ShortsStateOut:
    return service.delete_project_short(project_id, short_id)


@router.delete("/{project_id}/shorts", response_model=ShortsStateOut)
def clear_shorts(project_id: str) -> ShortsStateOut:
    return service.clear_project_shorts(project_id)


@router.post(
    "/{project_id}/autopilot",
    response_model=ProjectDetail,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def start_autopilot(
    project_id: str,
    req: StartAutopilotRequest | None = Body(default=None),
) -> ProjectDetail:
    return service.start_autopilot(
        project_id=project_id,
        draft=req.draft if req is not None else True,
        video_style=req.video_style if req is not None else None,
        mode=req.mode if req is not None else None,
        checkpoints=req.checkpoints if req is not None else None,
        hero_section_name=req.hero_section_name if req is not None else None,
        auto_continue_if_qc_pass_rate_gte=(
            req.auto_continue_if_qc_pass_rate_gte if req is not None else 0.85
        ),
        auto_prepare_cast_after_plan=(
            req.auto_prepare_cast_after_plan if req is not None else None
        ),
    )


@router.post(
    "/{project_id}/autopilot/resume",
    response_model=ProjectDetail,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_compatible_ffmpeg)],
)
def resume_autopilot(
    project_id: str,
    req: ResumeAutopilotRequest | None = Body(default=None),
) -> ProjectDetail:
    return service.resume_project_autopilot(project_id, req)


@router.post("/{project_id}/autopilot/pause", response_model=ProjectDetail)
def pause_autopilot(project_id: str) -> ProjectDetail:
    return service.pause_autopilot(project_id)


@router.post("/{project_id}/comfy/interrupt", response_model=InterruptComfyResponse)
def interrupt_comfy(project_id: str) -> InterruptComfyResponse:
    return service.interrupt_project_comfy(project_id)


@router.get("/{project_id}/cleanup", response_model=CleanupPlanOut)
def preview_cleanup(
    project_id: str,
    retention_days: int | None = Query(default=None, ge=0, le=3650),
) -> CleanupPlanOut:
    return service.cleanup_project_assets(project_id, delete=False, retention_days=retention_days)


@router.post("/{project_id}/cleanup", response_model=CleanupPlanOut)
def run_cleanup(
    project_id: str,
    retention_days: int | None = Query(default=None, ge=0, le=3650),
) -> CleanupPlanOut:
    return service.cleanup_project_assets(project_id, delete=True, retention_days=retention_days)


@router.get("/{project_id}/assistant/messages", response_model=list[ChatMessageOut])
def get_assistant_messages(project_id: str) -> list[ChatMessageOut]:
    return assistant.list_chat_messages(project_id)


@router.post("/{project_id}/assistant/chat", response_model=AssistantChatResponse)
def chat_with_assistant(project_id: str, req: AssistantChatRequest) -> AssistantChatResponse:
    return assistant.chat_with_co_director(project_id, req)


@router.post("/{project_id}/assistant/apply-fix", response_model=ProjectDetail)
def apply_assistant_fix(project_id: str, req: ApplySuggestedFixRequest) -> ProjectDetail:
    return assistant.apply_shot_fix(project_id, req)


@router.delete("/{project_id}/assistant/messages", status_code=status.HTTP_204_NO_CONTENT)
def clear_assistant_messages(project_id: str) -> Response:
    assistant.clear_chat_messages(project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{project_id}/files/{file_path:path}")
def get_project_file(project_id: str, file_path: str) -> Response:
    return service.serve_project_file(project_id, file_path)
