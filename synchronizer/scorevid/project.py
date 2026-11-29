"""工程文件（.svproj，本质是 JSON）：保存乐谱、音频、时间轴和视频设置。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from .render_video import VideoConfig
from .timeline import Anchor

VERSION = 1


@dataclass
class Project:
    score_path: str = ""
    audio_path: str = ""
    audio_duration: float | None = None
    anchors: list[Anchor] = field(default_factory=list)
    start_mode: str = "extrapolate"
    end_mode: str = "extrapolate"
    reference_part: int = 0
    video: VideoConfig = field(default_factory=VideoConfig)
    title: str = ""

    # ------------------------------------------------------------------ #
    def to_json(self, base_dir: Path | None = None) -> dict:
        def rel(p: str) -> str:
            if not p:
                return ""
            if base_dir is None:
                return p
            try:
                return os.path.relpath(p, base_dir)
            except ValueError:
                return p

        return {
            "version": VERSION,
            "title": self.title,
            "score": rel(self.score_path),
            "audio": rel(self.audio_path),
            "audio_duration": self.audio_duration,
            "anchors": [a.to_dict() for a in sorted(self.anchors, key=lambda a: a.beat)],
            "start_mode": self.start_mode,
            "end_mode": self.end_mode,
            "reference_part": self.reference_part,
            "video": {
                "width": self.video.width,
                "height": self.video.height,
                "fps": self.video.fps,
                "staff_portion": self.video.staff_portion,
                "staff_space_px": self.video.staff_space_px,
                "fade_px": self.video.fade_px,
                "crf": self.video.crf,
                "preset": self.video.preset,
            },
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = self.to_json(p.parent)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "Project":
        p = Path(path)
        data = json.loads(p.read_text(encoding="utf-8"))
        base = p.parent

        def resolve(value: str) -> str:
            if not value:
                return ""
            q = Path(value)
            if q.is_absolute():
                return str(q)
            candidate = (base / q).resolve()
            return str(candidate)

        video_raw = data.get("video", {})
        cfg = VideoConfig(
            width=int(video_raw.get("width", 1440)),
            height=int(video_raw.get("height", 1080)),
            fps=int(video_raw.get("fps", 30)),
            staff_portion=float(video_raw.get("staff_portion", 0.5)),
            staff_space_px=(
                float(video_raw["staff_space_px"])
                if video_raw.get("staff_space_px")
                else None
            ),
            fade_px=float(video_raw.get("fade_px", 3.0)),
            crf=int(video_raw.get("crf", 18)),
            preset=str(video_raw.get("preset", "medium")),
        )
        return cls(
            title=str(data.get("title", "")),
            score_path=resolve(str(data.get("score", ""))),
            audio_path=resolve(str(data.get("audio", ""))),
            audio_duration=data.get("audio_duration"),
            anchors=[Anchor.from_dict(d) for d in data.get("anchors", [])],
            start_mode=str(data.get("start_mode", "extrapolate")),
            end_mode=str(data.get("end_mode", "extrapolate")),
            reference_part=int(data.get("reference_part", 0)),
            video=cfg,
        )
