"""Long-video / anime storyboard project routes (animatic-first, promote, resume, assemble)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from ..prompt_compiler import compile_prompt
from ..schemas import (
    CreateProjectRequest,
    JobCreatedResponse,
    PatchShotRequest,
    ProjectManifest,
    PromoteShotsRequest,
    SemanticPromptSlots,
    utc_now_iso,
)
from .security import verify_session_token


def build_projects_router() -> APIRouter:
    api = APIRouter(prefix="/api/projects", tags=["projects"])

    @api.post("", dependencies=[Depends(verify_session_token)])
    async def create_project(req: CreateProjectRequest, request: Request) -> dict[str, object]:
        snap, project = request.app.state.runner.spawn_create_project(req)
        return {"job_id": snap.job_id, "status": snap.status, "project": project.model_dump(mode="json")}

    @api.get("", response_model=list[ProjectManifest])
    async def list_projects(request: Request) -> list[ProjectManifest]:
        return request.app.state.store.list_projects()

    @api.get("/{project_id}", response_model=ProjectManifest)
    async def get_project(project_id: str, request: Request) -> ProjectManifest:
        try:
            return request.app.state.store.load_project(project_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND", "message": str(exc)})

    @api.patch("/{project_id}/shots/{shot_id}", response_model=ProjectManifest, dependencies=[Depends(verify_session_token)])
    async def patch_shot(project_id: str, shot_id: str, req: PatchShotRequest, request: Request) -> ProjectManifest:
        store = request.app.state.store
        try:
            project = store.load_project(project_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND", "message": str(exc)})

        target = next((s for s in project.shots if s.shot_id == shot_id), None)
        if not target:
            raise HTTPException(status_code=404, detail={"code": "SHOT_NOT_FOUND", "message": "Shot not found."})

        changed_visual = False
        for field in ("action", "camera", "setting", "lighting", "mood", "raw_prompt_override", "seed"):
            val = getattr(req, field)
            if val is not None:
                setattr(target, field, val)
                changed_visual = True
        if req.duration_sec is not None:
            target.duration_sec = req.duration_sec
        if req.motion_class is not None:
            target.motion_class = req.motion_class

        if changed_visual:
            slots = SemanticPromptSlots(
                subjects=target.subjects,
                action=target.action,
                setting=target.setting,
                lighting=target.lighting,
                camera=target.camera,
                mood=target.mood,
            )
            compiled = compile_prompt(
                slots,
                project.style,
                is_video=target.motion_class != "still_kb",
                character_token_block=project.character_token_block,
                raw_override=target.raw_prompt_override,
            )
            target.positive_prompt = compiled.positive
            target.negative_prompt = compiled.negative
            target.version += 1
            target.status = "stale"
            target.updated_at = utc_now_iso()

        return store.save_project(project)

    @api.post("/{project_id}/render-animatic", response_model=JobCreatedResponse, dependencies=[Depends(verify_session_token)])
    async def render_animatic(project_id: str, request: Request) -> JobCreatedResponse:
        try:
            request.app.state.store.load_project(project_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND", "message": str(exc)})
        snap = request.app.state.runner.spawn_animatic(project_id)
        return JobCreatedResponse(job_id=snap.job_id, status=snap.status)

    @api.post("/{project_id}/promote-shots", response_model=JobCreatedResponse, dependencies=[Depends(verify_session_token)])
    async def promote_shots(project_id: str, req: PromoteShotsRequest, request: Request) -> JobCreatedResponse:
        store = request.app.state.store
        try:
            project = store.load_project(project_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND", "message": str(exc)})
        selected = (
            [s.shot_id for s in project.shots if s.motion_class != "still_kb"]
            if req.promote_all_non_still
            else req.shot_ids
        )
        if not selected:
            raise HTTPException(
                status_code=400,
                detail={"code": "NO_SHOTS_SELECTED", "message": "No non-still shots selected to animate."},
            )
        for s in project.shots:
            if s.shot_id in selected:
                s.status = "motion_pending"
        store.save_project(project)
        snap = request.app.state.runner.spawn_motion_pass(project_id, selected)
        return JobCreatedResponse(job_id=snap.job_id, status=snap.status)

    @api.post("/{project_id}/resume", response_model=JobCreatedResponse, dependencies=[Depends(verify_session_token)])
    async def resume_project(project_id: str, request: Request) -> JobCreatedResponse:
        try:
            project = request.app.state.store.load_project(project_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND", "message": str(exc)})
        needs_keyframes = any(
            s.status in ("pending", "failed", "stale") or not s.keyframe_path
            for s in project.shots
        )
        if needs_keyframes:
            snap = request.app.state.runner.spawn_animatic(project_id)
        else:
            snap = request.app.state.runner.spawn_motion_pass(project_id, None)
        return JobCreatedResponse(job_id=snap.job_id, status=snap.status)

    @api.post("/{project_id}/assemble", response_model=JobCreatedResponse, dependencies=[Depends(verify_session_token)])
    async def assemble_project(project_id: str, request: Request) -> JobCreatedResponse:
        try:
            request.app.state.store.load_project(project_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND", "message": str(exc)})
        snap = request.app.state.runner.spawn_assemble(project_id)
        return JobCreatedResponse(job_id=snap.job_id, status=snap.status)

    @api.get("/{project_id}/media/{filename}")
    async def get_project_media(project_id: str, filename: str, request: Request) -> FileResponse:
        if (
            "/" in filename
            or "\\" in filename
            or ".." in filename
            or filename.startswith(".")
            or filename.lower() == "manifest.json"
        ):
            raise HTTPException(status_code=400, detail={"code": "BAD_FILENAME", "message": "Invalid filename."})
        try:
            pdir = request.app.state.store.project_dir(project_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "BAD_PROJECT", "message": str(exc)})
        target = (pdir / filename).resolve()
        if not target.is_relative_to(pdir.resolve()) or not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "File not found."})
        return FileResponse(target, headers={"X-Content-Type-Options": "nosniff"})

    return api
