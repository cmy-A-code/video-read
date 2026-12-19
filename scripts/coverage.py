#!/usr/bin/env python3
"""Measure how much a sparse frame sample misses, against a dense 1 fps ground truth.

Idea: decode the video at 1 fps (dense), collapse near-identical frames by
difference-hash, and count how many genuinely distinct pictures the video has.
Then take the sparse sample that vread would produce (e.g. 16 frames) and count
how many of those distinct pictures it actually lands on. The miss rate is the
quantitative cost of sampling instead of watching continuously.

Usage: coverage.py <video> --n 16
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FFMPEG_DIRS = [os.environ.get("FFMPEG_DIR", "")]


def resolve(tool: str) -> str:
    p = shutil.which(tool)
    if p:
        return p
    for d in FFMPEG_DIRS:
        if (Path(d) / f"{tool}.exe").is_file():
            return str(Path(d) / f"{tool}.exe")
    sys.exit(f"missing {tool}")


def dhash(path: Path) -> int:
    """64-bit difference hash; robust to scaling and mild compression noise."""
    from PIL import Image

    im = Image.open(path).convert("L").resize((9, 8), Image.LANCZOS)
    px = list(im.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            left = px[row * 9 + col]
            right = px[row * 9 + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def unique_groups(hashes: list[tuple[float, int]], threshold: int) -> list[list[float]]:
    """Greedy grouping: each group = frames visually close to its first member."""
    groups: list[list[float]] = []
    reps: list[int] = []
    for t, h in hashes:
        for i, rep in enumerate(reps):
            if hamming(h, rep) <= threshold:
                groups[i].append(t)
                break
        else:
            reps.append(h)
            groups.append([t])
    return groups


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--n", type=int, default=16, help="sparse sample size to test")
    ap.add_argument("--fps", type=float, default=1.0, help="ground-truth sample rate")
    ap.add_argument("--threshold", type=int, default=12,
                    help="dhash hamming distance under which two frames count as "
                         "the same picture")
    args = ap.parse_args()

    video = Path(args.video)
    if not video.is_file():
        sys.exit(f"not a file: {video}")

    tmp = Path(tempfile.mkdtemp(prefix="cov-"))
    try:
        dense_dir = tmp / "dense"
        dense_dir.mkdir()
        subprocess.run(
            [resolve("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(video), "-vf", f"fps={args.fps},scale=160:-2",
             str(dense_dir / "d_%05d.jpg")],
            capture_output=True, timeout=3600)

        dense = sorted(dense_dir.glob("d_*.jpg"))
        hashes = [(round(i / args.fps, 2), dhash(p)) for i, p in enumerate(dense)]
        groups = unique_groups(hashes, args.threshold)
        distinct = len(groups)

        # Sparse sample exactly like vread: n frames spread evenly.
        sparse_dir = tmp / "sparse"
        sparse_dir.mkdir()
        duration = len(dense) / args.fps
        step = duration / (args.n + 1)
        times = [round(step * i, 3) for i in range(1, args.n + 1)]
        for i, t in enumerate(times, 1):
            subprocess.run(
                [resolve("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                 "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                 "-vf", "scale=160:-2", str(sparse_dir / f"s_{i:03d}.jpg")],
                capture_output=True, timeout=180)
        sparse = [(i, dhash(p)) for i, p in enumerate(
            sorted(sparse_dir.glob("s_*.jpg")), 1)]

        # For each distinct picture, is it hit by at least one sparse frame?
        rep_hashes = []
        for g in groups:
            t = g[0]
            idx = min(int(t * args.fps), len(dense) - 1)
            rep_hashes.append(dhash(dense[idx]))

        hit = 0
        for rep in rep_hashes:
            if any(hamming(rep, h) <= args.threshold for _, h in sparse):
                hit += 1

        out = {
            "video": str(video),
            "duration_s": round(duration, 1),
            "ground_truth_frames": len(dense),
            "ground_truth_fps": args.fps,
            "distinct_pictures": distinct,
            "avg_picture_hold_s": round(duration / distinct, 2) if distinct else None,
            "sparse_n": len(sparse),
            "distinct_hit": hit,
            "recall": round(hit / distinct, 3) if distinct else None,
            "missed_pictures": distinct - hit,
            "miss_rate": round(1 - hit / distinct, 3) if distinct else None,
            "group_sizes": sorted((len(g) for g in groups), reverse=True)[:5],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
