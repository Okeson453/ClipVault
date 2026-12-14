"""Render the configured OKESON tiled watermark and burn it into a video."""
import json
import shutil
import subprocess
from pathlib import Path
from PIL import Image, ImageChops, ImageFilter
from .config import (DATA_DIR, WATERMARK_ENABLED, WATERMARK_OPACITY, WATERMARK_LOGO_PATH, WATERMARK_SCALE, WATERMARK_GAP, FFMPEG_TIMEOUT_SECONDS, FFPROBE_TIMEOUT_SECONDS, FFMPEG_THREADS, WATERMARK_CRF, WATERMARK_CORNER_ENABLED, WATERMARK_POSITION, WATERMARK_MARGIN, WATERMARK_TILE_OPACITY, WATERMARK_TILE_SCALE)


def _run(command: list[str]) -> str:
    timeout = FFPROBE_TIMEOUT_SECONDS if command and Path(command[0]).name.lower().startswith("ffprobe") else FFMPEG_TIMEOUT_SECONDS
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{Path(command[0]).name} exceeded its {timeout}-second timeout and was terminated.") from exc
    if result.returncode:
        if result.returncode == -9:
            raise RuntimeError("FFmpeg was killed by SIGKILL (-9), likely because the host exceeded its memory limit. Reduce FFMPEG_THREADS or increase the service memory allocation. " + result.stderr[-1500:])
        raise RuntimeError(f"Command failed ({result.returncode}): {result.stderr[-2000:]}")
    return result.stdout


def _dimensions(video: Path) -> tuple[int, int]:
    raw = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(video)])
    streams = json.loads(raw).get("streams", [])
    if not streams:
        raise RuntimeError("FFprobe found no video stream.")
    return int(streams[0]["width"]), int(streams[0]["height"])


def _render_overlay(width: int, height: int, output: Path) -> None:
    """Create a low-contrast tiled mark plus a bottom-center brand mark.

    WATERMARK_OPACITY scales the logo fill, its edge keyline and its shadow.
    """
    logo_path = WATERMARK_LOGO_PATH
    if not logo_path.is_file():
        raise RuntimeError(f"Watermark logo not found: {logo_path}")
    with Image.open(logo_path) as source:
        original = source.convert("RGBA")

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # Repeated background watermark: larger marks, fewer rows/columns, readable
    # without turning the footage into a dense texture.
    target_w = max(80, round(width * WATERMARK_TILE_SCALE))
    target_h = max(1, round(original.height * target_w / original.width))
    tiled = original.resize((target_w, target_h), Image.Resampling.LANCZOS)
    tiled_alpha = tiled.getchannel("A").point(lambda value: round(value * WATERMARK_TILE_OPACITY))
    tiled.putalpha(tiled_alpha)
    gap_x = max(24, round(target_w * WATERMARK_GAP))
    gap_y = max(24, round(target_h * WATERMARK_GAP))
    step_x, step_y = target_w + gap_x, target_h + gap_y
    row = 0
    for y in range(-target_h, height + target_h, step_y):
        offset = step_x // 2 if row % 2 else 0
        for x in range(-target_w, width + target_w, step_x):
            canvas.alpha_composite(tiled, (x + offset, y))
        row += 1

    # Primary brand mark with a soft dark shadow and a fine light keyline.
    if WATERMARK_CORNER_ENABLED:
        corner_w = max(96, min(width, round(width * WATERMARK_SCALE)))
        corner_h = max(1, round(original.height * corner_w / original.width))
        corner = original.resize((corner_w, corner_h), Image.Resampling.LANCZOS)
        mask = corner.getchannel("A")
        outline = mask.filter(ImageFilter.MaxFilter(5))

        ring = ImageChops.subtract(outline, mask.filter(ImageFilter.MinFilter(3)))

        shadow_mask = ring.filter(ImageFilter.GaussianBlur(max(2, round(width * 0.0025))))
        shadow = Image.new("RGBA", corner.size, (0, 0, 0, 0))
        shadow.putalpha(shadow_mask.point(lambda value: round(value * 0.78 * WATERMARK_OPACITY)))
        keyline = Image.new("RGBA", corner.size, (255, 255, 255, 0))
        keyline.putalpha(ring.point(lambda value: round(value * 0.78 * WATERMARK_OPACITY)))
        corner_alpha = mask.point(lambda value: round(value * WATERMARK_OPACITY))
        corner.putalpha(corner_alpha)

        margin_y = round(height * WATERMARK_MARGIN)
        # Position is measured from the frame edge and scales with frame height.
        if WATERMARK_POSITION == "bottom-center":
            x = max(0, (width - corner_w) // 2)
            y = max(0, height - corner_h - margin_y)
        else:  # guarded by config validation
            x, y = 0, max(0, height - corner_h - margin_y)
        # Clamp placement for unusually small frames.
        x = min(max(0, x), max(0, width - corner_w))
        y = min(max(0, y), max(0, height - corner_h))
        canvas.alpha_composite(shadow, (min(width - corner_w, x + 2), min(height - corner_h, y + 3)))
        canvas.alpha_composite(keyline, (x, y))
        canvas.alpha_composite(corner, (x, y))

    canvas.save(output, "PNG", optimize=True)


def apply_watermark(video: Path) -> Path:
    if not WATERMARK_ENABLED:
        return video
    width, height = _dimensions(video)
    overlay_path = video.parent / "okeson_overlay.png"
    output_path = video.with_name(video.stem + "_okeson_watermarked.mp4")
    _render_overlay(width, height, overlay_path)
    try:
        _run(["ffmpeg", "-y", "-i", str(video), "-i", str(overlay_path), "-filter_complex_threads", "1", "-filter_complex", "[1:v]format=rgba[wm];[0:v][wm]overlay=0:0:format=auto[v]", "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-threads:v", str(FFMPEG_THREADS), "-preset", "veryfast", "-crf", str(WATERMARK_CRF), "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(output_path)])
        if not output_path.is_file() or output_path.stat().st_size <= 0:
            raise RuntimeError("FFmpeg did not produce a valid watermarked MP4.")
        _dimensions(output_path)
        return output_path
    finally:
        overlay_path.unlink(missing_ok=True)
