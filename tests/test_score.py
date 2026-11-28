# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
import dataclasses
import sqlite3

from emerit import score, terms
from emerit.config import Settings
from emerit.rules import ScoreRules, load_rules
from emerit.storage import repo
from emerit.trials import TrialSummary

RULES = load_rules()


def test_preview_keeps_its_rate_private_and_reads_committed_changes_after_release(conn, settings, monkeypatch):
    from contextlib import closing

    from emerit.app.guide_readers import GuideReaders
    from emerit.storage import db

    repo.set_meta(conn, "test_rate", "11")
    readers = GuideReaders()
    path = settings.db_path

    def ordinary():
        return db.connect_readonly(path)

    calls = []

    def measured(reader, rules, power, context, include_market_facts):
        value = int(repo.get_meta(reader, "test_rate"))
        calls.append((value, terms.current()))
        return score.Calibration(tons_per_hour={"laser": value})

    monkeypatch.setattr(score, "_calibrate", measured)
    with closing(readers), terms.using("fr"):
        with readers.open(path, ordinary, preview=True) as first, repo.fleet_read_snapshot(first):
            preview = score.calibrate(first, RULES)
            # The displayed projection is mutable. A consumer must not change the next worker's rate.
            preview.tons_per_hour["laser"] = 90
        with readers.open(path, ordinary, preview=True) as second, repo.fleet_read_snapshot(second):
            assert score.calibrate(second, RULES).tons_per_hour["laser"] == 11
            # A commit while this worker is still reading cannot be hidden by its pinned transaction.
            repo.set_meta(conn, "test_rate", "29")
            assert score.calibrate(second, RULES).tons_per_hour["laser"] == 11
        with readers.open(path, ordinary, preview=True) as third, repo.fleet_read_snapshot(third):
            assert score.calibrate(third, RULES).tons_per_hour["laser"] == 29
        with terms.using("en"), readers.open(path, ordinary, preview=False) as last, repo.fleet_read_snapshot(last):
            assert score.calibrate(last, RULES).tons_per_hour["laser"] == 29
    assert calls == [(11, "fr"), (29, "fr"), (29, "en")]


def test_finishing_a_preview_after_shutdown_releases_its_database(settings, conn):
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    from emerit.app.guide_readers import GuideReaders
    from emerit.storage import db

    readers = GuideReaders()

    def ordinary():
        return db.connect_readonly(settings.db_path)

    with readers.open(settings.db_path, ordinary, preview=True) as preview:
        with repo.fleet_read_snapshot(preview):
            score.calibrate(preview, RULES)

        def read_detail_and_close():
            with readers.open(settings.db_path, ordinary, preview=False) as detail:
                assert detail.execute("PRAGMA main.user_version").fetchone()[0] > 0
            readers.close()

        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(read_detail_and_close).result(timeout=5)
    with pytest.raises(sqlite3.ProgrammingError):
        preview.execute("SELECT 1")


def test_sale_formula_rounding_and_lot_effect() -> None:
    sqrt_rules = ScoreRules(merits_formula="sqrt", merits_coefficient=0.375219, merits_rounding=4)
    assert score.merits_of_sale(sqrt_rules, 0.375219, 1_000_000) == 376.0  # 375.2 arrondi au multiple de 4
    assert round(score.merits_of_sale(ScoreRules(merits_rounding=0), 0.375219, 1_000_000), 3) == 375.219
    linear = ScoreRules(merits_formula="linear", merits_coefficient=1.0, merits_rounding=0)
    assert score.merits_of_sale(linear, 1.0, 250_000) == 250.0
    # vendre par petits lots donne plus de mérites par tonne avec la formule en racine carrée
    per_ton_1 = score.merits_per_ton(sqrt_rules, 0.375219, 250_000, 1)
    per_ton_4 = score.merits_per_ton(sqrt_rules, 0.375219, 250_000, 4)
    assert per_ton_1 == 188.0 and per_ton_4 == 94.0 and per_ton_1 > per_ton_4
    assert score.merits_per_ton(linear, 1.0, 250_000, 8) == 250.0


