"""Conservative reference-video alignment and local difference suggestions.

The reference time is ``target_time + offset_seconds``. Spatial values are
applied after resizing the reference to the target dimensions: uniform scale
around the target pixel center, then shift_x / shift_y in target pixels. Suggestions are
small persistent differences; the caller should show them for user review.
"""

from __future__ import annotations

import math
import time as _clock
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class _Video:
    path: str
    width: int
    height: int
    fps: float
    frames: int

    @property
    def duration(self) -> float:
        return self.frames / self.fps


def _open_info(path: str) -> _Video:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise ValueError("无法读取视频，请检查文件格式或路径。")
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if width < 1 or height < 1 or not math.isfinite(fps) or fps <= 0 or frames < 1:
            raise ValueError("视频缺少有效的尺寸、帧率或时长信息。")
        return _Video(str(path), width, height, fps, frames)
    finally:
        cap.release()


def _gray(frame: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    small = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


def _samples(info: _Video, size: tuple[int, int], count: int = 56):
    indices = np.unique(np.rint(np.linspace(0, info.frames - 1, min(count, info.frames))).astype(int))
    cap = cv2.VideoCapture(info.path)
    found_indices, thumbnails = [], []
    try:
        # Short clips decode more quickly in order than with many codec seeks.
        if info.frames <= 480:
            wanted = set(indices.tolist())
            for index in range(info.frames):
                ok, frame = cap.read()
                if not ok:
                    break
                if index in wanted:
                    found_indices.append(index)
                    thumbnails.append(_gray(frame, size))
        else:
            for index in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(index))
                ok, frame = cap.read()
                if ok:
                    found_indices.append(int(index))
                    thumbnails.append(_gray(frame, size))
    finally:
        cap.release()
    if not thumbnails:
        raise ValueError("无法解码视频帧。")
    return np.asarray(found_indices, dtype=float) / info.fps, np.asarray(thumbnails)


