"""Local-only correlation check for the Phase 0 probe images.

The probe server prints each generated challenge to its own stdout (local log)
so a human can grade the blind test later.  This script pairs those log lines
with the PNGs the MCP client actually received and checks that colours, shapes
and left-to-right order agree.

It never prints the expected answer: a line is only reported as match/mismatch,
and the sanitised JSON contains no colour or shape values.  Keep the server log
out of Git.
"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
import sys
from pathlib import Path

from PIL import Image as PILImage

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bili_vision.server import COLORS, SHAPES  # noqa: E402

WHITE = (255, 255, 255)
TILE_WIDTH = 130
TILE_HEIGHT = 130
LEFTS = (45, 265, 485)  # x of each tile's left edge
TOP = 55
# Relative fill ratios of the three shapes inside a 130x130 box.
SHAPE_RATIOS = {"square": 1.0, "circle": 0.785, "triangle": 0.5}


def decode_log(path: Path) -> str:
    """PowerShell redirection may produce UTF-16LE; Start-Process writes UTF-8."""
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be")
    return raw.decode("utf-8-sig", errors="replace")


def load_expected(server_log: Path) -> list[list[list[str]]]:
    expected = []
    for line in decode_log(server_log).splitlines():
        if "local_only_expected_left_to_right" not in line:
            continue
        start = line.find("{")
        if start < 0:
            continue
        payload = json.loads(line[start:])
        expected.append(payload["local_only_expected_left_to_right"])
    return expected


def nearest_color(pixel: tuple[int, int, int]) -> str:
    def distance(name: str) -> int:
        rgb = tuple(int(COLORS[name].lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        return sum((a - b) ** 2 for a, b in zip(pixel, rgb))

    return min(COLORS, key=distance)


def detect(image: PILImage.Image) -> list[tuple[str, str]]:
    found = []
    for left in LEFTS:
        tile = image.crop((left, TOP, left + TILE_WIDTH, TOP + TILE_HEIGHT))
        raw = tile.tobytes()
        pixels = [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]
        colored = [p for p in pixels if p != WHITE]
        if not colored:
            found.append(("", ""))
            continue
        # Interior sample: centre of the tile, safely inside all three shapes.
        center = tile.getpixel((TILE_WIDTH // 2, TILE_HEIGHT // 2))
        color = nearest_color(center)
        ratio = len(colored) / (TILE_WIDTH * TILE_HEIGHT)
        shape = min(SHAPE_RATIOS, key=lambda name: abs(SHAPE_RATIOS[name] - ratio))
        found.append((color, shape))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Correlate probe images with local answers")
    parser.add_argument(
        "--server-log",
        default=str(Path(__file__).resolve().parents[1] / "logs" / "probe-server.log"),
    )
    parser.add_argument(
        "--image-dir",
        default=str(Path(__file__).resolve().parents[1] / "logs" / "phase0_images"),
    )
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parent / "results" / "image_correlation.json"),
    )
    args = parser.parse_args()

    expected = load_expected(Path(args.server_log))
    images = sorted(Path(args.image_dir).glob("*.png"))
    details = []
    for index, image_path in enumerate(images):
        if index >= len(expected):
            details.append({"label": image_path.stem, "match": False, "reason": "no answer line"})
            continue
        with PILImage.open(image_path) as image:
            actual = detect(image)
        want = [tuple(pair) for pair in expected[index]]
        match = actual == want
        details.append({"label": image_path.stem, "match": match})
        if not match:
            # Local debugging only; this text is not written to the JSON.
            print(f"MISMATCH {image_path.stem}: expected {want} got {actual}", file=sys.stderr)

    matched = sum(1 for item in details if item["match"])
    report = {
        "images": len(images),
        "answer_lines": len(expected),
        "matched": matched,
        "details": details,
        "verdict": "PASS" if images and matched == len(images) == len(expected) else "FAIL",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("images", "answer_lines", "matched", "verdict")},
                     indent=2))
    print(f"report: {out}")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
