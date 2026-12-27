# -*- coding: utf-8 -*-
"""测试下载 - 核心逻辑：链接下载 / 抖音解析 / 视频去水印"""

import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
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


def _no_window():
    """Windows 上不弹出黑色命令行窗口。"""
    if os.name == "nt":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def probe_video(path):
    """读取视频的宽、高、时长（秒）。读不到时返回 None。"""
    try:
        p = subprocess.run(
            [get_ffmpeg(), "-hide_banner", "-i", path],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            **_no_window()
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


def _download_direct(url, out_path, progress_cb=None, log_cb=None,
                     referer="https://www.douyin.com/"):
    """直接按地址把文件下下来（抖音 / 快手无水印视频用）。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": MOBILE_UA,
        "Referer": referer,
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


def download_douyin(url, outdir, audio_only=False, progress_cb=None, log_cb=None,
                    image_outdir=None):
    """抖音专用下载：直接取无水印原片，不再叠平台水印。"""
    info = resolve_douyin(url, log_cb)
    title = info["title"]
    base = _safe_name(title)
    os.makedirs(outdir, exist_ok=True)

    if not info["video_urls"]:
        if info["images"]:
            if log_cb:
                log_cb("这是图文作品，逐张保存图片…")
            img_dir = image_outdir or outdir
            os.makedirs(img_dir, exist_ok=True)
            first = None
            for i, u in enumerate(info["images"], 1):
                p = os.path.join(img_dir, "%s_%02d.jpg" % (base, i))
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


# ---------------- 快手 ----------------

KUAISHOU_HOSTS = ("kuaishou.com", "gifshow.com", "chenzhongtech.com", "kuaishou.cn")

KUAISHOU_ID_RES = (
    re.compile(r"kuaishou\.com/short-video/([A-Za-z0-9_-]{6,})"),
    re.compile(r"/(?:fw/)?photo/([A-Za-z0-9_-]{6,})"),
    re.compile(r"[?&](?:photoId|shareObjectId|vid)=([A-Za-z0-9_-]{6,})"),
)
KUAISHOU_SHORT_RES = (
    re.compile(r"v\.kuaishou\.com/([A-Za-z0-9_-]{4,})"),
    re.compile(r"kuaishou\.com/f/([A-Za-z0-9_-]{4,})"),
)

KUAISHOU_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
               "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _is_kuaishou(url):
    u = (url or "").lower()
    return any(h in u for h in KUAISHOU_HOSTS)


def _kuaishou_follow_redirect(url):
    """v.kuaishou.com/xxxx 这类分享短链，跟一次跳转拿到真实作品页地址。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": MOBILE_UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            final = r.geturl()
            r.read(512)
        if final and final != url:
            return final
    except Exception:
        pass
    return None


def _kuaishou_is_short(url):
    """v.kuaishou.com/xxx、kuaishou.com/f/xxx 这类分享短链。"""
    return any(rx.search(url or "") for rx in KUAISHOU_SHORT_RES)


def kuaishou_photo_id(url):
    """如果是快手链接，返回作品编号；不是快手链接或只是首页链接返回 None。"""
    if not _is_kuaishou(url):
        return None
    for rx in KUAISHOU_ID_RES:
        m = rx.search(url)
        if m:
            return m.group(1)
    # 分享短链（v.kuaishou.com/xxx、kuaishou.com/f/xxx）跟跳转后再认一次
    for rx in KUAISHOU_SHORT_RES:
        if rx.search(url):
            final = _kuaishou_follow_redirect(url)
            if final:
                for rx2 in KUAISHOU_ID_RES:
                    m = rx2.search(final)
                    if m:
                        return m.group(1)
            return None
    return None


def _kuaishou_page(url, log_cb=None):
    """取快手作品页 HTML。先访问一次首页拿到 did 等 Cookie，页面才会带作品数据。"""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    headers = {
        "User-Agent": KUAISHOU_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    try:
        req = urllib.request.Request("https://www.kuaishou.com/", headers=headers)
        with opener.open(req, timeout=15) as r:
            r.read(1024)
    except Exception:
        pass
    headers["Referer"] = "https://www.kuaishou.com/"
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=20) as r:
        return r.read(), r.geturl()


def _apollo_json(html):
    """把页面里的 window.__APOLLO_STATE__= {...} 抠出来解析。"""
    key = "__APOLLO_STATE__"
    i = html.find(key)
    if i < 0:
        return None
    j = html.find("{", i)
    if j < 0:
        return None
    depth = 0
    instr = False
    esc = False
    for k in range(j, len(html)):
        ch = html[k]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[j:k + 1])
                except Exception:
                    return None
    return None