def _session(conn: sqlite3.Connection, session_id: int, duration: int, tons: int) -> None:
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, started_at, ended_at,"
        " end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour, tools)"
        " VALUES (?, 1, 1, 'X', '2026-09-01T10:00:00Z', '2026-09-01T11:00:00Z', 'saut', ?, ?, '{}', 0, '{}', ?, 'laser_medium')",
        (session_id, duration, tons, round(tons / (duration / 3600), 1)),
    )


def _sale(
    conn: sqlite3.Connection,
    sale_id: int,
    tons: int,
    total: int,
    merits: int | None,
    mined: int = 1,
    address: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, sold_at, station_type, commodity, tons, sell_price, total_sale,"
        " mined, merits, system_address) VALUES (?, ?, '2026-09-01T12:00:00Z', 'Coriolis', 'platinum', ?, ?, ?, ?, ?, ?)",
        (sale_id, sale_id, tons, total // tons, total, mined, merits, address),
    )


def test_calibration_from_your_sessions_and_sales(conn: sqlite3.Connection, settings: Settings) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 1, 'X', '2026-09-01T09:00:00Z', '2026-09-01T12:00:00Z', 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)"
    )
    empty = score.calibrate(conn, RULES)
    assert empty.tons_per_hour == {} and empty.merits_coefficient is None and empty.lot_tons is None
    _session(conn, 1, 1800, 20)  # 40 t/h
    _session(conn, 2, 3600, 60)  # 60 t/h
    _session(conn, 3, 300, 50)  # trop courte : ignorée
    _session(conn, 4, 2400, 30)  # 45 t/h
    for sale_id, (tons, total) in enumerate(((2, 120_000), (2, 200_000), (4, 400_000), (1, 60_000)), start=1):
        merits = int(0.5076 * total / 1000)  # ventes conformes à une loi linéaire
        _sale(conn, sale_id, tons, total, merits, address=1)
    _sale(conn, 9, 10, 1_000_000, None)  # vente de minerai sans mérites : compte pour le lot, pas pour le coefficient
    _sale(conn, 10, 3, 30_000, 12, mined=0)  # négoce : ignoré
    # sans relevé Standard/Standard, la loi reste celle du fichier de règles : tes ventes ne donnent que le rendement
    # de leur système, rapporté à elle (0,5076 ÷ 0,6768)
    blind = score.calibrate(conn, RULES)
    assert blind.merits_coefficient is None and blind.merits_samples == 0
    assert (
        blind.system_samples == {1: 4} and abs(blind.system_ratios[1] - 0.5076 / RULES.score.merits_coefficient) < 0.01
    )
    assert score.coefficient_base(blind, RULES) == "standard:standard"
    # le système relevé en SSP et BFP Standard : la loi se recale sur ses ventes
    repo.set_system_penalties(conn, 1, "X", "standard", "standard", 1, "2026-09-01T13:00:00Z")
    calibration = score.calibrate(conn, RULES)
    assert calibration.tons_per_hour == {"asteroid": 45.0} and calibration.session_samples == {"asteroid": 3}
    assert calibration.merits_samples == 4 and abs(calibration.merits_coefficient - 0.5076) < 0.01
    assert "4 vente(s) en pénalités Standard/Standard" in calibration.coefficient_note
    assert abs(calibration.system_ratios[1] - 1.0) < 0.01
    assert calibration.lot_tons == 2.0 and calibration.lot_samples == 5


