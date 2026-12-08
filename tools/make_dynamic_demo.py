"""Create and verify a controlled moving-text/manual-protection demonstration.

Run: python tools/make_dynamic_demo.py
Use --output-dir with a new directory to produce another copy. Existing demo
files are refused. FFV1 files carry the pixel-exact evidence; comparison.mp4
is an H.264 viewing copy and is not claimed to preserve decoded pixels exactly.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import cv2
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from repair_engine import export_video  # noqa: E402
from tools.verify_dynamic_repair import (  # noqa: E402
    FPS, FRAME_COUNT, HEIGHT, WIDTH, PERSON_REGION, SUBTITLE_REGION,
    decoded_frames, expected_active_regions, fixture_config, moving_region,
    rectangle_mask, synthetic_frames, write_lossless,
)


FONT = Path("C:/Windows/Fonts/msyh.ttc")
COLORS = {"ink": "#172a46", "muted": "#53657e", "green": "#23704b", "orange": "#b16b13"}
LABELS = ["参考原版 · 人物有马赛克", "目标视频 · 主体清晰、文字遮挡", "修复输出 · 局部替换、保留主体"]


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def font(size):
    return ImageFont.truetype(str(FONT), size)


def rgb(frame):
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def outlined_frame(frame, index, *, protection=False):
    image = rgb(frame).resize((512, 288), Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(image)
    if 3 <= index < 21:
        region = moving_region(index)
        x, y, width, height = (region[key] for key in ("x", "y", "width", "height"))
        draw.rectangle((2 * x, 2 * y, 2 * (x + width) - 1, 2 * (y + height) - 1), outline="#f0aa38", width=2)
    if 6 <= index < 18:
        x, y, width, height = (SUBTITLE_REGION[key] for key in ("x", "y", "width", "height"))
        draw.rectangle((2 * x, 2 * y, 2 * (x + width) - 1, 2 * (y + height) - 1), outline="#f0aa38", width=2)
    if protection:
        x, y, width, height = (PERSON_REGION[key] for key in ("x", "y", "width", "height"))
        draw.rectangle((2 * x, 2 * y, 2 * (x + width) - 1, 2 * (y + height) - 1), outline="#39ad74", width=2)
    return image


def comparison_png(path, reference, target, repaired):
    index = FPS
    canvas = Image.new("RGB", (1664, 1064), "#f2f5fa")
    draw = ImageDraw.Draw(canvas)
    draw.text((32, 24), "移动文字与硬字幕 · 局部替换及手工保护", font=font(34), fill=COLORS["ink"])
    draw.text((32, 78), "可控合成示例  |  t = 1.000 秒 / 第 13 帧  |  2 秒、24 帧、256 × 144", font=font(23), fill=COLORS["muted"])
    columns = [32, 576, 1120]
    images = [reference[index], target[index], repaired[index]]
    for col, (left, frame) in enumerate(zip(columns, images)):
        draw.text((left, 132), LABELS[col], font=font(24), fill=COLORS["ink"])
        canvas.paste(outlined_frame(frame, index, protection=col > 0), (left, 178))
        draw.text((left, 490), "文字区域放大", font=font(22), fill=COLORS["ink"])
        # A fixed crop independent of the repair algorithm exposes both the
        # moving WM and the hard subtitle, with no annotations covering glyphs.
        image = rgb(frame)
        watermark = image.crop((48, 10, 124, 38)).resize((256, 96), Image.Resampling.NEAREST)
        subtitle = image.crop((24, 112, 228, 136)).resize((512, 60), Image.Resampling.NEAREST)
        canvas.paste(watermark, (left, 532))
        canvas.paste(subtitle, (left, 642))
        draw.text((left, 726), "人物主体放大", font=font(22), fill=COLORS["ink"])
        person = image.crop((152, 40, 212, 112)).resize((170, 204), Image.Resampling.NEAREST)
        canvas.paste(person, (left, 768))
        descriptions = ["参考人物被像素化", "清晰目标是保留依据", "与目标人物像素完全一致"]
        draw.text((left + 184, 790), descriptions[col], font=font(20), fill=COLORS["muted"])
    draw.rounded_rectangle((32, 994, 1632, 1044), radius=12, fill="#e1efe6")
    draw.text((48, 1004), "24 帧核验：选区外 / 手工保护区 0 像素改变，文字区等于干净基准。自动保护已关闭；此演示不代表自动检出保证。",
              font=font(19), fill=COLORS["green"])
    canvas.save(path)


def viewing_mp4(path, reference, target, repaired):
    dimensions = (1664, 488)
    payload = []
    for index in range(FRAME_COUNT):
        canvas = Image.new("RGB", dimensions, "#f2f5fa")
        draw = ImageDraw.Draw(canvas)
        draw.text((32, 14), "可控合成 · 移动文字与硬字幕 / 手工保护清晰主体", font=font(28), fill=COLORS["ink"])
        draw.text((1330, 22), f"{index / FPS:.3f} 秒", font=font(22), fill=COLORS["muted"])
        for col, (left, frames) in enumerate(zip((32, 576, 1120), (reference, target, repaired))):
            draw.text((left, 66), LABELS[col], font=font(24), fill=COLORS["ink"])
            canvas.paste(outlined_frame(frames[index], index, protection=col > 0), (left, 112))
        draw.text((32, 420), "橙框：文字候选轨道   绿框：手工保护区   |   difference 模式、羽化 0、自动保护关闭",
                  font=font(22), fill=COLORS["muted"])
        draw.text((32, 454), "本 MP4 为 H.264 有损观看副本；逐像素核验以 FFV1 MKV 及 report.json 为准。",
                  font=font(19), fill=COLORS["muted"])
        payload.append(np.asarray(canvas).tobytes())
    result = subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-n",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{dimensions[0]}x{dimensions[1]}",
        "-r", str(FPS), "-i", "pipe:0", "-an", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path),
    ], input=b"".join(payload), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    if len(decoded_frames(path)) != FRAME_COUNT:
        raise AssertionError("Viewing copy does not contain all 24 frames")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "diagnostics" / "dynamic_demo")
    args = parser.parse_args()
    directory = args.output_dir.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    paths = {name: directory / filename for name, filename in {
        "reference": "reference.mkv", "target": "target.mkv", "repaired": "repaired.mkv",
        "comparison_image": "compare.png", "viewing_copy": "comparison.mp4", "report": "report.json",
    }.items()}
    if any(path.exists() for path in paths.values()):
        raise FileExistsError("Demo files already exist; choose a new --output-dir.")
    if not FONT.is_file():
        raise FileNotFoundError(FONT)
    cv2.setNumThreads(4)
    generated = synthetic_frames()
    write_lossless(paths["reference"], generated["reference"])
    write_lossless(paths["target"], generated["target"])
    input_hashes = {key: sha256(paths[key]) for key in ("reference", "target")}
    config = fixture_config(mask_mode="difference", feather=0,
                            donor_guard={"enabled": False, "threshold": 0.65, "block_size": 16})
    stats = export_video(str(paths["target"]), str(paths["reference"]), str(paths["repaired"]), config)
    decoded = {key: decoded_frames(paths[key]) for key in ("reference", "target", "repaired")}
    assert all(len(frames) == FRAME_COUNT for frames in decoded.values())
    protection = rectangle_mask((HEIGHT, WIDTH), [PERSON_REGION])
    checks = []
    for index in range(FRAME_COUNT):
        reference, target, repaired = (decoded[key][index] for key in ("reference", "target", "repaired"))
        np.testing.assert_array_equal(reference, generated["reference"][index])
        np.testing.assert_array_equal(target, generated["target"][index])
        selected = rectangle_mask(target.shape, expected_active_regions(index))
        changed = np.any(repaired != target, axis=2)
        glyphs = generated["text_masks"][index]
        check = {
            "frame": index, "absolute_time": index / FPS,
            "candidate_rectangle_pixels": int(selected.sum()),
            "outside_changed_pixels": int(np.count_nonzero(changed & ~selected)),
            "protected_changed_pixels": int(np.count_nonzero(changed & protection)),
            "glyph_mismatch_to_clean_pixels": int(np.count_nonzero(np.any(repaired != generated["clean"][index], axis=2) & glyphs)),
            "full_frame_mismatch_to_clean_pixels": int(np.count_nonzero(np.any(repaired != generated["clean"][index], axis=2))),
            "reference_differs_from_clear_target_in_protection_pixels": int(np.count_nonzero(np.any(reference != target, axis=2) & protection)),
        }
        assert check["outside_changed_pixels"] == check["protected_changed_pixels"] == 0
        assert check["glyph_mismatch_to_clean_pixels"] == check["full_frame_mismatch_to_clean_pixels"] == 0
        assert check["reference_differs_from_clear_target_in_protection_pixels"] > 0
        checks.append(check)
    assert {key: sha256(paths[key]) for key in input_hashes} == input_hashes
    assert stats["repair_complete"] is True and stats["unresolved_frames"] == 0
    comparison_png(paths["comparison_image"], decoded["reference"], decoded["target"], decoded["repaired"])
    viewing_mp4(paths["viewing_copy"], decoded["reference"], decoded["target"], decoded["repaired"])
    report = {
        "created_at": datetime.now().astimezone().isoformat(), "passed": True,
        "command": "python tools/make_dynamic_demo.py",
        "demonstration": "Controlled synthetic moving watermark and hard subtitles with explicit manual protection; automatic donor guard disabled.",
        "limitations": [
            "This manually configured synthetic demonstration does not establish automatic mosaic-detection coverage or performance on arbitrary real media.",
            "Automatic donor guard is verified separately by dynamic/guard tests and can conservatively retain target text.",
            "FFV1 MKV outputs carry exact-pixel evidence. comparison.mp4 is a lossy H.264 viewing copy with annotated panels.",
        ],
        "width": WIDTH, "height": HEIGHT, "fps": FPS, "frames": FRAME_COUNT, "duration_seconds": FRAME_COUNT / FPS,
        "audio": "None in this synthetic fixture", "config": config, "export_stats": stats,
        "summary": {
            "outside_changed_pixels_all_frames": sum(frame["outside_changed_pixels"] for frame in checks),
            "protected_changed_pixels_all_frames": sum(frame["protected_changed_pixels"] for frame in checks),
            "full_frame_mismatch_to_clean_pixels_all_frames": sum(frame["full_frame_mismatch_to_clean_pixels"] for frame in checks),
            "input_files_unchanged": True, "all_24_frames_decoded": True,
            "viewing_copy_all_24_frames_decoded": True,
        },
        "per_frame": checks,
        "artifacts": {key: {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}
                      for key, path in paths.items() if key != "report"},
        "generator_script_sha256": sha256(Path(__file__).resolve()),
    }
    paths["report"].write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": True, "frames": FRAME_COUNT, "summary": report["summary"],
                      "report": str(paths["report"]), "artifacts": report["artifacts"]}, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
