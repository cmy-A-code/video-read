# -*- coding: utf-8 -*-
"""抖音视频抓取（无水印）——给 video-read 技能用。

原理：抖音的 Web 详情接口必须由页面自己签名（a_bogus），外部直连一律 403
（`Blocked by ArgusSecurityPlugin Uifid Not Found`）。所以这里用一个**有头但
静音、持久化 profile 的 Edge** 打开视频页，监听页面自己发出的
`/aweme/v1/web/aweme/detail/` 响应，从里面取 `play_addr`（无水印地址），
再纯 HTTP 下载。不需要 API key、不依赖第三方解析站。

用法：
  python douyin_fetch.py "<抖音链接或整段分享文本>" [选项]

选项：
  --out DIR         输出目录（默认 ~/.cache/video-dl）
  --max-height N    画质上限，默认 720（1080 也行，文件更大）
  --audio-only      只下音频（转写用，省流量）
  --timeout N       等详情接口的秒数，默认 45
  --json            只输出 JSON（默认就输出 JSON）

输出（stdout 单行 JSON）：
  {ok, aweme_id, title, author, duration_s, path, bytes, height, images[], error?}
"""

import argparse
import json
import os
import shutil
import re
import sys
import time
import urllib.parse
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

_CACHE = Path.home() / ".cache" / "video-dl"
DEFAULT_OUT = _CACHE
PROFILE = _CACHE / "dy-profile"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36")

ID_PATTERNS = [
    r"douyin\.com/(?:share/)?video/(\d{15,25})",
    r"douyin\.com/.*?[?&]modal_id=(\d{15,25})",
    r"iesdouyin\.com/share/video/(\d{15,25})",
    r"aweme_id=(\d{15,25})",
]


def log(msg):
    print(f"[douyin] {msg}", file=sys.stderr, flush=True)


# ── 1. 解析 aweme_id ────────────────────────────────────────────────

def resolve_aweme_id(text: str) -> str:
    """从 URL / 分享文本里拿 aweme_id，短链跟随重定向。"""
    text = (text or "").strip()
    if text.isdigit() and 15 <= len(text) <= 25:
        return text

    for pat in ID_PATTERNS:
        m = re.search(pat, text)
        if m:
            return m.group(1)

    # 短链 v.douyin.com/xxxx/
    m = re.search(r"https?://v\.douyin\.com/[\w\-]+/?", text)
    if not m:
        m = re.search(r"https?://\S*douyin\.com/\S+", text)
    if not m:
        raise ValueError("没找到抖音链接或视频 ID")

    short = m.group(0)
    import requests
    r = requests.get(short, headers={"User-Agent": UA}, allow_redirects=True,
                     timeout=20, stream=True)
    final = r.url
    r.close()
    for pat in ID_PATTERNS:
        mm = re.search(pat, final)
        if mm:
            return mm.group(1)
    # 有些短链 302 到 iesdouyin 的 /share/video/<id>，已覆盖；再兜一层纯数字段
    mm = re.search(r"/(\d{15,25})(?:[/?#]|$)", final)
    if mm:
        return mm.group(1)
    raise ValueError(f"短链已解析到 {final}，但没取到 aweme_id")


# ── 2. 浏览器取详情 ────────────────────────────────────────────────

