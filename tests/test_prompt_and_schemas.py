"""Tests for Prompt Compiler, Pydantic schemas, Ollama schema flattening, and think-tag stripping."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.prompt_compiler import MAX_CLIP_TOKENS_PRIMARY, compile_prompt
from app.schemas import BeatSheetPlan, SemanticPromptSlots, flatten_schema_for_ollama
from app.services.ollama_service import looks_like_refusal, strip_think_tags


def test_anime_dialect_and_tag_mapping() -> None:
    slots = SemanticPromptSlots(
        subjects=["one girl", "cat"],
        action="standing under neon rain",
        setting="tokyo alley",
        lighting="cinematic rim light",
        camera="medium shot",
        mood="melancholic",
    )
    out = compile_prompt(slots, "anime", is_video=True)
    assert out.dialect == "sd15_anime"
    assert "1girl" in out.positive
    assert "flicker" in out.negative
    assert out.estimated_tokens <= MAX_CLIP_TOKENS_PRIMARY


def test_realistic_dialect_avoids_anime_tags() -> None:
    slots = SemanticPromptSlots(
        subjects=["a woman"],
        action="walking across a bridge",
        setting="misty river at dawn",
        lighting="soft golden hour",
        camera="50mm portrait",
    )
    out = compile_prompt(slots, "realistic", is_video=False)
    assert out.dialect == "sd15_realistic"
    assert "anime" in out.negative
    assert "1girl" not in out.positive
    assert "raw candid photograph" in out.positive


def test_raw_override_preserved_verbatim() -> None:
    raw = "(masterpiece:1.2), custom_lora_trigger, rooftop duel"
    out = compile_prompt(SemanticPromptSlots(action="ignored"), "anime", raw_override=raw)
    assert out.positive == raw
    assert out.dialect.endswith(":raw")


def test_token_budget_caps_overlong_prompt() -> None:
    slots = SemanticPromptSlots(
        subjects=["silver haired swordsman", "crimson scarf warrior", "dark armored knight", "glowing spirit fox"],
        action="leaping dramatically across rain slick neon rooftop tiles during lightning storm above sleeping city",
        setting="sprawling futuristic cyberpunk neo tokyo alleyway filled with glowing lanterns steam vents and wet reflections",
        lighting="dramatic cyan magenta volumetric rim lighting with sharp raindrop reflections and deep shadows",
        camera="dynamic low angle wide tracking shot",
        mood="intense melancholic cinematic battle",
        style_tags=["cel shading", "speed lines", "high contrast", "dramatic clouds", "detailed background"],
    )
    out = compile_prompt(slots, "anime")
    assert out.truncated is True
    assert out.estimated_tokens <= MAX_CLIP_TOKENS_PRIMARY


def test_strip_think_tags_and_refusal_detection() -> None:
    raw = '<think>internal reasoning</think>\n{"action": "jump"}'
    assert strip_think_tags(raw) == '{"action": "jump"}'
    assert looks_like_refusal("I cannot fulfill this request due to explicit content.")
    assert not looks_like_refusal("A girl in a red scarf standing in rain.")


def test_flatten_schema_removes_refs() -> None:
    flat = flatten_schema_for_ollama(BeatSheetPlan.model_json_schema())
    text = str(flat)
    assert "$ref" not in text
    assert "$defs" not in text
