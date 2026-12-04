"""Frame sampling and timestamped montage helpers for the Phase 0 probe.

The sampling approach follows BiliNote's VideoReader (MIT,
https://github.com/JefferyHcool/BiliNote): ffmpeg seeks to a timestamp, grabs
one frame, and each frame gets a visible timestamp label before frames are
arranged into a grid. Kept deliberately small: PNG frames and PNG montages.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from pathlib import Path

from PIL import Image as PILImage, ImageDraw, ImageFont

from .video_source import protect_path

FFMPEG = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"

_LABEL_BG = (0, 0, 0)
_LABEL_FG = (255, 235, 59)


def _font(size: int):
    for candidate in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/arial.ttf"):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def probe(path: Path) -> dict:
    """Return duration, size, fps and codec via ffprobe."""
    with protect_path(path):
        result = subprocess.run(
            [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()[:300]}")
    data = json.loads(result.stdout)
    video = next(stream for stream in data["streams"] if stream.get("codec_type") == "video")
    rate = video.get("r_frame_rate", "0/1")
    numerator, _, denominator = rate.partition("/")
    fps = float(numerator) / float(denominator or 1)
    return {
        "duration_seconds": round(float(data["format"]["duration"]), 3),
        "width": int(video["width"]),
        "height": int(video["height"]),
        "fps": round(fps, 3),
        "codec": video.get("codec_name"),
        "size_bytes": int(data["format"].get("size", 0)),
    }


def timestamp_label(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def frame_at(path: Path, seconds: float) -> PILImage.Image:
    """Grab a single frame as an RGB PIL image."""
    command = [
        FFMPEG,
        "-v", "error",
        "-ss", f"{max(0.0, seconds):.3f}",
        "-i", str(path),
        "-frames:v", "1",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-",
    ]
    with protect_path(path):
        result = subprocess.run(command, capture_output=True, timeout=60)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError(
            f"ffmpeg failed at {seconds:.2f}s: {result.stderr.decode('utf-8', 'replace')[:300]}"
        )
    return PILImage.open(io.BytesIO(result.stdout)).convert("RGB")


def add_label(image: PILImage.Image, text: str) -> PILImage.Image:
    """Draw a timestamp label in the top-left corner."""
    draw = ImageDraw.Draw(image)
    font = _font(max(16, image.width // 26))
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    text_width, text_height = right - left, bottom - top
    draw.rectangle([0, 0, text_width + 18, text_height + 14], fill=_LABEL_BG)
    draw.text((9, 7), text, fill=_LABEL_FG, font=font)
    return image


def build_grid(images: list[PILImage.Image], labels: list[str], columns: int = 3,
               cell_width: int = 320) -> PILImage.Image:
    """Arrange frames into a labelled grid, preserving the source aspect ratio."""
    columns = max(1, min(int(columns), 4))
    aspect = images[0].height / images[0].width
    cell_height = int(round(cell_width * aspect))
    rows = (len(images) + columns - 1) // columns
    canvas = PILImage.new("RGB", (cell_width * columns, cell_height * rows), (255, 255, 255))
    for index, (image, label) in enumerate(zip(images, labels)):
        thumb = image.resize((cell_width, cell_height), PILImage.Resampling.LANCZOS)
        thumb = add_label(thumb, label)
        x = (index % columns) * cell_width
        y = (index // columns) * cell_height
        canvas.paste(thumb, (x, y))
    return canvas


def encode_png(image: PILImage.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
