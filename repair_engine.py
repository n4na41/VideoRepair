"""Reference-assisted local video repair. Only pixels inside explicit ROIs may change."""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from fractions import Fraction
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from export_options import ExportSettingsError, build_output_args, normalize_export_settings
from timed_regions import TrackError, normalize_tracks, normalized_rectangle, regions_at_time
from donor_guard import detect_degraded_reference

cv2.setNumThreads(min(4, os.cpu_count() or 1))
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".ts"}
CREATE_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class RepairError(ValueError):
    pass


class RepairCancelled(Exception):
    pass


def ffmpeg_path() -> str:
    custom = os.environ.get("VIDEO_REPAIR_FFMPEG")
    if custom and Path(custom).is_file():
        return str(Path(custom).resolve())
    available = shutil.which("ffmpeg")
    if available:
        return available
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def video_path(path: str | Path) -> Path:
    result = Path(path).expanduser().resolve()
    if not result.is_file():
        raise RepairError("找不到视频文件，请检查路径或重新导入。")
    if result.suffix.lower() not in VIDEO_EXTENSIONS:
        raise RepairError("请选择 MP4、MOV、MKV、AVI、WebM、M4V 或 TS 视频。")
    return result


def probe_video(path: str | Path) -> dict:
    resolved = video_path(path)
    capture = cv2.VideoCapture(str(resolved))
    try:
        if not capture.isOpened():
            raise RepairError("无法打开视频，文件可能损坏或使用了不支持的编码。")
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        ok, _ = capture.read()
        if not ok or width < 1 or height < 1 or not math.isfinite(fps) or fps <= 0 or frames < 1:
            raise RepairError("视频缺少有效帧或帧率信息，无法处理。")
    finally:
        capture.release()
    metadata = subprocess.run(
        [ffmpeg_path(), "-hide_banner", "-i", str(resolved)],
        capture_output=True, creationflags=CREATE_FLAGS, timeout=30,
    ).stderr.decode("utf-8", errors="replace")
    # A duration derived from frame count matches the CFR output timeline exactly.
    return {
        "name": resolved.name,
        "width": width,
        "height": height,
        "fps": fps,
        "frames": frames,
        "duration": frames / fps,
        "has_audio": bool(re.search(r"Stream .*Audio:", metadata)),
    }


def read_frame(path: str | Path, time: float = 0) -> np.ndarray:
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise RepairError("无法读取视频。")
        fps = capture.get(cv2.CAP_PROP_FPS)
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        index = min(max(int(math.floor(max(0, time) * fps + 0.5)), 0), max(0, total - 1))
        capture.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, frame = capture.read()
        if not ok:
            raise RepairError("无法解码选定时间的视频帧。")
        return frame
    finally:
        capture.release()


