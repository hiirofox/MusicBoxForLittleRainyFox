"""MusicXML -> 乐谱模型.

这里不使用 music21，而是写一个小而可控的解析器，原因是我们要**精确控制**
”拍点”的定义（6/8 拍要得到 6 个拍点），并且需要和小节顺序一一对应。

模型只包含做时间轴和视频所需的信息：小节、拍号、拍点、音符事件。
真正的视觉排版交给 render.py 里的 Verovio 完成。
"""

from __future__ import annotations

import io
import math
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

EPS = 1e-6


# --------------------------------------------------------------------------- #
# 数据结构
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TimeSignature:
    beats: int
    beat_type: int

    @property
    def beat_length(self) -> float:
        """一个拍点等于多少个四分音符。"""
        return 4.0 / self.beat_type

    @property
    def measure_length(self) -> float:
        return self.beats * self.beat_length

    def __str__(self) -> str:
        return f"{self.beats}/{self.beat_type}"


DEFAULT_TIME_SIGNATURE = TimeSignature(4, 4)


@dataclass
class NoteEvent:
    """一个发声事件（和弦算作一个事件，带多个音高）。"""

    measure_index: int
    onset_in_measure: float  # 单位：四分音符
    duration: float  # 单位：四分音符
    voice: str
    is_rest: bool
    pitches: tuple[str, ...] = ()
    hidden: bool = False  # print-object="no"
    grace: bool = False

    @property
    def end_in_measure(self) -> float:
        return self.onset_in_measure + self.duration


@dataclass
class Measure:
    index: int
    number: str
    onset: float  # 全曲起点的四分音符数
    length: float
    time_sig: TimeSignature
    implicit: bool = False
    events: list[NoteEvent] = field(default_factory=list)

    @property
    def beat_count(self) -> int:
        """本小节的拍点数（6/8 -> 6，3/4 -> 3）。"""
        if self.length <= EPS:
            return self.time_sig.beats
        n = int(math.floor(self.length / self.time_sig.beat_length + 1e-4))
        return max(1, n)

    def beat_offset(self, beat_in_measure: float) -> float:
        """小节内第 beat_in_measure 拍（从 0 开始）距小节起点的四分音符数。"""
        return beat_in_measure * self.time_sig.beat_length

    @property
    def end(self) -> float:
        return self.onset + self.length


@dataclass
class Score:
    measures: list[Measure]
    title: str = ""
    composer: str = ""
    source: str = ""
    part_count: int = 1
    reference_part: int = 0

    # 由 __post_init__ 填充
    _beat_offsets: list[int] = field(default_factory=list, repr=False)
    _beat_onsets: list[float] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self._rebuild()

    def _rebuild(self) -> None:
        self._beat_offsets = []
        self._beat_onsets = []
        total = 0
        for m in self.measures:
            self._beat_offsets.append(total)
            for k in range(m.beat_count):
                self._beat_onsets.append(m.onset + m.beat_offset(k))
            total += m.beat_count

    # -- 基本查询 ---------------------------------------------------------- #
    @property
    def beat_count(self) -> int:
        return len(self._beat_onsets)

    @property
    def total_quarters(self) -> float:
        if not self.measures:
            return 0.0
        return self.measures[-1].end

    def beat_onset(self, global_beat: int) -> float:
        return self._beat_onsets[global_beat]

    def beat_offsets(self) -> list[int]:
        return list(self._beat_offsets)

    def measure_first_beat(self, measure_index: int) -> int:
        return self._beat_offsets[measure_index]

    def beat_location(self, global_beat: int) -> tuple[int, int]:
        """全局拍点 -> (小节下标, 小节内第几拍，0 开始)。"""
        if global_beat < 0 or global_beat >= self.beat_count:
            raise IndexError(f"拍点 {global_beat} 超出范围 0..{self.beat_count - 1}")
        lo, hi = 0, len(self.measures) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._beat_offsets[mid] <= global_beat:
                lo = mid
            else:
                hi = mid - 1
        return lo, global_beat - self._beat_offsets[lo]

    def global_beat(self, measure_index: int, beat_in_measure: int) -> int:
        return self._beat_offsets[measure_index] + beat_in_measure

    def beat_label(self, global_beat: int) -> str:
        mi, k = self.beat_location(global_beat)
        m = self.measures[mi]
        return f"第{m.number}小节 第{k + 1}拍"

    def beat_label_short(self, global_beat: int) -> str:
        mi, k = self.beat_location(global_beat)
        return f"{self.measures[mi].number}:{k + 1}"

    def quarter_at_beat(self, global_beat: int) -> float:
        return self.beat_onset(global_beat)


