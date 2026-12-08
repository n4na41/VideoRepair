"""Validated media export options shared by the API and the local encoder.

Options are converted to an argument vector. No field accepts an FFmpeg command
or shell expression. Pixel-exact preservation is a property of the complete
output pipeline, rather than of the lossless codec alone.
"""
from __future__ import annotations

import math
from fractions import Fraction


class ExportSettingsError(ValueError):
    pass


CONTAINERS = {"mp4", "mov", "mkv", "m4a", "wav"}
VIDEO_CODECS = {"h264", "hevc", "ffv1"}
AUDIO_CODECS = {"aac", "copy", "pcm_s16le"}
ENCODER_PRESETS = {"ultrafast", "veryfast", "fast", "medium", "slow"}
SAMPLE_RATES = {8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000}
FIELDS = {
    "video_enabled", "audio_enabled", "container", "video_codec", "width", "height", "fps",
    "field_order", "pixel_aspect", "rate_control", "crf", "video_bitrate_mbps",
    "max_bitrate_mbps", "encoder_preset", "audio_codec", "sample_rate", "channels",
    "audio_bitrate_kbps", "preset_name",
}
DERIVED_FIELDS = {"extension", "preserve_outside_pixels", "fps_fraction", "resized", "retimed", "warnings"}


def _enum(settings: dict, key: str, allowed: set) -> str:
    value = settings[key]
    if not isinstance(value, str) or value not in allowed:
        raise ExportSettingsError(f"无效的 {key} 设置。")
    return value


