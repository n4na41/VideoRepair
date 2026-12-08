"""Build a source-only GitHub upload archive without touching the local workspace.

The explicit file lists below are the publishing boundary. Build outputs, sample
videos, diagnostics, project data and backups are never discovered recursively.
Run ``python tools/prepare_github.py --check`` to validate and list the contents.
An existing output archive is refused instead of replaced.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
from pathlib import Path
import re
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[1]

REQUIRED_FILES = (
    "readme.md",
    "LICENSE",
    ".gitignore",
    "version.py",
    "update_checker.py",
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-build.txt",
    "start.cmd",
    "launcher.py",
    "app.py",
    "analysis_engine.py",
    "repair_engine.py",
    "export_options.py",
    "timed_regions.py",
    "motion_tracking.py",
    "donor_guard.py",
    "build_windows.py",
    "static/index.html",
    "static/style.css",
    "static/app.js",
    "desktop/.gitignore",
    "desktop/Cargo.toml",
    "desktop/Cargo.lock",
    "desktop/build.ps1",
    "desktop/README.md",
    "desktop/src/main.rs",
    "desktop/src/native.rs",
    "desktop/src/worker.rs",
    "tests/test_engine.py",
    "tests/test_export_settings.py",
    "tests/test_dynamic_repair.py",
    "tests/test_donor_guard.py",
    "tests/test_updates.py",
    "tools/run_sample.py",
    "tools/verify_sample.py",
    "tools/verify_export_settings.py",
    "tools/verify_dynamic_repair.py",
    "tools/make_dynamic_demo.py",
    "tools/check_packaged_dynamic.py",
    "tools/prepare_github.py",
    "docs/images/dynamic-repair-demo.png",
    "docs/images/local-repair-comparison.png",
)

# Optional files must also be explicitly approved here before publishing.
OPTIONAL_FILES = (
    ".gitattributes",
    "LICENSE.md",
    "NOTICE",
    "NOTICE.md",
    "THIRD_PARTY_NOTICES.md",
    ".github/workflows/ci.yml",
    ".github/workflows/ci.yaml",
)


def source_path(root: Path, relative: str) -> Path:
    path = root / relative
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"Source points outside the project: {relative}")
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != root.parent):
        raise ValueError(f"Symbolic links cannot be published: {relative}")
    if not path.is_file():
        raise ValueError(f"Required source file is missing: {relative}")
    return path


def source_files(root: Path) -> list[tuple[str, Path]]:
    names = list(REQUIRED_FILES)
    names.extend(relative for relative in OPTIONAL_FILES if (root / relative).exists())
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("Source allowlist contains duplicate paths.")
    return [(relative, source_path(root, relative)) for relative in sorted(names)]


def project_version(root: Path) -> str:
    path = source_path(root, "version.py")
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    version = None
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets = statement.targets
            value = statement.value
        elif isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
            value = statement.value
        else:
            continue
        if any(isinstance(target, ast.Name) and target.id == "VERSION" for target in targets):
            version = ast.literal_eval(value)
            break
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", version):
        raise ValueError("version.py must declare VERSION as a semantic version string.")
    return version


def create_archive(root: Path, output: Path, version: str, files: list[tuple[str, Path]]) -> None:
    if output.suffix.lower() != ".zip":
        raise ValueError("The output filename must end in .zip.")
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Output already exists; choose a new filename: {output}")
    output_path = output.resolve()
    if any(path.resolve() == output_path for _, path in files):
        raise ValueError("Output cannot replace a source file.")
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = f"VideoRepair-{version}/"
    # Mode x makes the no-overwrite guarantee hold even if another process
    # creates the destination after the existence check above.
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative, path in files:
            archive.write(source_path(root, relative), prefix + relative)
    with zipfile.ZipFile(output) as archive:
        expected = {prefix + relative for relative, _ in files}
        if set(archive.namelist()) != expected or archive.testzip() is not None:
            raise ValueError(f"Archive verification failed: {output}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="New .zip path; existing files are never overwritten")
    parser.add_argument("--check", action="store_true", help="Validate and list source files without creating an archive")
    arguments = parser.parse_args()
    try:
        version = project_version(ROOT)
        files = source_files(ROOT)
        if arguments.check:
            for relative, _ in files:
                print(relative)
            print(f"Validated {len(files)} source files for version {version}.")
            return 0
        output = (arguments.output or ROOT / "dist" / f"VideoRepair-{version}-release" / f"VideoRepair-{version}-source.zip").absolute()
        create_archive(ROOT, output, version, files)
        digest = hashlib.sha256()
        with output.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        print(f"Source archive: {output}")
        print(f"Files: {len(files)}; size: {output.stat().st_size:,} bytes")
        print(f"SHA-256: {digest.hexdigest()}")
        return 0
    except (OSError, ValueError, SyntaxError, zipfile.BadZipFile) as error:
        print(f"[ERROR] {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
