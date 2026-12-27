"""Zekrom Studio backend configuration (127.0.0.1 local-only, 4 GB VRAM safe)."""

from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ZEKROM_",
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8000
    session_token: str = ""

    # Paths (all resolved cleanly; safe with spaces like "AI Projects")
    repo_root: Path = REPO_ROOT
    data_dir: Path = REPO_ROOT / "data"
    vendor_comfy_dir: Path = REPO_ROOT / "vendor" / "ComfyUI"
    workflows_dir: Path = REPO_ROOT / "backend" / "workflows"
    frontend_dist_dir: Path = REPO_ROOT / "frontend" / "dist"

    # External local engines (strictly IPv4 127.0.0.1 to avoid Windows ::1 mismatch)
    ollama_url: str = "http://127.0.0.1:11434"
    comfy_host: str = "127.0.0.1"
    comfy_port: int = 8188
    autostart_comfy: bool = False

    # Model defaults (4 GB VRAM safe; users may select any model or CPU mode)
    default_compute_device: str = "gpu"
    llm_model: str = "huihui_ai/qwen3-abliterated:4b"
    vlm_model: str = "qwen3-vl:4b"
    default_anime_ckpt: str = "Counterfeit-V3.0_fp16.safetensors"
    default_realistic_ckpt: str = "Realistic_Vision_V6.0_NV_B1_fp16.safetensors"
    default_motion_module: str = "v3_sd15_mm.safetensors"
    ollama_num_ctx: int = 4096

    # Hardware safety guardrails (RTX 3050 4 GB VRAM / 15.6 GB RAM)
    min_free_ram_gb_image: float = 2.0
    min_free_ram_gb_video: float = 3.0
    comfy_restart_every_n_video_shots: int = 12
    shot_timeout_sec_image: int = 180
    shot_timeout_sec_video: int = 420
    max_storyboard_scenes: int = 12
    max_storyboard_shots: int = 120
    max_last_frame_hops: int = 3
    vlm_max_image_px: int = 512
    vlm_max_frames: int = 6

    # Upload limits
    max_image_upload_bytes: int = 25 * 1024 * 1024  # 25 MB
    max_video_upload_bytes: int = 200 * 1024 * 1024  # 200 MB
    max_image_pixels: int = 25_000_000

    # FFmpeg
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    video_crf: int = 18
    video_preset: str = "medium"

    @property
    def comfy_http_url(self) -> str:
        return f"http://{self.comfy_host}:{self.comfy_port}"

    @property
    def comfy_ws_url(self) -> str:
        return f"ws://{self.comfy_host}:{self.comfy_port}/ws"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def comfy_in_dir(self) -> Path:
        return self.data_dir / "comfy_in"

    @property
    def comfy_out_dir(self) -> Path:
        return self.data_dir / "comfy_out"

    @property
    def comfy_tmp_dir(self) -> Path:
        return self.data_dir / "comfy_tmp"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.uploads_dir,
            self.outputs_dir,
            self.projects_dir,
            self.comfy_in_dir,
            self.comfy_out_dir,
            self.comfy_tmp_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()
