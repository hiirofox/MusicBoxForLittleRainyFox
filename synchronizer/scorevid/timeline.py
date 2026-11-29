"""时间轴锚点：”第 N 小节第 K 拍 = m:ss.mmm”。

这里只负责数据与校验，不涉及界面和视频。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .musicxml import Score
from .timeutil import format_time


@dataclass
class Anchor:
    beat: int  # 全局拍点序号（0 起）
    time: float  # 秒
    note: str = ""  # 用户备注

    def to_dict(self) -> dict:
        return {"beat": self.beat, "time": self.time, "note": self.note}

    @classmethod
    def from_dict(cls, d: dict) -> "Anchor":
        return cls(beat=int(d["beat"]), time=float(d["time"]), note=str(d.get("note", "")))


@dataclass
class Issue:
    level: str  # "error" / "warning"
    message: str
    anchor: int | None = None  # 相关锚点在列表中的下标

    @property
    def is_error(self) -> bool:
        return self.level == "error"


@dataclass
class IntervalSpeed:
    start_anchor: int
    end_anchor: int
    start_beat: int
    end_beat: int
    start_time: float
    end_time: float
    beats: float
    seconds: float

    @property
    def beats_per_second(self) -> float:
        return self.beats / self.seconds if self.seconds > 0 else float("inf")

    @property
    def bpm(self) -> float:
        # 以”拍点”为单位，6/8 的 6 个拍点就是 6 拍
        return self.beats_per_second * 60.0


@dataclass
class Timeline:
    score: Score
    anchors: list[Anchor] = field(default_factory=list)
    audio_duration: float | None = None
    # 开始 / 结束的隐含锚点策略：
    #   "extrapolate" 用第一段/最后一段的速度向外推算
    #   "audio_start" 认为音频开始 = 谱面第一个拍点
    #   "audio_end"   认为音频结束 = 谱面最后一个拍点
    start_mode: str = "extrapolate"
    end_mode: str = "extrapolate"

    # ------------------------------------------------------------------ #
    def sorted_anchors(self) -> list[Anchor]:
        return sorted(self.anchors, key=lambda a: a.beat)

    def add(self, beat: int, time: float, note: str = "") -> Anchor:
        """加入或替换同一拍点上的锚点。"""
        for a in self.anchors:
            if a.beat == beat:
                a.time = time
                if note:
                    a.note = note
                return a
        a = Anchor(beat=beat, time=time, note=note)
        self.anchors.append(a)
        self.anchors.sort(key=lambda x: x.beat)
        return a

    def remove_beat(self, beat: int) -> None:
        self.anchors = [a for a in self.anchors if a.beat != beat]

    def anchor_at(self, beat: int) -> Anchor | None:
        for a in self.anchors:
            if a.beat == beat:
                return a
        return None

    # ------------------------------------------------------------------ #
    def intervals(self) -> list[IntervalSpeed]:
        anchors = self.sorted_anchors()
        out: list[IntervalSpeed] = []
        for i in range(len(anchors) - 1):
            a, b = anchors[i], anchors[i + 1]
            out.append(
                IntervalSpeed(
                    start_anchor=i,
                    end_anchor=i + 1,
                    start_beat=a.beat,
                    end_beat=b.beat,
                    start_time=a.time,
                    end_time=b.time,
                    beats=float(b.beat - a.beat),
                    seconds=b.time - a.time,
                )
            )
        return out

    # ------------------------------------------------------------------ #
    def validate(self) -> list[Issue]:
        issues: list[Issue] = []
        anchors = self.sorted_anchors()

        if len(self.anchors) < 2:
            issues.append(
                Issue("error", "至少需要 2 个时间轴数字（拍点）才能把乐谱和音频对齐。")
            )

        # 拍点重复
        seen: dict[int, int] = {}
        for idx, a in enumerate(anchors):
            if a.beat in seen:
                issues.append(
                    Issue(
                        "error",
                        f"{self.score.beat_label(a.beat)} 上有重复的时间轴数字。",
                        idx,
                    )
                )
            seen.setdefault(a.beat, idx)
            if a.beat < 0 or a.beat >= self.score.beat_count:
                issues.append(
                    Issue("error", f"拍点序号 {a.beat} 超出乐谱范围。", idx)
                )

        # 时间范围
        if self.audio_duration is not None:
            for idx, a in enumerate(anchors):
                if a.time < -1e-9 or a.time > self.audio_duration + 1e-9:
                    issues.append(
                        Issue(
                            "error",
                            f"{self.score.beat_label(a.beat)} 的时间轴数字 "
                            f"{format_time(a.time)} 不在音频时长 "
                            f"0:00.000 - {format_time(self.audio_duration)} 之间。",
                            idx,
                        )
                    )

        # 时间必须严格递增（这是需求里的硬性检查）
        for idx in range(1, len(anchors)):
            prev, cur = anchors[idx - 1], anchors[idx]
            if cur.time <= prev.time:
                relation = "等于" if abs(cur.time - prev.time) < 5e-4 else "小于"
                issues.append(
                    Issue(
                        "error",
                        f"时间轴数字不是递增的：前面的 "
                        f"{self.score.beat_label(prev.beat)} = {format_time(prev.time)}，"
                        f"后面的 {self.score.beat_label(cur.beat)} = {format_time(cur.time)}，"
                        f"后面{relation}前面。",
                        idx,
                    )
                )

        # 速度警告
        for iv in self.intervals():
            if iv.seconds <= 0:
                continue
            bps = iv.beats_per_second
            if bps > 24:
                issues.append(
                    Issue(
                        "warning",
                        f"{self.score.beat_label(iv.start_beat)} → "
                        f"{self.score.beat_label(iv.end_beat)} 的平均速度高达 "
                        f"{bps:.1f} 拍/秒，滚动可能会太快。",
                        iv.start_anchor,
                    )
                )
            elif bps < 0.15:
                issues.append(
                    Issue(
                        "warning",
                        f"{self.score.beat_label(iv.start_beat)} → "
                        f"{self.score.beat_label(iv.end_beat)} 的平均速度只有 "
                        f"{bps:.2f} 拍/秒，滚动可能会太慢。",
                        iv.start_anchor,
                    )
                )

        if self.audio_duration is not None and anchors:
            if anchors[-1].time < self.audio_duration - 0.05 and self.end_mode == "extrapolate":
                last = self.intervals()
                if last and last[-1].beats_per_second > 0:
                    tail = (self.audio_duration - anchors[-1].time) * last[-1].beats_per_second
                    if tail > self.score.beat_count:
                        issues.append(
                            Issue(
                                "warning",
                                "最后一个时间轴数字之后剩余很多音频，但乐谱已经结束，"
                                "结尾会一直显示空白。",
                                len(anchors) - 1,
                            )
                        )

        return issues

    def errors(self) -> list[Issue]:
        return [i for i in self.validate() if i.is_error]

    def warnings(self) -> list[Issue]:
        return [i for i in self.validate() if not i.is_error]

    @property
    def is_valid(self) -> bool:
        return not self.errors()

    # ------------------------------------------------------------------ #
    def to_dict(self) -> dict:
        return {
            "anchors": [a.to_dict() for a in self.sorted_anchors()],
            "start_mode": self.start_mode,
            "end_mode": self.end_mode,
        }
