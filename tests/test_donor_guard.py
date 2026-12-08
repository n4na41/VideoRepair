"""Behavioral counterexamples for conservative reference-patch screening."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from donor_guard import detect_degraded_reference  # noqa: E402


def scene(width=120, height=80, seed=5):
    """A structured, colored, midtone scene with detail at several scales."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[:height, :width]
    broad = cv2.GaussianBlur(rng.normal(0, 28, (height, width)).astype(np.float32), (0, 0), 3)
    fine = rng.normal(0, 12, (height, width)).astype(np.float32)
    light = 112 + 24 * np.sin(x / 9) + 17 * np.cos(y / 7) + broad + fine
    return np.stack((np.clip(light + 17 * np.sin(y / 11), 25, 192),
                     np.clip(light + 12, 25, 192), np.clip(light - 10, 25, 192)), axis=2).astype(np.uint8)


def pixelate(frame, box, size=8):
    result = frame.copy()
    x, y, width, height = box
    region = result[y:y + height, x:x + width]
    small = cv2.resize(region, (max(1, width // size), max(1, height // size)), interpolation=cv2.INTER_AREA)
    result[y:y + height, x:x + width] = cv2.resize(small, (width, height), interpolation=cv2.INTER_NEAREST)
    return result


def rectangle_mask(shape, box):
    mask = np.zeros(shape[:2], bool)
    x, y, width, height = box
    mask[y:y + height, x:x + width] = True
    return mask


def test_reference_mosaic_is_skipped_over_one_second_of_small_moving_frames():
    clean = scene()
    protected = rectangle_mask(clean.shape, (32, 16, 64, 48))
    candidates = rectangle_mask(clean.shape, (20, 8, 88, 64))
    recalls = []
    for index in range(12):
        target = np.roll(clean, index % 3, axis=1)
        reference = pixelate(target, (24, 8, 80, 64), size=8)
        cv2.putText(target, "TEXT", (15 + index % 5, 51), cv2.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1, cv2.LINE_AA)
        unsafe, diagnostics = detect_degraded_reference(target, reference, candidates, {})
        assert unsafe.dtype == bool
        assert not unsafe[~candidates].any()
        recalls.append(float(np.mean(unsafe[protected])))
        # The intended compositor keeps target pixels wherever a donor was
        # rejected, with zero feather alpha at and outside the protected edge.
        alpha = candidates.astype(np.float32)
        alpha[unsafe] = 0
        result = np.rint(target * (1 - alpha[:, :, None]) + reference * alpha[:, :, None]).astype(np.uint8)
        assert np.array_equal(result[unsafe], target[unsafe])
        assert np.array_equal(result[~candidates], target[~candidates])
        json.dumps(diagnostics, allow_nan=False)
    assert min(recalls) >= .70, recalls


def test_white_subtitles_on_a_plain_reference_do_not_imply_lost_detail():
    reference = np.full((80, 120, 3), (82, 91, 106), np.uint8)
    candidates = rectangle_mask(reference.shape, (4, 14, 112, 52))
    for index in range(12):
        target = reference.copy()
        cv2.putText(target, "SUBTITLE", (3 + index % 4, 46), cv2.FONT_HERSHEY_SIMPLEX, .47, (8, 8, 8), 3, cv2.LINE_AA)
        cv2.putText(target, "SUBTITLE", (3 + index % 4, 46), cv2.FONT_HERSHEY_SIMPLEX, .47, (255, 255, 255), 1, cv2.LINE_AA)
        unsafe, _ = detect_degraded_reference(target, reference, candidates, {})
        assert not unsafe.any()


def test_guard_preserves_target_in_a_real_one_second_video_roundtrip(tmp_path):
    target_path, reference_path = tmp_path / "target.avi", tmp_path / "reference.avi"
    writers = [cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"FFV1"), 12, (120, 80))
               for path in (target_path, reference_path)]
    assert all(writer.isOpened() for writer in writers)
    try:
        for index in range(12):
            target = np.roll(scene(), index % 3, axis=1)
            reference = pixelate(target, (24, 8, 80, 64), 8)
            cv2.putText(target, "TEXT", (15 + index % 5, 51), cv2.FONT_HERSHEY_SIMPLEX, .55,
                        (255, 255, 255), 1, cv2.LINE_AA)
            writers[0].write(target)
            writers[1].write(reference)
    finally:
        for writer in writers:
            writer.release()
    captures = [cv2.VideoCapture(str(path)) for path in (target_path, reference_path)]
    inspected = 0
    try:
        while True:
            ok, target = captures[0].read()
            rok, reference = captures[1].read()
            assert ok == rok
            if not ok:
                break
            candidates = rectangle_mask(target.shape, (20, 8, 88, 64))
            core = rectangle_mask(target.shape, (32, 16, 64, 48))
            unsafe, _ = detect_degraded_reference(target, reference, candidates, {})
            assert np.mean(unsafe[core]) >= .70
            allowed = candidates & ~unsafe
            output = target.copy()
            output[allowed] = reference[allowed]
            assert np.array_equal(output[unsafe], target[unsafe])
            assert np.array_equal(output[~candidates], target[~candidates])
            inspected += 1
    finally:
        for capture in captures:
            capture.release()
    assert inspected == 12


@pytest.mark.parametrize("kind", ["constant", "ramp", "cloud", "soft_noise"])
def test_low_texture_natural_backgrounds_are_not_all_rejected(kind):
    y, x = np.mgrid[:80, :120]
    rng = np.random.default_rng(71)
    if kind == "constant":
        gray = np.full((80, 120), 140, np.float32)
    elif kind == "ramp":
        gray = 80 + x * .55 + y * .12
    elif kind == "cloud":
        gray = 105 + 17 * np.sin(x / 29) + 13 * np.cos(y / 19)
    else:
        gray = 100 + cv2.GaussianBlur(rng.normal(0, 20, (80, 120)).astype(np.float32), (0, 0), 3)
    reference = np.repeat(np.clip(gray, 0, 255).astype(np.uint8)[:, :, None], 3, axis=2)
    target = np.clip(reference.astype(np.int16) + 2 + rng.integers(-1, 2, reference.shape), 0, 255).astype(np.uint8)
    cv2.putText(target, "TEXT", (20, 45), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1, cv2.LINE_AA)
    candidates = rectangle_mask(reference.shape, (8, 8, 104, 64))
    unsafe, diagnostics = detect_degraded_reference(target, reference, candidates, {})
    assert np.mean(unsafe[candidates]) < .10, diagnostics


def test_reference_with_a_substantial_blur_loses_distributed_target_detail():
    target = scene(160, 112)
    reference = cv2.GaussianBlur(target, (0, 0), 4)
    candidates = rectangle_mask(target.shape, (32, 24, 96, 64))
    unsafe, diagnostics = detect_degraded_reference(target, reference, candidates, {})
    assert np.mean(unsafe[candidates]) >= .75, diagnostics
    assert any(region["reason"] == "detail_loss" for region in diagnostics["regions"])


def test_real_geometric_grid_with_a_subtitle_is_not_itself_a_mosaic():
    reference = np.full((128, 192, 3), 125, np.uint8)
    for x in range(0, 192, 8):
        cv2.line(reference, (x, 0), (x, 127), (80, 80, 80), 1)
    for y in range(0, 128, 8):
        cv2.line(reference, (0, y), (191, y), (80, 80, 80), 1)
    target = reference.copy()
    cv2.putText(target, "TILES", (20, 70), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2, cv2.LINE_AA)
    unsafe, diagnostics = detect_degraded_reference(target, reference, np.ones(target.shape[:2], bool), {})
    assert not unsafe.any(), diagnostics


def test_identical_reference_and_disabled_guard_leave_no_unsafe_pixels():
    target = pixelate(scene(), (16, 8, 88, 64))
    candidates = rectangle_mask(target.shape, (16, 8, 88, 64))
    assert not detect_degraded_reference(target, target, candidates, {})[0].any()
    unsafe, diagnostics = detect_degraded_reference(scene(), target, candidates, {"enabled": False})
    assert not unsafe.any()
    assert diagnostics["decision"] == "disabled"


def test_empty_disjoint_and_sparse_candidates_are_never_expanded_or_mutated():
    target = scene(384, 216)
    reference = pixelate(target, (24, 16, 80, 64))
    candidates = np.zeros(target.shape[:2], bool)
    assert not detect_degraded_reference(target, reference, candidates, {})[0].any()
    candidates[20:72:2, 28:96:2] = True
    candidates[180:188, 320:330] = True
    original = (target.copy(), reference.copy(), candidates.copy())
    unsafe, _ = detect_degraded_reference(target, reference, candidates, {})
    assert unsafe.any()
    assert not unsafe[~candidates].any()
    assert all(np.array_equal(before, after) for before, after in zip(original, (target, reference, candidates)))


def test_large_candidate_request_fails_closed_without_global_feature_analysis():
    target = scene(640, 360)
    candidates = np.ones(target.shape[:2], bool)
    unsafe, diagnostics = detect_degraded_reference(target, target.copy(), candidates, {})
    assert np.array_equal(unsafe, candidates)
    assert diagnostics["analysis_limited"] is True
    assert diagnostics["checked_tiles"] == 0


@pytest.mark.parametrize("config", [{"threshold": float("nan")}, {"threshold": -1}, {"block_size": 0}, {"block_size": 15.5}, {"enabled": "yes"}])
def test_invalid_configuration_is_not_silently_accepted(config):
    target = scene()
    with pytest.raises(ValueError):
        detect_degraded_reference(target, target, np.ones(target.shape[:2], bool), config)


def test_invalid_frame_or_mask_geometry_is_rejected():
    target = scene()
    with pytest.raises(ValueError):
        detect_degraded_reference(target, target[:, 1:], np.ones(target.shape[:2], bool), {})
    with pytest.raises(ValueError):
        detect_degraded_reference(target, target, np.ones(target.shape[:2], np.uint8), {})
