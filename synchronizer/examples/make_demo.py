"""生成演示用的 MusicXML + WAV（点击轨 + 和弦垫）。

用法：
    python examples/make_demo.py
输出：
    examples/demo.musicxml
    examples/demo.wav
    examples/demo.svproj
"""

from __future__ import annotations

import math
import random
import struct
import sys
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
DIV = 88  # 每四分音符 88 divisions，32 分音符 = 11，11 连音刚好整除
TYPE_DUR = {
    "whole": 352,
    "half": 176,
    "quarter": 88,
    "eighth": 44,
    "16th": 22,
    "32nd": 11,
}
SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


class ScoreBuilder:
    def __init__(self):
        self.parts: list[str] = []
        self.measures = 0

    # ------------------------------------------------------------------ #
    def measure(self, sig: tuple[int, int], body: str, number: int | None = None):
        self.measures += 1
        n = number if number is not None else self.measures
        attrs = ""
        if sig != getattr(self, "_last_sig", None):
            attrs = (
                f"<attributes><divisions>{DIV}</divisions>"
                f"<time><beats>{sig[0]}</beats><beat-type>{sig[1]}</beat-type></time></attributes>"
            )
            self._last_sig = sig
        self.parts.append(f'<measure number="{n}">{attrs}{body}</measure>')

    def build(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
            '"http://www.musicxml.org/dtds/partwise.dtd">'
            '<score-partwise version="4.0">'
            "<work><work-title>滚动五线谱演示曲</work-title></work>"
            '<identification><creator type="composer">scorevid demo</creator></identification>'
            '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
            '<part id="P1">' + "".join(self.parts) + "</part></score-partwise>"
        )


def note(
    step: str,
    octave: int,
    typ: str,
    *,
    dots: int = 0,
    alter: int = 0,
    chord: bool = False,
    rest: bool = False,
    tuplet: tuple[int, int] | None = None,
    tie: str | None = None,
    voice: int = 1,
) -> str:
    base = TYPE_DUR[typ]
    dur = base
    for _ in range(dots):
        dur += base // (2 ** (_ + 1))
    if tuplet is not None:
        actual, normal = tuplet
        dur = int(round(dur * normal / actual))
    out = ["<note>"]
    if chord:
        out.append("<chord/>")
    if rest:
        out.append("<rest/>")
    else:
        out.append("<pitch>")
        out.append(f"<step>{step}</step>")
        if alter:
            out.append(f"<alter>{alter}</alter>")
        out.append(f"<octave>{octave}</octave>")
        out.append("</pitch>")
    out.append(f"<duration>{dur}</duration>")
    if tie:
        out.append(f'<tie type="{tie}"/>')
    out.append(f"<voice>{voice}</voice>")
    out.append(f"<type>{typ}</type>")
    for _ in range(dots):
        out.append("<dot/>")
    if alter:
        out.append("<accidental>sharp</accidental>")
    if tuplet is not None:
        actual, normal = tuplet
        out.append(
            f"<time-modification><actual-notes>{actual}</actual-notes>"
            f"<normal-notes>{normal}</normal-notes></time-modification>"
        )
    if tie:
        out.append(f'<notations><tied type="{tie}"/></notations>')
    out.append("</note>")
    return "".join(out)


def pitch_walk(rng: random.Random, step: int, scale: list[int]) -> tuple[str, int, int]:
    step = max(0, min(len(scale) - 1, step))
    midi = scale[step]
    names = ["C", "C", "D", "D", "E", "F", "F", "G", "G", "A", "A", "B"]
    pitch_class = midi % 12
    step_name = names[pitch_class]
    alter = 1 if step_name in ("C", "D", "F", "G", "A") and pitch_class in (1, 3, 6, 8, 10) else 0
    octave = midi // 12 - 1
    return step_name, octave, alter


