"""时间字符串的解析与格式化。

软件内部一律使用”秒（float）”存储时间轴数字，显示时用 m:ss.mmm。
用户可以输入：

    405.365          纯秒数
    6:45.365         分:秒.毫秒（你例子里的 6 分 45 秒 365）
    6:45
    1:02:03.5        时:分:秒
"""

from __future__ import annotations

import math


def parse_time(text: str) -> float:
    """把用户输入的时间字符串解析为秒。非法输入抛 ValueError。"""
    if text is None:
        raise ValueError("时间为空")
    s = str(text).strip()
    if not s:
        raise ValueError("时间为空")
    s = s.replace("，", ":").replace("。", ".").replace(",", ".")

    negative = False
    if s.startswith("-"):
        negative = True
        s = s[1:].strip()

    parts = s.split(":")
    if len(parts) > 3:
        raise ValueError(f"无法识别的时间格式：{text!r}（可用 6:45.365 或 405.365）")
    try:
        numbers = [float(p) if p.strip() else 0.0 for p in parts]
    except ValueError:
        raise ValueError(
            f"无法识别的时间格式：{text!r}（可用 6:45.365 或 405.365）"
        ) from None

    value = 0.0
    for n in numbers:
        value = value * 60 + n
    if negative:
        value = -value
    if not math.isfinite(value):
        raise ValueError("时间必须是有限数字")
    return value


def format_time(seconds: float, ms_digits: int = 3) -> str:
    """秒 -> m:ss.mmm（超过一小时则 h:mm:ss.mmm）。"""
    if seconds is None or not math.isfinite(seconds):
        return "--:--.---"
    negative = seconds < 0
    seconds = abs(seconds)
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    frac = f".{ms:03d}"[: ms_digits + 1] if ms_digits > 0 else ""
    out = f"{m}:{s:02d}{frac}"
    if h:
        out = f"{h}:{m:02d}:{s:02d}{frac}"
    return ("-" if negative else "") + out


def format_duration_short(seconds: float) -> str:
    """给界面用的简短时长，例如 6:45.4。"""
    return format_time(seconds, ms_digits=1)
