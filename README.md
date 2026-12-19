# video-read

Local-first video understanding kit for AI agents:
- **Frames**: ffmpeg extraction, smart scene/similarity dedupe, contact sheets, point-in-time grabs.
- **Audio**: faster-whisper transcription with timestamps (VAD on/off).
- **Douyin download**: headful persistent-profile Edge captures the page-signed `/aweme/v1/web/aweme/detail/`
  response and downloads the watermark-free stream (or images for image posts).

The `SKILL.md` file is an agent skill (instructions for using the scripts). Scripts live in `scripts/`.

## Requirements

Python 3.10+, `playwright` (for `douyin_fetch.py`), `faster-whisper`, and ffmpeg on PATH or via `FFMPEG_DIR`.
Environment variables: `FFMPEG_DIR`, `VREAD_CACHE`, `VASR_MODEL_DIR`.

## Usage

```powershell
python scripts/vread.py probe <video>
python scripts/vread.py sheet <video> --mode smart
python scripts/vread.py frames <video> --at 12.5,30 --width 1280
python scripts/vasr.py transcribe <video> --lang zh
python scripts/douyin_fetch.py "<douyin url or share text>" --max-height 720
```

## License

MIT
