"""视频合成：把一条超长五线谱按 x(t) 逐帧滚动，并混入音频。

画面规则（对应需求 (d)）：
    - 4:3 画布，纯黑背景；
    - 上方 1/2（或 3/5）是乐谱播放区，当前时间位置固定在该矩形水平中央；
    - 还没播放的部分是白色，越过中轴线后变成灰色并继续向左移出画面。

合成思路：整条五线谱被光栅化成”墨迹强度图”（uint8，1 表示有音符）。
每一帧只需要取一个窗口，再用”按列着色的 tint”乘一下：
    左半部分乘灰色，右半部分乘白色。
因此每帧的计算量只有一个窗口的乘法，非常快。
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from .audio import ffmpeg_exe
from .motion import MotionMap


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
@dataclass
class VideoConfig:
    width: int = 1440
    height: int = 1080
    fps: int = 30
    staff_portion: float = 0.5  # 乐谱区占画面上方多少：0.5 = 上 1/2，0.6 = 上 3/5
    staff_space_px: float | None = None  # 五线谱线距（像素）；None = 自动
    background: tuple[int, int, int] = (0, 0, 0)
    foreground: tuple[int, int, int] = (245, 245, 245)
    played: tuple[int, int, int] = (120, 120, 120)
    fade_px: float = 3.0  # 中轴线处白 -> 灰的过渡宽度
    crf: int = 18
    preset: str = "medium"
    audio_bitrate: str = "192k"

    @property
    def staff_rect_height(self) -> int:
        return int(round(self.height * self.staff_portion))


class Playfield(Protocol):
    """可滚动的一维”墨迹”图像。"""

    @property
    def height(self) -> int: ...

    @property
    def length(self) -> float: ...

    def window(self, left: float, width: int) -> np.ndarray: ...


# --------------------------------------------------------------------------- #
# 方便测试 / 预览的内存版 playfield
# --------------------------------------------------------------------------- #
class ArrayPlayfield:
    """把一张 (h, w) 的 uint8 墨迹图当作可滚动的 playfield。"""

    def __init__(self, ink: np.ndarray):
        if ink.ndim != 2:
            raise ValueError("ink 必须是二维数组")
        self._ink = np.ascontiguousarray(ink, dtype=np.uint8)
        self._h, self._w = self._ink.shape

    @property
    def height(self) -> int:
        return self._h

    @property
    def length(self) -> float:
        return float(self._w)

    def window(self, left: float, width: int) -> np.ndarray:
        out = np.zeros((self._h, width), dtype=np.uint8)
        x0 = int(np.floor(left))
        frac = left - x0
        # 需要 width+1 列来做亚像素插值
        src = np.zeros((self._h, width + 1), dtype=np.float32)
        for k in range(width + 1):
            col = x0 + k
            if 0 <= col < self._w:
                src[:, k] = self._ink[:, col]
        if frac > 1e-6:
            out[:] = np.clip(
                src[:, 0:width] * (1.0 - frac) + src[:, 1 : width + 1] * frac, 0, 255
            ).astype(np.uint8)
        else:
            out[:] = src[:, 0:width].astype(np.uint8)
        return out


# --------------------------------------------------------------------------- #
# 合成器
# --------------------------------------------------------------------------- #
class FrameComposer:
    def __init__(self, playfield: Playfield, motion: MotionMap, cfg: VideoConfig):
        self.playfield = playfield
        self.motion = motion
        self.cfg = cfg
        self.rect_h = cfg.staff_rect_height
        self.playhead = cfg.width / 2.0

        ink_h = playfield.height
        self.ink_top = max(0, (self.rect_h - ink_h) // 2)
        self.ink_h = min(ink_h, self.rect_h)
        self.src_top = max(0, (ink_h - self.rect_h) // 2)

        # 每列的着色（白 / 灰），在中轴线附近做一点点过渡
        cols = np.arange(cfg.width, dtype=np.float32)
        fg = np.array(cfg.foreground, dtype=np.float32)
        played = np.array(cfg.played, dtype=np.float32)
        fade = max(cfg.fade_px, 0.0)
        if fade > 0:
            alpha = np.clip((cols - (self.playhead - fade / 2)) / fade, 0.0, 1.0)
        else:
            alpha = (cols >= self.playhead).astype(np.float32)
        self._tint = played[None, :] * (1 - alpha[:, None]) + fg[None, :] * alpha[:, None]
        self._tint = self._tint.astype(np.float32)  # (W, 3)

        self._canvas = np.zeros((cfg.height, cfg.width, 3), dtype=np.uint8)
        self._canvas[:] = np.array(cfg.background, dtype=np.uint8)

    # ------------------------------------------------------------------ #
    def compose(self, t: float) -> np.ndarray:
        cfg = self.cfg
        cx = self.motion.x(t)
        if cx > self.playfield.length + self.playhead:
            ink = np.zeros((self.ink_h, cfg.width), dtype=np.uint8)
        else:
            left = cx - self.playhead
            ink = self.playfield.window(left, cfg.width)
            if self.ink_h != ink.shape[0] or self.src_top:
                ink = ink[self.src_top : self.src_top + self.ink_h, :]

        region = self._canvas[
            self.ink_top : self.ink_top + self.ink_h, :, :
        ]
        inkf = ink.astype(np.float32) * (1.0 / 255.0)
        np.clip(
            inkf[:, :, None] * self._tint[None, :, :],
            0,
            255,
            out=region,
            casting="unsafe",
        )
        return self._canvas


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
class RenderCancelled(RuntimeError):
    pass


def render_video(
    playfield: Playfield,
    motion: MotionMap,
    out_path: str | Path,
    cfg: VideoConfig | None = None,
    audio_path: str | Path | None = None,
    duration: float | None = None,
    progress: Callable[[int, int], None] | None = None,
    start: float = 0.0,
    end: float | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    cfg = cfg or VideoConfig()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    total_time = duration if duration is not None else motion.duration
    end = total_time if end is None else min(end, total_time)
    start = max(0.0, start)
    total_frames = max(1, int(round((end - start) * cfg.fps)))

    composer = FrameComposer(playfield, motion, cfg)

    cmd: list[str] = [
        ffmpeg_exe(),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{cfg.width}x{cfg.height}",
        "-r",
        str(cfg.fps),
        "-i",
        "-",
    ]
    if audio_path is not None:
        cmd += ["-ss", f"{start:.6f}", "-i", str(audio_path)]
    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        cfg.preset,
        "-crf",
        str(cfg.crf),
        "-pix_fmt",
        "yuv420p",
    ]
    if audio_path is not None:
        cmd += ["-c:a", "aac", "-b:a", cfg.audio_bitrate, "-shortest"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(out)]

    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err)
        assert proc.stdin is not None
        cancelled = False
        try:
            for i in range(total_frames):
                if should_cancel is not None and should_cancel():
                    cancelled = True
                    break
                t = start + i / cfg.fps
                frame = composer.compose(t)
                proc.stdin.write(frame.tobytes())
                if progress is not None and (i % 5 == 0 or i == total_frames - 1):
                    progress(i + 1, total_frames)
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if cancelled:
            proc.kill()
            proc.wait()
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderCancelled("已取消视频导出。")
        code = proc.wait()
        if code != 0:
            err.seek(0)
            message = err.read().decode("utf-8", "replace")
            raise RuntimeError(f"ffmpeg 编码失败（退出码 {code}）：\n{message}")
    return out


def save_preview_png(
    playfield: Playfield,
    motion: MotionMap,
    t: float,
    out_path: str | Path,
    cfg: VideoConfig | None = None,
) -> Path:
    from PIL import Image

    cfg = cfg or VideoConfig()
    composer = FrameComposer(playfield, motion, cfg)
    frame = composer.compose(t).copy()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(frame).save(out)
    return out
