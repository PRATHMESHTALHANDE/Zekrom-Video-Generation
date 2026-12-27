"""Pure-Python deterministic Prompt Compiler (0 VRAM).

Separates small uncensored LLM semantic slots from target-model syntax:
- sd15_anime: Danbooru-style concise tags, quality/negative boilerplate, <=75 token primary chunk
- sd15_realistic: Photographic natural-language phrases (NO anime booru spam!)
- Preserves raw_prompt_override verbatim for power users.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .schemas import SemanticPromptSlots, StylePreset

MAX_CLIP_TOKENS_PRIMARY = 75

ANIME_QUALITY_PREFIX = "masterpiece, best quality, expressive anime art, crisp lineart"
ANIME_NEGATIVE = (
    "lowres, bad anatomy, bad hands, extra digits, missing fingers, deformed, "
    "blurry, watermark, signature, text, cropped, jpeg artifacts"
)
ANIME_VIDEO_NEGATIVE = ANIME_NEGATIVE + ", flicker, jitter, morphing face, unstable frame"

REALISTIC_QUALITY_PREFIX = "raw candid photograph, natural lighting, 35mm lens, sharp focus, realistic skin texture"
REALISTIC_NEGATIVE = (
    "cartoon, anime, illustration, 3d render, cgi, painting, lowres, bad anatomy, "
    "bad hands, deformed, blurry, watermark, text, overexposed"
)
REALISTIC_VIDEO_NEGATIVE = REALISTIC_NEGATIVE + ", flicker, warping, unstable camera"

# Small deterministic normalization dictionary for common natural phrases -> clean anime tags
_ANIME_TAG_MAP = {
    "one girl": "1girl",
    "a girl": "1girl",
    "one boy": "1boy",
    "a boy": "1boy",
    "close up": "close-up",
    "closeup": "close-up",
    "full body shot": "full body",
    "looking at viewer": "looking at viewer",
    "night sky": "starry night sky",
}


@dataclass(frozen=True)
class CompiledPrompt:
    positive: str
    negative: str
    dialect: str
    estimated_tokens: int
    truncated: bool


def _estimate_clip_tokens(text: str) -> int:
    """Conservative word/punctuation token estimate (slightly overestimates to stay <=75)."""
    parts = re.findall(r"[A-Za-z0-9_'\-]+|[,().:]", text)
    return len(parts)


def _dedupe_tags(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items:
        tag = raw.strip().strip(",").lower()
        if not tag:
            continue
        tag = _ANIME_TAG_MAP.get(tag, tag)
        if tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def _cap_to_token_budget(chunks: list[str], budget: int = MAX_CLIP_TOKENS_PRIMARY) -> tuple[str, bool]:
    kept: list[str] = []
    truncated = False
    for chunk in chunks:
        clean = chunk.strip().strip(",")
        if not clean:
            continue
        candidate = ", ".join(kept + [clean]) if kept else clean
        if _estimate_clip_tokens(candidate) <= budget:
            kept.append(clean)
        else:
            truncated = True
            # Still include the very first chunk even if unusually long
            if not kept:
                words = clean.split()[: max(10, budget - 5)]
                kept.append(" ".join(words))
            break
    return ", ".join(kept), truncated


def compile_prompt(
    slots: SemanticPromptSlots,
    style: StylePreset = "anime",
    *,
    is_video: bool = False,
    character_token_block: str = "",
    custom_negative: str | None = None,
    raw_override: str | None = None,
) -> CompiledPrompt:
    """Compile semantic slots into a clean target-model prompt within CLIP token budget."""
    dialect = "sd15_anime" if style == "anime" else "sd15_realistic"
    default_neg = (
        (ANIME_VIDEO_NEGATIVE if is_video else ANIME_NEGATIVE)
        if style == "anime"
        else (REALISTIC_VIDEO_NEGATIVE if is_video else REALISTIC_NEGATIVE)
    )
    negative = custom_negative.strip() if custom_negative and custom_negative.strip() else default_neg

    if raw_override and raw_override.strip():
        text = raw_override.strip()
        return CompiledPrompt(
            positive=text,
            negative=negative,
            dialect=f"{dialect}:raw",
            estimated_tokens=_estimate_clip_tokens(text),
            truncated=False,
        )

    if style == "anime":
        chunks: list[str] = [ANIME_QUALITY_PREFIX]
        if character_token_block.strip():
            chunks.append(character_token_block.strip())
        chunks.extend(_dedupe_tags(slots.subjects))
        if slots.action.strip():
            chunks.append(slots.action.strip())
        if slots.camera.strip():
            chunks.append(slots.camera.strip())
        if slots.setting.strip():
            chunks.append(slots.setting.strip())
        if slots.lighting.strip():
            chunks.append(slots.lighting.strip())
        if slots.mood.strip():
            chunks.append(slots.mood.strip())
        chunks.extend(_dedupe_tags(slots.style_tags))
        positive, truncated = _cap_to_token_budget(chunks, MAX_CLIP_TOKENS_PRIMARY)
    else:
        # Photographic prose: avoid anime booru tags
        parts: list[str] = [REALISTIC_QUALITY_PREFIX]
        if character_token_block.strip():
            parts.append(character_token_block.strip())
        subj_phrase = " and ".join(s.strip() for s in slots.subjects if s.strip())
        if subj_phrase and slots.action.strip():
            parts.append(f"{subj_phrase} {slots.action.strip()}")
        elif subj_phrase:
            parts.append(subj_phrase)
        elif slots.action.strip():
            parts.append(slots.action.strip())
        if slots.setting.strip():
            parts.append(f"in {slots.setting.strip()}")
        if slots.camera.strip():
            parts.append(f"{slots.camera.strip()}")
        if slots.lighting.strip():
            parts.append(f"with {slots.lighting.strip()}")
        if slots.mood.strip():
            parts.append(f"{slots.mood.strip()} atmosphere")
        positive, truncated = _cap_to_token_budget(parts, MAX_CLIP_TOKENS_PRIMARY)

    return CompiledPrompt(
        positive=positive,
        negative=negative,
        dialect=dialect,
        estimated_tokens=_estimate_clip_tokens(positive),
        truncated=truncated,
    )
