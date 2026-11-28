"""A personal basket never changes a public preview, digest, report or alert."""

import copy
import json

import pytest

from emerit import alerts, i18n, share
from emerit.msg import Msg
from tests.test_market_selection_privacy import RACE, _race, private_views  # noqa: F401
from tests.test_strategy import NOW


@pytest.mark.parametrize("language", ["fr", "en"])
def test_personal_basket_is_not_projected_to_public_messages(private_views, language):  # noqa: F811
    before = copy.deepcopy(private_views[0])
    after = copy.deepcopy(before)
    card_before, card_after = _race(before), _race(after)
    receipt = {
        "branch": "historical",
        "source_address": 1,
        "rows": [{"commodity": "PersonalSyntheticOre", "tons": 199, "option": {"station": "PersonalSyntheticBuyer"}}],
    }
    after["mining_basket_receipt"] = receipt
    card_after["mining_basket_receipt"] = receipt
    after["unvalued_mining_history"] = receipt
    card_after["unvalued_mining_history"] = receipt
    card_after.setdefault("private_actions", []).append(Msg("PersonalSyntheticBasket"))
    lang = i18n.lang(language)

    def public_outputs(view, card):
        alert = alerts.Alert(
            key=str(RACE),
            address=RACE,
            label="Public Race",
            headline=str(card["headline"]),
            level=2,
            cycle=view["cycle"]["cycle"],
            data={**card, "reason": "nouvelle"},
        )
        snapshot = alerts.Snapshot(view=view, pp_view=view, tick_rows=[], faction_rows=[], approaches=[])
        return [
            share.card_message(card, now=NOW, lang=lang),
            share.digest(view, "powerplay", NOW, lang=lang),
            share.powerplay_report(view, now=NOW, lang=lang),
            share.defense_alert([{**card, "reason": "nouvelle"}], view, NOW, lang=lang),
            alerts.alert_message("powerplay", [alert], snapshot, NOW, lang=lang),
        ]

    before_payloads, after_payloads = public_outputs(before, card_before), public_outputs(after, card_after)
    assert before_payloads == after_payloads
    rendered = json.dumps(after_payloads, ensure_ascii=False)
    assert all(
        marker not in rendered
        for marker in (
            "PersonalSyntheticOre",
            "PersonalSyntheticBuyer",
            "PersonalSyntheticBasket",
            "mining_basket_receipt",
            "unvalued_mining_history",
        )
    )
