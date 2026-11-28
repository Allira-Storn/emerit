"""Only the personal photo opts in to an explicit unknown model."""

from copy import deepcopy

import pytest

from emerit import i18n
from emerit.app import ship_role_view


@pytest.mark.parametrize("code", ("fr", "en"))
@pytest.mark.parametrize("mode", ("automatic", "custom", "follow_latest", "pinned", "unexpected"))
@pytest.mark.parametrize("legacy", (False, True))
def test_local_missing_model_keeps_mode_once_and_other_observed_fields(code, mode, legacy):
    language = i18n.lang(code)
    metadata = {
        "role": "laser_mining",
        "mode": mode,
        "legacy": legacy,
        "ship_key": ("opaque", "opaque", 99, "opaque"),
        "fields": {"capacity": {"value": 0}, "useful_capacity": {"value": 0}, "pad": {"value": "L"}},
        "reference": {"timestamp": "2026-10-18T00:00:01.125+02:00"},
    }
    option = {"role_context": metadata}
    original = deepcopy(option)
    # Existing consumers must keep their historical result byte for byte.
    previous = ship_role_view.option_role_text(option, lang=language)
    result = ship_role_view.option_role_text(option, lang=language, missing_model_as_unknown=True)
    mode_text = (
        language.tr(ship_role_view.MODE_LABELS[mode])
        if mode in ship_role_view.MODE_LABELS
        else language.tr("source inconnue")
    )
    assert result.count(mode_text) == 1
    assert previous.count(mode_text) == 2
    assert language.tr("modèle inconnu") in result
    assert "99" in result and "0 t" in result and "pad L" in result
    assert "22:00:01.125 UTC" in result
    assert ship_role_view.option_role_text(option, lang=language) == previous
    assert option == original


@pytest.mark.parametrize("code", ("fr", "en"))
@pytest.mark.parametrize("model", (None, "", "   "))
@pytest.mark.parametrize(
    "ship_key,number_visible", ((None, False), (("x", "y", 7, "z"), True), (("x", "y", True, "z"), False))
)
def test_missing_model_identity_and_unknown_capacity_are_truthful(code, model, ship_key, number_visible):
    language = i18n.lang(code)
    option = {
        "role_context": {
            "role": "laser_mining",
            "mode": "automatic",
            "ship_key": ship_key,
            "fields": {"model": {"value": model}},
        }
    }
    result = ship_role_view.option_role_text(option, lang=language, missing_model_as_unknown=True)
    assert language.tr("modèle inconnu") in result
    assert language.tr("soute inconnue") in result and language.tr("pad inconnu") in result
    assert ("7" in result) is number_visible
    assert "None" not in result


@pytest.mark.parametrize("code", ("fr", "en"))
def test_known_model_and_instance_follow_existing_path(code):
    language = i18n.lang(code)
    option = {
        "role_context": {
            "role": "laser_mining",
            "mode": "custom",
            "ship_key": ("a", "b", 17, "d"),
            "fields": {"model": {"value": "python"}, "useful_capacity": {"value": 48}, "pad": {"value": "M"}},
        }
    }
    default = ship_role_view.option_role_text(option, lang=language)
    local = ship_role_view.option_role_text(option, lang=language, missing_model_as_unknown=True)
    assert local == default
    assert "Python" in local and "17" in local and "48 t" in local and "pad M" in local
