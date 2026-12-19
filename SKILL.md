---
name: video-read
description: "看视频、识别视频内容、视频转文字。抽帧用原生视觉读画面，本地 whisper 转写声音。含抖音/B站/YouTube 下载。触发词：看视频、识别视频、视频里说了什么、视频转文字、视频字幕、语音转写、录屏分析、视频第几分钟、抖音视频、这个抖音、抖音链接。"
---

# Video Read（视频识别）

两条腿：**画面**用 ffmpeg 抽帧后由原生视觉（`read_image`）直接看，**声音**用本地 faster-whisper 离线转写。
全程本机运行，不外传、不花 API 费用。

- `scripts/vread.py` —— 抽帧、联系表、场景检测、定点取帧
- `scripts/vasr.py` —— 音频转写（带时间戳）

## 环境

| 组件 | 位置 |
|---|---|
| ffmpeg 9.0.2 | `%FFMPEG_DIR%\{ffmpeg,ffprobe}.exe`（未改系统 PATH，脚本内自动解析） |
| Python | `python` |
| whisper 模型 | `%VASR_MODEL_DIR%\medium`（1.4GB，medium int8） |
| 帧缓存 | `%VREAD_CACHE%\<hashed>\` |
| 视频下载 | `%DY_OUT%\`（抖音 fallback 用） |
| 抖音 profile | `%DY_PROFILE%`（ttwid/登录态；删了要重新访问或 `--login`） |

调用模板（一律绝对路径）：

```powershell
$py='python'
$vr='<repo>\scripts\vread.py'
$va='<repo>\scripts\vasr.py'
$dy='<repo>\scripts\douyin_fetch.py'
```

## 三、在线链接：先下载再识别

本机已有 `yt-dlp 2026.8.19`（支持 B站、YouTube、TikTok 等 1752 个站点）。

```powershell
$y='yt-dlp'
$env:Path = "%FFMPEG_DIR%;" + $env:Path   # 合并音视频流必须靠 ffmpeg
& $y --no-playlist -f "bv*[height<=720]+ba/b[height<=720]/b" `
     --merge-output-format mp4 `
     -o "%DY_OUT%\%(id)s.%(ext)s" "<URL>"
```

下载完把 `%DY_OUT%\<id>.mp4` 交给上面的抽帧/转写流程。

**平台实测（2026-10-30 更新）**

| 平台 | 状态 | 说明 |
|---|---|---|
| B站 | ✅ 免登录全自动 | 实测 212 秒 MV：解析 + 下载 9.9MB 共 2.7 秒。未登录最高 480p，够识别；要 1080p 需登录 cookie |
| YouTube / TikTok / 微博 | ✅ 走 yt-dlp | 同一条命令 |
| 抖音 | ✅ 用 `scripts/douyin_fetch.py`（见下） | yt-dlp 那条路走不通，别试了 |

### 抖音：走 `douyin_fetch.py`（2026-10-30 打通的）

**为什么 yt-dlp 不行**：抖音 Web 详情接口必须由页面自己签名（`a_bogus`），外部直连一律
`403 Blocked by ArgusSecurityPlugin Uifid Not Found`；导浏览器 cookie 给 yt-dlp 也一样
（实测 26 个 cookie 仍 403）。`iesdouyin` 分享页 SSR 里也没有视频数据。第三方解析站
（api.douyin.wtf 等）端点已失效/超时，别依赖。

**做法**：用一个**有头但静音、窗口移出屏幕外、持久化 profile 的 Edge** 打开视频页，
监听页面自己发出的 `/aweme/v1/web/aweme/detail/` 响应，取 `play_addr`（无水印直链），
再纯 HTTP 下载。不需要 API key、不依赖第三方站点。

```powershell
$dy='<repo>\scripts\douyin_fetch.py'

# 最常用：直接吃链接 / 整段分享文本 / 裸 aweme_id
& $py $dy '7.68 复制打开抖音… https://v.douyin.com/xxxx/'
& $py $dy 'https://www.douyin.com/video/7700948364954848548' --max-height 720

