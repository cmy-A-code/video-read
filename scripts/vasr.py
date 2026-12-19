#!/usr/bin/env python3
"""vasr.py - speech-to-text for videos, local and offline (faster-whisper).

  transcribe <video|audio> [--model medium] [--lang zh] [--start 0] [--end 300]

Pipeline: ffmpeg extracts 16 kHz mono WAV (whole file, or the given range)
-> faster-whisper (CTranslate2, int8 CPU) -> timestamped segments as JSON.

The WAV is decoded to a numpy array by this script instead of PyAV, because
faster-whisper's bundled PyAV path breaks on av>=19 (metadata_errors kwarg).

Model location: VASR_MODEL_DIR (default D:\\AI\\ai资源\\缓存\\whisper-models);
pre-fetched models live in <dir>/<size>/ and are loaded by path.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FFMPEG_DIRS = [os.environ.get("FFMPEG_DIR", "")]
MODEL_DIR = Path(os.environ.get("VASR_MODEL_DIR", str(Path.home() / ".cache" / "whisper-models")))


def resolve(tool: str) -> str:
    p = shutil.which(tool)
    if p:
        return p
    for d in FFMPEG_DIRS:
        if d and (Path(d) / f"{tool}.exe").is_file():
            return str(Path(d) / f"{tool}.exe")
    sys.exit(f"error: {tool} not found. Set FFMPEG_DIR.")


def extract_audio(src: Path, dest: Path, start: float = 0.0,
                  length: float = 0.0) -> None:
    cmd = [resolve("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if length > 0:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dest)]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0 or not dest.is_file() or dest.stat().st_size < 1024:
        sys.exit(f"error: no usable audio track extracted: {(r.stderr or '').strip()[:300]}")


def read_wav_16k(path: Path):
    """Decode our own ffmpeg-produced WAV into a float32 mono array @16 kHz."""
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getframerate() != 16000:
            sys.exit("error: internal WAV is not 16 kHz mono")
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def transcribe(src: Path, model_size: str, lang: str | None, beam: int,
               start: float = 0.0, length: float = 0.0, vad: bool = True) -> dict:
    from faster_whisper import WhisperModel

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="vasr-"))
    try:
        wav = tmpdir / "audio.wav"
        extract_audio(src, wav, start, length)
        audio = read_wav_16k(wav)

        t0 = time.time()
        # If the model was pre-fetched into MODEL_DIR/<size>, load that directory
        # directly; otherwise let faster-whisper download it into download_root.
        local = MODEL_DIR / model_size
        target = str(local) if (local / "model.bin").is_file() else model_size
        model = WhisperModel(target, device="cpu", compute_type="int8",
                             download_root=str(MODEL_DIR),
                             cpu_threads=max(4, (os.cpu_count() or 8) // 2))
        segs, info = model.transcribe(
            audio, language=lang or None, beam_size=beam,
            vad_filter=vad,
            vad_parameters={"min_silence_duration_ms": 500} if vad else None,
            condition_on_previous_text=False)

        out = []
        for s in segs:
            text = (s.text or "").strip()
            if text:
                out.append({"start": round(s.start + start, 2),
                            "end": round(s.end + start, 2),
                            "text": text})

        joined = ("".join if info.language in ("zh", "ja", "yue") else " ".join)(
            x["text"] for x in out)
        return {"file": str(src),
                "language": info.language,
                "language_probability": round(info.language_probability, 3),
                "duration_s": round(info.duration, 2),
                "range_s": [round(start, 2),
                            round(start + length, 2) if length > 0 else None],
                "model": model_size,
                "elapsed_s": round(time.time() - t0, 1),
                "segments": out,
                "text": joined}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["transcribe"])
    ap.add_argument("path")
    ap.add_argument("--model", default="medium",
                    help="tiny|base|small|medium|large-v3 (default medium)")
    ap.add_argument("--lang", default="", help="zh/en/ja...; empty = auto detect")
    ap.add_argument("--beam", type=int, default=5)
    ap.add_argument("--start", type=float, default=0.0, help="start second")
    ap.add_argument("--end", type=float, default=0.0, help="end second (0 = to the end)")
    ap.add_argument("--no-vad", dest="vad", action="store_false",
                    help="disable VAD; needed for singing/music-heavy audio, "
                         "which VAD otherwise discards as noise")
    args = ap.parse_args()

    src = Path(args.path).expanduser()
    if not src.is_file():
        sys.exit(f"error: not a file: {src}")

    length = max(0.0, args.end - args.start) if args.end > 0 else 0.0
    res = transcribe(src, args.model, args.lang.strip() or None, args.beam,
                     start=max(0.0, args.start), length=length, vad=args.vad)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
