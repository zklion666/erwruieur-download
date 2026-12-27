# -*- coding: utf-8 -*-
"""测试下载 - 图形界面（Windows 桌面小工具）"""

import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog

import core

APP_TITLE = "测试下载"
DEFAULT_OUT = os.path.join(os.path.expanduser("~"), "Downloads")
if not os.path.isdir(DEFAULT_OUT):
    DEFAULT_OUT = os.path.expanduser("~")


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("740x600")
        root.minsize(660, 540)
        self.q = queue.Queue()

        try:
            style = ttk.Style()
            if os.name == "nt":
                style.theme_use("vista")
        except Exception:
            pass

        head = ttk.Frame(root, padding=(14, 12, 14, 6))
        head.pack(fill="x")
        ttk.Label(head, text=APP_TITLE, font=("Microsoft YaHei UI", 16, "bold")).pack(side="left")
        ttk.Label(head, text="  视频 / 音乐下载 · 视频去水印", foreground="#666").pack(side="left", pady=(6, 0))

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        self.tab_dl = ttk.Frame(nb, padding=12)
        self.tab_wm = ttk.Frame(nb, padding=12)
        nb.add(self.tab_dl, text="  下载视频 / 音乐  ")
        nb.add(self.tab_wm, text="  视频去水印  ")

        self._build_download_tab()
        self._build_watermark_tab()

        root.after(100, self._poll)

    # ---------------- 下载页 ----------------
    def _build_download_tab(self):
        f = self.tab_dl

        ttk.Label(f, text="视频链接（抖音 / 快手 / 油管 / 其他网站，也可以直接粘贴整段分享文字）").grid(row=0, column=0, sticky="w")
        self.url_var = tk.StringVar()
        e = ttk.Entry(f, textvariable=self.url_var)
        e.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Button(f, text="粘贴", width=8, command=self._paste_url).grid(row=1, column=2, padx=(6, 0), pady=(2, 8))

        ttk.Label(f, text="保存到").grid(row=2, column=0, sticky="w")
        self.out_var = tk.StringVar(value=DEFAULT_OUT)
        ttk.Entry(f, textvariable=self.out_var).grid(row=3, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Button(f, text="选择…", width=8, command=self._choose_out).grid(row=3, column=2, padx=(6, 0), pady=(2, 8))

        kind = ttk.Frame(f)
        kind.grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.kind_var = tk.StringVar(value="video")
        ttk.Radiobutton(kind, text="视频（最高画质）", variable=self.kind_var, value="video").pack(side="left")
        ttk.Radiobutton(kind, text="只要音乐（导出 MP3）", variable=self.kind_var, value="audio").pack(side="left", padx=(16, 0))
        self.autowm_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(kind, text="下载后自动去水印", variable=self.autowm_var).pack(side="left", padx=(16, 0))

        bar = ttk.Frame(f)
        bar.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.btn_dl = ttk.Button(bar, text="开始下载", command=self.start_download)
        self.btn_dl.pack(side="left")
        self.prog_dl = ttk.Progressbar(bar, mode="determinate", maximum=100)
        self.prog_dl.pack(side="left", fill="x", expand=True, padx=(10, 0))

        self.log_dl = self._make_log(f, row=6)

        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)

    def _paste_url(self):
        try:
            self.url_var.set(self.root.clipboard_get())
        except Exception:
            pass

    def _choose_out(self):
        d = filedialog.askdirectory(initialdir=self.out_var.get() or DEFAULT_OUT)
        if d:
            self.out_var.set(d)

    def start_download(self):
        url = core.extract_url(self.url_var.get())
        if not url:
            self._append_log("dl", "没找到链接：请粘贴视频链接，或整段分享文字。")
            return
        outdir = self.out_var.get().strip() or DEFAULT_OUT
        audio_only = self.kind_var.get() == "audio"
        auto_wm = bool(self.autowm_var.get()) and not audio_only
        self.btn_dl.config(state="disabled")
        self.prog_dl["value"] = 0
        self._append_log("dl", "开始下载：" + url)
        threading.Thread(target=self._dl_worker, args=(url, outdir, audio_only, auto_wm), daemon=True).start()

    def _dl_worker(self, url, outdir, audio_only, auto_wm=False):
        try:
            path, title = core.download_media(
                url, outdir, audio_only=audio_only, auto_watermark=auto_wm,
                progress_cb=lambda v: self.q.put(("prog", "dl", v)),
                log_cb=lambda m: self.q.put(("log", "dl", m)),
            )
            if path and os.path.exists(path):
                self.q.put(("log", "dl", "完成！已保存：" + path))
                self.q.put(("done", "dl", path))
            else:
                self.q.put(("log", "dl", "下载流程结束，但没找到输出文件，请查看上面的提示。"))
        except Exception as exc:
            msg = str(exc)
            self.q.put(("log", "dl", "出错了：" + msg))
        finally:
            self.q.put(("idle", "dl", None))

    # ---------------- 去水印页 ----------------
    def _build_watermark_tab(self):
        f = self.tab_wm

        ttk.Label(f, text="要处理的视频文件").grid(row=0, column=0, sticky="w")
        self.file_var = tk.StringVar()
        ttk.Entry(f, textvariable=self.file_var).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Button(f, text="选择…", width=8, command=self._choose_file).grid(row=1, column=2, padx=(6, 0), pady=(2, 8))

        opts = ttk.Frame(f)
        opts.grid(row=2, column=0, columnspan=3, sticky="w", pady=(0, 8))

        ttk.Label(opts, text="水印位置").pack(side="left")
        self.pos_var = tk.StringVar(value="右上角")
        ttk.Combobox(opts, textvariable=self.pos_var, state="readonly", width=8,
                     values=["右上角", "左上角", "右下角", "左下角"]).pack(side="left", padx=(4, 14))

        ttk.Label(opts, text="宽度%").pack(side="left")
        self.wpct_var = tk.StringVar(value="20")
        ttk.Spinbox(opts, from_=1, to=100, textvariable=self.wpct_var, width=5).pack(side="left", padx=(4, 14))

        ttk.Label(opts, text="高度%").pack(side="left")
        self.hpct_var = tk.StringVar(value="10")
        ttk.Spinbox(opts, from_=1, to=100, textvariable=self.hpct_var, width=5).pack(side="left", padx=(4, 14))

        ttk.Label(opts, text="边距(像素)").pack(side="left")
        self.margin_var = tk.StringVar(value="10")
        ttk.Spinbox(opts, from_=0, to=200, textvariable=self.margin_var, width=5).pack(side="left", padx=(4, 0))

        bar = ttk.Frame(f)
        bar.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.btn_wm = ttk.Button(bar, text="开始去水印", command=self.start_watermark)
        self.btn_wm.pack(side="left")
        self.prog_wm = ttk.Progressbar(bar, mode="determinate", maximum=100)
        self.prog_wm.pack(side="left", fill="x", expand=True, padx=(10, 0))

        tip = ttk.Label(
            f, foreground="#666", wraplength=660, justify="left",
            text="说明：适合角落里的固定水印（台标、账号名这类）。用模糊修补的方式盖掉，不是 AI 重绘；"
                 "水印会移动或压在画面中间的，效果有限。输出文件保存在原视频旁边，名字带“_去水印”。",
        )
        tip.grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 6))

        self.log_wm = self._make_log(f, row=5)

        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)

    def _choose_file(self):
        p = filedialog.askopenfilename(
            title="选择视频文件",
            filetypes=[("视频文件", "*.mp4 *.mov *.mkv *.avi *.flv *.wmv *.m4v *.ts"), ("所有文件", "*.*")],
        )
        if p:
            self.file_var.set(p)

    def start_watermark(self):
        path = self.file_var.get().strip().strip('"')
        if not path or not os.path.isfile(path):
            self._append_log("wm", "请先选择一个存在的视频文件。")
            return
        try:
            wpct = float(self.wpct_var.get())
            hpct = float(self.hpct_var.get())
            margin = int(float(self.margin_var.get()))
        except Exception:
            self._append_log("wm", "宽度%、高度%、边距请填数字。")
            return
        if not (1 <= wpct <= 100 and 1 <= hpct <= 100):
            self._append_log("wm", "宽度% 和 高度% 要在 1 到 100 之间。")
            return

        self.btn_wm.config(state="disabled")
        self.prog_wm["value"] = 0
        threading.Thread(target=self._wm_worker, args=(path, self.pos_var.get(), wpct, hpct, margin), daemon=True).start()

    def _wm_worker(self, path, pos, wpct, hpct, margin):
        try:
            info = core.probe_video(path)
            if not info:
                self.q.put(("log", "wm", "读不出这个视频的尺寸，换个文件试试。"))
                return
            W, H = info["width"], info["height"]
            w = max(2, int(W * wpct / 100.0))
            h = max(2, int(H * hpct / 100.0))
            left = pos in ("左上角", "左下角")
            top = pos in ("右上角", "左上角")
            x = margin if left else W - w - margin
            y = margin if top else H - h - margin

            out = os.path.splitext(path)[0] + "_去水印.mp4"
            self.q.put(("log", "wm", "视频尺寸：%d x %d" % (W, H)))
            core.remove_watermark(
                path, out, x, y, w, h,
                progress_cb=lambda v: self.q.put(("prog", "wm", v)),
                log_cb=lambda m: self.q.put(("log", "wm", m)),
            )
            self.q.put(("log", "wm", "完成！已保存：" + out))
            self.q.put(("done", "wm", out))
        except Exception as exc:
            self.q.put(("log", "wm", "出错了：" + str(exc)))
        finally:
            self.q.put(("idle", "wm", None))

    # ---------------- 公共 ----------------
    def _make_log(self, parent, row):
        box = ttk.Frame(parent)
        box.grid(row=row, column=0, columnspan=3, sticky="nsew", pady=(4, 0))
        txt = tk.Text(box, height=9, wrap="word", state="disabled", font=("Consolas", 9))
        sb = ttk.Scrollbar(box, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        parent.rowconfigure(row, weight=1)
        return txt

    def _append_log(self, tab, text):
        txt = self.log_dl if tab == "dl" else self.log_wm
        txt.configure(state="normal")
        txt.insert("end", text + "\n")
        txt.see("end")
        txt.configure(state="disabled")

    def _poll(self):
        try:
            while True:
                kind, tab, val = self.q.get_nowait()
                if kind == "log":
                    self._append_log(tab, val)
                elif kind == "prog":
                    bar = self.prog_dl if tab == "dl" else self.prog_wm
                    bar["value"] = int(val * 100)
                elif kind == "idle":
                    btn = self.btn_dl if tab == "dl" else self.btn_wm
                    btn.config(state="normal")
        except queue.Empty:
            pass
        self.root.after(100, self._poll)


def main():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