def test_confidence_levels() -> None:
    # A : débit et rendement du système mesurés ici. Le score suit le prix d'aujourd'hui par la même chaîne que
    # partout ; ce que tes boucles ont payé ici (prix d'alors, panier, pertes) reste une mesure, pour mémoire
    # (18/09/2026 : FM-M, mesuré 34 877 mérites/h, passait derrière des systèmes estimés qui paient moins par tonne)
    yours = score.Calibration(merits_coefficient=0.375219, merits_samples=5, lot_tons=1.0, lot_samples=5)
    measured_here = TrialSummary(sessions=2, tons=100, mining_seconds=3600, paired_sales=3, merits=600, merits_tons=100)
    measured_here.loops = 2
    measured_here.loop_seconds = 3600
    measured_here.loop_merits = 500
    rate_here = score.Context(activity="undermining", system_ratio=1.0, system_samples=3)
    a = score.score_candidate(250_000, "laser", measured_here, yours, RULES, rate_here)
    assert a.confidence == "A" and a.tons_per_hour.source == "site" and a.tons_per_hour.value == 100.0
    assert a.merits_per_ton.value == 93.0 and a.merits_per_hour == 9300.0  # pas les 500 mérites/h mesurés
    assert a.measured is not None and a.measured["merits_per_hour"] == 500.0 and a.measured["merits_per_ton"] == 6.0
    assert "mesuré ici : 500 mérites/h sur tes 2 boucle(s)" in (score.describe(a.as_dict()) or "")
    # B : débit mesuré ici, mérites par tonne recalés sur tes ventes ailleurs
    here = TrialSummary(sessions=1, tons=50, mining_seconds=3600)
    standard = score.Context(activity="undermining", ssp="standard", bfp="standard")
    assert score.score_candidate(250_000, "laser", measured_here, yours, RULES, standard).confidence == "B"
    b = score.score_candidate(250_000, "laser", here, yours, RULES, standard)
    assert b.confidence == "B" and b.tons_per_hour.value == 50.0 and b.merits_per_ton.value == 93.0
    assert b.merits_per_hour == 4650.0 and b.lot_tons == 1.0 and b.penalty.value == 1.0
    # pénalités non relevées : une pénalité inconnue n'est pas « aucune pénalité », le score compte le niveau supposé
    # du fichier de règles (Standard / Very High, ×0,5), le dit, et la confiance retombe à C
    unknown = score.score_candidate(250_000, "laser", here, yours, RULES)
    assert unknown.confidence == "C" and unknown.merits_per_hour == 2325.0 and unknown.penalty.value == 0.5
    assert any("non relevées" in note and "niveau supposé" in note for note in unknown.notes)
    # un fichier de règles sans niveau supposé : le score reste calculé sans pénalité, et le dit
    bare = dataclasses.replace(RULES, score=dataclasses.replace(RULES.score, penalties_unknown=None))
    uncounted = score.score_candidate(250_000, "laser", here, yours, bare)
    assert uncounted.confidence == "C" and uncounted.merits_per_hour == 4650.0 and uncounted.penalty.value is None
    assert any("non relevées" in note and "non comptées" in note for note in uncounted.notes)
    # bonus de ta puissance et pénalités apprises sur tes ventes (3 ventes en SSP High / BFP Standard)
    learned = score.Calibration(
        merits_coefficient=0.375219,
        merits_samples=5,
        lot_tons=1.0,
        lot_samples=5,
        penalties={"high:standard": 0.8},
        penalty_samples={"high:standard": 3},
    )
    context = score.Context(activity="undermining", bonus=0.15, ssp="high", bfp="standard")
    learned_score = score.score_candidate(250_000, "laser", here, learned, RULES, context)
    assert learned_score.confidence == "B" and learned_score.penalty.source == "toi"
    assert learned_score.merits_per_ton.value == round(93.0 * 1.15 * 0.8, 2)
    # même contexte sans apprentissage : multiplicateur du fichier de règles (SSP High = 2/3), confiance C
    indicative = score.score_candidate(250_000, "laser", here, yours, RULES, context)
    assert indicative.penalty.value == 0.667 and indicative.confidence == "C"
    assert f"SSP {terms.term('penalty_level', 'high')} / BFP {terms.term('penalty_level', 'standard')}" in (
        score.describe(indicative.as_dict()) or ""
    )
    # C : débit de tes sessions ailleurs, loi du fichier de règles (puissance non vulnérable), lot des règles
    elsewhere = score.Calibration(tons_per_hour={"asteroid": 40.0}, session_samples={"asteroid": 3})
    c = score.score_candidate(250_000, "laser", TrialSummary(), elsewhere, RULES)
    for method in ("abrasion", "subsurface"):
        separate = score.score_candidate(250_000, method, here, elsewhere, RULES)
        assert separate.tons_per_hour.value is None and separate.merits_per_hour is None
    # le cœur a sa famille (D200) : tes sessions au laser ne le mesurent pas, et le fichier de règles n'en donne aucun
    core = score.score_candidate(250_000, "core", TrialSummary(), elsewhere, RULES)
    assert (
        core.merits_per_hour is None
        and core.tons_per_hour.detail == "aucune session au cœur mesurée, pas de débit par défaut"
    )
    assert score.unmeasured_methods(elsewhere, RULES) == frozenset({"core", "abrasion", "subsurface", "planetary"})
    assert c.confidence == "C" and c.merits_per_ton.source == "règles" and c.lot_tons == 2.0
    assert c.merits_per_ton.value == 84.5 and c.merits_per_hour == 3380.0
    # aucun : famille planétaire sans session ni débit par défaut
    none = score.score_candidate(250_000, "planetary", TrialSummary(), elsewhere, RULES)
    assert none.confidence is None and none.merits_per_hour is None and "planétaire" in none.tons_per_hour.detail
    assert score.score_candidate(None, "laser", TrialSummary(), elsewhere, RULES).merits_per_ton.value is None
    text = score.describe(c.as_dict())
    assert text and text.startswith("≈ 3 380 mérites/h, confiance C") and "fichier de règles" in text
    assert score.describe(None) is None and score.fmt_merits(12345.6) == "12 346"


