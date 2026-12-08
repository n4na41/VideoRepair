"""Independently verify the two full-length example exports.

This script deliberately does not import the repair engine. It decodes every
frame, calculates the expected local blend from the sample contract, compares
audio payload/PCM hashes, and checks the immutable input-file baselines.

Usage: python tools/verify_sample.py
"""

from __future__ import annotations

import argparse
from datetime import datetime
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

import cv2
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
INPUT_BASELINES = {
    "target": "88a6b16e1b41c98a64f42cfb65a01d142e66b01ee5f6359741e5abd0f42a3c8c",
    "reference": "b927a48a89b793da341f5757247e36df9c58dfa6d1f478eb295c0046a5560cac",
}
AUDIO_BASELINES = {
    "compressed_stream_sha256": "d26aec94a0116860a01aab20d632b10d93918d8f075fdfbbc12a3eaada41abd7",
    "decoded_pcm_s16le_sha256": "ded30ed14fdef488641666ebdc34aa52cf59e740f28fde6ea559f1832e12e293",
    "decoded_pcm_bytes": 958464,
}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def ffmpeg_bytes(arguments):
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout


def audio_hashes(path):
    compressed = ffmpeg_bytes([
        "-i", str(path), "-map", "0:a:0", "-c:a", "copy",
        "-f", "hash", "-hash", "sha256", "pipe:1",
    ]).decode().strip().split("=", 1)[1]
    pcm = ffmpeg_bytes([
        "-i", str(path), "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le",
        "-f", "s16le", "pipe:1",
    ])
    return {
        "compressed_stream_sha256": compressed,
        "decoded_pcm_s16le_sha256": hashlib.sha256(pcm).hexdigest(),
        "decoded_pcm_bytes": len(pcm),
    }


def packet_metadata(path):
    """Read packet time ranges without needing a separately installed ffprobe."""
    text = ffmpeg_bytes([
        "-i", str(path), "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
        "-f", "framehash", "-hash", "sha256", "pipe:1",
    ]).decode()
    streams = {}
    for line in text.splitlines():
        match = re.match(r"#(tb|media_type|codec_id|dimensions|sample_rate) (\d+):\s*(.+)", line)
        if match:
            key, index, value = match.groups()
            streams.setdefault(int(index), {})[key] = value
        elif line and not line.startswith("#"):
            index, dts, pts, duration, size, _digest = [part.strip() for part in line.split(",", 5)]
            stream = streams.setdefault(int(index), {})
            stream.setdefault("packets", []).append((int(pts), int(duration)))
    result = {}
    for stream in streams.values():
        time_base = Fraction(stream.pop("tb"))
        packets = stream.pop("packets")
        first = min(pts for pts, _duration in packets) * time_base
        end = max(pts + duration for pts, duration in packets) * time_base
        stream.update({
            "time_base": str(time_base),
            "packets": len(packets),
            "first_packet_pts_seconds": float(first),
            "end_seconds": float(end),
            "playable_duration_seconds": float(end - max(0, first)),
        })
        result[stream["media_type"]] = stream
    return result


def video_info(path):
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise RuntimeError(f"Cannot open video: {path}")
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = capture.get(cv2.CAP_PROP_FPS)
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    finally:
        capture.release()
    return {
        "width": width,
        "height": height,
        "fps": fps,
        "reported_frames": count,
        "video_duration_seconds": count / fps,
    }


def decode_count(path):
    capture = cv2.VideoCapture(str(path))
    count = 0
    try:
        while True:
            ok, _frame = capture.read()
            if not ok:
                break
            count += 1
    finally:
        capture.release()
    return count


def expected_alpha(width, height, feather):
    if feather == 0:
        return np.ones((height, width, 1), dtype=np.float64)
    # Distance is measured inward: the selected rectangle never grows.
    horizontal = np.minimum(np.arange(width) + 1, width - np.arange(width))
    vertical = np.minimum(np.arange(height) + 1, height - np.arange(height))
    distance = np.minimum(vertical[:, None], horizontal[None, :])
    fraction = np.minimum(1.0, distance / (feather + 1.0))
    return (3 * fraction**2 - 2 * fraction**3)[:, :, None]