def _descriptor(gray: np.ndarray) -> np.ndarray:
    # Trim only the outer border. Clipping the residual later prevents an
    # opaque logo from dominating comparisons between moving subjects.
    h, w = gray.shape
    dx, dy = max(1, w // 25), max(1, h // 25)
    values = gray[dy:h - dy, dx:w - dx].astype(np.float32).reshape(-1)
    return values - np.mean(values)


def _distance_matrix(targets: np.ndarray, references: np.ndarray) -> np.ndarray:
    aa = np.asarray([_descriptor(frame) for frame in targets])
    bb = np.asarray([_descriptor(frame) for frame in references])
    result = np.empty((len(aa), len(bb)), dtype=np.float32)
    for i, values in enumerate(aa):
        error = bb - values
        np.clip(error, -70, 70, out=error)
        result[i] = np.sqrt(np.mean(error * error, axis=1))
    return result


def _read_frame(cap: cv2.VideoCapture, info: _Video, seconds: float):
    index = int(np.clip(round(seconds * info.fps), 0, info.frames - 1))
    cap.set(cv2.CAP_PROP_POS_FRAMES, index)
    ok, frame = cap.read()
    return frame if ok else None


def _temporal_alignment(target: _Video, reference: _Video, size: tuple[int, int]):
    tt, tg = _samples(target, size)
    rt, rg = _samples(reference, size)
    distances = _distance_matrix(tg, rg)
    nearest = np.argmin(distances, axis=1)
    errors = distances[np.arange(len(tt)), nearest]
    lags = rt[nearest] - tt
    target_step = float(np.median(np.diff(tt))) if len(tt) > 1 else 1 / target.fps
    reference_step = float(np.median(np.diff(rt))) if len(rt) > 1 else 1 / reference.fps
    bin_width = max(2 / max(target.fps, reference.fps), max(target_step, reference_step) * .65)
    # A consensus across independent frames distinguishes an offset from a
    # coincidental similar pose or a large unchanging background.
    scores = []
    weights = 1 / np.maximum(errors, .5) ** 2
    for lag in lags:
        scores.append(float(np.sum(weights[np.abs(lags - lag) <= bin_width])))
    peak = int(np.argmax(scores))
    inliers = np.abs(lags - lags[peak]) <= bin_width
    coarse = float(np.median(lags[inliers]))
    # Refine on actual frame boundaries using short, bounded local searches.
    overlap_low = max(0., -coarse)
    overlap_high = min((target.frames - 1) / target.fps, (reference.frames - 1) / reference.fps - coarse)
    if overlap_high < overlap_low:
        return 0., 0., 0., {"overlap_seconds": 0., "timing_ambiguous": True}
    anchors = np.linspace(overlap_low, overlap_high, min(5, max(1, int(inliers.sum()))))
    cap_t, cap_r = cv2.VideoCapture(target.path), cv2.VideoCapture(reference.path)
    local_lags, local_errors, uniqueness = [], [], []
    try:
        radius_frames = min(12, max(2, int(math.ceil(max(target_step, reference_step) * reference.fps))))
        for anchor in anchors:
            target_index = int(np.clip(round(anchor * target.fps), 0, target.frames - 1))
            target_time = target_index / target.fps
            frame_t = _read_frame(cap_t, target, target_time)
            if frame_t is None:
                continue
            descriptor_t = _descriptor(_gray(frame_t, size))
            center = int(round((target_time + coarse) * reference.fps))
            first, last = max(0, center - radius_frames), min(reference.frames - 1, center + radius_frames)
            cap_r.set(cv2.CAP_PROP_POS_FRAMES, first)
            candidates = []
            for index in range(first, last + 1):
                ok, frame_r = cap_r.read()
                if not ok:
                    break
                residual = _descriptor(_gray(frame_r, size)) - descriptor_t
                np.clip(residual, -70, 70, out=residual)
                candidates.append((float(np.sqrt(np.mean(residual * residual))), index))
            if not candidates:
                continue
            candidates.sort()
            best_error, best_index = candidates[0]
            local_lags.append(best_index / reference.fps - target_time)
            local_errors.append(best_error)
            other_errors = [error for error, index in candidates if abs(index - best_index) >= max(2, radius_frames // 2)]
            second = min(other_errors) if other_errors else best_error
            uniqueness.append(float(np.clip((second - best_error) / max(second, .5), 0, 1)))
    finally:
        cap_t.release()
        cap_r.release()
    lag = float(np.median(local_lags)) if local_lags else coarse
    # A frame-boundary refinement can include one uncovered or cut frame.
    consistent = [value for value in local_lags if abs(value - lag) <= max(.07, 2 / reference.fps)]
    if consistent:
        lag = float(np.median(consistent))
    fit_error = float(np.median(local_errors)) if local_errors else float(np.median(errors[inliers]))
    support = float(inliers.mean())
    unique = float(np.median(uniqueness)) if uniqueness else 0.
    confidence = float(np.clip(.45 * support + .35 * math.exp(-fit_error / 10) + .2 * min(1., unique * 2), 0, 1))
    ambiguous = unique < .08 or len(consistent) < max(1, len(local_lags) // 2)
    if ambiguous:
        confidence = min(confidence, .55)
    return lag, confidence, fit_error, {
        "overlap_seconds": max(0., overlap_high - overlap_low),
        "temporal_support": support,
        "temporal_uniqueness": unique,
        "timing_ambiguous": bool(ambiguous),
        "sampled_target_frames": int(len(tt)),
        "sampled_reference_frames": int(len(rt)),
    }


def _spatial_alignment(target_frame: np.ndarray, reference_frame: np.ndarray, target: _Video):
    width = min(960, target.width)
    height = max(1, round(width * target.height / target.width))
    a = cv2.resize(reference_frame, (width, height), interpolation=cv2.INTER_AREA)
    b = cv2.resize(target_frame, (width, height), interpolation=cv2.INTER_AREA)
    # ORB is fast and sufficient for small translation/scale differences. SIFT
    # is a fallback for encodes where ORB cannot establish enough matches.
    affine = np.asarray([[1., 0., 0.], [0., 1., 0.]], dtype=np.float64)
    quality = 0.
    for detector_name in ("ORB", "SIFT"):
        if detector_name == "ORB":
            detector, norm, ratio = cv2.ORB_create(nfeatures=2200), cv2.NORM_HAMMING, .73
        elif hasattr(cv2, "SIFT_create"):
            detector, norm, ratio = cv2.SIFT_create(nfeatures=1800), cv2.NORM_L2, .7
        else:
            continue
        k1, d1 = detector.detectAndCompute(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), None)
        k2, d2 = detector.detectAndCompute(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), None)
        if d1 is None or d2 is None or len(d1) < 8 or len(d2) < 8:
            continue
        candidates = cv2.BFMatcher(norm).knnMatch(d1, d2, k=2)
        matches = [pair[0] for pair in candidates if len(pair) == 2 and pair[0].distance < ratio * pair[1].distance]
        if len(matches) < 8:
            continue
        p1 = np.float32([k1[m.queryIdx].pt for m in matches])
        p2 = np.float32([k2[m.trainIdx].pt for m in matches])
        matrix, accepted = cv2.estimateAffinePartial2D(p1, p2, method=cv2.RANSAC, ransacReprojThreshold=1.5)
        if matrix is None or accepted is None:
            continue
        scale = math.hypot(float(matrix[0, 0]), float(matrix[1, 0]))
        rotation = abs(math.degrees(math.atan2(float(matrix[1, 0]), float(matrix[0, 0]))))
        rate = float(np.mean(accepted))
        if rate < .4 or int(np.sum(accepted)) < 8 or not .5 <= scale <= 2 or rotation > .5:
            continue
        # The repair interface supports scale plus translation, not rotation.
        # Refine translation after removing tiny noisy estimated rotations.
        selected = accepted.reshape(-1).astype(bool)
        shift = np.median(p2[selected] - p1[selected] * scale, axis=0)
        # Avoid harmless subpixel resampling that would introduce differences
        # when two video encodes actually have identical geometry.
        if abs(scale - 1.) < .0004:
            scale = 1.
        shift[np.abs(shift) < .35] = 0.
        affine = np.asarray([[scale, 0., shift[0] * target.width / width],
                             [0., scale, shift[1] * target.height / height]], dtype=np.float64)
        quality = min(1., rate * min(1., int(np.sum(accepted)) / 40))
        break
    return affine, float(quality)


def _persistent_regions(target: _Video, reference: _Video, offset: float, affine: np.ndarray):
    width = min(960, target.width)
    height = max(1, round(width * target.height / target.width))
    factor_x, factor_y = width / target.width, height / target.height
    small_affine = affine.copy()
    small_affine[0, 2] *= factor_x
    small_affine[1, 2] *= factor_y
    valid = cv2.warpAffine(np.full((height, width), 255, np.uint8), small_affine, (width, height), flags=cv2.INTER_NEAREST)
    valid = cv2.erode(valid, np.ones((7, 7), np.uint8)) > 0
    low = max(0., -offset)
    high = min((target.frames - 1) / target.fps, (reference.frames - 1) / reference.fps - offset)
    if high < low:
        return [], {"region_message": "两个视频没有可靠的时间重叠。"}
    times = np.linspace(low, high, min(11, max(1, int((high - low) * target.fps) + 1)))
    cap_t, cap_r = cv2.VideoCapture(target.path), cv2.VideoCapture(reference.path)
    maps = []
    try:
        for seconds in times:
            # Quantize the target first so source and target decoding use the
            # same temporal mapping as the renderer.
            seconds = round(float(seconds) * target.fps) / target.fps
            ft = _read_frame(cap_t, target, seconds)
            fr = _read_frame(cap_r, reference, seconds + offset)
            if ft is None or fr is None:
                continue
            a = cv2.resize(fr, (width, height), interpolation=cv2.INTER_AREA)
            b = cv2.resize(ft, (width, height), interpolation=cv2.INTER_AREA)
            a = cv2.warpAffine(a, small_affine, (width, height), flags=cv2.INTER_LINEAR)
            # Small codec noise is suppressed before testing persistence.
            a = cv2.GaussianBlur(a, (3, 3), .5)
            b = cv2.GaussianBlur(b, (3, 3), .5)
            maps.append(np.max(cv2.absdiff(a, b), axis=2))
    finally:
        cap_t.release()
        cap_r.release()
    if not maps:
        return [], {"region_message": "无法提取足够的对齐帧。"}
    stack = np.asarray(maps)
    median = np.median(stack, axis=0)
    background = median[valid]
    if not background.size:
        return [], {"region_message": "空间变换后没有足够的有效画面。"}
    floor = float(np.median(background))
    mad = float(np.median(np.abs(background - floor)))
    threshold = max(10., floor + 6 * max(mad, .75))
    persistence = np.mean(stack > threshold, axis=0)
    mask = ((median > threshold) & (persistence >= .64) & valid).astype(np.uint8) * 255
    # Join letters belonging to a short overlay, without absorbing its whole
    # frame quadrant. Large or widespread differences are intentionally refused.
    close_width = max(5, int(round(width * .012)) | 1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, close_width), np.uint8))
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    mask[~valid] = 0
    changed_fraction = float(np.mean(mask > 0))
    details = {"difference_threshold": float(threshold), "difference_noise_floor": floor,
               "persistent_difference_fraction": changed_fraction, "paired_region_frames": int(len(maps))}
    if changed_fraction > .12 or floor > 18:
        details["region_message"] = "两段画面的持续差异较大，请手动画出要修复的局部区域。"
        return [], details
    number, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    candidates = []
    min_pixels = max(6, int(width * height * .000015))
    padding = max(4, round(target.width * .003))
    for label in range(1, number):
        x, y, w, h, area = [int(v) for v in stats[label]]
        fraction = w * h / (width * height)
        if area < min_pixels or w < 3 or h < 3 or fraction > .08:
            continue
        x0 = max(0, int(math.floor(x / factor_x)) - padding)
        y0 = max(0, int(math.floor(y / factor_y)) - padding)
        x1 = min(target.width, int(math.ceil((x + w) / factor_x)) + padding)
        y1 = min(target.height, int(math.ceil((y + h) / factor_y)) + padding)
        if (x1 - x0) * (y1 - y0) > target.width * target.height * .1:
            continue
        evidence = (labels == label) & (median > threshold)
        strength = float(np.mean(persistence[evidence])) if np.any(evidence) else 0.
        candidates.append({"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
                           "confidence": round(strength, 4)})
    candidates.sort(key=lambda box: box["width"] * box["height"], reverse=True)
    return candidates[:8], details


