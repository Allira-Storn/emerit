# SPDX-License-Identifier: GPL-3.0-or-later
"""Catalogue discovery is strictly opt-in through the engine."""

import pytest

from emerit import rare_catalogue_sellers, rare_nearby
from tests.test_rare_nearby_engine import _seed
from tests.test_ship_roles_engine import owner as owner


def test_engine_default_does_not_dispatch_catalogue_and_explicit_true_does(owner, monkeypatch):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    calls = []
    original = rare_catalogue_sellers.collect

    def observed(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(rare_catalogue_sellers, "collect", observed)
    request = rare_nearby.Request("Center", 50)
    old = engine.search_rare_nearby(request)
    assert calls == [] and old.seller_offers is None
    result = engine.search_rare_nearby(request, include_catalogue=True)
    assert calls == [True] and result.seller_offers == ()
    with pytest.raises(ValueError, match="Invalid catalogue option"):
        engine.search_rare_nearby(request, include_catalogue=1)
