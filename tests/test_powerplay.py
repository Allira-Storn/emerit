# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from datetime import UTC, datetime

from emerit.powerplay import canonical_power, cycle_id, cycle_start, iso_utc, parse_timestamp


def test_cycle_boundary_is_thursday_0700_utc() -> None:
    before = datetime(2026, 9, 10, 6, 59, 59, tzinfo=UTC)
    boundary = datetime(2026, 9, 10, 7, 0, 0, tzinfo=UTC)
    assert boundary.weekday() == 3  # jeudi
    assert cycle_id(boundary) == cycle_id(before) + 1
    assert cycle_id(datetime(2026, 9, 14, 19, 0, tzinfo=UTC)) == cycle_id(boundary)
    assert cycle_start(cycle_id(boundary)) == boundary
    assert cycle_start(cycle_id(before)) == datetime(2026, 9, 3, 7, 0, tzinfo=UTC)


def test_parse_timestamp_accepts_journal_and_gateway_forms() -> None:
    assert iso_utc(parse_timestamp("2026-09-14T19:34:39Z")) == "2026-09-14T19:34:39Z"
    assert iso_utc(parse_timestamp("2026-09-14T19:34:40.123456Z")) == "2026-09-14T19:34:40Z"
    assert iso_utc(parse_timestamp("2026-09-14T21:34:39+02:00")) == "2026-09-14T19:34:39Z"


def test_canonical_power_expands_the_only_abbreviated_power() -> None:
    assert canonical_power("A. Lavigny-Duval") == "Arissa Lavigny-Duval"
    assert canonical_power("Jerome Archer") == "Jerome Archer"
    assert canonical_power(None) is None
    assert canonical_power("") is None
