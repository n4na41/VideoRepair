"""Loopback-only UI and asynchronous jobs for reference-assisted video repair."""
from __future__ import annotations

import json
import base64
import math
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import cv2
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from repair_engine import RepairCancelled, RepairError, export_video, preview_frame, preview_frame_report, probe_video, read_frame, validate_config, video_path
from export_options import ExportSettingsError
from update_checker import UpdateChecker
from version import APP_NAME, AUTHOR, RELEASES_URL, REPOSITORY_URL, VERSION

RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
if getattr(sys, "frozen", False):
    DEFAULT_DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LocalVideoRepair"
else:
    DEFAULT_DATA = Path(__file__).resolve().parent / "data"
DATA_ROOT = Path(os.environ.get("VIDEO_REPAIR_DATA", str(DEFAULT_DATA))).resolve()
DATA_ROOT.mkdir(parents=True, exist_ok=True)
PROJECTS: dict[str, dict] = {}
JOBS: dict[str, dict] = {}
STATE_LOCK = threading.RLock()
EXPORT_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="repair-export")
ANALYSIS_LOCK = threading.Lock()
SAMPLE_PATHS = {
    "target": str(Path.home() / "Downloads" / "水印.mp4"),
    "reference": str(Path.home() / "Downloads" / "原版.mp4"),
}
app = FastAPI(title=APP_NAME, version=VERSION, docs_url=None, redoc_url=None)
UPDATE_CHECKER = UpdateChecker()


@app.middleware("http")
async def loopback_requests(request: Request, call_next):
    host = request.headers.get("host", "").split(":")[0]
    if host not in ("127.0.0.1", "localhost", "[", "testserver"):
        return JSONResponse({"detail": "此工具仅接受本机访问。"}, status_code=403)
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
        parsed = urlparse(origin)
        if parsed.netloc != request.headers.get("host") or parsed.scheme != "http":
            return JSONResponse({"detail": "请求来源与本地工具地址不一致。"}, status_code=403)
    return await call_next(request)


