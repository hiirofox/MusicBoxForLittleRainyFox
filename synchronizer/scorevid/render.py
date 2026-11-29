"""排版：MusicXML -> 一条超长五线谱（SVG）+ 每个拍点的横坐标。

为什么用 Verovio 而不是 LilyPond / MuseScore？
------------------------------------------------
* 我们需要的不只是"好看的谱子"，而是**每个拍点在图像上的精确横坐标**，
  以及**一条不断行的超长谱面**（breaks: none）。
  LilyPond 输出的是 PDF，拿 PDF 里的横坐标需要额外的 Scheme 钩子，
  再栅格化；链条长且脆弱；MuseScore 的批量导出更难定位到"拍"。
* Verovio 直接输出 SVG，每个音符/休止符都是带 id 的 <g> 元素，
  坐标就在 transform 里；同时 verovio 的 Python 包是 pip 安装的纯 wheel，
  不需要用户另外安装 LilyPond（本机以前也没有装）。
* Verovio 的排版引擎来自 SMuFL/Bravura 家族，视觉上接近 LilyPond 的
  专业排版，而且它的间距本来就是"时值比例 + 最小宽度"，正好符合
  需求 (c) 里"不同拍之间的视觉距离不一致"的假设。
* 最终画面是黑底白线，真正重要的是矢量清晰度和位置精度，Verovio 完胜
  自己手写一个简易排版器。

如果以后想要 LilyPond 的排版，可以再加一个 `LilyPondRenderer`，
只要实现同样的 `NotationLayout` 接口即可；视频模块不需要任何改动。
"""

from __future__ import annotations

import io
import math
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import resvg_py

from .musicxml import NoteEvent, Score

try:  # pragma: no cover - 依赖缺失时给出可读的提示
    import verovio
except Exception:  # pragma: no cover
    verovio = None


class RenderError(RuntimeError):
    pass


DEFAULT_OPTIONS = {
    "breaks": "none",  # 所有小节排在同一行
    "header": "none",
    "footer": "none",
    "svgViewBox": "true",
    "scale": "100",
    "unit": "9",
    "pageMarginTop": "0",
    "pageMarginBottom": "0",
    "pageMarginLeft": "0",
    "pageMarginRight": "0",
    "condense": "none",
    "justifyVertically": "true",
    "mnumInterval": "0",
}


# --------------------------------------------------------------------------- #
# 结果对象
# --------------------------------------------------------------------------- #
@dataclass
class NotationLayout:
    """一次排版的完整结果。所有横坐标都是"内容单位"（1 个五线谱间距 = staff_space）。"""

    svg: str
    crop: tuple[float, float, float, float]  # x0, y0, w, h
    root_tag_end: int
    staff_space: float
    beat_x: list[float]  # 相对 crop.x0，长度 = beat_count + 1
    measure_x: list[tuple[float, float]]
    warnings: list[str] = field(default_factory=list)
    text_width: float = 0.0  # 内容单位下的整条宽度

    # ------------------------------------------------------------------ #
    def scale_for(self, px_per_space: float) -> float:
        return px_per_space / self.staff_space

    def strip_size(self, px_per_space: float) -> tuple[int, int]:
        s = self.scale_for(px_per_space)
        return (
            max(1, int(round(self.crop[2] * s))),
            max(1, int(round(self.crop[3] * s))),
        )

    def beat_x_px(self, px_per_space: float) -> list[float]:
        s = self.scale_for(px_per_space)
        return [x * s for x in self.beat_x]


# --------------------------------------------------------------------------- #
# Verovio
# --------------------------------------------------------------------------- #
def _run_verovio(xml: str, score: Score) -> str:
    if verovio is None:
        raise RenderError(
            "没有找到 verovio。请运行：pip install verovio"
        )
    # 注意：verovio 的"默认资源路径"在子线程里会退回到编译时的临时路径，
    # 因此这里显式指定资源目录（GUI 的排版是在后台线程里跑的）。
    try:
        tk = verovio.toolkit(False)
        data_dir = Path(verovio.__file__).resolve().parent / "data"
        if data_dir.is_dir():
            tk.setResourcePath(str(data_dir))
    except Exception:
        tk = verovio.toolkit()
    opts = dict(DEFAULT_OPTIONS)
    n = max(1, len(score.measures))
    staves = max(1, score.part_count)
    # Verovio 的 pageWidth 上限是 100000；breaks=none 时其实不会换行，
    # 这里只是给一个足够宽的值，避免它按默认 2100 排版。
    opts["pageWidth"] = str(min(100000, max(20000, n * 4000)))
    opts["pageHeight"] = str(max(4000, 1600 * staves))
    try:
        tk.setOptions(opts)
        ok = tk.loadData(xml)
    except Exception as exc:  # pragma: no cover
        raise RenderError(f"Verovio 读入失败：{exc}") from exc
    if not ok:
        raise RenderError("Verovio 无法解析这个 MusicXML 文件。")
    pages = tk.getPageCount()
    if pages < 1:
        raise RenderError("乐谱是空的，Verovio 没有生成任何页面。")
    if pages > 1:
        raise RenderError(
            "乐谱太长，Verovio 被迫分成多页排版。请缩短乐谱或反馈该问题。"
        )
    return tk.renderToSVG(1)


