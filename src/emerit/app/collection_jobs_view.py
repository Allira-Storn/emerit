# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Project received task facts into the shared table without acquiring new data."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from math import isfinite
from typing import Any

from emerit.app import present
from emerit.i18n import N_, Lang
from emerit.powerplay import parse_timestamp


def task_key(value: Any) -> str | None:
    """Keep an exact usable technical name; never manufacture an identity."""
    return value if type(value) is str and value.strip() else None


def _finished_key(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_timestamp(value).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _due_key(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) and isfinite(value) else None


def job_rows(jobs: Sequence[Mapping[str, Any]], now: datetime, *, lang: Lang) -> list[dict[str, Any]]:
    """Keep canonical text and typed sort keys, with failed last attempts first by default."""
    ordered = sorted(jobs, key=lambda job: job.get("last_status") != "erreur")
    rows = []
    for job in ordered:
        text = present.job_row(dict(job), now, lang=lang)
        tip = present.job_tooltip(dict(job), lang=lang)
        keys = (None, None, _finished_key(job.get("last_finished_at")), _due_key(job.get("due_in_seconds")), None)
        rows.append(
            {
                "key": task_key(job.get("name")),
                "cells": [[value, key, tip] for value, key in zip(text, keys, strict=True)],
            }
        )
    return rows


DETAIL_TITLE = N_("Détail de la tâche")
DETAIL_EMPTY = N_("Sélectionne une tâche pour voir son détail.")
DETAIL_INTERVAL = N_("Intervalle configuré")
DETAIL_MINIMUM_GAP = N_("Délai minimal configuré")
DETAIL_NOTE = N_(
    "L’intervalle et le délai minimal sont des valeurs configurées."
    " Le délai de reprise après erreur peut être différent."
)


def _finite_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def configured_duration(value: Any, *, lang: Lang) -> str:
    """Render a received configuration duration without an artificial waiting floor."""
    if not _finite_number(value) or value < 0:
        return "?"
    if value == 0:
        return lang.num(0) + " s"
    if value % 3600 == 0:
        return lang.num(value // 3600) + " h"
    if value % 60 == 0:
        return lang.num(value // 60) + " min"
    digits = max(0, -Decimal(str(value)).as_tuple().exponent)
    text = lang.num(value) if value % 1 == 0 else lang.decimal(value, digits)
    return text + " s"


def job_detail(job: Mapping[str, Any] | None, now: datetime, *, lang: Lang) -> dict[str, Any]:
    """Project only the selected task's admitted facts, preserving unknown values."""
    document = {
        "title": lang.tr(DETAIL_TITLE),
        "name": "",
        "description": "",
        "fields": [],
        "summary_label": "",
        "summary": "",
        "note": "",
        "empty": lang.tr(DETAIL_EMPTY),
    }
    if job is None:
        return document

    finished = job.get("last_finished_at")
    finished_known = _finished_key(finished) is not None
    due = job.get("due_in_seconds")
    due_known = _finite_number(due)
    running, enabled = job.get("running"), job.get("enabled")
    requested, status = job.get("requested"), job.get("last_status")
    state_known = running is True or (
        running is False
        and (
            enabled is False
            or (
                enabled is True
                and (
                    (type(requested) is str and bool(requested))
                    or (requested in (None, "") and type(status) is str and bool(status))
                )
            )
        )
    )
    safe_job = dict(job)
    safe_job.update(
        running=running is True,
        enabled=enabled is not False,
        requested=requested if type(requested) is str else None,
        last_status=status if type(status) is str else None,
        last_finished_at=finished if finished_known else None,
        due_in_seconds=due if due_known else None,
    )
    row = present.job_row(safe_job, now, lang=lang)
    key = task_key(job.get("name"))
    description = present.JOB_HELP.get(key)
    summary = (
        present.job_summary(job, lang=lang)
        if job.get("name") == "candidates" and type(job.get("last_outcome")) is str
        else job.get("last_summary")
    )
    document.update(
        name=row[0] if key is not None else "?",
        description=lang.tr(description) if description else "",
        fields=[
            [lang.tr(present.JOB_COLUMNS[1]), row[1] if state_known else "?"],
            [lang.tr(present.JOB_COLUMNS[2]), row[2] if finished_known else "?"],
            [lang.tr(present.JOB_COLUMNS[3]), row[3] if due_known else "?"],
            [lang.tr(DETAIL_INTERVAL), configured_duration(job.get("interval_seconds"), lang=lang)],
            [lang.tr(DETAIL_MINIMUM_GAP), configured_duration(job.get("min_gap_seconds"), lang=lang)],
        ],
        summary_label=lang.tr(present.JOB_COLUMNS[4]),
        summary=summary if type(summary) is str else "",
        note=lang.tr(DETAIL_NOTE),
        empty="",
    )
    return document
