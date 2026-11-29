"""命令行入口：不开图形界面也能校验、预览、导出。

    python -m scorevid check    examples/demo.svproj
    python -m scorevid preview  examples/demo.svproj -t 12 -o frame.png
    python -m scorevid render   examples/demo.svproj -o demo.mp4
    python -m scorevid beats    examples/demo.musicxml | more
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import pipeline
from .audio import probe_duration
from .project import Project
from .render_video import RenderCancelled, VideoConfig
from .timeutil import format_time, parse_time


def _safe_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                # 被重定向（日志/管道）时统一用 UTF-8，避免中文乱码
                stream.reconfigure(encoding="utf-8", errors="replace")
            else:
                stream.reconfigure(errors="replace")
        except Exception:
            pass


def _load(path: str) -> Project:
    p = Path(path)
    if p.suffix.lower() == ".musicxml" or p.suffix.lower() in (".xml", ".mxl"):
        proj = Project(score_path=str(p))
        return proj
    return Project.load(p)


def _print_issues(issues) -> None:
    for issue in issues:
        tag = "错误" if issue.is_error else "警告"
        print(f"  [{tag}] {issue.message}")


def _print_score_info(score, project: Project) -> None:
    print(f"乐谱：{project.score_path}")
    print(f"  小节数：{len(score.measures)}    拍点数：{score.beat_count}"
          f"    总时值：{score.total_quarters:.0f} 个四分音符")
    print(f"  曲名：{score.title or '(无)'}    声部数：{score.part_count}")
    if score.measures:
        first = score.measures[0]
        print(f"  拍号：{first.time_sig}（每小节 {first.beat_count} 个拍点）")
    if project.audio_path:
        print(f"音频：{project.audio_path}    时长：{format_time(project.audio_duration or 0)}")


def cmd_check(args) -> int:
    project = _load(args.project)
    if project.audio_path and not args.no_audio_probe:
        try:
            project.audio_duration = probe_duration(project.audio_path)
        except Exception as exc:
            print(f"  [错误] {exc}")
    score = pipeline.load_score(project)
    _print_score_info(score, project)
    tl = pipeline.build_timeline(score, project)
    issues = tl.validate()
    if issues:
        print("时间轴检查：")
        _print_issues(issues)
    else:
        print("时间轴检查：通过。")
    for iv in tl.intervals():
        print(
            f"  锚点 {iv.start_anchor + 1} -> {iv.end_anchor + 1}: "
            f"{score.beat_label(iv.start_beat)} {format_time(iv.start_time)}  →  "
            f"{score.beat_label(iv.end_beat)} {format_time(iv.end_time)}   "
            f"{iv.beats:.0f} 拍 / {iv.seconds:.3f} 秒 = {iv.beats_per_second:.3f} 拍/秒"
        )
    print("排版：", end="")
    try:
        layout = pipeline.make_layout(score, project)
        print(f"完成（{layout.crop[2] / layout.staff_space:.0f} 个五线谱间距宽）")
        for w in layout.warnings[:6]:
            print("  [警告]", w)
        if len(layout.warnings) > 6:
            print(f"  …还有 {len(layout.warnings) - 6} 条排版警告")
    except Exception as exc:
        print(f"失败：{exc}")
        return 2
    return 0 if not tl.errors() else 1


def cmd_beats(args) -> int:
    from . import musicxml

    score = musicxml.load(args.project)
    for beat in range(score.beat_count):
        mi, k = score.beat_location(beat)
        m = score.measures[mi]
        print(
            f"{beat:5d}  第{m.number}小节 第{k + 1}拍  "
            f"拍号 {m.time_sig}  位置 {m.onset + k * m.time_sig.beat_length:.2f} 个四分音符"
        )
    return 0


def _make_cfg(project: Project, args) -> VideoConfig:
    cfg = project.video
    if getattr(args, "width", None):
        cfg.width = args.width
    if getattr(args, "height", None):
        cfg.height = args.height
    if getattr(args, "fps", None):
        cfg.fps = args.fps
    if getattr(args, "portion", None):
        cfg.staff_portion = args.portion
    if getattr(args, "crf", None):
        cfg.crf = args.crf
    return cfg


def cmd_render(args) -> int:
    project = _load(args.project)
    if project.audio_path and project.audio_duration is None:
        project.audio_duration = probe_duration(project.audio_path)
    cfg = _make_cfg(project, args)
    out = Path(args.out) if args.out else Path("output.mp4")
    try:
        prepared = pipeline.prepare(project, cfg=cfg, staff_space_px=args.staff_space)
    except pipeline.ValidationError as exc:
        print("无法导出，时间轴有问题：")
        _print_issues(exc.issues)
        return 1

    _print_score_info(prepared.score, project)
    _print_issues(prepared.timeline.validate())
    print(
        f"视频：{cfg.width}x{cfg.height} @ {cfg.fps}fps，"
        f"乐谱区占上方 {cfg.staff_portion:.2f}，输出到 {out}"
    )
    start = parse_time(args.start) if args.start else 0.0
    end = parse_time(args.end) if args.end else prepared.duration
    silent = args.silent or not project.audio_path
    if silent:
        print("（无声视频）")

    import time as _time

    last = [0.0]

    def progress(done: int, total: int) -> None:
        now = _time.time()
        if now - last[0] < 0.5 and done < total:
            return
        last[0] = now
        pct = done * 100.0 / max(total, 1)
        print(f"\r  渲染 {pct:5.1f}%  ({done}/{total} 帧)", end="", flush=True)

    try:
        pipeline.export_video(
            prepared,
            out,
            with_audio=not silent,
            audio_path=project.audio_path or None,
            start=start,
            end=end,
            progress=progress,
        )
    except RenderCancelled:
        print("\n已取消。")
        return 130
    print(f"\n完成：{out.resolve()}")
    return 0


def cmd_preview(args) -> int:
    project = _load(args.project)
    if project.audio_path and project.audio_duration is None:
        project.audio_duration = probe_duration(project.audio_path)
    cfg = _make_cfg(project, args)
    try:
        prepared = pipeline.prepare(project, cfg=cfg, staff_space_px=args.staff_space)
    except pipeline.ValidationError as exc:
        print("无法预览，时间轴有问题：")
        _print_issues(exc.issues)
        return 1
    t = parse_time(args.time)
    out = pipeline.export_frame(prepared, t, args.out)
    print(f"已输出 {t:.3f}s 处的画面：{Path(out).resolve()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scorevid", description="乐谱 / 音频同步长条滚动视频生成器"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="检查工程：时间轴、速度、音频时长")
    c.add_argument("project")
    c.add_argument("--no-audio-probe", action="store_true", help="不重新读取音频时长")
    c.set_defaults(func=cmd_check)

    b = sub.add_parser("beats", help="列出所有拍点")
    b.add_argument("project", help="MusicXML 文件")
    b.set_defaults(func=cmd_beats)

    r = sub.add_parser("render", help="导出视频")
    r.add_argument("project")
    r.add_argument("-o", "--out", default=None)
    r.add_argument("--start", default=None)
    r.add_argument("--end", default=None)
    r.add_argument("--silent", action="store_true", help="不混入音频")
    r.add_argument("--width", type=int, default=None)
    r.add_argument("--height", type=int, default=None)
    r.add_argument("--fps", type=int, default=None)
    r.add_argument("--portion", type=float, default=None, help="乐谱区高度占比，0.5 或 0.6")
    r.add_argument("--staff-space", type=float, default=None)
    r.add_argument("--crf", type=int, default=None)
    r.set_defaults(func=cmd_render)

    v = sub.add_parser("preview", help="导出某一时刻的单帧 PNG")
    v.add_argument("project")
    v.add_argument("-t", "--time", default="0")
    v.add_argument("-o", "--out", default="frame.png")
    v.add_argument("--width", type=int, default=None)
    v.add_argument("--height", type=int, default=None)
    v.add_argument("--portion", type=float, default=None)
    v.add_argument("--staff-space", type=float, default=None)
    v.set_defaults(func=cmd_preview)
    return p


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)