# --------------------------------------------------------------------------- #
# SVG 解析
# --------------------------------------------------------------------------- #
_NUM = r"-?\d+(?:\.\d+)?"
_MEASURE_RE = re.compile(r'<g id="[^"]*" class="measure">')
_STAFF_LINE_RE = re.compile(
    r'<path d="M(' + _NUM + r") (" + _NUM + r") L(" + _NUM + r") (" + _NUM + r')" stroke-width="13"'
)
_NOTEHEAD_RE = re.compile(
    r'class="notehead"[^>]*>\s*<use[^>]*?transform="translate\((' + _NUM + r"),\s*(" + _NUM + r")\)"
)
_REST_RE = re.compile(
    r'<g id="[^"]*" class="rest"[^>]*>\s*<use[^>]*?transform="translate\((' + _NUM + r"),\s*(" + _NUM + r")\)"
)


def _content_size(svg: str) -> tuple[float, float]:
    m = re.search(r'<svg class="definition-scale"[^>]*viewBox="([^"]+)"', svg)
    if not m:
        raise RenderError("Verovio SVG 结构异常（找不到 definition-scale viewBox）")
    parts = [float(v) for v in m.group(1).split()]
    if len(parts) != 4:
        raise RenderError("Verovio SVG 的 viewBox 无法解析")
    return parts[2], parts[3]


def _measure_blocks(svg: str) -> list[str]:
    starts = [m.start() for m in _MEASURE_RE.finditer(svg)]
    if not starts:
        raise RenderError("Verovio SVG 里没有找到小节。")
    out = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else len(svg)
        out.append(svg[s:e])
    return out


def _staff_rect(block: str) -> tuple[float, float] | None:
    xs: list[float] = []
    for m in _STAFF_LINE_RE.finditer(block):
        xs.extend([float(m.group(1)), float(m.group(3))])
    if not xs:
        # 不同 Verovio 版本的线宽可能不同：退化为"本小节所有横线"
        for m in re.finditer(
            r'<path d="M(' + _NUM + r") (" + _NUM + r") L(" + _NUM + r") \2",
            block,
        ):
            xs.extend([float(m.group(1)), float(m.group(3))])
    if not xs:
        return None
    return min(xs), max(xs)


def _staff_space(block: str) -> float | None:
    ys: list[float] = []
    for m in _STAFF_LINE_RE.finditer(block):
        ys.append(float(m.group(2)))
    if len(set(ys)) < 2:
        for m in re.finditer(
            r'<path d="M(' + _NUM + r") (" + _NUM + r") L(" + _NUM + r") \2",
            block,
        ):
            ys.append(float(m.group(2)))
    ys = sorted(set(round(y, 3) for y in ys))
    if len(ys) < 2:
        return None
    diffs = [b - a for a, b in zip(ys, ys[1:]) if b - a > 1]
    if not diffs:
        return None
    return float(np.median(diffs))


def _note_positions(block: str) -> list[float]:
    """按文档顺序返回小节里每个符头 / 休止符的横坐标。和弦的每个音各算一个。"""
    items: list[tuple[int, float]] = []
    for m in _NOTEHEAD_RE.finditer(block):
        items.append((m.start(), float(m.group(1))))
    for m in _REST_RE.finditer(block):
        items.append((m.start(), float(m.group(1))))
    items.sort(key=lambda t: t[0])
    return [x for _, x in items]


