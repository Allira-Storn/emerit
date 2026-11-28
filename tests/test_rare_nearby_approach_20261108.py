# SPDX-License-Identifier: GPL-3.0-or-later
"""Received station approach remains a distance, not an invented duration."""

import math

import pytest

from emerit import rare_nearby
from tests.test_rare_nearby import _search, _site


@pytest.mark.parametrize("value,expected", [(None, None), (0, 0.0), (1012.5, 1012.5), (-1, None)])
def test_observed_station_distance_is_preserved_without_inventing_time(conn, value, expected):
    _site(conn)
    conn.execute("UPDATE stations SET dist_from_star_ls=? WHERE market_id=11", (value,))
    result = _search(conn)
    assert len(result.offers) == 1
    offer = result.offers[0]
    assert offer.approach_ls == expected
    assert not hasattr(offer, "approach_seconds")


@pytest.mark.parametrize("value", [True, False, "10", math.inf, -math.inf, math.nan, 10**1000])
def test_ambiguous_or_nonfinite_approach_is_unknown(value):
    assert rare_nearby._approach_ls(value) is None
