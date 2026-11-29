"""Tkinter 图形界面：导入乐谱 / 音频、在拍点上打时间轴、校验、导出视频。

界面分三块：
    左边  —— 文件与时间轴锚点列表
    中间  —— 可滚动的长条五线谱（点击选拍点、显示锚点）
    下方  —— 当前拍点 + 时间输入 + 校验信息
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import musicxml, pipeline
from .audio import probe_duration
from .motion import build_motion
from .project import Project
from .render_video import RenderCancelled, VideoConfig, save_preview_png
from .timeutil import format_time, parse_time
from .timeline import Timeline

APP_TITLE = "scorevid — 乐谱同步滚动视频生成器"
EDITOR_PX_PER_SPACE = 26.0


def _fmt_px(px: float) -> str:
    return f"{px:.0f}"


class App:
    def __init__(self, root: tk.Tk, initial: str | None = None):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1360x860")
        self.root.minsize(1080, 700)

        self.project = Project()
        self.score = None
        self.layout = None
        self.strip = None
        self.timeline: Timeline | None = None
        self.motion = None
        self.px_per_space = EDITOR_PX_PER_SPACE
        self.view_x = 0.0
        self.selected_beat = None
        self._photo = None
        self._busy = False
        self._beat_x_px: list[float] = []
        self._dirty = False
        self._strip_px: float | None = None
        self.project_path: str | None = None
        self._selecting = False
        self._redrawing = False

        self._build_menu()
        self._build_ui()
        self._bind_keys()
        self._refresh_all()

        if initial:
            self.root.after(80, lambda: self.open_any(initial))

    # ------------------------------------------------------------------ #
    # 界面搭建
    # ------------------------------------------------------------------ #
    def _build_menu(self) -> None:
        m = tk.Menu(self.root)
        file_m = tk.Menu(m, tearoff=False)
        file_m.add_command(label="新建工程", command=self.new_project)
        file_m.add_command(label="打开工程…", accelerator="Ctrl+O", command=self.open_project)
        file_m.add_command(label="保存工程", accelerator="Ctrl+S", command=self.save_project)
        file_m.add_command(label="另存为…", command=lambda: self.save_project(True))
        file_m.add_separator()
        file_m.add_command(label="导入 MusicXML…", command=self.import_score)
        file_m.add_command(label="导入音频…", command=self.import_audio)
        file_m.add_separator()
        file_m.add_command(label="打开示例工程", command=self.open_demo)
        file_m.add_separator()
        file_m.add_command(label="退出", command=self.root.destroy)
        m.add_cascade(label="文件", menu=file_m)

        tl_m = tk.Menu(m, tearoff=False)
        tl_m.add_command(label="生成起止锚点（粗略）", command=self.make_bounds)
        tl_m.add_command(label="清空所有锚点", command=self.clear_anchors)
        tl_m.add_separator()
        tl_m.add_command(label="检查", accelerator="F5", command=self.check)
        m.add_cascade(label="时间轴", menu=tl_m)

        out_m = tk.Menu(m, tearoff=False)
        out_m.add_command(label="预览当前帧", accelerator="Ctrl+P", command=self.preview_frame)
        out_m.add_command(label="导出视频…", accelerator="Ctrl+E", command=self.export_dialog)
        m.add_cascade(label="生成", menu=out_m)

        help_m = tk.Menu(m, tearoff=False)
        help_m.add_command(label="使用说明", command=self.show_help)
        m.add_cascade(label="帮助", menu=help_m)
        self.root.config(menu=m)

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Hint.TLabel", foreground="#666")
        style.configure("Error.TLabel", foreground="#b00020")
        style.configure("Ok.TLabel", foreground="#1b7f3b")

        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill="both", expand=True)

        paned = ttk.Panedwindow(outer, orient="horizontal")
        paned.pack(fill="both", expand=True)

        # ---------------- 左侧 -----------------
        left = ttk.Frame(paned, width=340)
        paned.add(left, weight=0)

        box = ttk.LabelFrame(left, text="乐谱", padding=6)
        box.pack(fill="x", pady=(0, 6))
        self.score_label = ttk.Label(box, text="（还没有导入 MusicXML）", wraplength=300)
        self.score_label.pack(anchor="w")
        self.score_info = ttk.Label(box, text="", style="Hint.TLabel")
        self.score_info.pack(anchor="w", pady=(2, 4))
        ttk.Button(box, text="导入 MusicXML…", command=self.import_score).pack(anchor="w")

        box = ttk.LabelFrame(left, text="音频", padding=6)
        box.pack(fill="x", pady=(0, 6))
        self.audio_label = ttk.Label(box, text="（还没有导入音频）", wraplength=300)
        self.audio_label.pack(anchor="w")
        self.audio_info = ttk.Label(box, text="", style="Hint.TLabel")
        self.audio_info.pack(anchor="w", pady=(2, 4))
        ttk.Button(box, text="导入音频（mp3 / wav）…", command=self.import_audio).pack(anchor="w")

        box = ttk.LabelFrame(left, text="时间轴数字", padding=(6, 4))
        box.pack(fill="both", expand=True)
        cols = ("no", "pos", "time")
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=10)
        self.tree.heading("no", text="#")
        self.tree.heading("pos", text="拍点")
        self.tree.heading("time", text="时间")
        self.tree.column("no", width=36, anchor="center")
        self.tree.column("pos", width=150, anchor="w")
        self.tree.column("time", width=100, anchor="e")
        self.tree.pack(fill="both", expand=True, side="left")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.tag_configure("bad", foreground="#b00020")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        row = ttk.Frame(left)
        row.pack(fill="x", pady=(4, 0))
        ttk.Button(row, text="删除选中", command=self.delete_selected_anchor).pack(side="left")
        ttk.Button(row, text="清空", command=self.clear_anchors).pack(side="left", padx=4)

        box = ttk.LabelFrame(left, text="对齐方式", padding=6)
        box.pack(fill="x", pady=(6, 0))
        self.start_mode = tk.StringVar(value="extrapolate")
        self.end_mode = tk.StringVar(value="extrapolate")
        ttk.Radiobutton(
            box, text="开头按第一段速度外推", value="extrapolate", variable=self.start_mode,
            command=self._on_modes_changed,
        ).pack(anchor="w")
        ttk.Radiobutton(
            box, text="音频开头 = 谱面第一拍", value="audio_start", variable=self.start_mode,
            command=self._on_modes_changed,
        ).pack(anchor="w")
        ttk.Separator(box).pack(fill="x", pady=4)
        ttk.Radiobutton(
            box, text="结尾按最后一段速度外推", value="extrapolate", variable=self.end_mode,
            command=self._on_modes_changed,
        ).pack(anchor="w")
        ttk.Radiobutton(
            box, text="音频结尾 = 谱面最后一拍", value="audio_end", variable=self.end_mode,
            command=self._on_modes_changed,
        ).pack(anchor="w")

        # ---------------- 右侧 -----------------
        right = ttk.Frame(paned)
        paned.add(right, weight=1)

        toolbar = ttk.Frame(right)
        toolbar.pack(fill="x", pady=(0, 4))
        ttk.Button(toolbar, text="−", width=3, command=lambda: self.zoom(1 / 1.25)).pack(side="left")
        ttk.Button(toolbar, text="+", width=3, command=lambda: self.zoom(1.25)).pack(side="left")
        ttk.Button(toolbar, text="首页", command=lambda: self.scroll_to(0)).pack(side="left", padx=4)
        ttk.Button(toolbar, text="定位到选中拍点", command=self.scroll_to_selected).pack(side="left")
        ttk.Label(toolbar, text="  跳转：第").pack(side="left", padx=(10, 0))
        self.goto_m = ttk.Entry(toolbar, width=5)
        self.goto_m.pack(side="left")
        self.goto_m.bind("<Return>", lambda e: self.goto_measure())
        ttk.Label(toolbar, text="小节 第").pack(side="left")
        self.goto_b = ttk.Entry(toolbar, width=3)
        self.goto_b.pack(side="left")
        self.goto_b.bind("<Return>", lambda e: self.goto_measure())
        ttk.Label(toolbar, text="拍").pack(side="left")
        ttk.Button(toolbar, text="定位", command=self.goto_measure).pack(side="left", padx=4)
        self.pos_label = ttk.Label(toolbar, text="", style="Hint.TLabel")
        self.pos_label.pack(side="right")

        canvas_box = ttk.Frame(right)
        canvas_box.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(
            canvas_box, background="#101010", highlightthickness=0, height=360
        )
        self.canvas.pack(fill="both", expand=True, side="top")
        self.hbar = ttk.Scrollbar(canvas_box, orient="horizontal", command=self._on_hscroll)
        self.hbar.pack(fill="x", side="bottom")
        self.canvas.bind("<Configure>", lambda e: self._redraw())
        self.canvas.bind("<Button-1>", self._on_canvas_click)
        self.canvas.bind("<MouseWheel>", self._on_wheel)

        entry_bar = ttk.Frame(right)
        entry_bar.pack(fill="x", pady=6)
        self.beat_label = ttk.Label(entry_bar, text="选中：—", font=("Microsoft YaHei UI", 10, "bold"))
        self.beat_label.pack(side="left")
        ttk.Button(entry_bar, text="◀ 上一拍", command=lambda: self.step_beat(-1)).pack(
            side="left", padx=(12, 2)
        )
        ttk.Button(entry_bar, text="下一拍 ▶", command=lambda: self.step_beat(1)).pack(side="left")
        self.time_var = tk.StringVar()
        self.time_entry = ttk.Entry(entry_bar, textvariable=self.time_var, width=14, justify="right")
        self.time_entry.pack(side="left", padx=(16, 4))
        self.time_entry.bind("<Return>", lambda e: self.commit_time())
        ttk.Label(entry_bar, text="分:秒.毫秒").pack(side="left")
        ttk.Button(entry_bar, text="打轴 (Enter)", command=self.commit_time).pack(
            side="left", padx=6
        )
        ttk.Button(entry_bar, text="删除此拍锚点", command=self.delete_selected_anchor).pack(side="left")

        self.status = tk.Text(right, height=4, wrap="word", relief="flat", background="#f6f6f6")
        self.status.pack(fill="x")
        self.status.tag_configure("error", foreground="#b00020")
        self.status.tag_configure("warning", foreground="#9a6700")
        self.status.tag_configure("ok", foreground="#1b7f3b")
        self.status.tag_configure("info", foreground="#444")
        self.status.configure(state="disabled")

        self.statusbar = ttk.Label(self.root, text="就绪", anchor="w", relief="sunken", padding=(6, 2))
        self.statusbar.pack(fill="x", side="bottom")

    def _bind_keys(self) -> None:
        self.root.bind("<Control-o>", lambda e: self.open_project())
        self.root.bind("<Control-s>", lambda e: self.save_project())
        self.root.bind("<Control-e>", lambda e: self.export_dialog())
        self.root.bind("<Control-p>", lambda e: self.preview_frame())
        self.root.bind("<F5>", lambda e: self.check())
        self.root.bind("<Left>", self._key_prev)
        self.root.bind("<Right>", self._key_next)

    def _key_prev(self, event):
        if isinstance(event.widget, (tk.Entry, ttk.Entry)):
            return
        self.step_beat(-1)

    def _key_next(self, event):
        if isinstance(event.widget, (tk.Entry, ttk.Entry)):
            return
        self.step_beat(1)

    # ------------------------------------------------------------------ #
    # 文件操作
    # ------------------------------------------------------------------ #
    def new_project(self) -> None:
        if not self._confirm_discard():
            return
        self.project = Project()
        self.score = None
        self.layout = None
        self.strip = None
        self.motion = None
        self.selected_beat = None
        self.view_x = 0
        self._refresh_all()

    def open_any(self, path: str) -> None:
        p = Path(path)
        if p.suffix.lower() in (".musicxml", ".xml", ".mxl"):
            self.project.score_path = str(p)
            self.load_score_async()
        else:
            self.load_project(str(p))

    def open_project(self) -> None:
        if not self._confirm_discard():
            return
        path = filedialog.askopenfilename(
            title="打开工程",
            filetypes=[("scorevid 工程", "*.svproj"), ("JSON", "*.json"), ("所有文件", "*.*")],
        )
        if path:
            self.load_project(path)

    def load_project(self, path: str) -> None:
        try:
            project = Project.load(path)
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc))
            return
        self.project = project
        self.project_path = str(Path(path).resolve())
        self.start_mode.set(project.start_mode)
        self.end_mode.set(project.end_mode)
        self.selected_beat = None
        self.view_x = 0
        self.score = None
        self.layout = None
        self.strip = None
        self.motion = None
        if project.audio_path:
            try:
                project.audio_duration = probe_duration(project.audio_path)
            except Exception:
                pass
        if project.score_path:
            self.load_score_async()
        else:
            self._refresh_all()

    def open_demo(self) -> None:
        demo = Path(__file__).resolve().parent.parent / "examples" / "demo.svproj"
        if demo.exists():
            self.load_project(str(demo))
        else:
            messagebox.showinfo(
                "示例",
                "没有找到 examples/demo.svproj。\n可以先运行：python examples/make_demo.py",
            )

    def save_project(self, save_as: bool = False) -> None:
        path = getattr(self, "project_path", None)
        if save_as or not path:
            path = filedialog.asksaveasfilename(
                title="保存工程",
                defaultextension=".svproj",
                filetypes=[("scorevid 工程", "*.svproj")],
            )
            if not path:
                return
        self._sync_project_from_ui()
        try:
            self.project.save(path)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self.project_path = str(Path(path).resolve())
        self._set_status(f"已保存工程：{path}")

    def import_score(self) -> None:
        path = filedialog.askopenfilename(
            title="导入 MusicXML",
            filetypes=[
                ("MusicXML", "*.musicxml *.xml *.mxl"),
                ("所有文件", "*.*"),
            ],
        )
        if not path:
            return
        self.project.score_path = str(Path(path).resolve())
        self.score = None
        self.project.anchors = []
        self.load_score_async()

    def import_audio(self) -> None:
        path = filedialog.askopenfilename(
            title="导入音频",
            filetypes=[("音频", "*.mp3 *.wav *.flac *.m4a *.ogg"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            duration = probe_duration(path)
        except Exception as exc:
            messagebox.showerror("无法读取音频", str(exc))
            return
        self.project.audio_path = str(Path(path).resolve())
        self.project.audio_duration = duration
        self._refresh_all()
        self._set_status(
            f"音频时长 {format_time(duration)}，时间轴数字必须在 0:00.000 到 "
            f"{format_time(duration)} 之间。"
        )

    def load_score_async(self) -> None:
        if not self.project.score_path:
            return
        self._set_status("正在排版乐谱…")
        path = self.project.score_path
        ref = self.project.reference_part

        def work():
            score = musicxml.load(path, ref)
            layout = pipeline.make_layout(score, self.project)
            return score, layout

        self._run_task(work, self._on_score_loaded, self._on_score_failed)

    def _on_score_failed(self, exc: BaseException) -> None:
        self._set_status(f"排版失败：{exc}", "error")
        messagebox.showerror("排版失败", f"{exc}\n\n{traceback.format_exc(limit=3)}")

    def _on_score_loaded(self, payload) -> None:
        score, layout = payload
        self.score = score
        self.layout = layout
        self.strip = None
        self.motion = None
        self.selected_beat = 0
        self.view_x = 0.0
        self.time_var.set("")
        self._refresh_all()
        self.select_beat(0, scroll=True)
        msg = f"排版完成：{len(score.measures)} 小节 / {score.beat_count} 个拍点。"
        if layout.warnings:
            msg += f"（{len(layout.warnings)} 条排版提示）"
        self._set_status(msg, "ok")

    # ------------------------------------------------------------------ #
    # 数据 <-> 界面
    # ------------------------------------------------------------------ #
    def _sync_project_from_ui(self) -> None:
        # 注意：锚点只在"打轴 / 删除 / 清空"等操作里显式写回 project，
        # 这里只同步界面上的开关，避免旧 timeline 把刚载入的工程覆盖掉。
        self.project.start_mode = self.start_mode.get()
        self.project.end_mode = self.end_mode.get()
        if self.score is not None and not self.project.title:
            self.project.title = self.score.title

    def _rebuild_timeline(self) -> None:
        if self.score is None:
            self.timeline = None
            return
        self.timeline = Timeline(
            score=self.score,
            anchors=list(self.project.anchors),
            audio_duration=self.project.audio_duration,
            start_mode=self.start_mode.get(),
            end_mode=self.end_mode.get(),
        )

    def _ensure_strip(self) -> None:
        if self.layout is None:
            self.strip = None
            self._strip_px = None
            return
        want = self.px_per_space
        if self.strip is None or self._strip_px is None or abs(self._strip_px - want) > 0.01:
            self.strip = pipeline.StripRaster(self.layout, want)
            self._strip_px = want
        self._beat_x_px = self.strip.beat_x()

    def _refresh_all(self) -> None:
        self._sync_project_from_ui()
        self._rebuild_timeline()
        self._ensure_strip()
        self._refresh_file_labels()
        self._refresh_tree()
        self._build_motion_if_valid()
        self._redraw()
        self._refresh_status_text()

    def _refresh_file_labels(self) -> None:
        if self.project.score_path:
            self.score_label.configure(text=Path(self.project.score_path).name)
            if self.score is not None:
                ts = self.score.measures[0].time_sig if self.score.measures else "?"
                self.score_info.configure(
                    text=f"{len(self.score.measures)} 小节 · {self.score.beat_count} 拍点 · 起始拍号 {ts}"
                )
            else:
                self.score_info.configure(text="正在排版…")
        else:
            self.score_label.configure(text="（还没有导入 MusicXML）")
            self.score_info.configure(text="")
        if self.project.audio_path:
            self.audio_label.configure(text=Path(self.project.audio_path).name)
            dur = self.project.audio_duration
            self.audio_info.configure(text=f"时长 {format_time(dur)}" if dur else "")
        else:
            self.audio_label.configure(text="（还没有导入音频，可导出无声视频）")
            self.audio_info.configure(text="")

    def _refresh_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        if self.timeline is None:
            return
        anchors = self.timeline.sorted_anchors()
        bad: set[int] = set()
        for issue in self.timeline.validate():
            if issue.is_error and issue.anchor is not None:
                bad.add(issue.anchor)
        for i, a in enumerate(anchors):
            self.tree.insert(
                "",
                "end",
                iid=str(i),
                values=(i + 1, self.score.beat_label(a.beat), format_time(a.time)),
                tags=("bad",) if i in bad else (),
            )

    def _build_motion_if_valid(self) -> None:
        self.motion = None
        if self.score is None or self.strip is None or self.timeline is None:
            return
        if self.timeline.errors():
            return
        try:
            self.motion = build_motion(
                self.score,
                self.strip.beat_x(),
                self.timeline,
                self.project.audio_duration or 1e6,
            )
        except Exception:
            self.motion = None

    # ------------------------------------------------------------------ #
    # 画布
    # ------------------------------------------------------------------ #
    def _visible_width(self) -> int:
        return max(50, self.canvas.winfo_width())

    def _redraw(self) -> None:
        if self._redrawing:
            return
        self._redrawing = True
        try:
            self._redraw_inner()
        finally:
            self._redrawing = False

    def _redraw_inner(self) -> None:
        c = self.canvas
        c.delete("all")
        w = self._visible_width()
        h = max(200, c.winfo_height())
        if self.strip is None:
            c.create_text(
                w // 2, h // 2,
                text="导入 MusicXML 后，这里会显示整条五线谱",
                fill="#888", font=("Microsoft YaHei UI", 12),
            )
            self._update_scrollbar()
            return

        strip_h = self.strip.height
        top = 8
        self.tick_top = top + strip_h + 4
        self.tick_h = 12
        if self.tick_top + 40 > h:
            top = 4

        view = max(0.0, min(self.view_x, max(0.0, self.strip.width - w)))
        self.view_x = view
        img = self.strip.window(view, w)
        from PIL import Image, ImageTk

        tinted = Image.fromarray(img, mode="L").point(lambda v: min(255, int(v * 0.96) + 8))
        self._photo = ImageTk.PhotoImage(tinted.convert("RGB"))
        c.create_image(0, top, anchor="nw", image=self._photo)

        # 中间"当前时间"参考线
        c.create_line(w // 2, top, w // 2, top + strip_h, fill="#2a2a2a", dash=(2, 6))

        if not self._beat_x_px:
            self._update_scrollbar()
            return

        import bisect

        lo = bisect.bisect_left(self._beat_x_px, view)
        hi = bisect.bisect_right(self._beat_x_px, view + w)
        if self.score is not None and self.score.measures:
            b0 = min(lo, len(self._beat_x_px) - 1)
            b1 = min(max(hi - 1, 0), len(self._beat_x_px) - 1)
            m0 = self.score.measures[self.score.beat_location(b0)[0]]
            m1 = self.score.measures[self.score.beat_location(b1)[0]]
            self.pos_label.configure(
                text=f"第 {m0.number}–{m1.number} 小节 · {self.px_per_space:.0f}px/线距"
            )
        tick_top = top + strip_h + 2
        tick_bottom = tick_top + 10

        # 小节线 + 小节号
        measure_offsets = self.score.beat_offsets() if self.score else []
        for mi, beat0 in enumerate(measure_offsets):
            if beat0 >= len(self._beat_x_px):
                break
            x = self._beat_x_px[beat0] - view
            if -40 < x < w + 40:
                c.create_line(x, tick_bottom + 2, x, tick_bottom + 12, fill="#666")
                c.create_text(
                    x + 3, tick_bottom + 12, anchor="nw",
                    text=self.score.measures[mi].number, fill="#999",
                    font=("Consolas", 8),
                )

        for b in range(lo, min(hi + 1, len(self._beat_x_px))):
            x = self._beat_x_px[b] - view
            c.create_line(x, tick_top, x, tick_bottom, fill="#3b6ea5")
            if self.selected_beat == b:
                c.create_line(x, top, x, tick_bottom, fill="#ffcc00", width=2)
                c.create_oval(x - 3, tick_top - 6, x + 3, tick_top, fill="#ffcc00", outline="")

        # 锚点
        if self.timeline is not None:
            for a in self.timeline.anchors:
                if a.beat >= len(self._beat_x_px):
                    continue
                x = self._beat_x_px[a.beat] - view
                if not (-80 < x < w + 80):
                    continue
                c.create_polygon(
                    x, top + 1, x - 5, top + 8, x + 5, top + 8,
                    fill="#ff7043", outline="",
                )
                c.create_text(
                    x + 6, top + 2, anchor="nw", text=format_time(a.time),
                    fill="#ffab91", font=("Consolas", 8),
                )

        self._update_scrollbar()

    def _update_scrollbar(self) -> None:
        total = max(1.0, float(self.strip.width)) if self.strip else 1.0
        view = min(self._visible_width(), total)
        first = self.view_x / total
        last = min(1.0, (self.view_x + view) / total)
        self.hbar.set(first, last)

    def _on_hscroll(self, *args) -> None:
        if self.strip is None:
            return
        w = self._visible_width()
        total = max(1, self.strip.width - w)
        if args[0] == "moveto":
            self.view_x = float(args[1]) * total
        elif args[0] == "scroll":
            n = int(args[1])
            unit = 80 if args[2] == "units" else w * 0.9
            self.view_x += n * unit
        self.view_x = max(0.0, min(self.view_x, total))
        self._redraw()

    def _on_wheel(self, event) -> None:
        if self.strip is None:
            return
        delta = -1 * int(event.delta / 120)
        self.view_x += delta * 90
        w = self._visible_width()
        self.view_x = max(0.0, min(self.view_x, max(0.0, self.strip.width - w)))
        self._redraw()

    def _on_canvas_click(self, event) -> None:
        if not self._beat_x_px:
            return
        x = self.view_x + event.x
        import bisect

        i = bisect.bisect_left(self._beat_x_px, x)
        candidates = [j for j in (i - 1, i, i + 1) if 0 <= j < len(self._beat_x_px)]
        best = min(candidates, key=lambda j: abs(self._beat_x_px[j] - x))
        self.select_beat(best, scroll=False)

    def select_beat(self, beat: int, scroll: bool = True) -> None:
        if self.score is None or not self._beat_x_px:
            return
        self.selected_beat = max(0, min(beat, self.score.beat_count - 1))
        a = self.timeline.anchor_at(self.selected_beat) if self.timeline else None
        self.beat_label.configure(
            text=f"选中：第 {self.score.beat_label(self.selected_beat)}"
        )
        if a is not None:
            self.time_var.set(format_time(a.time))
        else:
            suggested = self._suggest_time(self.selected_beat)
            self.time_var.set(format_time(suggested) if suggested is not None else "")
        if scroll:
            self.scroll_to_selected()
        else:
            self._redraw()
        idx = self._anchor_index(self.selected_beat)
        self._selecting = True
        try:
            if idx is not None:
                want = str(idx)
                if self.tree.selection() != (want,):
                    self.tree.selection_set(want)
                self.tree.see(want)
            else:
                for item in self.tree.selection():
                    self.tree.selection_remove(item)
        finally:
            self._selecting = False

    def _suggest_time(self, beat: int) -> float | None:
        if self.motion is not None and beat in self.motion.beat_times:
            return self.motion.beat_times[beat]
        return None

    def _anchor_index(self, beat: int) -> int | None:
        if self.timeline is None:
            return None
        for i, a in enumerate(self.timeline.sorted_anchors()):
            if a.beat == beat:
                return i
        return None

    def scroll_to(self, x: float, force: bool = False) -> None:
        w = self._visible_width()
        new_x = max(0.0, min(x, max(0.0, (self.strip.width if self.strip else 0) - w)))
        if abs(new_x - self.view_x) < 0.5 and not force:
            return
        self.view_x = new_x
        self._redraw()

    def scroll_to_selected(self) -> None:
        if self.selected_beat is None or not self._beat_x_px:
            return
        x = self._beat_x_px[self.selected_beat]
        self.scroll_to(x - self._visible_width() * 0.5, force=True)

    def zoom(self, factor: float) -> None:
        if self.layout is None:
            return
        center = self.selected_beat
        old = self.px_per_space
        self.px_per_space = max(10.0, min(90.0, old * factor))
        self._ensure_strip()
        if center is not None and self._beat_x_px:
            self.scroll_to(self._beat_x_px[center] - self._visible_width() * 0.5)
        self._redraw()

    def step_beat(self, delta: int) -> None:
        if self.score is None:
            return
        cur = self.selected_beat or 0
        self.select_beat(cur + delta)

    def goto_measure(self) -> None:
        """按"第 N 小节 第 K 拍"定位，适合长曲子快速跳转。"""
        if self.score is None:
            return
        raw_m = self.goto_m.get().strip()
        raw_b = self.goto_b.get().strip()
        if not raw_m:
            return
        mi = None
        for i, m in enumerate(self.score.measures):
            if m.number == raw_m:
                mi = i
                break
        if mi is None:
            try:
                idx = int(raw_m) - 1
            except ValueError:
                idx = -1
            if 0 <= idx < len(self.score.measures):
                mi = idx
        if mi is None:
            messagebox.showinfo("找不到小节", f"没有第 {raw_m} 小节。")
            return
        try:
            bi = int(raw_b) - 1 if raw_b else 0
        except ValueError:
            bi = 0
        bi = max(0, min(bi, self.score.measures[mi].beat_count - 1))
        self.select_beat(self.score.global_beat(mi, bi))
        self.time_entry.focus_set()
        try:
            self.time_entry.selection_range(0, "end")
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # 锚点操作
    # ------------------------------------------------------------------ #
    def commit_time(self) -> None:
        if self.timeline is None or self.selected_beat is None:
            messagebox.showinfo("提示", "请先在五线谱上点一个拍点。")
            return
        raw = self.time_var.get().strip()
        try:
            t = parse_time(raw)
        except ValueError as exc:
            messagebox.showerror("时间格式不对", f"{exc}\n\n例如：6:45.365")
            return
        duration = self.project.audio_duration
        if duration is not None and (t < 0 or t > duration + 1e-9):
            messagebox.showerror(
                "超出范围",
                f"时间轴数字必须在 0:00.000 到 {format_time(duration)} 之间。",
            )
            return
        if t < 0:
            messagebox.showerror("超出范围", "时间不能是负数。")
            return

        self.timeline.add(self.selected_beat, t)
        self.project.anchors = list(self.timeline.anchors)
        self._refresh_tree()
        self._build_motion_if_valid()
        self._refresh_status_text()
        self._redraw()

        errs = self.timeline.errors()
        if errs:
            self._warn_ordering()
        else:
            self._set_status(
                f"已记录：{self.score.beat_label(self.selected_beat)} = {format_time(t)}", "ok"
            )
            self.step_beat(1)

    def _warn_ordering(self) -> None:
        errs = [e for e in self.timeline.errors() if "递增" in e.message]
        if errs:
            messagebox.showwarning(
                "时间轴顺序有问题",
                errs[0].message + "\n\n修正之前无法导出视频（仍可继续编辑）。",
            )
            self._set_status(errs[0].message, "error")
        else:
            self._refresh_status_text()

    def delete_selected_anchor(self) -> None:
        if self.timeline is None or self.selected_beat is None:
            return
        self.timeline.remove_beat(self.selected_beat)
        self.project.anchors = list(self.timeline.anchors)
        self.time_var.set("")
        self._refresh_tree()
        self._build_motion_if_valid()
        self._refresh_status_text()
        self._redraw()

    def _on_tree_select(self, event=None) -> None:
        if self._selecting:
            return
        sel = self.tree.selection()
        if not sel or self.timeline is None:
            return
        idx = int(sel[0])
        anchors = self.timeline.sorted_anchors()
        if 0 <= idx < len(anchors):
            beat = anchors[idx].beat
            if beat == self.selected_beat:
                # 只是选中状态同步，不需要再回调（否则会无限递归）
                return
            self.select_beat(beat)

    def clear_anchors(self) -> None:
        if self.timeline is None:
            return
        if self.timeline.anchors and not messagebox.askyesno("清空", "确定要删除所有时间轴数字吗？"):
            return
        self.project.anchors = []
        self._refresh_all()

    def make_bounds(self) -> None:
        if self.score is None:
            return
        if self.project.audio_duration is None:
            messagebox.showinfo("提示", "先导入音频才知道结尾时间。")
            return
        from .timeline import Anchor

        anchors = [Anchor(beat=0, time=0.0)]
        last = self.score.beat_count - 1
        if last > 0:
            anchors.append(Anchor(beat=last, time=self.project.audio_duration))
        self.project.anchors = anchors
        self._refresh_all()
        self._set_status(
            "已生成起止锚点（第 1 拍 = 0 秒，最后一拍 = 音频结尾）。"
            "请继续在中间补锚点来修正速度。",
            "ok",
        )

    def _on_modes_changed(self) -> None:
        self._refresh_all()

    # ------------------------------------------------------------------ #
    # 校验 / 状态
    # ------------------------------------------------------------------ #
    def _set_status(self, text: str, level: str = "info") -> None:
        self.statusbar.configure(text=text)

    def _refresh_status_text(self) -> None:
        self.status.configure(state="normal")
        self.status.delete("1.0", "end")
        if self.timeline is None:
            self.status.insert("end", "先导入 MusicXML 乐谱。\n", "info")
            self.status.configure(state="disabled")
            return
        a = len(self.timeline.anchors)
        if a == 0:
            self.status.insert("end", "还没有时间轴数字。\n", "warning")
            self.status.insert(
                "end",
                "做法：在谱面上点一个拍点 → 输入该拍在音频里的时间（例如 6:45.365）→ 回车。\n",
                "info",
            )
        issues = self.timeline.validate()
        errors = [i for i in issues if i.is_error]
        warnings = [i for i in issues if not i.is_error]
        for issue in errors[:8]:
            self.status.insert("end", "✗ " + issue.message + "\n", "error")
        for issue in warnings[:4]:
            self.status.insert("end", "! " + issue.message + "\n", "warning")
        if not errors and not warnings and self.timeline.anchors:
            self.status.insert("end", "✓ 时间轴检查通过，可以导出。\n", "ok")
        for iv in self.timeline.intervals()[:3]:
            self.status.insert(
                "end",
                f"  {self.score.beat_label(iv.start_beat)} → {self.score.beat_label(iv.end_beat)}："
                f"{iv.beats:.0f} 拍 / {iv.seconds:.3f} 秒 = {iv.beats_per_second:.3f} 拍/秒\n",
                "info",
            )
        if len(self.timeline.intervals()) > 3:
            self.status.insert("end", "  …\n", "info")
        self.status.configure(state="disabled")

    def check(self) -> None:
        if self.score is None:
            messagebox.showinfo("提示", "先导入乐谱。")
            return
        issues = self.timeline.validate() if self.timeline else []
        errors = [i for i in issues if i.is_error]
        warnings = [i for i in issues if not i.is_error]
        if errors:
            messagebox.showerror("检查未通过", "\n\n".join(i.message for i in errors[:6]))
        elif warnings:
            messagebox.showwarning("检查通过（有警告）", "\n\n".join(i.message for i in warnings[:6]))
        else:
            messagebox.showinfo("检查", "时间轴检查通过。")

    # ------------------------------------------------------------------ #
    # 预览 / 导出
    # ------------------------------------------------------------------ #
    def _prepare(self, cfg: VideoConfig):
        self._sync_project_from_ui()
        return pipeline.prepare(self.project, cfg=cfg, staff_space_px=None)

    def preview_frame(self) -> None:
        if self.score is None:
            messagebox.showinfo("提示", "先导入乐谱。")
            return
        if self.timeline is None or self.timeline.errors():
            self.check()
            return
        t = self._preview_time()
        if t is None:
            return
        try:
            prepared = self._prepare(VideoConfig(**self._video_kwargs()))
        except pipeline.ValidationError as exc:
            messagebox.showerror("无法预览", "\n".join(i.message for i in exc.issues[:6]))
            return
        out = Path.home() / ".scorevid_preview.png"
        try:
            save_preview_png(prepared.strip, prepared.motion, t, out, prepared.cfg)
        except Exception as exc:
            messagebox.showerror("预览失败", str(exc))
            return
        self._show_image_window(out, t)

    def _preview_time(self) -> float | None:
        if self.selected_beat is None:
            return 0.0
        a = self.timeline.anchor_at(self.selected_beat) if self.timeline else None
        if a is not None:
            return a.time
        raw = self.time_var.get().strip()
        if raw:
            try:
                return parse_time(raw)
            except ValueError:
                pass
        sug = self._suggest_time(self.selected_beat)
        return sug if sug is not None else 0.0

    def _show_image_window(self, path: Path, t: float) -> None:
        from PIL import Image, ImageTk

        win = tk.Toplevel(self.root)
        win.title(f"预览 {format_time(t)}")
        img = Image.open(path)
        max_w = 1100
        if img.width > max_w:
            img = img.resize((max_w, int(img.height * max_w / img.width)), Image.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        label = tk.Label(win, image=photo, background="black")
        label.image = photo
        label.pack(fill="both", expand=True)
        ttk.Label(win, text=str(path), style="Hint.TLabel").pack(anchor="w", padx=6)
        ttk.Button(win, text="关闭", command=win.destroy).pack(pady=6)

    def _video_kwargs(self) -> dict:
        cfg = self.project.video
        return dict(
            width=cfg.width,
            height=cfg.height,
            fps=cfg.fps,
            staff_portion=cfg.staff_portion,
            staff_space_px=cfg.staff_space_px,
            fade_px=cfg.fade_px,
            crf=cfg.crf,
            preset=cfg.preset,
        )

    def export_dialog(self) -> None:
        if self.score is None:
            messagebox.showinfo("提示", "先导入乐谱。")
            return
        if self.timeline is None or self.timeline.errors():
            self.check()
            return
        ExportDialog(self)

    # ------------------------------------------------------------------ #
    # 异步任务
    # ------------------------------------------------------------------ #
    def _run_task(self, fn, on_done, on_error) -> None:
        if self._busy:
            messagebox.showinfo("请稍候", "上一个任务还没完成。")
            return
        self._busy = True
        self.root.config(cursor="watch")
        q: queue.Queue = queue.Queue()

        def worker():
            try:
                q.put(("ok", fn()))
            except BaseException as exc:  # noqa: BLE001
                q.put(("err", exc))

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                self.root.after(80, poll)
                return
            self._busy = False
            self.root.config(cursor="")
            if kind == "ok":
                on_done(payload)
            else:
                on_error(payload)

        self.root.after(80, poll)

    def _confirm_discard(self) -> bool:
        return True

    def show_help(self) -> None:
        text = (
            "使用流程\n"
            "1. 文件 → 导入 MusicXML，再导入音频（mp3 / wav）。\n"
            "2. 在五线谱上点击一个拍点（6/8 拍每小节有 6 个拍点），\n"
            "   在右侧输入这个拍点在音频里的时间，例如 6:45.365，回车打轴。\n"
            "   回车后会自动跳到下一拍，方便连续打轴。\n"
            "3. 至少打 2 个锚点；锚点之间的拍子按拍数均匀分配时间。\n"
            "4. F5 检查：时间必须严格递增，且落在 0 到音频时长之间。\n"
            "5. 生成 → 导出视频（4:3，黑底白谱，越过中轴线变灰）。\n\n"
            "提示\n"
            "• 缩放到能看清拍点的程度再打轴，左右方向键可以逐拍移动。\n"
            "• 相邻两个锚点之间跨度越大，软件越能自动适应谱面疏密。\n"
            "• 导出的 mp4 是 H.264 + AAC，可以直接上传。"
        )
        messagebox.showinfo("使用说明", text)


# --------------------------------------------------------------------------- #
# 导出对话框
# --------------------------------------------------------------------------- #
class ExportDialog:
    def __init__(self, app: App):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("导出视频")
        self.win.transient(app.root)
        self.win.grab_set()
        self.cancel_flag = threading.Event()

        frm = ttk.Frame(self.win, padding=12)
        frm.pack(fill="both", expand=True)

        default_out = Path(app.project.score_path).with_suffix(".mp4") if app.project.score_path else Path("output.mp4")
        self.out_var = tk.StringVar(value=str(default_out))
        ttk.Label(frm, text="输出文件").grid(row=0, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.out_var, width=46).grid(row=0, column=1, sticky="we", padx=4)
        ttk.Button(frm, text="浏览…", command=self._browse).grid(row=0, column=2)

        cfg = app.project.video
        self.preset_var = tk.StringVar(value=f"{cfg.width}x{cfg.height} @ {cfg.fps}fps")
        presets = [
            "1440x1080 @ 30fps",
            "1280x960 @ 30fps",
            "1920x1440 @ 30fps",
            "1280x960 @ 24fps",
            "960x720 @ 30fps",
        ]
        cur = f"{cfg.width}x{cfg.height} @ {cfg.fps}fps"
        if cur not in presets:
            presets.insert(0, cur)
        ttk.Label(frm, text="分辨率 / 帧率").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(frm, textvariable=self.preset_var, values=presets, width=24, state="readonly").grid(
            row=1, column=1, sticky="w", padx=4
        )

        self.portion_var = tk.StringVar(
            value="上 1/2" if abs(cfg.staff_portion - 0.5) < 1e-6 else "上 3/5"
        )
        ttk.Label(frm, text="乐谱区高度").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Combobox(
            frm,
            textvariable=self.portion_var,
            values=["上 1/2", "上 3/5", "上 2/3"],
            width=10,
            state="readonly",
        ).grid(row=2, column=1, sticky="w", padx=4)

        staff_space = app.project.video.staff_space_px
        self.staff_var = tk.StringVar(value="" if staff_space is None else f"{staff_space:.1f}")
        ttk.Label(frm, text="五线谱线距(px)").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.staff_var, width=10).grid(row=3, column=1, sticky="w", padx=4)
        ttk.Label(frm, text="留空 = 自动适应", style="Hint.TLabel").grid(row=3, column=2, sticky="w")

        self.audio_var = tk.BooleanVar(value=bool(app.project.audio_path))
        ttk.Checkbutton(
            frm, text="混入音频（不勾选则导出无声视频）", variable=self.audio_var
        ).grid(row=4, column=1, sticky="w", padx=4, pady=6)

        dur = app.project.audio_duration or (app.timeline.anchors[-1].time if app.timeline.anchors else 0)
        self.info = ttk.Label(
            frm,
            text=f"预计 {format_time(dur)}，约 {int(dur * cfg.fps)} 帧",
            style="Hint.TLabel",
        )
        self.info.grid(row=5, column=0, columnspan=3, sticky="w", pady=6)

        bar = ttk.Frame(frm)
        bar.grid(row=6, column=0, columnspan=3, sticky="we", pady=(6, 0))
        self.progress = ttk.Progressbar(bar, length=360, mode="determinate")
        self.progress.pack(side="left")
        self.pct = ttk.Label(bar, text="")
        self.pct.pack(side="left", padx=8)
        self.start_btn = ttk.Button(bar, text="开始导出", command=self._start)
        self.start_btn.pack(side="right")
        self.close_btn = ttk.Button(bar, text="关闭", command=self.win.destroy)
        self.close_btn.pack(side="right", padx=6)

        frm.columnconfigure(1, weight=1)
        self._running = False
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)

    def _browse(self) -> None:
        path = filedialog.asksaveasfilename(
            title="导出视频",
            defaultextension=".mp4",
            filetypes=[("MP4 视频", "*.mp4")],
        )
        if path:
            self.out_var.set(path)

    def _parse_preset(self) -> tuple[int, int, int]:
        txt = self.preset_var.get()
        res, fps = txt.split(" @ ")
        w, h = res.split("x")
        return int(w), int(h), int(fps.replace("fps", ""))

    def _start(self) -> None:
        if self._running:
            return
        try:
            w, h, fps = self._parse_preset()
        except Exception:
            messagebox.showerror("参数不对", "分辨率格式无法识别。")
            return
        portion = {"上 1/2": 0.5, "上 3/5": 0.6, "上 2/3": 2 / 3}.get(
            self.portion_var.get(), 0.5
        )
        staff = None
        raw = self.staff_var.get().strip()
        if raw:
            try:
                staff = float(raw)
            except ValueError:
                messagebox.showerror("参数不对", "五线谱线距必须是数字。")
                return
        out = Path(self.out_var.get())
        if out.suffix.lower() != ".mp4":
            out = out.with_suffix(".mp4")

        cfg = VideoConfig(
            width=w,
            height=h,
            fps=fps,
            staff_portion=portion,
            staff_space_px=staff,
            fade_px=self.app.project.video.fade_px,
            crf=self.app.project.video.crf,
            preset=self.app.project.video.preset,
        )
        self.app.project.video = cfg

        self._running = True
        self.start_btn.configure(state="disabled")
        self.close_btn.configure(text="取消", command=self._cancel)
        self.app._set_status("正在准备导出…")
        self.app._sync_project_from_ui()
        project = self.app.project
        audio_path = project.audio_path or None
        with_audio = bool(self.audio_var.get())

        def work():
            prepared = pipeline.prepare(project, cfg=cfg, staff_space_px=None)
            return pipeline.export_video(
                prepared,
                out,
                with_audio=with_audio,
                audio_path=audio_path,
                progress=lambda done, total: self._report(done, total),
                should_cancel=self.cancel_flag.is_set,
            )

        self._result_queue: queue.Queue = queue.Queue()

        def worker():
            try:
                self._result_queue.put(("ok", work()))
            except RenderCancelled:
                self._result_queue.put(("cancel", None))
            except BaseException as exc:  # noqa: BLE001
                self._result_queue.put(("err", exc))

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                kind, payload = self._result_queue.get_nowait()
            except queue.Empty:
                self.win.after(120, poll)
                return
            self._running = False
            self.start_btn.configure(state="normal")
            self.close_btn.configure(text="关闭", command=self.win.destroy)
            if kind == "ok":
                self.app._set_status(f"已导出：{payload}", "ok")
                self.progress["value"] = 100
                self.pct.configure(text="完成")
                messagebox.showinfo("导出完成", f"视频已保存到：\n{payload}")
            elif kind == "cancel":
                self.app._set_status("已取消导出。")
                self.pct.configure(text="已取消")
            else:
                self.app._set_status(f"导出失败：{payload}", "error")
                messagebox.showerror("导出失败", str(payload))

        self.win.after(120, poll)

    def _report(self, done: int, total: int) -> None:
        pct = done * 100.0 / max(1, total)
        self.progress["value"] = pct
        self.pct.configure(text=f"{done}/{total} 帧（{pct:.0f}%）")

    def _cancel(self) -> None:
        self.cancel_flag.set()
        self.pct.configure(text="正在取消…")

    def _on_close(self) -> None:
        if self._running:
            self._cancel()
            return
        self.win.destroy()


def main(argv: list[str] | None = None) -> int:
    root = tk.Tk()
    app = App(root, initial=argv[0] if argv else None)
    root.mainloop()
    return 0
