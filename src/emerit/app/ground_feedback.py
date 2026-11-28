# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""In-memory, scoped acknowledgements for ground writes, independent of editable drafts and Qt."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from emerit import i18n
from emerit.i18n import N_, tr

PENDING = N_("Enregistrement en cours")
FAILED = N_("L'enregistrement n'a pas abouti.")
LINE_FAILED = N_("La modification n'a pas abouti.")
DISPLAY_PENDING = N_("Modification enregistrée ; affichage à confirmer par une nouvelle lecture.")
RESULT_CONTEXT = N_("{0} · {1}")
OPERATIONS = {
    "save": N_("Enregistrement"),
    "delete": N_("Suppression"),
    "capture": N_("Rapprochement F10"),
    "state": N_("État du gisement"),
}


@dataclass(frozen=True)
class Intent:
    """Identity and draft captured before submitting a write, including its requested state."""

    serial: int
    address: int
    system: str
    body: str
    operation: str
    object_key: str
    channel: Literal["form", "line"]
    signature: tuple[Any, ...]
    state: str | None = None
    object_label: str = ""
    affected: tuple[str, ...] = ()

    @property
    def context(self) -> tuple[int, str]:
        return self.address, self.body

    @property
    def key(self) -> tuple[int, str, str, str]:
        return self.address, self.body, self.channel, self.object_key


@dataclass
class Result:
    intent: Intent
    success: str
    outcome: Literal["pending", "success", "error"] = "pending"
    refusal: i18n.Refusal | None = None
    display_pending: bool = False

    def text(self) -> str:
        """Technical exceptions never enter user-facing messages; a typed refusal retains its useful reason."""
        if self.outcome == "pending":
            text = tr(PENDING)
        elif self.outcome == "success":
            text = self.success
        else:
            text = tr(FAILED if self.intent.channel == "form" else LINE_FAILED)
        context = tr(RESULT_CONTEXT).format(self.intent.system or self.intent.address, self.intent.body)
        operation = tr(OPERATIONS[self.intent.operation])
        identity = " · ".join(part for part in (context, operation, self.intent.object_label) if part)
        parts = [text, identity]
        if self.outcome == "error" and self.refusal is not None:
            parts.append(i18n.reason(self.refusal))
        if self.outcome == "success" and self.display_pending:
            parts.append(tr(DISPLAY_PENDING))
        return "\n".join(parts)


class Ledger:
    """Keep independent pending writes and failures, and only the latest success per context and channel."""

    def __init__(self) -> None:
        self.results: dict[tuple[int, str, str, str], Result] = {}

    def start(self, intent: Intent, success: str) -> Result:
        result = Result(intent, success)
        self.results[intent.key] = result
        return result

    def finish(self, result: Result, error: BaseException | None) -> None:
        result.outcome = "error" if error is not None else "success"
        result.refusal = error if isinstance(error, i18n.Refusal) else None
        if error is None:
            successes = [
                old
                for old in self.results.values()
                if old.outcome == "success"
                and old.intent.context == result.intent.context
                and old.intent.channel == result.intent.channel
            ]
            latest = max((old.intent.serial for old in successes), default=result.intent.serial)
            for key, old in list(self.results.items()):
                if (
                    old.outcome == "success"
                    and old.intent.context == result.intent.context
                    and old.intent.channel == result.intent.channel
                    and old.intent.serial < latest
                ):
                    self.results.pop(key)

    def for_context(self, context: tuple[int, str] | None, channel: str) -> list[Result]:
        return sorted(
            (r for r in self.results.values() if r.intent.context == context and r.intent.channel == channel),
            key=lambda result: ({"error": 0, "pending": 1, "success": 2}[result.outcome], result.intent.serial),
        )
