# SPDX-License-Identifier: GPL-3.0-or-later
"""Identify a packaged build without reading the player's configuration."""

from __future__ import annotations

import importlib
import re
import sys
from datetime import datetime


def _read_identity() -> tuple[str, str | None]:
    """Return source, unavailable, or a validated UTC build timestamp."""
    if not getattr(sys, "frozen", False):
        return "source", None
    try:
        module = importlib.import_module("emerit_build_identity")
        timestamp = getattr(module, "BUILT_AT_UTC", None)
        build_id = getattr(module, "BUILD_ID", None)
        if (
            not isinstance(timestamp, str)
            or len(timestamp) > 32
            or not isinstance(build_id, str)
            or re.fullmatch(r"[0-9a-f]{32}", build_id) is None
        ):
            return "unavailable", None
        parsed = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S.%fZ")
    except (Exception, SystemExit):  # noqa: BLE001 - a missing or damaged build identity must not stop the window
        return "unavailable", None
    return "built", f"{parsed:%Y-%m-%d %H:%M:%S} UTC · {build_id}"


# PyInstaller may reopen the executable when importing from its archive. Read
# once at startup, before its files can be replaced while the window is open.
_IDENTITY = _read_identity()


def identity() -> tuple[str, str | None]:
    """Return the identity captured for this process at startup."""
    return _IDENTITY
