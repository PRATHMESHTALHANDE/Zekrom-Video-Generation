"""System status, RAM/VRAM warnings, manual memory free, and model discovery."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..schemas import SystemStatusResponse
from .security import verify_session_token


def build_system_router() -> APIRouter:
    api = APIRouter(prefix="/api", tags=["system"])

    @api.get("/system/status", response_model=SystemStatusResponse)
    async def system_status(request: Request) -> SystemStatusResponse:
        guard = request.app.state.gpu_guard
        ollama = request.app.state.ollama
        media = request.app.state.media

        import asyncio

        gpu = await asyncio.to_thread(guard.gpu_stats)
        ram_avail, ram_total = guard.ram_stats()
        disk_free = guard.disk_free_gb()
        ollama_ok = await ollama.reachable()
        loaded = (await guard.ollama_loaded_models() or []) if ollama_ok else []
        available = await ollama.list_models() if ollama_ok else []
        comfy_ok = await guard.comfy_reachable()

        warnings: list[str] = []
        ok_ram, ram_warn = guard.check_ram_gate(is_video=True)
        if not ok_ram and ram_warn:
            warnings.append(ram_warn)
        if not ollama_ok:
            warnings.append("Ollama is not reachable at http://127.0.0.1:11434.")
        if not comfy_ok:
            warnings.append("ComfyUI is idle / not yet started (starts automatically on render if enabled).")

        return SystemStatusResponse(
            gpu_name=gpu.name,
            vram_used_mb=gpu.used_mb,
            vram_total_mb=gpu.total_mb,
            vram_free_mb=gpu.free_mb,
            ram_avail_gb=ram_avail,
            ram_total_gb=ram_total,
            disk_free_gb=disk_free,
            active_gpu_owner=guard.active_owner,
            ollama_reachable=ollama_ok,
            ollama_loaded_models=loaded,
            ollama_available_models=available,
            comfy_reachable=comfy_ok,
            nvenc_available=media.probe_nvenc(),
            warnings=warnings,
        )

    @api.post("/system/free", dependencies=[Depends(verify_session_token)])
    async def free_memory(request: Request) -> dict[str, object]:
        guard = request.app.state.gpu_guard
        await guard.unload_ollama_models()
        await guard.free_comfy_memory()
        gpu = guard.gpu_stats()
        return {"ok": True, "vram_used_mb": gpu.used_mb, "vram_free_mb": gpu.free_mb}

    @api.get("/models")
    async def list_models(request: Request) -> dict[str, object]:
        settings = request.app.state.settings
        ckpt_dir = settings.vendor_comfy_dir / "models" / "checkpoints"
        mm_dir = settings.vendor_comfy_dir / "models" / "animatediff_models"
        checkpoints = sorted(p.name for p in ckpt_dir.glob("*.safetensors")) if ckpt_dir.exists() else []
        motion_modules = sorted(p.name for p in mm_dir.glob("*.safetensors")) if mm_dir.exists() else []
        ollama_models = await request.app.state.ollama.list_models()
        return {
            "ollama_models": ollama_models,
            "checkpoints": checkpoints,
            "motion_modules": motion_modules,
            "defaults": {
                "llm_model": settings.llm_model,
                "vlm_model": settings.vlm_model,
                "anime_checkpoint": settings.default_anime_ckpt,
                "realistic_checkpoint": settings.default_realistic_ckpt,
                "motion_module": settings.default_motion_module,
            },
        }

    return api