def test_short_session_here_does_not_set_the_rate() -> None:
    elsewhere = score.Calibration(tons_per_hour={"asteroid": 24.5}, session_samples={"asteroid": 3})
    context = score.Context(ssp="standard", bfp="standard")
    burst = TrialSummary(sessions=1, tons=54, mining_seconds=400)  # 54 t en 6 min : 486 t/h extrapolés
    result = score.score_candidate(200_000, "laser", burst, elsewhere, RULES, context)
    assert result.tons_per_hour.value == 24.5 and result.tons_per_hour.source == "toi"
    assert any("trop courte" in note and "6 min" in note for note in result.notes)
    steady = TrialSummary(sessions=1, tons=54, mining_seconds=1800)
    result = score.score_candidate(200_000, "laser", steady, elsewhere, RULES, context)
    assert result.tons_per_hour.value == 108.0 and result.tons_per_hour.source == "site"
    assert not any("trop courte" in note for note in result.notes)


def _tool_session(
    conn: sqlite3.Connection, session_id: int, duration: int, tons: int, ship: str, tools: str | None
) -> None:
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, started_at, ended_at,"
        " end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour, ship, tools)"
        " VALUES (?, 1, 1, 'X', '2026-09-01T10:00:00Z', '2026-09-01T11:00:00Z', 'saut', ?, ?, '{}', 0, '{}', ?, ?, ?)",
        (session_id, duration, tons, round(tons / (duration / 3600), 1), ship, tools),
    )


