"""Real FFmpeg 9.0 integration tests (runs inside path WITH spaces!)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.services.media_service import MediaService


pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg/FFprobe not installed",
)


def test_ffmpeg9_animatic_loop_lastframe_and_tree_merge(tmp_path: Path) -> None:
    spaced = tmp_path / "AI Projects Test"
    spaced.mkdir(parents=True, exist_ok=True)
    cfg = Settings(data_dir=spaced / "data")
    media = MediaService(cfg)

    img_a = spaced / "frame_a.png"
    img_b = spaced / "frame_b.png"
    Image.new("RGB", (320, 240), (220, 60, 80)).save(img_a)
    Image.new("RGB", (240, 320), (40, 120, 220)).save(img_b)

    clip_a = spaced / "clip_a.mp4"
    clip_b = spaced / "clip_b.mp4"
    media.make_ken_burns_clip_sync(img_a, clip_a, width=320, height=200, fps=8, duration_sec=1.5, zoom_direction="in")
    media.make_ken_burns_clip_sync(img_b, clip_b, width=320, height=200, fps=8, duration_sec=1.5, zoom_direction="out")

    # Test loop_hold (FFmpeg 9.0 -/filter_complex + reverse + concat)
    loop_out = spaced / "loop.mp4"
    media.make_loop_hold_sync(clip_a, loop_out, width=320, height=200, fps=8, target_duration_sec=3.0)
    loop_info = media.probe_video_sync(loop_out)
    assert abs(float(loop_info["format"]["duration"]) - 3.0) < 0.3

    # Test last-frame extraction
    last_png = spaced / "last.png"
    media.extract_last_frame_sync(clip_a, last_png)
    assert last_png.exists() and last_png.stat().st_size > 100

    # Test tree merge across 10 clips (> batch_size=4) including mismatched input aspect ratios
    clips = [clip_a if i % 2 == 0 else clip_b for i in range(10)]
    merged = spaced / "merged_long.mp4"
    media.tree_merge_clips_sync(clips, merged, width=320, height=200, fps=8, crossfade_sec=0.0, batch_size=4)

    info = media.probe_video_sync(merged)
    vstream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert vstream["width"] == 320
    assert vstream["height"] == 200
    assert vstream["pix_fmt"] == "yuv420p"
    dur = float(info["format"]["duration"])
    assert 13.5 <= dur <= 16.5, f"Unexpected merged duration: {dur}"