# --------------------------------------------------------------------------- #
# 拍点横坐标
# --------------------------------------------------------------------------- #
def _measure_beat_x(
    measure,
    block: str,
    x0: float,
    x1: float,
    warnings: list[str],
) -> list[float]:
    """返回本小节每个拍点的横坐标（小节内第 0..beat_count-1 拍）。"""
    n = measure.beat_count
    beat_len = measure.time_sig.beat_length
    onsets = [k * beat_len for k in range(n)]

    events = [e for e in measure.events if not e.hidden]
    xs = _note_positions(block)

    pairs: list[tuple[float, float]] = []  # (onset, x)
    expected: list[float] = []
    for e in events:
        count = 1 if e.is_rest else max(1, len(e.pitches))
        for _ in range(count):
            expected.append(e.onset_in_measure)

    if expected and len(expected) == len(xs):
        # 文档顺序一一对应
        pairs = list(zip(expected, xs))
    else:
        # 退路 1：把拍点起点和符头按顺序配对
        uniq_onsets = sorted({round(e.onset_in_measure, 6) for e in events})
        uniq_xs: list[float] = []
        for x in sorted(xs):
            if not uniq_xs or x - uniq_xs[-1] > 1e-3:
                uniq_xs.append(x)
        if len(uniq_onsets) == len(uniq_xs) and len(uniq_xs) >= 1:
            pairs = list(zip(uniq_onsets, uniq_xs))
            if len(events) > 1:
                warnings.append(
                    f"第 {measure.number} 小节：音符与小节内位置不能完全一一对应，"
                    "已按顺序对齐。"
                )
        elif uniq_onsets:
            # 退路 2：按时值比例摊开
            pairs = []
            if len(uniq_onsets) == 1:
                ratio = uniq_onsets[0] / max(measure.length, 1e-6)
                pairs = [(uniq_onsets[0], x0 + (x1 - x0) * ratio)]
            else:
                o_min, o_max = uniq_onsets[0], uniq_onsets[-1]
                span = max(o_max - o_min, 1e-6)
                for on in uniq_onsets:
                    pairs.append((on, x0 + (x1 - x0) * (on - o_min) / span))
            warnings.append(
                f"第 {measure.number} 小节：无法定位音符横坐标，已按拍点均匀分布。"
            )

    # 同一个位置（不同声部 / 和弦）取最左的横坐标
    merged: dict[float, float] = {}
    for onset, x in pairs:
        key = round(onset, 6)
        if key not in merged or x < merged[key]:
            merged[key] = x
    ordered = sorted(merged.items())

    # 构造分段线性映射：小节起点 -> 各音 -> 小节终点
    knots_on: list[float] = [0.0]
    if ordered and ordered[0][0] <= 1e-6:
        knots_x: list[float] = [max(x0, ordered[0][1])]
        ordered = ordered[1:]
    else:
        knots_x = [x0]
    last_x = knots_x[0]
    for onset, x in ordered:
        if onset <= knots_on[-1] + 1e-6:
            continue
        x = max(x, last_x)
        knots_on.append(onset)
        knots_x.append(x)
        last_x = x
    end_x = max(x1, last_x)
    knots_on.append(max(measure.length, knots_on[-1] + 1e-6))
    knots_x.append(end_x)

    return [float(np.interp(onset, knots_on, knots_x)) for onset in onsets]


def _build_beat_x(
    score: Score, blocks: list[str], space: float, warnings: list[str]
) -> tuple[list[float], list[tuple[float, float]], float, float]:
    n_measures = min(len(blocks), len(score.measures))
    rects: list[tuple[float, float]] = []
    per_measure: list[list[float]] = []
    for i in range(n_measures):
        rect = _staff_rect(blocks[i])
        if rect is None:
            raise RenderError(f"第 {score.measures[i].number} 小节没有五线谱线。")
        rects.append(rect)
        per_measure.append(
            _measure_beat_x(score.measures[i], blocks[i], rect[0], rect[1], warnings)
        )

    if n_measures < len(score.measures):
        warnings.append("Verovio 排版的小节数少于乐谱小节数，后面的拍点无法定位。")

    start_x = rects[0][0] - 0.25 * space
    end_x = rects[-1][1] + 0.5 * space
    beat_x: list[float] = []
    for xs in per_measure:
        beat_x.extend(xs)
    while len(beat_x) < score.beat_count:
        beat_x.append(end_x)
    beat_x.append(end_x)
    return beat_x, rects, start_x, end_x


