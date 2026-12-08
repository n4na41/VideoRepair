"""Independent synthetic media and reproducible dynamic-repair verification.

The fixture has moving text, timed hard subtitles, a moving clear person in the
target, and a deliberately pixelated person in the reference. No original
long-form media is available: results apply to these controlled cases.

Run: python tools/verify_dynamic_repair.py
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import cv2
import imageio_ffmpeg
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
FPS = 12
FRAME_COUNT = 24
WIDTH, HEIGHT = 256, 144
PERSON_REGION = {"x": 128, "y": 40, "width": 120, "height": 72}
SUBTITLE_REGION = {"x": 24, "y": 112, "width": 204, "height": 24}


def track(track_id, mode, region, *, start=0.0, end=2.0, keyframes=None, interpolation="linear"):
    return {
        "id": track_id, "name": track_id, "mode": mode,
        "start_time": start, "end_time": end, "interpolation": interpolation,
        "keyframes": keyframes if keyframes is not None else [{"time": start, **region}],
    }


def moving_region(index):
    return {"x": 8 + 4 * index, "y": 12, "width": 64, "height": 24}


def dynamic_tracks():
    return [
        track("moving-watermark", "replace", moving_region(3), start=0.25, end=1.75,
              keyframes=[{"time": 0.25, **moving_region(3)}, {"time": 20 / FPS, **moving_region(20)}]),
        track("timed-subtitle", "replace", SUBTITLE_REGION, start=0.5, end=1.5),
        track("clear-person", "protect", PERSON_REGION),
    ]


def fixture_config(**overrides):
    result = {
        "regions": [PERSON_REGION.copy()], "tracks": dynamic_tracks(),
        "offset_seconds": 0, "scale": 1, "shift_x": 0, "shift_y": 0,
        "feather": 0, "color_match": False, "quality": "lossless",
        "edge_mode": "hold", "start_time": 0, "end_time": None,
        "mask_mode": "rectangle", "difference_threshold": 18,
        "donor_guard": {"enabled": False, "threshold": 0.65, "block_size": 16},
        "unsafe_policy": "keep_target",
    }
    result.update(overrides)
    return result


def rectangle_mask(shape, rectangles):
    mask = np.zeros(shape[:2], dtype=bool)
    for rectangle in rectangles:
        x, y, width, height = (rectangle[key] for key in ("x", "y", "width", "height"))
        mask[y:y + height, x:x + width] = True
    return mask


def expected_active_regions(index):
    # Expected schedule comes from the fixture's overlay construction, not the
    # application's interpolation or mask implementation.
    regions = [PERSON_REGION.copy()]
    if 3 <= index < 21:
        regions.append(moving_region(index))
    if 6 <= index < 18:
        regions.append(SUBTITLE_REGION.copy())
    return regions


def synthetic_frames():
    rng = np.random.default_rng(99143)
    yy, xx = np.indices((HEIGHT, WIDTH))
    background = np.stack([
        65 + ((xx * 3 + yy) % 80),
        60 + ((xx + yy * 2) % 85),
        70 + ((xx * 2 + yy * 3) % 75),
    ], axis=2).astype(np.uint8)
    background += rng.integers(0, 18, background.shape, dtype=np.uint8)
    person_texture = rng.integers(10, 230, (64, 40, 3), dtype=np.uint8)
    clean_frames, target_frames, reference_frames, text_masks = [], [], [], []
    for index in range(FRAME_COUNT):
        clean = background.copy()
        person_x = 150 + index
        cv2.circle(clean, (person_x + 12, 52), 10, (180, 165, 120), -1)
        clean[62:100, person_x:person_x + 28] = person_texture[:38, :28]
        cv2.line(clean, (person_x + 5, 96), (person_x - 5, 109), (90, 110, 210), 6)
        cv2.line(clean, (person_x + 24, 96), (person_x + 32, 109), (90, 110, 210), 6)
        reference = clean.copy()
        x, y, width, height = (PERSON_REGION[key] for key in ("x", "y", "width", "height"))
        person_patch = reference[y:y + height, x:x + width]
        coarse = cv2.resize(person_patch, (8, 5), interpolation=cv2.INTER_AREA)
        person_patch[:] = cv2.resize(coarse, (width, height), interpolation=cv2.INTER_NEAREST)
        target = clean.copy()
        glyphs = np.zeros((HEIGHT, WIDTH), dtype=np.uint8)
        if 3 <= index < 21:
            region = moving_region(index)
            cv2.putText(glyphs, "WM", (region["x"] + 3, region["y"] + 18),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, 255, 2, cv2.LINE_8)
        if 6 <= index < 18:
            cv2.putText(glyphs, "HARD SUBTITLE", (28, 130),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, 255, 2, cv2.LINE_8)
        target[glyphs > 0] = (250, 250, 250)
        clean_frames.append(clean)
        target_frames.append(target)
        reference_frames.append(reference)
        text_masks.append(glyphs > 0)
    return {"clean": clean_frames, "target": target_frames, "reference": reference_frames, "text_masks": text_masks}


def mosaic_guard_frames():
    rng = np.random.default_rng(4819)
    target = rng.integers(0, 256, (96, 128, 3), dtype=np.uint8)
    region = {"x": 16, "y": 16, "width": 96, "height": 64}
    reference = target.copy()
    patch = reference[16:80, 16:112]
    patch[:] = cv2.resize(cv2.resize(patch, (6, 4), interpolation=cv2.INTER_AREA),
                          (96, 64), interpolation=cv2.INTER_NEAREST)
    return target, reference, region


def write_lossless(path, frames, fps=FPS):
    height, width = frames[0].shape[:2]
    arguments = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}",
        "-r", str(fps), "-i", "pipe:0", "-an", "-c:v", "ffv1", "-level", "3",
        "-pix_fmt", "bgr0", str(path),
    ]
    result = subprocess.run(arguments, input=b"".join(frame.tobytes() for frame in frames),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))


def decoded_frames(path):
    capture = cv2.VideoCapture(str(path))
    frames = []
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            frames.append(frame)
    finally:
        capture.release()
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=ROOT / "diagnostics" / "dynamic_repair_verification.json")
    parser.add_argument("--from-junit", type=Path,
                        help="Summarize an already executed dynamic/engine/guard verification without rerunning it")
    args = parser.parse_args()
    import pytest

    args.report.parent.mkdir(parents=True, exist_ok=True)
    junit_path = args.from_junit or args.report.with_suffix(".junit.xml")
    started = datetime.now().astimezone().isoformat()
    if args.from_junit:
        exit_code = 0
    else:
        exit_code = pytest.main([
            str(ROOT / "tests" / "test_dynamic_repair.py"),
            str(ROOT / "tests" / "test_engine.py"),
            str(ROOT / "tests" / "test_donor_guard.py"), "-q", "--tb=short",
            "-o", "junit_family=xunit1", f"--junitxml={junit_path}",
        ])
    tests = []
    for case in ET.parse(junit_path).getroot().iter("testcase"):
        metadata = {}
        for prop in case.findall("./properties/property"):
            value = prop.attrib.get("value", "")
            try:
                metadata[prop.attrib["name"]] = json.loads(value)
            except (ValueError, TypeError):
                metadata[prop.attrib["name"]] = value
        tests.append({
            "name": case.attrib["name"], "suite": case.attrib.get("classname", ""),
            "seconds": float(case.attrib.get("time", 0)),
            "passed": case.find("failure") is None and case.find("error") is None and case.find("skipped") is None,
            "skipped": case.find("skipped") is not None,
            "metadata": metadata,
            "failure": next((node.text for node in list(case) if node.tag in ("failure", "error")), None),
        })
    if args.from_junit and any(not test["passed"] and not test["skipped"] for test in tests):
        exit_code = 1
    combined_suites = {}
    for test in tests:
        counts = combined_suites.setdefault(test["suite"], {"test_count": 0, "passed_count": 0, "skipped_count": 0})
        counts["test_count"] += 1
        counts["passed_count"] += int(test["passed"])
        counts["skipped_count"] += int(test["skipped"])
    report = {
        "started_at": started, "finished_at": datetime.now().astimezone().isoformat(),
        "command": "python tools/verify_dynamic_repair.py", "pytest_exit_code": int(exit_code),
        "passed": int(exit_code) == 0, "test_count": len(tests),
        "passed_count": sum(test["passed"] for test in tests),
        "skipped_count": sum(test["skipped"] for test in tests),
        "junit_evidence": str(junit_path.resolve()), "combined_suites": combined_suites,
        "scope": "Controlled synthetic moving overlays, timed subtitles, manual protection, heuristic donor guard; no full-length source-media guarantee.",
        "observed_limitations": [
            "Heuristic screening can conservatively reject subtitle candidates adjacent to a manually protected mosaic. keep_target preserves those target pixels and reports unresolved candidates; strict mode stops.",
            "Moving-text tracking is a proposal and stops at the controlled disappearance; arbitrary occlusion, cuts and long-form text are not covered by this fixture.",
        ],
        "tests": tests,
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "tests"}, ensure_ascii=True, indent=2))
    return int(exit_code)


if __name__ == "__main__":
    sys.exit(main())
