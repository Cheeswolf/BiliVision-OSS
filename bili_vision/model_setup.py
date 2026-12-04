"""Model installation for BiliVision.

Downloads the local ASR/VAD models that are not Python packages:
  * SenseVoiceSmall int8 (sherpa-onnx archive, ~1 GB download; only int8 kept)
  * Silero VAD (sherpa-onnx, ~0.6 MB)
  * optionally the faster-whisper small CTranslate2 model (fallback ASR)

Run:  python -m bili_vision.model_setup [--whisper] [--force]
"""
from __future__ import annotations

import argparse
import shutil
import ssl
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "artifacts" / "models"
SENSEVOICE_DIR = MODELS / "sensevoice"
VAD_DIR = MODELS / "vad"
WHISPER_DIR = MODELS / "whisper"
SENSEVOICE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2"
)
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def _download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "BiliVision/1.0"})
    with urllib.request.urlopen(request, timeout=180, context=_ssl_context()) as response, \
            open(target, "wb") as handle:
        total = 0
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            handle.write(chunk)
            total += len(chunk)
            if total % (100 << 20) < (1 << 20):
                print(f"  downloaded {total / 1024 / 1024:.0f} MB", flush=True)
    print(f"  saved {target} ({target.stat().st_size / 1024 / 1024:.1f} MB)")


def install_sensevoice(force: bool = False) -> Path:
    target = SENSEVOICE_DIR / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
    model = target / "model.int8.onnx"
    tokens = target / "tokens.txt"
    if model.exists() and tokens.exists() and not force:
        print(f"SenseVoice int8 already present: {target}")
        return target
    archive = SENSEVOICE_DIR / "model.tar.bz2"
    print("Downloading SenseVoiceSmall (about 1 GB) ...")
    _download(SENSEVOICE_URL, archive)
    print("Extracting ...")
    with tarfile.open(archive, "r:bz2") as tar:
        tar.extractall(SENSEVOICE_DIR)
    archive.unlink(missing_ok=True)
    full_model = target / "model.onnx"
    if full_model.exists():
        full_model.unlink()  # only the int8 model is used; saves ~0.9 GB
    if not model.exists():
        raise FileNotFoundError(f"SenseVoice int8 model missing after extraction: {model}")
    print(f"SenseVoice ready: {target}")
    return target


def install_vad(force: bool = False) -> Path:
    target = VAD_DIR / "silero_vad.onnx"
    if target.exists() and not force:
        print(f"Silero VAD already present: {target}")
        return target
    print("Downloading Silero VAD ...")
    _download(VAD_URL, target)
    return target


def install_whisper(force: bool = False) -> None:
    model_dir = WHISPER_DIR
    if (model_dir / "models--Systran--faster-whisper-small").exists() and not force:
        print(f"faster-whisper small already present: {model_dir}")
        return
    print("Downloading faster-whisper small (fallback ASR, ~486 MB) ...")
    from faster_whisper import WhisperModel

    model_dir.mkdir(parents=True, exist_ok=True)
    WhisperModel("small", device="cpu", compute_type="int8", download_root=str(model_dir))
    print(f"faster-whisper ready: {model_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Install BiliVision local models")
    parser.add_argument("--whisper", action="store_true", help="also install the Whisper fallback")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    install_vad(force=args.force)
    install_sensevoice(force=args.force)
    if args.whisper:
        install_whisper(force=args.force)
    print("Model installation complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
