"""把"工程"变成可渲染的东西：乐谱 -> 排版 -> 像素 -> 速度曲线。

GUI 和命令行都走这里，保证两边行为一致。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import musicxml
from .audio import probe_duration
from .motion import MotionMap, build_motion
from .musicxml import Score
from .project import Project
from .render import NotationLayout, StripRaster, auto_staff_space, build_layout
from .render_video import VideoConfig, render_video, save_preview_png
from .timeline import Issue, Timeline


class ValidationError(RuntimeError):
    def __init__(self, issues: list[Issue]):
        self.issues = issues
        super().__init__("\n".join(i.message for i in issues))


@dataclass
class Prepared:
    score: Score
    layout: NotationLayout
    strip: StripRaster
    motion: MotionMap
    timeline: Timeline
    cfg: VideoConfig
    duration: float
    staff_space_px: float
    audio_path: str | None = None
    audio_duration: float | None = None


def load_score(project: Project) -> Score:
    if not project.score_path:
        raise ValidationError([Issue("error", "还没有导入 MusicXML 乐谱。")])
    return musicxml.load(project.score_path, project.reference_part)


def make_layout(score: Score, project: Project) -> NotationLayout:
    xml = musicxml.load_bytes(project.score_path).decode("utf-8", "replace")
    return build_layout(xml, score)


def refresh_audio_duration(project: Project) -> float | None:
    if project.audio_path:
        project.audio_duration = probe_duration(project.audio_path)
    return project.audio_duration


def build_timeline(score: Score, project: Project) -> Timeline:
    return Timeline(
        score=score,
        anchors=list(project.anchors),
        audio_duration=project.audio_duration,
        start_mode=project.start_mode,
        end_mode=project.end_mode,
    )


def prepare(
    project: Project,
    cfg: VideoConfig | None = None,
    staff_space_px: float | None = None,
) -> Prepared:
    score = load_score(project)
    layout = make_layout(score, project)
    timeline = build_timeline(score, project)
    errors = timeline.errors()
    if errors:
        raise ValidationError(errors)

    cfg = cfg or project.video
    if staff_space_px is None:
        staff_space_px = auto_staff_space(layout, cfg.staff_rect_height)
    strip = StripRaster(layout, staff_space_px)
    duration = project.audio_duration
    if duration is None and timeline.end_mode == "audio_end":
        timeline.end_mode = "extrapolate"
    motion = build_motion(score, strip.beat_x(), timeline, duration or 1e6)
    if duration is None:
        duration = max(k.time for k in motion.knots) + 0.5
        motion.duration = duration
    return Prepared(
        score=score,
        layout=layout,
        strip=strip,
        motion=motion,
        timeline=timeline,
        cfg=cfg,
        duration=duration,
        staff_space_px=staff_space_px,
        audio_path=project.audio_path or None,
        audio_duration=project.audio_duration,
    )


def export_video(
    prepared: Prepared,
    out_path: str | Path,
    with_audio: bool = True,
    audio_path: str | Path | None = None,
    start: float = 0.0,
    end: float | None = None,
    progress=None,
    should_cancel=None,
) -> Path:
    end = prepared.duration if end is None else min(end, prepared.duration)
    if audio_path is None:
        audio_path = prepared.audio_path
    return render_video(
        prepared.strip,
        prepared.motion,
        out_path,
        prepared.cfg,
        audio_path=audio_path if with_audio else None,
        duration=prepared.duration,
        progress=progress,
        start=start,
        end=end,
        should_cancel=should_cancel,
    )


def export_frame(prepared: Prepared, t: float, out_path: str | Path) -> Path:
    return save_preview_png(prepared.strip, prepared.motion, t, out_path, prepared.cfg)
