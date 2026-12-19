#!/usr/bin/env python3
"""vread.py - turn a video into frames an image-capable model can actually read.

Subcommands
  probe   <video>                     metadata JSON (duration/res/fps/codecs/audio)
  scenes  <video> [--th 0.3]          list scene-change timestamps
  frames  <video> [--n 12] [--at t1,t2] [--mode uniform|scene|sequential]
                                      extract individual frames, print JSON manifest
  sheet   <video> [--n 12] [--cols 4] build one contact sheet (grid) for a quick overview

Robustness: broken or partially-downloaded files are detected ("partial file"),
the frames that cannot be reached are re-sampled with a single sequential pass,
and the manifest reports the effective readable duration.

Output is JSON on stdout so the caller can pick which frames to read next.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CACHE = Path(os.environ.get("VREAD_CACHE", str(Path.home() / ".cache" / "video-frames")))
FFMPEG_DIRS = [os.environ.get("FFMPEG_DIR", "")]


def resolve(tool: str) -> str:
    p = shutil.which(tool)
    if p:
        return p
    for d in FFMPEG_DIRS:
        if d and (Path(d) / f"{tool}.exe").is_file():
            return str(Path(d) / f"{tool}.exe")
    sys.exit(f"error: {tool} not found. Set FFMPEG_DIR or install ffmpeg.")


def run(cmd, timeout=600):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _fps(frac: str) -> float:
    try:
        a, b = frac.split("/")
        return round(float(a) / float(b), 3) if float(b) else 0.0
    except Exception:
        return 0.0


def probe(video: Path) -> dict:
    r = run([resolve("ffprobe"), "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(video)])
    if r.returncode != 0:
        sys.exit(f"error: ffprobe failed: {r.stderr.strip()[:400]}")
    info = json.loads(r.stdout or "{}")
    fmt = info.get("format", {}) or {}
    out = {"file": str(video),
           "size_mb": round(int(fmt.get("size", 0)) / 1048576, 2),
           "duration_s": round(float(fmt.get("duration", 0) or 0), 3),
           "bitrate_kbps": round(int(fmt.get("bit_rate", 0) or 0) / 1000),
           "video": None, "audio": None,
           "partial": False, "effective_duration_s": None}
    for s in info.get("streams", []) or []:
        if s.get("codec_type") == "video" and out["video"] is None:
            out["video"] = {"codec": s.get("codec_name"),
                            "width": s.get("width"), "height": s.get("height"),
                            "fps": _fps(s.get("avg_frame_rate") or "0/0"),
                            "frames": s.get("nb_frames")}
        elif s.get("codec_type") == "audio" and out["audio"] is None:
            out["audio"] = {"codec": s.get("codec_name"),
                            "channels": s.get("channels"),
                            "sample_rate": s.get("sample_rate")}
    return out


def effective_duration(video: Path) -> tuple[float | None, bool]:
    """Full sequential decode to find how much is really readable (broken files).

    Progress comes from -progress on stdout (out_time_us), because -v error
    suppresses the stats lines that would otherwise carry the time."""
    r = run([resolve("ffmpeg"), "-hide_banner", "-v", "error", "-i", str(video),
             "-progress", "pipe:1", "-f", "null", "-"], timeout=1800)
    partial = "partial file" in (r.stderr or "")
    us = re.findall(r"out_time_us=(\d+)", r.stdout or "")
    eff = round(int(us[-1]) / 1e6, 3) if us and int(us[-1]) > 0 else None
    if eff is None:
        packed = re.findall(r"out_time=(\d+):(\d+):(\d+\.?\d*)", r.stdout or "")
        if packed:
            h, m, s = packed[-1]
            eff = round(int(h) * 3600 + int(m) * 60 + float(s), 3)
    return eff, partial


def scenes(video: Path, th: float) -> list[float]:
    r = run([resolve("ffmpeg"), "-hide_banner", "-i", str(video),
             "-vf", f"select='gt(scene,{th})',showinfo", "-f", "null", "-"])
    return sorted({round(float(t), 3)
                   for t in re.findall(r"pts_time:([0-9.]+)", r.stderr or "")})


def _even_times(duration: float, n: int) -> list[float]:
    if duration <= 0:
        return [0.0]
    step = duration / (n + 1)
    return [round(step * i, 3) for i in range(1, n + 1)]


def seek_one(video: Path, t: float, width: int, dest: Path) -> bool:
    r = run([resolve("ffmpeg"), "-hide_banner", "-loglevel", "error",
             "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
             "-vf", f"scale={width}:-2:flags=lanczos", "-q:v", "3",
             "-y", str(dest)], timeout=180)
    return r.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def sequential_sample(video: Path, outdir: Path, n: int, width: int,
                      duration: float) -> list[dict]:
    """One decode pass, evenly spaced frames. Survives broken/partial files."""
    if duration <= 0 or n <= 0:
        return []
    pattern = outdir / "seq_%03d.jpg"
    for old in outdir.glob("seq_*.jpg"):
        old.unlink(missing_ok=True)
    rate = n / duration
    run([resolve("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(video),
         "-vf", f"fps={rate:.6f},scale={width}:-2:flags=lanczos",
         "-frames:v", str(n), "-q:v", "3", "-y", str(pattern)], timeout=1800)
    frames = []
    for i, p in enumerate(sorted(outdir.glob("seq_*.jpg")), 1):
        if p.stat().st_size == 0:
            continue
        frames.append({"index": i, "t": round(i * duration / n, 2),
                       "path": str(p), "kb": round(p.stat().st_size / 1024)})
    return frames


def dhash(path: Path) -> int:
    """64-bit difference hash used to spot duplicate pictures cheaply."""
    from PIL import Image

    im = Image.open(path).convert("L").resize((9, 8), Image.LANCZOS)
    px = list(im.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def smart_sample(video: Path, outdir: Path, width: int, scan_fps: float,
                 th: int, max_frames: int) -> tuple[list[dict], dict]:
    """Decode at scan_fps, collapse near-duplicates, keep one frame per picture.

    This is the fix for uniform sampling missing content between samples: the
    frame count adapts to how much the video actually changes, instead of being
    fixed before anyone looked at the video.
    """
    dense = outdir / "_scan"
    dense.mkdir(parents=True, exist_ok=True)
    for old in dense.glob("d_*.jpg"):
        old.unlink(missing_ok=True)

    r = run([resolve("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(video), "-vf", f"fps={scan_fps},scale=160:-2",
             str(dense / "d_%05d.jpg")], timeout=3600)
    files = sorted(dense.glob("d_*.jpg"))
    if not files:
        sys.exit(f"error: scan produced no frames: {(r.stderr or '').strip()[:300]}")

    groups: list[list[int]] = []      # group -> dense frame indices
    reps: list[int] = []
    for idx, p in enumerate(files):
        h = dhash(p)
        for g, rep in enumerate(reps):
            if _hamming(h, rep) <= th:
                groups[g].append(idx)
                break
        else:
            reps.append(h)
            groups.append([idx])

    picked = [g[len(g) // 2] for g in groups]        # middle frame of each picture
    if len(picked) > max_frames:                      # too many: keep it time-uniform
        step = len(picked) / max_frames
        picked = [picked[int(i * step)] for i in range(max_frames)]

    for old in outdir.glob("f[0-9][0-9][0-9]_*.jpg"):
        old.unlink(missing_ok=True)
    frames = []
    for i, dense_idx in enumerate(picked, 1):
        t = round(dense_idx / scan_fps, 2)
        dest = outdir / f"f{i:03d}_{t:07.2f}s.jpg"
        if seek_one(video, t, width, dest):
            frames.append({"index": i, "t": t, "path": str(dest),
                           "kb": round(dest.stat().st_size / 1024)})
    stats = {"scan_fps": scan_fps, "distinct_pictures": len(groups),
             "frames_kept": len(frames), "max_frames": max_frames,
             "threshold": th}
    return frames, stats


def _label_font(size: int):
    from PIL import ImageFont
    for cand in (r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\arial.ttf",
                 r"C:\Windows\Fonts\segoeui.ttf"):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size)
            except Exception:
                pass
    return ImageFont.load_default()


def contact_sheet(frames: list[dict], dest: Path, cols: int, cell_w: int) -> dict:
    from PIL import Image, ImageDraw
    usable = [f for f in frames if f.get("path")]
    if not usable:
        sys.exit("error: no frames could be extracted from this video")
    imgs = []
    for f in usable:
        im = Image.open(f["path"]).convert("RGB")
        imgs.append((f, im.resize((cell_w, round(cell_w * im.height / im.width)),
                                  Image.LANCZOS)))
    cell_h = max(im.height for _, im in imgs)
    pad, bar = 6, 26
    rows = (len(imgs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell_w + pad * (cols + 1),
                              rows * (cell_h + bar) + pad * (rows + 1)), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    font = _label_font(18)
    for idx, (f, im) in enumerate(imgs):
        r, c = divmod(idx, cols)
        x = pad + c * (cell_w + pad)
        y = pad + r * (cell_h + bar + pad)
        sheet.paste(im, (x, y))
        draw.text((x + 3, y + cell_h + 3), f"{f['index']}  {f['t']:.2f}s",
                  fill=(235, 235, 245), font=font)
    sheet.save(dest, quality=88)
    return {"path": str(dest), "kb": round(dest.stat().st_size / 1024),
            "grid": f"{cols}x{rows}", "cells": len(imgs), "cell_w": cell_w}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["probe", "scenes", "frames", "sheet"])
    ap.add_argument("video")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--at", default="")
    ap.add_argument("--mode", choices=["uniform", "scene", "sequential", "smart"],
                    default="uniform")
    ap.add_argument("--th", type=float, default=0.3)
    ap.add_argument("--scan-fps", type=float, default=1.0,
                    help="smart mode: how densely to scan before de-duplicating")
    ap.add_argument("--dup-th", type=int, default=12,
                    help="smart mode: dhash distance under which two frames are "
                         "the same picture (higher = fewer, coarser frames)")
    ap.add_argument("--max-frames", type=int, default=40,
                    help="smart mode: hard cap on kept frames")
    ap.add_argument("--width", type=int, default=768)
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    video = Path(args.video).expanduser()
    if not video.is_file():
        sys.exit(f"error: not a file: {video}")

    if args.cmd == "probe":
        print(json.dumps(probe(video), ensure_ascii=False, indent=2))
        return

    if args.cmd == "scenes":
        ts = scenes(video, args.th)
        print(json.dumps({"file": str(video), "threshold": args.th,
                          "count": len(ts), "times": ts},
                         ensure_ascii=False, indent=2))
        return

    meta = probe(video)
    duration = meta["duration_s"]
    tag = hashlib.sha1(str(video).encode("utf-8")).hexdigest()[:8]
    outdir = Path(args.out) if args.out else CACHE / f"{video.stem[:40]}-{tag}"
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("f[0-9][0-9][0-9]_*.jpg"):
        old.unlink(missing_ok=True)

    notes: list[str] = []
    frames: list[dict] = []

    if args.at.strip():
        times = [round(float(x), 3) for x in args.at.split(",") if x.strip()]
        for i, t in enumerate(times, 1):
            dest = outdir / f"f{i:03d}_{t:07.2f}s.jpg"
            if seek_one(video, t, args.width, dest):
                frames.append({"index": i, "t": t, "path": str(dest),
                               "kb": round(dest.stat().st_size / 1024)})
            else:
                frames.append({"index": i, "t": t, "path": None,
                               "error": "frame not reachable (beyond readable range?)"})
    elif args.mode == "sequential":
        frames = sequential_sample(video, outdir, args.n, args.width, duration)
    elif args.mode == "smart":
        frames, stats = smart_sample(video, outdir, args.width, args.scan_fps,
                                     args.dup_th, args.max_frames)
        notes.append("smart mode: scanned at {scan_fps} fps, "
                     "{distinct_pictures} distinct picture(s) found, "
                     "{frames_kept} kept".format(**stats))
        meta["smart"] = stats
    else:
        if args.mode == "scene":
            found = scenes(video, args.th)
            if len(found) > args.n:
                step = len(found) / args.n
                found = [found[int(i * step)] for i in range(args.n)]
            times = found or _even_times(duration, args.n)
            notes.append(f"scene mode: {len(found)} cut(s) at threshold {args.th}")
        else:
            times = _even_times(duration, args.n)

        failed = []
        for i, t in enumerate(times, 1):
            dest = outdir / f"f{i:03d}_{t:07.2f}s.jpg"
            if seek_one(video, t, args.width, dest):
                frames.append({"index": i, "t": t, "path": str(dest),
                               "kb": round(dest.stat().st_size / 1024)})
            else:
                failed.append(t)

        if failed:
            eff, partial = effective_duration(video)
            meta["partial"] = partial
            meta["effective_duration_s"] = eff
            notes.append(f"{len(failed)} seek(s) failed; readable range ends ~{eff}s")
            real = eff if (eff and eff > 0) else duration
            resampled = sequential_sample(video, outdir, args.n, args.width, real)
            if len(resampled) >= len([f for f in frames if f.get("path")]):
                notes.append(f"re-sampled sequentially within {real:.1f}s")
                frames = resampled
            meta["duration_s"] = real

    result = {"file": str(video), "outdir": str(outdir), "meta": meta,
              "mode": args.mode, "notes": notes,
              "frames": [f for f in frames if f.get("path")] or frames,
              "failed": [f for f in frames if not f.get("path")]}
    if args.cmd == "sheet":
        result["sheet"] = contact_sheet(frames, outdir / "contact-sheet.jpg",
                                        args.cols, args.width)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
