"""播放速度曲线 x(t)。

需求 (b)(c)：在任意两个时间轴锚点之间，拍点是均匀分布在时间上的
（平均速度恒定），但拍与拍在五线谱上的**横向距离**并不相同，所以
”每秒滚过多少像素”必须逐拍变化，而且变化要平滑。

做法：
    1. 把每个拍点变成插值节点 (t, x)：
         - 锚点：t 由用户给定，x 由排版得到；
         - 中间拍点：t 在锚点之间按拍数线性分配，x 由排版得到。
    2. 用 Fritsch–Carlson 单调三次 Hermite 插值连接所有节点。
       它是 C1 连续的（速度连续，没有折角），单调（不会倒着滚），
       并且**精确**经过每个节点 —— 于是每个锚点和音频严格同步。
    3. 得到的 x(t) 就是视频里五线谱的滚动位置；v(t)=x'(t) 是瞬时速度。
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

import numpy as np

from .musicxml import Score
from .timeline import Timeline

MIN_DX = 1e-3


class MotionError(RuntimeError):
    pass


class MonotoneCubic:
    """Fritsch–Carlson 单调三次 Hermite 插值（一维）。"""

    def __init__(self, xs, ys):
        xs = np.asarray(xs, dtype=float)
        ys = np.asarray(ys, dtype=float)
        if len(xs) != len(ys):
            raise ValueError("xs / ys 长度不一致")
        if len(xs) == 0:
            raise ValueError("至少需要一个节点")
        if len(xs) == 1:
            xs = np.array([xs[0], xs[0] + 1.0])
            ys = np.array([ys[0], ys[0]])
        order = np.argsort(xs, kind="stable")
        xs = xs[order]
        ys = ys[order]
        # 保证节点严格递增
        if np.any(np.diff(xs) <= 1e-12):
            keep = np.ones(len(xs), dtype=bool)
            for i in range(1, len(xs)):
                if xs[i] - xs[i - 1] <= 1e-12:
                    keep[i] = False
            xs, ys = xs[keep], ys[keep]
            if len(xs) == 1:
                xs = np.array([xs[0], xs[0] + 1.0])
                ys = np.array([ys[0], ys[0]])

        self.xs = xs
        self.ys = ys
        n = len(xs)
        h = np.diff(xs)
        delta = np.diff(ys) / h

        m = np.zeros(n)
        m[0] = delta[0]
        m[-1] = delta[-1]
        if n > 2:
            m[1:-1] = (delta[:-1] + delta[1:]) / 2.0

        # 单调性修正
        for i in range(n - 1):
            if abs(delta[i]) < 1e-12:
                m[i] = 0.0
                m[i + 1] = 0.0
                continue
            a = m[i] / delta[i]
            b = m[i + 1] / delta[i]
            s = a * a + b * b
            if s > 9.0:
                tau = 3.0 / np.sqrt(s)
                m[i] = tau * a * delta[i]
                m[i + 1] = tau * b * delta[i]
        self.m = m

    # ------------------------------------------------------------------ #
    def _segment(self, t: float) -> int:
        i = bisect.bisect_right(self.xs, t) - 1
        return max(0, min(i, len(self.xs) - 2))

    def value(self, t: float) -> float:
        i = self._segment(t)
        x0, x1 = self.xs[i], self.xs[i + 1]
        y0, y1 = self.ys[i], self.ys[i + 1]
        h = x1 - x0
        s = (t - x0) / h
        s2 = s * s
        s3 = s2 * s
        return (
            (2 * s3 - 3 * s2 + 1) * y0
            + (s3 - 2 * s2 + s) * h * self.m[i]
            + (-2 * s3 + 3 * s2) * y1
            + (s3 - s2) * h * self.m[i + 1]
        )

    def slope(self, t: float) -> float:
        i = self._segment(t)
        x0, x1 = self.xs[i], self.xs[i + 1]
        y0, y1 = self.ys[i], self.ys[i + 1]
        h = x1 - x0
        s = (t - x0) / h
        s2 = s * s
        return (
            (6 * s2 - 6 * s) * y0 / h
            + (3 * s2 - 4 * s + 1) * self.m[i]
            + (-6 * s2 + 6 * s) * y1 / h
            + (3 * s2 - 2 * s) * self.m[i + 1]
        )


@dataclass
class MotionKnot:
    time: float
    x: float
    beat: float  # 拍点序号（可能是小节中间的小数，这里都是整数或端点）


@dataclass
class MotionMap:
    """把”时刻”映射到”五线谱上的横坐标”。"""

    knots: list[MotionKnot]
    curve: MonotoneCubic
    duration: float
    strip_length: float
    # 每个拍点被分配到的时刻（没有节点的拍点为 None）
    beat_times: dict[int, float] = field(default_factory=dict)

    def x(self, t: float) -> float:
        return float(self.curve.value(t))

    def speed(self, t: float) -> float:
        """px / s，可能为负？不会，单调插值保证 >= 0。"""
        return float(self.curve.slope(t))

    def clamp_x(self, x: float) -> float:
        return min(max(x, -1e9), self.strip_length)

    def time_at_x(self, x: float) -> float | None:
        """反解 x -> t（用节点线性查找 + 二分）。"""
        xs = [k.x for k in self.knots]
        if not xs:
            return None
        i = bisect.bisect_left(xs, x)
        if i <= 0:
            return self.knots[0].time
        if i >= len(xs):
            return self.knots[-1].time
        a, b = self.knots[i - 1], self.knots[i]
        if abs(b.x - a.x) < 1e-9:
            return b.time
        ratio = (x - a.x) / (b.x - a.x)
        return a.time + ratio * (b.time - a.time)


def build_motion(
    score: Score,
    beat_x: list[float],
    timeline: Timeline,
    duration: float,
) -> MotionMap:
    """根据锚点和排版结果构造 x(t)。

    beat_x 长度应为 score.beat_count + 1（最后一个是全曲结束处的横坐标）。
    """
    n_beats = score.beat_count
    if len(beat_x) < n_beats + 1:
        raise MotionError("排版结果缺少拍点横坐标")
    if len(beat_x) > n_beats + 1:
        beat_x = beat_x[: n_beats + 1]

    # 保证横坐标单调递增（某些极端排版下两个拍点可能重合）
    xs: list[float] = []
    last = -1e18
    for value in beat_x:
        v = max(float(value), last + MIN_DX)
        xs.append(v)
        last = v
    beat_x = xs

    anchors = timeline.sorted_anchors()
    if len(anchors) < 2:
        raise MotionError("至少需要 2 个时间轴数字")

    # ---- 1. 节点按时间顺序生成：开头 -> 锚点之间 -> 结尾 -------------- #
    knots: list[MotionKnot] = []

    def add(t: float, x: float, beat: float) -> None:
        if knots and t <= knots[-1].time:
            raise MotionError(
                "时间轴数字必须严格递增："
                f"第 {knots[-1].beat:.0f} 拍之后的时间没有变大。"
            )
        knots.append(MotionKnot(time=float(t), x=float(x), beat=float(beat)))

    first = anchors[0]

    # 1a. 第一个锚点之前
    if first.beat > 0:
        beats_before = first.beat
        if timeline.start_mode == "audio_start":
            t0 = 0.0
        else:
            # 用第一段的速度向前外推，保证开头和第一段的速度连续
            if len(anchors) >= 2:
                v = (anchors[1].beat - first.beat) / (anchors[1].time - first.time)
            else:
                v = 1.0
            if v <= 0:
                raise MotionError("无法推算开头速度：时间轴数字不是递增的。")
            t0 = first.time - beats_before / v
        for beat in range(0, first.beat):
            t = t0 + beat * (first.time - t0) / beats_before
            add(t, beat_x[beat], beat)
    elif first.beat == 0 and first.time > 1e-9:
        # 音频开头有一段前奏：谱面停在第一拍等音频
        add(0.0, beat_x[0], 0.0)

    # 1b. 锚点本身，以及两个锚点之间的中间拍点
    add(first.time, beat_x[first.beat], first.beat)
    for i in range(len(anchors) - 1):
        a, b = anchors[i], anchors[i + 1]
        if b.time <= a.time:
            raise MotionError(
                f"时间轴数字不是递增的：{score.beat_label(a.beat)} = {a.time:.3f}s，"
                f"{score.beat_label(b.beat)} = {b.time:.3f}s。"
            )
        if b.beat <= a.beat:
            raise MotionError("时间轴数字的拍点顺序不正确。")
        for beat in range(a.beat + 1, b.beat):
            t = a.time + (beat - a.beat) * (b.time - a.time) / (b.beat - a.beat)
            add(t, beat_x[beat], beat)
        add(b.time, beat_x[b.beat], b.beat)

    # 1c. 最后一个锚点之后
    last = anchors[-1]
    if last.beat < n_beats:
        if timeline.end_mode == "audio_end":
            t_end = duration
        else:
            if len(anchors) >= 2:
                v = (last.beat - anchors[-2].beat) / (last.time - anchors[-2].time)
            else:
                v = 1.0
            if v <= 0:
                raise MotionError("无法推算结尾速度：时间轴数字不是递增的。")
            t_end = last.time + (n_beats - last.beat) / v
        beats_after = n_beats - last.beat
        if t_end > last.time + 1e-9:
            for beat in range(last.beat + 1, n_beats):
                t = last.time + (beat - last.beat) * (t_end - last.time) / beats_after
                add(t, beat_x[beat], beat)
            add(t_end, beat_x[n_beats], float(n_beats))

    # 保证至少有 2 个节点
    if len(knots) < 2:
        raise MotionError("乐谱太短，无法生成动画（至少需要 2 个拍点）。")

    curve = MonotoneCubic([k.time for k in knots], [k.x for k in knots])
    beat_times = {
        int(k.beat): k.time for k in knots if abs(k.beat - round(k.beat)) < 1e-9
    }
    return MotionMap(
        knots=knots,
        curve=curve,
        duration=duration,
        strip_length=beat_x[n_beats],
        beat_times=beat_times,
    )
