# -*- coding: utf-8 -*-
"""测试下载 - 核心逻辑：链接下载 / 抖音解析 / 视频去水印"""

import json
import os
import re
import subprocess
import urllib.request

URL_RE = re.compile(r'https?://[^\s<>"\'\u4e00-\u9fff]+')

MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
             "Mobile/15E148 Safari/604.1")

DOUYIN_ID_RE = re.compile(r'douyin\.com/(?:video|note|share/video)/(\d{15,25})')
DOUYIN_MODAL_RE = re.compile(r'[?&](?:modal_id|aweme_id|vid)=(\d{15,25})')


def extract_url(text):
    """从一段分享文字里挑出第一个链接。"""
    if not text:
        return None
    m = URL_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip('.,;:!?)]}>，。；：！？）】')


def get_ffmpeg():
    """返回随程序一起打包的 ffmpeg 路径。"""
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe_video(path):
    """读取视频的宽、高、时长（秒）。读不到时返回 None。"""
    try:
        p = subprocess.run(
            [get_ffmpeg(), "-hide_banner", "-i", path],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
        )
        text = p.stderr or ""
        size = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
        dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
        width = int(size.group(1)) if size else 0
        height = int(size.group(2)) if size else 0
        duration = 0.0
        if dur:
            duration = int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))
        if not width or not height:
            return None
        return {"width": width, "height": height, "duration": duration}
    except Exception:
        return None


class _Logger:
    """把 yt-dlp 的日志转给界面。"""

    def __init__(self, log_cb):
        self.log_cb = log_cb

    def debug(self, msg):
        if self.log_cb and msg and not msg.startswith("[debug]"):
            self.log_cb(msg)

    def info(self, msg):
        if self.log_cb and msg:
            self.log_cb(msg)

    def warning(self, msg):
        if self.log_cb and msg:
            self.log_cb(msg)

    def error(self, msg):
        if self.log_cb and msg:
            self.log_cb(msg)


# ---------------- 抖音 ----------------

def _http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": MOBILE_UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), r.geturl()


def douyin_aweme_id(url):
    """如果是抖音链接，返回作品编号；不是抖音链接返回 None。"""
    if not url or "douyin" not in url.lower():
        return None
    m = DOUYIN_MODAL_RE.search(url)
    if m:
        return m.group(1)
    m = DOUYIN_ID_RE.search(url)
    if m:
        return m.group(1)
    # 手机分享出来的短链接（v.douyin.com/xxxx），跟一下跳转
    if "v.douyin.com" in url.lower() or "iesdouyin.com" in url.lower():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": MOBILE_UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                final = r.geturl()
                r.read(512)
            if final and final != url:
                return douyin_aweme_id(final)
        except Exception:
            return None
    return None


def resolve_douyin(url, log_cb=None):
    """解析抖音作品，拿到标题、无水印播放地址（或图文图片列表）。"""
    aweme_id = douyin_aweme_id(url)
    if not aweme_id:
        raise RuntimeError("没认出这是哪个抖音作品，换一条链接试试。")
    if log_cb:
        log_cb("识别到抖音作品 %s，正在解析…" % aweme_id)

    share_url = "https://www.iesdouyin.com/share/video/%s/" % aweme_id
    try:
        html, _ = _http_get(share_url, timeout=20)
    except Exception as exc:
        raise RuntimeError("连不上抖音分享页：%s" % exc)
    text = html.decode("utf-8", "ignore")
    m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", text, re.S)
    if not m:
        raise RuntimeError("抖音没有返回这个作品的信息（可能已删除、设为私密，或网络被拦）。")
    try:
        data = json.loads(m.group(1))
    except Exception:
        raise RuntimeError("抖音返回的数据看不懂，换个链接试试。")

    item = None
    for v in (data.get("loaderData") or {}).values():
        if isinstance(v, dict) and isinstance(v.get("videoInfoRes"), dict):
            lst = v["videoInfoRes"].get("item_list") or []
            if lst:
                item = lst[0]
                break
    if not item:
        raise RuntimeError("没找到这个抖音作品（可能已删除或需要登录）。")

    title = (item.get("desc") or "").strip() or aweme_id
    video = item.get("video") or {}
    play_addr = video.get("play_addr") or {}
    uri = play_addr.get("uri") or ""

    video_urls = []
    if uri:
        video_urls.append("https://aweme.snssdk.com/aweme/v1/play/?video_id=%s&ratio=1080p&line=0" % uri)
        video_urls.append("https://aweme.snssdk.com/aweme/v1/play/?video_id=%s&ratio=720p&line=0" % uri)
    for u in (play_addr.get("url_list") or []):
        if "playwm" in u:
            video_urls.append(u.replace("playwm", "play"))
    seen = set()
    video_urls = [u for u in video_urls if not (u in seen or seen.add(u))]

    images = []
    for img in (item.get("images") or []):
        urls = img.get("url_list") or []
        if urls:
            images.append(urls[-1])

    return {"id": aweme_id, "title": title, "uri": uri,
            "video_urls": video_urls, "images": images}


