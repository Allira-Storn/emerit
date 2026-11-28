# SPDX-License-Identifier: GPL-3.0-or-later
"""Seller-list-only fields must not invalidate received sheet hints."""

from dataclasses import replace

import pytest

from emerit import rare_nearby_registry as registry
from tests.test_rare_nearby_registry import offer, publish, result


def test_legacy_content_hash_is_preserved_exactly():
    # Received parent CFEAEC40, computed from its unchanged synthetic fixture.
    assert registry.useful_signature(result()) == "ee5ef3f36ea41ab435e0184460efa5424c9a1c1255bbe53e109a9f566fe6d3b5"


@pytest.mark.parametrize(
    "change",
    [
        {"approach_ls": 1234.0},
        {"confirmed_at": "2026-11-04T11:00:00Z"},
        {"rarity_origin": "both"},
        {"rarity_conflict": "conflict"},
        {"seller_identity_confirmed": False},
    ],
)
def test_seller_only_field_does_not_retire_an_open_sheet_hint(change):
    old = publish(registry.RegistryState(), result())
    hint = registry.reference_for(old.state, 1)
    changed = replace(result(), offers=(replace(offer(), **change),))
    new = publish(old.state, changed)
    assert new.status == "date_only"
    assert new.changed_centres == ()
    assert registry.reference_for(new.state, 1) is hint
    assert new.state.entries[0].latest_received is changed