def test_rates_only_compare_sessions_with_the_same_mining_tool(conn: sqlite3.Connection, settings: Settings) -> None:
    """La salve du Type-11 arrache dix tonnes de plus par astéroïde : ses débits ne se mélangent pas aux lasers."""
    from emerit.storage import repo

    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 1, 'X', '2026-09-01T09:00:00Z', '2026-09-01T12:00:00Z', 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)"
    )
    for index, (tons, tools) in enumerate(
        ((300, "miningtoolv2_large"), (360, "miningtoolv2_large"), (420, "miningtoolv2_large"))
    ):
        _tool_session(conn, 10 + index, 3600, tons, "lakonminer", tools)
    for index, tons in enumerate((40, 50, 60)):
        _tool_session(conn, 20 + index, 3600, tons, "explorer_nx", "laser_medium")
    repo.set_meta(conn, repo.SHIP_META_KEY, "lakonminer")
    repo.set_meta(conn, repo.TOOLS_META_KEY, "miningtoolv2_large")
    calibration = score.calibrate(conn, RULES)
    # médiane des trois sessions à la salve, pas des six
    assert calibration.tons_per_hour == {"asteroid": 360.0} and calibration.session_samples == {"asteroid": 3}
    assert calibration.tools == "miningtoolv2_large" and calibration.tools_samples == 3
    summary = TrialSummary()
    detail = score.score_candidate(200_000, "laser", summary, calibration, RULES).tons_per_hour.detail
    assert detail.endswith(f"avec {terms.term('mining_tool', 'miningtoolv2')} (grand)") and "3 session(s)" in detail
    # outillage changé : les sessions à la salve ne comptent plus, celles du laser prennent le relais
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium")
    laser = score.calibrate(conn, RULES)
    assert laser.tons_per_hour == {"asteroid": 50.0} and laser.tools == "laser_medium"
    assert score.score_candidate(200_000, "laser", summary, laser, RULES).tons_per_hour.detail.endswith(
        f"avec {terms.term('mining_tool', 'laser')} (moyen)"
    )
    # outillage inconnu : on retombe sur le vaisseau courant
    repo.set_meta(conn, repo.TOOLS_META_KEY, "")
    by_ship = score.calibrate(conn, RULES)
    assert by_ship.tons_per_hour == {"asteroid": 360.0} and by_ship.tools is None and by_ship.ship == "lakonminer"
    # salve mêlée à un laser : le fichier de règles dit que le bonus de fragments est perdu
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium+miningtoolv2_large")
    mixed = score.calibrate(conn, RULES)
    notes = score.score_candidate(200_000, "laser", summary, mixed, RULES).notes
    assert any("perte du bonus de fragments" in note for note in notes)
    assert any("outillages mêlés" in note for note in notes)  # aucune session avec cet outillage


def test_your_measure_of_a_penalty_level_beats_the_rules_table_even_below_the_threshold() -> None:
    """Une mesure sur tes ventes ou tes dons vaut mieux que la table : sous le seuil elle compte, en confiance C."""
    context = score.Context(activity="undermining", bonus=0.15, ssp="standard", bfp="very_high")
    # BFP Very High : 0,50 d'après tes dons à Crucis Sector PT-I a9-2 (fichier de règles)
    blind = score.penalty_factor(context, score.Calibration(), RULES)
    assert blind.value == 0.5 and blind.source == "règles" and "indicatif" in blind.detail
    partial = score.Calibration(penalties={"standard:very_high": 0.632}, penalty_samples={"standard:very_high": 1})
    seen = score.penalty_factor(context, partial, RULES)
    assert seen.value == 0.632 and seen.source == "règles"
    assert "mesuré sur 1 vente(s) ou don(s), 3 requis pour la confiance B" in seen.detail
    learned = score.Calibration(penalties={"standard:very_high": 0.632}, penalty_samples={"standard:very_high": 3})
    used = score.penalty_factor(context, learned, RULES)
    assert used.value == 0.632 and used.source == "toi" and "3 mesure(s)" in used.detail


