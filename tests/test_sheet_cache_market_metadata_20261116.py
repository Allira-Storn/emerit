"""Bounded, immutable metadata for checking a retained Markets receipt."""

from dataclasses import FrozenInstanceError

import pytest

from emerit import market_selection, markets
from emerit.app.sheet_cache import ProjectionKey, SheetCache


def _stored(ids=()):
    cache, key = SheetCache(), ProjectionKey(42, "synthetic")
    selection = market_selection.Snapshot({42: frozenset(ids)})
    facts = {
        "system_address": 42,
        "revision": selection.revision,
        "signature": selection.signature,
        "stamp": selection.stamp,
        "ids": list(ids),
    }
    value = {
        "address": 42,
        "market_selection": facts,
        "listings": [markets.Listing(1, f"synthetic-{i}", sell_price=i) for i in range(2000)],
    }
    revision = cache.source_revision(42, "markets:here")
    assert cache.put(key, "markets:here", value, admission=(1, 2, revision), received_at=100.0)
    return cache, key, value, revision


def test_market_metadata_is_detached_and_invalidates_with_source():
    cache, key, value, revision = _stored((11, 12))
    metadata = cache.market_here_metadata(key)
    assert metadata is not None and metadata.address == 42
    assert metadata.selection_ids == (11, 12) and metadata.source_revision == revision
    assert metadata.received_at == 100.0 and not metadata.dirty
    value["market_selection"]["ids"].append(13)
    assert metadata.selection_ids == (11, 12)
    with pytest.raises(FrozenInstanceError):
        metadata.address = 99
    cache.invalidate(42, sections=("markets:here",))
    stale = cache.market_here_metadata(key)
    assert stale is not None and stale.dirty
    assert stale.source_revision != cache.source_revision(42, "markets:here")
    assert cache.market_here_metadata(ProjectionKey(43, "synthetic")) is None


def test_market_metadata_refuses_oversized_or_incomplete_choice():
    cache, key, _value, _revision = _stored(tuple(range(1025)))
    assert cache.market_here_metadata(key) is None
    assert cache.put(key, "markets:here", {"address": 42}, admission=(1, 2, (1, 0, 1, 0, 0, 0)), received_at=100.0)
    assert cache.market_here_metadata(key) is None