def fetch_detail(aweme_id: str, timeout: int = 45) -> tuple:
    """有头 Edge 打开视频页，截获页面自己的 detail 接口响应。

    返回 (detail, media)：media 是播放器实际请求的 DASH 流地址
    （抖音 detail JSON 里通常没有独立音轨地址，音频只能从播放器请求里拿）。
    """
    import asyncio
    from playwright.async_api import async_playwright

    captured, media = [], []
    video_url = f"https://www.douyin.com/video/{aweme_id}"

    async def _run():
        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(
                str(PROFILE), channel="msedge", headless=False,
                viewport={"width": 1280, "height": 820}, locale="zh-CN",
                args=["--disable-blink-features=AutomationControlled", "--mute-audio",
                      "--disable-features=Translate,MediaRouter", "--no-first-run",
                      "--window-position=-32000,-32000"],
            )
            await ctx.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
                "window.chrome=window.chrome||{runtime:{}};")
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()

            async def on_resp(r):
                u = r.url
                if "douyinvod" in u and ("media-audio" in u or "media-video" in u):
                    if u not in media:
                        media.append(u)
                if "aweme/v1/web/aweme/detail" not in u:
                    return
                if f"aweme_id={aweme_id}" not in u:
                    return
                try:
                    body = await r.text()
                except Exception:
                    return
                captured.append(body)

            page.on("response", lambda r: asyncio.create_task(on_resp(r)))
            try:
                await page.goto(video_url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                log(f"页面打开异常（继续等接口）: {e}")

            deadline = time.time() + timeout
            while time.time() < deadline and not captured:
                await page.wait_for_timeout(500)
            # 有些页面会持续轮询，多等 1.5 秒让首个完整响应落定 + 播放器把音视频流请求出来
            if captured:
                await page.wait_for_timeout(2000)
            await ctx.close()

    asyncio.run(_run())
    if not captured:
        raise RuntimeError(f"等了 {timeout}s 没截到详情接口（可能需要登录/视频不存在）")
    # 取最长的那份（轮询会有短的空响应）
    body = max(captured, key=len)
    data = json.loads(body)
    detail = data.get("aweme_detail")
    if not detail:
        raise RuntimeError("详情接口返回空 aweme_detail（视频可能已删除、私密或需要登录）")
    return detail, media


# ── 3. 选流 + 下载 ──────────────────────────────────────────────────

def pick_stream(detail: dict, max_height: int, audio_only: bool, media=None) -> dict:
    v = detail.get("video") or {}

    if audio_only:
        # 抖音 detail JSON 一般不带独立音轨，音频地址只能从播放器请求里拿
        for u in (media or []):
            if "media-audio" in u:
                return {"url": u, "height": 0, "bytes": 0, "fmt": "audio", "gear": "media-audio"}
        audio = v.get("audio") or {}
        for url in (audio.get("url_list") or []):
            if url:
                return {"url": url, "height": 0, "bytes": 0, "fmt": "audio", "gear": "audio"}
        return {}       # 交给调用方退化为「下视频再抽音轨」

    candidates = []

    for br in (v.get("bit_rate") or []):
        pa = br.get("play_addr") or {}
        url = (pa.get("url_list") or [None])[0]
        if not url:
            continue
        h = pa.get("height") or br.get("height") or 0
        fmt = (br.get("format") or "").lower()
        candidates.append({
            "url": url,
            "height": h,
            "width": pa.get("width") or 0,
            "bytes": pa.get("data_size") or 0,
            "fmt": fmt,
            "gear": br.get("gear_name") or "",
        })

    if not candidates:
        for key in ("play_addr", "play_addr_h264", "play_addr_265", "download_addr"):
            pa = v.get(key) or {}
            for url in (pa.get("url_list") or []):
                if url:
                    candidates.append({
                        "url": url, "height": pa.get("height") or 0,
                        "width": pa.get("width") or 0,
                        "bytes": pa.get("data_size") or 0, "fmt": "mp4", "gear": key,
                    })
                    break

    if not candidates:
        raise RuntimeError("详情里没有可用播放地址")

    # 先取不超过上限的最高清晰度；没有符合的（如 540 档实际是 576 高）就取最接近的那档
    # 同清晰度优先 mp4 合并流（dash 还得再合音视频）
    fitting = [c for c in candidates if not max_height or c["height"] <= max_height]
    pool = fitting or candidates
    pool.sort(key=lambda c: (c["fmt"].startswith("mp4"), c["height"]), reverse=True)
    if not fitting:
        pool.sort(key=lambda c: (c["fmt"].startswith("mp4"), -abs(c["height"] - max_height)), reverse=True)
    best = pool[0]

    if audio_only:
        audio = v.get("audio") or {}
        for url in (audio.get("url_list") or []):
            return {"url": url, "height": 0, "bytes": 0, "fmt": "audio", "gear": "audio"}
    return best


def download(url: str, dest: Path, referer: str = "https://www.douyin.com/") -> int:
    import requests
    tmp = dest.with_suffix(dest.suffix + ".part")
    headers = {"User-Agent": UA, "Referer": referer, "Accept": "*/*"}
    total = 0
    with requests.get(url, headers=headers, stream=True, timeout=60) as r:
        if r.status_code != 200:
            raise RuntimeError(f"下载 HTTP {r.status_code}")
        total = int(r.headers.get("content-length") or 0)
        done = 0
        last = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                if total and done - last > total // 10:
                    last = done
                    log(f"{done * 100 // total}% ({done // 1048576}MB/{total // 1048576}MB)")
    tmp.replace(dest)
    return dest.stat().st_size


def probe_video(path: Path) -> dict:
    """用 ffprobe 复核落盘文件（跳过下载时也能报真实分辨率/时长）。"""
    ffprobe = Path(shutil.which("ffprobe") or "")
    if not ffprobe.exists() or not path.exists():
        return {}
    import subprocess
    try:
        r = subprocess.run(
            [str(ffprobe), "-v", "error",
             "-show_entries", "stream=codec_type,width,height:format=duration",
             "-of", "json", str(path)],
            capture_output=True, timeout=40)
        d = json.loads(r.stdout.decode("utf-8", "ignore") or "{}")
        vs = [s for s in d.get("streams", []) if s.get("codec_type") == "video"]
        out = {}
        if vs:
            out["height"] = vs[0].get("height")
            out["width"] = vs[0].get("width")
        dur = (d.get("format") or {}).get("duration")
        if dur:
            out["duration_s"] = round(float(dur), 1)
        return out
    except Exception:
        return {}


def extract_audio(src: Path, dest: Path) -> None:
    """从视频里无损抽音轨（抖音音轨本来就是 aac，直接 copy）。"""
    ffmpeg = Path(shutil.which("ffmpeg") or "")
    if not ffmpeg.exists():
        raise RuntimeError(f"找不到 ffmpeg: {ffmpeg}")
    import subprocess
    r = subprocess.run([str(ffmpeg), "-y", "-v", "error", "-i", str(src),
                        "-vn", "-acodec", "copy", str(dest)],
                       capture_output=True, timeout=600)
    if r.returncode != 0 or not dest.exists():
        raise RuntimeError("抽音轨失败: " + r.stderr.decode("utf-8", "ignore")[:200])
    log(f"已抽音轨 -> {dest.name} ({dest.stat().st_size / 1048576:.1f}MB)")


def safe_name(s: str, limit: int = 40) -> str:
    s = re.sub(r"[\\/:*?\"<>|\r\n\t#@]", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] or "douyin"

def do_login(wait_s: int = 180):
    """打开持久化 profile 的抖音首页，等用户扫码登录；登录态留在 profile 里。"""
    import asyncio
    from playwright.async_api import async_playwright

    async def _run():
        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(
                str(PROFILE), channel="msedge", headless=False,
                viewport={"width": 1180, "height": 860}, locale="zh-CN",
                args=["--disable-blink-features=AutomationControlled", "--mute-audio",
                      "--disable-features=Translate,MediaRouter", "--no-first-run"])
            await ctx.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
            print("[douyin] 浏览器已打开，请在窗口里扫码登录抖音…", file=sys.stderr, flush=True)
            ok = False
            for _ in range(wait_s // 3):
                await page.wait_for_timeout(3000)
                cookies = await ctx.cookies()
                names = {c["name"] for c in cookies}
                if {"sessionid", "sessionid_ss", "sid_guard"} & names:
                    ok = True
                    break
            await ctx.close()
            return ok

    ok = asyncio.run(_run())
    print(json.dumps({"ok": ok, "profile": str(PROFILE),
                      "hint": "已登录" if ok else "未检测到登录态，可重试"},
                     ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target", nargs="?", help="抖音链接 / 分享文本 / aweme_id")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--max-height", type=int, default=720)
    ap.add_argument("--audio-only", action="store_true")
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--login", action="store_true", help="打开浏览器扫码登录（登录态持久保存）")
    args = ap.parse_args()

    if args.login:
        do_login(args.timeout if args.timeout != 45 else 180)
        return
    if not args.target:
        ap.error("需要抖音链接或 --login")

    result = {"ok": False}
    try:
        aweme_id = resolve_aweme_id(args.target)
        result["aweme_id"] = aweme_id
        log(f"aweme_id = {aweme_id}")

        detail, media = fetch_detail(aweme_id, timeout=args.timeout)
        v = detail.get("video") or {}
        author = (detail.get("author") or {}).get("nickname") or ""
        title = (detail.get("desc") or "").strip()
        dur = round((v.get("duration") or 0) / 1000.0, 1)
        images = detail.get("images") or []

        result.update({
            "title": title, "author": author, "duration_s": dur,
            "images": [((im.get("url_list") or [None])[0]) for im in images if im.get("url_list")],
            "create_time": detail.get("create_time"),
            "digg_count": (detail.get("statistics") or {}).get("digg_count"),
        })

        outdir = Path(args.out)
        outdir.mkdir(parents=True, exist_ok=True)

        if images and not args.audio_only:
            # 图文作品：下载全部图片
            saved = []
            for i, u in enumerate(result["images"][:30], 1):
                p = outdir / f"dy-{aweme_id}-{i:02d}.jpg"
                try:
                    download(u, p)
                    saved.append(str(p))
                except Exception as e:
                    log(f"图 {i} 失败: {e}")
            result.update({"ok": bool(saved), "kind": "images", "files": saved,
                           "path": saved[0] if saved else None})
            print(json.dumps(result, ensure_ascii=False))
            return

        stream = pick_stream(detail, args.max_height, args.audio_only, media)
        if args.audio_only and not stream:
            # 没有独立音轨 → 下视频再抽音轨（保证结果正确）
            log("未取到独立音轨，改为下载视频后抽取音轨")
            stream = pick_stream(detail, args.max_height, False, media)
            stream["_need_extract"] = True

        ext = ".m4a" if args.audio_only else ".mp4"
        tag = "audio" if args.audio_only else f"{stream.get('height') or 0}p"
        fname = f"dy-{aweme_id}-{tag}" + ("" if not title else "-" + safe_name(title)) + ext
        dest = outdir / fname
        src_mp4 = None
        if args.audio_only and stream.get("_need_extract"):
            src_mp4 = outdir / f"dy-{aweme_id}-src.mp4"
            if not src_mp4.exists():
                log(f"下载源视频 {stream.get('height')}p -> {src_mp4.name}")
                download(stream["url"], src_mp4)

        if dest.exists() and dest.stat().st_size > 100 * 1024:
            log(f"已存在，跳过下载: {dest.name}")
        elif args.audio_only and stream.get("_need_extract"):
            extract_audio(src_mp4, dest)
            try:
                src_mp4.unlink()
            except Exception:
                pass
        else:
            log(f"下载 {stream['height']}p {stream['gear']} "
                f"{(stream['bytes'] or 0) / 1048576:.1f}MB -> {dest.name}")
            download(stream["url"], dest)

        real = probe_video(dest)
        result.update({
            "ok": True, "kind": "audio" if args.audio_only else "video",
            "path": str(dest), "bytes": dest.stat().st_size,
            "height": real.get("height") or stream.get("height"),
            "width": real.get("width") or stream.get("width"),
            "duration_s": real.get("duration_s") or dur,
            "format": stream.get("fmt"), "gear": stream.get("gear"),
        })
        log(f"完成 {dest.stat().st_size / 1048576:.1f}MB")
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