def validate_config(config: dict, target_info: dict, reference_info: dict) -> dict:
    result = {
        "regions": [], "offset_seconds": 0.0, "scale": 1.0,
        "shift_x": 0.0, "shift_y": 0.0, "feather": 3,
        "color_match": False, "quality": "high", "edge_mode": "hold",
        "start_time": 0.0, "end_time": None, "export_settings": None,
        "tracks": [], "mask_mode": "rectangle", "difference_threshold": 18,
        "donor_guard": {"enabled": False, "threshold": .65, "block_size": 16},
        "unsafe_policy": "keep_target",
    }
    result.update(config)
    for key in ("offset_seconds", "scale", "shift_x", "shift_y", "start_time"):
        try:
            result[key] = float(result[key])
        except (TypeError, ValueError):
            raise RepairError(f"参数 {key} 必须是有效数字。") from None
        if not math.isfinite(result[key]):
            raise RepairError(f"参数 {key} 必须是有限数字。")
    if not 0.1 <= result["scale"] <= 10:
        raise RepairError("素材缩放倍率必须在 0.1 到 10 之间。")
    if result["quality"] not in ("high", "lossless"):
        raise RepairError("请选择高质量 MP4 或无损 MKV。")
    try:
        result["export_settings"] = normalize_export_settings(result.get("export_settings"), target_info, result["quality"])
    except ExportSettingsError as exc:
        raise RepairError(str(exc)) from exc
    if result["edge_mode"] not in ("hold", "error"):
        raise RepairError("无效的素材边界处理方式。")
    feather = result["feather"]
    if isinstance(feather, bool) or not isinstance(feather, (int, float)) or not math.isfinite(feather) or int(feather) != feather or not 0 <= feather <= 100:
        raise RepairError("羽化范围必须是 0 到 100 的整数。")
    result["feather"] = int(feather)
    width, height = target_info["width"], target_info["height"]
    if not isinstance(result["regions"], list) or len(result["regions"]) > 32:
        raise RepairError("最多可设置 32 个静态修补选区。")
    try:
        normalized = [normalized_rectangle(raw, width, height) for raw in result["regions"]]
        result["tracks"] = normalize_tracks(result["tracks"], width, height, target_info["duration"])
    except TrackError as exc:
        raise RepairError(str(exc)) from exc
    if result["export_settings"]["video_enabled"] and not normalized and not any(t["mode"] == "replace" for t in result["tracks"]):
        raise RepairError("请至少设置一个修补选区或修补轨道。")
    result["regions"] = normalized
    if result["mask_mode"] not in ("rectangle", "difference"):
        raise RepairError("遮罩方式必须为矩形或框内逐帧差分。")
    threshold = result["difference_threshold"]
    if isinstance(threshold, bool) or not isinstance(threshold, (float, int)) or not math.isfinite(threshold) or not 2 <= threshold <= 128:
        raise RepairError("差分阈值必须是 2 到 128 之间的数值。")
    if result["unsafe_policy"] not in ("keep_target", "error"):
        raise RepairError("不可信素材的处理方式无效。")
    guard = result["donor_guard"]
    if not isinstance(guard, dict) or not isinstance(guard.get("enabled", True), bool):
        raise RepairError("原版劣化保护设置无效。")
    guard_threshold = guard.get("threshold", .65)
    block_size = guard.get("block_size", 16)
    if isinstance(guard_threshold, bool) or not isinstance(guard_threshold, (int, float)) or not math.isfinite(guard_threshold) or not .1 <= guard_threshold <= .99:
        raise RepairError("原版劣化保护阈值必须在 0.1 到 0.99 之间。")
    if isinstance(block_size, bool) or not isinstance(block_size, (int, float)) or not math.isfinite(block_size) or int(block_size) != block_size or not 8 <= block_size <= 64:
        raise RepairError("原版劣化检查块大小必须为 8 到 64 的整数。")
    result["donor_guard"] = {"enabled": guard.get("enabled", True), "threshold": float(guard_threshold), "block_size": int(block_size)}
    start = result["start_time"]
    try:
        end = target_info["duration"] if result["end_time"] is None else float(result["end_time"])
    except (ValueError, TypeError):
        raise RepairError("结束时间必须是有效数字。") from None
    if not math.isfinite(end) or start < 0 or end <= start or start >= target_info["duration"] or end > target_info["duration"] + 0.001:
        raise RepairError("导出时间范围无效，必须位于水印视频的时长范围内。")
    result["end_time"] = min(end, target_info["duration"])
    if result["edge_mode"] == "error" and result["export_settings"]["video_enabled"]:
        intervals = [(start, result["end_time"])] if normalized else []
        intervals += [(max(start, t["start_time"]), min(result["end_time"], t["end_time"]))
                      for t in result["tracks"] if t["mode"] == "replace"]
        for low, high in intervals:
            if high <= low:
                continue
            first = int(math.ceil(low * target_info["fps"] - 1e-7))
            last = int(math.ceil(high * target_info["fps"] - 1e-7)) - 1
            if last < first:
                continue
            for index in (first, last):
                source = int(math.floor((index / target_info["fps"] + result["offset_seconds"]) * reference_info["fps"] + 0.5))
                if source < 0 or source >= reference_info["frames"]:
                    raise RepairError("修补生效区间超出了原版素材的时间覆盖。请调整偏移/生效范围，或选择使用首尾帧。")
    # Reject uncovered patches instead of silently synthesizing a reflected border.
    matrix = transform_matrix(width, height, result)
    inverse = cv2.invertAffineTransform(matrix)
    # Protect tracks do not sample the reference and may cross its valid area.
    coverage_regions = normalized + [frame for track in result["tracks"] if track["mode"] == "replace" for frame in track["keyframes"]]
    for region in coverage_regions:
        x, y, w, h = (region[k] for k in ("x", "y", "width", "height"))
        corners = np.array([[x, y, 1], [x + w - 1, y, 1], [x, y + h - 1, 1], [x + w - 1, y + h - 1, 1]], dtype=np.float64)
        source_corners = corners @ inverse.T
        if np.any(source_corners[:, 0] < -0.01) or np.any(source_corners[:, 0] > width - 1 + 0.01) or np.any(source_corners[:, 1] < -0.01) or np.any(source_corners[:, 1] > height - 1 + 0.01):
            raise RepairError("位置/缩放使原版素材无法覆盖选区，请重新校准或缩小选区。")
    return result