# --------------------------------------------------------------------------- #
# 解析
# --------------------------------------------------------------------------- #
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text(node, path: str, default: str | None = None) -> str | None:
    found = node.find(path)
    if found is None or found.text is None:
        return default
    return found.text.strip()


def _int(node, path: str, default: int | None = None) -> int | None:
    raw = _text(node, path)
    if raw is None or raw == "":
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _float(node, path: str, default: float | None = None) -> float | None:
    raw = _text(node, path)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def load_bytes(path: str | Path) -> bytes:
    """读取 .musicxml / .xml / .mxl（压缩包）。"""
    p = Path(path)
    data = p.read_bytes()
    if p.suffix.lower() == ".mxl" or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            container = next((n for n in names if n.endswith("container.xml")), None)
            target = None
            if container:
                try:
                    root = ET.fromstring(zf.read(container))
                    for el in root.iter():
                        if _local(el.tag) == "rootfile":
                            target = el.attrib.get("full-path")
                            break
                except ET.ParseError:
                    target = None
            if not target:
                target = next(
                    (n for n in names if n.lower().endswith((".xml", ".musicxml"))),
                    None,
                )
            if not target:
                raise ValueError("压缩包里没有找到 MusicXML 文件")
            data = zf.read(target)
    return data


@dataclass
class _PartState:
    divisions: float = 1.0
    time_sig: TimeSignature = DEFAULT_TIME_SIGNATURE


def _parse_part(part_el, previous_sig: TimeSignature, reference: bool) -> list[Measure]:
    state = _PartState(time_sig=previous_sig)
    measures: list[Measure] = []
    absolute_onset = 0.0

    for mi, meas_el in enumerate(
        el for el in part_el if _local(el.tag) == "measure"
    ):
        number = meas_el.attrib.get("number", str(mi + 1))
        implicit = meas_el.attrib.get("implicit", "no") in ("yes", "true", "1")

        cursor = 0.0  # 当前写入位置（四分音符，相对小节起点）
        last_onset = 0.0
        last_duration = 0.0
        events: list[NoteEvent] = []
        content_end = 0.0
        sig = state.time_sig

        for el in meas_el:
            tag = _local(el.tag)

            if tag == "attributes":
                div = _float(el, "divisions")
                if div and div > 0:
                    state.divisions = div
                time_el = el.find("time")
                if time_el is not None:
                    raw_beats = _text(time_el, "beats") or ""
                    beat_type = _int(time_el, "beat-type")
                    beats: int | None
                    if "+" in raw_beats:  # 复合拍号（3+3/8）
                        try:
                            beats = sum(int(x) for x in raw_beats.split("+"))
                        except ValueError:
                            beats = None
                    else:
                        beats = _int(time_el, "beats")
                    if beats and beat_type:
                        sig = TimeSignature(int(beats), int(beat_type))
                state.time_sig = sig

            elif tag == "note":
                is_grace = el.find("grace") is not None
                is_chord = el.find("chord") is not None
                is_cue = el.find("cue") is not None
                hidden = el.attrib.get("print-object", "yes") in ("no", "false", "0")
                dur_div = _float(el, "duration", 0.0) or 0.0
                duration = dur_div / state.divisions
                if is_grace:
                    duration = 0.0

                if is_chord:
                    onset = last_onset
                    # 和弦音不推进 cursor；把音高并入上一个事件
                    if events:
                        previous = events[-1]
                        pitch = _pitch(el)
                        if pitch:
                            previous.pitches = previous.pitches + (pitch,)
                        previous.hidden = previous.hidden and hidden
                    continue

                onset = cursor
                if is_cue:
                    # cue 音不占时间，直接跳过
                    continue

                is_rest = el.find("rest") is not None
                pitch = None if is_rest else _pitch(el)
                ev = NoteEvent(
                    measure_index=mi,
                    onset_in_measure=onset,
                    duration=duration,
                    voice=_text(el, "voice", "1") or "1",
                    is_rest=is_rest,
                    pitches=(pitch,) if pitch else (),
                    hidden=hidden,
                    grace=is_grace,
                )
                events.append(ev)

                last_onset = onset
                last_duration = duration
                if not is_grace:
                    cursor = onset + duration
                    content_end = max(content_end, cursor)

            elif tag == "backup":
                dur = (_float(el, "duration", 0.0) or 0.0) / state.divisions
                cursor = max(0.0, cursor - dur)

            elif tag == "forward":
                dur = (_float(el, "duration", 0.0) or 0.0) / state.divisions
                cursor += dur
                content_end = max(content_end, cursor)

        nominal = sig.measure_length
        if implicit:
            length = content_end if content_end > EPS else nominal
        elif mi == 0 and content_end > EPS and content_end < nominal - 1e-3:
            # 开头的弱起小节
            length = content_end
        else:
            length = nominal
            if content_end > nominal + 1e-3:
                # 超出拍号的小节（散板 / 变拍子写法），以实际内容为准
                length = content_end

        measures.append(
            Measure(
                index=mi,
                number=number,
                onset=absolute_onset,
                length=length,
                time_sig=sig,
                implicit=implicit,
                events=events,
            )
        )
        absolute_onset += length

    return measures


