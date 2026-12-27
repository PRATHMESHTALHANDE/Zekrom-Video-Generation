"""FFmpeg 9.0 media pipeline:
- Strict argv-list execution (shell=False, safe with spaces like 'AI Projects')
- FFmpeg 9.0 compliant flags (-fps_mode cfr, -/filter_complex <file>, -protocol_whitelist file,pipe)
- Canonical shot normalization (even WxH, setsar=1, yuv420p, settb=AVTB, setpts=PTS-STARTPTS)
- Ken Burns animatic generator (pre-upscaled for jitter-free pan/zoom)
- loop_hold ping-pong / seamless stretch
- Pairwise/batched tree merge for very long videos (never opens 100+ decoders at once!)
- Startup NVENC 1-frame capability probe (defaults safely to CPU libx264)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from ..config import Settings

logger = logging.getLogger(__name__)


def _ensure_even(value: int) -> int:
    return value if value % 2 == 0 else value + 1


def _replace_with_retry(src: Path, dst: Path, retries: int = 6) -> None:
    delay = 0.05
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1.0)


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()


class MediaService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._nvenc_available: bool | None = None

    def probe_nvenc(self) -> bool:
        """Probe h264_nvenc with an actual 1-frame encode (Driver 561.17 caps NVENC API at 12.2)."""
        if self._nvenc_available is not None:
            return self._nvenc_available
        try:
            res = subprocess.run(
                [
                    self.settings.ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=256x256:d=0.1",
                    "-frames:v",
                    "1",
                    "-c:v",
                    "h264_nvenc",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                timeout=10,
                shell=False,
            )
            self._nvenc_available = res.returncode == 0
        except Exception:
            self._nvenc_available = False
        return self._nvenc_available

    def _encoder_args(self) -> list[str]:
        # Default CPU libx264 (reliable across FFmpeg 9.0 + Driver 561.17; fast at 512x320-512x512)
        return [
            "-c:v",
            "libx264",
            "-preset",
            self.settings.video_preset,
            "-crf",
            str(self.settings.video_crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
        ]

    def _run_ffmpeg_sync(
        self,
        args: list[str],
        *,
        out_path: Path,
        tmp_path: Path,
        timeout_sec: int = 300,
    ) -> Path:
        full = [
            self.settings.ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            *args,
            str(tmp_path),
        ]
        proc = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        try:
            _, stderr = proc.communicate(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise RuntimeError(f"FFmpeg timed out after {timeout_sec}s.")
        if proc.returncode != 0:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            err = stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"FFmpeg failed ({proc.returncode}): {err[-600:]}")
        _replace_with_retry(tmp_path, out_path)
        return out_path

    def probe_video_sync(self, path: Path) -> dict[str, Any]:
        out = subprocess.check_output(
            [
                self.settings.ffprobe_bin,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            text=True,
            timeout=15,
            shell=False,
        )
        return json.loads(out)

    async def probe_video(self, path: Path) -> dict[str, Any]:
        return await asyncio.to_thread(self.probe_video_sync, path)

    def normalize_clip_sync(
        self,
        src: Path,
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        target_duration_sec: float | None = None,
    ) -> Path:
        """Normalize any generated/input video to canonical CFR, even WxH, SAR=1, yuv420p, AVTB."""
        w, h = _ensure_even(width), _ensure_even(height)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:6]}.tmp.mp4")
        vf = (
            f"fps={fps},"
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
            f"setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS"
        )
        args = ["-i", str(src), "-vf", vf, "-fps_mode", "cfr", "-an"]
        if target_duration_sec is not None:
            args.extend(["-t", f"{target_duration_sec:.3f}"])
        args.extend(self._encoder_args())
        return self._run_ffmpeg_sync(args, out_path=dst, tmp_path=tmp)

    async def normalize_clip(
        self,
        src: Path,
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        target_duration_sec: float | None = None,
    ) -> Path:
        return await asyncio.to_thread(
            self.normalize_clip_sync,
            src,
            dst,
            width=width,
            height=height,
            fps=fps,
            target_duration_sec=target_duration_sec,
        )

    def make_ken_burns_clip_sync(
        self,
        image_path: Path,
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        zoom_direction: str = "in",
    ) -> Path:
        """Turn a still keyframe into a smooth animatic clip (pre-upscaled 2x to prevent zoompan jitter)."""
        w, h = _ensure_even(width), _ensure_even(height)
        frames = max(2, int(round(duration_sec * fps)))
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:6]}.tmp.mp4")

        up_w, up_h = w * 2, h * 2
        if zoom_direction == "out":
            z_expr = f"max(1.0,1.12-(0.12*on/{max(1, frames - 1)}))"
        else:
            z_expr = f"min(1.12,1.0+(0.12*on/{max(1, frames - 1)}))"

        vf = (
            f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
            f"crop={up_w}:{up_h},"
            f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={fps},"
            f"setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS"
        )
        args = [
            "-loop",
            "1",
            "-i",
            str(image_path),
            "-vf",
            vf,
            "-frames:v",
            str(frames),
            "-fps_mode",
            "cfr",
            "-an",
            *self._encoder_args(),
        ]
        return self._run_ffmpeg_sync(args, out_path=dst, tmp_path=tmp)

    async def make_ken_burns_clip(
        self,
        image_path: Path,
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        zoom_direction: str = "in",
    ) -> Path:
        return await asyncio.to_thread(
            self.make_ken_burns_clip_sync,
            image_path,
            dst,
            width=width,
            height=height,
            fps=fps,
            duration_sec=duration_sec,
            zoom_direction=zoom_direction,
        )

    def make_loop_hold_sync(
        self,
        src_clip: Path,
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        target_duration_sec: float,
    ) -> Path:
        """Create a seamless ping-pong ambient loop stretched to target_duration_sec."""
        w, h = _ensure_even(width), _ensure_even(height)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:6]}.tmp.mp4")

        with tempfile.TemporaryDirectory(dir=str(dst.parent)) as tdir:
            script_path = Path(tdir) / "pp.ffscript"
            norm = (
                f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS"
            )
            script = f"[0:v]{norm},split=2[f][r0];[r0]reverse[r];[f][r]concat=n=2:v=1:a=0[pp]"
            script_path.write_text(script, encoding="utf-8")

            pp_path = Path(tdir) / "pingpong.mp4"
            pp_tmp = Path(tdir) / "pingpong.tmp.mp4"
            self._run_ffmpeg_sync(
                [
                    "-i",
                    str(src_clip),
                    "-/filter_complex",
                    str(script_path),
                    "-map",
                    "[pp]",
                    "-fps_mode",
                    "cfr",
                    "-an",
                    *self._encoder_args(),
                ],
                out_path=pp_path,
                tmp_path=pp_tmp,
            )
            args = [
                "-stream_loop",
                "-1",
                "-i",
                str(pp_path),
                "-t",
                f"{target_duration_sec:.3f}",
                "-fps_mode",
                "cfr",
                "-an",
                *self._encoder_args(),
            ]
            return self._run_ffmpeg_sync(args, out_path=dst, tmp_path=tmp)

    async def make_loop_hold(
        self,
        src_clip: Path,
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        target_duration_sec: float,
    ) -> Path:
        return await asyncio.to_thread(
            self.make_loop_hold_sync,
            src_clip,
            dst,
            width=width,
            height=height,
            fps=fps,
            target_duration_sec=target_duration_sec,
        )

    def extract_last_frame_sync(self, clip_path: Path, dst_png: Path) -> Path:
        dst_png.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst_png.with_name(f".{dst_png.stem}.{uuid.uuid4().hex[:6]}.tmp.png")
        args = [
            "-sseof",
            "-0.5",
            "-i",
            str(clip_path),
            "-update",
            "1",
            "-q:v",
            "2",
        ]
        # Grab last frame reliably via reverse? -sseof + -update 1 overwrites until EOF frame.
        return self._run_ffmpeg_sync(args, out_path=dst_png, tmp_path=tmp, timeout_sec=60)

    async def extract_last_frame(self, clip_path: Path, dst_png: Path) -> Path:
        return await asyncio.to_thread(self.extract_last_frame_sync, clip_path, dst_png)

    def _concat_batch_sync(
        self,
        clips: list[Path],
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        crossfade_sec: float = 0.0,
    ) -> Path:
        """Merge a small batch (<=10 clips) using FFmpeg 9.0 -/filter_complex script."""
        if len(clips) == 1:
            return self.normalize_clip_sync(clips[0], dst, width=width, height=height, fps=fps)

        w, h = _ensure_even(width), _ensure_even(height)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:6]}.tmp.mp4")

        durations: list[float] = []
        for c in clips:
            info = self.probe_video_sync(c)
            raw_dur = info.get("format", {}).get("duration", 1.0)
            try:
                dur = float(raw_dur)
            except (TypeError, ValueError):
                dur = 1.0
            durations.append(max(0.1, dur))

        with tempfile.TemporaryDirectory(dir=str(dst.parent)) as tdir:
            script_path = Path(tdir) / "merge.ffscript"
            lines: list[str] = []
            args: list[str] = []
            for idx, c in enumerate(clips):
                args.extend(["-i", str(c)])
                lines.append(
                    f"[{idx}:v]fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
                    f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{idx}]"
                )

            if crossfade_sec > 0.0 and all(d > crossfade_sec * 1.5 for d in durations):
                prev_label = "v0"
                cum_duration = durations[0]
                for idx in range(1, len(clips)):
                    offset = max(0.0, cum_duration - crossfade_sec)
                    out_label = f"xf{idx}"
                    lines.append(
                        f"[{prev_label}][v{idx}]xfade=transition=fade:duration={crossfade_sec:.3f}:offset={offset:.3f}[{out_label}]"
                    )
                    prev_label = out_label
                    cum_duration = offset + durations[idx]
                final_label = prev_label
            else:
                inputs = "".join(f"[v{idx}]" for idx in range(len(clips)))
                lines.append(f"{inputs}concat=n={len(clips)}:v=1:a=0[vout]")
                final_label = "vout"

            script_path.write_text(";\n".join(lines), encoding="utf-8")
            args.extend(
                [
                    "-/filter_complex",
                    str(script_path),
                    "-map",
                    f"[{final_label}]",
                    "-fps_mode",
                    "cfr",
                    "-an",
                    *self._encoder_args(),
                ]
            )
            return self._run_ffmpeg_sync(args, out_path=dst, tmp_path=tmp, timeout_sec=600)

    def tree_merge_clips_sync(
        self,
        clips: list[Path],
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        crossfade_sec: float = 0.0,
        batch_size: int = 8,
    ) -> Path:
        """Assemble arbitrarily long videos via pairwise/batched tree merge (stays low RAM)."""
        if not clips:
            raise ValueError("No clips provided for assembly.")
        if len(clips) <= batch_size:
            return self._concat_batch_sync(
                clips, dst, width=width, height=height, fps=fps, crossfade_sec=crossfade_sec
            )

        dst.parent.mkdir(parents=True, exist_ok=True)
        self.settings.comfy_tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(self.settings.comfy_tmp_dir)) as tdir:
            current = list(clips)
            level = 0
            while len(current) > 1:
                next_level: list[Path] = []
                for idx in range(0, len(current), batch_size):
                    chunk = current[idx : idx + batch_size]
                    is_final = len(current) <= batch_size
                    out_target = dst if is_final else Path(tdir) / f"lvl{level}_b{idx // batch_size}.mp4"
                    self._concat_batch_sync(
                        chunk,
                        out_target,
                        width=width,
                        height=height,
                        fps=fps,
                        crossfade_sec=crossfade_sec,
                    )
                    next_level.append(out_target)
                current = next_level
                level += 1
            return dst

    async def tree_merge_clips(
        self,
        clips: list[Path],
        dst: Path,
        *,
        width: int,
        height: int,
        fps: int,
        crossfade_sec: float = 0.0,
        batch_size: int = 8,
    ) -> Path:
        return await asyncio.to_thread(
            self.tree_merge_clips_sync,
            clips,
            dst,
            width=width,
            height=height,
            fps=fps,
            crossfade_sec=crossfade_sec,
            batch_size=batch_size,
        )