# --------------------------------------------------------------------------- #
# SVG 裁剪 / 平铺
# --------------------------------------------------------------------------- #
def _set_attrs(tag: str, attrs: dict[str, str]) -> str:
    for key in attrs:
        tag = re.sub(rf'\s{key}="[^"]*"', "", tag)
    body = tag.rstrip()
    self_closing = body.endswith("/>")
    if self_closing:
        body = body[:-2].rstrip()
    elif body.endswith(">"):
        body = body[:-1].rstrip()
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f"{body}{extra}{'/>' if self_closing else '>'}"


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _rebase(
    svg: str, rect: tuple[float, float, float, float], px: tuple[int, int]
) -> tuple[str, int]:
    """把整条谱面裁剪到 rect（内容坐标），并让根节点按 px 像素输出。"""
    x, y, w, h = rect
    view = f"{_fmt(x)} {_fmt(y)} {_fmt(w)} {_fmt(h)}"
    px_w, px_h = px

    root = re.search(r"<svg\b[^>]*>", svg)
    if not root:
        raise RenderError("SVG 根节点缺失")
    tag = _set_attrs(
        root.group(0),
        {
            "width": str(int(px_w)),
            "height": str(int(px_h)),
            "viewBox": view,
            "preserveAspectRatio": "none",
        },
    )
    svg = svg[: root.start()] + tag + svg[root.end() :]
    root_end = root.start() + len(tag)

    inner = re.search(r'<svg class="definition-scale"[^>]*>', svg)
    if inner:
        itag = _set_attrs(
            inner.group(0),
            {
                "x": "0",
                "y": "0",
                "width": _fmt(w),
                "height": _fmt(h),
                "viewBox": view,
                "preserveAspectRatio": "none",
            },
        )
        svg = svg[: inner.start()] + itag + svg[inner.end() :]
    return svg, root_end


def _with_viewbox(
    svg: str,
    root_tag_end: int,
    rect: tuple[float, float, float, float],
    px: tuple[int, int],
) -> str:
    head = svg[:root_tag_end]
    view = " ".join(_fmt(v) for v in rect)
    head = re.sub(r'viewBox="[^"]*"', f'viewBox="{view}"', head, count=1)
    head = re.sub(r'\swidth="[^"]*"', f' width="{int(px[0])}"', head, count=1)
    head = re.sub(r'\sheight="[^"]*"', f' height="{int(px[1])}"', head, count=1)
    return head + svg[root_tag_end:]


def _render_png(svg: str) -> np.ndarray:
    """按 SVG 根节点自带的 width/height 栅格化，返回 alpha（墨迹强度）数组。"""
    try:
        png = resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True)
    except Exception as exc:  # pragma: no cover
        raise RenderError(f"SVG 栅格化失败：{exc}") from exc
    from PIL import Image

    img = Image.open(io.BytesIO(png)).convert("RGBA")
    return np.asarray(img)[:, :, 3]


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def auto_staff_space(layout: "NotationLayout", rect_height_px: float) -> float:
    """根据播放区高度和谱面高度，选一个能把整条谱面放进去的线距。

    单行五线谱时大约等于播放区高度的 10%，双行大谱表会自动缩小。
    """
    spaces_tall = layout.crop[3] / layout.staff_space
    if spaces_tall <= 0:
        return max(8.0, rect_height_px * 0.10)
    return max(4.0, min(rect_height_px * 0.92 / spaces_tall, rect_height_px * 0.14))


def build_layout(xml: str, score: Score) -> NotationLayout:
    warnings: list[str] = []
    svg = _run_verovio(xml, score)
    content_w, content_h = _content_size(svg)
    blocks = _measure_blocks(svg)

    space = 180.0
    for block in blocks:
        s = _staff_space(block)
        if s:
            space = s
            break

    beat_x_abs, rects, start_x, end_x = _build_beat_x(score, blocks, space, warnings)
    width = max(end_x - start_x, 1.0)

    # 未裁剪的完整谱面（内容坐标），先低分辨率探测一下上下墨迹范围
    probe_space_px = 6.0
    s = probe_space_px / space
    probe_w = max(16, int(round(width * s)))
    probe_h = max(16, int(round(content_h * s)))
    base_svg, _ = _rebase(svg, (start_x, 0.0, width, content_h), (probe_w, probe_h))
    ink = _render_png(base_svg)
    rows = np.where(ink.max(axis=1) > 8)[0]
    if len(rows) == 0:
        raise RenderError("排版的乐谱没有渲染出任何内容。")

    y0 = max(0.0, rows[0] / s - 0.25 * space)
    y1 = min(content_h, (rows[-1] + 1) / s + 0.25 * space)
    if y1 - y0 < space:
        y1 = y0 + space * 4

    crop = (start_x, y0, width, y1 - y0)
    final_svg, root_end = _rebase(
        svg, crop, (max(1, int(round(width))), max(1, int(round(y1 - y0))))
    )
    return NotationLayout(
        svg=final_svg,
        crop=crop,
        root_tag_end=root_end,
        staff_space=space,
        beat_x=[x - start_x for x in beat_x_abs],
        measure_x=[(a - start_x, b - start_x) for a, b in rects],
        warnings=warnings,
        text_width=width,
    )