def make_musicxml() -> str:
    rng = random.Random(20240517)
    scale = [60, 62, 64, 65, 67, 69, 71, 72, 74, 76, 77, 79, 81, 83, 84]
    b = ScoreBuilder()
    pos = 5

    # 1-8: 4/4，各种时值混合
    for m in range(8):
        body = ""
        for beat in range(4):
            choice = rng.random()
            if choice < 0.34:
                pos += rng.choice([-2, -1, 1, 2])
                s, o, a = pitch_walk(rng, pos, scale)
                if rng.random() < 0.25:
                    body += note(s, o, "quarter", alter=a)
                    s2, o2, _ = pitch_walk(rng, pos - 3, scale)
                    body += note(s2, o2, "quarter", chord=True)
                else:
                    body += note(s, o, "quarter", alter=a)
            elif choice < 0.68:
                for _ in range(2):
                    pos += rng.choice([-1, 0, 1])
                    s, o, a = pitch_walk(rng, pos, scale)
                    body += note(s, o, "eighth", alter=a)
            elif choice < 0.92:
                for _ in range(4):
                    pos += rng.choice([-1, 0, 1, 1])
                    s, o, a = pitch_walk(rng, pos, scale)
                    body += note(s, o, "16th", alter=a)
            else:
                body += note("C", 4, "quarter", rest=True)
        b.measure((4, 4), body)

    # 9-16: 6/8，流动的八分音符
    pos = 6
    for m in range(8):
        body = ""
        for k in range(2):
            roll = rng.random()
            if roll < 0.18:
                body += note("C", 4, "quarter", rest=True, dots=1)
                continue
            if roll < 0.6:
                s, o, a = pitch_walk(rng, pos, scale)
                body += note(s, o, "quarter", alter=a, dots=1)
                pos += rng.choice([-1, 0, 1])
            else:
                for _ in range(3):
                    s, o, a = pitch_walk(rng, pos, scale)
                    body += note(s, o, "eighth", alter=a)
                    pos += rng.choice([-1, 0, 1])
        b.measure((6, 8), body)

    # 17-20: 3/4，其中第 18 小节有一个 11 连音（视觉上会明显变宽）
    pos = 7
    for m in range(4):
        body = ""
        if m == 1:
            s, o, a = pitch_walk(rng, pos + 1, scale)
            body += note(s, o, "quarter", alter=a)
            for k in range(11):
                pos += 1 if k < 6 else -1
                s, o, a = pitch_walk(rng, pos, scale)
                body += note(s, o, "32nd", tuplet=(11, 8), alter=a)
            s, o, a = pitch_walk(rng, pos - 1, scale)
            body += note(s, o, "quarter", alter=a)
        else:
            for k in range(3):
                pos += rng.choice([-1, 1])
                s, o, a = pitch_walk(rng, pos, scale)
                body += note(s, o, "quarter", alter=a)
        b.measure((3, 4), body)

    # 21-24: 4/4，柱式和弦 + 长音
    pos = 8
    for m in range(4):
        body = ""
        s, o, a = pitch_walk(rng, pos, scale)
        s2, o2, _ = pitch_walk(rng, pos - 2, scale)
        s3, o3, _ = pitch_walk(rng, pos - 4, scale)
        body += note(s, o, "half", alter=a)
        body += note(s2, o2, "half", chord=True, alter=a)
        body += note(s3, o3, "half", chord=True)
        body += note("C", 4, "half", rest=True)
        b.measure((4, 4), body)
        pos += 1

    return b.build()


# --------------------------------------------------------------------------- #
# 音频：点击轨 + 和弦垫
# --------------------------------------------------------------------------- #
def midi_to_freq(midi: int) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def make_wav(xml_path: Path, out_path: Path, bpm: float = 120.0) -> float:
    from scorevid import musicxml

    score = musicxml.load(xml_path)
    sr = 44100
    quarter = 60.0 / bpm
    duration = score.total_quarters * quarter + 1.5
    n = int(duration * sr)
    buf = [0.0] * n

    # 和弦垫：每小节一个三和弦
    chords = [(60, 64, 67), (57, 60, 64), (53, 57, 60), (55, 59, 62)]
    for i, m in enumerate(score.measures):
        start = int(m.onset * quarter * sr)
        end = int((m.onset + m.length) * quarter * sr)
        chord = chords[i % len(chords)]
        for midi in chord:
            f = midi_to_freq(midi)
            for k in range(start, min(end, n)):
                t = (k - start) / sr
                env = min(1.0, t / 0.05) * math.exp(-t * 0.35) * 0.09
                buf[k] += env * math.sin(2 * math.pi * f * t)

    # 点击
    for beat in range(score.beat_count):
        q = score.beat_onset(beat)
        start = int(q * quarter * sr)
        mi, k = score.beat_location(beat)
        accent = 1.0 if k == 0 else (0.55 if score.measures[mi].time_sig.beats % 3 == 0 and k == 3 else 0.35)
        for d in range(int(0.035 * sr)):
            if start + d >= n:
                break
            t = d / sr
            env = math.exp(-t * 90) * accent * 0.5
            buf[start + d] += env * math.sin(2 * math.pi * (1760 if k == 0 else 1320) * t)

    peak = max(1e-9, max(abs(x) for x in buf))
    gain = 0.85 / peak
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = bytearray()
        for x in buf:
            v = int(max(-1.0, min(1.0, x * gain)) * 32767)
            frames += struct.pack("<h", v)
        w.writeframes(bytes(frames))
    return duration


def main():
    xml = make_musicxml()
    xml_path = HERE / "demo.musicxml"
    xml_path.write_text(xml, encoding="utf-8")
    print("wrote", xml_path)

    duration = make_wav(xml_path, HERE / "demo.wav")
    print(f"wrote {HERE / 'demo.wav'} ({duration:.2f}s)")

    # 生成一个带锚点的工程
    from scorevid import musicxml
    from scorevid.project import Project
    from scorevid.timeline import Anchor

    score = musicxml.load(xml_path)
    quarter = 0.5
    anchors = []
    for beat in range(0, score.beat_count, 8):
        t = score.beat_onset(beat) * quarter + 0.35  # 假装音频比谱面晚 0.35 秒
        anchors.append(Anchor(beat=beat, time=t))
    last_beat = score.beat_count - 1
    anchors.append(Anchor(beat=last_beat, time=score.beat_onset(last_beat) * quarter + 0.35))
    proj = Project(
        score_path=str(xml_path),
        audio_path=str(HERE / "demo.wav"),
        audio_duration=duration,
        anchors=anchors,
        title="滚动五线谱演示曲",
    )
    proj.save(HERE / "demo.svproj")
    print("wrote", HERE / "demo.svproj")


if __name__ == "__main__":
    main()
