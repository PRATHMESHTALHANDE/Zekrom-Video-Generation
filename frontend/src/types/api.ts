export type GenerationMode = "auto" | "t2i" | "i2i" | "t2v" | "i2v";
export type StylePreset = "anime" | "realistic";
export type ComputeDevice = "gpu" | "cpu";
export type MotionClass = "still_kb" | "loop_hold" | "limited_anime" | "hero_i2v";

export interface JobSnapshot {
  job_id: string;
  kind: string;
  project_id?: string | null;
  status: string;
  phase: string;
  progress: number;
  step: number;
  total_steps: number;
  shot_index?: number | null;
  message: string;
  artifact_path?: string | null;
  artifact_url?: string | null;
  artifact_kind?: "image" | "video" | null;
  error?: string | null;
  ts: string;
}

export interface ShotRecord {
  shot_id: string;
  shot_index: number;
  scene_index: number;
  camera: string;
  action: string;
  setting: string;
  lighting: string;
  mood: string;
  positive_prompt: string;
  raw_prompt_override?: string | null;
  duration_sec: number;
  motion_class: MotionClass;
  status: string;
  keyframe_path?: string | null;
  clip_path?: string | null;
  degraded_reason?: string | null;
  error?: string | null;
  version: number;
}

export interface ProjectManifest {
  project_id: string;
  title: string;
  premise: string;
  style: StylePreset;
  character_bible: string;
  width: number;
  height: number;
  fps: number;
  animatic_path?: string | null;
  final_video_path?: string | null;
  assembly_version: number;
  updated_at: string;
  shots: ShotRecord[];
}

export interface AssetRecord {
  asset_id: string;
  filename: string;
  kind: "image" | "video";
  source: "upload" | "output" | "project";
  url: string;
  size_bytes: number;
  created_at: string;
  meta: Record<string, unknown>;
}

export interface SystemStatus {
  gpu_name: string;
  vram_used_mb: number;
  vram_total_mb: number;
  vram_free_mb: number;
  ram_avail_gb: number;
  ram_total_gb: number;
  disk_free_gb: number;
  active_gpu_owner: string | null;
  ollama_reachable: boolean;
  ollama_loaded_models: string[];
  ollama_available_models: string[];
  comfy_reachable: boolean;
  nvenc_available: boolean;
  warnings: string[];
}