def analyze_videos(target_path: str, reference_path: str, time: float = 0) -> dict:
    """Estimate alignment and suggest small persistent replacement regions.

    Keeps a capped set of thumbnails and eleven difference maps in memory;
    full-resolution frames are decoded as needed. No video is modified.
    All returned values are JSON serializable.
    ``time`` is a preferred preview time; temporal analysis still samples both
    clips so a poor initial frame does not determine their offset.
    """
    started = _clock.monotonic()
    target, reference = _open_info(target_path), _open_info(reference_path)
    norm_factor = min(256 / target.width, 256 / target.height)
    size = (max(16, round(target.width * norm_factor)), max(16, round(target.height * norm_factor)))
    offset, confidence, error, details = _temporal_alignment(target, reference, size)
    low, high = max(0., -offset), min((target.frames - 1) / target.fps, (reference.frames - 1) / reference.fps - offset)
    preview_time = float(np.clip(float(time), low, max(low, high)))
    if high - low > .5 and preview_time == low:
        preview_time = low + (high - low) * .45
    cap_t, cap_r = cv2.VideoCapture(target.path), cv2.VideoCapture(reference.path)
    try:
        quantized = round(preview_time * target.fps) / target.fps
        ft = _read_frame(cap_t, target, quantized)
        fr = _read_frame(cap_r, reference, quantized + offset)
    finally:
        cap_t.release()
        cap_r.release()
    if ft is None or fr is None:
        raise ValueError("无法读取用于空间对齐的视频帧。")
    affine, spatial_quality = _spatial_alignment(ft, fr, target)
    regions, region_details = _persistent_regions(target, reference, offset, affine)
    region_confidences = [float(region.pop("confidence")) for region in regions]
    # Persistent differences can also be a *worse reference*, for example a
    # censored mosaic absent from the target. Do not turn such a difference
    # straight into an automatic replacement recommendation.
    from donor_guard import detect_degraded_reference
    full_reference = cv2.resize(fr, (target.width, target.height), interpolation=cv2.INTER_LANCZOS4)
    full_reference = cv2.warpAffine(full_reference, affine, (target.width, target.height), flags=cv2.INTER_LINEAR)
    candidates = np.zeros((target.height, target.width), dtype=bool)
    for region in regions:
        candidates[region["y"]:region["y"] + region["height"], region["x"]:region["x"] + region["width"]] = True
    unsafe, guard_details = detect_degraded_reference(ft, full_reference, candidates, {"enabled": True, "threshold": .65, "block_size": 16})
    safe_regions, safe_confidences, protection_regions = [], [], []
    for region, strength in zip(regions, region_confidences):
        if np.any(unsafe[region["y"]:region["y"] + region["height"], region["x"]:region["x"] + region["width"]]):
            protection_regions.append(region)
        else:
            safe_regions.append(region)
            safe_confidences.append(strength)
    regions, region_confidences = safe_regions, safe_confidences
    if spatial_quality < .35:
        confidence = min(confidence, .5)
    messages = []
    if details["timing_ambiguous"]:
        messages.append("时间匹配存在歧义，请预览确认偏移。")
    else:
        messages.append(f"参考素材时间 = 目标时间 {offset:+.3f} 秒。")
    if regions:
        messages.append(f"发现 {len(regions)} 处持续局部差异，请确认框选范围。")
    else:
        messages.append(region_details.get("region_message", "未发现可靠的持续局部差异，可手动画框。"))
    if protection_regions:
        messages.append(f"其中 {len(protection_regions)} 处原版素材疑似马赛克/细节劣化，已从修补建议中排除并列为保护建议。")
    messages.append("持续差异检测不等于字幕或水印识别；移动文字、字幕切换与原版马赛克请设置分段轨道并抽帧复核。")
    if spatial_quality < .35:
        messages.append("空间特征匹配不足，请手动确认缩放和平移。")
    uncovered_start = max(0., -offset)
    uncovered_end = max(0., target.duration + offset - reference.duration)
    if uncovered_start > 1 / target.fps:
        messages.append(f"目标开头 {uncovered_start:.3f} 秒没有对应素材，将使用素材首帧局部取材，仅适合该区域背景稳定的情况。")
    if uncovered_end > 1 / target.fps:
        messages.append(f"目标结尾 {uncovered_end:.3f} 秒没有对应素材，将使用素材尾帧局部取材，仅适合该区域背景稳定的情况。")
    center_x, center_y = (target.width - 1) / 2, (target.height - 1) / 2
    scale = float(affine[0, 0])
    return {
        "offset_seconds": float(offset),
        "scale": scale,
        "shift_x": float(affine[0, 2] - (1 - scale) * center_x),
        "shift_y": float(affine[1, 2] - (1 - scale) * center_y),
        "regions": regions,
        "protection_regions": protection_regions,
        "donor_guard_diagnostics": guard_details,
        "region_confidences": region_confidences,
        "confidence": round(float(confidence), 4),
        "message": " ".join(messages),
        "alignment_score": round(float(math.exp(-error / 15)), 4),
        "alignment_error": float(error),
        "spatial_confidence": round(spatial_quality, 4),
        "reference_scale_x": float(target.width / reference.width),
        "reference_scale_y": float(target.height / reference.height),
        "affine_matrix": affine.tolist(),
        "uncovered_start_seconds": float(uncovered_start),
        "uncovered_end_seconds": float(uncovered_end),
        "elapsed_seconds": round(_clock.monotonic() - started, 3),
        **details,
        **region_details,
    }
