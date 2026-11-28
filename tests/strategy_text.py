# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Render Strategy cards and pages as plain text for assertions."""

from __future__ import annotations

from typing import Any

from emerit.msg import Arg, Msg, say
from emerit.strategy import Metric, Reason


def french(value: Any) -> Any:
    if isinstance(value, Msg | Arg):
        return say(value)
    if isinstance(value, Metric):
        return [french(value.label), french(value.value)]
    if isinstance(value, Reason):
        return french(value.text)
    if isinstance(value, dict):
        return {key: french(item) for key, item in value.items()}
    if isinstance(value, list):
        return [french(item) for item in value]
    if isinstance(value, tuple):
        return tuple(french(item) for item in value)
    return value
