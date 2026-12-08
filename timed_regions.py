"""Time-scoped repair/protection rectangles in target-video pixel coordinates.

Frame times are absolute target times. End times are exclusive. Keyframes are
interpolated only while a track is active; no track leaks into other scenes.
"""
from __future__ import annotations

import math


class TrackError(ValueError):
    pass


def normalized_rectangle(raw: dict, width: int, height: int) -> dict:
    if not isinstance(raw, dict):
        raise TrackError("选区必须是坐标对象。")
    result = {}
    for field in ("x", "y", "width", "height"):
        value = raw.get(field)
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or int(value) != value:
            raise TrackError("选区坐标与宽高必须是整数像素。")
        result[field] = int(value)
    x, y, w, h = (result[key] for key in ("x", "y", "width", "height"))
    if x < 0 or y < 0 or w < 1 or h < 1 or x + w > width or y + h > height:
        raise TrackError("选区必须完整落在目标视频画面内。")
    return result


def _finite_time(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise TrackError(f"{label}必须是非负、有限的秒数。")
    return float(value)


def normalize_tracks(tracks: list, width: int, height: int, duration: float) -> list[dict]:
    if not isinstance(tracks, list) or len(tracks) > 64:
        raise TrackError("最多可设置 64 条修补/保护轨道。")
    result = []
    identifiers = set()
    for index, track in enumerate(tracks):
        if not isinstance(track, dict):
            raise TrackError("无效的动态选区轨道。")
        identifier = track.get("id", f"track-{index + 1}")
        name = track.get("name", f"轨道 {index + 1}")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 120 or identifier in identifiers:
            raise TrackError("轨道标识必须有效且不能重复。")
        if not isinstance(name, str) or not 1 <= len(name) <= 120:
            raise TrackError("轨道名称需为 1 到 120 个字符。")
        identifiers.add(identifier)
        mode, interpolation = track.get("mode", "replace"), track.get("interpolation", "linear")
        if mode not in ("replace", "protect") or interpolation not in ("linear", "hold"):
            raise TrackError("轨道类型或关键帧插值方式无效。")
        start = _finite_time(track.get("start_time", 0), "轨道起点")
        raw_end = track.get("end_time")
        end = duration if raw_end is None else _finite_time(raw_end, "轨道终点")
        if start >= end or end > duration + 1e-6:
            raise TrackError("轨道生效区间必须位于目标视频时长内，且终点晚于起点。")
        keyframes = track.get("keyframes")
        if not isinstance(keyframes, list) or not 1 <= len(keyframes) <= 2048:
            raise TrackError("每条轨道需要 1 到 2048 个关键帧。")
        normalized = []
        for frame in keyframes:
            if not isinstance(frame, dict):
                raise TrackError("无效的关键帧。")
            seconds = _finite_time(frame.get("time"), "关键帧时间")
            # A final boundary keyframe may sit at end, to define interpolation
            # up to (but never including) the end boundary.
            if seconds < start - 1e-7 or seconds > end + 1e-7:
                raise TrackError("关键帧时间必须落在轨道生效区间内。")
            normalized.append({"time": seconds, **normalized_rectangle(frame, width, height)})
        normalized.sort(key=lambda frame: frame["time"])
        if any(b["time"] - a["time"] < 1e-8 for a, b in zip(normalized, normalized[1:])):
            raise TrackError("同一轨道不能有重复时间的关键帧。")
        result.append({"id": identifier, "name": name, "mode": mode, "start_time": start,
                       "end_time": min(end, duration), "interpolation": interpolation, "keyframes": normalized})
    return result


def track_rectangle_at(track: dict, time: float) -> dict | None:
    end = track.get("end_time")
    if time < track.get("start_time", 0) or (end is not None and time >= end):
        return None
    frames = track["keyframes"]
    fields = ("x", "y", "width", "height")
    if time <= frames[0]["time"]:
        return {key: frames[0][key] for key in fields}
    for before, after in zip(frames, frames[1:]):
        if time < after["time"]:
            if track.get("interpolation", "linear") == "hold":
                return {key: before[key] for key in fields}
            fraction = (time - before["time"]) / (after["time"] - before["time"])
            return {key: int(math.floor(before[key] + (after[key] - before[key]) * fraction + .5)) for key in fields}
    return {key: frames[-1][key] for key in fields}


def regions_at_time(config: dict, time: float, width: int, height: int) -> tuple[list[dict], list[dict]]:
    replace = [{key: rect[key] for key in ("x", "y", "width", "height")} for rect in config.get("regions", [])]
    protect = []
    for track in config.get("tracks", []):
        rectangle = track_rectangle_at(track, time)
        if rectangle is None:
            continue
        # Independent rounding of position and size can exceed a boundary by
        # one pixel even when both bounding keyframes are valid.
        rectangle["x"] = max(0, min(width - 1, rectangle["x"]))
        rectangle["y"] = max(0, min(height - 1, rectangle["y"]))
        rectangle["width"] = max(1, min(width - rectangle["x"], rectangle["width"]))
        rectangle["height"] = max(1, min(height - rectangle["y"], rectangle["height"]))
        (protect if track.get("mode") == "protect" else replace).append(rectangle)
    return replace, protect
