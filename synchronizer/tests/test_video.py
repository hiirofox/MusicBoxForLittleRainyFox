"""视频合成 / 排版 的测试。

没有安装 verovio 或 resvg-py 时，排版部分会自动跳过。
"""

from __future__ import annotations

import numpy as np
import pytest

from scorevid.motion import MonotoneCubic, build_motion
from scorevid.render_video import ArrayPlayfield, FrameComposer, VideoConfig
from scorevid.timeline import Anchor, Timeline


def _strip_playfield():
    # 2000 像素宽、120 高的"五线谱"：每 20 像素一条线
    ink = np.zeros((120, 2000), dtype=np.uint8)
    for y in (20, 40, 60, 80, 100):
        ink[y, :] = 255
    ink[10:110, 300] = 255  # 一条竖线
    return ArrayPlayfield(ink)


class _Motion:
    def __init__(self, fn):
        self.fn = fn
        self.duration = 10.0
        self.strip_length = 2000.0

    def x(self, t):
        return self.fn(t)


def test_frame_composer_layout():
    pf = _strip_playfield()
    motion = _Motion(lambda t: 200 + 60 * t)
    cfg = VideoConfig(width=320, height=240, fps=25, staff_portion=0.5)
    c = FrameComposer(pf, motion, cfg)
    frame = c.compose(0.0).copy()
    assert frame.shape == (240, 320, 3)
    # 下半部分是纯黑
    assert frame[121:].max() == 0
    # 上半部分有内容
    assert frame[:120].max() > 100
    # 中轴线左侧偏灰、右侧偏白
    left = frame[:120, :150].max(axis=2)
    right = frame[:120, 170:].max(axis=2)
    assert left[left > 30].mean() < right[right > 30].mean()


def test_frame_scroll_direction():
    # 只有一条竖线，方便判断它有没有随时间左移
    ink = np.zeros((50, 2000), dtype=np.uint8)
    ink[:, 150] = 255
    pf = ArrayPlayfield(ink)
    cfg = VideoConfig(width=200, height=100, fps=10, staff_portion=1.0)
    c = FrameComposer(pf, _Motion(lambda t: t * 100.0), cfg)
    first = c.compose(0.0).copy()  # 竖线在画面外（右侧）
    mid = c.compose(1.0).copy()  # 竖线在画面第 150 列
    late = c.compose(2.0).copy()  # 竖线在画面第 50 列
    assert first.max() == 0
    assert mid[25:75, 145:155].max() > 0
    assert late[25:75, 45:55].max() > 0
    assert late[25:75, 145:155].max() == 0


def test_monotone_cubic_no_overshoot():
    xs = [0, 1, 2, 3, 4]
    ys = [0, 10, 10.1, 30, 31]
    c = MonotoneCubic(xs, ys)
    ts = np.linspace(0, 4, 4000)
    vals = np.array([c.value(t) for t in ts])
    assert np.all(np.diff(vals) >= -1e-9)
    assert vals[0] == pytest.approx(0, abs=1e-9)
    assert vals[-1] == pytest.approx(31, abs=1e-9)


def test_subpixel_window():
    ink = np.zeros((20, 400), dtype=np.uint8)
    ink[5:15, 100] = 255
    pf = ArrayPlayfield(ink)
    a = pf.window(90.0, 30)
    b = pf.window(90.5, 30)
    assert a.shape == b.shape == (20, 30)
    assert a[10, 10] == 255
    assert 0 < b[10, 9] < 255
    assert not np.array_equal(a, b)


# --------------------------------------------------------------------------- #
# 真实排版（需要 verovio + resvg-py）
# --------------------------------------------------------------------------- #
def _has_render_deps() -> bool:
    try:
        import resvg_py  # noqa: F401
        import verovio  # noqa: F401
    except Exception:
        return False
    return True


@pytest.mark.skipif(not _has_render_deps(), reason="需要 verovio / resvg-py")
def test_layout_from_demo(tmp_path):
    from pathlib import Path

    from scorevid import musicxml
    from scorevid.musicxml import load_bytes
    from scorevid.render import StripRaster, build_layout

    demo = Path(__file__).resolve().parent.parent / "examples" / "demo.musicxml"
    if not demo.exists():
        pytest.skip("没有 examples/demo.musicxml")
    score = musicxml.load(demo)
    layout = build_layout(load_bytes(demo).decode("utf-8"), score)
    assert len(layout.beat_x) == score.beat_count + 1
    assert all(b >= a - 1e-6 for a, b in zip(layout.beat_x, layout.beat_x[1:]))
    assert layout.crop[2] > layout.staff_space * 10
    strip = StripRaster(layout, 20.0)
    assert strip.height > 40
    win = strip.window(0.0, 400)
    assert win.shape == (strip.height, 400)
    # 开头附近应该有五线谱的墨迹
    assert (win > 30).mean() > 0.01
