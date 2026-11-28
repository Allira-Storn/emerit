# SPDX-License-Identifier: GPL-3.0-or-later
"""The local center owner keeps uniqueness and snapshot boundaries."""

import sqlite3

import pytest

from emerit import rare_nearby


@pytest.fixture
def source():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE systems(system_address INTEGER, name TEXT, x REAL, y REAL, z REAL)")
    yield connection
    connection.close()


def test_center_resolution_keeps_callers_snapshot_and_native_values(source):
    source.execute("SAVEPOINT caller")
    source.execute("INSERT INTO systems VALUES(42, 'Ngurii', 1.0, -2.0, 3.0)")
    checks = []
    row, coordinates = rare_nearby._resolve_center(source, " NGURII ", checkpoint=lambda: checks.append(True))
    assert (row["system_address"], row["name"], coordinates) == (42, "Ngurii", (1.0, -2.0, 3.0))
    assert len(checks) == 2
    source.execute("ROLLBACK TO caller")
    source.execute("RELEASE caller")
    assert source.execute("SELECT count(*) FROM systems").fetchone()[0] == 0


def test_unknown_ambiguous_and_unlocated_are_distinct(source):
    with pytest.raises(rare_nearby.SearchFailure, match="^center_unknown$"):
        rare_nearby._resolve_center(source, "Ngurii", checkpoint=lambda: None)
    source.executemany("INSERT INTO systems VALUES(?, ?, ?, ?, ?)", [(1, "Ngurii", 0, 0, 0), (2, "NGURII", 1, 0, 0)])
    with pytest.raises(rare_nearby.SearchFailure, match="^center_ambiguous$"):
        rare_nearby._resolve_center(source, "ngurii", checkpoint=lambda: None)
    source.execute("DELETE FROM systems WHERE system_address=2")
    source.execute("UPDATE systems SET z=NULL")
    with pytest.raises(rare_nearby.SearchFailure, match="^center_coordinates_unknown$"):
        rare_nearby._resolve_center(source, "Ngurii", checkpoint=lambda: None)


@pytest.mark.parametrize("stop_at", [1, 2])
def test_cancellation_at_either_boundary_propagates(source, stop_at):
    source.execute("INSERT INTO systems VALUES(42, 'Ngurii', 1, 2, 3)")
    count = 0

    def checkpoint():
        nonlocal count
        count += 1
        if count == stop_at:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="^cancelled$"):
        rare_nearby._resolve_center(source, "Ngurii", checkpoint=checkpoint)
    assert count == stop_at
    assert source.execute("SELECT count(*) FROM systems").fetchone()[0] == 1
