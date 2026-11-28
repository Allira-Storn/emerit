"""Received actions remain separate from advice, cargo assumptions and merits."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import i18n, sheet, terms
from emerit import observed_activity as oa
from emerit.app import present

NOW = datetime(2026, 10, 12, 12, tzinfo=UTC)
ADDRESS = 880001


def receipt(event="MarketSell", *, quantity=None, credits=None):
    source = oa.Source("live", 1)
    context = oa.Context(
        visit=1,
        address=ADDRESS,
        ship="python",
        ship_id=7,
        configuration=source,
        configuration_at=NOW - timedelta(minutes=10),
        active=True,
        capacity=8,
    )
    action = oa.Action(
        event,
        NOW - timedelta(minutes=5),
        source,
        context,
        "sales",
        commodity="platinum",
        quantity=quantity,
        credits=credits,
    )
    return oa.Snapshot(context=context, actions=(action,))


@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("simultaneous", [False, True])
@pytest.mark.parametrize(
    "elapsed,fr,en",
    [
        (timedelta(seconds=59), "à l'instant", "just now"),
        (timedelta(minutes=1), "il y a 1 min", "1 min ago"),
        (timedelta(minutes=89, seconds=59), "il y a 90 min", "90 min ago"),
        (timedelta(minutes=90), "il y a 2 h", "2 h ago"),
        (timedelta(hours=47, minutes=59), "il y a 48 h", "48 h ago"),
        (timedelta(hours=48), "il y a 2 j", "2 d ago"),
        (timedelta(days=3), "il y a 3 j", "3 d ago"),
    ],
)
def test_observed_action_age_follows_ui_at_existing_boundaries(language, client, simultaneous, elapsed, fr, en):
    previous_ui, previous_client = i18n.current(), terms.current()
    try:
        i18n.install(language)
        terms.install(client)
        initial = receipt(quantity=1, credits=57000)
        action = replace(initial.actions[0], at=NOW - elapsed)
        received = replace(initial, actions=(action,))
        if simultaneous:
            received = oa.receive_action(received, replace(action, source=oa.Source("live", 2), event="MarketBuy"))
        received = oa.receive_cargo(received, 4, {"platinum": 1}, NOW)
        original = deepcopy(received)
        result = present.observed_banner(received, ADDRESS, NOW)
        assert result["phrase"].endswith(fr if language == "fr" else en)
        day = f"{action.at:%d/%m}" if language == "fr" else f"{action.at.day} Oct"
        assert f"{day} {action.at:%H:%M:%S} UTC" in result["phrase"]
        assert ("12/10 12:00 UTC" if language == "fr" else "12 Oct 12:00 UTC") in result["hold"]["text"]
        assert received == original and received.actions[0].at == action.at
        if not simultaneous:
            assert ("inconnu" if language == "fr" else "unknown") in result["limit"].lower()
            assert "57" in result["phrase"] and "Cr" in result["phrase"]
        else:
            assert ("déterminer" if language == "fr" else "cannot be determined") in result["limit"].lower()
            assert len(received.actions) == 2
    finally:
        i18n.install(previous_ui)
        terms.install(previous_client)


def test_relative_age_formatter_keeps_source_default_and_unknown_dates():
    stamp = (NOW - timedelta(minutes=5)).isoformat()
    assert present.fmt_ago(NOW, stamp) == "il y a 5 min"
    for language in (i18n.lang("fr"), i18n.lang("en")):
        assert present.fmt_ago(NOW, None, lang=language) == "?"
        assert present.fmt_ago(NOW, "not-a-timestamp", lang=language) == "?"


@pytest.mark.parametrize("language", ["fr", "en"])
def test_no_action_and_partial_historical_action_keep_their_limits(language):
    previous_ui = i18n.current()
    try:
        i18n.install(language)
        received = receipt(quantity=1)
        empty = present.observed_banner(replace(received, actions=()), ADDRESS, NOW)
        assert "11:55:00 UTC" not in empty["phrase"]
        old = replace(received, context=replace(received.context, visit=2), complete=False)
        result = present.observed_banner(old, ADDRESS, NOW)
        assert result["tone"] == "muted" and "11:55:00 UTC" in result["phrase"]
        assert ("il y a 5 min" if language == "fr" else "5 min ago") in result["phrase"]
        assert ("Historique" if language == "fr" else "Past action") in result["limit"]
        assert ("informations partielles" if language == "fr" else "partial information") in result["limit"]
    finally:
        i18n.install(previous_ui)


def test_punctual_sale_is_dated_and_never_claims_a_merit_rate():
    i18n.install("fr")
    received = receipt(quantity=1, credits=57000)
    result = present.observed_banner(received, ADDRESS, NOW)
    assert result["word"] == "Vente"
    assert "12/10 11:55:00 UTC" in result["phrase"]
    assert "57" in result["phrase"] and "Cr" in result["phrase"]
    assert "Action ponctuelle" in result["limit"] and "gain en mérites inconnu" in result["limit"]
    assert "/h" not in str(result) and result["hold"] is None


def test_distant_sheet_does_not_receive_current_action_or_cargo():
    received = receipt(quantity=1)
    received = oa.receive_cargo(received, 4, {"platinum": 1}, NOW)
    result = present.observed_banner(received, ADDRESS + 1, NOW)
    assert result["word"] == "Aucune action identifiée" and result["hold"] is None
    assert "Cargaison" not in str(result) and "12/10 11:55:00" not in str(result)


def test_old_visit_remains_dated_without_announcing_current_work():
    received = receipt()
    received = replace(received, context=replace(received.context, visit=2))
    result = present.observed_banner(received, ADDRESS, NOW)
    assert result["word"] == "Vente" and result["tone"] == "muted"
    assert "Historique" in result["limit"] and "11:55:00 UTC" in result["phrase"]
    assert "source : journaux" in result["limit"]


def test_known_empty_hold_and_nominal_zero_capacity_remain_known():
    received = receipt()
    received = replace(received, context=replace(received.context, capacity=0))
    received = oa.receive_cargo(received, 0, {}, NOW)
    result = present.observed_banner(received, ADDRESS, NOW)
    assert result["hold"]["used"] == 0 and result["hold"]["capacity"] == 0
    assert not result["hold"]["full"]
    assert "Cargaison : 0 t" in result["hold"]["text"]
    assert "contenu non détaillé" not in result["hold"]["text"]


def test_unknown_composition_does_not_name_residue_as_limpets():
    received = oa.receive_cargo(receipt(), 4, None, NOW)
    result = present.observed_banner(received, ADDRESS, NOW)
    assert "contenu non détaillé" in result["hold"]["text"]
    assert "drone" not in str(result).lower() and result["hold"]["used"] == 4


def test_incompatible_cargo_does_not_supply_a_space_gauge():
    result = present.observed_banner(oa.receive_cargo(receipt(), 10, {}, NOW), ADDRESS, NOW)
    assert "relevés incompatibles" in result["hold"]["text"]
    assert result["hold"]["capacity"] is None and not result["hold"]["full"]


def test_equal_date_uncertainty_and_partial_coverage_are_visible():
    received = receipt()
    second = replace(received.actions[0], source=oa.Source("live", 2), event="MarketBuy")
    received = replace(oa.receive_action(received, second), complete=False)
    result = present.observed_banner(received, ADDRESS, NOW)
    assert result["word"] == "Ordre des actions inconnu"
    assert "déterminer leur ordre" in result["limit"] and "informations partielles" in result["limit"]
    assert "11:55:00 UTC" in result["phrase"]


def test_operation_action_is_unlocated_and_never_assigned_to_a_distant_sheet():
    received = receipt("FactionKillBond", credits=1000)
    operation = replace(received.context, address=None, mode="Operation", active=None)
    received = replace(received, context=operation, actions=(replace(received.actions[0], context=operation),))
    current = present.observed_banner(received, ADDRESS, NOW, allow_unlocated=True)
    distant = present.observed_banner(received, ADDRESS, NOW)
    assert current["word"] == "Récompense de combat" and current["hold"] is None
    assert "lien avec la situation actuelle inconnu" in current["limit"]
    assert "aucun système indiqué" in current["limit"]
    assert distant["word"] == "Aucune action identifiée"


def test_gui_observed_mode_returns_verdict_and_followed_to_synthesis_only():
    document = sheet.Document(
        "Invented",
        "Synthetic",
        facts=[
            sheet.Fact("verdict", "Verdict", "Synthetic advice"),
            sheet.Fact("followed", "Suivi", "Synthetic selection"),
            sheet.Fact("other", "Autre", "Synthetic fact"),
        ],
        sections=[],
    )
    default = present.here_documents(None, document, None)
    explicit_default = present.here_documents(None, document, None, observed=False)
    observed = present.here_documents(None, document, None, observed=True)
    assert default == explicit_default
    assert [fact.key for fact in default["synthesis"].facts] == ["other"]
    assert [fact.key for fact in observed["synthesis"].facts] == ["verdict", "followed", "other"]
    default_facets = present.here_facets(default)
    observed_facets = present.here_facets(observed)
    assert all(fact.key not in ("verdict", "followed") for doc in default_facets.values() for fact in doc.facts)
    assert [fact.key for fact in observed_facets["todo"].facts] == ["verdict", "followed"]
    for key in ("verdict", "followed"):
        assert sum(fact.key == key for doc in observed_facets.values() for fact in doc.facts) == 1
    assert len(document.facts) == 3


def test_donation_has_its_punctual_label_without_a_combat_or_weekly_reward_claim():
    received = receipt("MissionCompleted", credits=1000)
    received = replace(received, actions=(replace(received.actions[0], admission="donations", commodity=None),))
    result = present.observed_banner(received, ADDRESS, NOW)
    assert result["word"] == "Don de crédits"
    assert "mérites inconnu" in result["limit"] and "4800" not in str(result)