# 只要声音（转写用，省 70% 流量）：834 秒视频 95MB → 20MB
& $py $dy '<抖音链接>' --audio-only

# 需要时才登录一次（私密/好友可见视频）；扫码后登录态留在 profile 里，之后不用再登
& $py $dy --login
```

输出单行 JSON：`{ok, aweme_id, title, author, duration_s, path, bytes, height, ...}`，
`path` 直接喂给 `vread.py` / `vasr.py` 即可。

| 参数 | 作用 |
|---|---|
| `--max-height N` | 画质上限，默认 720。抖音档位是 1080/720/576（"540"档实际 576 高），没有刚好等于上限的档会挑最接近的 |
| `--audio-only` | 只取音轨。先从播放器的 DASH `media-audio` 流拿；拿不到就下视频再 `ffmpeg -vn -acodec copy` 抽 |
| `--out DIR` | 输出目录，默认 `%DY_OUT%` |
| `--login` | 开持久 profile 的抖音首页等扫码（默认等 180s，`--timeout` 可调） |
| `--timeout N` | 等详情接口的秒数，默认 45 |

**实测性能**（834 秒影视解说视频）：浏览器启动 + 抓详情 + 下载 720p（90MB）共 13.5 秒；
纯音频 20MB。**同名文件已存在会直接跳过**，可反复调用。

**坑位**：
- 必须**有头**（headless 会被判成爬虫，页面全黑、拿不到接口）；窗口用 `--window-position=-32000,-32000` 移出屏幕，用户看不到。
- 必须带 `--disable-blink-features=AutomationControlled` 并覆写 `navigator.webdriver`，否则一样被拦。
- 文件名带清晰度标记（`-720p-`），不同清晰度不会互相误判。
- 视频已删除/私密时详情接口返回空 `aweme_detail`，脚本报明确错误，不是"视频坏了"。
- 图文作品（`images` 非空）走另一条分支，下全部图片存为 `dy-<id>-01.jpg`…
- 抖音 CDN 直链有时效（约几十分钟），脚本拿到就下；**缓存下来的 detail JSON 隔天再用会失效**，重新抓。

## 四、画面：抽帧 + 原生视觉

**第一步：探底（必做，1 秒）**

```powershell
& $py $vr probe <视频>
```

拿到 `duration_s` / 分辨率 / 有无音轨 / `partial`（文件是否只下了一半）。

**第二步：看全局（默认 smart，帧数自适应）**

```powershell
# 智能去重：先按 1fps 扫全片，按画面相似度去重，只保留"不同的画面"
& $py $vr sheet <视频> --mode smart --cols 4 --width 480
```

**这是推荐做法**，`sheet.path` 是带时间戳的宫格图，`read_image` 一次读完。

均匀抽 N 帧会漏掉两次采样之间的内容：实测 212 秒 MV 内有 39 个不同画面，
均匀 16 帧只命中 24 个（召回 61.5%），加到 40 帧也只到 74%。smart 模式按内容
密度自适应——慢课件 1544 秒只需 5 帧，快切 MV 212 秒自动给 39 帧，覆盖率接近 100%。

参数：`--scan-fps`（默认 1.0，扫描密度）、`--dup-th`（默认 12，越大抽得越粗）、
`--max-frames`（默认 40，上限）。极长且变化密集的视频调 `--max-frames 60` 或分两段做。

只在需要固定帧数时用均匀抽帧：

```powershell
& $py $vr sheet <视频> --n 12 --cols 4 --width 480
```

按时长估帧数（均匀模式）：

| 时长 | 帧数 | cols | width |
|---|---|---|---|
| ≤ 30 秒 | 6～9 | 3 | 512 |
| 30 秒～3 分 | 9～12 | 3 | 480 |
| 3～10 分 | 12～16 | 4 | 480 |
| 10～30 分 | 16（先看结构） | 4 | 480 |
| > 30 分 | 先 16 帧分段，再对需要的段落单独抽 | 4 | 480 |

**第三步：按需细化**

```powershell
# 定点取帧（精确到 0.1 秒），读字幕、核对界面、看某个瞬间
& $py $vr frames <视频> --at 12.5,30,47.2 --width 1280

