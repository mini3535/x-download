# Adapted from hiyufan/shizhen 2975710. MIT license in this directory.
"""按来源实际返回的媒体信息选择档位，不把文件大小或编码名称当作画质。"""

import math
from urllib.parse import urlparse

from .base import FormatInfo, VideoInfo


def number(value) -> float:
    """平台数字可能是字符串，缺失和非有限值不能参与档位排序。"""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0
    return result if math.isfinite(result) and result > 0 else 0


def short_side(width: int, height: int) -> int:
    return min(width, height) if width and height else height or width


def frame_rate(value) -> float:
    if isinstance(value, str) and "/" in value:
        numerator, denominator = value.split("/", 1)
        divisor = number(denominator)
        return number(numerator) / divisor if divisor else 0
    return number(value)


def rank(fmt: FormatInfo) -> tuple[int, float, int]:
    return short_side(fmt.width, fmt.height), fmt.fps, fmt.bitrate


def direct_format(url: str, data: dict, *, label: str = "") -> FormatInfo:
    """只读取实际元数据；标签仅供展示，不据「蓝光 / 原画」猜分辨率。"""
    width, height = int(number(data.get("width"))), int(number(data.get("height")))
    fmt = FormatInfo(
        url=url,
        label=f"{short_side(width, height)}p" if width or height else label,
        width=width,
        height=height,
        fps=frame_rate(data.get("fps") or data.get("frameRate")),
        bitrate=int(number(data.get("bitrate") or data.get("avgBitrate"))),
        filesize=int(number(data.get("size") or data.get("fileSize"))),
        codec=str(data.get("codecs") or data.get("videoCodec") or ""),
    )
    if urlparse(url).path.lower().endswith(".m3u8"):
        fmt.ext = "m3u8"
    return fmt


def apply_video_formats(info: VideoInfo, formats: list[FormatInfo]) -> VideoInfo:
    """保留所有档位，以最高直接播放档作为预览；清单由服务端下载，不伪装成 MP4。"""
    unique = {f.url or f.format_spec: f for f in formats if f.url or f.format_spec}
    ranked = sorted(unique.values(), key=rank, reverse=True)
    if not ranked:
        return info
    best = next((f for f in ranked if f.url), None)
    info.formats = [f for f in ranked if f is not best]
    if best is None:
        return info
    info.video_url, info.width, info.height = best.url, best.width, best.height
    info.video_fps, info.video_bitrate, info.video_codec = best.fps, best.bitrate, best.codec
    info.video_ext = best.ext
    return info
