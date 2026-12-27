"""Tests for workflow API-format injection, manifest crash recovery, and OOM ladder fallback."""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.gpu_guard import GpuGuard
from app.manifest import ManifestStore
from app.schemas import ProjectManifest, ShotRecord
from app.services.comfy_client import ComfyOomError, inject_workflow_params, load_workflow_template
from app.services.media_service import MediaService
from app.services.ollama_service import OllamaService
from app.services.pipeline_runner import JobHub, PipelineRunner


def test_all_workflow_templates_are_api_format_and_inject_cleanly() -> None:
    wf_dir = Path(__file__).resolve().parents[1] / "backend" / "workflows"
    for name in ("t2i_sd15", "i2i_sd15", "t2v_animatediff_sd15", "i2v_animatediff_sd15", "t2i_sdxl_lowvram"):
        tpl = load_workflow_template(wf_dir, name)
        injected = inject_workflow_params(tpl, {"positive": "test prompt unique", "seed": 777})
        # Ensure original template was NOT mutated
        pos_node, pos_key = tpl.bindings["positive"]
        assert injected[pos_node]["inputs"][pos_key] == "test prompt unique"
        assert tpl.graph[pos_node]["inputs"][pos_key] != "test prompt unique"


def test_manifest_crash_recovery_resets_running_shots(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "data")
    store = ManifestStore(cfg)
    proj = ProjectManifest(
        project_id="proj1",
        title="Test",
        premise="Premise",
        shots=[
            ShotRecord(shot_id="s1", shot_index=0, scene_index=0, status="done", keyframe_path="kf.png"),
            ShotRecord(shot_id="s2", shot_index=1, scene_index=0, status="keyframe_running"),
            ShotRecord(shot_id="s3", shot_index=2, scene_index=0, status="motion_running", keyframe_path="kf3.png"),
        ],
    )
    store.save_project(proj)
    recovered = store.recover_stale_running_states()
    assert recovered == 2
    reloaded = store.load_project("proj1")
    assert reloaded.shots[0].status == "done"
    assert reloaded.shots[1].status == "pending"
    assert reloaded.shots[2].status == "keyframe_done"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg required for degraded_animatic")
def test_oom_ladder_degrades_gracefully_to_animatic(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "data", autostart_comfy=False)
    store = ManifestStore(cfg)
    guard = GpuGuard(cfg)
    ollama = OllamaService(cfg, guard)
    media = MediaService(cfg)
    hub = JobHub()

    class FakeComfy:
        async def upload_image(self, _p: Path) -> str:
            return "fake.png"

        async def interrupt_and_clear(self, _pid=None) -> None:
            return None

        async def run_workflow(self, *_a, **_kw):
            raise ComfyOomError("CUDA out of memory")

    # No-op comfy/ollama checks in isolated test
    async def _noop(*_a, **_kw):
        return None

    guard.unload_ollama_models = _noop  # type: ignore[method-assign]
    guard.ensure_comfy_running = _noop  # type: ignore[method-assign]
    guard.free_comfy_memory = _noop  # type: ignore[method-assign]
    guard.stop_comfy_process = lambda: None  # type: ignore[method-assign]

    pdir = store.project_dir("oomtest")
    pdir.mkdir(parents=True, exist_ok=True)
    kf = pdir / "shot_000_v1_kf.png"
    Image.new("RGB", (320, 200), (100, 140, 200)).save(kf)

    proj = ProjectManifest(
        project_id="oomtest",
        title="OOM Test",
        premise="p",
        width=320,
        height=200,
        fps=8,
        shots=[
            ShotRecord(
                shot_id="s1",
                shot_index=0,
                scene_index=0,
                status="motion_pending",
                motion_class="hero_i2v",
                keyframe_path=str(kf),
                duration_sec=1.5,
            )
        ],
    )
    store.save_project(proj)

    runner = PipelineRunner(cfg, store, guard, ollama, FakeComfy(), media, hub)  # type: ignore[arg-type]

    async def run() -> None:
        snap = runner.spawn_motion_pass("oomtest", ["s1"])
        await hub.tasks[snap.job_id]

    asyncio.run(run())

    updated = store.load_project("oomtest")
    assert updated.shots[0].status == "degraded_animatic"
    assert updated.shots[0].clip_path and Path(updated.shots[0].clip_path).exists()