def _collect_kuaishou_urls(node, urls, info):
    """在快手返回的数据里翻出视频地址和标题。"""
    if isinstance(node, dict):
        for key, val in node.items():
            kl = key.lower()
            if kl in ("photourl", "srcnomark", "playurl", "videourl") and isinstance(val, str):
                if val.startswith("http") and val not in urls:
                    urls.append(val)
            elif kl == "url" and isinstance(val, str):
                if val.startswith("http") and (".mp4" in val or "kwaicdn" in val or "kwimgs" in val):
                    if val not in urls:
                        urls.append(val)
            elif kl in ("mainmvurls", "mvurls", "playurls") and isinstance(val, list):
                for item in val:
                    if isinstance(item, dict) and isinstance(item.get("url"), str):
                        if item["url"] not in urls:
                            urls.append(item["url"])
                    elif isinstance(item, str) and item not in urls:
                        urls.append(item)
            elif kl == "caption" and isinstance(val, str) and val.strip() and not info.get("title"):
                info["title"] = val.strip()
            _collect_kuaishou_urls(val, urls, info)
    elif isinstance(node, list):
        for item in node:
            _collect_kuaishou_urls(item, urls, info)


def resolve_kuaishou(url, log_cb=None):
    """解析快手作品，拿到标题和视频地址（没有水印的原片）。"""
    photo_id = kuaishou_photo_id(url)
    if not photo_id:
        raise RuntimeError(
            "没认出这是哪个快手视频。这是快手首页/推荐页的地址，里面没有具体视频。\n"
            "请在快手打开要下载的那条视频 → 点右下角“分享” → “复制链接”，把复制出来的整段文字粘过来；"
            "或者在电脑浏览器打开那条视频，复制地址栏里带 /short-video/ 的网址。"
        )
    if log_cb:
        log_cb("识别到快手作品 %s，正在解析…" % photo_id)

    page = "https://www.kuaishou.com/short-video/%s" % photo_id
    try:
        raw, final_url = _kuaishou_page(page, log_cb)
    except Exception as exc:
        raise RuntimeError("连不上快手页面：%s" % exc)
    html = raw.decode("utf-8", "ignore")

    urls = []
    info = {"title": ""}
    data = _apollo_json(html)
    if data:
        _collect_kuaishou_urls(data, urls, info)
    # 页面里直接出现的视频地址（不同版本页面结构不一样，多兜几层）
    for pat in (r'"photoUrl"\s*:\s*"(https?:[^"]+)"',
                r'"srcNoMark"\s*:\s*"(https?:[^"]+)"',
                r'"url"\s*:\s*"(https?://[^"]+\.mp4[^"]*)"',
                r'<video[^>]+src="(https?://[^"]+)"',
                r'<source[^>]+src="(https?://[^"]+)"'):
        for m in re.finditer(pat, html):
            u = m.group(1).replace("\\u002F", "/").replace("\\/", "/")
            if u not in urls:
                urls.append(u)
    if not info["title"]:
        m = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', html)
        if m:
            info["title"] = m.group(1).strip()

    if not urls:
        raise RuntimeError(
            "快手这次没有返回视频地址（可能作品已删除/仅自己可见，或者快手要求验证）。\n"
            "可以稍后再试，或者换一条快手链接试试。"
        )
    if log_cb:
        log_cb("找到 %d 个视频地址，开始下载…" % len(urls))
    return {"id": photo_id, "title": info.get("title") or photo_id, "urls": urls}


