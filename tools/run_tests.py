# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Run the whole test suite on several processes: the test files, in their collection order, are cut into groups of
about 250 tests, each group runs in its own pytest process, eight at a time.

A fresh process per group is what keeps the suite fast and its failures small. The Qt tests leave windows and worker
threads behind (after twenty modules one process held 12 000 widgets), every later test pays for them, and tearing
them down from outside crashes the ones that are still at work; a native crash, when one happens, costs its group and
not the run. The run always goes to the end and lists every failure.

Nothing piles up: each group's temporary folder goes when the group ends, and a run starts by removing what a killed
run left more than a day ago.

Usage:
    python tools/run_tests.py                 # the whole suite
    python tools/run_tests.py -j 4            # on four processes
    python tools/run_tests.py --low           # below normal priority, when the machine is used for something else
    python tools/run_tests.py tests/test_markets.py tests/test_net.py   # only these files, cut the same way

To run one file or one test while working on it, call pytest directly: `python -m pytest tests/test_markets.py -k pad`.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLLECTED = re.compile(r"^(tests[\\/].+?\.py): (\d+)$")
# what a test process leaves in the temporary folder when it is killed: the folder of a run (this script) and the
# throw-away user folders of a test process (`tests/conftest.py`)
LEFTOVERS = ("emerit-suite-", "emerit-tests-")
DAY = 86_400.0
# Groups containing these files were the longest in the measured Windows run
# of 17 November 2026. Start them early so they do not leave seven workers idle
# at the end. The markers identify groups, not individual file timings.
EARLY_GROUP_MARKERS = (
    "tests/test_destinations.py",
    "tests/test_sheet_cache_qt.py",
    "tests/test_sheet_powerplay_preload.py",
    "tests/test_local_ranking_window_20261110.py",
)


@dataclass
class Group:
    number: int
    files: list[str]
    tests: int
    seconds: float = 0.0
    code: int = 0
    passed: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=list)
    crashed: bool = False


def collect(paths: list[str]) -> list[tuple[str, int]]:
    """The test files and how many tests each one holds, in collection order."""
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *paths],
        cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    files = [
        (m.group(1).replace("\\", "/"), int(m.group(2))) for m in map(COLLECTED.match, done.stdout.splitlines()) if m
    ]
    if done.returncode != 0 or not files:
        sys.stdout.write(done.stdout[-4000:] + done.stderr[-2000:])
        raise SystemExit(f"collection failed (exit {done.returncode})")
    return files


def groups_of(files: list[tuple[str, int]], size: int) -> list[Group]:
    """Consecutive files, a group closing once it holds `size` tests: a file is never split. A file named `*_p0.py`
    gets a process to itself: it checks that the core imports nothing of the window, which only holds in a process
    where no other test module has imported Qt."""
    found: list[Group] = []
    current: list[str] = []
    count = 0
    for name, tests in files:
        alone = name.endswith("_p0.py")
        if current and (alone or count + tests > size):
            found.append(Group(len(found) + 1, current, count))
            current, count = [], 0
        current.append(name)
        count += tests
        if alone:
            found.append(Group(len(found) + 1, current, count))
            current, count = [], 0
    if current:
        found.append(Group(len(found) + 1, current, count))
    return found


def execution_order(groups: list[Group]) -> list[Group]:
    """Start measured long groups first, retaining group identity and all files."""

    def priority(group: Group) -> int:
        return next(
            (index for index, marker in enumerate(EARLY_GROUP_MARKERS) if marker in group.files),
            len(EARLY_GROUP_MARKERS),
        )

    return sorted(groups, key=priority)


def sweep(folder: Path, now: float, older_than: float = DAY) -> list[Path]:
    """Remove from the temporary folder what a killed run left: a run that ends removes its own folders, one that is
    killed cannot, and nothing else ever comes back for them (290 GB had piled up that way by November 2026). Only
    folders named after `LEFTOVERS` and untouched for a day: a run lasts minutes, so none of them is in use."""
    removed: list[Path] = []
    for prefix in LEFTOVERS:
        for path in folder.glob(prefix + "*"):
            try:
                old = path.is_dir() and not path.is_symlink() and now - path.stat().st_mtime > older_than
            except OSError:
                continue
            if old:
                shutil.rmtree(path, ignore_errors=True)
                removed.append(path)
    return removed


def quiet() -> None:
    """No Windows error dialog for this process nor for the pytest processes it starts, which inherit the error mode:
    one that cannot start, or that crashes, ends with an exit code instead of a box on the desktop of whoever is
    using the machine. `tests/conftest.py` does the same inside each test process."""
    if os.name == "nt":
        import ctypes

        kernel = ctypes.WinDLL("kernel32")
        kernel.SetErrorMode(kernel.GetErrorMode() | 0x8003)  # critical error, fault and open-file boxes