# --------------------------------------------------------------------------- #
# 栅格条带（按需渲染，LRU 缓存）
# --------------------------------------------------------------------------- #
class StripRaster:
    """把 NotationLayout 变成可滚动取窗口的灰度"墨迹"图。

    不一次性渲染整条（可能有 20 万像素宽），而是按 tile 懒渲染 + LRU 缓存。
    """

    def __init__(
        self,
        layout: NotationLayout,
        px_per_space: float,
        tile_px: int = 2048,
        cache_tiles: int = 10,
    ):
        self.layout = layout
        self.scale = layout.scale_for(px_per_space)  # px / 内容单位
        self.tile_px = int(tile_px)
        self.cache_tiles = int(cache_tiles)
        self.width = max(1, int(round(layout.crop[2] * self.scale)))
        self.height = max(1, int(round(layout.crop[3] * self.scale)))
        self._cache: "OrderedDict[int, np.ndarray]" = OrderedDict()
        self._n_tiles = math.ceil(self.width / self.tile_px)
        self.render_count = 0

    # ------------------------------------------------------------------ #
    def beat_x(self) -> list[float]:
        return [x * self.scale for x in self.layout.beat_x]

    @property
    def length(self) -> float:
        return float(self.width)

    # ------------------------------------------------------------------ #
    def _render_tile(self, index: int) -> np.ndarray:
        left_px = index * self.tile_px
        tile_w = min(self.tile_px, self.width - left_px)
        x0 = self.layout.crop[0] + left_px / self.scale
        w = tile_w / self.scale
        rect = (x0, self.layout.crop[1], w, self.layout.crop[3])
        svg = _with_viewbox(
            self.layout.svg,
            self.layout.root_tag_end,
            rect,
            (tile_w, self.height),
        )
        img = _render_png(svg)
        if img.shape != (self.height, tile_w):
            fixed = np.zeros((self.height, tile_w), dtype=np.uint8)
            h = min(self.height, img.shape[0])
            w2 = min(tile_w, img.shape[1])
            fixed[:h, :w2] = img[:h, :w2]
            img = fixed
        self.render_count += 1
        return img

    def _tile(self, index: int) -> np.ndarray:
        if index in self._cache:
            self._cache.move_to_end(index)
            return self._cache[index]
        img = self._render_tile(index)
        self._cache[index] = img
        while len(self._cache) > self.cache_tiles:
            self._cache.popitem(last=False)
        return img

    # ------------------------------------------------------------------ #
    def _columns(self, x_start: int, count: int) -> np.ndarray:
        buf = np.zeros((self.height, count), dtype=np.uint8)
        if count <= 0:
            return buf
        first = x_start // self.tile_px
        last = (x_start + count - 1) // self.tile_px
        for idx in range(first, last + 1):
            if idx < 0 or idx >= self._n_tiles:
                continue
            tile = self._tile(idx)
            tile_left = idx * self.tile_px
            # 目标区间 [x_start, x_start+count)
            a = max(x_start, tile_left)
            b = min(x_start + count, tile_left + tile.shape[1])
            if b <= a:
                continue
            buf[:, a - x_start : b - x_start] = tile[:, a - tile_left : b - tile_left]
        return buf

    def window(self, left: float, width: int) -> np.ndarray:
        """取 [left, left+width) 像素的墨迹，left 可以是小数（亚像素平移）。"""
        out = np.zeros((self.height, width), dtype=np.uint8)
        if width <= 0:
            return out
        x0 = int(math.floor(left))
        frac = left - x0
        buf = self._columns(x0, width + 1)
        if frac > 1e-4:
            out[:] = np.clip(
                buf[:, :width] * (1.0 - frac) + buf[:, 1 : width + 1] * frac,
                0,
                255,
            ).astype(np.uint8)
        else:
            out[:] = buf[:, :width]
        return out