def download_kuaishou(url, outdir, audio_only=False, progress_cb=None, log_cb=None):
    """快手专用下载：直接拿原片。"""
    info = resolve_kuaishou(url, log_cb)
    base = _safe_name(info["title"])
    os.makedirs(outdir, exist_ok=True)
    out_path = os.path.join(outdir, base + ".mp4")
    last_err = None
    for u in info["urls"][:4]:
        try:
            if log_cb:
                log_cb("开始下载快手原片…")
            _download_direct(u, out_path, progress_cb=progress_cb, log_cb=log_cb,
                             referer="https://www.kuaishou.com/")
            if os.path.getsize(out_path) < 10 * 1024:
                raise RuntimeError("文件太小，可能没下到东西")
            if audio_only:
                out_path = _to_mp3(out_path, log_cb)
            return out_path, info["title"]
        except Exception as exc:
            last_err = exc
            try:
                if os.path.exists(out_path):
                    os.remove(out_path)
            except Exception:
                pass
            if log_cb:
                log_cb("这个地址没成功，换一个试试…")
    raise RuntimeError("快手视频下载失败：%s" % last_err)


# ---------------- 通用下载（yt-dlp） ----------------

VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".flv", ".avi", ".ts", ".m4v")


def download_media(url, outdir, audio_only=False, progress_cb=None, log_cb=None,
                   auto_watermark=False):
    """下载视频（最高画质）或仅提取音频（MP3）。返回 (输出文件路径, 标题)。

    勾了自动去水印时，先下到临时文件夹里处理完，再把成品放进保存目录，
    这样保存目录里不会同时出现“原片”和“处理中”两个文件。
    """
    os.makedirs(outdir, exist_ok=True)
    need_wm = bool(auto_watermark) and not audio_only

    workdir = outdir
    tmpdir = None
    if need_wm:
        tmpdir = tempfile.mkdtemp(prefix="testdownload_")
        workdir = tmpdir

    try:
        if douyin_aweme_id(url):
            path, title = download_douyin(
                url, workdir, audio_only=audio_only,
                progress_cb=progress_cb, log_cb=log_cb, image_outdir=outdir,
            )
        elif _is_kuaishou(url):
            ks_id = kuaishou_photo_id(url)
            if not ks_id and not _kuaishou_is_short(url):
                # 只是首页 / 推荐页 / 搜索页这类没有具体作品的链接，直接说清楚怎么复制
                raise RuntimeError(
                    "这是快手首页/推荐页的链接，里面没有具体视频，下载不了。\n"
                    "请在快手打开要下载的那条视频 → 点右下角“分享” → “复制链接”，把复制出来的整段文字粘过来；"
                    "或者在电脑浏览器打开那条视频，复制地址栏里带 /short-video/ 的网址。"
                )
            try:
                path, title = download_kuaishou(
                    url, workdir, audio_only=audio_only,
                    progress_cb=progress_cb, log_cb=log_cb,
                )
            except Exception as exc:
                if log_cb:
                    log_cb("快手专用通道没成功，换通用方式再试一次…")
                try:
                    path, title = _download_ytdlp(url, workdir, audio_only, progress_cb, log_cb)
                except Exception:
                    raise RuntimeError(
                        "这条快手视频没下成功：%s\n"
                        "可以试试在快手 App 里重新“分享 → 复制链接”再粘一次；"
                        "如果还是不行，把这条链接发给我看看。" % exc
                    )
        elif _is_youtube(url):
            path, title = _download_youtube(
                url, workdir, audio_only=audio_only,
                progress_cb=progress_cb, log_cb=log_cb,
            )
        else:
            path, title = _download_ytdlp(url, workdir, audio_only, progress_cb, log_cb)

        if (need_wm and path and os.path.exists(path)
                and path.lower().endswith(VIDEO_EXTS)):
            try:
                path = auto_remove_watermark(path, progress_cb=progress_cb, log_cb=log_cb)
            except Exception as exc:
                if log_cb:
                    log_cb("自动去水印没成功，保留原视频：%s" % exc)
            # 处理完再把成品挪到保存目录
            final = os.path.join(outdir, os.path.basename(path))
            try:
                if os.path.exists(final):
                    os.remove(final)
                shutil.move(path, final)
                path = final
            except Exception:
                pass
        return path, title
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------- 油管（YouTube） ----------------

YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def _is_youtube(url):
    host = (urllib.parse.urlsplit(url).netloc or "").lower()
    return any(host == h or host.endswith("." + h) for h in YOUTUBE_HOSTS)


def _find_js_runtime():
    """找随程序一起带的 JS 小引擎（qjs），油管算签名要用。找不到返回 None。"""
    names = ("qjs.exe", "qjs") if os.name == "nt" else ("qjs",)
    dirs = []
    if getattr(sys, "_MEIPASS", None):
        dirs.append(sys._MEIPASS)
    try:
        dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    except Exception:
        pass
    dirs.append(os.path.dirname(os.path.abspath(__file__)))
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return shutil.which("qjs")


QJS_URL = ("https://github.com/quickjs-ng/quickjs/releases/download/v0.12.1/"
           "qjs-windows-x86_64.exe")
QJS_MIN_SIZE = 500000
_JS_RUNTIME_PATH = None
_JS_RUNTIME_CHECKED = False


def _js_runtime_cache_file():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "TestDownload", "qjs.exe")


def _get_js_runtime(log_cb=None, allow_download=False):
    """拿到可用的 JS 小引擎路径：先找自带的，找不到（Windows 上）就下一次存起来。"""
    global _JS_RUNTIME_PATH, _JS_RUNTIME_CHECKED
    if not _JS_RUNTIME_CHECKED:
        _JS_RUNTIME_PATH = _find_js_runtime()
        _JS_RUNTIME_CHECKED = True
    if _JS_RUNTIME_PATH:
        return _JS_RUNTIME_PATH
    if not allow_download or os.name != "nt":
        return None

    dst = _js_runtime_cache_file()
    try:
        if os.path.isfile(dst) and os.path.getsize(dst) > QJS_MIN_SIZE:
            _JS_RUNTIME_PATH = dst
            return dst
    except Exception:
        pass
    try:
        if log_cb:
            log_cb("第一次下油管，正在准备一个小引擎（只下一次，约 2MB）…")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        req = urllib.request.Request(QJS_URL, headers={"User-Agent": MOBILE_UA})
        tmp = dst + ".part"
        with urllib.request.urlopen(req, timeout=90) as resp, open(tmp, "wb") as f:
            shutil.copyfileobj(resp, f)
        if os.path.getsize(tmp) > QJS_MIN_SIZE:
            os.replace(tmp, dst)
            _JS_RUNTIME_PATH = dst
            if log_cb:
                log_cb("小引擎准备好了。")
            return dst
        try:
            os.remove(tmp)
        except Exception:
            pass
    except Exception as exc:
        if log_cb:
            log_cb("小引擎没准备好（%s），先按没有它继续试…" % exc)
    return None


def _find_cookies_file():
    """如果程序旁边放了 cookies.txt（浏览器导出的登录信息），就自动用上。"""
    dirs = []
    try:
        dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    except Exception:
        pass
    dirs.append(os.path.dirname(os.path.abspath(__file__)))
    for d in dirs:
        p = os.path.join(d, "cookies.txt")
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    return None


_YOUTUBE_DEAD_WORDS = (
    "video unavailable", "this video is unavailable", "private video",
    "has been removed", "account associated with this video has been terminated",
    "is not available in your country", "blocked it in your country",
)


def _youtube_error_is_hopeless(msg):
    low = (msg or "").lower()
    return any(w in low for w in _YOUTUBE_DEAD_WORDS)