def test_penalties_count_from_the_level_of_the_law() -> None:
    """La loi a un niveau de pénalités, et les multiplicateurs se comptent par rapport à lui. Celle du fichier de règles
    est au niveau sans pénalité ; un fichier qui la donne en SSP Standard / BFP Very High (la loi livrée jusqu'au
    30/09/2026 : 0,3384) porte déjà cette pénalité, et seule la marche par rapport à ce niveau compte."""
    halved = dataclasses.replace(
        RULES,
        score=dataclasses.replace(
            RULES.score, merits_coefficient=0.3384, merits_coefficient_penalties="standard:very_high"
        ),
    )
    none = score.Calibration()
    assert score.coefficient_base(none, halved) == "standard:very_high"
    same = score.penalty_factor(score.Context(ssp="standard", bfp="very_high"), none, halved)
    assert same.value == 1.0 and "déjà compris dans la formule" in same.detail
    # un cran de SSP au-dessus : la marche connue compte (2/3, mesurée), le BFP identique s'annule
    harder = score.penalty_factor(score.Context(ssp="high", bfp="very_high"), none, halved)
    law = f"SSP {terms.term('penalty_level', 'standard')} / BFP {terms.term('penalty_level', 'very_high')}"
    assert harder.value == 0.667 and f"par rapport au niveau de la loi ({law})" in harder.detail
    # moins pénalisé que la loi : la BFP Standard vaut deux fois la Very High (dons de Crucis Sector PT-I a9-2)
    lighter = score.penalty_factor(score.Context(ssp="standard", bfp="standard"), none, halved)
    assert lighter.value == 2.0 and "indicatif" in lighter.detail
    # les niveaux intermédiaires, déduits de Praea et HIP 104026 : la table reproduit leurs taux d'alors
    praea = score.penalty_factor(score.Context(ssp="moderate", bfp="moderate"), none, halved)
    assert praea.value == round(0.84 * 0.88 / 0.5, 3) and abs(praea.value - 1.474) < 0.01
    hip = score.penalty_factor(score.Context(ssp="very_high", bfp="high"), none, halved)
    assert abs(hip.value - 0.805) < 0.005
    # un niveau hors de la table ne se compte pas, et c'est dit
    custom = dataclasses.replace(halved, score=dataclasses.replace(halved.score, penalties={"ssp": {"standard": 1.0}}))
    unknown = score.penalty_factor(score.Context(ssp="moderate", bfp="high"), none, custom)
    assert unknown.value is None and "marche SSP et BFP sans multiplicateur indicatif" in unknown.detail
    # la loi livrée, au niveau sans pénalité : Standard/Standard vaut 1, et les mêmes systèmes paient pareil en
    # valeur absolue (multiplicateur × loi), l'unité seule a changé
    neutral = score.penalty_factor(score.Context(ssp="standard", bfp="standard"), none, RULES)
    assert neutral.value == 1.0 and "aucune pénalité" in neutral.detail
    assert score.coefficient_base(none, RULES) == "standard:standard"
    for ssp, bfp in (("standard", "very_high"), ("high", "very_high"), ("moderate", "moderate"), ("very_high", "high")):
        context = score.Context(ssp=ssp, bfp=bfp)
        old = score.penalty_factor(context, none, halved).value * halved.score.merits_coefficient
        new = score.penalty_factor(context, none, RULES).value * RULES.score.merits_coefficient
        assert abs(new / old - 1.0) < 0.002, (ssp, bfp)
    # une loi recalée sur tes ventes l'est toujours au niveau sans pénalité, quel que soit le fichier de règles
    yours = score.Calibration(merits_coefficient=0.6768, merits_samples=15)
    assert score.coefficient_base(yours, halved) == "standard:standard"