def transform_matrix(width: int, height: int, config: dict) -> np.ndarray:
    scale = float(config.get("scale", 1))
    return np.array([
        [scale, 0, (1 - scale) * (width - 1) / 2 + float(config.get("shift_x", 0))],
        [0, scale, (1 - scale) * (height - 1) / 2 + float(config.get("shift_y", 0))],
    ], dtype=np.float64)


def align_reference(reference: np.ndarray, width: int, height: int, config: dict) -> np.ndarray:
    if reference.shape[1] != width or reference.shape[0] != height:
        reference = cv2.resize(reference, (width, height), interpolation=cv2.INTER_LANCZOS4)
    matrix = transform_matrix(width, height, config)
    if np.allclose(matrix, np.array([[1, 0, 0], [0, 1, 0]]), atol=1e-10):
        return reference
    return cv2.warpAffine(reference, matrix, (width, height), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)


def region_alpha(width: int, height: int, feather: int) -> np.ndarray:
    if not feather:
        return np.ones((height, width, 1), dtype=np.float32)
    ys, xs = np.ogrid[:height, :width]
    distance = np.minimum(np.minimum(xs + 1, width - xs), np.minimum(ys + 1, height - ys)).astype(np.float32)
    alpha = np.clip(distance / (feather + 1), 0, 1)
    alpha = alpha * alpha * (3 - 2 * alpha)
    return alpha[:, :, None]


def _match_local_color(reference: np.ndarray, target: np.ndarray, regions: list[dict]) -> np.ndarray:
    height, width = target.shape[:2]
    selected = np.zeros((height, width), dtype=np.uint8)
    for region in regions:
        x, y, w, h = (region[k] for k in ("x", "y", "width", "height"))
        selected[y:y + h, x:x + w] = 1
    ring = cv2.dilate(selected, np.ones((25, 25), np.uint8)).astype(bool) & ~selected.astype(bool)
    if np.count_nonzero(ring) < 32:
        return reference
    # Estimate only a modest additive correction, from pixels outside all watermarks.
    delta = target[ring].astype(np.float32) - reference[ring].astype(np.float32)
    correction = np.clip(np.median(delta, axis=0), -24, 24)
    return np.clip(reference.astype(np.float32) + correction, 0, 255).astype(np.uint8)


