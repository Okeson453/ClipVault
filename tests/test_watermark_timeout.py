import subprocess
from pathlib import Path
import pytest
from app import watermark


def test_ffmpeg_timeout_becomes_actionable_runtime_error(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs["timeout"])
    monkeypatch.setattr(watermark.subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="exceeded its"):
        watermark._run(["ffmpeg", "-version"])


def test_ffmpeg_sigkill_reports_likely_memory_limit(monkeypatch):
    monkeypatch.setattr(
        watermark.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], -9, stdout="", stderr="libx264 encoding log"),
    )
    with pytest.raises(RuntimeError, match="SIGKILL.*memory limit.*FFMPEG_THREADS"):
        watermark._run(["ffmpeg", "-i", "input.mp4"])


def test_watermark_encode_uses_quality_setting_and_thread_caps(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"input")
    commands = []

    monkeypatch.setattr(watermark, "WATERMARK_ENABLED", True)
    monkeypatch.setattr(watermark, "WATERMARK_CRF", 18)
    monkeypatch.setattr(watermark, "FFMPEG_THREADS", 2)
    monkeypatch.setattr(watermark, "_dimensions", lambda path: (1080, 1920))
    monkeypatch.setattr(watermark, "_render_overlay", lambda width, height, path: path.write_bytes(b"overlay"))

    def fake_run(command):
        commands.append(command)
        Path(command[-1]).write_bytes(b"encoded")
        return ""

    monkeypatch.setattr(watermark, "_run", fake_run)
    output = watermark.apply_watermark(video)

    command = commands[0]
    assert output.exists()
    assert command[command.index("-crf") + 1] == "18"
    assert command[command.index("-threads:v") + 1] == "2"
    assert command[command.index("-filter_complex_threads") + 1] == "1"


def test_overlay_contains_tiled_and_corner_brand_marks(tmp_path, monkeypatch):
    from PIL import Image, ImageChops

    logo = tmp_path / "logo.png"
    # A transparent logo with a visible wordmark-like rectangular glyph.
    source = Image.new("RGBA", (240, 80), (0, 0, 0, 0))
    from PIL import ImageDraw
    draw = ImageDraw.Draw(source)
    draw.rounded_rectangle((4, 4, 236, 76), radius=12, fill=(255, 255, 255, 255))
    source.save(logo)

    monkeypatch.setattr(watermark, "WATERMARK_LOGO_PATH", logo)
    monkeypatch.setattr(watermark, "WATERMARK_OPACITY", 0.14)
    monkeypatch.setattr(watermark, "WATERMARK_TILE_SCALE", 0.16)
    monkeypatch.setattr(watermark, "WATERMARK_GAP", 1.2)
    monkeypatch.setattr(watermark, "WATERMARK_CORNER_ENABLED", True)
    monkeypatch.setattr(watermark, "WATERMARK_SCALE", 0.60)
    monkeypatch.setattr(watermark, "WATERMARK_TILE_OPACITY", 0.07)
    monkeypatch.setattr(watermark, "WATERMARK_MARGIN", 0.10)
    monkeypatch.setattr(watermark, "WATERMARK_POSITION", "bottom-center")

    output = tmp_path / "overlay.png"
    watermark._render_overlay(1080, 1920, output)
    with Image.open(output) as rendered:
        assert rendered.size == (1080, 1920)
        alpha = rendered.getchannel("A")
        # The prominent mark is centered horizontally near the bottom edge.
        corner = alpha.crop((180, 1400, 900, 1920))
        assert corner.getbbox() is not None
        prominent = corner.point(lambda value: 255 if value >= 30 else 0)
        bbox = prominent.getbbox()
        assert bbox is not None  # primary mark stays visible above the faint tiles
        mark_center_x = 180 + (bbox[0] + bbox[2]) / 2
        assert abs(mark_center_x - 540) < 80
        assert bbox[3] > 300  # prominent mark is in the lower part of the frame
        # Repeated watermark marks also exist away from the corner.
        tiled_region = alpha.crop((500, 500, 1000, 1400))
        assert tiled_region.getbbox() is not None
