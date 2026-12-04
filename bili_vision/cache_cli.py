"""Cache inspection and cleanup CLI.

    python -m bili_vision.cache_cli --stats
    python -m bili_vision.cache_cli --enforce
    python -m bili_vision.cache_cli --purge
"""
from __future__ import annotations

import argparse
import shutil

from .video_source import AUDIO_DIR, CACHE_DIR, TRANSCRIPT_DIR, cache_stats, enforce_cache_limit


def _purge() -> None:
    for folder in (CACHE_DIR, AUDIO_DIR, TRANSCRIPT_DIR):
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True, exist_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or clean the BiliVision media cache")
    parser.add_argument("--stats", action="store_true")
    parser.add_argument("--enforce", action="store_true", help="evict oldest files until under the limit")
    parser.add_argument("--purge", action="store_true", help="delete all videos/audio/transcripts")
    args = parser.parse_args()

    if args.purge:
        _purge()
        print("cache purged")
    if args.enforce:
        print("after enforce:", enforce_cache_limit())
    stats = cache_stats()
    print(f"files={stats['files']} bytes={stats['bytes']} limit={stats['limit_bytes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