def save_comparison(path, before, after, region, frame_index, fps):
    x, y, width, height = (region[key] for key in ("x", "y", "width", "height"))
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if not font_path.is_file():
        raise RuntimeError("The comparison image requires Microsoft YaHei at C:/Windows/Fonts/msyh.ttc")
    title_font = ImageFont.truetype(str(font_path), 32)
    label_font = ImageFont.truetype(str(font_path), 25)
    text_font = ImageFont.truetype(str(font_path), 21)
    canvas = Image.new("RGB", (1600, 1020), "#f2f5fa")
    draw = ImageDraw.Draw(canvas)
    draw.text((32, 22), "原版素材局部修复 · 水印视频主体完整保留", font=title_font, fill="#172a46")
    draw.text((32, 70), f"第 {frame_index + 1} 帧 / {frame_index / fps:.3f} 秒  |  仅替换左上角 {width} × {height} 像素区域", font=text_font, fill="#52657e")
    columns = [(32, before, "修复前 · 用户提供的水印视频"), (816, after, "修复后 · FFV1 无损成品")]
    for left, frame, label in columns:
        draw.text((left, 116), label, font=label_font, fill="#172a46")
        image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        thumbnail = image.resize((752, 423), Image.Resampling.LANCZOS)
        thumbnail_draw = ImageDraw.Draw(thumbnail)
        ratio = 752 / frame.shape[1]
        thumbnail_draw.rectangle(
            (round(x * ratio), round(y * ratio), round((x + width) * ratio), round((y + height) * ratio)),
            outline="#e58818", width=2,
        )
        canvas.paste(thumbnail, (left, 163))
        draw.text((left, 609), "左上角局部放大", font=label_font, fill="#172a46")
        crop = image.crop((max(0, x - 20), max(0, y - 12), x + width + 20, y + height + 20))
        crop = crop.resize((752, 204), Image.Resampling.LANCZOS)
        canvas.paste(crop, (left, 656))
    draw.rounded_rectangle((32, 892, 1568, 988), radius=14, fill="#e5f0eb")
    draw.text((54, 908), "全 149 帧核验：框选区域外 0 像素改变；音频压缩流与解码 PCM 的 SHA-256 均一致。", font=text_font, fill="#235743")
    draw.text((54, 945), "目标前 30 帧使用原版首帧局部取材；之后按原版帧号 = 目标帧号 − 30 匹配。", font=text_font, fill="#235743")
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, default=Path.home() / "Downloads" / "水印.mp4")
    parser.add_argument("--reference", type=Path, default=Path.home() / "Downloads" / "原版.mp4")
    parser.add_argument("--lossless", type=Path, default=ROOT / "examples" / "水印_局部修复.mkv")
    parser.add_argument("--high-quality", type=Path, default=ROOT / "examples" / "水印_局部修复.mp4")
    parser.add_argument("--api-result", type=Path, default=ROOT / "diagnostics" / "api_sample_result.json")
    parser.add_argument("--report", type=Path, default=ROOT / "diagnostics" / "final_verification.json")
    parser.add_argument("--image", type=Path, default=ROOT / "diagnostics" / "before_after.png")
    args = parser.parse_args()
    cv2.setNumThreads(4)
    report = {
        "verified_at": datetime.now().astimezone().isoformat(),
        "verification_tool": str(Path(__file__).resolve()),
        "independent_of_repair_engine": True,
        "paths": {key: str(getattr(args, key).resolve()) for key in ("target", "reference", "lossless", "high_quality")},
        "checks": {},
    }
    checks = report["checks"]

    def check(name, success):
        checks[name] = bool(success)

    before_hashes = {key: sha256_file(getattr(args, key)) for key in INPUT_BASELINES}
    report["input_files"] = {}
    for key, expected in INPUT_BASELINES.items():
        report["input_files"][key] = {"expected_sha256": expected, "sha256_before_verification": before_hashes[key]}
        check(f"{key}_input_matches_original_baseline", before_hashes[key] == expected)

    api_result = json.loads(args.api_result.read_text(encoding="utf-8"))
    settings = api_result["config"]
    region = settings["regions"][0]
    report["config"] = settings
    check("expected_single_region", settings["regions"] == [{"x": 36, "y": 20, "width": 314, "height": 64}])
    check("expected_spatial_settings", settings["scale"] == 1 and settings["shift_x"] == 0 and settings["shift_y"] == 0 and not settings["color_match"])
    check("expected_feather", settings["feather"] == 3)
    info = video_info(args.target)
    report["target_video"] = info
    check("expected_reference_offset", math.isclose(settings["offset_seconds"], -30 / info["fps"], abs_tol=1e-9))

    x, y, width, height = (region[key] for key in ("x", "y", "width", "height"))
    mask = np.zeros((info["height"], info["width"]), dtype=bool)
    mask[y : y + height, x : x + width] = True
    alpha = expected_alpha(width, height, settings["feather"])
    captures = {key: cv2.VideoCapture(str(getattr(args, key))) for key in ("target", "reference", "lossless")}
    frames = []
    selected_reference = None
    selected_reference_index = -1
    comparison = None
    try:
        for index in range(149):
            target_ok, target = captures["target"].read()
            output_ok, repaired = captures["lossless"].read()
            if not target_ok or not output_ok:
                check("all_expected_frames_readable", False)
                break
            # The sample's independently established match is exactly -30 frames.
            reference_index = max(0, index - 30)
            while selected_reference_index < reference_index:
                reference_ok, selected_reference = captures["reference"].read()
                if not reference_ok:
                    raise RuntimeError(f"Missing reference frame {reference_index}")
                selected_reference_index += 1
            diff = cv2.absdiff(target, repaired)
            changed = np.any(diff != 0, axis=2)
            outside_changed = int(np.count_nonzero(changed & ~mask))
            target_patch = target[y : y + height, x : x + width]
            reference_patch = selected_reference[y : y + height, x : x + width]
            actual_patch = repaired[y : y + height, x : x + width]
            expected_patch = np.rint(target_patch * (1 - alpha) + reference_patch * alpha).clip(0, 255).astype(np.uint8)
            patch_diff = cv2.absdiff(expected_patch, actual_patch)
            interior = alpha[:, :, 0] == 1
            frames.append({
                "target_frame_index": index,
                "reference_frame_index": reference_index,
                "reference_boundary_held": index < 30,
                "outside_changed_pixels": outside_changed,
                "outside_max_channel_difference": int(diff[~mask].max()),
                "local_blend_changed_pixels": int(np.count_nonzero(np.any(patch_diff != 0, axis=2))),
                "interior_reference_changed_pixels": int(np.count_nonzero(np.any(actual_patch[interior] != reference_patch[interior], axis=1))),
            })
            if index == 80:
                comparison = (target.copy(), repaired.copy())
        extra_target, _ = captures["target"].read()
        extra_output, _ = captures["lossless"].read()
        check("no_extra_target_or_lossless_frames", not extra_target and not extra_output)
    finally:
        for capture in captures.values():
            capture.release()

    lossless_metadata = {**video_info(args.lossless), "packet_streams": packet_metadata(args.lossless)}
    report["lossless_video"] = {
        **lossless_metadata,
        "decoded_frames": len(frames),
        "selected_pixels_per_frame": int(mask.sum()),
        "unselected_pixels_per_frame": int((~mask).sum()),
        "replaced_area_ratio": float(mask.mean()),
        "outside_changed_pixels_all_frames": sum(frame["outside_changed_pixels"] for frame in frames),
        "local_blend_changed_pixels_all_frames": sum(frame["local_blend_changed_pixels"] for frame in frames),
        "clamped_reference_frames": sum(frame["reference_boundary_held"] for frame in frames),
        "per_frame": frames,
        "sha256": sha256_file(args.lossless),
    }
    check("lossless_all_149_frames_decoded", len(frames) == 149)
    check("lossless_dimensions_1920x1080", (lossless_metadata["width"], lossless_metadata["height"]) == (1920, 1080))
    check("lossless_outside_pixels_identical_all_frames", all(frame["outside_changed_pixels"] == 0 for frame in frames))
    check("lossless_expected_reference_and_feather_all_frames", all(frame["local_blend_changed_pixels"] == 0 for frame in frames))
    check("lossless_reference_interior_identical_all_frames", all(frame["interior_reference_changed_pixels"] == 0 for frame in frames))
    check("exactly_30_reference_boundary_held_frames", sum(frame["reference_boundary_held"] for frame in frames) == 30)

    audio = {key: audio_hashes(getattr(args, key)) for key in ("target", "lossless")}
    report["audio"] = {"expected_baselines": AUDIO_BASELINES, **audio}
    check("target_audio_matches_immutable_baseline", audio["target"] == AUDIO_BASELINES)
    check("lossless_audio_compressed_payload_identical", audio["lossless"]["compressed_stream_sha256"] == audio["target"]["compressed_stream_sha256"])
    check("lossless_audio_full_decoded_pcm_identical", audio["lossless"]["decoded_pcm_s16le_sha256"] == audio["target"]["decoded_pcm_s16le_sha256"] and audio["lossless"]["decoded_pcm_bytes"] == audio["target"]["decoded_pcm_bytes"])

    high_quality = {**video_info(args.high_quality), "packet_streams": packet_metadata(args.high_quality)}
    high_quality["decoded_frames"] = decode_count(args.high_quality)
    high_quality["sha256"] = sha256_file(args.high_quality)
    high_quality["audio_video_end_delta_seconds"] = high_quality["packet_streams"]["audio"]["end_seconds"] - high_quality["packet_streams"]["video"]["end_seconds"]
    report["high_quality_video"] = high_quality
    check("high_quality_all_149_frames_decoded", high_quality["decoded_frames"] == 149)
    check("high_quality_dimensions_1920x1080", (high_quality["width"], high_quality["height"]) == (1920, 1080))
    check("high_quality_frame_rate_preserved", math.isclose(high_quality["fps"], info["fps"], rel_tol=1e-6))
    check("high_quality_audio_video_ends_within_one_frame", abs(high_quality["audio_video_end_delta_seconds"]) <= 1 / info["fps"])
    check("high_quality_video_duration_preserved", math.isclose(high_quality["packet_streams"]["video"]["end_seconds"], 149 / info["fps"], abs_tol=0.001))

    for key, original_hash in before_hashes.items():
        after_hash = sha256_file(getattr(args, key))
        report["input_files"][key]["sha256_after_verification"] = after_hash
        check(f"{key}_input_unchanged_during_verification", after_hash == original_hash)

    report["passed"] = all(checks.values())
    report["failed_checks"] = [name for name, passed in checks.items() if not passed]
    if comparison is not None and report["passed"]:
        save_comparison(args.image, *comparison, region, 80, info["fps"])
        report["comparison_image"] = str(args.image.resolve())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "passed": report["passed"], "checks": len(checks),
        "lossless_frames": len(frames),
        "outside_changed_pixels": report["lossless_video"]["outside_changed_pixels_all_frames"],
        "local_blend_changed_pixels": report["lossless_video"]["local_blend_changed_pixels_all_frames"],
        "failed_checks": report["failed_checks"],
        "report": str(args.report.resolve()),
    }, ensure_ascii=True, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
