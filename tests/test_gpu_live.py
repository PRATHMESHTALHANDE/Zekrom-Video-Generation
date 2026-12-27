"""Opt-in live GPU / Ollama / ComfyUI smoke tests.
Run with: backend\\.venv\\Scripts\\python.exe -m pytest tests/test_gpu_live.py -v -m gpu
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.gpu_guard import GpuGuard
from app.services.comfy_client import ComfyClient, load_workflow_template


@pytest.mark.gpu
@pytest.mark.asyncio
async def test_live_comfy_object_info_matches_templates() -> None:
    cfg = Settings()
    guard = GpuGuard(cfg)
    if not await guard.comfy_reachable():
        pytest.skip("ComfyUI is not running locally at 127.0.0.1:8188")
    client = ComfyClient(cfg)
    for name in ("t2i_sd15", "i2i_sd15", "t2v_animatediff_sd15", "i2v_animatediff_sd15"):
        tpl = load_workflow_template(cfg.workflows_dir, name)
        missing = await client.validate_template_against_server(tpl)
        assert not missing, f"Missing ComfyUI nodes for {name}: {missing}"
