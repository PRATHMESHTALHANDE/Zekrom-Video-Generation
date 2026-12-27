"""Phase-batched orchestration runner with live job broadcasts,
4-step OOM/WDDM-timeout degradation ladder, animatic-first long-video execution,
bounded last-frame continuation, and clean cancellation."""

from __future__ import annotations

import asyncio
import logging
import random
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..config import Settings
from ..gpu_guard import GpuGuard
from ..manifest import ManifestStore
from ..prompt_compiler import compile_prompt
from ..schemas import (
    CreateProjectRequest,
    GenerateRequest,
    JobSnapshot,
    ProjectManifest,
    SemanticPromptSlots,
    ShotRecord,
    utc_now_iso,
)
from .comfy_client import (
    ComfyCancelledError,
    ComfyClient,
    ComfyOomError,
    ComfyTimeoutError,
    load_workflow_template,
)
from .media_service import MediaService
from .ollama_service import OllamaService

logger = logging.getLogger(__name__)

JobListener = Callable[[JobSnapshot], Awaitable[None]]


class JobHub:
    """In-memory job tracker + async subscriber pub/sub for WebSocket updates."""

    def __init__(self) -> None:
        self.jobs: dict[str, JobSnapshot] = {}
        self.cancel_events: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[Any]] = {}
        self._subscribers: dict[str, set[asyncio.Queue[JobSnapshot]]] = {}

    def create(self, kind: str, project_id: str | None = None) -> JobSnapshot:
        job_id = uuid.uuid4().hex[:12]
        snap = JobSnapshot(job_id=job_id, kind=kind, project_id=project_id, status="queued", phase="queued")
        self.jobs[job_id] = snap
        self.cancel_events[job_id] = asyncio.Event()
        return snap

    def subscribe(self, job_id: str) -> asyncio.Queue[JobSnapshot]:
        q: asyncio.Queue[JobSnapshot] = asyncio.Queue(maxsize=64)
        self._subscribers.setdefault(job_id, set()).add(q)
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue[JobSnapshot]) -> None:
        subs = self._subscribers.get(job_id)
        if subs:
            subs.discard(q)

    async def emit(self, job_id: str, **updates: Any) -> JobSnapshot:
        snap = self.jobs[job_id]
        updates["ts"] = utc_now_iso()
        new_snap = snap.model_copy(update=updates)
        self.jobs[job_id] = new_snap
        for q in list(self._subscribers.get(job_id, ())):
            try:
                q.put_nowait(new_snap)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(new_snap)
                except Exception:
                    pass
        return new_snap

    def list_jobs(self, limit: int = 50) -> list[JobSnapshot]:
        items = sorted(self.jobs.values(), key=lambda j: j.ts, reverse=True)
        return items[:limit]