def _number(settings: dict, key: str, low: float, high: float, integer: bool = False):
    value = settings[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ExportSettingsError(f"{key} 必须是有效数字。")
    if not low <= value <= high or (integer and int(value) != value):
        raise ExportSettingsError(f"{key} 必须在 {low:g} 到 {high:g} 之间" + ("，且为整数。" if integer else "。"))
    settings[key] = int(value) if integer else float(value)
    return settings[key]


def _fraction(value, label: str, low: float, high: float) -> Fraction:
    if isinstance(value, bool):
        raise ExportSettingsError(f"{label} 必须是有效的数值或分数。")
    try:
        text = str(value).replace(":", "/")
        fraction = Fraction(text).limit_denominator(100000)
        if not low <= float(fraction) <= high:
            raise ValueError()
    except (ValueError, ZeroDivisionError, OverflowError):
        raise ExportSettingsError(f"{label} 必须在 {low:g} 到 {high:g} 之间。") from None
    return fraction


def normalize_export_settings(raw: dict | None, target_info: dict, quality: str = "high") -> dict:
    """Return a complete validated pipeline; omitted settings retain v1 behavior."""
    if raw is not None and not isinstance(raw, dict):
        raise ExportSettingsError("导出设置必须是对象。")
    if raw:
        unknown = set(raw) - FIELDS - DERIVED_FIELDS
        if unknown:
            raise ExportSettingsError("未知导出参数：" + ", ".join(sorted(unknown)))
    lossless = quality == "lossless"
    result = {
        "video_enabled": True, "audio_enabled": True,
        "container": "mkv" if lossless else "mp4",
        "video_codec": "ffv1" if lossless else "h264",
        "width": None, "height": None, "fps": None,
        "field_order": "progressive", "pixel_aspect": "1:1",
        "rate_control": "crf", "crf": 16, "video_bitrate_mbps": 12,
        "max_bitrate_mbps": 20, "encoder_preset": "medium",
        "audio_codec": "copy" if lossless else "aac",
        "sample_rate": None if lossless else 48000,
        "channels": 0 if lossless else 2, "audio_bitrate_kbps": 192,
        "preset_name": "lossless" if lossless else "source_high",
    }
    result.update({key: value for key, value in (raw or {}).items() if key in FIELDS})
    for key in ("video_enabled", "audio_enabled"):
        if not isinstance(result[key], bool):
            raise ExportSettingsError(f"{key} 必须是开关值。")
    if not result["video_enabled"] and not result["audio_enabled"]:
        raise ExportSettingsError("视频和音频不能同时关闭。")
    for key, values in (
        ("container", CONTAINERS), ("video_codec", VIDEO_CODECS), ("audio_codec", AUDIO_CODECS),
        ("field_order", {"progressive", "tff", "bff"}),
        ("rate_control", {"crf", "vbr", "cbr"}), ("encoder_preset", ENCODER_PRESETS),
    ):
        _enum(result, key, values)
    if not isinstance(result["preset_name"], str) or len(result["preset_name"]) > 160:
        raise ExportSettingsError("预设名称过长或无效。")
    for key in ("width", "height"):
        if result[key] is None:
            result[key] = int(target_info[key])
        _number(result, key, 2, 8192, integer=True)
    rate = _fraction(target_info["fps"] if result["fps"] is None else result["fps"], "帧率", 1, 240)
    result["fps"] = float(rate)
    result["fps_fraction"] = str(rate)
    aspect = _fraction(result["pixel_aspect"], "像素宽高比", .1, 10)
    result["pixel_aspect"] = f"{aspect.numerator}:{aspect.denominator}"
    _number(result, "crf", 0, 51)
    _number(result, "video_bitrate_mbps", .05, 500)
    _number(result, "max_bitrate_mbps", .05, 500)
    _number(result, "audio_bitrate_kbps", 32, 512, integer=True)
    _number(result, "channels", 0, 2, integer=True)
    if result["sample_rate"] is not None:
        _number(result, "sample_rate", 8000, 96000, integer=True)
        if result["sample_rate"] not in SAMPLE_RATES:
            raise ExportSettingsError("请选择有效的音频采样率。")
    if result["rate_control"] == "vbr" and result["max_bitrate_mbps"] < result["video_bitrate_mbps"]:
        raise ExportSettingsError("VBR 最大码率不能小于目标码率。")
    video, audio, container = result["video_enabled"], result["audio_enabled"], result["container"]
    codec, audio_codec = result["video_codec"], result["audio_codec"]
    if video:
        if container in ("m4a", "wav"):
            raise ExportSettingsError("M4A/WAV 仅用于音频，请关闭视频或选择视频容器。")
        if codec == "ffv1" and container != "mkv":
            raise ExportSettingsError("FFV1 无损视频请使用 MKV 格式。")
        if codec in ("h264", "hevc") and (result["width"] % 2 or result["height"] % 2):
            raise ExportSettingsError("H.264 / HEVC 的输出宽度和高度必须为偶数。")
        if result["field_order"] != "progressive" and result["height"] % 4:
            raise ExportSettingsError("隔行视频的高度必须能被 4 整除。")
        if codec == "ffv1" and result["field_order"] != "progressive":
            raise ExportSettingsError("FFV1 像素无损模式使用逐行扫描；隔行导出请选择 H.264。")
        if codec == "hevc" and result["field_order"] != "progressive":
            raise ExportSettingsError("当前 HEVC 导出使用逐行扫描；隔行导出请选择 H.264。")
    else:
        if not target_info.get("has_audio", False):
            raise ExportSettingsError("原视频没有音频，无法仅导出音频。")
        if container not in ("m4a", "wav"):
            raise ExportSettingsError("仅导出音频时请选择 M4A 或 WAV 格式。")
        if container == "m4a" and audio_codec != "aac":
            raise ExportSettingsError("M4A 音频格式需要 AAC 编码。")
        if container == "wav" and audio_codec != "pcm_s16le":
            raise ExportSettingsError("WAV 音频格式需要 PCM 16 位编码。")
    if audio:
        if audio_codec == "copy" and container != "mkv":
            raise ExportSettingsError("音频直接复制请使用 MKV 容器。")
        if audio_codec == "pcm_s16le" and container not in ("mkv", "mov", "wav"):
            raise ExportSettingsError("PCM 音频请使用 MKV、MOV 或 WAV 容器。")
    if audio_codec == "copy":
        result.update(sample_rate=None, channels=0)
    result["resized"] = result["width"] != target_info["width"] or result["height"] != target_info["height"]
    result["retimed"] = abs(result["fps"] - target_info["fps"]) > .000001
    result["preserve_outside_pixels"] = bool(
        video and codec == "ffv1" and not result["resized"] and not result["retimed"]
        and result["field_order"] == "progressive" and aspect == 1
    )
    result["extension"] = "." + container
    warnings = []
    if video and not result["preserve_outside_pixels"]:
        warnings.append("输出包含重新编码或画面转换，选区外像素可能变化；局部合成仍只写入选区。")
    if result["retimed"]:
        warnings.append("帧率转换会丢帧或复制帧，导出时长保持不变。")
    if audio and not target_info.get("has_audio", False):
        warnings.append("目标视频没有音频，将只导出画面。")
    result["warnings"] = warnings
    return result


def _bits(mbps: float) -> str:
    return str(int(round(mbps * 1_000_000)))


def build_output_args(settings: dict, target_info: dict, video_input: int = 0, audio_input: int = 1) -> list[str]:
    """Build output-side FFmpeg flags for already normalized settings."""
    s = settings
    args = []
    if s["video_enabled"]:
        args += ["-map", f"{video_input}:v:0"]
        filters = []
        if s["resized"]:
            filters.append(f"scale={s['width']}:{s['height']}:flags=lanczos")
        if s["field_order"] != "progressive":
            double_rate = str(Fraction(s["fps_fraction"]) * 2)
            filters += [f"fps={double_rate}", "format=yuv420p", f"interlace=scan={s['field_order']}:lowpass=linear"]
        elif s["retimed"]:
            filters.append(f"fps={s['fps_fraction']}")
        filters.append("setsar=" + s["pixel_aspect"].replace(":", "/"))
        if filters:
            args += ["-vf", ",".join(filters)]
        codec = s["video_codec"]
        if codec == "ffv1":
            args += ["-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0"]
        else:
            args += ["-c:v", "libx264" if codec == "h264" else "libx265", "-preset", s["encoder_preset"],
                     "-pix_fmt", "yuv420p", "-threads", "4"]
            mode = s["rate_control"]
            if mode == "crf":
                args += ["-crf", f"{s['crf']:g}"]
            else:
                peak = s["video_bitrate_mbps"] if mode == "cbr" else s["max_bitrate_mbps"]
                args += ["-b:v", _bits(s["video_bitrate_mbps"]), "-maxrate", _bits(peak), "-bufsize", _bits(peak * 2)]
                if mode == "cbr":
                    args += ["-minrate", _bits(s["video_bitrate_mbps"])]
            parameters = []
            if codec == "hevc":
                parameters += ["log-level=error", "pools=4", "frame-threads=2"]
                if s["container"] in ("mp4", "mov"):
                    args += ["-tag:v", "hvc1"]
                if mode == "cbr":
                    parameters += ["strict-cbr=1", "hrd=1"]
            elif mode == "cbr":
                parameters += ["nal-hrd=cbr", "force-cfr=1"]
            if s["field_order"] != "progressive":
                top = s["field_order"] == "tff"
                args += ["-flags", "+ilme+ildct", "-top", "1" if top else "0"]
                parameters.append(("tff=1" if top else "bff=1") if codec == "h264" else f"interlace={1 if top else 2}")
            if parameters:
                args += ["-x264-params" if codec == "h264" else "-x265-params", ":".join(parameters)]
    else:
        args += ["-vn"]
    if s["audio_enabled"] and target_info.get("has_audio", False):
        args += ["-map", f"{audio_input}:a:0?", "-c:a", s["audio_codec"]]
        if s["audio_codec"] != "copy":
            if s["audio_codec"] == "aac":
                args += ["-b:a", f"{s['audio_bitrate_kbps']}k"]
            if s["sample_rate"] is not None:
                args += ["-ar", str(s["sample_rate"])]
            if s["channels"]:
                args += ["-ac", str(s["channels"])]
    else:
        args += ["-an"]
    if s["container"] in ("mp4", "mov", "m4a"):
        args += ["-movflags", "+faststart"]
    format_name = {"mkv": "matroska", "m4a": "ipod"}.get(s["container"], s["container"])
    args += ["-f", format_name]
    return args
