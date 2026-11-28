# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le lanceur de la suite (`tools/run_tests.py`) : des groupes qui ne coupent jamais un fichier, et rien qui reste
dans le dossier temporaire après une exécution tuée. Dossiers synthétiques, heure donnée par le test."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import run_tests  # noqa: E402

NOW = 1_800_000_000.0
POLICY_BASELINE = Path(__file__).with_name("test_suite_policy_baseline.json")


def _test_sources(root: Path):
    for directory, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name != "__pycache__" and not name.startswith(".env")]
        for name in files:
            if name.endswith(".py") and not name.startswith(".env."):
                yield Path(directory) / name


def _real_time_calls(source: str) -> Counter[tuple[str, str]]:
    tree = ast.parse(source)
    aliases = defaultdict(set)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name.split(".")[0]].add(
                    item.name if item.asname else item.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            for item in node.names:
                aliases[item.asname or item.name].add(f"{node.module}.{item.name}")

    clocks = {
        f"time.{name}"
        for name in (
            "sleep",
            "time",
            "time_ns",
            "monotonic",
            "monotonic_ns",
            "perf_counter",
            "perf_counter_ns",
            "process_time",
            "process_time_ns",
            "thread_time",
            "thread_time_ns",
            "clock_gettime",
            "clock_gettime_ns",
        )
    } | {
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "asyncio.sleep",
        "timeit.default_timer",
    }
    calls: Counter[tuple[str, str]] = Counter()

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.scope: list[str] = []

        def visit_FunctionDef(self, node):
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Call(self, node):
            name = ast.unparse(node.func)
            first, dot, rest = name.partition(".")
            resolved = {base + (dot + rest if dot else "") for base in aliases.get(first, {first})}
            if any(
                name in clocks
                or ("QTest." in name and name.rsplit(".", 1)[-1].startswith("qWait"))
                or name in {"qtbot.wait", "qtbot.waitUntil", "qtbot.waitSignal"}
                for name in resolved
            ):
                calls[(".".join(self.scope) or "<module>", ast.unparse(node))] += 1
            self.generic_visit(node)

    Visitor().visit(tree)
    return calls


def _policy_inventory(root: Path):
    numbered = []
    calls = {}
    for path in _test_sources(root):
        relative = path.relative_to(root).as_posix()
        if (path.name.startswith("test_") or path.name.endswith("_test.py")) and re.search(r"\d", path.stem):
            numbered.append(relative)
        found = _real_time_calls(path.read_text(encoding="utf-8"))
        if found:
            calls[relative] = [[scope, expression, count] for (scope, expression), count in sorted(found.items())]
    return {"numbered": sorted(numbered), "calls": dict(sorted(calls.items()))}


def _new_policy_debt(current, baseline):
    names = sorted(set(current["numbered"]) - set(baseline["numbered"]))
    additions = []
    for path, entries in current["calls"].items():
        old = {(scope, expression): count for scope, expression, count in baseline["calls"].get(path, [])}
        additions.extend(
            f"{path}: {scope}: {expression} (+{count - old.get((scope, expression), 0)})"
            for scope, expression, count in entries
            if count > old.get((scope, expression), 0)
        )
    return names, additions


def test_suite_introduces_no_numbered_files_or_real_time_calls() -> None:
    baseline = json.loads(POLICY_BASELINE.read_text(encoding="utf-8"))
    names, calls = _new_policy_debt(_policy_inventory(ROOT / "tests"), baseline)
    assert not names and not calls, f"New numbered test files: {names}\nNew real-time calls: {calls}"


def test_suite_policy_detects_new_calls_and_allows_fake_clocks(tmp_path: Path) -> None:
    source = tmp_path / "test_synthetic.py"
    source.write_text(
        "import time as clock\nfrom datetime import datetime as DateTime\n"
        "from PySide6.QtTest import QTest as Qt\n"
        "def check(fake):\n clock.sleep(1)\n DateTime.now()\n Qt.qWait(2)\n fake.now()\n",
        encoding="utf-8",
    )
    baseline = _policy_inventory(tmp_path)
    assert len(baseline["calls"]["test_synthetic.py"]) == 3
    source.write_text(source.read_text(encoding="utf-8") + " clock.sleep(1)\n", encoding="utf-8")
    (tmp_path / "test_feature_20261117.py").write_text("", encoding="utf-8")
    names, calls = _new_policy_debt(_policy_inventory(tmp_path), baseline)
    assert names == ["test_feature_20261117.py"]
    assert len(calls) == 1 and "clock.sleep(1) (+1)" in calls[0]


def test_suite_policy_finds_imported_aliases_and_changed_calls() -> None:
    source = (
        "from time import monotonic as elapsed\nfrom asyncio import sleep as pause\n"
        "from datetime import date as Calendar\n"
        "def check(qtbot, fake):\n elapsed()\n pause(1)\n Calendar.today()\n qtbot.wait(2)\n fake.sleep(1)\n"
    )
    found = _real_time_calls(source)
    assert {expression for _, expression in found} == {"elapsed()", "pause(1)", "Calendar.today()", "qtbot.wait(2)"}
    baseline = {
        "numbered": [],
        "calls": {"test_example.py": [[scope, expr, count] for (scope, expr), count in found.items()]},
    }
    changed = _real_time_calls(source.replace("pause(1)", "pause(2)"))
    current = {
        "numbered": [],
        "calls": {"test_example.py": [[scope, expr, count] for (scope, expr), count in changed.items()]},
    }
    names, calls = _new_policy_debt(current, baseline)
    assert not names and len(calls) == 1 and "pause(2)" in calls[0]


def test_groups_close_at_their_size_never_split_a_file_and_leave_a_p0_file_alone() -> None:
    files = [("tests/a.py", 100), ("tests/b.py", 200), ("tests/c_p0.py", 5), ("tests/d.py", 300), ("tests/e.py", 10)]

    groups = run_tests.groups_of(files, 250)

    assert [(group.number, group.files, group.tests) for group in groups] == [
        (1, ["tests/a.py"], 100),
        (2, ["tests/b.py"], 200),
        (3, ["tests/c_p0.py"], 5),
        (4, ["tests/d.py"], 300),
        (5, ["tests/e.py"], 10),
    ]
    assert sum(group.tests for group in groups) == sum(tests for _name, tests in files)


@pytest.mark.parametrize(("code", "case", "expected"), [(0, "", 0), (1, "<failure/>", 1), (1, "", 1)])
def test_ci_reports_failed_groups_including_errors_after_green_tests(
    tmp_path, monkeypatch, capsys, code, case, expected
):
    def group_process(command, *, stdout, **kwargs):
        report = next(Path(arg.removeprefix("--junitxml=")) for arg in command if arg.startswith("--junitxml="))
        report.write_text(
            f'<testsuite><testcase classname="checks" name="one">{case}</testcase></testsuite>', encoding="utf-8"
        )
        stdout.write("start marker" + "x" * 33_000 + "end marker")
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(run_tests, "collect", lambda _paths: [("tests/checks.py", 1)])
    monkeypatch.setattr(run_tests.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(run_tests.subprocess, "run", group_process)
    monkeypatch.setattr(sys, "argv", ["run_tests.py", "--show-failures"])
    assert run_tests.main() == expected
    output = capsys.readouterr().out
    assert ("end marker" in output) == bool(expected)
    assert "start marker" not in output
    assert ("FAILED checks.py::one" in output) == bool(case)


def test_measured_long_groups_start_early_without_losing_or_splitting_any_files() -> None:
    files = [
        ("tests/first.py", 150),
        ("tests/alone_p0.py", 2),
        ("tests/test_sheet_powerplay_preload.py", 150),
        ("tests/partner.py", 50),
        ("tests/test_sheet_cache_qt.py", 150),
        ("tests/test_destinations.py", 150),
        ("tests/last.py", 150),
    ]
    groups = run_tests.groups_of(files, 250)
    original = [(group.number, list(group.files), group.tests) for group in groups]

    ordered = run_tests.execution_order(groups)

    assert [group.files[0] for group in ordered[:3]] == [
        "tests/test_destinations.py",
        "tests/test_sheet_cache_qt.py",
        "tests/test_sheet_powerplay_preload.py",
    ]
    assert [group.files[0] for group in ordered[3:]] == [
        "tests/first.py",
        "tests/alone_p0.py",
        "tests/last.py",
    ]
    assert sorted((group.number, group.files, group.tests) for group in ordered) == original
    assert next(group for group in ordered if group.files[0].endswith("_p0.py")).files == ["tests/alone_p0.py"]


def test_sweep_removes_what_a_killed_run_left_a_day_ago_and_nothing_else(tmp_path: Path) -> None:
    killed_run = _folder(tmp_path, "emerit-suite-killed", age=2 * run_tests.DAY)
    (killed_run / "tmp003" / "test_x0").mkdir(parents=True)
    (killed_run / "tmp003" / "test_x0" / "emerit.sqlite3").write_bytes(b"synthetic")
    _aged(killed_run, 2 * run_tests.DAY)
    killed_process = _folder(tmp_path, "emerit-tests-killed", age=1.5 * run_tests.DAY)
    running = _folder(tmp_path, "emerit-suite-running", age=600.0)
    yesterday_evening = _folder(tmp_path, "emerit-tests-recent", age=0.9 * run_tests.DAY)
    foreign = _folder(tmp_path, "pytest-of-someone", age=30 * run_tests.DAY)
    not_a_folder = tmp_path / "emerit-suite-notes.txt"
    not_a_folder.write_text("synthetic", encoding="utf-8")
    _aged(not_a_folder, 30 * run_tests.DAY)

    removed = run_tests.sweep(tmp_path, NOW)

    assert sorted(removed) == sorted([killed_run, killed_process])
    assert not killed_run.exists() and not killed_process.exists()
    assert running.is_dir() and yesterday_evening.is_dir() and foreign.is_dir() and not_a_folder.is_file()


def test_sweep_of_a_missing_or_empty_folder_removes_nothing(tmp_path: Path) -> None:
    assert run_tests.sweep(tmp_path, NOW) == []
    assert run_tests.sweep(tmp_path / "absent", NOW) == []


def test_the_runner_and_the_shell_helper_ask_windows_for_no_error_dialog() -> None:
    run_tests.quiet()

    if os.name == "nt":
        import ctypes

        assert ctypes.WinDLL("kernel32").GetErrorMode() & 0x8003 == 0x8003
    helper = (ROOT / "tools" / "quiet.ps1").read_text(encoding="utf-8")
    assert "SetErrorMode" in helper and "0x8003" in helper


def _folder(parent: Path, name: str, *, age: float) -> Path:
    path = parent / name
    path.mkdir()
    _aged(path, age)
    return path


def _aged(path: Path, age: float) -> None:
    os.utime(path, (NOW - age, NOW - age))


def test_failed_unicode_names_and_output_reach_the_final_summary_on_a_narrow_console(tmp_path, monkeypatch):
    from io import BytesIO, TextIOWrapper

    def group_process(command, *, stdout, env, **kwargs):
        assert env["PYTHONIOENCODING"] == "utf-8"
        report = next(Path(arg.removeprefix("--junitxml=")) for arg in command if arg.startswith("--junitxml="))
        report.write_text(
            '<testsuite><testcase classname="checks" name="測定"><failure/></testcase></testsuite>', encoding="utf-8"
        )
        stdout.write("12\u202f345 → 測定")
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(run_tests, "collect", lambda _paths: [("tests/checks.py", 1)])
    monkeypatch.setattr(run_tests.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(run_tests.subprocess, "run", group_process)
    monkeypatch.setattr(sys, "argv", ["run_tests.py", "--show-failures"])
    with TextIOWrapper(BytesIO(), encoding="cp1252", errors="strict", write_through=True) as output:
        monkeypatch.setattr(sys, "stdout", output)
        assert run_tests.main() == 1
        printed = output.buffer.getvalue().decode("cp1252")
    assert "1 tests: 0 passed, 1 failed, 0 skipped" in printed
    assert r"FAILED checks.py::\u6e2c\u5b9a" in printed
    assert r"12\u202f345 \u2192 \u6e2c\u5b9a" in printed
