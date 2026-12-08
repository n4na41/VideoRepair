"""Bounded template tracking proposals, with explicit gaps for manual review.

This follows a user-selected overlay. It does not classify arbitrary scene
text, read subtitles or guarantee a track through cuts and occlusions.
"""
from __future__ import annotations

import math
import uuid

import cv2
import numpy as np

from timed_regions import normalized_rectangle


class TrackingError(ValueError):
    pass


def _feature(frame: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    gray = cv2.cvtColor(cv2.resize(frame, size, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return cv2.Laplacian(gray, cv2.CV_32F, ksize=3)


def _read(cap, seconds: float, fps: float, frames: int):
    cap.set(cv2.CAP_PROP_POS_FRAMES, min(frames - 1, max(0, int(math.floor(seconds * fps + .5)))))
    ok, frame = cap.read()
    if not ok:
        raise TrackingError("跟踪过程中无法读取视频帧。")
    return frame


def track_region(video_path: str, info: dict, request: dict) -> dict:
    rectangle = normalized_rectangle(request["region"], info["width"], info["height"])
    start = float(request.get("start_time", 0))
    raw_end = request.get("end_time")
    end = info["duration"] if raw_end is None else float(raw_end)
    seed = float(request.get("time", start))
    mode = request.get("mode", "replace")
    if not all(math.isfinite(value) for value in (start, end, seed)) or not 0 <= start <= seed < end <= info["duration"] + 1e-6:
        raise TrackingError("跟踪起点、当前帧和终点必须位于目标视频时长内。")
    if mode not in ("replace", "protect"):
        raise TrackingError("跟踪类型无效。")
    if end - start > 30:
        raise TrackingError("请按镜头分段跟踪，每段最多 30 秒；长视频可建立多条轨道。")
    factor = min(1., 720 / info["width"], 480 / info["height"])
    width = max(1, round(info["width"] * factor))
    height = max(1, round(info["height"] * factor))
    sx, sy = width / info["width"], height / info["height"]
    x = round(rectangle["x"] * sx)
    y = round(rectangle["y"] * sy)
    w = max(4, round(rectangle["width"] * sx))
    h = max(4, round(rectangle["height"] * sy))
    if x + w > width or y + h > height or w * h > width * height * .2:
        raise TrackingError("跟踪框需紧贴文字或马赛克局部，且不超过画面面积的 20%。")
    fps, count = info["fps"], info["frames"]
    seed_index = min(count - 1, int(math.floor(seed * fps + .5)))
    seed = seed_index / fps
    if seed < start or seed >= end:
        raise TrackingError("选定的跟踪种子没有落在有效视频帧上，请调整时间范围。")
    capture = cv2.VideoCapture(video_path)
    positions = {seed_index: (x, y, 1.0)}
    failures = []
    try:
        image = _feature(_read(capture, seed, fps, count), (width, height))
        template = image[y:y + h, x:x + w].copy()
        if template.shape != (h, w) or float(np.std(template)) < 8:
            raise TrackingError("选区缺少可跟踪纹理，请重新框紧文字或使用手动关键帧。")
        first = int(math.ceil(start * fps - 1e-7))
        last = min(count - 1, int(math.ceil(end * fps - 1e-7)) - 1)
        # Sample no more than 300 frames per direction. The output explicitly
        # exposes the spacing so interpolation cannot masquerade as framewise tracking.
        step = max(1, int(math.ceil((last - first + 1) / 300)))
        for direction, terminal in ((1, last), (-1, first)):
            px, py = x, y
            indices = list(range(seed_index + direction * step, terminal + direction, direction * step))
            if terminal != seed_index and terminal not in indices:
                indices.append(terminal)
            indices = sorted(set(indices), reverse=direction < 0)
            for index in indices:
                if index == seed_index:
                    continue
                feature = _feature(_read(capture, index / fps, fps, count), (width, height))
                radius_x, radius_y = max(w, 48) * min(step, 4), max(h, 36) * min(step, 4)
                left, top = max(0, px - radius_x), max(0, py - radius_y)
                right, bottom = min(width, px + w + radius_x), min(height, py + h + radius_y)
                search = feature[top:bottom, left:right]
                correlations = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
                _, score, _, point = cv2.minMaxLoc(correlations)
                if not math.isfinite(score) or score < .48:
                    failures.append({"frame": index, "time": index / fps, "confidence": float(score) if math.isfinite(score) else 0})
                    # Do not bridge a failed segment using an invented trajectory.
                    break
                px, py = left + point[0], top + point[1]
                positions[index] = (px, py, score)
    finally:
        capture.release()
    if len(positions) < 2:
        raise TrackingError("无法可靠跟踪此选区，原选区已保留；请手动设置关键帧。")
    ordered = sorted(positions)
    track_start = max(start, ordered[0] / fps)
    track_end = min(end, (ordered[-1] + 1) / fps)
    keyframes = []
    for index in ordered:
        px, py, _score = positions[index]
        rx = max(0, min(info["width"] - rectangle["width"], round(px / sx)))
        ry = max(0, min(info["height"] - rectangle["height"], round(py / sy)))
        keyframes.append({"time": index / fps, "x": rx, "y": ry,
                          "width": rectangle["width"], "height": rectangle["height"]})
    confidence = float(np.mean([position[2] for position in positions.values()]))
    return {
        "track": {"id": uuid.uuid4().hex, "name": request.get("name") or "自动跟踪选区", "mode": mode,
                  "start_time": track_start, "end_time": track_end, "keyframes": keyframes, "interpolation": "linear"},
        "confidence": confidence, "sample_step_frames": step, "failed_samples": failures,
        "partial": track_start > start + 1e-6 or track_end < end - 1e-6,
        "message": "已生成模板跟踪建议，请逐帧检查并校正关键帧。" +
                   (" 部分时间匹配失败，轨道已收缩至可信区间，其他时间保留目标画面。" if failures else " 跟踪不能识别字幕内容切换或保证穿过遮挡/切镜。"),
    }
