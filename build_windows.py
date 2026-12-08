"""Build the Rust desktop host and private Python/FFmpeg worker bundle."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from version import APP_NAME, VERSION

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-rust", action="store_true", help="Use an already compiled Rust release")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist" / f"{APP_NAME}-{VERSION}",
                        help="Portable folder; choose a new folder if an earlier release is running")
    options = parser.parse_args()
    portable = options.output_dir.resolve()
    portable.mkdir(parents=True, exist_ok=True)
    if not options.skip_rust:
        if os.name == "nt":
            subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            str(ROOT / "desktop" / "build.ps1")], cwd=ROOT, check=True)
        else:
            subprocess.run(["cargo", "build", "--release", "--locked"], cwd=ROOT / "desktop", check=True)
    desktop_exe = ROOT / "desktop" / "target" / "release" / f"{APP_NAME}.exe"
    if not desktop_exe.is_file():
        raise FileNotFoundError(f"Compile desktop/{APP_NAME} first.")
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
               "--name", "RepairBackend", "--distpath", str(ROOT / "build" / "worker-dist"),
               "--specpath", str(ROOT / "build"), "--add-data", f"{ROOT / 'static'};static",
               "--collect-all", "imageio_ffmpeg", "--hidden-import", "analysis_engine", "--hidden-import", "export_options",
               "--hidden-import", "timed_regions", "--hidden-import", "motion_tracking", "--hidden-import", "donor_guard",
               "--hidden-import", "uvicorn.loops.asyncio", "--hidden-import", "uvicorn.protocols.http.h11_impl",
               "--hidden-import", "uvicorn.lifespan.off"]
    for excluded in ("torch", "tensorflow", "matplotlib", "pandas", "scipy", "IPython", "jupyter",
                     "notebook", "PyQt5", "PyQt6", "PySide6", "tkinter", "pytest", "playwright"):
        command += ["--exclude-module", excluded]
    command += [str(ROOT / "launcher.py")]
    subprocess.run(command, cwd=ROOT, check=True)
    # Keep the folder name independent of PyInstaller's executable name.
    staged = ROOT / "build" / "worker-dist" / "RepairBackend"
    backend = portable / "backend"
    shutil.copytree(staged, backend, dirs_exist_ok=True)
    shutil.copy2(desktop_exe, portable / f"{APP_NAME}.exe")
    # Keep relative README images usable in the portable folder as well.
    for name in ("readme.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, portable / name)
    image_directory = ROOT / "docs" / "images"
    if image_directory.is_dir():
        shutil.copytree(image_directory, portable / "docs" / "images", dirs_exist_ok=True)
    print(portable / f"{APP_NAME}.exe")


if __name__ == "__main__":
    main()