def run(group: Group, folder: Path, low: bool) -> Group:
    """One pytest process for the group; its result is read from its junit file."""
    report = folder / f"group{group.number:03d}.xml"
    log = folder / f"group{group.number:03d}.log"
    temporary = folder / f"tmp{group.number:03d}"
    command = [
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
        f"--junitxml={report}", f"--basetemp={temporary}", *group.files,
    ]  # fmt: skip
    flags = subprocess.BELOW_NORMAL_PRIORITY_CLASS if low and os.name == "nt" else 0
    started = time.perf_counter()
    try:
        with log.open("w", encoding="utf-8", errors="replace") as output:
            group.code = subprocess.run(
                command,
                cwd=ROOT,
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            ).returncode
    finally:
        # what the tests wrote (a database of half a megabyte for most of them) goes with the group, also when the
        # run is interrupted: nothing piles up
        shutil.rmtree(temporary, ignore_errors=True)
    group.seconds = time.perf_counter() - started
    seen = 0
    if report.is_file():
        try:
            for case in ET.parse(report).getroot().iter("testcase"):
                seen += 1
                name = f"{case.get('classname', '').replace('.', '/')}.py::{case.get('name', '')}"
                if case.find("failure") is not None or case.find("error") is not None:
                    group.failed.append(name)
                elif case.find("skipped") is not None:
                    group.skipped += 1
                else:
                    group.passed += 1
        except ET.ParseError:
            seen = 0
    # A nonzero exit must still fail the suite when a plugin reports an error after writing green test cases.
    expected_code = 1 if group.failed else 0
    group.crashed = seen < group.tests or group.code != expected_code
    return group


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", help="test files or folders (default: the whole suite)")
    parser.add_argument("-j", "--jobs", type=int, default=8, help="pytest processes at a time (default 8)")
    parser.add_argument("--group", type=int, default=250, help="tests per process (default 250)")
    parser.add_argument("--low", action="store_true", help="below normal priority")
    parser.add_argument("--show-failures", action="store_true", help="print the tail of each failing group's log")
    parser.add_argument("--keep", action="store_true", help="keep the logs and reports even when everything passes")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    quiet()
    started = time.perf_counter()
    groups = groups_of(collect(args.paths), max(1, args.group))
    total = sum(group.tests for group in groups)
    left = sweep(Path(tempfile.gettempdir()), time.time())
    if left:
        print(f"removed {len(left)} folder{'' if len(left) == 1 else 's'} left by interrupted runs", flush=True)
    folder = Path(tempfile.mkdtemp(prefix="emerit-suite-"))
    print(f"{total} tests in {len(groups)} groups, {args.jobs} at a time", flush=True)
    finished: list[Group] = []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for future in as_completed([pool.submit(run, group, folder, args.low) for group in execution_order(groups)]):
            group = future.result()
            finished.append(group)
            state = "GROUP ERROR" if group.crashed else f"{len(group.failed)} FAILED" if group.failed else "ok"
            progress = f"[{len(finished):3d}/{len(groups)}] group {group.number:3d}"
            print(f"{progress}: {group.tests:4d} tests, {group.seconds:5.0f} s, {state}", flush=True)
    finished.sort(key=lambda group: group.number)
    failed = [name for group in finished for name in group.failed]
    crashed = [group for group in finished if group.crashed]
    passed = sum(group.passed for group in finished)
    skipped = sum(group.skipped for group in finished)
    print()
    for group in crashed:
        print(
            f"group {group.number} returned incomplete or inconsistent results (exit {group.code}): "
            f"{group.files[0]} … {group.files[-1]}"
        )
        print(f"    log: {folder / f'group{group.number:03d}.log'}")
    if args.show_failures:
        for group in finished:
            if group.failed or group.crashed:
                with (folder / f"group{group.number:03d}.log").open("rb") as stream:
                    size = stream.seek(0, os.SEEK_END)
                    stream.seek(max(0, size - 32_768))
                    output = stream.read().decode("utf-8", "replace").replace("\r\n", "\n")
                    print(f"Output from group {group.number}:\n{output}")
    for name in failed:
        print(f"FAILED {name}")
    elapsed = time.perf_counter() - started
    print(
        f"{total} tests: {passed} passed, {len(failed)} failed, {skipped} skipped"
        + (f", {len(crashed)} groups with incomplete or inconsistent results" if crashed else "")
        + f" in {elapsed:.0f} s ({sum(group.seconds for group in finished):.0f} s of pytest)"
    )
    if failed or crashed or args.keep:
        print(f"logs and reports: {folder}")
    else:
        shutil.rmtree(folder, ignore_errors=True)
    return 1 if failed or crashed else 0


if __name__ == "__main__":
    raise SystemExit(main())