# 剪辑多、PPT 翻页、界面切换 → 按场景切换抽
& $py $vr scenes <视频> --th 0.3

# 抽帧不稳或文件疑似损坏 → 单次顺序解码（最稳最慢）
& $py $vr frames <视频> --mode sequential --n 16
```

细化时 `--width 1280`，小字和字幕才读得准。

## 五、声音：本地转写

```powershell
# 整段转写（自动识别语种）
& $py $va transcribe <视频>

# 指定语种更快更准
& $py $va transcribe <视频> --lang zh

# 长视频只转需要的区间（强烈建议，省时间）
& $py $va transcribe <视频> --start 120 --end 420

# 唱歌、音乐为主、BGM 盖人声 → 必须关 VAD，否则整段被判成噪音返回 0 段
& $py $va transcribe <视频> --start 55 --end 115 --no-vad
```

**VAD 是个坑**：默认开着（过滤静音、减少幻觉）。实测 B站 MV「Never Gonna Give You Up」
开 VAD 返回 0 段（音频本身 -16.6dB 完全正常，是歌声被当噪音扔了），加 `--no-vad`
立刻拿到完整歌词。**遇到有声音却 0 段，先关 VAD 再怀疑别的。**

输出 JSON：`segments[]`（每条带 `start`/`end`/`text`）、整段 `text`、`language`、`elapsed_s`。

**性能（本机 CPU，medium int8）**：约 0.7 倍实时——150 秒音频要 108 秒。
30 分钟视频整段转要 20 多分钟，**优先用 `--start/--end` 只转需要的段落**；只要大意可换 `--model small`（约 3 倍速，专有名词会错）。

## 硬规则

1. **先联系表，后单帧**。直接抽 20 张逐张读是浪费上下文。
2. **问"第几分钟"必须回精确时间戳**：`--at` 定点抽帧，别用均匀帧猜。
3. **画面和声音都要问**。用户问"讲了什么"时，有音轨就同时转写，别只交画面描述。
4. **转写结果必须标注是 ASR**。中文同音词会错（实测「一切快乐」被识别成「一夜快乐」），
   涉及人名、数字、专业名词要提示「可能有误，建议核对」。
5. **坏文件不要下"视频坏了"的结论**：脚本报 `partial: true` 和 `effective_duration_s`，
   按实际可读区间分析，并明确告知「文件只下到 X 秒」。
6. 联系表 ≤ 16 帧；超了拆段做多张。
7. 路径含中文和空格时，PowerShell 一律单引号包裹。
8. **音乐/唱歌类视频先加 `--no-vad`**，否则大概率 0 段。

## 输出格式

- 问"讲了什么" → 3～6 句概括 + 时间线（起始秒 → 画面/说话内容）
- 问"某时刻" → 该帧看到的具体内容，能引用画面文字就引用
- 问"有没有 X" → 明确证据（哪一秒、画面上是什么、原话是什么）
- 纯口播视频 → 直接给转写，再按需分段摘要

## 已知边界（如实说明）

- **无音轨视频转写会直接报错**（"no usable audio track"），这是正确行为，不是故障。
- 转写**不区分说话人**（多人对话时无法标注"谁说的"）。
- 中文同音字/专有名词有误识别率；数字、人名、术语建议核对。
- 抽帧有间隔，**极短瞬间（<0.3 秒）可能漏掉**；怀疑有闪现时用 `--at` 密集扫。
- 不处理 DRM / 加密视频。
- 背景音乐很大、多人抢话、强口音时转写质量下降。

## 缓存清理

- 帧：`%VREAD_CACHE%\` 可整目录删
- 模型：`%VASR_MODEL_DIR%\` 别删（重下 1.4GB）