def _pitch(note_el) -> str | None:
    p = note_el.find("pitch")
    if p is None:
        return None
    step = _text(p, "step", "") or ""
    octave = _text(p, "octave", "") or ""
    alter = _int(p, "alter", 0) or 0
    accidental = note_el.find("accidental")
    acc_text = (accidental.text or "").strip() if accidental is not None else ""
    suffix = {2: "##", 1: "#", 0: "", -1: "b", -2: "bb"}.get(alter, str(alter))
    if not suffix and acc_text in ("sharp", "flat", "natural", "double-sharp"):
        suffix = {"sharp": "#", "flat": "b", "natural": "", "double-sharp": "##"}[acc_text]
    return f"{step}{suffix}{octave}"


def parse_string(xml: str | bytes, source: str = "", reference_part: int = 0) -> Score:
    if isinstance(xml, str):
        data = xml.encode("utf-8")
    else:
        data = xml
    root = ET.fromstring(data)
    if _local(root.tag) not in ("score-partwise", "score-timewise"):
        raise ValueError("不是 MusicXML 文件（根节点应为 score-partwise）")
    if _local(root.tag) == "score-timewise":
        raise ValueError("暂不支持 score-timewise 格式，请导出为 score-partwise")

    title = ""
    composer = ""
    work_title = root.find("work/work-title")
    if work_title is not None and work_title.text:
        title = work_title.text.strip()
    movement = _text(root, "movement-title")
    if movement:
        title = movement
    for creator in root.findall("identification/creator"):
        if creator.attrib.get("type") == "composer" and creator.text:
            composer = creator.text.strip()
            break

    part_els = [el for el in root if _local(el.tag) == "part"]
    if not part_els:
        raise ValueError("MusicXML 里没有 <part>")
    reference_part = max(0, min(reference_part, len(part_els) - 1))
    ref_measures = _parse_part(part_els[reference_part], DEFAULT_TIME_SIGNATURE, True)
    if not ref_measures:
        raise ValueError("乐谱里没有小节")

    # 其它声部只用来补事件（可选），保证时间结构与参考声部一致
    all_measures = ref_measures
    if len(part_els) > 1:
        for pi, part_el in enumerate(part_els):
            if pi == reference_part:
                continue
            try:
                other = _parse_part(part_el, DEFAULT_TIME_SIGNATURE, False)
            except Exception:
                continue
            for i, om in enumerate(other):
                if i >= len(all_measures):
                    break
                base = all_measures[i].onset
                for ev in om.events:
                    ev.measure_index = i
                    all_measures[i].events.append(ev)

    return Score(
        measures=all_measures,
        title=title,
        composer=composer,
        source=source,
        part_count=len(part_els),
        reference_part=reference_part,
    )


def load(path: str | Path, reference_part: int = 0) -> Score:
    p = Path(path)
    return parse_string(load_bytes(p), source=str(p), reference_part=reference_part)


def measure_at_quarter(score: Score, quarter: float) -> int:
    for m in reversed(score.measures):
        if quarter >= m.onset - EPS:
            return m.index
    return 0
