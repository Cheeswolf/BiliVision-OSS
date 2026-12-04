"""Run the v1.0 full-file SenseVoice transcription once, for an external timeout.

The parent benchmark starts this in a subprocess and kills it after a fixed
budget, because the v1.0 implementation has no cancellation and a 69-minute
video needs roughly an hour on this CPU. It only prints a JSON line when it
actually finishes.

    python tests\\v11_asr_budget.py <16k-mono-wav>
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bili_vision.transcript_source import transcribe_sensevoice  # noqa: E402


def main() -> int:
    wav = Path(sys.argv[1])
    started = time.perf_counter()
    result = transcribe_sensevoice(wav)
    print(
        json.dumps(
            {
                "finished": True,
                "elapsed_seconds": round(time.perf_counter() - started, 2),
                "segments": len(result.get("segments") or []),
                "vad_segments": result.get("vad_segments"),
                "model": result.get("model"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
