# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Relaunch the same command only after the previous process has exited."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from emerit.app import lock

PARENT_VARIABLE = "EMERIT_RESTART_PARENT"
WAIT_SECONDS = 60.0


def launch() -> None:
    """Start the same entry point and options, with a fresh PyInstaller environment."""
    command = [sys.executable, *sys.argv[1:]] if getattr(sys, "frozen", False) else list(sys.orig_argv)
    environment = os.environ.copy()
    environment[PARENT_VARIABLE] = str(os.getpid())
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(command, env=environment)  # noqa: S603 - replay the current executable and arguments


def wait_for_previous() -> bool:
    """Wait for the old process, including its remaining daemon threads, to exit."""
    value = os.environ.pop(PARENT_VARIABLE, "")
    if not value:
        return True
    try:
        pid = int(value)
    except ValueError:
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    deadline = time.monotonic() + WAIT_SECONDS
    while lock.process_alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True
