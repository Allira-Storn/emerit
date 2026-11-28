# SPDX-License-Identifier: GPL-3.0-or-later
"""Bundled rare commodity identities, never a price or availability source."""

import tomllib
from copy import deepcopy
from functools import lru_cache
from importlib.resources import files


@lru_cache(maxsize=1)
def _catalogue() -> dict:
    return tomllib.loads(files("emerit").joinpath("data/rare_goods.toml").read_text(encoding="utf-8"))


def catalogue() -> dict:
    return deepcopy(_catalogue())


@lru_cache(maxsize=1)
def symbols() -> tuple[str, ...]:
    return tuple(sorted(_catalogue()["goods"]))


def known_rare(symbol: str) -> bool:
    """Positive reference only: an unlisted key is not proof of non-rarity."""
    return isinstance(symbol, str) and symbol.casefold() in _catalogue()["goods"]
