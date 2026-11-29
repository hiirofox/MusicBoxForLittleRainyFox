"""音频探测：读取 .mp3 / .wav（以及 ffmpeg 能解码的其它格式）的时长。"""

from __future__ import annotations

import re
import subprocess
import wave
from pathlib import Path

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


class AudioError(RuntimeError):
    pass


def ffmpeg_exe() -> str:
    """优先使用 imageio-ffmpeg 自带的 ffmpeg，其次使用系统 PATH 里的。"""
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    return "ffmpeg"


def _probe_with_ffmpeg(path: Path) -> float | None:
    exe = ffmpeg_exe()
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stderr or "") + (proc.stdout or "")
    hits = _DURATION_RE.findall(text)
    if not hits:
        return None
    h, m, s = hits[-1]
    return int(h) * 3600 + int(m) * 60 + float(s)


def _probe_wav(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
            if rate:
                return frames / float(rate)
    except Exception:
        return None
    return None


def _probe_mutagen(path: Path) -> float | None:
    try:
        from mutagen import File as MutagenFile
    except Exception:
        return None
    try:
        f = MutagenFile(str(path))
        if f is not None and f.info is not None and f.info.length:
            return float(f.info.length)
    except Exception:
        return None
    return None


def probe_duration(path: str | Path) -> float:
    p = Path(path)
    if not p.exists():
        raise AudioError(f"音频文件不存在：{p}")
    if p.stat().st_size == 0:
        raise AudioError(f"音频文件是空的：{p}")

    suffix = p.suffix.lower()
    if suffix == ".wav":
        duration = _probe_wav(p) or _probe_with_ffmpeg(p)
    else:
        duration = _probe_with_ffmpeg(p) or _probe_mutagen(p)

    if not duration or duration <= 0:
        raise AudioError(
            f"无法读取音频时长：{p}（请确认文件未损坏，或安装 ffmpeg）"
        )
    return float(duration)
