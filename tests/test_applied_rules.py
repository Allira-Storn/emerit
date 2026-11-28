"""The system sheet explains the target condition using the local payment context."""

from dataclasses import replace

from emerit import applied_rules, loops, rank_prose
from emerit.app import views
from emerit.storage import repo
from tests.test_power_loops import NOW, RULES, TARGET, _prepare


def test_exception_names_the_decisive_field_and_ordinary_targets_take_precedence():
    key = "bounty_hunting"
    target = loops.Target(loops.Place(7, "Synthetic"), "undermining", "Archon Delaine")
    eligible = applied_rules.for_target(RULES, key, target)
    assert eligible == applied_rules.ActivityTargetRule(
        "powerplay.activities.bounty_hunting.undermining_against",
        key,
        7,
        "Synthetic",
        "undermining",
        "Archon Delaine",
        True,
    )
    denied = applied_rules.for_target(RULES, key, replace(target, power="Li Yong-Rui"))
    assert denied == replace(eligible, eligible=False, target_power="Li Yong-Rui")
    assert applied_rules.for_target(RULES, key, replace(target, power=None)) is None
    assert applied_rules.for_target(RULES, key, replace(target, effect=None)) is None
    assert applied_rules.for_target(RULES, "powerplay_cz", target) is None
    custom = replace(RULES, activities={key: replace(RULES.activities[key], targets=("undermining",))})
    assert applied_rules.for_target(custom, key, target) == replace(
        eligible, rule_id=f"powerplay.activities.{key}.targets"
    )


def test_each_component_uses_its_own_destination_and_requires_a_known_effect():
    transport = loops.Target(loops.Place(1, "Delivery"), "undermining", "Li Yong-Rui")
    flood = loops.Target(loops.Place(2, "Market"), "acquisition")
    scores = [
        {"key": loops.TRANSPORT},
        {"key": loops.FLOOD},
        {"key": loops.COMBINED, "parts": [loops.TRANSPORT, loops.FLOOD]},
    ]
    decisions = applied_rules.for_scores(RULES, scores, transport, transport_target=transport, flood_target=flood)
    delivery, market = decisions[loops.COMBINED]
    assert (delivery.address, delivery.effect, delivery.target_power, delivery.eligible) == (
        1,
        "undermining",
        "Li Yong-Rui",
        True,
    )
    assert (market.address, market.effect, market.target_power, market.eligible) == (2, "acquisition", None, True)
    assert decisions[loops.TRANSPORT] == (delivery,) and decisions[loops.FLOOD] == (market,)
    decisions = applied_rules.for_scores(
        RULES, scores, transport, transport_target=transport, flood_target=replace(flood, effect=None)
    )
    assert list(decisions) == [loops.TRANSPORT]


def test_fresh_guide_explains_the_combined_payment_target(settings):
    conn = _prepare(settings)
    try:
        guide = views.guide_view(conn, settings, RULES, TARGET, "Example Reach", now=NOW)
        candidate = guide["candidate"]
        rows = {row["key"]: row for row in candidate["activity_scores"]}
        decisions = guide["activity_target_rules"]
        assert decisions.keys() == rows.keys()
        assert "activity_target_rules" not in candidate and "activity_target_rules" not in candidate["evidence"]
        assert decisions[loops.COMBINED] == (*decisions[loops.TRANSPORT], *decisions[loops.FLOOD])
        assert [ref.activity for ref in decisions[loops.COMBINED]] == [loops.TRANSPORT, loops.FLOOD]
        for ref in decisions[loops.COMBINED]:
            assert ref.rule_id == f"powerplay.activities.{ref.activity}.targets"
            assert (ref.address, ref.system_name, ref.effect, ref.target_power, ref.eligible) == (
                TARGET,
                "Example Reach",
                "undermining",
                "Li Yong-Rui",
                True,
            )
        assert rows[loops.COMBINED]["merits_per_hour"] > 0
        assert views.guide_view(conn, settings, RULES, 999999, "Unsurveyed", now=NOW)["activity_target_rules"] == {}
    finally:
        conn.close()


def test_guide_uses_the_systems_current_target_and_the_received_catalogue(conn, settings):
    repo.upsert_system(conn, 7, "Synthetic", None, None, None, NOW.isoformat(), population=10000)
    conn.execute(
        "UPDATE systems SET powerplay_state='Exploited', controlling_power='Archon Delaine' WHERE system_address=7"
    )
    key = "bounty_hunting"
    context = rank_prose.canonical("en")
    result = views.guide_view(conn, settings, RULES, 7, None, NOW, prose=context)
    (decision,) = result["activity_target_rules"][key]
    assert decision.rule_id == f"powerplay.activities.{key}.undermining_against" and decision.eligible
    assert decision.address == 7 and decision.system_name == "Synthetic"

    conn.execute("UPDATE systems SET controlling_power='Li Yong-Rui' WHERE system_address=7")
    result = views.guide_view(conn, settings, RULES, 7, None, NOW, prose=context)
    assert key not in result["activity_target_rules"]
    mining = "sell_mined_resources"
    custom = replace(RULES, activities={mining: replace(RULES.activities[mining], targets=("reinforcement",))})
    result = views.guide_view(conn, settings, custom, 7, None, NOW, prose=context)
    (decision,) = result["activity_target_rules"][mining]
    assert decision.rule_id == f"powerplay.activities.{mining}.targets" and not decision.eligible
