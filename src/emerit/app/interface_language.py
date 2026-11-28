# SPDX-License-Identifier: GPL-3.0-or-later
"""The small RAM receipt of one committed interface-language choice."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from emerit import i18n


class Refused(ValueError):
    """A language choice was refused before calling the writer's submit method."""


@dataclass(frozen=True, slots=True)
class Receipt:
    """Published by the existing writer only after its COMMIT has returned."""

    token: int
    code: str
    schema_version: int = 1


def confirmed(handle: Any, *, token: int, code: str) -> bool:
    """Inspect a terminal in RAM, never wait or infer a rollback from an error."""
    try:
        receipt = handle.receipt
        return (
            handle.done.is_set() is True
            and handle.committed is True
            and handle.error is None
            and type(receipt) is Receipt
            and type(receipt.schema_version) is int
            and receipt.schema_version == 1
            and type(receipt.token) is int
            and type(token) is int
            and token > 0
            and receipt.token == token
            and type(receipt.code) is str
            and receipt.code == code
            and code in i18n.LANGUAGES
        )
    except (AttributeError, TypeError):
        return False
