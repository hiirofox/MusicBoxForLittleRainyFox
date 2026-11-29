import numpy as np
import pytest
from pathlib import Path

from scorevid import musicxml
from scorevid.motion import MotionError, build_motion
from scorevid.timeutil import format_time, parse_time
from scorevid.timeline import Anchor, Timeline

SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <work><work-title>Test</work-title></work>
  <identification><creator type="composer">Someone</creator></identification>
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
      </attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><type>quarter</type></note>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>4</duration><type>quarter</type></note>
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>8</duration><type>half</type></note>
    </measure>
    <measure number="2">
      <attributes><time><beats>6</beats><beat-type>8</beat-type></time></attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>2</duration><type>eighth</type></note>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>2</duration><type>eighth</type></note>
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>2</duration><type>eighth</type></note>
      <note><pitch><step>F</step><octave>5</octave></pitch><duration>2</duration><type>eighth</type></note>
      <note><pitch><step>G</step><octave>5</octave></pitch><duration>2</duration><type>eighth</type></note>
      <note><pitch><step>A</step><octave>5</octave></pitch><duration>2</duration><type>eighth</type></note>
    </measure>
    <measure number="3">
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>12</duration><type>half</type><dot/></note>
    </measure>
    <measure number="4">
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration><type>half</type></note>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>8</duration><type>half</type><chord/></note>
      <note><rest/><duration>4</duration><type>quarter</type></note>
      <backup><duration>12</duration></backup>
      <note><pitch><step>G</step><octave>3</octave></pitch><duration>4</duration><type>quarter</type></note>
      <note><pitch><step>A</step><octave>3</octave></pitch><duration>4</duration><type>quarter</type></note>
      <note><rest/><duration>4</duration><type>quarter</type></note>
    </measure>
  </part>
