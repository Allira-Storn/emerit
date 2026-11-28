# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Read the Powerplay observations in a set of local archives in system and game-time order."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import fields
from itertools import chain, groupby
from operator import itemgetter

from emerit.records import ArchiveSampleNeighbors, PPObservation

_FIELDS = tuple(field.name for field in fields(PPObservation) if field.init)


class ArchiveSamples:
    """A private temporary SQLite file bounds memory and closes with this replay."""

    def __init__(self) -> None:
        self._db = sqlite3.connect("", isolation_level=None)
        self._db.execute("BEGIN IMMEDIATE")
        self._db.execute("CREATE TABLE readings (system_address INTEGER, observed_at TEXT, packet TEXT)")

    def close(self) -> None:
        self._db.close()

    def add(self, observation: PPObservation) -> None:
        self._db.execute(
            "INSERT INTO readings VALUES (?,?,?)",
            (
                observation.system_address,
                observation.observed_at,
                json.dumps({key: getattr(observation, key) for key in _FIELDS}, separators=(",", ":")),
            ),
        )

    @staticmethod
    def _groups(rows):
        for stamp, readings in groupby(rows, key=itemgetter(1)):
            identities = {}
            for _, _, packet in readings:
                observation = PPObservation(**json.loads(packet))
                identities.setdefault((observation.identity(), observation.cycle_id), observation)
            yield stamp, identities

    def ordered(self) -> Iterator[tuple[PPObservation, ArchiveSampleNeighbors]]:
        rows = self._db.execute("SELECT * FROM readings ORDER BY system_address, observed_at, rowid")
        for _, system in groupby(rows, key=itemgetter(0)):
            groups = self._groups(system)
            before = None
            current = next(groups)
            for after in chain(groups, (None,)):
                stamp, identities = current
                for identity, observation in identities.items():
                    yield (
                        observation,
                        ArchiveSampleNeighbors(
                            (before[0], len(before[1]) == 1 and identity in before[1]) if before else None,
                            (after[0], len(after[1]) == 1 and identity in after[1]) if after else None,
                            len(identities) > 1,
                        ),
                    )
                before, current = (stamp, identities), after
