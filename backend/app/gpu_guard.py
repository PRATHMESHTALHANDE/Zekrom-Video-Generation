"""Single-GPU-owner lock, RAM/VRAM probe (pynvml/psutil), sleep prevention,
Ollama unload verifier (/api/ps), and ComfyUI subprocess supervisor."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator

import httpx
import psutil

from .config import Settings

logger = logging.getLogger(__name__)

# Windows SetThreadExecutionState flags
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


@dataclass
class GpuStats:
    name: str
    used_mb: int
    free_mb: int
    total_mb: int


class _SleepInhibitor:
    """Keeps Windows awake during active render queues while allowing screen off."""

    def __init__(self) -> None:
        self._active = False

    def acquire(self) -> None:
        if sys.platform != "win32" or self._active:
            return
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            self._active = True
        except Exception as exc:
            logger.debug("SetThreadExecutionState acquire failed: %s", exc)

    def release(self) -> None:
        if sys.platform != "win32" or not self._active:
            return
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            self._active = False
        except Exception as exc:
            logger.debug("SetThreadExecutionState release failed: %s", exc)


class GpuGuard:
    """Coordinates exclusive GPU access between Ollama and ComfyUI on a 4 GB laptop."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()
        self._active_owner: str | None = None
        self._sleep = _SleepInhibitor()
        self._comfy_proc: subprocess.Popen[bytes] | None = None
        self._current_comfy_device: str | None = None
        self._video_shots_since_restart = 0
        self._nvml_ready = False
        self._nvml_handle = None
        self._init_nvml()

    def _init_nvml(self) -> None:
        try:
            import pynvml  # type: ignore[import-untyped]

            pynvml.nvmlInit()
            self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._nvml_ready = True
        except Exception:
            self._nvml_ready = False

    @property
    def active_owner(self) -> str | None:
        return self._active_owner

    def gpu_stats(self) -> GpuStats:
        if self._nvml_ready and self._nvml_handle is not None:
            try:
                import pynvml  # type: ignore[import-untyped]

                name = pynvml.nvmlDeviceGetName(self._nvml_handle)
                if isinstance(name, bytes):
                    name = name.decode("utf-8", errors="ignore")
                mem = pynvml.nvmlDeviceGetMemoryInfo(self._nvml_handle)
                return GpuStats(
                    name=str(name),
                    used_mb=int(mem.used // (1024 * 1024)),
                    free_mb=int(mem.free // (1024 * 1024)),
                    total_mb=int(mem.total // (1024 * 1024)),
                )
            except Exception:
                pass
        # Fallback: single nvidia-smi probe
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.used,memory.free,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=3,
            ).strip()
            line = out.splitlines()[0]
            name, used, free, total = [p.strip() for p in line.split(",")]
            return GpuStats(name=name, used_mb=int(used), free_mb=int(free), total_mb=int(total))
        except Exception:
            return GpuStats(name="Unknown GPU", used_mb=0, free_mb=0, total_mb=0)

    def ram_stats(self) -> tuple[float, float]:
        vm = psutil.virtual_memory()
        return round(vm.available / 1024**3, 2), round(vm.total / 1024**3, 2)

    def disk_free_gb(self) -> float:
        usage = shutil.disk_usage(self.settings.data_dir)
        return round(usage.free / 1024**3, 1)

    def check_ram_gate(self, *, is_video: bool) -> tuple[bool, str | None]:
        avail_gb, total_gb = self.ram_stats()
        need = (
            self.settings.min_free_ram_gb_video
            if is_video
            else self.settings.min_free_ram_gb_image
        )
        if avail_gb < need:
            return (
                False,
                f"Low free RAM ({avail_gb:.1f} GB / {total_gb:.1f} GB). "
                f"Close heavy apps to reach >= {need:.1f} GB free to avoid SSD pagefile thrashing.",
            )
        return True, None

    @asynccontextmanager
    async def acquire(self, owner: str) -> AsyncIterator[None]:
        async with self._lock:
            self._active_owner = owner
            self._sleep.acquire()
            try:
                yield
            finally:
                self._active_owner = None
                self._sleep.release()

    # ------------------------------------------------------------------
    # Ollama lifecycle & verified unload
    # ------------------------------------------------------------------
    async def ollama_loaded_models(self) -> list[str] | None:
        """Return loaded model names, or None if /api/ps probe failed (never falsely report empty!)."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self.settings.ollama_url}/api/ps")
                resp.raise_for_status()
                models = resp.json().get("models", [])
                return [str(m.get("name", "")) for m in models if m.get("name")]
        except Exception as exc:
            logger.debug("Ollama /api/ps probe failed: %s", exc)
            return None

    async def unload_ollama_models(self, models: list[str] | None = None, timeout_sec: float = 15.0) -> None:
        """Explicitly unload Ollama models via keep_alive=0 and verify /api/ps responds with []."""
        targets = models if models is not None else (await self.ollama_loaded_models() or [])
        async with httpx.AsyncClient(timeout=10.0) as client:
            for model_name in targets:
                try:
                    await client.post(
                        f"{self.settings.ollama_url}/api/generate",
                        json={"model": model_name, "prompt": "", "keep_alive": 0, "stream": False},
                    )
                except Exception as exc:
                    logger.debug("Ollama unload request error for %s: %s", model_name, exc)

        if not targets:
            return
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            remaining = await self.ollama_loaded_models()
            if remaining is not None and not remaining:
                return
            await asyncio.sleep(0.5)

        logger.warning("Ollama models could not be confirmed unloaded after %.1fs.", timeout_sec)

    # ------------------------------------------------------------------
    # ComfyUI supervisor & /free cleanup
    # ------------------------------------------------------------------
    def comfy_launch_args(self, device: str = "gpu") -> list[str]:
        comfy_dir = self.settings.vendor_comfy_dir
        python_exe = comfy_dir / ".venv" / "Scripts" / "python.exe"
        if not python_exe.exists():
            python_exe = comfy_dir.parent / "python_embeded" / "python.exe"
        main_py = comfy_dir / "main.py"
        device_flags = (
            ["--cpu"]
            if device == "cpu"
            else ["--lowvram", "--force-fp16", "--reserve-vram", "0.5"]
        )
        return [
            str(python_exe),
            str(main_py),
            "--listen",
            self.settings.comfy_host,
            "--port",
            str(self.settings.comfy_port),
            *device_flags,
            "--disable-smart-memory",
            "--cache-none",
            "--disable-auto-launch",
            "--preview-method",
            "none",
            "--input-directory",
            str(self.settings.comfy_in_dir.resolve()),
            "--output-directory",
            str(self.settings.comfy_out_dir.resolve()),
            "--temp-directory",
            str(self.settings.comfy_tmp_dir.resolve()),
        ]

    async def comfy_reachable(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"{self.settings.comfy_http_url}/system_stats")
                return r.status_code == 200
        except Exception:
            return False

    async def ensure_comfy_running(self, startup_timeout_sec: float = 90.0, device: str | None = None) -> None:
        target_device = (device or self.settings.default_compute_device or "gpu").lower()
        if target_device not in ("gpu", "cpu"):
            target_device = "gpu"

        # Restart managed ComfyUI cleanly if user switched between GPU and CPU
        if (
            self._comfy_proc is not None
            and self._comfy_proc.poll() is None
            and self._current_comfy_device is not None
            and self._current_comfy_device != target_device
        ):
            logger.info("Switching ComfyUI device from %s -> %s", self._current_comfy_device, target_device)
            await self.free_comfy_memory()
            self.stop_comfy_process()

        if await self.comfy_reachable():
            return
        if not self.settings.autostart_comfy:
            raise RuntimeError(
                f"ComfyUI is not running at {self.settings.comfy_http_url}. "
                "Start it or enable ZEKROM_AUTOSTART_COMFY=1."
            )
        if self._comfy_proc is None or self._comfy_proc.poll() is not None:
            args = self.comfy_launch_args(device=target_device)
            logger.info("Starting ComfyUI subprocess (%s): %s", target_device, " ".join(args))
            self.settings.ensure_dirs()
            log_dir = self.settings.data_dir / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = open(log_dir / "comfyui.log", "ab")
            self._comfy_proc = subprocess.Popen(
                args,
                cwd=str(self.settings.vendor_comfy_dir),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                shell=False,
            )
            self._current_comfy_device = target_device
            log_file.close()
        deadline = time.monotonic() + startup_timeout_sec
        while time.monotonic() < deadline:
            if self._comfy_proc.poll() is not None:
                raise RuntimeError("ComfyUI exited unexpectedly during startup.")
            if await self.comfy_reachable():
                self._video_shots_since_restart = 0
                return
            await asyncio.sleep(1.0)
        raise RuntimeError(f"ComfyUI did not become ready within {startup_timeout_sec:.0f}s.")

    async def free_comfy_memory(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(
                    f"{self.settings.comfy_http_url}/free",
                    json={"unload_models": True, "free_memory": True},
                )
        except Exception as exc:
            logger.debug("ComfyUI /free failed: %s", exc)

    def stop_comfy_process(self) -> None:
        if self._comfy_proc is None:
            return
        pid = self._comfy_proc.pid
        if self._comfy_proc.poll() is None:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                self._comfy_proc.terminate()
                try:
                    self._comfy_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._comfy_proc.kill()
        self._comfy_proc = None
        self._current_comfy_device = None
        self._video_shots_since_restart = 0

    async def note_video_shot_completed(self) -> bool:
        """Return True if a scheduled hard ComfyUI restart was triggered to defragment RAM/VRAM."""
        self._video_shots_since_restart += 1
        avail_ram, _ = self.ram_stats()
        needs_restart = (
            self._video_shots_since_restart >= self.settings.comfy_restart_every_n_video_shots
            or avail_ram < 2.0
        )
        if needs_restart and self._comfy_proc is not None:
            logger.info(
                "Performing adaptive ComfyUI restart (shots=%d, avail_ram=%.2f GB)",
                self._video_shots_since_restart,
                avail_ram,
            )
            await self.free_comfy_memory()
            self.stop_comfy_process()
            return True
        return False
