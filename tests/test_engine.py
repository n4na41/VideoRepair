"""Behavioral checks for local repair, using independent frames and real media.

Run with ``python -m pytest -q`` from the project directory. The optional
real-media checks use the two supplied videos when they are still available.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import threading

import cv2
import imageio_ffmpeg
import numpy as np
import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import repair_engine as engine  # noqa: E402


def config(**overrides):
    values = {
        "regions": [{"x": 9, "y": 7, "width": 20, "height": 16}],
        "offset_seconds": 0.0,
        "scale": 1.0,
        "shift_x": 0.0,
        "shift_y": 0.0,
        "feather": 0,
        "color_match": False,
        "quality": "lossless",
        "edge_mode": "hold",
        "start_time": 0.0,
        "end_time": None,
    }
    values.update(overrides)
    return values


def region_mask(shape, regions):
    mask = np.zeros(shape[:2], dtype=bool)
    for region in regions:
        x, y, width, height = (
            region[key] for key in ("x", "y", "width", "height")
        )
        mask[y : y + height, x : x + width] = True
    return mask


def decoded_frames(path):
    capture = cv2.VideoCapture(str(path))
    assert capture.isOpened(), f"Cannot open {path}"
    result = []
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            result.append(frame)
    finally:
        capture.release()
    assert result, f"No frames decoded from {path}"
    return result


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def decoded_audio(path):
    completed = subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-i", str(path), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "48000",
            "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    return np.frombuffer(completed.stdout, dtype="<i2")


def write_lossless(path, frames, fps=8, audio=False):
    height, width = frames[0].shape[:2]
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
    ]
    if audio:
        command += [
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        ]
    command += ["-map", "0:v:0"]
    if audio:
        command += ["-map", "1:a:0", "-c:a", "pcm_s16le", "-shortest"]
    command += ["-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0", str(path)]
    completed = subprocess.run(
        command,
        input=b"".join(frame.tobytes() for frame in frames),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")


@pytest.fixture
def media(tmp_path):
    rng = np.random.default_rng(917)
    target_frames = [rng.integers(0, 256, (48, 64, 3), dtype=np.uint8) for _ in range(12)]
    reference_frames = [
        np.full((48, 64, 3), (10 + index * 9, 180 - index * 7, 40 + index * 11), dtype=np.uint8)
        for index in range(12)
    ]
    target_path = tmp_path / "target.mkv"
    reference_path = tmp_path / "reference.mkv"
    short_path = tmp_path / "short-reference.mkv"
    write_lossless(target_path, target_frames, audio=True)
    write_lossless(reference_path, reference_frames)
    write_lossless(short_path, reference_frames[:6])
    return {
        "target": target_path,
        "reference": reference_path,
        "short": short_path,
        "target_frames": target_frames,
        "reference_frames": reference_frames,
        "output": tmp_path / "repaired.mkv",
    }


def test_hard_replacement_changes_only_requested_regions_and_never_inputs():
    rng = np.random.default_rng(22)
    target = rng.integers(0, 256, (48, 64, 3), dtype=np.uint8)
    reference = rng.integers(0, 256, (48, 64, 3), dtype=np.uint8)
    target_before, reference_before = target.copy(), reference.copy()
    settings = config(regions=[
        {"x": 3, "y": 5, "width": 12, "height": 9},
        {"x": 45, "y": 30, "width": 19, "height": 18},
    ])
    mask = region_mask(target.shape, settings["regions"])

    repaired = engine.composite_frame(target, reference, settings)

    np.testing.assert_array_equal(repaired[~mask], target_before[~mask])
    np.testing.assert_array_equal(repaired[mask], reference_before[mask])
    np.testing.assert_array_equal(target, target_before)
    np.testing.assert_array_equal(reference, reference_before)
    assert repaired.dtype == np.uint8
    assert repaired.shape == target.shape


@pytest.mark.parametrize("feather", [1, 4, 30])
@pytest.mark.parametrize("color_match", [False, True])
def test_feather_and_color_matching_never_modify_pixels_outside_regions(feather, color_match):
    rng = np.random.default_rng(28)
    target = rng.integers(20, 160, (48, 64, 3), dtype=np.uint8)
    reference = rng.integers(80, 240, (48, 64, 3), dtype=np.uint8)
    settings = config(feather=feather, color_match=color_match)
    mask = region_mask(target.shape, settings["regions"])

    repaired = engine.composite_frame(target, reference, settings)

    np.testing.assert_array_equal(repaired[~mask], target[~mask])
    assert np.any(repaired[mask] != target[mask]), "The selected patch was never repaired"


def test_feather_blends_at_inner_edge_and_keeps_center_from_reference():
    target = np.zeros((48, 64, 3), dtype=np.uint8)
    reference = np.full_like(target, 240)
    settings = config(feather=3)

    repaired = engine.composite_frame(target, reference, settings)

    assert 0 <= int(repaired[7, 9, 0]) < 240
    np.testing.assert_array_equal(repaired[14, 18], [240, 240, 240])


def test_overlapping_same_region_does_not_apply_feather_twice():
    target = np.zeros((48, 64, 3), dtype=np.uint8)
    reference = np.full_like(target, 240)
    settings = config(feather=5)
    single = engine.composite_frame(target, reference, settings)
    duplicated = config(feather=5, regions=settings["regions"] * 2)

    np.testing.assert_array_equal(
        engine.composite_frame(target, reference, duplicated), single
    )


def test_reference_with_different_resolution_fills_selected_target_coordinates():
    target = np.zeros((48, 64, 3), dtype=np.uint8)
    reference = np.full((12, 16, 3), (44, 155, 211), dtype=np.uint8)
    settings = config(regions=[{"x": 50, "y": 34, "width": 12, "height": 12}])
    mask = region_mask(target.shape, settings["regions"])

    repaired = engine.composite_frame(target, reference, settings)

    np.testing.assert_array_equal(repaired[mask], np.tile([44, 155, 211], (mask.sum(), 1)))
    np.testing.assert_array_equal(repaired[~mask], target[~mask])


def test_positive_translation_moves_reference_patch_right_and_down():
    target = np.full((32, 40, 3), 77, dtype=np.uint8)
    reference = np.zeros_like(target)
    reference[8:12, 7:13] = (20, 190, 250)
    settings = config(
        regions=[{"x": 0, "y": 0, "width": 40, "height": 32}],
        shift_x=5, shift_y=3,
    )

    repaired = engine.composite_frame(target, reference, settings)

    np.testing.assert_array_equal(repaired[11:15, 12:18], reference[8:12, 7:13])
    np.testing.assert_array_equal(repaired[8:10, 7:11], 0)


def test_scale_is_around_frame_center():
    target = np.zeros((40, 40, 3), dtype=np.uint8)
    reference = np.zeros_like(target)
    reference[15:25, 15:25] = (70, 170, 230)
    settings = config(
        regions=[{"x": 0, "y": 0, "width": 40, "height": 40}],
        scale=2,
    )

    repaired = engine.composite_frame(target, reference, settings)

    np.testing.assert_array_equal(repaired[12:28, 12:28], np.tile([70, 170, 230], (16, 16, 1)))
    np.testing.assert_array_equal(repaired[:8], 0)
    np.testing.assert_array_equal(repaired[-8:], 0)


def test_probe_and_read_frame_report_real_stream_properties(media):
    info = engine.probe_video(str(media["target"]))

    assert (info["width"], info["height"], info["frames"]) == (64, 48, 12)
    assert info["fps"] == pytest.approx(8)
    assert info["duration"] == pytest.approx(1.5, abs=0.1)
    assert info["has_audio"] is True
    np.testing.assert_array_equal(
        engine.read_frame(str(media["target"]), 0.25), media["target_frames"][2]
    )


@pytest.mark.parametrize("change", [
    {"regions": []},
    {"regions": [{"x": 60, "y": 2, "width": 12, "height": 10}]},
    {"regions": [{"x": -1, "y": 2, "width": 12, "height": 10}]},
    {"regions": [{"x": 1, "y": 2, "width": 0, "height": 10}]},
    {"scale": 0},
    {"scale": float("nan")},
    {"offset_seconds": float("inf")},
    {"feather": -1},
    {"start_time": 1, "end_time": 0.5},
])
def test_invalid_configuration_is_rejected(media, change):
    target_info = engine.probe_video(str(media["target"]))
    reference_info = engine.probe_video(str(media["reference"]))

    with pytest.raises((ValueError, TypeError)):
        engine.validate_config(config(**change), target_info, reference_info)


def test_lossless_export_preserves_all_unselected_pixels_audio_and_source_files(media):
    settings = config(regions=[
        {"x": 9, "y": 7, "width": 20, "height": 16},
        {"x": 45, "y": 30, "width": 19, "height": 18},
    ])
    hashes_before = {name: file_hash(media[name]) for name in ("target", "reference")}
    progress = []

    stats = engine.export_video(
        str(media["target"]), str(media["reference"]), str(media["output"]),
        settings, lambda *args, **kwargs: progress.append((args, kwargs)), threading.Event(),
    )

    result_frames = decoded_frames(media["output"])
    assert len(result_frames) == len(media["target_frames"])
    mask = region_mask(result_frames[0].shape, settings["regions"])
    for index, frame in enumerate(result_frames):
        np.testing.assert_array_equal(frame[~mask], media["target_frames"][index][~mask])
        np.testing.assert_array_equal(frame[mask], media["reference_frames"][index][mask])
    assert engine.probe_video(str(media["output"]))["has_audio"] is True
    source_audio = decoded_audio(media["target"])
    output_audio = decoded_audio(media["output"])
    common_samples = min(source_audio.size, output_audio.size)
    assert common_samples >= 48000, "Export lost most of the source audio"
    np.testing.assert_array_equal(output_audio[:common_samples], source_audio[:common_samples])
    assert progress, "Export never reported progress"
    assert isinstance(stats, dict)
    assert {name: file_hash(media[name]) for name in hashes_before} == hashes_before


def test_reference_offset_and_hold_use_expected_frames_when_reference_is_short(media):
    settings = config(offset_seconds=0.25, edge_mode="hold")

    engine.export_video(
        str(media["target"]), str(media["short"]), str(media["output"]),
        settings, lambda *args, **kwargs: None, threading.Event(),
    )

    result_frames = decoded_frames(media["output"])
    assert len(result_frames) == 12
    mask = region_mask(result_frames[0].shape, settings["regions"])
    for index, frame in enumerate(result_frames):
        reference_index = min(index + 2, 5)
        np.testing.assert_array_equal(frame[mask], media["reference_frames"][reference_index][mask])
        np.testing.assert_array_equal(frame[~mask], media["target_frames"][index][~mask])


def test_strict_reference_boundary_rejects_missing_material(media):
    target_info = engine.probe_video(str(media["target"]))
    reference_info = engine.probe_video(str(media["short"]))

    with pytest.raises(ValueError):
        engine.validate_config(config(edge_mode="error"), target_info, reference_info)


def test_negative_reference_offset_holds_first_material_frame(media):
    settings = config(offset_seconds=-0.25, edge_mode="hold")

    engine.export_video(
        str(media["target"]), str(media["reference"]), str(media["output"]),
        settings, lambda *args, **kwargs: None, threading.Event(),
    )

    result_frames = decoded_frames(media["output"])
    assert len(result_frames) == 12
    mask = region_mask(result_frames[0].shape, settings["regions"])
    for index, frame in enumerate(result_frames):
        reference_index = max(index - 2, 0)
        np.testing.assert_array_equal(frame[mask], media["reference_frames"][reference_index][mask])
        np.testing.assert_array_equal(frame[~mask], media["target_frames"][index][~mask])


def test_cropped_export_uses_absolute_target_time_for_reference_offset(media):
    settings = config(start_time=0.375, end_time=1.0, offset_seconds=0.25)

    stats = engine.export_video(
        str(media["target"]), str(media["reference"]), str(media["output"]),
        settings, lambda *args, **kwargs: None, threading.Event(),
    )

    result_frames = decoded_frames(media["output"])
    assert len(result_frames) == 5
    assert stats["duration"] == pytest.approx(5 / 8)
    mask = region_mask(result_frames[0].shape, settings["regions"])
    for local_index, frame in enumerate(result_frames):
        target_index = local_index + 3
        np.testing.assert_array_equal(frame[~mask], media["target_frames"][target_index][~mask])
        np.testing.assert_array_equal(frame[mask], media["reference_frames"][target_index + 2][mask])


def test_export_refuses_to_replace_source_video(media):
    before = file_hash(media["target"])

    with pytest.raises(ValueError):
        engine.export_video(
            str(media["target"]), str(media["reference"]), str(media["target"]), config()
        )

    assert file_hash(media["target"]) == before


def test_cancelled_export_does_not_leave_an_output_video(media):
    cancellation = threading.Event()
    cancellation.set()

    with pytest.raises(engine.RepairCancelled):
        engine.export_video(
            str(media["target"]), str(media["reference"]), str(media["output"]),
            config(), lambda *args, **kwargs: None, cancellation,
        )

    assert not media["output"].exists()


REAL_ORIGINAL = Path(os.environ.get("VIDEO_REPAIR_TEST_REFERENCE", str(Path.home() / "Downloads" / "原版.mp4")))
REAL_TARGET = Path(os.environ.get("VIDEO_REPAIR_TEST_TARGET", str(Path.home() / "Downloads" / "水印.mp4")))


@pytest.mark.skipif(
    not REAL_ORIGINAL.is_file() or not REAL_TARGET.is_file(),
    reason="The two user-provided real-media samples are unavailable on this machine",
)
@pytest.mark.parametrize("time", [0.0, 0.5, 2.0, 4.0])
def test_user_media_main_subject_is_pixel_identical_outside_repair_region(time):
    target = engine.read_frame(str(REAL_TARGET), time)
    reference = engine.read_frame(str(REAL_ORIGINAL), time)
    target_before = target.copy()
    settings = config(
        regions=[{"x": 35, "y": 20, "width": 313, "height": 65}],
        feather=4,
    )
    mask = region_mask(target.shape, settings["regions"])

    repaired = engine.composite_frame(target, reference, settings)

    np.testing.assert_array_equal(repaired[~mask], target_before[~mask])
    np.testing.assert_array_equal(target, target_before)
    assert np.any(repaired[mask] != target_before[mask])
