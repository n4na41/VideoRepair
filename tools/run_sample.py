"""Exercise the running app through its real HTTP API using the supplied clips."""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8899")
    options = parser.parse_args()
    base = options.url.rstrip("/")

    def request(path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(base + path, data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
        return urllib.request.urlopen(req, timeout=120)

    def api(path, body=None):
        with request(path, body) as response:
            return json.load(response)

    info = api("/api/info")
    if not info["sample_available"]:
        raise RuntimeError("Sample videos are unavailable.")
    project = api("/api/projects", {"target_path": info["sample_paths"]["target"],
                                      "reference_path": info["sample_paths"]["reference"]})
    prefix = f"/api/projects/{project['id']}"
    analysis = api(prefix + "/analyze", {"time": 2})
    config = {key: analysis[key] for key in ("offset_seconds", "scale", "shift_x", "shift_y")}
    config.update(regions=[{k: r[k] for k in ("x", "y", "width", "height")} for r in analysis["regions"]],
                  feather=3, color_match=False, edge_mode="hold", start_time=0, end_time=None)
    if not config["regions"]:
        raise RuntimeError("No reliable repair region detected; review manually.")
    diagnostics = ROOT / "diagnostics"
    diagnostics.mkdir(exist_ok=True)
    examples = ROOT / "examples"
    examples.mkdir(exist_ok=True)
    (diagnostics / "api_sample_project.json").write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    (diagnostics / "api_sample_analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    with request(prefix + "/preview", {**config, "quality": "lossless", "time": 2}) as response:
        (diagnostics / "sample_repaired_frame.png").write_bytes(response.read())
    report = {"project": project, "analysis": analysis, "config": config, "jobs": []}
    for quality, extension in (("high", "mp4"), ("lossless", "mkv")):
        job = api(prefix + "/jobs", {**config, "quality": quality})
        previous = -1
        deadline = time.monotonic() + 600
        while job["status"] in ("queued", "running"):
            if time.monotonic() > deadline:
                raise TimeoutError("Sample export exceeded ten minutes.")
            progress = int(job["progress"] * 100)
            if progress // 20 != previous:
                print(f"{quality}: {progress}% {job['status']}", flush=True)
                previous = progress // 20
            time.sleep(.5)
            job = api(f"/api/jobs/{job['id']}")
        if job["status"] != "completed":
            raise RuntimeError(job)
        destination = examples / f"水印_局部修复.{extension}"
        with request(job["download_url"]) as response, destination.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        job["example_path"] = str(destination)
        report["jobs"].append(job)
        print(f"{quality}: completed, {destination}", flush=True)
    (diagnostics / "api_sample_result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
