"""Verify a running packaged worker through HTTP with known synthetic media."""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import sys
import time
import urllib.request

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from version import VERSION  # noqa: E402
from tools.verify_dynamic_repair import (  # noqa: E402
    PERSON_REGION, decoded_frames, fixture_config, rectangle_mask, synthetic_frames, write_lossless,
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8899",
                        help="Running local worker URL; pass the allocated port when checking a desktop worker")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data" / "packaged-check",
                        help="Directory for generated synthetic inputs and the exported video")
    parser.add_argument("--report", type=Path, default=ROOT / "diagnostics" / "packaged-api-verification.json")
    options = parser.parse_args()
    base = options.url.rstrip("/")

    def api(path, body=None):
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(base + path, data=encoded,
                                         headers={"Content-Type": "application/json"} if body is not None else {})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)

    info = api("/api/info")
    assert info["version"] == VERSION, info
    directory = options.output_dir.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    frames = synthetic_frames()
    target, reference = directory / "target.mkv", directory / "reference.mkv"
    write_lossless(target, frames["target"])
    write_lossless(reference, frames["reference"])
    project = api("/api/projects", {"target_path": str(target), "reference_path": str(reference)})
    config = fixture_config(mask_mode="difference", donor_guard={"enabled": False})
    config.update(output_name=f"packaged-dynamic-{time.time_ns()}.mkv", output_dir=str(directory))
    prefix = f"/api/projects/{project['id']}"
    preview = api(prefix + "/preview-report", {**config, "time": .75})
    image = cv2.imdecode(np.frombuffer(base64.b64decode(preview["image_url"].split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
    assert np.array_equal(image, frames["clean"][9]), "Preview differs from known clean scene"
    job = api(prefix + "/jobs", config)
    deadline = time.monotonic() + 120
    while job["status"] in ("queued", "running"):
        if time.monotonic() > deadline:
            raise TimeoutError("Packaged export timed out")
        time.sleep(.2)
        job = api(f"/api/jobs/{job['id']}")
    assert job["status"] == "completed", job
    output_frames = decoded_frames(job["output_path"])
    assert len(output_frames) == 24
    protected = rectangle_mask(frames["target"][0].shape, [PERSON_REGION])
    for index, frame in enumerate(output_frames):
        assert np.array_equal(frame, frames["clean"][index]), f"Frame {index} differs from independently generated clean scene"
        assert np.array_equal(frame[protected], frames["target"][index][protected]), f"Protected pixels changed at {index}"
    report = {"passed": True, "version": info["version"], "backend_pid": info["pid"],
              "frames": len(output_frames), "clean_scene_exact": True, "protected_target_pixels_exact": True,
              "preview_exact": True, "job": job,
              "scope": "Controlled synthetic example with manual protection; not a guarantee for arbitrary long-form media."}
    destination = options.report.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": True, "frames": 24, "preview_exact": True, "clean_scene_exact": True,
                      "report": str(destination)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
