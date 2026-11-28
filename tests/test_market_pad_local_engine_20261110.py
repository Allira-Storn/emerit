"""A local Markets pad does not modify the global profile or reuse another pad's prices."""

from dataclasses import replace
from typing import Any

import pytest

from emerit.app import engine as engine_module
from tests.test_markets import HOME, engine  # noqa: F401


def test_local_pad_override_keeps_global_profile_and_separate_cached_offers(engine: Any) -> None:  # noqa: F811
    global_pad = engine.settings.required_pad
    assert global_pad == "M"
    medium = engine.markets_around(HOME, 50)
    assert medium.best_sell("platinum").market.name == "Mid Port"
    assert engine.markets_around(HOME, 50, cached=True, required_pad_override="L") is None
    large = engine.markets_around(HOME, 50, required_pad_override="L")
    assert large.best_sell("platinum").market.name == "Near Port"
    assert engine.markets_around(HOME, 50, cached=True, required_pad_override="L") is large
    assert engine.markets_around(HOME, 50, cached=True) is medium
    all_pads = engine.markets_around(HOME, 50, required_pad_override=None)
    assert all_pads.required_pad is None
    assert engine.markets_around(HOME, 50, cached=True, required_pad_override=None) is all_pads
    assert engine.settings.required_pad == global_pad
    assert engine.markets_here(HOME)["required_pad"] == global_pad


@pytest.mark.parametrize("invalid", ["XL", "", 3])
def test_invalid_local_pad_is_rejected(engine: Any, invalid: Any) -> None:  # noqa: F811
    with pytest.raises(ValueError, match="Invalid market pad"):
        engine.markets_around(HOME, 50, required_pad_override=invalid)


def test_global_pad_change_during_calculation_keeps_cache_under_the_captured_pad(
    engine: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = engine_module.markets_engine.around

    def change_pad(*args: Any, **kwargs: Any) -> Any:
        engine.settings = replace(engine.settings, required_pad="L")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine_module.markets_engine, "around", change_pad)
    assert engine.settings.required_pad == "M"
    calculated = engine.markets_around(HOME, 50)
    assert calculated.required_pad == "M"
    assert engine.markets_around(HOME, 50, cached=True, required_pad_override="M") is calculated
    assert engine.markets_around(HOME, 50, cached=True) is None
