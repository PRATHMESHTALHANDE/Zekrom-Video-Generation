"""Single-generation endpoints and live job WebSocket stream."""

from __future__ import annotations

import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status

from ..schemas import GenerateRequest, JobCreatedResponse, JobSnapshot
from .security import verify_session_token, verify_ws_security


def build_generate_router() -> tuple[APIRouter, APIRouter]:
    api = APIRouter(prefix="/api", tags=["generate"])
    ws = APIRouter(tags=["ws"])

    @api.post("/generate", response_model=JobCreatedResponse, dependencies=[Depends(verify_session_token)])
    async def generate(req: GenerateRequest, request: Request) -> JobCreatedResponse:
        snap = request.app.state.runner.spawn_generate(req)
        return JobCreatedResponse(job_id=snap.job_id, status=snap.status)

    @api.get("/jobs", response_model=list[JobSnapshot])
    async def list_jobs(request: Request, limit: int = 50) -> list[JobSnapshot]:
        return request.app.state.hub.list_jobs(limit=min(200, max(1, limit)))

    @api.get("/jobs/{job_id}", response_model=JobSnapshot)
    async def get_job(job_id: str, request: Request) -> JobSnapshot:
        snap = request.app.state.hub.jobs.get(job_id)
        if not snap:
            raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": "Job not found."})
        return snap

    @api.post("/jobs/{job_id}/cancel", dependencies=[Depends(verify_session_token)])
    async def cancel_job(job_id: str, request: Request) -> dict[str, bool]:
        ok = await request.app.state.runner.cancel_job(job_id)
        if not ok:
            raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": "Job not found."})
        return {"cancelled": True}

    @ws.websocket("/ws/jobs/{job_id}")
    async def job_ws(websocket: WebSocket, job_id: str) -> None:
        if not verify_ws_security(websocket):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await websocket.accept()
        hub = websocket.app.state.hub
        current = hub.jobs.get(job_id)
        if current is None:
            await websocket.send_json({"type": "error", "job_id": job_id, "message": "Job not found"})
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        await websocket.send_json({"type": "snapshot", **current.model_dump(mode="json")})
        q = hub.subscribe(job_id)
        try:
            while True:
                try:
                    snap = await asyncio.wait_for(q.get(), timeout=15.0)
                    await websocket.send_json({"type": "update", **snap.model_dump(mode="json")})
                    if snap.status in ("done", "failed", "cancelled", "paused"):
                        break
                except asyncio.TimeoutError:
                    await websocket.send_json({"type": "ping", "job_id": job_id})
        except WebSocketDisconnect:
            pass
        finally:
            hub.unsubscribe(job_id, q)

    return api, ws