def _safe_name(name, limit=80):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name or "").strip()
    name = re.sub(r"\s+", " ", name)
    if len(name) > limit:
        name = name[:limit].rstrip()
    return name or "video"


def _download_direct(url, out_path, progress_cb=None, log_cb=None):
    """直接按地址把文件下下来（抖音无水印视频用）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": MOBILE_UA,
        "Referer": "https://www.douyin.com/",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or "json" in ctype:
            raise RuntimeError("这个地址没返回视频文件（可能被平台拦了）")
        try:
            total = int(r.headers.get("Content-Length") or 0)
        except Exception:
            total = 0
        done = 0
        with open(out_path, "wb") as f:
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress_cb and total:
                    progress_cb(min(done / total, 1.0))
        if progress_cb:
            progress_cb(1.0)


def download_douyin(url, outdir, audio_only=False, progress_cb=None, log_cb=None):
    """抖音专用下载：直接取无水印原片，不再叠平台水印。"""
    info = resolve_douyin(url, log_cb)
    title = info["title"]
    base = _safe_name(title)
    os.makedirs(outdir, exist_ok=True)

    if not info["video_urls"]:
        if info["images"]:
            if log_cb:
                log_cb("这是图文作品，逐张保存图片…")
            first = None
            for i, u in enumerate(info["images"], 1):
                p = os.path.join(outdir, "%s_%02d.jpg" % (base, i))
                _download_direct(u, p, log_cb=log_cb)
                if first is None:
                    first = p
                if log_cb:
                    log_cb("已保存：%s" % p)
            return first, title
        raise RuntimeError("这个抖音作品里没找到视频地址。")

    out_path = os.path.join(outdir, base + ".mp4")
    last_err = None
    for u in info["video_urls"]:
        try:
            if log_cb:
                log_cb("开始下载抖音原片（无水印）…")
            _download_direct(u, out_path, progress_cb=progress_cb, log_cb=log_cb)
            if os.path.getsize(out_path) < 10 * 1024:
                raise RuntimeError("文件太小，可能没下到东西")
            if audio_only:
                out_path = _to_mp3(out_path, log_cb)
            return out_path, title
        except Exception as exc:
            last_err = exc
            try:
                if os.path.exists(out_path):
                    os.remove(out_path)
            except Exception:
                pass
            if log_cb:
                log_cb("这个清晰度没成功，换一个试试…")
    raise RuntimeError("抖音视频下载失败：%s" % last_err)


# ---------------- 通用下载（yt-dlp） ----------------

def download_media(url, outdir, audio_only=False, progress_cb=None, log_cb=None,
                   auto_watermark=False):
    """下载视频（最高画质）或仅提取音频（MP3）。返回 (输出文件路径, 标题)。"""
    os.makedirs(outdir, exist_ok=True)

    if douyin_aweme_id(url):
        path, title = download_douyin(
            url, outdir, audio_only=audio_only,
            progress_cb=progress_cb, log_cb=log_cb,
        )
    else:
        path, title = _download_ytdlp(url, outdir, audio_only, progress_cb, log_cb)

    if (auto_watermark and not audio_only and path and os.path.exists(path)
            and path.lower().endswith((".mp4", ".mkv", ".mov", ".webm", ".flv"))):
        try:
            path = auto_remove_watermark(path, progress_cb=progress_cb, log_cb=log_cb)
        except Exception as exc:
            if log_cb:
                log_cb("自动去水印没成功，保留原视频：%s" % exc)
    return path, title


def _download_ytdlp(url, outdir, audio_only=False, progress_cb=None, log_cb=None):
    import yt_dlp

    def hook(d):
        if progress_cb and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total:
                progress_cb(min(done / total, 1.0))
        elif progress_cb and d.get("status") == "finished":
            progress_cb(1.0)

    opts = {
        "outtmpl": os.path.join(outdir, "%(title).80s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "windowsfilenames": True,
        "retries": 3,
        "socket_timeout": 30,
        "ffmpeg_location": get_ffmpeg(),
        "progress_hooks": [hook],
        "logger": _Logger(log_cb),
    }
    if audio_only:
        opts["format"] = "bestaudio/best"
    else:
        opts["format"] = "bestvideo*+bestaudio/best"
        opts["merge_output_format"] = "mp4"

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    path = None
    try:
        reqs = info.get("requested_downloads") or []
        if reqs:
            path = reqs[0].get("filepath")
    except Exception:
        path = None
    if not path:
        try:
            path = ydl.prepare_filename(info)
        except Exception:
            path = None

    if audio_only and path and os.path.exists(path):
        path = _to_mp3(path, log_cb)
    return path, (info.get("title") or "")


def _to_mp3(src_path, log_cb=None):
    """用自带 ffmpeg 把音频转成 MP3（不依赖 ffprobe）。"""
    if src_path.lower().endswith(".mp3"):
        return src_path
    out_path = os.path.splitext(src_path)[0] + ".mp3"
    if log_cb:
        log_cb("正在转换 MP3…")
    cmd = [
        get_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", src_path, "-vn", "-c:a", "libmp3lame", "-b:a", "192k", out_path,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore")
    if p.returncode != 0 or not os.path.exists(out_path):
        err = (p.stderr or "").strip()
        if "does not contain any stream" in err:
            raise RuntimeError("这个视频没有声音，无法导出 MP3。")
        raise RuntimeError("转 MP3 失败：" + err[-300:])
    try:
        os.remove(src_path)
    except Exception:
        pass
    return out_path


# ---------------- 自动识别角落水印 ----------------

def _grab_gray_frames(path, times, width=160):
    """从视频里抽几帧，缩成小灰度图，用来看画面有没有“一直不变”的角落。"""
    info = probe_video(path)
    if not info:
        return [], 0, 0
    W, H = info["width"], info["height"]
    sw = width
    sh = max(2, int(round(width * H / float(W) / 2.0)) * 2)
    ff = get_ffmpeg()
    frames = []
    for t in times:
        cmd = [
            ff, "-hide_banner", "-loglevel", "error",
            "-ss", "%.2f" % t, "-i", path, "-frames:v", "1",
            "-vf", "scale=%d:%d" % (sw, sh),
            "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ]
        p = subprocess.run(cmd, capture_output=True)
        if p.returncode == 0 and len(p.stdout) == sw * sh:
            frames.append(p.stdout)
    return frames, sw, sh


def detect_watermark_box(path, log_cb=None):
    """看四个角落有没有“一直停在那儿”的固定水印。有就返回 (x, y, w, h)，没有返回 None。"""
    info = probe_video(path)
    if not info or info["duration"] < 3:
        return None
    W, H = info["width"], info["height"]
    dur = info["duration"]
    times = [dur * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)]
    frames, sw, sh = _grab_gray_frames(path, times)
    n = len(frames)
    if n < 3:
        return None

    # 每一帧算出边缘图：画面里“轮廓/文字”的像素
    edges = []
    for fr in frames:
        e = bytearray(sw * sh)
        for y in range(sh - 1):
            row = y * sw
            for x in range(sw - 1):
                i = row + x
                if abs(fr[i + 1] - fr[i]) + abs(fr[i + sw] - fr[i]) > 25:
                    e[i] = 1
        edges.append(e)

    def edge_persistence(x0, y0, rw, rh):
        """区域内有多少像素，在大部分帧里都有边缘（水印/固定文字的特征）。"""
        total = 0
        pers = 0
        for yy in range(y0, y0 + rh):
            row = yy * sw
            for xx in range(x0, x0 + rw):
                i = row + xx
                c = 0
                for e in edges:
                    if e[i]:
                        c += 1
                total += 1
                if c >= n * 0.8:
                    pers += 1
        if not total:
            return 0.0
        return pers / float(total)

    def mean_brightness(x0, y0, rw, rh):
        s = 0
        c = 0
        for yy in range(y0, y0 + rh):
            row = yy * sw
            for xx in range(x0, x0 + rw):
                for fr in frames:
                    s += fr[row + xx]
                c += n
        return s / float(c) if c else 0.0

    whole = edge_persistence(0, 0, sw, sh)
    bw = max(8, int(sw * 0.20))
    bh = max(6, int(sh * 0.10))
    corners = {
        "右上角": (sw - bw, 0),
        "左上角": (0, 0),
        "右下角": (sw - bw, sh - bh),
        "左下角": (0, sh - bh),
    }
    best = None
    best_ep = 0.0
    for name, (x0, y0) in corners.items():
        ep = edge_persistence(x0, y0, bw, bh)
        if ep >= 0.06 and (ep - whole) >= 0.05 and mean_brightness(x0, y0, bw, bh) >= 15:
            if ep > best_ep:
                best_ep = ep
                best = name
    if not best:
        return None
    if log_cb:
        log_cb("在%s发现固定的水印痕迹，自动处理这个角落" % best)

    w = max(2, int(W * 0.20))
    h = max(2, int(H * 0.10))
    margin = 10
    left = best in ("左上角", "左下角")
    top = best in ("右上角", "左上角")
    x = margin if left else W - w - margin
    y = margin if top else H - h - margin
    return max(1, x), max(1, y), w, h


def auto_remove_watermark(path, progress_cb=None, log_cb=None):
    """下载完成后自动判断并抹掉角落固定水印，原地替换文件。"""
    box = detect_watermark_box(path, log_cb=log_cb)
    if not box:
        if log_cb:
            log_cb("没发现明显的角落固定水印，视频保持原样。")
        return path
    x, y, w, h = box
    if log_cb:
        log_cb("正在自动去水印…")
    tmp = os.path.splitext(path)[0] + "_处理中.mp4"
    remove_watermark(path, tmp, x, y, w, h, progress_cb=progress_cb, log_cb=log_cb)
    try:
        os.replace(tmp, path)
    except Exception:
        return tmp
    return path


# ---------------- 手动去水印 ----------------

def remove_watermark(input_path, output_path, x, y, w, h, progress_cb=None, log_cb=None):
    """用 ffmpeg 的 delogo 滤镜抹掉固定位置的水印。返回输出文件路径。"""
    info = probe_video(input_path)
    width = info["width"] if info else 0
    height = info["height"] if info else 0
    duration = info["duration"] if info else 0.0

    if width and height:
        x = max(1, min(int(x), width - 4))
        y = max(1, min(int(y), height - 4))
        w = max(2, min(int(w), width - x - 1))
        h = max(2, min(int(h), height - y - 1))
    else:
        x, y, w, h = max(1, int(x)), max(1, int(y)), max(2, int(w)), max(2, int(h))

    ffmpeg = get_ffmpeg()
    vf = "delogo=x=%d:y=%d:w=%d:h=%d" % (x, y, w, h)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-i", input_path,
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "copy", "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats",
        output_path,
    ]
    if log_cb:
        log_cb("处理区域：x=%d y=%d 宽=%d 高=%d" % (x, y, w, h))

    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="ignore",
    )
    err_lines = []
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                t = int(line.split("=", 1)[1]) / 1_000_000.0
                if progress_cb and duration > 0:
                    progress_cb(min(t / duration, 1.0))
            except Exception:
                pass
    stderr = proc.stderr.read()
    proc.wait()
    if proc.returncode != 0:
        tail = "\n".join((stderr or "").strip().splitlines()[-6:])
        raise RuntimeError("去水印失败：\n" + tail)
    if progress_cb:
        progress_cb(1.0)
    return output_path
