"""Tests for single-GPU mutual exclusion, ComfyUI launch flags, and RAM gate."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.gpu_guard import GpuGuard


def test_gpu_guard_serializes_concurrent_jobs(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "data")
    guard = GpuGuard(cfg)
    events: list[str] = []

    async def worker(name: str, delay: float) -> None:
        async with guard.acquire(name):
            assert guard.active_owner == name
            events.append(f"start:{name}")
            await asyncio.sleep(delay)
            events.append(f"end:{name}")

    async def run() -> None:
        await asyncio.gather(worker("ollama", 0.05), worker("comfy", 0.02))

    asyncio.run(run())
    assert events in (
        ["start:ollama", "end:ollama", "start:comfy", "end:comfy"],
        ["start:comfy", "end:comfy", "start:ollama", "end:ollama"],
    )
    assert guard.active_owner is None


def test_comfy_launch_args_enforce_4gb_safety(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "data", vendor_comfy_dir=tmp_path / "vendor" / "ComfyUI")
    guard = GpuGuard(cfg)
    args = guard.comfy_launch_args("gpu")
    assert "--listen" in args and "127.0.0.1" in args
    assert "--lowvram" in args
    assert "--force-fp16" in args
    assert "--reserve-vram" in args
    assert "--disable-smart-memory" in args
    assert "--cache-none" in args
    assert "--preview-method" in args and "none" in args

    cpu_args = guard.comfy_launch_args("cpu")
    assert "--cpu" in cpu_args
    assert "--lowvram" not in cpu_args
    assert "--force-fp16" not in cpu_args


def test_ram_gate_flags_low_memory(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path / "data", min_free_ram_gb_video=9999.0)
    guard = GpuGuard(cfg)
    ok, warn = guard.check_ram_gate(is_video=True)
    assert ok is False
    assert warn and "Low free RAM" in warn
