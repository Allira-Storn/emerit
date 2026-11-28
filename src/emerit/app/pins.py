# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Les fiches épinglées : suivre d'autres
systèmes que le tien et y revenir en un clic, depuis n'importe quel écran, dans la facette où tu les as laissés.

Deux sortes de pastilles dans la barre des écrans : les fiches épinglées (huit au plus, dans ton ordre, gardées d'un
lancement à l'autre par la méta `ui:pinned_systems`) et la dernière fiche consultée qui ne l'est pas (une seule, la
suivante la remplace, elle ne survit pas au redémarrage). Ici suit toujours ta position (décision 14) : épingler le
système où tu es ne le quitte pas. Ce module ne connaît pas Qt : la liste, son ordre, la facette de chaque fiche, la
limite et l'écriture de la méta ; `pins_qt` les montre et les relie à la fenêtre."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from emerit.app.present import SHEET_FACETS

PINNED_KEY = "pinned_systems"  # méta `ui:` : les fiches épinglées, leur ordre et leur facette
PIN_LIMIT = 8  # décision 22 : huit fiches épinglées au plus
DEFAULT_FACET = "todo"  # « Quoi faire », la facette d'une fiche ouverte sans origine


@dataclass(frozen=True, slots=True)
class Pin:
    """Une fiche de la barre : son système (l'adresse, et le nom gardé tel quel : un système dont la base ne sait rien
    garde son nom) et la facette où tu l'as laissée."""

    address: int
    name: str
    facet: str = DEFAULT_FACET


def facet_or_default(facet: str | None) -> str:
    """Une facette de la fiche (`present.SHEET_FACETS`), « Quoi faire » pour toute autre valeur."""
    return facet if facet in SHEET_FACETS else DEFAULT_FACET


def decode(text: str | None) -> list[Pin]:
    """Les fiches épinglées mémorisées, dans leur ordre (`order`, à défaut leur rang) ; une méta illisible, une entrée
    sans adresse ou déjà vue, ce qui passe la limite : écartés, sans erreur (la barre démarre alors sans elles)."""
    try:
        rows = json.loads(text) if text else []
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    found: list[tuple[int, int, Pin]] = []
    seen: set[int] = set()
    for rank, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        try:
            address = int(row["address"])
        except (KeyError, TypeError, ValueError):
            continue
        if address in seen:
            continue
        seen.add(address)
        order = row.get("order")
        place = order if isinstance(order, int) and not isinstance(order, bool) else rank
        name = str(row.get("name") or "").strip() or str(address)
        found.append((place, rank, Pin(address, name, facet_or_default(row.get("facet")))))
    found.sort(key=lambda item: (item[0], item[1]))
    return [pin for _place, _rank, pin in found][:PIN_LIMIT]


def encode(pinned: Sequence[Pin]) -> str:
    """La méta `ui:pinned_systems` : une entrée par fiche épinglée, son adresse, son nom, sa facette, son ordre."""
    rows = [
        {"address": pin.address, "name": pin.name, "facet": pin.facet, "order": order}
        for order, pin in enumerate(pinned)
    ]
    return json.dumps(rows, ensure_ascii=False, sort_keys=True)


class Pins:
    """Les fiches épinglées, dans l'ordre de la barre, et la dernière fiche consultée qui ne l'est pas (`last`)."""

    def __init__(self, pinned: Iterable[Pin] = ()) -> None:
        self.pinned: list[Pin] = []
        for pin in pinned:
            if len(self.pinned) < PIN_LIMIT and self.index(pin.address) < 0:
                self.pinned.append(pin)
        self.last: Pin | None = None

    @property
    def full(self) -> bool:
        return len(self.pinned) >= PIN_LIMIT

    def index(self, address: int) -> int:
        """Le rang d'une fiche épinglée dans la barre, -1 si ce système ne l'est pas."""
        return next((rank for rank, pin in enumerate(self.pinned) if pin.address == int(address)), -1)

    def is_pinned(self, address: int | None) -> bool:
        return address is not None and self.index(address) >= 0

    def entry(self, address: int) -> Pin | None:
        """La fiche de ce système dans la barre : épinglée, ou la dernière consultée ; None sinon."""
        rank = self.index(address)
        if rank >= 0:
            return self.pinned[rank]
        if self.last is not None and self.last.address == int(address):
            return self.last
        return None

    def pin(self, address: int, name: str | None, facet: str | None) -> bool:
        """Épingle la fiche d'un système, au bout de la barre ; la dernière fiche consultée de ce système y passe.
        False : déjà épinglée, ou les huit places sont prises."""
        if self.is_pinned(address) or self.full:
            return False
        self.pinned.append(Pin(int(address), str(name or "").strip() or str(address), facet_or_default(facet)))
        if self.last is not None and self.last.address == int(address):
            self.last = None
        return True

    def unpin(self, address: int, *, shown: int | None = None) -> Pin | None:
        """Désépingle ; la fiche ôtée, ou None. `shown` : le système que la fiche consultée montre à l'écran ; ôté
        pendant qu'il est affiché, il redevient la dernière fiche consultée (sa pastille reste, en italique)."""
        rank = self.index(address)
        if rank < 0:
            return None
        pin = self.pinned.pop(rank)
        if shown is not None and int(shown) == pin.address:
            self.last = pin
        return pin

    def move(self, address: int, index: int) -> bool:
        """Pose une fiche épinglée à la place `index`, comptée dans la barre d'avant le déplacement (0 : en tête,
        le nombre de fiches : au bout), là où une pastille tirée est lâchée ; False si rien ne bouge."""
        old = self.index(address)
        if old < 0:
            return False
        index = max(0, min(int(index), len(self.pinned)))
        if index > old:
            index -= 1  # la place se comptait avec la fiche encore là
        if index == old:
            return False
        self.pinned.insert(index, self.pinned.pop(old))
        return True

    def shift(self, address: int, step: int) -> bool:
        """« Monter » (-1), « Descendre » (+1) : un rang de plus ou de moins ; False aux bouts."""
        old = self.index(address)
        new = old + int(step)
        if old < 0 or not 0 <= new < len(self.pinned):
            return False
        self.pinned.insert(new, self.pinned.pop(old))
        return True

    def consulted(self, address: int, name: str | None, facet: str | None) -> bool:
        """La fiche consultée montre ce système, dans cette facette : épinglé, sa facette suit (True : la méta est à
        récrire) ; sinon il devient la dernière fiche consultée, à la place de la précédente."""
        facet = facet_or_default(facet)
        rank = self.index(address)
        if rank >= 0:
            pin = self.pinned[rank]
            if pin.facet == facet:
                return False
            self.pinned[rank] = replace(pin, facet=facet)
            return True
        self.last = Pin(int(address), str(name or "").strip() or str(address), facet)
        return False

    def set_facet(self, address: int, facet: str | None, *, last: bool = True) -> bool:
        """Une facette choisie dans une fiche qui montre ce système : sa pastille la retrouvera ; `last` : la dernière
        fiche consultée suit aussi. True quand une pastille a changé."""
        facet = facet_or_default(facet)
        rank = self.index(address)
        if rank >= 0:
            pin = self.pinned[rank]
            if pin.facet == facet:
                return False
            self.pinned[rank] = replace(pin, facet=facet)
            return True
        if last and self.last is not None and self.last.address == int(address) and self.last.facet != facet:
            self.last = replace(self.last, facet=facet)
            return True
        return False

    def name_known(self, address: int, name: str | None) -> bool:
        """Le nom d'un système que la barre ne connaissait que par son adresse (une fiche ouverte sans nom) ; True quand
        une pastille a changé. Un nom déjà connu reste."""
        name = str(name or "").strip()
        if not name or name == str(int(address)):
            return False
        rank = self.index(address)
        if rank >= 0:
            pin = self.pinned[rank]
            if pin.name != str(pin.address):
                return False
            self.pinned[rank] = replace(pin, name=name)
            return True
        if self.last is not None and self.last.address == int(address) and self.last.name == str(address):
            self.last = replace(self.last, name=name)
            return True
        return False
