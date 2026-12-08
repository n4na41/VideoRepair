"""Small real-media helpers and a reproducible export-settings verification run.

Run ``python tools/verify_export_settings.py`` to run the independent test suite
and write diagnostics/export_settings_verification.json. FFmpeg metadata and
decoded samples, rather than argument lists alone, establish output behavior.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from fractions import Fraction
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import wave
import xml.etree.ElementTree as ET

import cv2
import imageio_ffmpeg
import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def run_ffmpeg(arguments, *, input_bytes=None, loglevel="error"):
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", loglevel, *arguments],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace")[-12000:])
    return result


def generate_source(path, *, audio=True):
    """One second of lossless motion and detail, with distinct stereo tones."""
    fps, width, height, count = 24, 96, 64, 24
    rng = np.random.default_rng(8241)
    yy, xx = np.indices((height, width))
    base = rng.integers(0, 100, (height, width, 3), dtype=np.uint8)
    frames = []
    for index in range(count):
        frame = np.roll(base, index * 2, axis=1).copy()
        frame[:, :, 0] += ((xx + index * 3) % 120).astype(np.uint8)
        frame[:, :, 1] += ((yy * 2 + index * 5) % 120).astype(np.uint8)
        frame[20:36, (index * 3) % 70 : (index * 3) % 70 + 16] = (220, 80, 150)
        frames.append(frame)
    arguments = [
        "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}",
        "-r", str(fps), "-i", "pipe:0",
    ]
    if audio:
        arguments += [
            "-f", "lavfi", "-i",
            "aevalsrc=0.3*sin(2*PI*440*t)|0.3*sin(2*PI*880*t):s=48000:d=1",
        ]
    arguments += ["-map", "0:v:0", "-c:v", "ffv1", "-pix_fmt", "bgr0"]
    if audio:
        arguments += ["-map", "1:a:0", "-c:a", "pcm_s16le"]
    arguments += ["-t", "1", str(path)]
    run_ffmpeg(arguments, input_bytes=b"".join(frame.tobytes() for frame in frames))
    return frames


def inspect_media(path):
    """Packet codecs, timing, SAR and the field order reported by decoding."""
    text = run_ffmpeg([
        "-i", str(path), "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
        "-f", "framehash", "-hash", "sha256", "pipe:1",
    ]).stdout.decode()
    streams = {}
    for line in text.splitlines():
        match = re.match(
            r"#(tb|media_type|codec_id|dimensions|sar|sample_rate|channel_layout_name) (\d+):\s*(.+)",
            line,
        )
        if match:
            key, index, value = match.groups()
            streams.setdefault(int(index), {})[key] = value
        elif line and not line.startswith("#"):
            index, _dts, pts, duration, size, _digest = [part.strip() for part in line.split(",", 5)]
            streams.setdefault(int(index), {}).setdefault("_packets", []).append(
                (int(pts), int(duration), int(size))
            )
    metadata = {}
    for stream in streams.values():
        time_base = Fraction(stream.pop("tb"))
        packets = stream.pop("_packets")
        first = min(pts for pts, _duration, _size in packets) * time_base
        end = max(pts + duration for pts, duration, _size in packets) * time_base
        stream.update({
            "time_base": str(time_base),
            "packets": len(packets),
            "first_pts_seconds": float(first),
            "end_seconds": float(end),
            "playable_duration_seconds": float(end - max(0, first)),
            "packet_payload_bytes": sum(size for _pts, _duration, size in packets),
            "packet_sizes": [size for _pts, _duration, size in packets],
        })
        metadata[stream["media_type"]] = stream
    if "video" in metadata:
        capture = cv2.VideoCapture(str(path))
        try:
            metadata["video"].update({
                "width": int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
                "height": int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                "fps": capture.get(cv2.CAP_PROP_FPS),
                "reported_frames": int(capture.get(cv2.CAP_PROP_FRAME_COUNT)),
            })
        finally:
            capture.release()
        decode = run_ffmpeg([
            "-i", str(path), "-map", "0:v:0", "-frames:v", "3", "-vf", "showinfo",
            "-an", "-f", "null", "-",
        ], loglevel="info").stderr.decode("utf-8", errors="replace")
        metadata["video"]["decoded_field_orders"] = re.findall(r"\bi:([PTB])\b", decode)
        metadata["video"]["decoded_sample_aspects"] = re.findall(r"\bsar:([0-9]+/[0-9]+)", decode)
    if "audio" in metadata:
        audio = decoded_audio(path)
        metadata["audio"].update({key: value for key, value in audio.items() if key != "samples"})
    metadata["file_bytes"] = Path(path).stat().st_size
    return metadata


def decoded_audio(path):
    payload = run_ffmpeg([
        "-i", str(path), "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1",
    ]).stdout
    with wave.open(io.BytesIO(payload), "rb") as audio:
        channels = audio.getnchannels()
        sample_rate = audio.getframerate()
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").reshape(-1, channels)
    return {
        "channels": channels,
        "decoded_sample_rate": sample_rate,
        "decoded_samples_per_channel": samples.shape[0],
        "decoded_duration_seconds": samples.shape[0] / sample_rate,
        "samples": samples,
    }


def decode_video(path):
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


def h264_hrd_metadata(path):
    """Read the actual H.264 VUI rate-control signaling from the bitstream."""
    result = run_ffmpeg([
        "-i", str(path), "-map", "0:v:0", "-c", "copy", "-bsf:v", "trace_headers",
        "-frames:v", "1", "-an", "-f", "null", "-",
    ], loglevel="info")
    text = result.stderr.decode("utf-8", errors="replace")
    fields = {}
    for name in (
        "nal_hrd_parameters_present_flag", "vcl_hrd_parameters_present_flag", "cbr_flag[0]",
        "bit_rate_scale", "bit_rate_value_minus1[0]", "cpb_size_scale", "cpb_size_value_minus1[0]",
    ):
        match = re.search(re.escape(name) + r"\s+[01]+\s*=\s*(\d+)", text)
        if match:
            fields[name] = int(match.group(1))
    if "bit_rate_scale" in fields and "bit_rate_value_minus1[0]" in fields:
        fields["signaled_bitrate_bps"] = (fields["bit_rate_value_minus1[0]"] + 1) * 2 ** (6 + fields["bit_rate_scale"])
    if "cpb_size_scale" in fields and "cpb_size_value_minus1[0]" in fields:
        fields["signaled_buffer_bits"] = (fields["cpb_size_value_minus1[0]"] + 1) * 2 ** (4 + fields["cpb_size_scale"])
    return fields


def h264_encoder_settings(path):
    """Read libx264's encoder-options SEI from the emitted H.264 bitstream."""
    payload = run_ffmpeg([
        "-i", str(path), "-map", "0:v:0", "-c", "copy", "-an", "-f", "h264", "pipe:1",
    ]).stdout
    match = re.search(rb"options: ([^\x00]+)", payload)
    if not match:
        raise RuntimeError("Missing x264 encoder-options SEI in the exported bitstream")
    text = match.group(1).decode("ascii", errors="replace")
    return {name: value for name, value in re.findall(r"(\w+)=([^ ]+)", text)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=ROOT / "diagnostics" / "export_settings_verification.json")
    args = parser.parse_args()
    import pytest

    args.report.parent.mkdir(parents=True, exist_ok=True)
    junit_path = args.report.with_suffix(".junit.xml")
    started = datetime.now().astimezone().isoformat()
    exit_code = pytest.main([
        str(ROOT / "tests" / "test_export_settings.py"), "-q", "--tb=short",
        "-o", "junit_family=xunit1", f"--junitxml={junit_path}",
    ])
    tests = []
    for case in ET.parse(junit_path).getroot().iter("testcase"):
        properties = {}
        for prop in case.findall("./properties/property"):
            value = prop.attrib.get("value", "")
            try:
                properties[prop.attrib["name"]] = json.loads(value)
            except (ValueError, TypeError):
                properties[prop.attrib["name"]] = value
        tests.append({
            "name": case.attrib["name"],
            "seconds": float(case.attrib.get("time", 0)),
            "passed": case.find("failure") is None and case.find("error") is None and case.find("skipped") is None,
            "skipped": case.find("skipped") is not None,
            "metadata": properties,
            "failure": next((node.text for node in list(case) if node.tag in ("failure", "error")), None),
        })
    report = {
        "started_at": started,
        "finished_at": datetime.now().astimezone().isoformat(),
        "command": "python tools/verify_export_settings.py",
        "pytest_exit_code": int(exit_code),
        "passed": int(exit_code) == 0,
        "test_count": len(tests),
        "passed_count": sum(test["passed"] for test in tests),
        "skipped_count": sum(test["skipped"] for test in tests),
        "tests": tests,
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "tests"}, ensure_ascii=True, indent=2))
    return int(exit_code)


if __name__ == "__main__":
    sys.exit(main())