class PipelineRunner:
    def __init__(
        self,
        settings: Settings,
        manifest_store: ManifestStore,
        gpu_guard: GpuGuard,
        ollama: OllamaService,
        comfy: ComfyClient,
        media: MediaService,
        hub: JobHub,
    ) -> None:
        self.settings = settings
        self.store = manifest_store
        self.gpu_guard = gpu_guard
        self.ollama = ollama
        self.comfy = comfy
        self.media = media
        self.hub = hub

    def _pick_checkpoint(self, style: str, model_key: str | None = None) -> str:
        if model_key:
            return model_key
        return (
            self.settings.default_anime_ckpt
            if style == "anime"
            else self.settings.default_realistic_ckpt
        )

    def _pick_t2i_workflow(self, checkpoint: str) -> str:
        """Auto-route SDXL / >4GB checkpoints to tiled-VAE workflow so they fit 4 GB VRAM or CPU."""
        low = checkpoint.lower()
        if any(tag in low for tag in ("sdxl", "xl", "illustrious", "noobai", "pony", "lustify", "unfilteredai")):
            return "t2i_sdxl_lowvram"
        ckpt_path = self.settings.vendor_comfy_dir / "models" / "checkpoints" / checkpoint
        if ckpt_path.exists() and ckpt_path.stat().st_size > 4_000_000_000:
            return "t2i_sdxl_lowvram"
        return "t2i_sd15"

    def _resolve_seed(self, seed: int) -> int:
        return seed if seed >= 0 else random.randint(1, 2_147_483_646)

    def _resolve_mode(self, req: GenerateRequest) -> str:
        if req.mode != "auto":
            return req.mode
        return "i2i" if req.input_image_id else "t2i"

    def spawn_generate(self, req: GenerateRequest) -> JobSnapshot:
        snap = self.hub.create(kind="generate")
        task = asyncio.create_task(self._run_generate(snap.job_id, req))
        self.hub.tasks[snap.job_id] = task
        return snap

    def spawn_create_project(self, req: CreateProjectRequest) -> tuple[JobSnapshot, ProjectManifest]:
        project_id = uuid.uuid4().hex[:10]
        project = ProjectManifest(
            project_id=project_id,
            title=req.title,
            premise=req.premise,
            style=req.style,
            device=req.device,
            character_bible=req.character_bible,
            character_token_block=req.character_bible,
            width=req.width,
            height=req.height,
            fps=req.fps,
            crossfade_sec=req.crossfade_sec,
            llm_model=req.llm_model or self.settings.llm_model,
            checkpoint=self._pick_checkpoint(req.style),
            motion_module=self.settings.default_motion_module,
        )
        self.store.save_project(project)
        snap = self.hub.create(kind="plan_project", project_id=project_id)
        task = asyncio.create_task(self._run_plan_project(snap.job_id, project_id, req))
        self.hub.tasks[snap.job_id] = task
        return snap, project

    def spawn_animatic(self, project_id: str) -> JobSnapshot:
        snap = self.hub.create(kind="render_animatic", project_id=project_id)
        task = asyncio.create_task(self._run_render_animatic(snap.job_id, project_id))
        self.hub.tasks[snap.job_id] = task
        return snap

    def spawn_motion_pass(self, project_id: str, shot_ids: list[str] | None = None) -> JobSnapshot:
        snap = self.hub.create(kind="render_motion", project_id=project_id)
        task = asyncio.create_task(self._run_render_motion(snap.job_id, project_id, shot_ids))
        self.hub.tasks[snap.job_id] = task
        return snap

    def spawn_assemble(self, project_id: str) -> JobSnapshot:
        snap = self.hub.create(kind="assemble", project_id=project_id)
        task = asyncio.create_task(self._run_assemble(snap.job_id, project_id))
        self.hub.tasks[snap.job_id] = task
        return snap

    async def cancel_job(self, job_id: str) -> bool:
        ev = self.hub.cancel_events.get(job_id)
        snap = self.hub.jobs.get(job_id)
        if not ev or not snap:
            return False
        if snap.status in ("done", "failed", "cancelled", "paused"):
            return True
        ev.set()
        # Only interrupt ComfyUI if THIS job currently owns the GPU!
        owner = self.gpu_guard.active_owner or ""
        if job_id in owner or (snap.project_id and snap.project_id in owner and snap.status == "running_comfy"):
            await self.comfy.interrupt_and_clear()
        return True

    # ------------------------------------------------------------------
    # Single Generation Job (T2I / I2I / T2V / I2V)
    # ------------------------------------------------------------------
    async def _run_generate(self, job_id: str, req: GenerateRequest) -> None:
        cancel = self.hub.cancel_events[job_id]
        mode = self._resolve_mode(req)
        is_video = mode in ("t2v", "i2v")
        seed = self._resolve_seed(req.seed)
        ckpt = self._pick_checkpoint(req.style, req.model_key)

        try:
            async with self.gpu_guard.acquire(f"generate:{job_id}"):
                image_path: Path | None = None
                image_context = req.manual_image_description or ""
                if req.input_image_id:
                    source, _, fname = req.input_image_id.partition(":")
                    image_path = self.store.resolve_asset_path(source, fname)
                    if not image_path.exists() or not image_path.is_file():
                        raise FileNotFoundError(f"Input image not found: {req.input_image_id}")
                    if image_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                        raise ValueError("input_image_id must reference an image file (PNG/JPEG/WebP).")
                elif mode in ("i2i", "i2v"):
                    raise ValueError(f"Mode '{mode}' requires an uploaded reference image.")

                # Phase A: Ollama (VLM -> unload -> LLM -> unload)
                if not req.raw_prompt_override and (req.enhance_prompt or (image_path and not image_context)):
                    if image_path and not image_context:
                        await self.hub.emit(job_id, status="running_llm", phase="vlm_analyze", progress=0.08, message="Analyzing sample image...")
                        desc, refused = await self.ollama.analyze_image(image_path, user_hint=req.prompt)
                        if refused:
                            await self.hub.emit(
                                job_id,
                                message="Standard VLM declined sample image; continuing with text prompt only.",
                            )
                        else:
                            image_context = desc

                    if cancel.is_set():
                        raise ComfyCancelledError("Cancelled.")

                    if req.enhance_prompt:
                        await self.hub.emit(job_id, status="running_llm", phase="llm_expand", progress=0.18, message="Expanding prompt with uncensored LLM...")
                        slots = await self.ollama.expand_to_slots(
                            req.prompt,
                            style=req.style,
                            image_context=image_context,
                            llm_model=req.llm_model,
                            unload_after=True,
                        )
                        compiled = compile_prompt(
                            slots,
                            req.style,
                            is_video=is_video,
                            custom_negative=req.negative_prompt,
                        )
                    else:
                        combined = f"{req.prompt}, {image_context}".strip(", ") if image_context else req.prompt
                        compiled = compile_prompt(
                            SemanticPromptSlots(),
                            req.style,
                            is_video=is_video,
                            custom_negative=req.negative_prompt,
                            raw_override=combined,
                        )
                else:
                    compiled = compile_prompt(
                        SemanticPromptSlots(),
                        req.style,
                        is_video=is_video,
                        custom_negative=req.negative_prompt,
                        raw_override=req.prompt,
                    )

                await self.hub.emit(job_id, status="unloading_llm", phase="unload_llm", progress=0.25, message="Verified LLM VRAM release.")
                await self.gpu_guard.unload_ollama_models()

                if cancel.is_set():
                    raise ComfyCancelledError("Cancelled.")

                ok_ram, ram_warn = self.gpu_guard.check_ram_gate(is_video=is_video)
                if not ok_ram and ram_warn:
                    await self.hub.emit(job_id, message=f"Warning: {ram_warn}")

                # Phase B: ComfyUI
                await self.hub.emit(job_id, status="running_comfy", phase="comfy_start", progress=0.3, message=f"Starting ComfyUI ({req.device.upper()})...")
                await self.gpu_guard.ensure_comfy_running(device=req.device)

                out_ext = ".mp4" if is_video else ".png"
                out_name = f"zk_{mode}_{uuid.uuid4().hex[:8]}{out_ext}"
                out_path = self.settings.outputs_dir / out_name

                comfy_input_name: str | None = None
                if image_path and mode in ("i2i", "i2v"):
                    comfy_input_name = await self.comfy.upload_image(image_path)

                async def _prog(step: int, total: int, _stage: str) -> None:
                    frac = 0.32 + 0.60 * (step / max(1, total))
                    await self.hub.emit(
                        job_id,
                        status="running_comfy",
                        phase="sampling",
                        progress=round(frac, 3),
                        step=step,
                        total_steps=total,
                        message=f"Sampling step {step}/{total}",
                    )

                if mode == "t2i":
                    tpl_name = self._pick_t2i_workflow(ckpt)
                    tpl = load_workflow_template(self.settings.workflows_dir, tpl_name)
                    params = {
                        "checkpoint": ckpt,
                        "positive": compiled.positive,
                        "negative": compiled.negative,
                        "width": req.width,
                        "height": req.height,
                        "seed": seed,
                        "steps": req.steps,
                        "cfg": req.cfg,
                        "filename_prefix": f"zk_{job_id}",
                    }
                    await self.comfy.run_workflow(
                        tpl, params, out_path, timeout_sec=self.settings.shot_timeout_sec_image, cancel_event=cancel, on_progress=_prog
                    )
                elif mode == "i2i":
                    tpl = load_workflow_template(self.settings.workflows_dir, "i2i_sd15")
                    params = {
                        "checkpoint": ckpt,
                        "positive": compiled.positive,
                        "negative": compiled.negative,
                        "input_image": comfy_input_name,
                        "width": req.width,
                        "height": req.height,
                        "seed": seed,
                        "steps": req.steps,
                        "cfg": req.cfg,
                        "denoise": req.denoise,
                        "filename_prefix": f"zk_{job_id}",
                    }
                    await self.comfy.run_workflow(
                        tpl, params, out_path, timeout_sec=self.settings.shot_timeout_sec_image, cancel_event=cancel, on_progress=_prog
                    )
                elif mode in ("t2v", "i2v"):
                    frames = max(8, min(24, int(round(req.duration_sec * req.fps))))
                    raw_clip = self.settings.comfy_tmp_dir / f"raw_{job_id}.mp4"
                    tpl_name = "i2v_animatediff_sd15" if (mode == "i2v" and comfy_input_name) else "t2v_animatediff_sd15"
                    tpl = load_workflow_template(self.settings.workflows_dir, tpl_name)
                    params = {
                        "checkpoint": ckpt,
                        "motion_module": self.settings.default_motion_module,
                        "positive": compiled.positive,
                        "negative": compiled.negative,
                        "width": req.width,
                        "height": req.height,
                        "frames": frames,
                        "context_length": min(16, frames),
                        "context_overlap": 4 if frames >= 12 else 2,
                        "seed": seed,
                        "steps": min(req.steps, 20),
                        "cfg": req.cfg,
                        "fps": req.fps,
                        "filename_prefix": f"zk_{job_id}",
                    }
                    if tpl_name == "i2v_animatediff_sd15":
                        params["input_image"] = comfy_input_name
                        params["denoise"] = req.denoise

                    await self.comfy.run_workflow(
                        tpl, params, raw_clip, timeout_sec=self.settings.shot_timeout_sec_video, cancel_event=cancel, on_progress=_prog
                    )
                    await self.hub.emit(job_id, status="assembling", phase="normalize", progress=0.94, message="Normalizing MP4...")
                    await self.media.normalize_clip(raw_clip, out_path, width=req.width, height=req.height, fps=req.fps)
                    raw_clip.unlink(missing_ok=True)
                    await self.gpu_guard.note_video_shot_completed()

                self.store.save_output_meta(
                    out_path,
                    {
                        "mode": mode,
                        "style": req.style,
                        "user_prompt": req.prompt,
                        "compiled_prompt": compiled.positive,
                        "negative_prompt": compiled.negative,
                        "dialect": compiled.dialect,
                        "seed": seed,
                        "checkpoint": ckpt,
                        "width": req.width,
                        "height": req.height,
                        "created_at": utc_now_iso(),
                    },
                )
                await self.hub.emit(
                    job_id,
                    status="done",
                    phase="done",
                    progress=1.0,
                    artifact_path=str(out_path),
                    artifact_url=f"/api/assets/output/{out_name}",
                    artifact_kind="video" if is_video else "image",
                    message="Complete.",
                )
        except ComfyCancelledError as exc:
            await self.hub.emit(job_id, status="cancelled", phase="cancelled", message=str(exc))
        except Exception as exc:
            logger.exception("Generate job %s failed", job_id)
            await self.hub.emit(job_id, status="failed", phase="failed", error=str(exc), message=str(exc))

    # ------------------------------------------------------------------
    # Long-Video Project: Stage 1 (Two-Stage Map-Reduce Storyboard)
    # ------------------------------------------------------------------
    async def _run_plan_project(self, job_id: str, project_id: str, req: CreateProjectRequest) -> None:
        try:
            async with self.gpu_guard.acquire(f"plan:{project_id}"):
                await self.hub.emit(job_id, status="running_llm", phase="beat_sheet", progress=0.15, message="Drafting scene beat sheet...")
                beat_sheet, scene_results = await self.ollama.plan_storyboard_two_stage(
                    title=req.title,
                    premise=req.premise,
                    style=req.style,
                    character_bible=req.character_bible,
                    target_duration_sec=req.target_duration_sec,
                    llm_model=req.llm_model,
                )
                project = self.store.load_project(project_id)
                project.title = beat_sheet.title or project.title
                project.character_bible = beat_sheet.character_bible or project.character_bible
                project.character_token_block = project.character_bible

                shots: list[ShotRecord] = []
                idx = 0
                base_seed = random.randint(1000, 999_999)
                for scene, shots_plan in scene_results:
                    for draft in shots_plan.shots:
                        slots = SemanticPromptSlots(
                            subjects=draft.subjects,
                            action=draft.action,
                            setting=draft.setting or scene.location,
                            lighting=draft.lighting or scene.lighting,
                            camera=draft.camera,
                            mood=draft.mood,
                        )
                        compiled = compile_prompt(
                            slots,
                            project.style,
                            is_video=draft.motion_class != "still_kb",
                            character_token_block=project.character_token_block,
                        )
                        shots.append(
                            ShotRecord(
                                shot_id=uuid.uuid4().hex[:8],
                                shot_index=idx,
                                scene_index=scene.scene_index,
                                camera=draft.camera,
                                action=draft.action,
                                subjects=draft.subjects,
                                setting=slots.setting,
                                lighting=slots.lighting,
                                mood=draft.mood,
                                positive_prompt=compiled.positive,
                                negative_prompt=compiled.negative,
                                duration_sec=draft.duration_sec,
                                motion_class=draft.motion_class,
                                same_camera_as_prev=draft.same_camera_as_prev,
                                continuity_note=draft.continuity_note,
                                seed=base_seed + idx,
                                status="pending",
                            )
                        )
                        idx += 1

                project.shots = shots
                self.store.save_project(project)
                await self.hub.emit(
                    job_id,
                    status="done",
                    phase="done",
                    progress=1.0,
                    message=f"Planned {len(shots)} shots across {len(scene_results)} scenes.",
                )
        except Exception as exc:
            logger.exception("Storyboard planning failed for %s", project_id)
            await self.hub.emit(job_id, status="failed", phase="failed", error=str(exc), message=str(exc))

    # ------------------------------------------------------------------
    # Long-Video Project: Pass 1 (Animatic-First Keyframes + Ken Burns)
    # ------------------------------------------------------------------
    async def _run_render_animatic(self, job_id: str, project_id: str) -> None:
        cancel = self.hub.cancel_events[job_id]
        try:
            async with self.gpu_guard.acquire(f"animatic:{project_id}"):
                project = self.store.load_project(project_id)
                await self.gpu_guard.unload_ollama_models()
                await self.gpu_guard.ensure_comfy_running(device=project.device)
                pdir = self.store.project_dir(project_id)
                pdir.mkdir(parents=True, exist_ok=True)

                tpl = load_workflow_template(self.settings.workflows_dir, "t2i_sd15")
                total = max(1, len(project.shots))

                for shot in project.shots:
                    if cancel.is_set():
                        raise ComfyCancelledError("Animatic cancelled (completed shots saved).")
                    if shot.keyframe_path and Path(shot.keyframe_path).exists() and shot.status not in ("pending", "stale", "failed"):
                        continue

                    shot.status = "keyframe_running"
                    self.store.save_project(project)
                    await self.hub.emit(
                        job_id,
                        status="running_comfy",
                        phase="keyframes",
                        shot_index=shot.shot_index,
                        progress=round(shot.shot_index / total * 0.8, 3),
                        message=f"Keyframe {shot.shot_index + 1}/{total}",
                    )
                    kf_path = pdir / f"shot_{shot.shot_index:03d}_v{shot.version}_kf.png"
                    params = {
                        "checkpoint": project.checkpoint or self._pick_checkpoint(project.style),
                        "positive": shot.raw_prompt_override or shot.positive_prompt,
                        "negative": shot.negative_prompt,
                        "width": project.width,
                        "height": project.height,
                        "seed": shot.seed,
                        "steps": 18,
                        "cfg": 7.0,
                        "filename_prefix": f"zk_{project_id}_s{shot.shot_index}",
                    }
                    try:
                        await self.comfy.run_workflow(
                            tpl,
                            params,
                            kf_path,
                            timeout_sec=self.settings.shot_timeout_sec_image,
                            cancel_event=cancel,
                        )
                        shot.keyframe_path = str(kf_path)
                        shot.status = "keyframe_done"
                        shot.error = None
                    except ComfyCancelledError:
                        shot.status = "pending"
                        self.store.save_project(project)
                        raise
                    except Exception as exc:
                        shot.status = "failed"
                        shot.error = str(exc)
                        self.store.save_project(project)
                        raise
                    self.store.save_project(project)

                await self.hub.emit(job_id, status="assembling", phase="animatic_merge", progress=0.85, message="Building animatic rough cut...")
                clips: list[Path] = []
                for shot in project.shots:
                    if cancel.is_set():
                        raise ComfyCancelledError("Animatic cancelled.")
                    if not shot.keyframe_path:
                        continue
                    kb_path = pdir / f"shot_{shot.shot_index:03d}_v{shot.version}_animatic.mp4"
                    direction = "in" if shot.shot_index % 2 == 0 else "out"
                    await self.media.make_ken_burns_clip(
                        Path(shot.keyframe_path),
                        kb_path,
                        width=project.width,
                        height=project.height,
                        fps=project.fps,
                        duration_sec=shot.duration_sec,
                        zoom_direction=direction,
                    )
                    clips.append(kb_path)
                    if shot.motion_class == "still_kb":
                        shot.clip_path = str(kb_path)
                        shot.status = "done"
                        self.store.save_project(project)

                project.assembly_version += 1
                animatic_name = f"proj_{project_id}_animatic_v{project.assembly_version}.mp4"
                animatic_out = self.settings.outputs_dir / animatic_name
                await self.media.tree_merge_clips(
                    clips,
                    animatic_out,
                    width=project.width,
                    height=project.height,
                    fps=project.fps,
                    crossfade_sec=project.crossfade_sec,
                )
                project.animatic_path = str(animatic_out)
                self.store.save_project(project)
                await self.hub.emit(
                    job_id,
                    status="done",
                    phase="done",
                    progress=1.0,
                    artifact_path=str(animatic_out),
                    artifact_url=f"/api/assets/output/{animatic_name}",
                    artifact_kind="video",
                    message="Animatic rough cut ready!",
                )
        except ComfyCancelledError as exc:
            await self.hub.emit(job_id, status="paused", phase="paused", message=str(exc))
        except Exception as exc:
            logger.exception("Animatic failed for %s", project_id)
            await self.hub.emit(job_id, status="failed", phase="failed", error=str(exc), message=str(exc))

    # ------------------------------------------------------------------
    # Long-Video Project: Pass 2 (Selective Motion Promotion + 4-Step OOM Ladder)
    # ------------------------------------------------------------------
    async def _run_render_motion(
        self,
        job_id: str,
        project_id: str,
        shot_ids: list[str] | None,
    ) -> None:
        cancel = self.hub.cancel_events[job_id]
        try:
            async with self.gpu_guard.acquire(f"motion:{project_id}"):
                project = self.store.load_project(project_id)
                await self.gpu_guard.unload_ollama_models()
                await self.gpu_guard.ensure_comfy_running(device=project.device)
                pdir = self.store.project_dir(project_id)
                targets = [
                    s
                    for s in project.shots
                    if (
                        (shot_ids is not None and s.shot_id in shot_ids)
                        or (
                            shot_ids is None
                            and s.status in ("motion_pending", "keyframe_done", "stale", "failed")
                            and s.motion_class != "still_kb"
                        )
                    )
                ]
                total = max(1, len(targets))
                tpl = load_workflow_template(self.settings.workflows_dir, "i2v_animatediff_sd15")
                consecutive_hops = 0
                prev_clip: Path | None = None
                prev_shot_index: int | None = None

                for i, shot in enumerate(targets):
                    if cancel.is_set():
                        raise ComfyCancelledError("Motion pass paused (completed shots saved).")

                    shot.status = "motion_running"
                    self.store.save_project(project)
                    await self.hub.emit(
                        job_id,
                        status="running_comfy",
                        phase="motion",
                        shot_index=shot.shot_index,
                        progress=round(i / total * 0.9, 3),
                        message=f"Animating shot {shot.shot_index + 1} ({i + 1}/{total}, {shot.motion_class})",
                    )

                    try:
                        # CRITICAL: Ensure ComfyUI is alive after any prior adaptive restart!
                        await self.gpu_guard.ensure_comfy_running(device=project.device)

                        # Bounded & ADJACENT last-frame continuation (max 2-3 hops to prevent drift spiral)
                        use_last_frame = (
                            shot.same_camera_as_prev
                            and prev_shot_index == shot.shot_index - 1
                            and prev_clip is not None
                            and prev_clip.exists()
                            and consecutive_hops < self.settings.max_last_frame_hops
                        )
                        if use_last_frame and prev_clip is not None:
                            seed_img = pdir / f"shot_{shot.shot_index:03d}_lastframe.png"
                            await self.media.extract_last_frame(prev_clip, seed_img)
                            consecutive_hops += 1
                        else:
                            seed_img = Path(shot.keyframe_path) if shot.keyframe_path else None
                            consecutive_hops = 0

                        if not seed_img or not seed_img.exists():
                            shot.status = "failed"
                            shot.error = "Missing keyframe image; run animatic pass first."
                            prev_clip = None
                            prev_shot_index = None
                            self.store.save_project(project)
                            continue

                        clip_out = pdir / f"shot_{shot.shot_index:03d}_v{shot.version}_clip.mp4"
                        raw_out = self.settings.comfy_tmp_dir / f"raw_{project_id}_{shot.shot_index}_{shot.version}.mp4"
                        uploaded_name = await self.comfy.upload_image(seed_img)
                    except ComfyCancelledError:
                        shot.status = "keyframe_done" if shot.keyframe_path else "pending"
                        self.store.save_project(project)
                        raise
                    except Exception as exc:
                        shot.status = "failed"
                        shot.error = str(exc)
                        prev_clip = None
                        prev_shot_index = None
                        self.store.save_project(project)
                        raise

                    # 4-step OOM / WDDM-stall degradation ladder
                    ladder = [
                        {"width": project.width, "height": project.height, "ctx": 16, "frames": 16},
                        {"width": max(256, (int(project.width * 0.75) // 8) * 8), "height": max(256, (int(project.height * 0.75) // 8) * 8), "ctx": 16, "frames": 16},
                        {"width": max(256, (int(project.width * 0.75) // 8) * 8), "height": max(256, (int(project.height * 0.75) // 8) * 8), "ctx": 8, "frames": 12},
                    ]
                    succeeded = False
                    last_err: str | None = None
                    for tier_idx, tier in enumerate(ladder):
                        try:
                            if tier_idx > 0:
                                await self.gpu_guard.free_comfy_memory()
                                self.gpu_guard.stop_comfy_process()
                                await self.gpu_guard.ensure_comfy_running(device=project.device)
                                uploaded_name = await self.comfy.upload_image(seed_img)

                            frames = int(tier["frames"])
                            ctx = min(int(tier["ctx"]), frames)
                            params = {
                                "checkpoint": project.checkpoint or self._pick_checkpoint(project.style),
                                "motion_module": project.motion_module or self.settings.default_motion_module,
                                "positive": shot.raw_prompt_override or shot.positive_prompt,
                                "negative": shot.negative_prompt,
                                "input_image": uploaded_name,
                                "width": tier["width"],
                                "height": tier["height"],
                                "frames": frames,
                                "context_length": ctx,
                                "context_overlap": 4 if ctx >= 12 else 2,
                                "seed": shot.seed,
                                "steps": 14 if tier_idx > 0 else 16,
                                "cfg": 7.0,
                                "denoise": 0.62,
                                "fps": project.fps,
                                "filename_prefix": f"zk_{project_id}_m{shot.shot_index}",
                            }
                            await self.comfy.run_workflow(
                                tpl,
                                params,
                                raw_out,
                                timeout_sec=self.settings.shot_timeout_sec_video,
                                cancel_event=cancel,
                            )
                            if shot.motion_class == "loop_hold":
                                await self.media.make_loop_hold(
                                    raw_out,
                                    clip_out,
                                    width=project.width,
                                    height=project.height,
                                    fps=project.fps,
                                    target_duration_sec=shot.duration_sec,
                                )
                            else:
                                await self.media.normalize_clip(
                                    raw_out,
                                    clip_out,
                                    width=project.width,
                                    height=project.height,
                                    fps=project.fps,
                                    target_duration_sec=shot.duration_sec,
                                )
                            raw_out.unlink(missing_ok=True)
                            shot.clip_path = str(clip_out)
                            shot.status = "done"
                            shot.degraded_reason = f"Fallback ladder tier {tier_idx}" if tier_idx > 0 else None
                            shot.error = None
                            prev_clip = clip_out
                            prev_shot_index = shot.shot_index
                            succeeded = True
                            if i < len(targets) - 1:
                                await self.gpu_guard.note_video_shot_completed()
                            break
                        except ComfyCancelledError:
                            shot.status = "keyframe_done"
                            self.store.save_project(project)
                            raise
                        except (ComfyOomError, ComfyTimeoutError) as exc:
                            last_err = str(exc)
                            logger.warning("Shot %d ladder tier %d hit %s", shot.shot_index, tier_idx, last_err)

                    if not succeeded:
                        # Step 4 of ladder: keep batch alive with Ken Burns degraded animatic!
                        await self.media.make_ken_burns_clip(
                            seed_img,
                            clip_out,
                            width=project.width,
                            height=project.height,
                            fps=project.fps,
                            duration_sec=shot.duration_sec,
                        )
                        shot.clip_path = str(clip_out)
                        shot.status = "degraded_animatic"
                        shot.degraded_reason = f"OOM/Timeout fallback to animatic: {last_err}"
                        shot.error = None
                        prev_clip = None
                        prev_shot_index = None
                        consecutive_hops = 0

                    self.store.save_project(project)

                await self.hub.emit(
                    job_id,
                    status="done",
                    phase="done",
                    progress=1.0,
                    message="Motion pass complete. Ready to assemble final video.",
                )
        except ComfyCancelledError as exc:
            await self.hub.emit(job_id, status="paused", phase="paused", message=str(exc))
        except Exception as exc:
            logger.exception("Motion pass failed for %s", project_id)
            await self.hub.emit(job_id, status="failed", phase="failed", error=str(exc), message=str(exc))

    # ------------------------------------------------------------------
    # Long-Video Project: Final Assembly (FFmpeg 9.0 Tree Merge)
    # ------------------------------------------------------------------
    async def _run_assemble(self, job_id: str, project_id: str) -> None:
        cancel = self.hub.cancel_events[job_id]
        try:
            async with self.gpu_guard.acquire(f"assemble:{project_id}"):
                project = self.store.load_project(project_id)
                pdir = self.store.project_dir(project_id)
                clips: list[Path] = []
                for shot in project.shots:
                    if cancel.is_set():
                        raise ComfyCancelledError("Assembly cancelled.")
                    if shot.clip_path and Path(shot.clip_path).exists():
                        clips.append(Path(shot.clip_path))
                    elif shot.keyframe_path and Path(shot.keyframe_path).exists():
                        kb_path = pdir / f"shot_{shot.shot_index:03d}_v{shot.version}_animatic.mp4"
                        if not kb_path.exists():
                            await self.media.make_ken_burns_clip(
                                Path(shot.keyframe_path),
                                kb_path,
                                width=project.width,
                                height=project.height,
                                fps=project.fps,
                                duration_sec=shot.duration_sec,
                            )
                        clips.append(kb_path)
                if not clips:
                    raise RuntimeError("No rendered shots available to assemble.")

                await self.hub.emit(job_id, status="assembling", phase="tree_merge", progress=0.4, message=f"Assembling {len(clips)} shots...")
                project.assembly_version += 1
                out_name = f"proj_{project_id}_final_v{project.assembly_version}.mp4"
                out_path = self.settings.outputs_dir / out_name
                await self.media.tree_merge_clips(
                    clips,
                    out_path,
                    width=project.width,
                    height=project.height,
                    fps=project.fps,
                    crossfade_sec=project.crossfade_sec,
                )
                project.final_video_path = str(out_path)
                self.store.save_project(project)
                await self.hub.emit(
                    job_id,
                    status="done",
                    phase="done",
                    progress=1.0,
                    artifact_path=str(out_path),
                    artifact_url=f"/api/assets/output/{out_name}",
                    artifact_kind="video",
                    message="Final video assembled!",
                )
        except ComfyCancelledError as exc:
            await self.hub.emit(job_id, status="cancelled", phase="cancelled", message=str(exc))
        except Exception as exc:
            logger.exception("Assemble failed for %s", project_id)
            await self.hub.emit(job_id, status="failed", phase="failed", error=str(exc), message=str(exc))