</score-partwise>
"""


def test_parse_structure():
    score = musicxml.parse_string(SAMPLE)
    assert len(score.measures) == 4
    assert score.title == "Test"
    assert score.measures[0].time_sig.beats == 4
    assert score.measures[0].beat_count == 4
    # 6/8 -> 6 个拍点
    assert score.measures[1].beat_count == 6
    assert score.beat_count == 4 + 6 + 6 + 6
    assert score.total_quarters == pytest.approx(13.0)


def test_chord_and_voices():
    score = musicxml.parse_string(SAMPLE)
    last = score.measures[3]
    # 和弦被合并成一个事件
    chords = [e for e in last.events if len(e.pitches) == 2]
    assert len(chords) == 1
    assert chords[0].onset_in_measure == 0
    # backup 之后第二声部从小节起点开始
    second = [e for e in last.events if e.voice == "1" and e.onset_in_measure == 0]
    assert second


def test_beat_labels():
    score = musicxml.parse_string(SAMPLE)
    assert score.beat_label(0) == "第1小节 第1拍"
    assert score.beat_label(5) == "第2小节 第2拍"
    idx = score.global_beat(2, 3)
    assert score.beat_location(idx) == (2, 3)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("6:45.365", 405.365),
        ("6:45", 405.0),
        ("405.365", 405.365),
        ("1:02:03.5", 3723.5),
        (" 0:00.000 ", 0.0),
    ],
)
def test_parse_time(text, expected):
    assert parse_time(text) == pytest.approx(expected)


def test_format_time():
    assert format_time(405.365) == "6:45.365"
    assert format_time(0) == "0:00.000"
    assert format_time(3723.5) == "1:02:03.500"


def _timeline(**kw):
    score = musicxml.parse_string(SAMPLE)
    return score, Timeline(score=score, **kw)


def test_validation_ok():
    score, tl = _timeline(
        anchors=[Anchor(0, 1.0), Anchor(20, 10.0)], audio_duration=30.0
    )
    assert tl.errors() == []


def test_validation_non_increasing():
    score, tl = _timeline(
        anchors=[Anchor(0, 5.0), Anchor(20, 5.0)], audio_duration=30.0
    )
    errs = tl.errors()
    assert errs and "递增" in errs[0].message


def test_validation_out_of_range():
    score, tl = _timeline(
        anchors=[Anchor(0, 1.0), Anchor(20, 40.0)], audio_duration=30.0
    )
    errs = tl.errors()
    assert errs and "不在音频时长" in errs[0].message


def test_validation_duplicate_beat():
    score, tl = _timeline(
        anchors=[Anchor(0, 1.0), Anchor(0, 2.0), Anchor(20, 10.0)],
        audio_duration=30.0,
    )
    assert any("重复" in e.message for e in tl.errors())


# --------------------------------------------------------------------------- #
# 速度曲线
# --------------------------------------------------------------------------- #
def _score_with_beats(n_measures=40):
    measures = []
    for i in range(n_measures):
        measures.append(
            musicxml.Measure(
                index=i,
                number=str(i + 1),
                onset=i * 4.0,
                length=4.0,
                time_sig=musicxml.TimeSignature(4, 4),
            )
        )
    return musicxml.Score(measures=measures)


def _beat_x(score, widths):
    xs = [0.0]
    for i in range(score.beat_count):
        xs.append(xs[-1] + widths[i % len(widths)])
    return xs


def test_motion_hits_anchors_exactly():
    score = _score_with_beats(40)  # 160 拍
    widths = [90, 240, 140, 300, 60, 180]
    bx = _beat_x(score, widths)
    tl = Timeline(
        score=score,
        anchors=[Anchor(10, 2.0), Anchor(60, 20.0), Anchor(140, 30.0)],
        audio_duration=30.0,
    )
    motion = build_motion(score, bx, tl, duration=30.0)
    for beat, t in [(10, 2.0), (60, 20.0), (140, 30.0)]:
        assert motion.x(t) == pytest.approx(bx[beat], abs=1e-6)

    # 中间拍点：锚点之间按拍数线性分配时间
    assert motion.knots and any(abs(k.beat - 35) < 1e-9 for k in motion.knots)
    t35 = next(k.time for k in motion.knots if abs(k.beat - 35) < 1e-9)
    assert t35 == pytest.approx(2.0 + 25 * (18.0 / 50.0), abs=1e-9)


def test_motion_is_monotone_and_smooth():
    score = _score_with_beats(40)
    bx = _beat_x(score, [90, 240, 140, 300, 60, 180])
    tl = Timeline(
        score=score,
        anchors=[Anchor(10, 2.0), Anchor(60, 20.0), Anchor(140, 30.0)],
        audio_duration=30.0,
    )
    motion = build_motion(score, bx, tl, duration=30.0)
    ts = np.linspace(0, 30, 3000)
    xs = np.array([motion.x(t) for t in ts])
    assert np.all(np.diff(xs) >= -1e-6)
    # 速度连续（C1）：锚点两侧的导数几乎相等
    for t in (2.0, 20.0, 30.0):
        left = motion.speed(t - 1e-5)
        right = motion.speed(t + 1e-5)
        assert left == pytest.approx(right, rel=1e-3, abs=1e-3)


def test_motion_rejects_bad_times():
    score = _score_with_beats(10)
    bx = _beat_x(score, [100])
    tl = Timeline(score=score, anchors=[Anchor(10, 5.0), Anchor(20, 4.0)])
    with pytest.raises(MotionError):
        build_motion(score, bx, tl, duration=30.0)


def test_motion_audio_start_mode():
    score = _score_with_beats(10)
    bx = _beat_x(score, [100])
    tl = Timeline(
        score=score,
        anchors=[Anchor(8, 4.0), Anchor(16, 8.0)],
        audio_duration=20.0,
        start_mode="audio_start",
    )
    motion = build_motion(score, bx, tl, duration=20.0)
    assert motion.x(0.0) == pytest.approx(bx[0], abs=1e-6)
    # 第 8 拍正好在 4 秒
    assert motion.x(4.0) == pytest.approx(bx[8], abs=1e-6)


def test_project_roundtrip(tmp_path):
    from scorevid.project import Project
    from scorevid.render_video import VideoConfig

    path = tmp_path / "proj.svproj"
    proj = Project(
        score_path=str(tmp_path / "a.musicxml"),
        audio_path=str(tmp_path / "a.wav"),
        audio_duration=12.5,
        anchors=[Anchor(0, 0.0), Anchor(10, 4.5, "备注")],
        start_mode="audio_start",
        end_mode="audio_end",
        video=VideoConfig(width=1280, height=960, fps=24, staff_portion=0.6),
    )
    proj.save(path)
    loaded = Project.load(path)
    assert loaded.audio_duration == pytest.approx(12.5)
    assert loaded.start_mode == "audio_start"
    assert loaded.end_mode == "audio_end"
    assert len(loaded.anchors) == 2
    assert loaded.anchors[1].time == pytest.approx(4.5)
    assert loaded.anchors[1].note == "备注"
    assert loaded.video.width == 1280
    assert loaded.video.staff_portion == pytest.approx(0.6)
    assert loaded.score_path.endswith("a.musicxml")
    assert Path(loaded.score_path).is_absolute()
