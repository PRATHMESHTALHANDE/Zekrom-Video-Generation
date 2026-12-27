"""Pydantic schemas for Zekrom Studio API, semantic slots, storyboards, and WS events."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Enums / Literals
# ---------------------------------------------------------------------------
GenerationMode = Literal["auto", "t2i", "i2i", "t2v", "i2v"]
StylePreset = Literal["anime", "realistic"]
ComputeDevice = Literal["gpu", "cpu"]
MotionClass = Literal["still_kb", "loop_hold", "limited_anime", "hero_i2v"]
ShotStatus = Literal[
    "pending",
    "keyframe_running",
    "keyframe_done",
    "motion_pending",
    "motion_running",
    "done",
    "degraded_animatic",
    "failed",
    "stale",
]
JobStatus = Literal[
    "queued",
    "running_llm",
    "unloading_llm",
    "running_comfy",
    "assembling",
    "done",
    "failed",
    "cancelled",
    "paused",
]


# ---------------------------------------------------------------------------
# Error Envelope
# ---------------------------------------------------------------------------
class ErrorEnvelope(BaseModel):
    code: str
    message: str
    detail: Any = None


# ---------------------------------------------------------------------------
# LLM Semantic Slot & Two-Stage Storyboard Schemas (flattened for Ollama)
# ---------------------------------------------------------------------------
class SemanticPromptSlots(BaseModel):
    """Structured slots emitted by the small uncensored LLM before prompt compilation."""

    subjects: list[str] = Field(default_factory=list, max_length=6)
    action: str = Field(default="", max_length=200)
    setting: str = Field(default="", max_length=160)
    lighting: str = Field(default="", max_length=120)
    camera: str = Field(default="medium shot", max_length=80)
    mood: str = Field(default="", max_length=100)
    style_tags: list[str] = Field(default_factory=list, max_length=8)


class SceneBeat(BaseModel):
    scene_index: int = Field(ge=0)
    title: str = Field(max_length=120)
    summary: str = Field(max_length=400)
    location: str = Field(default="", max_length=120)
    lighting: str = Field(default="", max_length=120)
    outfits_props: str = Field(default="", max_length=200)
    target_shots: int = Field(default=4, ge=1, le=8)


class BeatSheetPlan(BaseModel):
    title: str = Field(max_length=160)
    style: StylePreset = "anime"
    character_bible: str = Field(default="", max_length=400)
    scenes: list[SceneBeat] = Field(min_length=1, max_length=12)


class StoryboardShotDraft(BaseModel):
    camera: str = Field(default="medium shot", max_length=80)
    action: str = Field(max_length=240)
    subjects: list[str] = Field(default_factory=list, max_length=5)
    setting: str = Field(default="", max_length=160)
    lighting: str = Field(default="", max_length=120)
    mood: str = Field(default="", max_length=100)
    duration_sec: float = Field(default=3.0, ge=1.5, le=8.0)
    motion_class: MotionClass = "limited_anime"
    same_camera_as_prev: bool = False
    continuity_note: str = Field(default="", max_length=200)


class SceneShotsPlan(BaseModel):
    shots: list[StoryboardShotDraft] = Field(min_length=1, max_length=8)


# ---------------------------------------------------------------------------
# Project Manifest Models (atomic manifest.json)
# ---------------------------------------------------------------------------
class ShotRecord(BaseModel):
    shot_id: str
    shot_index: int = Field(ge=0)
    scene_index: int = Field(ge=0)
    camera: str = "medium shot"
    action: str = ""
    subjects: list[str] = Field(default_factory=list)
    setting: str = ""
    lighting: str = ""
    mood: str = ""
    positive_prompt: str = ""
    negative_prompt: str = ""
    raw_prompt_override: str | None = None
    duration_sec: float = 3.0
    motion_class: MotionClass = "limited_anime"
    same_camera_as_prev: bool = False
    continuity_note: str = ""
    seed: int = 42
    status: ShotStatus = "pending"
    keyframe_path: str | None = None
    clip_path: str | None = None
    version: int = 1
    degraded_reason: str | None = None
    error: str | None = None
    updated_at: str = Field(default_factory=utc_now_iso)


class ProjectManifest(BaseModel):
    project_id: str
    title: str
    premise: str
    style: StylePreset = "anime"
    device: ComputeDevice = "gpu"
    character_bible: str = ""
    character_token_block: str = ""
    width: int = 512
    height: int = 320
    fps: int = 8
    workflow_version: str = "1.0.0"
    llm_model: str = ""
    checkpoint: str = ""
    motion_module: str = ""
    crossfade_sec: float = 0.0
    animatic_path: str | None = None
    final_video_path: str | None = None
    assembly_version: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    shots: list[ShotRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# REST API Request / Response Models
# ---------------------------------------------------------------------------
class GenerateRequest(BaseModel):
    mode: GenerationMode = "auto"
    prompt: str = Field(min_length=1, max_length=2000)
    raw_prompt_override: bool = False
    enhance_prompt: bool = True
    style: StylePreset = "anime"
    device: ComputeDevice = "gpu"
    negative_prompt: str | None = None
    input_image_id: str | None = None
    manual_image_description: str | None = None
    width: int = Field(default=512, ge=256, le=2048)
    height: int = Field(default=512, ge=256, le=2048)
    steps: int = Field(default=20, ge=4, le=80)
    cfg: float = Field(default=7.0, ge=1.0, le=20.0)
    seed: int = Field(default=-1, ge=-1, le=2_147_483_647)
    fps: int = Field(default=8, ge=4, le=30)
    duration_sec: float = Field(default=2.0, ge=1.0, le=15.0)
    denoise: float = Field(default=0.65, ge=0.1, le=1.0)
    model_key: str | None = None
    llm_model: str | None = None

    @field_validator("width", "height")
    @classmethod
    def must_be_divisible_by_8(cls, value: int) -> int:
        return max(256, (value // 8) * 8)


class CreateProjectRequest(BaseModel):
    title: str = Field(default="Untitled Story", min_length=1, max_length=160)
    premise: str = Field(min_length=1, max_length=3000)
    style: StylePreset = "anime"
    device: ComputeDevice = "gpu"
    character_bible: str = Field(default="", max_length=400)
    target_duration_sec: int = Field(default=24, ge=6, le=1800)
    width: int = Field(default=512, ge=256, le=1536)
    height: int = Field(default=320, ge=256, le=1536)
    fps: int = Field(default=8, ge=4, le=24)
    crossfade_sec: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_model: str | None = None

    @field_validator("width", "height")
    @classmethod
    def must_be_even_mult8(cls, value: int) -> int:
        return max(256, (value // 8) * 8)


class PatchShotRequest(BaseModel):
    action: str | None = Field(default=None, max_length=240)
    camera: str | None = Field(default=None, max_length=80)
    setting: str | None = Field(default=None, max_length=160)
    lighting: str | None = Field(default=None, max_length=120)
    mood: str | None = Field(default=None, max_length=100)
    raw_prompt_override: str | None = Field(default=None, max_length=1000)
    duration_sec: float | None = Field(default=None, ge=1.5, le=8.0)
    motion_class: MotionClass | None = None
    seed: int | None = Field(default=None, ge=0, le=2_147_483_647)


class PromoteShotsRequest(BaseModel):
    shot_ids: list[str] = Field(default_factory=list)
    promote_all_non_still: bool = False


class JobSnapshot(BaseModel):
    job_id: str
    kind: str
    project_id: str | None = None
    status: JobStatus = "queued"
    phase: str = "queued"
    progress: float = 0.0
    step: int = 0
    total_steps: int = 0
    shot_index: int | None = None
    message: str = ""
    artifact_path: str | None = None
    artifact_url: str | None = None
    artifact_kind: Literal["image", "video"] | None = None
    error: str | None = None
    ts: str = Field(default_factory=utc_now_iso)


class JobCreatedResponse(BaseModel):
    job_id: str
    status: JobStatus


class AssetRecord(BaseModel):
    asset_id: str
    filename: str
    kind: Literal["image", "video"]
    source: Literal["upload", "output", "project"]
    url: str
    size_bytes: int
    created_at: str
    meta: dict[str, Any] = Field(default_factory=dict)


class SystemStatusResponse(BaseModel):
    gpu_name: str
    vram_used_mb: int
    vram_total_mb: int
    vram_free_mb: int
    ram_avail_gb: float
    ram_total_gb: float
    disk_free_gb: float
    active_gpu_owner: str | None
    ollama_reachable: bool
    ollama_loaded_models: list[str]
    ollama_available_models: list[str]
    comfy_reachable: bool
    nvenc_available: bool
    warnings: list[str] = Field(default_factory=list)


def flatten_schema_for_ollama(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline local $defs/$ref entries so Ollama GBNF grammar handles nested Pydantic models."""
    defs = schema.get("$defs", {})

    def _resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                ref_name = node["$ref"].split("/")[-1]
                return _resolve(dict(defs.get(ref_name, {})))
            return {k: _resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [_resolve(item) for item in node]
        return node

    return _resolve(schema)
