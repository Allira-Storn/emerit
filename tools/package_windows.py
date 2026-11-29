# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Windows downloads locally from one audited Git revision."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from release import ROOT, check_source_history, current_version, section


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def compiler() -> Path:
    on_path = shutil.which("ISCC.exe")
    if on_path:
        return Path(on_path)
    for variable, folder in (("LOCALAPPDATA", "Programs/Inno Setup 6"), ("ProgramFiles(x86)", "Inno Setup 6")):
        if base := os.getenv(variable):
            path = Path(base) / folder / "ISCC.exe"
            if path.is_file():
                return path
    raise SystemExit("Install Inno Setup 6 or add ISCC.exe to PATH.")


def check_portable(portable: Path, source: Path, smoke: Path, env: dict[str, str]) -> None:
    with zipfile.ZipFile(portable) as archive:
        archive.extractall(smoke)
    for item in [source / name for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "DATA_SOURCES.md")]:
        if sha256(item) != sha256(smoke / item.name):
            raise SystemExit(f"Portable notice differs: {item.name}")
    for item in (source / "licenses").iterdir():
        if item.is_file() and sha256(item) != sha256(smoke / "_internal/licenses" / item.name):
            raise SystemExit(f"Portable licence differs: {item.name}")
    (smoke / "journal").mkdir()
    subprocess.run(
        [
            smoke / "Emerit.exe",
            "--no-env-file",
            "--data-dir",
            "data",
            "--journal-dir",
            "journal",
            "--no-eddn",
            "--no-journal",
            "--smoke",
            "4",
        ],
        cwd=smoke,
        env={**env, "EMERIT_OFFLINE_MODE": "true", "EMERIT_JOBS_ENABLED": "false", "EMERIT_UPDATE_CHECK": "false"},
        timeout=180,
        check=True,
    )
    if not (smoke / "data/emerit.sqlite3").is_file():
        raise SystemExit("The extracted portable did not create its local database.")


def package(
    rehearsal: bool,
    output: Path | None,
    source_root: Path = ROOT,
    test_jobs: int | None = None,
    *,
    isolate_test_files: bool = False,
) -> Path:
    if sys.platform != "win32" or sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
        raise SystemExit("Use 64-bit Python 3.13 on Windows.")
    iscc = compiler()
    source_root = source_root.resolve(strict=True)
    check_source_history(source_root)
    if test_jobs is not None and test_jobs < 1:
        raise SystemExit("Use at least one test process.")

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=source_root, text=True).strip()

    if git("status", "--porcelain"):
        raise SystemExit("Commit the intended release files before building.")
    revision = git("rev-parse", "HEAD")
    version = ".".join(str(part) for part in current_version(source_root / "src/emerit/__init__.py"))
    tag = f"v{version}"
    if not rehearsal and tag not in git("tag", "--points-at", revision).splitlines():
        raise SystemExit(f"The checked-out revision must carry the matching {tag} tag.")
    suffix = f"rehearsal-{version}-{revision[:8]}" if rehearsal else f"release-{version}"
    destination = (output or source_root / "dist") / suffix
    if destination.exists():
        raise SystemExit(f"Output already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "QT_QPA_PLATFORM": "offscreen"}
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    with tempfile.TemporaryDirectory(prefix="emerit-package-") as temporary:
        scratch = Path(temporary)
        source = scratch / "src"
        archive = scratch / "source.zip"
        subprocess.run(["git", "archive", "--format=zip", "-o", archive, revision], cwd=source_root, check=True)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(source)
        heading = "## [Unreleased]" if rehearsal else f"## [{version}]"
        if not section((source / "CHANGELOG.md").read_text(encoding="utf-8"), heading):
            raise SystemExit(f"Missing release notes under {heading}")

        def run(*args: str | Path) -> None:
            subprocess.run(args, cwd=source, env=env, check=True)

        run(sys.executable, "-m", "venv", ".venv")
        python = source / ".venv/Scripts/python.exe"
        run(python, "-m", "pip", "install", "-c", "tools/windows-build-constraints.txt", "-e", ".[dev,build]")
        run(python, "-m", "ruff", "check", "src", "tests", "tools")
        run(python, "-m", "ruff", "format", "--check", "src", "tests", "tools")
        run(python, "tools/messages.py", "check")
        workers = [] if test_jobs is None else ["--jobs", str(test_jobs)]
        grouping = ["--group", "1"] if isolate_test_files else []
        run(python, "tools/run_tests.py", "--low", "--show-failures", *workers, *grouping)
        run("powershell.exe", "-NoProfile", "-Command", r". .\tools\quiet.ps1; .\build_exe.ps1")
        run(iscc, "/Qp", f"/DAppVersion={version}", "installer/emerit.iss")
        # Rename only the complete set into place, on the same filesystem.
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".emerit-package-") as staging:
            files = Path(staging) / "downloads"
            files.mkdir()
            prefix = f"Emerit-{version}"
            setup = files / f"{prefix}-setup.exe"
            shutil.copyfile(source / "installer/Output" / setup.name, setup)
            portable = Path(shutil.make_archive(str(files / f"{prefix}-win64"), "zip", source / "dist/Emerit"))
            check_portable(portable, source, scratch / "smoke", env)
            sums = {item.name: sha256(item) for item in (setup, portable)}
            (files / "SHA256SUMS").write_text(
                "".join(f"{digest}  {name}\n" for name, digest in sums.items()), encoding="ascii", newline="\n"
            )
            run(python, "tools/release.py", "--latest", setup)
            manifest = source / "latest.json"
            latest = json.loads(manifest.read_text(encoding="utf-8"))
            if (latest["version"], latest["setup"], latest["size"], latest["sha256"]) != (
                version,
                f"https://github.com/Allira-Storn/emerit/releases/download/{tag}/{setup.name}",
                setup.stat().st_size,
                sums[setup.name],
            ):
                raise SystemExit("Update manifest differs from the packaged installer.")
            shutil.copyfile(manifest, files / manifest.name)
            files.rename(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rehearsal", action="store_true", help="check an untagged revision in a rehearsal folder")
    parser.add_argument("--output", type=Path, help="parent of the finished release folder (default: dist)")
    parser.add_argument("--source-root", type=Path, default=ROOT, help="clean checkout of the revision to package")
    parser.add_argument("--test-jobs", type=int, help="number of concurrent test groups (default: suite setting)")
    parser.add_argument("--isolate-test-files", action="store_true", help="run each test file in a fresh process")
    options = parser.parse_args()
    print(
        package(
            options.rehearsal,
            options.output,
            options.source_root,
            options.test_jobs,
            isolate_test_files=options.isolate_test_files,
        )
    )