def composite_frame_report(target: np.ndarray, reference: np.ndarray, config: dict, time: float = 0) -> tuple[np.ndarray, dict]:
    height, width = target.shape[:2]
    regions, protected = regions_at_time(config, time, width, height)
    result = target.copy()
    stats = {"time": float(time), "selected_pixels": 0, "candidate_pixels": 0, "replaced_pixels": 0,
             "protected_pixels": 0, "unsafe_pixels": 0, "unresolved_pixels": 0,
             "skipped_pixels": 0, "skipped_regions": 0, "active_replace_regions": len(regions),
             "active_protect_regions": len(protected), "guard_diagnostics": {"enabled": False}}
    if not regions:
        return result, stats
    aligned = align_reference(reference, width, height, config)
    selected = np.zeros((height, width), dtype=bool)
    alpha = np.zeros((height, width), dtype=np.float32)
    for region in regions:
        x, y, w, h = (region[k] for k in ("x", "y", "width", "height"))
        selected[y:y + h, x:x + w] = True
        destination = alpha[y:y + h, x:x + w]
        np.maximum(destination, region_alpha(w, h, int(config.get("feather", 3)))[:, :, 0], out=destination)
    stats["selected_pixels"] = int(np.count_nonzero(selected))
    protection = np.zeros_like(selected)
    for region in protected:
        x, y, w, h = (region[k] for k in ("x", "y", "width", "height"))
        protection[y:y + h, x:x + w] = True
    stats["protected_pixels"] = int(np.count_nonzero(protection & selected))
    if config.get("mask_mode", "rectangle") == "difference":
        difference = np.max(cv2.absdiff(target, aligned), axis=2) > config.get("difference_threshold", 18)
        difference = cv2.dilate(difference.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        alpha[~difference] = 0
    # Protection wins over both masks and feathering, with no interpolation
    # across the protected edge. No reference pixel can enter this area.
    alpha[protection] = 0
    candidate = alpha > 0
    stats["candidate_pixels"] = int(np.count_nonzero(candidate))
    guard = config.get("donor_guard", {"enabled": False})
    if guard.get("enabled", True) and np.any(candidate):
        unsafe, diagnostic = detect_degraded_reference(target, aligned, candidate, guard)
        unsafe = unsafe & candidate
        stats["guard_diagnostics"] = diagnostic
        stats["unsafe_pixels"] = int(np.count_nonzero(unsafe))
        stats["unresolved_pixels"] = stats["unsafe_pixels"]
        stats["skipped_pixels"] = stats["unsafe_pixels"]
        stats["skipped_regions"] = sum(bool(np.any(unsafe[r["y"]:r["y"] + r["height"], r["x"]:r["x"] + r["width"]])) for r in regions)
        if stats["unsafe_pixels"] and config.get("unsafe_policy", "keep_target") == "error":
            raise RepairError(f"当前帧 {time:.3f} 秒有 {stats['unsafe_pixels']} 个候选像素的原版素材疑似马赛克或细节劣化；已停止，未回填。")
        alpha[unsafe] = 0
    active = alpha > 0
    stats["replaced_pixels"] = int(np.count_nonzero(active))
    if np.any(active):
        if config.get("color_match", False):
            aligned = _match_local_color(aligned, target, regions)
        original = target[active].astype(np.float32)
        donor = aligned[active].astype(np.float32)
        weights = alpha[active, None]
        result[active] = np.rint(original * (1 - weights) + donor * weights).clip(0, 255).astype(np.uint8)
    return result, stats


def composite_frame(target: np.ndarray, reference: np.ndarray, config: dict) -> np.ndarray:
    return composite_frame_report(target, reference, config, float(config.get("current_time", 0)))[0]


def _source_index(target_index: int, target_fps: float, reference_fps: float, offset: float) -> int:
    return int(math.floor((target_index / target_fps + offset) * reference_fps + 0.5))


def preview_frame_report(target_path: str, reference_path: str, config: dict, time: float) -> tuple[np.ndarray, dict]:
    target = probe_video(target_path)
    reference = probe_video(reference_path)
    validated = validate_config(config, target, reference)
    if not validated["regions"] and not any(track["mode"] == "replace" for track in validated["tracks"]):
        raise RepairError("局部画面预览至少需要一个修复选区。")
    target_index = min(max(0, int(math.floor(time * target["fps"] + 0.5))), target["frames"] - 1)
    seconds = target_index / target["fps"]
    target_frame = read_frame(target_path, seconds)
    active_regions, _ = regions_at_time(validated, seconds, target["width"], target["height"])
    if not active_regions:
        return composite_frame_report(target_frame, target_frame, validated, seconds)
    donor_index = _source_index(target_index, target["fps"], reference["fps"], validated["offset_seconds"])
    if validated["edge_mode"] == "error" and not 0 <= donor_index < reference["frames"]:
        raise RepairError("当前帧超出了原版素材的时间覆盖。")
    donor_index = min(max(0, donor_index), reference["frames"] - 1)
    return composite_frame_report(
        target_frame, read_frame(reference_path, donor_index / reference["fps"]), validated, seconds,
    )


def preview_frame(target_path: str, reference_path: str, config: dict, time: float) -> np.ndarray:
    return preview_frame_report(target_path, reference_path, config, time)[0]


def export_video(
    target_path: str, reference_path: str, output_path: str,
    config: dict, progress_callback: Callable[[float, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    target_info, reference_info = probe_video(target_path), probe_video(reference_path)
    config = validate_config(config, target_info, reference_info)
    output = Path(output_path).resolve()
    if output in (Path(target_path).resolve(), Path(reference_path).resolve()):
        raise RepairError("导出文件不能覆盖任意输入视频。")
    if output.exists():
        raise RepairError("导出文件已存在，请使用新的文件名。")
    output.parent.mkdir(parents=True, exist_ok=True)
    cancel_event = cancel_event or threading.Event()
    notify = progress_callback or (lambda _progress, _message: None)
    fps = target_info["fps"]
    first = int(math.ceil(config["start_time"] * fps - 1e-7))
    end = min(target_info["frames"], int(math.ceil(config["end_time"] * fps - 1e-7)))
    count = end - first
    if count < 1:
        raise RepairError("选定时间范围内没有完整视频帧。")
    rate = str(Fraction(fps).limit_denominator(100000))
    duration = count / fps
    width, height = target_info["width"], target_info["height"]
    settings = config["export_settings"]
    is_video = settings["video_enabled"]
    temporary_handle, temporary_name = tempfile.mkstemp(prefix=".repair-", suffix=output.suffix, dir=output.parent)
    os.close(temporary_handle)
    temporary_output = Path(temporary_name)
    # Only the private temporary file may be overwritten. Publish at the end
    # with an operation that refuses an existing final destination.
    command = [ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if is_video:
        command += ["-f", "rawvideo", "-pix_fmt", "bgr24", "-s:v", f"{width}x{height}",
                    "-framerate", rate, "-i", "pipe:0"]
    audio_input = 1 if is_video else 0
    command += ["-ss", f"{first / fps:.9f}", "-i", str(target_path), "-map_metadata", str(audio_input)]
    command += build_output_args(settings, target_info, video_input=0, audio_input=audio_input)
    # A short audio stream must never truncate repaired video frames.
    command += ["-t", f"{duration:.9f}", str(temporary_output)]
    log_path = output.with_suffix(output.suffix + ".ffmpeg.log")
    process = None
    completed = False
    target_capture = cv2.VideoCapture(str(target_path)) if is_video else None
    reference_capture = cv2.VideoCapture(str(reference_path)) if is_video else None
    clamped = 0
    aggregate = {"selected_pixels": 0, "candidate_pixels": 0, "replaced_pixels": 0,
                 "protected_pixels": 0, "unsafe_pixels": 0, "unresolved_pixels": 0}
    unresolved_frames = 0
    protected_frames = 0
    unresolved_ranges = []
    unresolved_examples = []
    last_reference_index = -2
    reference_frame = None
    try:
        if is_video and (not target_capture.isOpened() or not reference_capture.isOpened()):
            raise RepairError("无法打开输入视频。")
        if is_video:
            target_capture.set(cv2.CAP_PROP_POS_FRAMES, first)
        if cancel_event.is_set():
            raise RepairCancelled()
        with log_path.open("wb") as log:
            process = subprocess.Popen(command, stdin=subprocess.PIPE if is_video else subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=log, creationflags=CREATE_FLAGS)
            notify(0, "正在读取素材并进行局部合成…" if is_video else "正在按设置编码目标视频的音频…")
            for local_index, index in enumerate(range(first, end) if is_video else ()):
                if cancel_event.is_set():
                    raise RepairCancelled()
                ok, frame = target_capture.read()
                if not ok:
                    raise RepairError(f"水印视频在第 {index + 1} 帧解码失败；导出未完成。")
                active_regions, _ = regions_at_time(config, index / fps, width, height)
                if active_regions:
                    source_index = _source_index(index, fps, reference_info["fps"], config["offset_seconds"])
                    if not 0 <= source_index < reference_info["frames"]:
                        if config["edge_mode"] == "error":
                            raise RepairError("原版素材不足以覆盖当前修补帧。")
                        clamped += 1
                        source_index = min(max(0, source_index), reference_info["frames"] - 1)
                    if source_index != last_reference_index:
                        if source_index != last_reference_index + 1:
                            reference_capture.set(cv2.CAP_PROP_POS_FRAMES, source_index)
                        ok, reference_frame = reference_capture.read()
                        if not ok:
                            raise RepairError(f"原版素材在第 {source_index + 1} 帧解码失败。")
                        last_reference_index = source_index
                    donor_frame = reference_frame
                else:
                    donor_frame = frame
                repaired, frame_stats = composite_frame_report(frame, donor_frame, config, index / fps)
                for key in aggregate:
                    aggregate[key] += frame_stats[key]
                if frame_stats["protected_pixels"]:
                    protected_frames += 1
                if frame_stats["unresolved_pixels"]:
                    unresolved_frames += 1
                    seconds = index / fps
                    if unresolved_ranges and abs(unresolved_ranges[-1]["end_time"] - seconds) < .5 / fps:
                        unresolved_ranges[-1]["end_time"] = (index + 1) / fps
                    elif len(unresolved_ranges) < 256:
                        unresolved_ranges.append({"start_time": seconds, "end_time": (index + 1) / fps})
                    if len(unresolved_examples) < 32:
                        unresolved_examples.append({"frame": index, "time": seconds, "unsafe_pixels": frame_stats["unsafe_pixels"],
                                                    "guard_diagnostics": frame_stats["guard_diagnostics"]})
                try:
                    process.stdin.write(repaired.tobytes())
                except (BrokenPipeError, OSError) as exc:
                    raise RepairError("视频编码失败，请检查 FFmpeg 日志和剩余磁盘空间。") from exc
                if local_index % max(1, count // 100) == 0:
                    notify((local_index + 1) / count * 0.96, f"已修复 {local_index + 1} / {count} 帧")
            if process.stdin is not None:
                process.stdin.close()
            notify(0.98 if is_video else 0.5, "正在完成编码与媒体封装…")
            while process.poll() is None:
                if cancel_event.wait(0.2):
                    raise RepairCancelled()
            if process.returncode:
                details = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
                raise RepairError("FFmpeg 编码失败：" + details)
        if cancel_event.is_set():
            raise RepairCancelled()
        if os.name == "nt":
            os.rename(temporary_output, output)  # Windows rename refuses overwrite.
        else:
            os.link(temporary_output, output)
            temporary_output.unlink()
        completed = True
        notify(1, "导出完成")
        output_frames = count if is_video else 0
        if is_video and settings["retimed"]:
            exported_capture = cv2.VideoCapture(str(output))
            try:
                output_frames = int(exported_capture.get(cv2.CAP_PROP_FRAME_COUNT))
            finally:
                exported_capture.release()
        audio_written = settings["audio_enabled"] and target_info["has_audio"]
        warnings = list(settings["warnings"])
        if unresolved_frames:
            warnings.append(f"{unresolved_frames} 帧检测到不可信原版素材，相关候选像素保留目标画面，水印可能未完全修复；请查看未修复时间段。")
        if config["donor_guard"]["enabled"]:
            warnings.append("自动劣化检查为启发式；原版马赛克区域应另外设置保护轨道并抽帧复核。")
        if protected_frames:
            warnings.append(f"{protected_frames} 帧的保护区保持目标像素，若文字与保护区重叠，该部分文字也会保留。")
        return {
            "frames": output_frames, "source_frames_processed": count if is_video else 0,
            "fps": settings["fps"] if is_video else 0, "duration": duration,
            "width": settings["width"] if is_video else 0, "height": settings["height"] if is_video else 0,
            "clamped_frames": clamped,
            "replaced_area_ratio": aggregate["replaced_pixels"] / (width * height * count) if is_video else 0,
            "selected_area_ratio": aggregate["selected_pixels"] / (width * height * count) if is_video else 0,
            **aggregate, "skipped_pixels": aggregate["unsafe_pixels"], "unresolved_frames": unresolved_frames,
            "protected_frames": protected_frames, "unresolved_ranges": unresolved_ranges,
            "unresolved_examples": unresolved_examples, "repair_complete": unresolved_frames == 0,
            "guard_is_heuristic": config["donor_guard"]["enabled"], "tracks": len(config["tracks"]),
            "completion_scope": "Only detected unsafe donor conflicts; not an OCR or watermark-removal guarantee.",
            "outside_region_pixels_unchanged": settings["preserve_outside_pixels"],
            "composite_outside_region_pixels_unchanged": True,
            "audio_preserved": audio_written,
            "audio_mode": ("stream_copy" if settings["audio_codec"] == "copy" else settings["audio_codec"]) if audio_written else "disabled",
            "export_settings": settings, "warnings": warnings,
            "timeline": "constant_frame_rate", "file_bytes": output.stat().st_size,
        }
    finally:
        if target_capture is not None:
            target_capture.release()
        if reference_capture is not None:
            reference_capture.release()
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if temporary_output.is_file():
            temporary_output.unlink()
