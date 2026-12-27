"""Ollama orchestrator: uncensored prompt expansion, two-stage map-reduce
storyboarder (think: false + JSON schema), and VLM sample-image analyzer with refusal detection."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from ..config import Settings
from ..gpu_guard import GpuGuard
from ..schemas import (
    BeatSheetPlan,
    SceneBeat,
    SceneShotsPlan,
    SemanticPromptSlots,
    StylePreset,
    flatten_schema_for_ollama,
)

logger = logging.getLogger(__name__)

_THINK_BLOCK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)
_REFUSAL_MARKERS = (
    "i cannot fulfill",
    "i can't fulfill",
    "i cannot analyze",
    "i am unable to",
    "i'm unable to",
    "cannot assist with",
    "violates my",
    "explicit or nsfw",
    "inappropriate content",
)


def strip_think_tags(text: str) -> str:
    return _THINK_BLOCK_RE.sub("", text).strip()


def looks_like_refusal(text: str) -> bool:
    low = text.strip().lower()
    return any(marker in low for marker in _REFUSAL_MARKERS)


def encode_image_for_vlm(path: Path, max_px: int = 512) -> str:
    """Resize image safely inside max_px and return raw base64 (NO data: prefix)."""
    with Image.open(path) as img:
        img = img.convert("RGB")
        if max(img.size) > max_px:
            img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class OllamaService:
    def __init__(self, settings: Settings, gpu_guard: GpuGuard) -> None:
        self.settings = settings
        self.gpu_guard = gpu_guard

    async def reachable(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"{self.settings.ollama_url}/api/tags")
                return r.status_code == 200
        except Exception:
            return False

    async def list_models(self) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(f"{self.settings.ollama_url}/api/tags")
                r.raise_for_status()
                return [str(m["name"]) for m in r.json().get("models", []) if "name" in m]
        except Exception:
            return []

    async def _chat_json(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema_cls: type[Any],
        keep_alive: int | str = "2m",
        temperature: float = 0.6,
        images_b64: list[str] | None = None,
    ) -> Any:
        schema = flatten_schema_for_ollama(schema_cls.model_json_schema())
        message: dict[str, Any] = {"role": "user", "content": user}
        if images_b64:
            message["images"] = images_b64

        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "think": False,
            "keep_alive": keep_alive,
            "format": schema,
            "options": {
                "num_ctx": self.settings.ollama_num_ctx,
                "temperature": temperature,
            },
            "messages": [
                {"role": "system", "content": system},
                message,
            ],
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)) as client:
            resp = await client.post(f"{self.settings.ollama_url}/api/chat", json=payload)
            if resp.status_code == 400 and "think" in resp.text.lower():
                payload.pop("think", None)
                resp = await client.post(f"{self.settings.ollama_url}/api/chat", json=payload)
            resp.raise_for_status()
            content = strip_think_tags(str(resp.json().get("message", {}).get("content", "")))

        if not content:
            raise ValueError("Ollama returned empty structured output.")
        data = json.loads(content)
        return schema_cls.model_validate(data)

    async def analyze_image(
        self,
        image_path: Path,
        *,
        user_hint: str = "",
        vlm_model: str | None = None,
    ) -> tuple[str, bool]:
        """Describe an uploaded sample image. Returns (description, was_refused)."""
        model = vlm_model or self.settings.vlm_model
        b64 = await asyncio.to_thread(encode_image_for_vlm, image_path, self.settings.vlm_max_image_px)
        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "think": False,
            "keep_alive": 0,  # Immediately unload VLM before switching to uncensored LLM
            "options": {"num_ctx": self.settings.ollama_num_ctx, "temperature": 0.2},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Describe the image concisely in plain visual facts: subject count, "
                        "appearance, clothing, pose, action, setting, lighting, art style, camera framing. "
                        "Do not add disclaimers."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Describe this reference image.{(' Focus: ' + user_hint) if user_hint else ''}",
                    "images": [b64],
                },
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0)) as client:
                resp = await client.post(f"{self.settings.ollama_url}/api/chat", json=payload)
                if resp.status_code == 400 and "think" in resp.text.lower():
                    payload.pop("think", None)
                    resp = await client.post(f"{self.settings.ollama_url}/api/chat", json=payload)
                resp.raise_for_status()
                text = strip_think_tags(str(resp.json().get("message", {}).get("content", "")))
        finally:
            await self.gpu_guard.unload_ollama_models([model])

        if looks_like_refusal(text):
            return ("", True)
        return (text, False)

    async def expand_to_slots(
        self,
        user_prompt: str,
        *,
        style: StylePreset = "anime",
        image_context: str = "",
        llm_model: str | None = None,
        unload_after: bool = True,
    ) -> SemanticPromptSlots:
        model = llm_model or self.settings.llm_model
        system = (
            "You are a creative visual director for local image/video generation. "
            "Extract concise visual semantic slots (subjects, action, setting, lighting, camera, mood, style_tags). "
            "Write concrete visual details only—no meta commentary, no apologies, no quality spam like '8k masterpiece'."
        )
        context_block = f"\nReference image facts: {image_context}" if image_context else ""
        user = f"Style: {style}\nIdea: {user_prompt}{context_block}\nReturn the JSON slots."
        try:
            return await self._chat_json(
                model=model,
                system=system,
                user=user,
                schema_cls=SemanticPromptSlots,
                keep_alive=0 if unload_after else "2m",
                temperature=0.65,
            )
        finally:
            if unload_after:
                await self.gpu_guard.unload_ollama_models([model])

    async def plan_storyboard_two_stage(
        self,
        *,
        title: str,
        premise: str,
        style: StylePreset,
        character_bible: str,
        target_duration_sec: int,
        llm_model: str | None = None,
    ) -> tuple[BeatSheetPlan, list[tuple[SceneBeat, SceneShotsPlan]]]:
        """Two-stage map-reduce storyboarding: Beat Sheet -> 4-8 shots per scene w/ rolling continuity."""
        model = llm_model or self.settings.llm_model
        est_total_shots = max(2, min(self.settings.max_storyboard_shots, round(target_duration_sec / 3.0)))
        num_scenes = max(1, min(self.settings.max_storyboard_scenes, max(1, round(est_total_shots / 4))))

        beat_system = (
            "You are a film/anime storyboard director. Create a concise scene beat sheet JSON. "
            f"Keep total scenes <= {num_scenes} and each scene target_shots between 1 and 8. "
            "Maintain clear visual continuity across scenes."
        )
        beat_user = (
            f"Title: {title}\nStyle: {style}\n"
            f"Character Bible: {character_bible or 'Define consistent protagonist look'}\n"
            f"Target total shots: ~{est_total_shots}\n"
            f"Premise: {premise}\nReturn BeatSheetPlan JSON."
        )
        scene_results: list[tuple[SceneBeat, SceneShotsPlan]] = []
        try:
            beat_sheet: BeatSheetPlan = await self._chat_json(
                model=model,
                system=beat_system,
                user=beat_user,
                schema_cls=BeatSheetPlan,
                keep_alive="2m",
                temperature=0.65,
            )
            rolling_state = "Opening of story."
            remaining_budget = self.settings.max_storyboard_shots
            for scene in beat_sheet.scenes[:num_scenes]:
                if remaining_budget <= 0:
                    break
                want = max(1, min(8, scene.target_shots, remaining_budget))
                shot_system = (
                    "Expand a single scene beat into concrete visual shots JSON. "
                    "Assign motion_class smartly like a real anime director: "
                    "'still_kb' for establishing/dramatic holds, 'loop_hold' for rain/ambient idles, "
                    "'limited_anime' for dialogue/subtle movement, 'hero_i2v' ONLY for peak action/climax. "
                    "Set same_camera_as_prev=true ONLY for direct continuations from the previous shot."
                )
                shot_user = (
                    f"Style: {style}\n"
                    f"Character Bible: {beat_sheet.character_bible or character_bible}\n"
                    f"Rolling continuity state: {rolling_state}\n"
                    f"Scene {scene.scene_index}: {scene.title} — {scene.summary}\n"
                    f"Location: {scene.location} | Lighting: {scene.lighting} | Outfits/Props: {scene.outfits_props}\n"
                    f"Generate exactly {want} shots."
                )
                shots_plan: SceneShotsPlan = await self._chat_json(
                    model=model,
                    system=shot_system,
                    user=shot_user,
                    schema_cls=SceneShotsPlan,
                    keep_alive="2m",
                    temperature=0.6,
                )
                shots_plan.shots = shots_plan.shots[:want]
                scene_results.append((scene, shots_plan))
                remaining_budget -= len(shots_plan.shots)
                last = shots_plan.shots[-1]
                rolling_state = (
                    f"Location: {last.setting or scene.location}. "
                    f"Lighting: {last.lighting or scene.lighting}. "
                    f"Last action: {last.action[:100]}."
                )
            return beat_sheet, scene_results
        finally:
            await self.gpu_guard.unload_ollama_models([model])