def test_sales_teach_the_multiplier_of_their_level_not_the_law(conn: sqlite3.Connection) -> None:
    """Sans vente en Standard/Standard, la loi reste celle du fichier de règles ; les ventes faites sous un relevé
    apprennent le multiplicateur de ce niveau, rapporté à elle. Relever de nouveau le système à un autre cycle ne
    change pas l'étiquette de ses ventes d'avant."""
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at,"
        " arrival_event, cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 1, 'X', '2026-09-01T09:00:00Z', '2026-09-01T12:00:00Z', 'FSDJump', 1, '[]', 0, '[]', '[]',"
        " 1, 1)"
    )
    for sale_id, total in enumerate((1_000_000, 2_000_000, 4_000_000), start=1):
        conn.execute(
            "INSERT INTO sales (sale_id, event_id, sold_at, station_type, commodity, tons, sell_price,"
            " total_sale, mined, merits, system_address) VALUES (?, ?, '2026-09-01T12:00:00Z', 'Coriolis',"
            " 'platinum', 10, ?, ?, 1, ?, 1)",
            (sale_id, sale_id, total // 10, total, int(0.32 * total / 1000)),
        )
    repo.set_system_penalties(conn, 1, "X", "standard", "very_high", 1, "2026-09-01T13:00:00Z")
    calibration = score.calibrate(conn, RULES)
    assert calibration.merits_coefficient is None and calibration.coefficient_note == ""
    expected = round(0.32 / RULES.score.merits_coefficient, 3)
    assert calibration.penalties == {"standard:very_high": expected}
    assert calibration.penalty_samples == {"standard:very_high": 3} and calibration.system_ratios == {1: expected}
    # le même système relevé au cycle suivant, à un autre niveau : ses ventes gardent l'étiquette de leur cycle
    repo.set_system_penalties(conn, 1, "X", "high", "very_high", 2, "2026-09-08T13:00:00Z")
    assert repo.system_penalties(conn, 1)["ssp"] == "high"  # le relevé courant
    assert [r["ssp"] for r in repo.penalty_readings(conn)[1]] == ["standard", "high"]
    again = score.calibrate(conn, RULES)
    assert again.penalties == {"standard:very_high": expected}


def test_the_measured_yield_of_a_system_beats_the_indicative_table(conn: sqlite3.Connection) -> None:
    """Prefer the observed local yield to the indicative penalty table."""
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at,"
        " arrival_event, cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 1, 'X', '2026-09-01T09:00:00Z', '2026-09-01T12:00:00Z', 'FSDJump', 1, '[]', 0, '[]', '[]',"
        " 1, 1)"
    )
    # deux systèmes : le premier paie la loi, le second la moitié
    for sale_id, (address, factor) in enumerate(((1, 1.0), (1, 1.0), (1, 1.0), (2, 0.5), (2, 0.5)), start=1):
        total = 10_000_000
        conn.execute(
            "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, station_type, commodity, tons, sell_price,"
            " total_sale, mined, merits, system_address, pp_activity, rule_expects, expected_merits)"
            " VALUES (?, ?, 1, '2026-09-01T12:00:00Z', 'Coriolis', 'platinum', 100, ?, ?, 1, ?, ?,"
            " 'undermining', 1, ?)",
            (
                sale_id,
                sale_id,
                total // 100,
                total,
                int(0.5076 * total / 1000 * factor),
                address,
                0.5076 * total / 1000,
            ),
        )
    calibration = score.calibrate(conn, RULES)
    assert calibration.system_samples == {1: 3, 2: 2}
    # aucun relevé Standard/Standard : la loi reste celle du fichier de règles, et les rendements s'y rapportent
    # (0,5076 ÷ 0,6768 = 0,75, et la moitié)
    assert calibration.merits_coefficient is None
    assert abs(calibration.system_ratios[1] - 0.75) < 0.01
    assert abs(calibration.system_ratios[2] - 0.375) < 0.01
    # le multiplicateur retenu est le rendement mesuré, pas l'indicatif des règles
    context = score.Context(activity="undermining", ssp="high", bfp="standard", system_ratio=0.5, system_samples=2)
    factor = score.penalty_factor(context, calibration, RULES)
    assert factor.value == 0.5 and factor.source == "toi"
    assert "rendement mesuré dans ce système : 2 vente(s)" in factor.detail
    # sans vente dans ce système, le fichier de règles reprend la main (SSP High = 2/3 de Standard)
    blind = score.penalty_factor(score.Context(activity="undermining", ssp="high", bfp="standard"), calibration, RULES)
    assert blind.value == 0.667 and blind.source == "règles"