def _download_youtube(url, outdir, audio_only=False, progress_cb=None, log_cb=None):
    """油管专用：先按默认走；被“请登录/不是机器人”拦住时，换客户端、借浏览器登录状态再试。"""
    _get_js_runtime(log_cb=log_cb, allow_download=True)
    attempts = []
    cookies_file = _find_cookies_file()
    if cookies_file:
        attempts.append(("用程序旁边的 cookies.txt", {"cookiefile": cookies_file}))
    attempts.append(("常规方式", {}))
    attempts.append(("换电视/嵌入播放器的方式", {
        "extractor_args": {"youtube": {"player_client": ["tv", "web_embedded", "mweb"]}},
    }))
    for br, label in (("edge", "Edge"), ("chrome", "Chrome"), ("firefox", "Firefox")):
        attempts.append(("借用 %s 浏览器里的登录状态" % label, {"cookiesfrombrowser": (br,)}))

    last_err = None
    for i, (name, extra) in enumerate(attempts):
        if i:
            if log_cb:
                log_cb("油管这条被拦了一下，换成「%s」再试…" % name)
            extra = dict(extra or {})
            extra["retries"] = 1
            extra["extractor_retries"] = 1
        try:
            path, title = _download_ytdlp(url, outdir, audio_only, progress_cb, log_cb,
                                          extra_opts=extra)
            if i:
                if log_cb:
                    log_cb("成了，用的是「%s」。" % name)
            return path, title
        except Exception as exc:
            last_err = exc
            msg = str(exc)
            if _youtube_error_is_hopeless(msg):
                break

    low = str(last_err or "").lower()
    if "sign in" in low or "not a bot" in low or "login" in low or "confirm" in low:
        raise RuntimeError(
            "油管把这次下载当成“机器人”拦下来了，要求先登录验证。\n"
            "可以这样试：\n"
            "1) 在电脑浏览器里打开 youtube.com 登录一次，关掉浏览器后再点“开始下载”；\n"
            "2) 如果还是拦，就在浏览器装个导出 cookies 的小插件，把导出的 cookies.txt 放到程序（exe）同一个文件夹里，再试；\n"
            "3) 也可以先用浏览器把视频下到本地，再用软件的“视频去水印”页处理。"
        )
    if _youtube_error_is_hopeless(str(last_err)):
        raise RuntimeError("这条油管视频看不了：可能已删除、设为私享，或者你所在网络打不开。\n"
                           "可以换个浏览器/网络再试，或者换一条视频。")
    raise RuntimeError(
        "这条油管视频没下成功：%s\n"
        "可以先确认浏览器能不能正常打开这条视频；能打开的话，把报错发我看看。" % last_err
    )


def _download_ytdlp(url, outdir, audio_only=False, progress_cb=None, log_cb=None,
                    extra_opts=None):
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
    # 让引擎找到自带的 JS 小引擎（油管靠它算签名，缺了就容易报“请登录”）
    js_rt = _get_js_runtime()
    if js_rt:
        opts["js_runtimes"] = {"quickjs": {"path": js_rt}}
    # 本地没有现成的求解脚本时，允许临时从 GitHub 取一份（取到会缓存）
    opts["remote_components"] = ["ejs:github"]
    if audio_only:
        opts["format"] = "bestaudio/best"
    else:
        opts["format"] = "bestvideo*+bestaudio/best"
        opts["merge_output_format"] = "mp4"
    if extra_opts:
        opts.update(extra_opts)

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
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="ignore", **_no_window())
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
        p = subprocess.run(cmd, capture_output=True, **_no_window())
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
        log_cb("正在去水印（要整段重新压制，视频越长等得越久）…")
    tmp = os.path.splitext(path)[0] + "_处理中.mp4"
    remove_watermark(path, tmp, x, y, w, h, progress_cb=progress_cb, log_cb=log_cb)
    try:
        os.replace(tmp, path)
    except Exception:
        try:
            shutil.move(tmp, path)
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
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-i", input_path,
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "copy", "-movflags", "+faststart",
        "-progress", "pipe:1",
        output_path,
    ]
    if log_cb:
        log_cb("处理区域：x=%d y=%d 宽=%d 高=%d" % (x, y, w, h))

    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="ignore",
        **_no_window()
    )
    err_chunks = []

    def _drain(stream):
        try:
            err_chunks.append(stream.read())
        except Exception:
            pass

    t = threading.Thread(target=_drain, args=(proc.stderr,), daemon=True)
    t.start()

    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                t_us = int(line.split("=", 1)[1]) / 1_000_000.0
                if progress_cb and duration > 0:
                    progress_cb(min(t_us / duration, 1.0))
            except Exception:
                pass
    proc.wait()
    t.join(timeout=2)
    stderr = "".join(err_chunks)
    if proc.returncode != 0:
        tail = "\n".join((stderr or "").strip().splitlines()[-6:])
        raise RuntimeError("去水印失败：\n" + tail)
    if progress_cb:
        progress_cb(1.0)
    return output_path
