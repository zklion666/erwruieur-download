# -*- coding: utf-8 -*-
"""测试下载 - 核心逻辑：链接下载 / 视频去水印"""

import os
import re
import subprocess

URL_RE = re.compile(r'https?://[^\s<>"\'\u4e00-\u9fff]+')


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


def download_media(url, outdir, audio_only=False, progress_cb=None, log_cb=None):
    """下载视频（最高画质）或仅提取音频（MP3）。返回输出文件路径。"""
    import yt_dlp

    os.makedirs(outdir, exist_ok=True)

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
