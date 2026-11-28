# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native advice and task destinations retain their captured display context."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path

import pytest

from emerit import candidates, i18n, rank_prose, sheet, terms
from emerit.app import present, views
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests import test_candidates as observations
from tests.test_acquisition_planetary_site import BODY_NAME, SUPPORT, SUPPORT_NAME, TARGET, live_target, setup_world
from tests.test_acquisition_planetary_site import RULES as PLANETARY_RULES
from tests.test_acquisition_planetary_site import evaluate as evaluate_planetary
from tests.test_candidates import NOW
from tests.test_powerplay_sheet_refresh import visible as visible
from tests.test_sheet_loading import Held
from tests.test_tracking import NOW as TRACKING_NOW

TWIN = 1700


def freeze_owners(monkeypatch, moment):
    from emerit import powerplay
    from emerit.app import engine, ground_qt, jobs, live, lock, markets_qt
    from emerit.journal import tailer

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)

    for module in (engine, ground_qt, jobs, live, lock, markets_qt, views, present, tailer, repo):
        monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(powerplay, "now_iso", lambda: moment.isoformat())
    monkeypatch.setattr(repo, "now_iso", lambda: moment.isoformat())


@pytest.fixture(autouse=True)
def isolated_owners(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    assert Path(views.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()
    freeze_owners(monkeypatch, NOW)
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def ring_world(conn, monkeypatch, moment=NOW):
    """Create observations only; all three journal-derived tables remain empty."""
    monkeypatch.setattr(observations, "NOW", moment)
    conn.execute("BEGIN IMMEDIATE")
    observations._system(conn, TWIN, "Twin", "Zemina Torval", "Exploited", x=30.0)
    observations._res(conn, TWIN, "res_hazardous", "eddn", 3)
    observations._ring(conn, TWIN, "Twin", 5, "Twin 2", [("Twin 2 A Ring", "eRingClass_Metalic")])
    observations._ring(conn, TWIN, "Twin", 9, "Twin 3", [("Twin 3 B Ring", "eRingClass_Icy")])
    observations._site(conn, TWIN, "Twin", "2 A Ring", "High")
    repo.upsert_ring_signals(conn, TWIN, "Twin", 6, "Twin 2 A Ring", {"platinum": 1}, moment.isoformat(), "eddn")
    repo.upsert_ring_signals(conn, TWIN, "Twin", 10, "Twin 3 B Ring", {"tritium": 1}, moment.isoformat(), "eddn")
    observations._station(conn, 17001, TWIN, "Twin Port", "L")
    observations._market(conn, 17001, "platinum", 200000, 3000, 2)
    observations._market(conn, 17001, "osmium", 190000, 3000, 2)
    observations._market(conn, 17001, "tritium", 57000, 3000, 2)
    conn.execute("COMMIT")
    assert all(
        conn.execute(f"SELECT count(*) FROM {table} WHERE system_address = ?", (TWIN,)).fetchone()[0] == 0
        for table in ("system_visits", "mining_sessions", "sales")
    )


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
@pytest.mark.parametrize("explicit_client", [False, True])
def test_one_native_evaluation_reaches_document_and_tasks_without_changing_canonical_data(
    conn, settings, monkeypatch, ui, client, explicit_client
):
    ring_world(conn, monkeypatch)
    language = i18n.lang(ui)
    effective_client = client if explicit_client else ui
    context = rank_prose.RankProseContext(language, effective_client)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if effective_client == "fr" else "fr")
    original = candidates.evaluate_one_messages
    evaluations = []

    def observed(*args, **kwargs):
        result = original(*args, **kwargs)
        evaluations.append(result)
        return result

    monkeypatch.setattr(candidates, "evaluate_one_messages", observed)
    rules = load_rules()
    arguments = {"prose": context}
    canonical = views.guide_view(conn, settings, rules, TWIN, "Twin", NOW, **arguments)
    assert len(evaluations) == 1
    explicit = views.guide_view(
        conn,
        settings,
        rules,
        TWIN,
        "Twin",
        NOW,
        **arguments,
        document_lang=language,
        document_terms_code=client if explicit_client else None,
    )
    assert len(evaluations) == 2
    node = evaluations[-1].evidence["drop_advice"]
    assert rank_prose.is_owned(node) and type(node).__name__ == "_Joined"
    todo = next(section for section in explicit["document"].sections if section.key == "todo")
    checks = [item for kind, values in todo.blocks if kind == "checks" for item in values]
    word = terms.term("commodity", "platinum", effective_client)
    expected_prospect = (
        f"prospect and record the {word} content" if ui == "en" else f"prospecter et noter la teneur en {word}"
    )
    expected_drop = (
        "drop into the RES from supercruise: " if ui == "en" else "rejoindre le RES depuis la supercroisière : "
    ) + rank_prose.render(node, context)
    assert expected_prospect in [sheet.plain(value) for value in checks]
    assert expected_drop in checks
    assert any(sheet.marked_term("commodity", "platinum", effective_client) in value for value in checks)
    tasks = present.here_tasks(explicit, None, rules, lang=language, terms_code=client if explicit_client else None)
    assert next(task.detail for task in tasks if task.kind == "prospect") == expected_prospect
    assert next(task.detail for task in tasks if task.kind == "drop") == expected_drop
    assert all(sheet.TERM_OPEN not in task.detail for task in tasks)
    assert explicit["candidate"] == canonical["candidate"]
    receipt = evaluations[-1].evidence["mining_basket_receipt"]
    assert receipt["score_merits_per_hour"] is None
    assert explicit["candidate"]["best_station"] == "Twin Port"
    assert explicit["candidate"]["best_sell_price"] == 200000
    assert "routine_drop_advice" not in explicit
    assert [s.key for s in explicit["document"].sections] == [s.key for s in canonical["document"].sections]
    selling = [s for s in explicit["document"].sections if s.key == "selling"]
    assert len(selling) == 1
    expected_selling = _expected_native_ring_selling(ui, effective_client)
    assert selling[0] == expected_selling
    assert [(kind, _selling_payload_metadata(value)) for kind, value in selling[0].blocks] == [
        (kind, _selling_payload_metadata(value)) for kind, value in expected_selling.blocks
    ]
    mining = [s for s in explicit["document"].sections if s.key == "mining"]
    assert len(mining) == 1
    expected_mining = _expected_native_ring_mining(ui, effective_client)
    assert mining[0] == expected_mining
    assert [(kind, _selling_payload_metadata(value)) for kind, value in mining[0].blocks] == [
        (kind, _selling_payload_metadata(value)) for kind, value in expected_mining.blocks
    ]
    score = [section for section in explicit["document"].sections if section.key == "score"]
    assert len(score) == 1
    expected_score = _expected_native_ring_score(ui, effective_client)
    assert score[0].title == expected_score.title and score[0].key == expected_score.key
    assert len(score[0].blocks) == len(expected_score.blocks)
    for actual_block, expected_block in zip(score[0].blocks, expected_score.blocks, strict=True):
        assert actual_block == expected_block
    assert [(kind, _selling_payload_metadata(value)) for kind, value in score[0].blocks] == [
        (kind, _selling_payload_metadata(value)) for kind, value in expected_score.blocks
    ]
    applied = [section for section in explicit["document"].sections if section.key == "applied"]
    assert len(applied) == 1
    expected_applied = _expected_native_ring_applied(ui, effective_client)
    assert applied[0] == expected_applied
    assert [(kind, _selling_payload_metadata(value)) for kind, value in applied[0].blocks] == [
        (kind, _selling_payload_metadata(value)) for kind, value in expected_applied.blocks
    ]
    trials = [section for section in explicit["document"].sections if section.key == "trials"]
    expected_trials = sheet.Section(
        "Your sessions here" if ui == "en" else "Tes sessions ici",
        [("p", sheet.BlockText("aucun", "no_trials"))],
        key="trials",
    )
    assert trials == [expected_trials]
    assert [(kind, _selling_payload_metadata(value)) for kind, value in trials[0].blocks] == [
        (kind, _selling_payload_metadata(value)) for kind, value in expected_trials.blocks
    ]
    canonical_trials = [section for section in canonical["document"].sections if section.key == "trials"]
    expected_canonical_trials = sheet.Section(
        "Tes sessions ici", [("p", sheet.BlockText("aucun", "no_trials"))], key="trials"
    )
    assert canonical_trials == [expected_canonical_trials]
    assert [(kind, _selling_payload_metadata(value)) for kind, value in canonical_trials[0].blocks] == [
        (kind, _selling_payload_metadata(value)) for kind, value in expected_canonical_trials.blocks
    ]
    restored_sections = deepcopy(explicit["document"].sections)
    next(section for section in restored_sections if section.key == "trials").title = "Tes sessions ici"
    assert [
        section for section in restored_sections if section.key not in {"todo", "selling", "mining", "score", "applied"}
    ] == [
        section
        for section in canonical["document"].sections
        if section.key not in {"todo", "selling", "mining", "score", "applied"}
    ]
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0


@pytest.mark.parametrize("ui,client", [("en", "fr"), ("fr", "en")])
@pytest.mark.parametrize("in_system", [False, True])
def test_real_acquisition_ground_task_keeps_its_support_destination(conn, settings, ui, client, in_system):
    conn.execute("BEGIN IMMEDIATE")
    setup_world(conn, settings)
    conn.execute("COMMIT")
    selected = evaluate_planetary(conn, settings)
    guide = sheet.build(conn, selected, NOW, settings=settings, rules=PLANETARY_RULES)
    before = deepcopy(guide)
    baseline = present.here_tasks(guide, live_target() if in_system else None, PLANETARY_RULES)
    language = i18n.lang(ui)
    i18n.install("fr" if ui == "en" else "en")
    terms.install("en" if client == "fr" else "fr")
    tasks = present.here_tasks(
        guide, live_target() if in_system else None, PLANETARY_RULES, lang=language, terms_code=client
    )
    task = next(task for task in tasks if task.actions)
    assert task.actions == next(task.actions for task in baseline if task.actions)
    (action,) = task.actions
    assert action.system_address == SUPPORT and action.system_name == SUPPORT_NAME and action.body_name == BODY_NAME
    assert action.system_address != TARGET
    word = terms.term("commodity", selected.best_commodity, client)
    instruction = (
        f"use the Rhino to locate deposits of {word} on {BODY_NAME} and record their locations (“On the ground”)"
        if ui == "en"
        else f"repérer au Rhino les gisements de {word} sur {BODY_NAME} et noter leurs emplacements (« Au sol »)"
    )
    # The native checklist has higher priority; the owned routine survives in its tooltip.
    assert task.detail == next(task.detail for task in baseline if task.actions)
    assert instruction in task.tip
    assert sheet.TERM_OPEN not in task.detail and sheet.TERM_OPEN not in task.tip and guide == before


def test_task_default_ignores_client_keyword_and_preserves_legacy_call_shape(conn, settings, monkeypatch):
    ring_world(conn, monkeypatch)
    rules = load_rules()
    guide = views.guide_view(conn, settings, rules, TWIN, "Twin", NOW)
    original = present.routine_items
    calls = []

    def legacy(data, game_rules):
        calls.append((data, game_rules))
        return original(data, game_rules)

    monkeypatch.setattr(present, "routine_items", legacy)
    baseline = present.here_tasks(guide, None, rules)
    assert present.here_tasks(guide, None, rules, lang=None, terms_code="en") == baseline
    assert len(calls) == 2


def test_error_in_context_b_retains_routine_a_widgets_and_document(request, monkeypatch):
    freeze_owners(monkeypatch, TRACKING_NOW)
    _app, engine, main, seconds = request.getfixturevalue("visible")
    conn = db.connect(engine.settings.db_path)
    try:
        ring_world(conn, monkeypatch, TRACKING_NOW)
    finally:
        conn.close()
    i18n.install("en")
    terms.install("fr")
    main.open_system(TWIN, "Twin", facet="todo", allow_enrichment=False)
    panel = main.consulted
    seconds[0] += 61
    panel.refresh_guide()
    assert panel.guide_address == TWIN
    before_documents = deepcopy(panel._documents)
    before_rows = [
        {key: deepcopy(value) for key, value in row.items() if key != "widget"} for row in panel.here_tasks.rows
    ]
    widgets = [(row["widget"], row["widget"].text()) for row in panel.here_tasks.rows]
    assert any(row["detail"] == "prospect and record the Platine content" for row in before_rows)
    held = Held(main, lambda name: name.endswith(":guide"))
    monkeypatch.setattr(main, "_request_view", held)
    i18n.install("fr")
    terms.install("en")
    seconds[0] += 61
    panel.refresh_guide()
    assert held.names() == ["consulted:guide"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic context B failure")

    monkeypatch.setattr(engine, "guide", fail)
    held.run("consulted:guide")
    assert panel._documents == before_documents
    assert [
        {key: value for key, value in row.items() if key != "widget"} for row in panel.here_tasks.rows
    ] == before_rows
    assert [(row["widget"], row["widget"].text()) for row in panel.here_tasks.rows] == widgets
    assert panel._guide_stale and not panel._cache_commands_current


def _expected_native_ring_score(ui, client, *, qt_profile=False):
    """Literal evaluator facts plus independent UI shells, never a Score presenter oracle."""
    en = ui == "en"

    def mark(family, key):
        word = terms.term(family, key, client)
        return f"\x0e{family}\x1f{terms.canonical(family, key)}\x1f{client}\x1e{word}\x0f"

    # Both projections quote the same provenance supplied by the installed rule.
    source = load_rules().score.source
    effect = "Undermining" if client == "en" else "déstabilisation"
    levels = "SSP Standard / BFP Very High" if client == "en" else "SSP standard / BFP très élevée"
    support = "Stronghold" if client == "en" else "Défendu"
    origin_detail = f"aucun système de départ connu pour cet effet ({support} de ta puissance)"
    if en:
        value_detail = (
            f"formula from the rules file ({source}), 2 t lots (rules file), {effect} bonus +15%, "
            "Zemina Torval's vulnerability to ore sales ×1.5; all output is assumed to be the target mineral: "
            "the rate may be overestimated"
        )
        penalty_detail = f"penalties not recorded (SSP, BFP): counted at the assumed {levels} level (rules file)"
    else:
        value_detail = (
            f"loi du fichier de règles ({source}), lots de 2 t (fichier de règles), bonus {effect} +15%, "
            "vulnérabilité de Zemina Torval à la vente de minerai ×1,5 ; tout le débit est supposé être du "
            "minerai visé : taux possiblement surestimé"
        )
        penalty_detail = f"pénalités non relevées (SSP, BFP) : comptées au niveau supposé {levels} (fichier de règles)"
    transport_detail = (
        (
            "durée de boucle inconnue : aucune boucle mesurée dans tes journaux (amarrage de collecte, "
            "livraison, retour), ni position pour l'estimer"
            if en
            else "durée de boucle inconnue : aucune boucle mesurée dans tes journaux "
            "(amarrage de collecte, livraison, retour), ni position pour l'estimer"
        )
        if qt_profile
        else origin_detail
    )
    suffix = " (unchecked)" if en else " (non cochée)"
    factor_rows = [
        [
            "mining rate" if en else "débit",
            "unknown" if en else "inconnu",
            "no measured laser mining session, no default output"
            if en
            else "aucune session au laser mesurée, pas de débit par défaut",
        ],
        [
            "value" if en else "valeur",
            "116.44 merits/t" if en else "116,44 mérites/t",
            ("rules file; " if en else "fichier de règles ; ") + value_detail,
        ],
        [
            "effect" if en else "effet",
            mark("effect", "undermining"),
            "your power's bonus: +15%" if en else "bonus +15 % de ta puissance",
        ],
        [
            "vulnerability" if en else "vulnérabilité",
            "×1.5" if en else "×1,5",
            "The community list identifies Zemina Torval as vulnerable to mined-ore sales. Observed sales confirm the multiplier."
            if en
            else "La liste communautaire indique que Zemina Torval est vulnérable à la vente de minerai. Des ventes observées confirment le facteur.",
        ],
        [
            "penalties" if en else "pénalités",
            "×0.5" if en else "×0,5",
            ("rules file; " if en else "fichier de règles ; ") + penalty_detail,
        ],
    ]
    if qt_profile:
        # These two differences are evaluator facts of the received Type8/2000t Qt fixture only.
        factor_rows.append(
            [
                "hold" if en else "soute",
                "×1.00" if en else "×1,00",
                "hold: reference parameters for the calculation: capacity used 2,000 t; share used 100%."
                if en
                else "soute : Paramètres de référence du calcul : capacité retenue 2\u202f000 t ; part retenue 100 %.",
            ]
        )
    factor_rows.append(
        [
            "price used" if en else "prix retenu",
            "200,000 cr/t" if en else "200\u202f000 cr/t",
            "indicative sale" if en else "vente indicative",
        ]
    )
    return sheet.Section(
        "Score: merits per hour" if en else "Score : mérites par heure",
        [
            (
                "table",
                sheet.Table(
                    ["Activity", "Merits/h", "Conf.", "Where the figure comes from"]
                    if en
                    else ["Activité", "Mérites/h", "Conf.", "D'où vient le chiffre"],
                    [
                        [
                            mark("activity", "sell_mined_resources"),
                            "-",
                            "-",
                            "estimation du minage : débit, valeur de la tonne, pénalités"
                            if en
                            else "estimation du minage : débit, valeur de la tonne, pénalités",
                        ],
                        [
                            mark("activity", "commit_crimes") + suffix,
                            "-",
                            "-",
                            "ce que paie une action n'est pas encore mesuré"
                            if en
                            else "ce que paie une action n'est pas encore mesuré",
                        ],
                        [mark("activity", "transport_power_commodities") + suffix, "-", "-", transport_detail],
                        [
                            mark("activity", "flood_markets") + suffix,
                            "-",
                            "-",
                            "aucun bien coté 500 cr/t au plus ici (marchés relevés)"
                            if en
                            else "aucun bien coté 500 cr/t au plus ici (marchés relevés)",
                        ],
                    ],
                    numeric=frozenset(),
                    strong=frozenset(),
                    highlight=frozenset(),
                    muted=frozenset(),
                    key="activities",
                    annotations=(),
                ),
            ),
            (
                "note",
                sheet.BlockText(
                    "The system score is the first row, the best of your selected activities; "
                    "unselected activities show what they would earn."
                    if en
                    else "Le score du système est celui de la première ligne, la meilleure de tes activités cochées ; "
                    "les activités non cochées sont là pour dire ce qu'elles vaudraient.",
                    "first_row",
                    annotations=(),
                ),
            ),
            (
                "p",
                sheet.Gap(
                    "no score: it needs a retained price and a measured rate or a rate rule"
                    if en
                    else "pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit",
                    "score",
                    annotations=(),
                ),
            ),
            (
                "table",
                sheet.Table(
                    ("Factor", "Value", "Source") if en else ("Facteur", "Valeur", "Source"),
                    factor_rows,
                    numeric=frozenset(),
                    strong=frozenset({1}),
                    highlight=frozenset(),
                    muted=frozenset(),
                    key="",
                    annotations=(),
                ),
            ),
        ],
        key="score",
    )


def _expected_native_ring_selling(ui, client):
    """Literal full sale oracle for ring_world; no presenter, evaluator or global language is used."""
    en = ui == "en"
    age = "\x11recent\x1e" + ("2 h ago" if en else "il y a 2 h") + "\x12"
    platinum = f"\x0ecommodity\x1fplatinum\x1f{client}\x1e" + ("Platine" if client == "fr" else "Platinum") + "\x0f"
    tritium = f"\x0ecommodity\x1ftritium\x1f{client}\x1eTritium\x0f"
    osmium = f"\x0ecommodity\x1fosmium\x1f{client}\x1eOsmium\x0f"
    metallic = f"\x0ering_class\x1fmetallic\x1f{client}\x1e" + ("métallique" if client == "fr" else "Metallic") + "\x0f"
    return sheet.Section(
        "Where to sell what's here" if en else "Où vendre ce qui est ici",
        [
            (
                "strong",
                sheet.BlockText(
                    f"Indicative sale option: {platinum} 200,000 cr/t, Twin Port (L, 38 ls), "
                    "2 h ago; laser, on 2 A Ring, hotspot; ≈ 116 merits/t"
                    if en
                    else f"Option de vente indicative : {platinum} 200\u202f000 cr/t, "
                    "Twin Port (L, 38 sl), il y a 2 h ; laser, sur 2 A Ring, hotspot ; ≈ 116 mérites/t",
                    "selling_retained",
                    annotations=(),
                ),
            ),
            (
                "table",
                sheet.Table(
                    ("Commodity", "Merits/t", "Presence here", "Method", "Best buyer", "Other buyers")
                    if en
                    else (
                        "Marchandise",
                        "Mérites/t",
                        "Présence ici",
                        "Méthode",
                        "Meilleur acheteur",
                        "Autres acheteurs",
                    ),
                    [
                        [
                            platinum,
                            "116",
                            "hotspot 2 A Ring",
                            "laser",
                            f"Twin Port (L, 38 ls) 200,000 cr/t, demand 3,000, {age} (Ardent)"
                            if en
                            else f"Twin Port (L, 38 sl) 200\u202f000 cr/t, demande 3\u202f000, {age} (Ardent)",
                            "-",
                        ],
                        [
                            tritium,
                            "33",
                            "hotspot 3 B Ring",
                            "laser",
                            f"Twin Port (L, 38 ls) 57,000 cr/t, demand 3,000, {age} (Ardent)"
                            if en
                            else f"Twin Port (L, 38 sl) 57\u202f000 cr/t, demande 3\u202f000, {age} (Ardent)",
                            "-",
                        ],
                        [
                            osmium,
                            "111",
                            f"prior estimate ({metallic}) ~14%" if en else f"a priori ({metallic}) ~14 %",
                            "laser",
                            f"Twin Port (L, 38 ls) 190,000 cr/t, demand 3,000, {age} (Ardent)"
                            if en
                            else f"Twin Port (L, 38 sl) 190\u202f000 cr/t, demande 3\u202f000, {age} (Ardent)",
                            "-",
                        ],
                    ],
                    numeric=frozenset({1}),
                    strong=frozenset({4}),
                    highlight=frozenset({0}),
                    key="selling_commodities",
                    annotations=(),
                ),
            ),
            (
                "note",
                "Merits/t use the factor recorded for this assessment (×0.50, as in the score)."
                if en
                else "Mérites/t : facteur retenu dans cette évaluation (×0,50, comme dans le score).",
            ),
            (
                "note",
                sheet.BlockText(
                    "System stations: Twin Port (type as received: Outpost, pad L, 38 ls). "
                    "Your ship's pad: M (your profile). Carriers are not included in merit calculations."
                    if en
                    else "Stations du système : Twin Port (type reçu : Outpost, pad L, 38 sl). "
                    "Pad de ton vaisseau : M (ton profil). Les carriers n'entrent pas dans le calcul des mérites.",
                    "stations",
                    annotations=(
                        sheet.BlockText(
                            "Your ship's pad: M (your profile)." if en else "Pad de ton vaisseau : M (ton profil).",
                            "selling_profile_pad",
                            annotations=(),
                        ),
                        sheet.BlockText(
                            "Carriers are not included in merit calculations."
                            if en
                            else "Les carriers n'entrent pas dans le calcul des mérites.",
                            "selling_carrier_scope",
                            annotations=(),
                        ),
                    ),
                ),
            ),
        ],
        key="selling",
    )


def _expected_native_ring_applied(ui, client, *, qt_profile=False):
    """Whole independent Applied oracle from the eight actual pre-section inputs."""
    assert ui in {"en", "fr"} and client in {"en", "fr"} and type(qt_profile) is bool
    en = ui == "en"

    def mark(family, key):
        word = terms.term(family, key, client)
        return f"\x0e{family}\x1f{terms.canonical(family, key)}\x1f{client}\x1e{word}\x0f"

    # Core and Qt differ in capacity/distance/dates, but share all Applied-relevant inputs.
    levels = "SSP Standard / BFP Very High" if client == "en" else "SSP standard / BFP très élevée"
    penalty_detail = (
        f"penalties not recorded (SSP, BFP): counted at the assumed {levels} level (rules file)"
        if en
        else f"pénalités non relevées (SSP, BFP) : comptées au niveau supposé {levels} (fichier de règles)"
    )
    mining = mark("activity", "sell_mined_resources")
    effect = mark("effect", "undermining")
    rows = (
        [
            [
                "Selected activity",
                f"{mining}: not estimated",
                "estimation du minage : débit, valeur de la tonne, pénalités",
            ],
            ["Powerplay effect", f"{effect} +15%", "rules file"],
            [
                "Target vulnerability",
                "×1.5",
                "The community list identifies Zemina Torval as vulnerable to mined-ore sales. Observed sales confirm the multiplier.",
            ],
            ["System penalties", "×0.5", "rules file; " + penalty_detail],
            ["Ore", "extracted and sold in this system", "Game rule verified against mined-ore sales."],
            [
                "Tonnes that do not earn merits",
                "refining while docked, full hold, cargo retrieved from a carrier",
                "Measured from mined-ore sales.",
            ],
        ]
        if en
        else [
            [
                "Activité retenue",
                f"{mining} : non chiffrée",
                "estimation du minage : débit, valeur de la tonne, pénalités",
            ],
            ["Effet Powerplay", f"{effect} +15 %", "fichier de règles"],
            [
                "Vulnérabilité de la cible",
                "×1,5",
                (
                    "La liste communautaire indique que Zemina Torval est vulnérable à la vente de "
                    "minerai. Des ventes observées confirment le facteur."
                ),
            ],
            ["Pénalités du système", "×0,5", "fichier de règles ; " + penalty_detail],
            ["Minerai", "extrait et vendu dans ce système", "Règle du jeu vérifiée sur des ventes de minerai."],
            [
                "Tonnes sans mérite",
                "raffinage à quai, soute pleine, reprise de porte-vaisseaux",
                "Mesure issue de ventes de minerai.",
            ],
        ]
    )
    table = sheet.Table(
        ("Rule", "Value used", "Source") if en else ("Règle", "Valeur retenue", "D'où elle vient"),
        rows,
        numeric=frozenset(),
        strong=frozenset(),
        highlight=frozenset(),
        muted=frozenset(),
        key="",
        annotations=(),
    )
    note = (
        "The factors listed are those of the selected activity; the full details of activities and modifiers "
        "are in the Rules screen."
        if en
        else "Les facteurs cités sont ceux de l'activité retenue ; le détail complet des activités et des "
        "modificateurs est dans l'écran Règles."
    )
    return sheet.Section(
        "Rules used here" if en else "Règles retenues ici", [("table", table), ("note", note)], key="applied"
    )


def _selling_payload_metadata(value):
    """Receive typed identities that equality of the BlockText str subclass cannot prove."""
    if isinstance(value, sheet.Table):
        return (
            type(value),
            value.key,
            value.numeric,
            value.strong,
            value.highlight,
            tuple(_selling_payload_metadata(item) for item in value.annotations),
        )
    if isinstance(value, sheet.BlockText):
        return type(value), str(value), value.key, tuple(_selling_payload_metadata(item) for item in value.annotations)
    return (type(value),)


def _expected_native_ring_mining(
    ui,
    client,
    *,
    day="14/09",
    english_day="14 Sep",
    captured_at=("14/09/2026 à 20:00:00 UTC", "14 Sep 2026 at 20:00:00 UTC"),
):
    """Independent whole mining oracle for the public ring_world observations."""

    def mark(family, key, *, short=False):
        word = terms.term(family, key, client, short=short)
        canonical = terms.canonical(family, key)
        return (
            word
            if canonical is None
            else f"\x0e{family}\x1f{canonical}\x1f{client}{'+short' if short else ''}\x1e{word}\x0f"
        )

    en = ui == "en"
    high, haz = mark("site", "res_high", short=True), mark("site", "res_hazardous", short=True)
    reserve = mark("reserve", "CommonResources")
    date = english_day if en else day
    return sheet.Section(
        "Where to mine: rings, hotspots, RES" if en else "Où miner : anneaux, hotspots, RES",
        [
            (
                "table",
                sheet.Table(
                    ("Ring", "Body", "Class", "Reserves", "Dist. (ls)", "Hotspots", "RES / site", "Observation")
                    if en
                    else ("Anneau", "Corps", "Classe", "Réserves", "Dist. (sl)", "Hotspots", "RES / site", "Relevé"),
                    [
                        [
                            "2 A Ring",
                            "2",
                            mark("ring_class", "eRingClass_Metalic"),
                            reserve,
                            "100",
                            f"{mark('commodity', 'platinum')} ×1 "
                            + (
                                "(evaluated methods: laser; not enabled in calculation settings: abrasion, core)"
                                if en
                                else "(méthodes évaluées : laser ; hors réglages : abrasion, cœur)"
                            ),
                            f"RES {high}; list edpm_res ({high})" if en else f"RES {high} ; liste edpm_res ({high})",
                            f"{date}, EDDN",
                        ],
                        [
                            "3 B Ring",
                            "3",
                            mark("ring_class", "eRingClass_Icy"),
                            reserve,
                            "100",
                            f"{mark('commodity', 'tritium')} ×1 "
                            + (
                                "(evaluated methods: laser; not enabled in calculation settings: abrasion, subsurface)"
                                if en
                                else "(méthodes évaluées : laser ; hors réglages : abrasion, sous-surface)"
                            ),
                            "-",
                            f"{date}, EDDN",
                        ],
                    ],
                    numeric=frozenset({4}),
                    strong=frozenset({5}),
                    highlight=frozenset({0}),
                ),
            ),
            (
                "note",
                "Evaluated methods follow the calculation settings; ship equipment is not confirmed."
                if en
                else "Méthodes évaluées : réglages du calcul, équipement du vaisseau non confirmé.",
            ),
            (
                "p",
                "Prices in Twin: station with the latest record among those received, or an example if the date is uncertain."
                if en
                else "Prix à Twin : station au relevé le plus récent parmi celles reçues, ou exemple si la date est incertaine.",
            ),
            (
                "bullets",
                [
                    f"{mark('commodity', 'platinum')}: Twin Port, 200,000 cr/t (observed price), station record: 2 h ago · methods assessed for these rings: laser"
                    if en
                    else f"{mark('commodity', 'platinum')} : Twin Port, 200\u202f000 cr/t (prix relevé), relevé de cette station il y a 2 h · méthodes évaluées pour ces anneaux : laser",
                    f"{mark('commodity', 'tritium')}: Twin Port, 57,000 cr/t (observed price), station record: 2 h ago · methods assessed for these rings: laser"
                    if en
                    else f"{mark('commodity', 'tritium')} : Twin Port, 57\u202f000 cr/t (prix relevé), relevé de cette station il y a 2 h · méthodes évaluées pour ces anneaux : laser",
                ],
            ),
            ("note", f"Quotes prepared on {captured_at[1]}." if en else f"Cotes préparées le {captured_at[0]}."),
            (
                "note",
                "These quotes do not change the buyer selected for the calculation."
                if en
                else "Ces cotes ne changent pas l'acheteur retenu pour le calcul.",
            ),
            (
                "p",
                f"RES: highest known level {high} (edpm_res, undated); RES ring not identified: a drop from supercruise records it"
                if en
                else f"RES : meilleur niveau connu {high} (edpm_res, non daté) ; anneau du RES non identifié : le drop depuis la supercroisière l'enregistre",
            ),
            (
                "note",
                f"Evidence: cumulative FSS signals {haz} ×1 (latest on {date}, EDDN)"
                if en
                else f"Preuves : signaux FSS cumulés {haz} ×1 (dernier le {date}, EDDN)",
            ),
        ],
        key="mining",
    )


def test_sheet_projects_measured_score_and_squad_notes_without_translating_player_names():
    context = rank_prose.RankProseContext(i18n.lang("en"), "fr")
    with rank_prose.structured():
        measured = rank_prose.text("tes mesures")
        note = rank_prose.text("avantage principal")
    candidate = candidates.Candidate(17, "tes mesures")
    candidate.merit_score = {"penalty": {"detail": measured, "value": 0.8}, "notes": [measured, "tes mesures"]}
    candidate.evidence["squadron"] = {"notes": [note], "name": "avantage principal", "percent": 10}
    canonical = candidates.canonical_candidate(candidate, "fr").as_row()["evidence"]
    result = candidates.sheet_evidence(candidate, canonical, context)
    assert result["merit_score"]["penalty"] == {"detail": "your measurements", "value": 0.8}
    assert result["merit_score"]["notes"] == ["your measurements", "tes mesures"]
    assert result["squadron"] == {"notes": ["principal advantage"], "name": "avantage principal", "percent": 10}
    assert canonical["merit_score"]["penalty"]["detail"] == "tes mesures"
    assert canonical["squadron"]["notes"] == ["avantage principal"]
