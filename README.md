<p align="center">
  <img src="./assets/zekrom-banner.jpg" alt="Zekrom Video Generation" width="360" />
</p>

<h1 align="center">Zekrom Video Generation</h1>

<p align="center">
  <strong>Local-first image, short-video, anime, and long multi-shot video generation platform engineered for 4 GB VRAM laptops.</strong>
</p>

<p align="center">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2011-0078D6?style=flat-square&logo=windows" />
  <img alt="GPU" src="https://img.shields.io/badge/VRAM-4%20GB%20Laptop%20Safe-76B900?style=flat-square&logo=nvidia" />
  <img alt="Backend" src="https://img.shields.io/badge/backend-FastAPI%20%2B%20Python%203.12-009688?style=flat-square&logo=fastapi" />
  <img alt="Frontend" src="https://img.shields.io/badge/frontend-React%20%2B%20Vite%20%2B%20TS-646CFF?style=flat-square&logo=vite" />
  <img alt="FFmpeg" src="https://img.shields.io/badge/video-FFmpeg%209.0-007808?style=flat-square&logo=ffmpeg" />
  <img alt="Local LLM" src="https://img.shields.io/badge/LLM-Ollama%20%2F%20HF%20GGUF-111827?style=flat-square" />
</p>

---

## Overview

**Zekrom Video Generation** turns **text prompts or reference images** into **anime art, photorealistic images, short animated clips, or long multi-shot storyboard videos** — entirely offline on your laptop GPU.

It coordinates three local tools with **strict single-GPU sequential handoff** so a **4 GB VRAM** GPU never crashes from competing models:

1. **Uncensored Local LLM (Ollama / Hugging Face GGUF)** — expands prompts, extracts visual facts from uploaded images (via Vision-Language Model), and plans two-stage storyboards.
2. **ComfyUI (`--lowvram`, PyTorch `cu126`)** — renders SD 1.5 images and AnimateDiff video clips using pinned `.safetensors` models.
3. **FFmpeg 9.0** — normalizes clips (`CFR`, `SAR=1`, `yuv420p`), creates smooth Ken Burns animatics, loops ambient shots, and assembles long videos via pairwise tree merging.

---

## Key Features

- **Unified Studio (`Studio` Tab)** — Auto-detects `T2I`, `I2I`, `T2V`, and `I2V` from your prompt and optional uploaded image, with live WebSocket progress and preview.
- **Uncensored Prompting & Storyboarding** — Uses local abliterated models (e.g. `huihui_ai/qwen3-abliterated:4b` or any custom Hugging Face `.gguf`) with `think: false`, grammar-constrained JSON schemas, and automatic `keep_alive: 0` VRAM unloading.
- **Animatic-First Long Video (`Storyboard` Tab)** —
  - **Pass 1 (Animatic Cut):** Renders keyframes for all shots + jitter-free FFmpeg Ken Burns motion in minutes so you can verify pacing first.
  - **Pass 2 (Selective Motion Promotion):** Animates only the shots you select using authentic anime motion tiers (`still_kb`, `loop_hold`, `limited_anime`, `hero_i2v`).
  - **Crash-Resumable:** Atomic `manifest.json` checkpointing + startup recovery sweep + bounded, adjacent-only last-frame continuation.
- **4 GB VRAM Safety Guardrails** —
  - Single-GPU `asyncio.Lock` + `/api/ps` verified Ollama unload before ComfyUI starts.
  - 4-step OOM / WDDM-stall degradation ladder (falls back gracefully to `degraded_animatic` so long queues always finish).
  - Adaptive ComfyUI restarts every 12 video shots (or `< 2.0 GB` free RAM) to prevent heap fragmentation.
  - Windows `SetThreadExecutionState` prevents idle sleep during active renders (screen may still turn off).
- **Local-Only Security** — Binds strictly to `127.0.0.1`, per-session CSRF token, strict WebSocket `Origin` check, streaming disk uploads (magic-byte checks blocking SVG/HTML), decompression-bomb protection, and `X-Content-Type-Options: nosniff`.
- **Single-Process Runtime** — Pre-built React UI (`frontend/dist`) served directly from FastAPI to save ~250–500 MB of system RAM during renders.