def test_only_quotes_that_value_the_mined_basket_lower_its_confidence():
    from emerit import candidates

    calibration = score.Calibration(merits_coefficient=0.375219, merits_samples=5, lot_tons=1, lot_samples=5)
    context = score.Context(activity="undermining", system_ratio=1, system_samples=3)
    summary = TrialSummary(sessions=2, tons=100, mining_seconds=3600, refined={"platinum": 10, "osmium": 2})
    base = {"commodity": "platinum", "merits_per_ton": 80, "usable": True}
    unused = {"commodity": "gold", "merits_per_ton": 200, "usable": True, "old_quote": True}

    def assess(offers, target_old):
        basket = candidates._basket(summary, offers)
        return score.score_candidate(
            250000, "laser", summary, calibration, RULES, context, basket=basket, old_quote=target_old
        )

    fresh = assess([base, unused], True)
    assert fresh.confidence == "B"
    stale = assess([base, {**unused, "commodity": "osmium"}], False)
    assert stale.confidence == "C" and stale.merits_per_hour > fresh.merits_per_hour
    zero = assess([base, {**unused, "commodity": "osmium", "merits_per_ton": 0}], False)
    assert zero.confidence == "B"
    assert assess([], False).confidence == "A" and assess([], True).confidence == "C"


def test_repeated_ranking_penalties_keep_their_measurements_rules_and_game_terms(monkeypatch):
    from contextvars import copy_context

    from emerit import i18n, rank_prose

    initial = score.Calibration(donation_scale_samples=2)
    later = dataclasses.replace(initial, donation_scale_samples=7)
    ctx = score.Context(activity="undermining", donation_ratio=1.2, donation_samples=3, donation_rate=4.5)
    sibling = dataclasses.replace(ctx, donation_ratio=0.8)
    alternate = dataclasses.replace(RULES)
    native = score._penalty_factor
    calls = []

    def measured(*args):
        calls.append(1)
        return native(*args)

    monkeypatch.setattr(score, "_penalty_factor", measured)
    with rank_prose.structured(), terms.using("fr"), score.reuse_ranking_penalties(RULES):
        observed = score.penalty_factor(ctx, initial, RULES)
        assert score.penalty_factor(ctx, initial, RULES) is observed and len(calls) == 1
        for client in ("fr", "en"):
            with terms.using(client):
                for calibration, rules, context, base in (
                    (later, RULES, ctx, None),
                    (initial, alternate, ctx, None),
                    (initial, RULES, sibling, None),
                    (initial, RULES, ctx, "standard:very_high"),
                ):
                    expected = native(context, calibration, rules, base)
                    received = score.penalty_factor(context, calibration, rules, base)
                    for language in ("fr", "en"):
                        wording = rank_prose.RankProseContext(i18n.lang(language), client)
                        assert received.value == expected.value and received.source == expected.source
                        assert rank_prose.render(received.detail, wording) == rank_prose.render(
                            expected.detail, wording
                        )
        saved = copy_context()
    count = len(calls)
    assert saved.run(score.penalty_factor, ctx, initial, RULES).value == observed.value
    assert len(calls) == count + 1
    assert isinstance(score.penalty_factor(ctx, initial, RULES).detail, str)


def test_ranking_penalties_are_bounded_and_a_new_or_interrupted_calculation_starts_empty(monkeypatch):
    from emerit import rank_prose

    calibration = score.Calibration()
    first = score.Context(activity="undermining", system_ratio=0.7, system_samples=1)
    monkeypatch.setattr(score, "_MAX_PENALTY_FACTORS", 2)

    class StopTestRanking(Exception):
        pass

    with rank_prose.structured():
        try:
            with score.reuse_ranking_penalties(RULES):
                original = score.penalty_factor(first, calibration, RULES)
                for ratio in (0.8, 0.9):
                    score.penalty_factor(dataclasses.replace(first, system_ratio=ratio), calibration, RULES)
                after_eviction = score.penalty_factor(first, calibration, RULES)
                assert after_eviction.value == original.value and after_eviction is not original
                raise StopTestRanking
        except StopTestRanking:
            pass
        with score.reuse_ranking_penalties(RULES):
            refreshed = score.penalty_factor(first, calibration, RULES)
            assert refreshed.value == original.value and refreshed is not after_eviction