@app.exception_handler(RepairError)
async def repair_error_handler(_request: Request, exc: RepairError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(ExportSettingsError)
async def export_error_handler(_request: Request, exc: ExportSettingsError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


class ProjectPaths(BaseModel):
    target_path: str = Field(min_length=1, max_length=4096)
    reference_path: str = Field(min_length=1, max_length=4096)


class Region(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class RepairConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    regions: list[Region] = Field(default_factory=list, min_length=0, max_length=32)
    tracks: list[dict] = Field(default_factory=list, max_length=64)
    mask_mode: Literal["rectangle", "difference"] = "rectangle"
    difference_threshold: float = Field(default=18, ge=2, le=128)
    donor_guard: dict = Field(default_factory=lambda: {"enabled": False, "threshold": .65, "block_size": 16})
    unsafe_policy: Literal["keep_target", "error"] = "keep_target"
    offset_seconds: float = 0
    scale: float = Field(default=1, ge=0.1, le=10)
    shift_x: float = 0
    shift_y: float = 0
    feather: int = Field(default=3, ge=0, le=100)
    color_match: bool = False
    quality: Literal["high", "lossless"] = "high"
    edge_mode: Literal["hold", "error"] = "hold"
    start_time: float = Field(default=0, ge=0)
    end_time: float | None = None
    export_settings: dict | None = None
    output_name: str | None = Field(default=None, max_length=240)
    output_dir: str | None = Field(default=None, max_length=4096)


class PreviewConfig(RepairConfig):
    time: float = Field(default=0, ge=0)


class AnalyzeConfig(BaseModel):
    time: float = Field(default=0, ge=0, allow_inf_nan=False)


class TrackingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    time: float = Field(default=0, ge=0)
    start_time: float = Field(default=0, ge=0)
    end_time: float | None = None
    region: Region
    mode: Literal["replace", "protect"] = "replace"
    name: str = Field(default="跟踪轨道", min_length=1, max_length=120)


class ExportPreset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    settings: dict


class ExportPresets(BaseModel):
    presets: list[ExportPreset] = Field(max_length=30)


def project_for(project_id: str) -> dict:
    with STATE_LOCK:
        project = PROJECTS.get(project_id)
    if not project:
        record = DATA_ROOT / "projects" / f"{project_id}.json"
        if not project_id.isalnum() or not record.is_file():
            raise HTTPException(404, "项目不存在，请重新导入视频。")
        try:
            project = json.loads(record.read_text(encoding="utf-8"))
            video_path(project["target_path"])
            video_path(project["reference_path"])
        except (ValueError, KeyError, OSError) as exc:
            raise HTTPException(404, "项目素材已移动，请重新导入视频。") from exc
        with STATE_LOCK:
            PROJECTS[project_id] = project
    return project


def public_project(project: dict) -> dict:
    return {key: project[key] for key in ("id", "target", "reference")}


def create_project(target_path: str, reference_path: str) -> dict:
    target_path = str(video_path(target_path.strip().strip('"')))
    reference_path = str(video_path(reference_path.strip().strip('"')))
    project = {
        "id": uuid.uuid4().hex,
        "target_path": target_path,
        "reference_path": reference_path,
        "target": probe_video(target_path),
        "reference": probe_video(reference_path),
    }
    with STATE_LOCK:
        PROJECTS[project["id"]] = project
    records = DATA_ROOT / "projects"
    records.mkdir(parents=True, exist_ok=True)
    (records / f'{project["id"]}.json').write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_project(project)


@app.get("/api/info")
def info():
    return {"name": APP_NAME, "version": VERSION, "pid": os.getpid(),
            "author": AUTHOR, "repository_url": REPOSITORY_URL, "releases_url": RELEASES_URL,
            "updates_url": "/api/updates",
            "sample_available": all(Path(path).is_file() for path in SAMPLE_PATHS.values()),
            "sample_paths": SAMPLE_PATHS,
            "export_defaults": {"output_dir": str(Path.home() / "Downloads"), "preset_name": "source_high"},
            "repair_capabilities": {"tracks": True, "keyframes": True, "protect_regions": True,
                                    "difference_mask": True, "donor_guard": "heuristic",
                                    "template_tracking_max_seconds": 30, "automatic_subtitle_recognition": False},
            "export_capabilities": {
                "containers": ["mp4", "mov", "mkv", "m4a", "wav"],
                "video_codecs": ["h264", "hevc", "ffv1"], "audio_codecs": ["aac", "copy", "pcm_s16le"],
                "rate_controls": ["crf", "vbr", "cbr"], "max_width": 8192, "max_height": 8192,
            }}


@app.get("/api/updates")
def get_updates(force: bool = False):
    return UPDATE_CHECKER.check(force=force)


@app.post("/api/shutdown")
def shutdown():
    with STATE_LOCK:
        if any(job["status"] in ("queued", "running") for job in JOBS.values()):
            raise HTTPException(409, "还有导出任务，请等待完成或先取消任务。")
    callback = getattr(app.state, "shutdown_callback", None)
    if callback is None:
        raise HTTPException(409, "此启动方式请在终端中按 Ctrl+C 退出。")
    threading.Timer(0.3, callback).start()
    return {"message": "本地工具已退出，可以关闭此页面。"}


@app.get("/api/export-presets")
def get_export_presets():
    path = DATA_ROOT / "export-presets.json"
    with STATE_LOCK:
        if not path.is_file():
            return {"presets": []}
        try:
            return ExportPresets.model_validate_json(path.read_text(encoding="utf-8")).model_dump()
        except (ValueError, OSError) as exc:
            raise HTTPException(500, "已保存预设无法读取，请保留文件以便恢复。") from exc


@app.put("/api/export-presets")
def save_export_presets(presets: ExportPresets):
    text = presets.model_dump_json(indent=2)
    if len(text.encode("utf-8")) > 256 * 1024:
        raise RepairError("预设内容过大，请减少预设数量或设置内容。")
    if len({preset.id for preset in presets.presets}) != len(presets.presets):
        raise RepairError("预设标识不能重复。")
    path = DATA_ROOT / "export-presets.json"
    with STATE_LOCK:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    return presets.model_dump()


@app.post("/api/projects")
def import_paths(paths: ProjectPaths):
    return create_project(paths.target_path, paths.reference_path)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    return public_project(project_for(project_id))


@app.post("/api/projects/upload")
def upload_project(target: UploadFile = File(...), reference: UploadFile = File(...)):
    from repair_engine import VIDEO_EXTENSIONS

    directory = DATA_ROOT / "uploads" / uuid.uuid4().hex
    directory.mkdir(parents=True, exist_ok=True)
    saved = []
    try:
        for kind, upload in (("target", target), ("reference", reference)):
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in VIDEO_EXTENSIONS:
                raise RepairError("上传文件必须是支持的视频格式。")
            destination = directory / (kind + suffix)
            saved.append(destination)
            with destination.open("wb") as handle:
                while chunk := upload.file.read(1024 * 1024 * 4):
                    handle.write(chunk)
        return create_project(str(saved[0]), str(saved[1]))
    except Exception:
        for file in saved:
            if file.is_file():
                file.unlink()
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
        raise
    finally:
        target.file.close()
        reference.file.close()


def image_response(frame, format: str = ".jpg") -> Response:
    params = [cv2.IMWRITE_JPEG_QUALITY, 94] if format == ".jpg" else [cv2.IMWRITE_PNG_COMPRESSION, 3]
    ok, encoded = cv2.imencode(format, frame, params)
    if not ok:
        raise RepairError("生成预览失败。")
    return Response(encoded.tobytes(), media_type="image/jpeg" if format == ".jpg" else "image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/projects/{project_id}/frame")
def frame(project_id: str, kind: Literal["target", "reference"] = "target", time: float = 0):
    if not math.isfinite(time) or time < 0:
        raise RepairError("帧时间必须是非负数。")
    project = project_for(project_id)
    return image_response(read_frame(project[kind + "_path"], time))


@app.post("/api/projects/{project_id}/analyze")
def analyze(project_id: str, config: AnalyzeConfig):
    project = project_for(project_id)
    if not ANALYSIS_LOCK.acquire(blocking=False):
        raise HTTPException(409, "已有素材分析正在进行，请稍候重试。")
    try:
        from analysis_engine import analyze_videos

        return analyze_videos(project["target_path"], project["reference_path"], config.time)
    finally:
        ANALYSIS_LOCK.release()


@app.post("/api/projects/{project_id}/preview")
def preview(project_id: str, config: PreviewConfig):
    project = project_for(project_id)
    return image_response(preview_frame(project["target_path"], project["reference_path"],
                                        config.model_dump(exclude={"time", "output_name", "output_dir"}), config.time), ".png")


@app.post("/api/projects/{project_id}/preview-report")
def preview_report(project_id: str, config: PreviewConfig):
    project = project_for(project_id)
    frame, stats = preview_frame_report(project["target_path"], project["reference_path"],
                                       config.model_dump(exclude={"time", "output_name", "output_dir"}), config.time)
    ok, encoded = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise RepairError("生成预览失败。")
    return {"image_url": "data:image/png;base64," + base64.b64encode(encoded.tobytes()).decode("ascii"),
            "stats": stats, "message": "已生成当前帧局部预览；保护区保持目标像素，不可信候选已保留目标画面。"}


@app.post("/api/projects/{project_id}/track")
def track(project_id: str, config: TrackingConfig):
    from motion_tracking import TrackingError, track_region
    project = project_for(project_id)
    if not ANALYSIS_LOCK.acquire(blocking=False):
        raise HTTPException(409, "已有素材分析或跟踪正在进行，请稍后重试。")
    try:
        return track_region(project["target_path"], project["target"], config.model_dump())
    except ValueError as exc:
        raise RepairError(str(exc)) from exc
    finally:
        ANALYSIS_LOCK.release()


def public_job(job: dict) -> dict:
    return {key: value for key, value in job.items() if key not in ("cancel_event", "project_id", "config")}


def run_export(job_id: str):
    with STATE_LOCK:
        job = JOBS[job_id]
        if job["cancel_event"].is_set():
            job.update(status="cancelled", message="任务已取消")
            return
        job.update(status="running", message="正在准备导出…")
    def notify(progress: float, message: str):
        with STATE_LOCK:
            job.update(progress=progress, message=message)

    try:
        project = project_for(job["project_id"])
        stats = export_video(project["target_path"], project["reference_path"], job["output_path"],
                             job["config"], notify, job["cancel_event"])
        with STATE_LOCK:
            message = "导出完成，已按指定参数生成媒体文件。"
            if stats.get("unresolved_frames"):
                message = f"导出完成；有 {stats['unresolved_frames']} 帧原版素材不可信，已保留对应目标像素，仍需检查水印残留。"
            job.update(status="completed", progress=1, message=message,
                       stats=stats, download_url=f"/api/jobs/{job_id}/download")
        record = {**public_job(job), "config": job["config"], "project_id": job["project_id"]}
        reports = DATA_ROOT / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        (reports / f"{job_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    except RepairCancelled:
        with STATE_LOCK:
            job.update(status="cancelled", message="任务已取消，未完成的导出已清理。")
    except Exception as exc:
        with STATE_LOCK:
            job.update(status="failed", error=str(exc), message="导出失败：" + str(exc))


@app.post("/api/projects/{project_id}/jobs")
def start_export(project_id: str, config: RepairConfig):
    project = project_for(project_id)
    validated = validate_config(config.model_dump(exclude={"output_name", "output_dir"}), project["target"], project["reference"])
    job_id = uuid.uuid4().hex
    extension = validated["export_settings"]["extension"]
    name = config.output_name.strip() if config.output_name else f"{Path(project['target']['name']).stem}_局部修复_{job_id[:8]}"
    if not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith((".", " ")):
        raise RepairError("文件名不能包含路径、控制字符或 Windows 不允许的字符。")
    reserved = name.split(".")[0].upper()
    if reserved in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise RepairError("此文件名是 Windows 保留名称，请使用其他名称。")
    supplied = Path(name)
    if supplied.suffix.lower() in (".mp4", ".mov", ".mkv", ".m4a", ".wav"):
        name = supplied.stem + extension
    else:
        name += extension
    directory = Path(config.output_dir).expanduser() if config.output_dir else DATA_ROOT / "outputs"
    if config.output_dir and not directory.is_absolute():
        raise RepairError("保存位置需要是完整的绝对路径。")
    if config.output_dir and not directory.is_dir():
        raise RepairError("保存文件夹不存在，请先选择已有文件夹。")
    directory = directory.resolve()
    output_path = directory / name
    if output_path.resolve() in (Path(project["target_path"]).resolve(), Path(project["reference_path"]).resolve()):
        raise RepairError("导出文件不能覆盖输入素材。")
    with STATE_LOCK:
        reserved_by_job = any(Path(j["output_path"]) == output_path and j["status"] in ("queued", "running") for j in JOBS.values())
        if output_path.exists() or reserved_by_job:
            raise HTTPException(409, "此位置已存在同名文件或导出任务，请修改文件名。")
    job = {"id": job_id, "project_id": project_id, "status": "queued", "progress": 0,
           "message": "已加入本机导出队列…", "output_name": name, "output_path": str(output_path),
           "config": validated, "cancel_event": threading.Event(), "created_at": time.time()}
    with STATE_LOCK:
        if any(Path(j["output_path"]) == output_path and j["status"] in ("queued", "running") for j in JOBS.values()):
            raise HTTPException(409, "同名导出任务已存在，请修改文件名。")
        JOBS[job_id] = job
    EXPORT_POOL.submit(run_export, job_id)
    return public_job(job)


def job_for(job_id: str) -> dict:
    with STATE_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, "找不到此导出任务。")
    return job


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with STATE_LOCK:
        return public_job(job_for(job_id))


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    with STATE_LOCK:
        job = job_for(job_id)
        if job["status"] in ("queued", "running"):
            job["cancel_event"].set()
            job["message"] = "正在取消…"
        return public_job(job)


@app.get("/api/jobs/{job_id}/download")
def download(job_id: str):
    job = job_for(job_id)
    if job["status"] != "completed" or not Path(job["output_path"]).is_file():
        raise HTTPException(409, "视频尚未成功导出。")
    types = {".mkv": "video/x-matroska", ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4a": "audio/mp4", ".wav": "audio/wav"}
    return FileResponse(job["output_path"], filename=job["output_name"],
                        media_type=types.get(Path(job["output_name"]).suffix, "application/octet-stream"))


app.mount("/", StaticFiles(directory=str(RESOURCE_ROOT / "static"), html=True), name="static")