---

## Architecture

```mermaid
flowchart TD
    B["Browser<br/>http://127.0.0.1:8000"] -->|"HTTP + WS + Session Token"| API["FastAPI Backend (1 worker)<br/>Serves frontend/dist statically"]
    API --> FS[("data/<br/>projects/manifest.json<br/>uploads/ & outputs/")]
    API --> GUARD["GPU Guard & Supervisor<br/>Single-GPU lock · RAM/VRAM watchdog<br/>SetThreadExecutionState"]
    GUARD -->|"Phase A: VLM / LLM<br/>then keep_alive=0 + /api/ps=[]"| OLLAMA["Ollama Local Server<br/>127.0.0.1:11434"]
    GUARD -->|"Phase B: Keyframes (Animatic)<br/>Phase C: Promoted AnimateDiff Shots"| COMFY["ComfyUI (--lowvram, cu126)<br/>127.0.0.1:8188"]
    GUARD -->|"Phase D: CPU libx264<br/>Normalize + Tree Merge"| FFMPEG["FFmpeg 9.0<br/>(-fps_mode cfr, -/filter_complex)"]
    COMFY --> FS
    FFMPEG --> FS
```

---

## Tested Hardware Profile

| Component | Target Laptop Spec |
| :--- | :--- |
| **GPU** | NVIDIA GeForce RTX 3050 Laptop GPU (**4 GB VRAM**, Ampere CC `8.6`, Driver `561.17` / CUDA `12.6`) |
| **System RAM** | 15.6 GB (close heavy apps before video renders to avoid SSD pagefile thrashing) |
| **Storage** | ~10–14 GB for the full v1 stack (`.safetensors` only) |
| **OS & Tools** | Windows 11 · Python `3.12` · Node.js + `pnpm` · `Ollama` · `FFmpeg 9.0` |

> **Honest expectations:** SD 1.5 images take ~10–25 s; AnimateDiff clips (2–3 s at `512×320` or `512×512`) take ~1–3 min/shot. Long videos (2–10+ min) are assembled as multi-shot storyboards/animatics with selective animation.

---

## Reference Open-Source Repositories

Zekrom Video Generation builds on proven open-source projects:

- [`comfyanonymous/ComfyUI`](https://github.com/comfyanonymous/ComfyUI) — Low-VRAM diffusion execution engine
- [`Kosinkadink/ComfyUI-AnimateDiff-Evolved`](https://github.com/Kosinkadink/ComfyUI-AnimateDiff-Evolved) — SD 1.5 sliding-window video/anime generation
- [`Kosinkadink/ComfyUI-VideoHelperSuite`](https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite) — Video combine & I/O nodes
- [`HarisUmer/vedGen`](https://github.com/HarisUmer/vedGen) — Storyboard-to-long-anime orchestration pattern
- [`ai-dock/comfyui-api-wrapper`](https://github.com/ai-dock/comfyui-api-wrapper) — FastAPI async queue & WebSocket pattern
- [`deepbeepmeep/Wan2GP`](https://github.com/deepbeepmeep/Wan2GP) — Future Phase 2+ reference for Wan 2.1 / V2V on higher RAM/VRAM

---

## Quick Start

### 1. Clone the repository
```powershell
git clone https://github.com/PRATHMESHTALHANDE/Zekrom-Video-Generation.git
cd Zekrom-Video-Generation
```

### 2. Set up isolated Python venvs & ComfyUI (`cu126`)
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_comfyui.ps1
```
This installs `backend\.venv`, `vendor\ComfyUI\.venv` with PyTorch **`cu126`**, and pins exact commit SHAs for `ComfyUI`, `ComfyUI-AnimateDiff-Evolved`, and `ComfyUI-VideoHelperSuite` in `scripts/versions.lock.json`.

### 3. Download v1 `.safetensors` models
```powershell
# Default anime stack (~3.8 GB: Counterfeit-V3.0 + AnimateDiff v3)
powershell -ExecutionPolicy Bypass -File .\scripts\download_models.ps1 -DefaultsOnly

# Optional: include Realistic Vision V6.0 + SD 1.5 VAE
powershell -ExecutionPolicy Bypass -File .\scripts\download_models.ps1 -All
```

### 4. Pull an uncensored 4B Ollama model
```powershell
ollama pull huihui_ai/qwen3-abliterated:4b

# Lighter RAM alternative (~2 GB):
# ollama pull dolphinlabs/llama3.2-3b-uncensored
```
> **Note on sample image analysis:** Standard vision models like `qwen3-vl:4b` or `qwen2.5vl:3b` are not abliterated and may decline mature images. Zekrom detects refusals cleanly and provides a manual image description bypass right in the Studio UI.

### 5. Build the UI bundle & launch
```powershell
pnpm --dir frontend install
pnpm --dir frontend build
powershell -ExecutionPolicy Bypass -File .\scripts\start_studio.ps1
```
Open **`http://127.0.0.1:8000`**.

---

## Importing a Custom Hugging Face `.gguf` into Ollama

```powershell
# Quotes preserve spaces in Windows paths
Set-Content -Path .\Modelfile -Value 'FROM "C:\path\to\your-uncensored-4b.Q4_K_M.gguf"'
ollama create my-uncensored-4b -f .\Modelfile
```
Select `my-uncensored-4b` in the Studio UI dropdown (or set `ZEKROM_LLM_MODEL=my-uncensored-4b`).

---

## Project Structure

```text
Zekrom-Video-Generation/
├── assets/
│   └── zekrom-banner.jpg         # README banner image
├── backend/
│   ├── pyproject.toml            # Package & dependencies (FastAPI, Pydantic, httpx, psutil, pynvml)
│   ├── app/
│   │   ├── main.py               # Single-worker FastAPI app + static dist/ hosting
│   │   ├── config.py             # 127.0.0.1 & 4 GB VRAM safety settings
│   │   ├── manifest.py           # Atomic manifest.json store & crash recovery
│   │   ├── gpu_guard.py          # GPU mutex, Ollama /api/ps verifier, ComfyUI supervisor
│   │   ├── prompt_compiler.py    # Dialect compiler (sd15_anime vs sd15_realistic, <=75 tok)
│   │   ├── schemas.py            # API, storyboard & flattened Ollama JSON schemas
│   │   ├── services/             # ollama_service, comfy_client, media_service, pipeline_runner
│   │   └── routers/              # generate, projects, assets, system, security
│   └── workflows/                # ComfyUI API-format JSON + *.bindings.json
├── frontend/                     # React + Vite + TypeScript (3 tabs: Studio, Storyboard, Gallery)
├── scripts/                      # setup_comfyui.ps1, download_models.ps1, start_studio.ps1, lockfiles
└── tests/                        # Unit, security, real FFmpeg 9.0, and opt-in GPU-live tests
```

---

## Running Tests

```powershell
# Unit, security, and real FFmpeg 9.0 integration tests (no GPU required)
backend\.venv\Scripts\python.exe -m pytest tests/ -v -m "not gpu"

# Opt-in live ComfyUI node-schema smoke test
backend\.venv\Scripts\python.exe -m pytest tests/test_gpu_live.py -v -m gpu

# Frontend type-check & production build
.\frontend\node_modules\.bin\tsc.cmd -p frontend\tsconfig.json --noEmit
.\frontend\node_modules\.bin\vite.cmd build frontend
```

---

## Phase 2 Roadmap

- Video-to-Video (V2V) style transfer with source audio preservation (or [`deepbeepmeep/Wan2GP`](https://github.com/deepbeepmeep/Wan2GP) backend when ≥ 10–12 GB RAM is free)
- Cached IP-Adapter character embedding bank (`.pt`) for multi-shot identity lock
- Standalone RIFE frame interpolation pass
- Optional SDXL / Illustrious / NoobAI GGUF tier (gated by ≥ 6 GB free RAM)
- Optional local CPU TTS narration (`Piper` / `Kokoro`) and background music mixing

---

## License & Disclaimer

Built for local creative generation on consumer hardware. All third-party models and repositories retain their respective upstream licenses.
