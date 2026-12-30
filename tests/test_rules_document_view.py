# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""One immutable Rules body/index and an opt-in that preserves legacy documents."""

from __future__ import annotations

import ast
import builtins
import io
import sqlite3
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import activities, i18n, score, sheet
from emerit.rules import Activity, load_rules, parse_rules

NOW = datetime(2026, 10, 28, 18, tzinfo=UTC)
SECTIONS = (("rules-catalogue", "Same"), ("rules-activity-c3a9", "Same"))
HTML = "\n".join(
    (
        '<h2 style="margin:0 0 4px 0">Rules A &amp; B</h2>',
        '<h3 style="margin:14px 0 4px 0; color:#2b5797"><a name="rules-catalogue"></a>Same</h3>',
        '<p style="margin:2px 0">alpha &lt; beta</p>',
        '<h3 style="margin:14px 0 4px 0; color:#2b5797"><a name="rules-activity-c3a9"></a>Same</h3>',
        '<p style="margin:2px 0">gamma</p>',
    )
)


def test_market_questions_follow_the_loaded_volume_policy_and_only_received_sources():
    lang = i18n.lang("en")
    volume, influence = activities.market_questions(load_rules(), lang)
    assert "entire load" in volume.blocks[0][1] and "unknown demand" in volume.blocks[0][1]
    assert volume.blocks[-1][0] == "note" and "paid the quoted price" in volume.blocks[-1][1]
    assert "above their listed demand" in volume.blocks[-1][1] and "demand was zero" in volume.blocks[-1][1]
    assert "purchased goods" in influence.blocks[0][1] and "faction that owns the station" in influence.blocks[0][1]
    assert "ore you mined" in influence.blocks[1][1] and "mission" in influence.blocks[1][1]
    assert "44–46" in influence.blocks[-1][1] and "48" in influence.blocks[-1][1]

    policy = {"demand_limits_sale": True, "sale_notes": {"resale_influence": "Local trade study", "volume_source": 42}}
    capped, partial = activities.market_questions(parse_rules({"market": policy}), lang)
    assert "0 t sold" in capped.blocks[0][1]
    assert not any(kind == "note" for kind, _ in capped.blocks)
    assert partial.blocks == [("p", "Local trade study"), ("note", lang.tr("Source inconnue"))]
    uncited, unknown = activities.market_questions(parse_rules({}), lang)
    assert uncited.blocks[-1] == ("note", lang.tr("Source inconnue"))
    assert len(unknown.blocks) == 1 and "no information" in unknown.blocks[0][1]


@pytest.mark.parametrize("interface", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_situations_use_the_loaded_targets_requirements_and_game_terms(interface, client):
    from emerit import terms

    lang = i18n.lang(interface)
    rules = load_rules()
    unknown = Activity(key="unclassified", needs=("fieldwork",))
    rules = replace(
        rules,
        activities={**rules.activities, unknown.key: unknown},
        control=replace(rules.control, conflict_min_powers=4),
        hostile_states=("Fortified",),
    )
    with terms.using(client):
        sections = activities.situation_sections(rules, lang)
        document = sheet.Document("Rules", "", [], sections)
        html = sheet.render_html_doc(document, lang=lang)
        raw = sheet.render_text(document, lang=lang)
    assert [s.key for s in sections] == ["rules-situation-" + effect for effect in activities.TARGET_ORDER]
    assert "4" in sections[0].blocks[0][1]
    assert terms.term("pp_state", "Fortified", client) in sections[2].blocks[0][1]
    assert terms.term("pp_state", "Stronghold", client) not in sections[2].blocks[0][1]
    assert terms.term("activity", "sell_mined_resources", client) in raw and 'href="#' not in raw
    assert html.count(f'href="#{activities.activity_section_key("sell_mined_resources")}"') == 3
    keys_by_section = {activities.activity_section_key(key): key for key in rules.activities}
    for section in sections:
        assert section.blocks[-1] == ("note", lang.tr(rules.sources["activity_targets"]))
        table = next(value for kind, value in section.blocks if kind == "table")
        assert len(table.rows) == len(rules.activities) == len(set(table.section_links.values()))
        by_key = {keys_by_section[link]: table.rows[i] for (i, col), link in table.section_links.items() if col == 0}
        assert by_key["unclassified"][1:] == [lang.tr("Cible non renseignée"), "fieldwork"]
        mining_needs = (
            (
                "un anneau ou un gisement de surface dans ton système d’appui"
                if interface == "fr"
                else "a ring or a surface deposit in your Power’s support system",
                lang.tr("marché du système à acquérir"),
            )
            if section.key.endswith("acquisition")
            else (
                ("un anneau ou un gisement de surface" if interface == "fr" else "a ring or a surface deposit"),
                lang.tr("un marché"),
            )
        )
        assert by_key["sell_mined_resources"][1:] == [
            lang.tr("Type de cible admis"),
            ", ".join(mining_needs),
        ]
        if section.key.endswith("acquisition"):
            assert by_key["flood_markets"][1] == lang.tr("En conflit d’acquisition Powerplay")
        elif section.key.endswith("reinforcement"):
            assert by_key["flood_markets"][1:] == [lang.tr("Hors de cette cible"), "—"]
        else:
            assert by_key["bounty_hunting"][1] == lang.tr("Seulement contre {0}").format("Archon Delaine")
    empty = activities.situation_sections(parse_rules({}), lang)
    assert all(not any(kind == "table" or kind == "note" for kind, _ in section.blocks) for section in empty)


def test_mining_payment_question_separates_recorded_awards_from_custom_origin_and_quantity_rules():
    from emerit import terms

    lang = i18n.lang("en")
    rules = load_rules()
    with terms.using("fr"):
        section = activities.mining_payment_question(rules, lang)
    assert section.key == activities.MINING_PAYMENT_QUESTION
    text = "\n".join(v for kind, v in section.blocks if kind != "table")
    assert "could not match a merit award" in text and "0 t of demand" in text
    assert "outside a conflict" in text and "still need verification" in text and "Rhino" in text
    ranges, origins = [v for kind, v in section.blocks if kind == "table"]
    assert [row[1] for row in ranges.rows] == ["20 LY", "30 LY"]
    assert terms.term("pp_state", "Fortified", "fr") in ranges.rows[0][0]
    assert all(row[1] == "No merits expected for these tonnes" for row in origins.rows)
    custom = parse_rules(
        {
            "market": {"demand_limits_sale": True},
            "powerplay": {
                "mining": {
                    "carrier_transfer_keeps_merits": True,
                    "station_refined_keeps_merits": True,
                    "full_hold_refined_keeps_merits": True,
                    "undermining_same_system": False,
                    "acquisition_source_states": ["Fortified"],
                    "acquisition_range_ly": {"Fortified": 12.375},
                }
            },
        }
    )
    other = activities.mining_payment_question(custom, lang)
    assert not any(kind == "note" for kind, _ in other.blocks)
    assert any("cap the estimated sale" in v for kind, v in other.blocks if kind == "p")
    assert any("allow you to mine in another system" in v for kind, v in other.blocks if kind == "p")
    ranges, origins = [v for kind, v in other.blocks if kind == "table"]
    assert [row[1] for row in ranges.rows] == ["12.375 LY"]
    assert all(row[1] == "These tonnes still qualify" for row in origins.rows)
    empty = replace(custom, mining_rules=replace(custom.mining_rules, acquisition_source_states=()))
    assert any(
        "no usable range" in v for kind, v in activities.mining_payment_question(empty, lang).blocks if kind == "p"
    )


def test_mineral_price_question_uses_loaded_cutoffs_and_measurements(settings):
    lang = i18n.lang("en")
    rules = load_rules()
    section = activities.mineral_price_question(rules, settings, lang)
    assert section.key == activities.MINERAL_PRICE_QUESTION
    text = "\n".join(value for kind, value in section.blocks if kind != "table")
    assert "3 d" in text and "30 d" in text and "bracket of at least 2" in text
    assert "15.0%" in text and rules.state_prices.measured in text and rules.price_decay.measured in text
    table = next(value for kind, value in section.blocks if kind == "table")
    assert ["7 d", "62.5%", "100.0%", "—"] in table.rows
    custom = replace(
        rules,
        state_prices=replace(rules.state_prices, sibling_min_bracket=1, min_age_hours=8.0, margin=1.08),
        price_decay=replace(rules.price_decay, levels={"boosted": [(12, 0.82, 15)]}),
    )
    section = activities.mineral_price_question(custom, replace(settings, market_max_age_hours=96.0), lang)
    text = "\n".join(value for kind, value in section.blocks if kind != "table")
    assert "4 d" in text and "8 h" in text and "8.0%" in text and "bracket of at least 1" in text
    assert next(value for kind, value in section.blocks if kind == "table").rows == [["12 h", "82.0%", "—", "—"]]
    unknown = activities.mineral_price_question(parse_rules({}), settings, lang)
    assert not any(kind == "table" for kind, _ in unknown.blocks)
    assert any("no measured prices" in value for _, value in unknown.blocks)


@pytest.mark.parametrize("interface", ["fr", "en"])
@pytest.mark.parametrize("game_terms", ["fr", "en"])
def test_glossary_reuses_the_same_help_in_each_interface_and_game_language(interface, game_terms):
    from emerit import i18n, terms
    from emerit.app import present

    lang = i18n.lang(interface)
    rules = load_rules()
    section = present.rules_glossary(rules, lang=lang, terms_code=game_terms, power="Arissa Lavigny-Duval")
    assert section.key == "rules-glossary"
    tables = [value for kind, value in section.blocks if kind == "table"]
    legend, columns, flags, jobs, *families = tables
    assert [row[0][0] for row in legend.rows] == ["★", "☆", "⌖"]
    assert [row[1] for row in legend.rows[:2]] == [lang.tr(present.LEGEND_SQUAD_TIP), lang.tr(present.LEGEND_PERSO_TIP)]
    assert "Arissa Lavigny-Duval" in legend.rows[2][0]
    assert ("25 %" if interface == "fr" else "25%") in legend.rows[2][1]
    assert len(families) == len(terms.families())
    helps = present.candidate_column_help(rules, lang=lang, terms_code=game_terms)
    assert columns.rows == [
        [lang.tr(title), helps[index]] for index, title in enumerate(present.CANDIDATE_COLUMNS) if title
    ]
    state_help = helps[present.COLUMN_INDEX["state"]]
    assert ("Observed Powerplay state" in state_help) is (interface == "en")
    assert ("Exploited" in state_help) is (game_terms == "en")
    assert ("Exploité" in state_help) is (game_terms == "fr")
    assert all([flag, lang.tr(text)] in flags.rows for flag, text in present.FLAG_HELP.items())
    assert all(
        [lang.tr(present.JOB_NAMES[key]), lang.tr(text)] in jobs.rows
        for key, text in present.JOB_HELP.items()
        if key in present.JOB_NAMES
    )
    assert set(present.TERM_FAMILY_LABELS) == set(terms.families())
    for family, table in zip(terms.families(), families, strict=True):
        assert len(table.rows) == len(terms.keys(family))
        assert [row[0] for row in table.rows] == sorted((row[0] for row in table.rows), key=terms.fold)
        for key in terms.keys(family):
            word = terms.term(family, key, game_terms)
            status = terms.tip(family, key, game_terms, translate=lang.tr).replace("\n", " · ") or lang.tr(
                terms.SHOWN_WORDS[(game_terms, terms.status(family, key, game_terms))]
            )
            assert [word, status] in table.rows
    bgs = families[terms.families().index("bgs_state")]
    blight = terms.term("bgs_state", "Blight", game_terms)
    assert any(
        row[0] == blight
        and lang.tr(terms.SHOWN_WORDS[(game_terms, terms.status("bgs_state", "Blight", game_terms))]) in row[1]
        for row in bgs.rows
    )
    pp = families[terms.families().index("pp_state")]
    assert any(row[0] == terms.term("pp_state", "Exploited", game_terms) and " · " in row[1] for row in pp.rows)


def test_glossary_explains_the_power_target_without_a_pledge_or_bonus():
    from emerit import i18n
    from emerit.app import present

    section = present.rules_glossary(load_rules(), lang=i18n.lang("en"), terms_code="en")
    legend = next(value for kind, value in section.blocks if kind == "table")
    title, meaning = legend.rows[2]
    assert "your power" in title.lower() and "system" in meaning
    assert "%" not in meaning
    html = sheet.render_html_doc(sheet.Document("Rules", "", [], [section]))
    assert """<span style="font-family:'Segoe UI Symbol'">⌖</span>""" in html


def document():
    first = sheet.Section("Same", key="rules-catalogue")
    first.p("alpha < beta")
    second = sheet.Section("Same", key="rules-activity-c3a9")
    second.p("gamma")
    return sheet.Document("Rules A & B", "", [], [first, second])


def test_snapshot_has_the_complete_manual_html_and_the_same_homonymous_sections(monkeypatch):
    monkeypatch.setitem(sheet.HTML_COLORS, "heading", "#2b5797")
    original = document()
    received = activities.RulesDocumentView.from_document(original)
    assert type(received) is activities.RulesDocumentView
    assert (received.title, received.html, received.sections) == ("Rules A & B", HTML, SECTIONS)
    assert activities.is_rules_document_view(received)
    original.name = "Replaced"
    original.sections[0].title = "Changed"
    original.sections[0].blocks.clear()
    original.sections.clear()
    assert (received.title, received.html, received.sections) == ("Rules A & B", HTML, SECTIONS)


def test_the_received_model_and_its_nested_pairs_are_immutable():
    received = activities.RulesDocumentView("Rules A & B", HTML, SECTIONS)
    with pytest.raises(FrozenInstanceError):
        received.title = "Changed"
    with pytest.raises(TypeError):
        received.sections[0] = ("another", "Changed")
    with pytest.raises(TypeError):
        received.sections[0][0] = "another"
    assert not hasattr(received, "__dict__")


@pytest.mark.parametrize(
    "field,value",
    [
        ("title", None),
        ("title", " "),
        ("html", False),
        ("html", "\n"),
        ("sections", None),
        ("sections", ()),
        ("sections", list(SECTIONS)),
        ("sections", (["valid", "Same"],)),
        ("sections", (("valid",),)),
        ("sections", (("valid", "Same", "extra"),)),
        ("sections", ((None, "Same"),)),
        ("sections", (("", "Same"),)),
        ("sections", (("Upper", "Same"),)),
        ("sections", (("bad_key", "Same"),)),
        ("sections", (("é", "Same"),)),
        ("sections", (("a b", "Same"),)),
        ("sections", (("a#b", "Same"),)),
        ("sections", (("a/b", "Same"),)),
        ("sections", (("1first", "Same"),)),
        ("sections", (("valid", None),)),
        ("sections", (("valid", " "),)),
        ("sections", (("valid", "First"), ("valid", "Second"))),
    ],
)
def test_constructor_and_consumer_predicate_refuse_malformed_nominal_bundles(field, value):
    values = {"title": "Rules A & B", "html": HTML, "sections": SECTIONS, field: value}
    with pytest.raises(ValueError, match="Invalid Rules document view"):
        activities.RulesDocumentView(**values)
    malformed = object.__new__(activities.RulesDocumentView)
    for name, item in values.items():
        object.__setattr__(malformed, name, item)
    assert activities.is_rules_document_view(malformed) is False


def test_missing_fields_foreign_shapes_and_subclasses_are_not_canonical():
    class Derived(activities.RulesDocumentView):
        pass

    class Text(str):
        pass

    values = {"title": "Rules A & B", "html": HTML, "sections": SECTIONS}
    assert not activities.is_rules_document_view(SimpleNamespace(**values))
    assert not activities.is_rules_document_view(object.__new__(activities.RulesDocumentView))
    with pytest.raises(ValueError):
        Derived(**values)
    with pytest.raises(ValueError):
        activities.RulesDocumentView(Text("Rules"), HTML, SECTIONS)


def test_snapshot_and_validation_acquire_no_file_sql_or_clock(monkeypatch):
    original = document()

    def forbidden(*args, **kwargs):
        raise AssertionError("An already owned document needs no external acquisition")

    with monkeypatch.context() as pure:
        for owner, name in (
            (builtins, "open"),
            (io, "open"),
            (Path, "open"),
            (Path, "resolve"),
            (Path, "stat"),
            (sqlite3, "connect"),
        ):
            pure.setattr(owner, name, forbidden)
        received = activities.RulesDocumentView.from_document(original)
        assert activities.is_rules_document_view(received)
        assert received.sections == SECTIONS


def test_the_pure_owner_imports_no_window_module_or_qt():
    source = Path(activities.__file__).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
            if node.module == "emerit":
                names += ["emerit." + item.name for item in node.names]
        else:
            continue
        assert not any(name.startswith(("emerit.app", "PySide", "PyQt")) for name in names)


@pytest.mark.parametrize("with_yields,with_handins", [(False, False), (True, False), (False, True), (True, True)])
def test_navigation_only_adds_owned_anchors_and_keeps_legacy_blocks_order_and_text(settings, with_yields, with_handins):
    rules = load_rules()
    rules = replace(
        rules,
        activities={
            "cartography": rules.activities["cartography"],
            "é": Activity(key="é"),
            "bounty_hunting": rules.activities["bounty_hunting"],
            "e\u0301": Activity(key="e\u0301"),
            "a/b": Activity(key="a/b"),
        },
    )
    calibration = score.Calibration(handin_rate_by_kind={"cartography": 5.0} if with_handins else {})
    ranges = {"bounty_hunting": (1.0, 2.0, 3.0, 2)} if with_yields else {}
    args = rules, settings, calibration, {}, ranges
    legacy = activities.rules_document(*args)
    assert activities.rules_document(*args, navigation=False) == legacy
    current = activities.rules_document(*args, navigation=True)
    expected = ["combat-rules"]
    if with_yields:
        expected.append("rules-yields")
    expected.append("rules-catalogue")
    if with_handins:
        expected.append("rules-handins")
    expected += [
        "rules-modifiers",
        "rules-activity-626f756e74795f68756e74696e67",
        "rules-activity-636172746f677261706879",
        "rules-activity-c3a9",
        "rules-activity-65cc81",
        "rules-activity-612f62",
    ]
    assert [section.key for section in current.sections] == expected
    assert [section.key for section in legacy.sections] == ["combat-rules"] + [""] * (len(expected) - 1)
    unchanged = replace(
        current,
        sections=[replace(new, key=old.key) for old, new in zip(legacy.sections, current.sections, strict=True)],
    )
    assert unchanged == legacy
    assert sheet.render_text(current) == sheet.render_text(legacy)
    received = activities.RulesDocumentView.from_document(current)
    assert received.sections == tuple(
        (key, section.title) for key, section in zip(expected, current.sections, strict=True)
    )
    without_new_anchors = received.html
    for key in expected[1:]:
        assert without_new_anchors.count(f'<a name="{key}"></a>') == 1
        without_new_anchors = without_new_anchors.replace(f'<a name="{key}"></a>', "")
    assert without_new_anchors == sheet.render_html_doc(legacy)


def test_duplicate_activity_id_is_rejected_without_silently_losing_a_section(settings):
    rules = replace(load_rules(), activities={"first": Activity(key="é"), "second": Activity(key="é")})
    owned = activities.rules_document(rules, settings, navigation=True)
    assert [section.key for section in owned.sections].count("rules-activity-c3a9") == 2
    with pytest.raises(ValueError):
        activities.RulesDocumentView.from_document(owned)


@pytest.mark.parametrize("interface", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_native_activity_conditions_follow_the_open_documents_language(settings, monkeypatch, interface, client):
    from emerit import terms
    from tests.test_activities_market_facts_p0 import sale

    rules = load_rules()
    lang = i18n.lang(interface, strict=True)
    other = i18n.lang("fr" if interface == "en" else "en", strict=True)
    monkeypatch.setattr(i18n, "interface", lambda: other)
    with terms.using(client):
        document = activities.rules_document(
            rules,
            settings,
            score.Calibration(market_sale_facts=(sale(),)),
            navigation=True,
            lang=lang,
            activity_links=True,
        )
    sections = {section.key: section for section in document.sections}
    for activity in rules.activities.values():
        section = sections[activities.activity_section_key(activity.key)]
        assert section.title == terms.term("activity", activity.key, client)
        table = next(block for kind, block in section.blocks if kind == "table")
        assert table.cell_anchors == {(0, 1): activities.payment_anchor(activity.key)}
        fields = {row[0]: row[1] for row in table.rows}
        assert lang.tr("Ce qu'il faut sur place") in fields
        if activity.key == "sell_mined_resources":
            expected = (
                "un anneau ou un gisement de surface, un marché"
                if interface == "fr"
                else "a ring or a surface deposit, a market"
            )
            assert fields[lang.tr("Ce qu'il faut sur place")] == expected
            assert expected in sheet.render_text(document, lang=lang)
            assert expected in sheet.render_html_doc(document, lang=lang)
        for field, actual in (
            ("detail", section.blocks[0][1]),
            ("note", fields.get(lang.tr("Conditions de lieu"))),
        ):
            source = getattr(activity, field)
            if source:
                expected = lang.pgettext(f"rules.activity.{activity.key}.{field}", source)
                assert actual == expected and "⟦" not in actual
                if interface == "en":
                    assert actual != source
    mining = sections[activities.activity_section_key("sell_mined_resources")].blocks[0][1]
    exobiology = sections[activities.activity_section_key("exobiology")].blocks[0][1]
    assert ("Only whole tonnes count" if interface == "en" else "tonne entière") in mining
    assert ("First Logged" if interface == "en" else "premier enregistrement") in exobiology
    rare = sections[activities.activity_section_key("sell_rare_goods")]
    details = [table for kind, table in rare.blocks if kind == "table"][-1]
    assert ("Sale reference: 1" if interface == "en" else "Référence de la vente : 1") in details.rows[0][1]


def test_native_activity_fields_preserve_writing_supplied_by_the_player(settings):
    rules = load_rules()
    original = rules.activities["bounty_hunting"]
    custom = replace(original, detail=rules.activities["exobiology"].detail, note="Conditions de lieu")
    section = activities._activity_section(
        custom, rules, settings, None, None, lang=i18n.lang("en", strict=True), activity_links=True
    )
    assert section.blocks[0] == ("p", custom.detail)
    assert ["Location conditions", "Conditions de lieu", "same source"] in section.blocks[1][1].rows


def test_navigation_keeps_one_market_grouping_and_every_native_source(settings, monkeypatch):
    from tests.test_activities_market_facts_p0 import sale

    samples = tuple(sale(i, commodity=f"synthetic_key_{i}", merits=i) for i in range(1, 8))
    original = activities.group_market_sales
    calls = []

    def grouped(values):
        calls.append(len(values))
        return original(values)

    monkeypatch.setattr(activities, "group_market_sales", grouped)
    owned = activities.rules_document(
        load_rules(), settings, score.Calibration(market_sale_facts=samples), navigation=True
    )
    received = activities.RulesDocumentView.from_document(owned)
    assert calls == [7]
    rare = next(section for section in owned.sections if section.key == "rules-activity-73656c6c5f726172655f676f6f6473")
    tables = [table for kind, table in rare.blocks if kind == "table"]
    assert len(tables) == 2 and len(tables[1].rows) == 7
    assert "Référence de la vente : 1" in received.html and "Référence de la vente : 7" in received.html


@pytest.fixture
def core_engine(settings, monkeypatch):
    from emerit import net
    from emerit.app.engine import AppEngine
    from emerit.storage import db, schema

    def forbidden(*args, **kwargs):
        raise AssertionError("No network in a synthetic local Rules acquisition")

    monkeypatch.setattr(net.HttpClient, "request", forbidden)
    settings = replace(settings, offline_mode=True, eddn_enabled=False, jobs_enabled=False, update_check=False)
    settings.data_dir.mkdir()
    connection = db.connect(settings.db_path)
    try:
        schema.initialize(connection)
    finally:
        connection.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    yield engine
    engine.stop()
    assert engine.stop_event.is_set() and engine._writes._thread is None


@pytest.mark.parametrize("mode", ["legacy", "ui"])
def test_real_engine_uses_one_acquisition_and_composition_and_closes_each_connection(core_engine, monkeypatch, mode):
    """An admitted ranking gives Rules a real reader for each source."""
    from contextlib import contextmanager

    from emerit.app import engine as owner
    from emerit.storage.ranking_origin import RankingOrigin
    from tests.test_destinations import _publish_synthetic_ranking, _store_destinations

    rows = _store_destinations(core_engine.settings)
    _publish_synthetic_ranking(core_engine, monkeypatch, [rows[0], rows[5]])
    connections, ranking_readers, calls = [], [], []
    original_read = core_engine._read
    original_open_reader = RankingOrigin.open_reader

    def tracked_read():
        connection = original_read()
        connections.append(connection)
        return connection

    @contextmanager
    def tracked_ranking_reader(origin):
        with original_open_reader(origin) as reader:
            ranking_readers.append(reader.connection)
            yield reader

    monkeypatch.setattr(core_engine, "_read", tracked_read)
    monkeypatch.setattr(RankingOrigin, "open_reader", tracked_ranking_reader)
    for module, name in (
        (owner.scoring, "calibrate"),
        (owner.views, "activity_ranges"),
        (activities, "rules_document"),
    ):
        original = getattr(module, name)

        def observed(*args, _original=original, _name=name, **kwargs):
            calls.append((_name, args, kwargs.copy()))
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, name, observed)
    result = core_engine.rules_view() if mode == "legacy" else core_engine.rules_document_for_ui()
    assert [name for name, _args, _kwargs in calls] == ["calibrate", "activity_ranges", "rules_document"]
    assert calls[-1][1][4] == {
        "sell_mined_resources": (4000.0, 4000.0, 4000.0, 1),
        "bounty_hunting": (500.0, 850.0, 1200.0, 2),
        "holoscreen_hacking": (1700.0, 1700.0, 1700.0, 1),
    }
    assert len(connections) == 2 and len(ranking_readers) == 1
    assert len({id(connection) for connection in [*connections, *ranking_readers]}) == 3
    for connection in [*connections, *ranking_readers]:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    if mode == "legacy":
        assert type(result) is str and 'name="rules-catalogue"' not in result
        assert calls[-1][2] == {} and "850" in result
    else:
        assert activities.is_rules_document_view(result)
        assert calls[-1][2] == {"navigation": True, "activity_links": True}
        assert result.sections[0] == ("combat-rules", "Combat : conditions et limites")
        assert 'name="rules-catalogue"' in result.html and "850" in result.html


@pytest.mark.parametrize("mode", ["legacy", "ui"])
def test_real_engine_without_admitted_ranking_composes_once_and_closes_each_connection(core_engine, monkeypatch, mode):
    from emerit.app import engine as owner

    connections, calls, composed_ranges = [], [], []
    read = core_engine._read

    def observed_read():
        connection = read()
        connections.append(connection)
        return connection

    monkeypatch.setattr(core_engine, "_read", observed_read)
    for module, name in (
        (owner.scoring, "calibrate"),
        (owner.views, "activity_ranges"),
        (activities, "rules_document"),
    ):
        original = getattr(module, name)

        def observed(*args, _original=original, _name=name, **kwargs):
            calls.append((_name, kwargs.copy()))
            if _name == "rules_document":
                composed_ranges.append(args[4])
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, name, observed)
    result = core_engine.rules_view() if mode == "legacy" else core_engine.rules_document_for_ui()
    assert [name for name, _kwargs in calls] == ["calibrate", "rules_document"]
    assert composed_ranges == [{}]
    assert len(connections) == 2
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    if mode == "legacy":
        assert type(result) is str and 'name="rules-catalogue"' not in result
        assert calls[-1][1] == {}
    else:
        assert activities.is_rules_document_view(result)
        assert calls[-1][1] == {"navigation": True, "activity_links": True}
        assert result.sections[0] == ("combat-rules", "Combat : conditions et limites")
        assert 'name="rules-catalogue"' in result.html
        assert all(key != "rules-yields" for key, _title in result.sections)


@pytest.mark.parametrize("mode", ["legacy", "ui"])
def test_calibration_error_keeps_the_legacy_fallback_and_closes_connections(core_engine, monkeypatch, mode):
    from emerit.app import engine as owner

    connections = []
    read = core_engine._read

    def observed_read():
        connection = read()
        connections.append(connection)
        return connection

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("Synthetic calibration unavailable")

    monkeypatch.setattr(core_engine, "_read", observed_read)
    monkeypatch.setattr(owner.scoring, "calibrate", unavailable)
    result = core_engine.rules_view() if mode == "legacy" else core_engine.rules_document_for_ui()
    assert len(connections) == 1
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    assert type(result) is str if mode == "legacy" else activities.is_rules_document_view(result)


@pytest.mark.parametrize("mode", ["legacy", "ui"])
@pytest.mark.parametrize("calibration_available", [True, False])
def test_current_admitted_ranges_reach_rules_even_when_calibration_fails(
    core_engine, monkeypatch, mode, calibration_available
):
    """The real ranking owner supplies ranges independently of calibration."""
    from contextlib import contextmanager

    from emerit.app import engine as owner
    from emerit.storage.ranking_origin import RankingOrigin
    from tests.test_destinations import _publish_synthetic_ranking, _store_destinations

    # Only the evaluator output is controlled: the actual producer, sealing,
    # ranking origin and freshness checks remain active.
    rows = _store_destinations(core_engine.settings)
    _publish_synthetic_ranking(core_engine, monkeypatch, [rows[0], rows[5]])
    connections, ranking_readers, compositions = [], [], []
    original_read = core_engine._read
    original_open_reader = RankingOrigin.open_reader
    original_document = activities.rules_document

    def tracked_read():
        connection = original_read()
        connections.append(connection)
        return connection

    @contextmanager
    def tracked_ranking_reader(origin):
        with original_open_reader(origin) as reader:
            ranking_readers.append(reader.connection)
            yield reader

    def tracked_document(*args, **kwargs):
        result = original_document(*args, **kwargs)
        compositions.append((args[4], result))
        return result

    def unavailable(*_args, **_kwargs):
        raise sqlite3.OperationalError("Synthetic calibration unavailable")

    monkeypatch.setattr(core_engine, "_read", tracked_read)
    monkeypatch.setattr(RankingOrigin, "open_reader", tracked_ranking_reader)
    monkeypatch.setattr(activities, "rules_document", tracked_document)
    if not calibration_available:
        monkeypatch.setattr(owner.scoring, "calibrate", unavailable)
    result = core_engine.rules_view() if mode == "legacy" else core_engine.rules_document_for_ui()

    assert len(compositions) == 1
    assert compositions[0][0] == {
        "sell_mined_resources": (4000.0, 4000.0, 4000.0, 1),
        "bounty_hunting": (500.0, 850.0, 1200.0, 2),
        "holoscreen_hacking": (1700.0, 1700.0, 1700.0, 1),
    }
    assert "850" in sheet.render_text(compositions[0][1])
    assert len(connections) == (2 if calibration_available else 1)
    assert len(ranking_readers) == 1
    for connection in [*connections, *ranking_readers]:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    if mode == "legacy":
        assert type(result) is str and "850" in result
    else:
        assert activities.is_rules_document_view(result)
        assert any(key == "rules-yields" for key, _title in result.sections)
        assert "850" in result.html


@pytest.mark.parametrize("mode", ["legacy", "ui"])
def test_rules_withhold_ranking_ranges_changed_during_read(core_engine, monkeypatch, mode):
    """A real external commit after the range read must fail final admission."""
    from contextlib import contextmanager

    from emerit.app import engine as owner
    from emerit.storage import db, repo
    from emerit.storage.ranking_origin import RankingOrigin
    from tests.test_destinations import _publish_synthetic_ranking, _store_destinations

    rows = _store_destinations(core_engine.settings)
    _publish_synthetic_ranking(core_engine, monkeypatch, [rows[0], rows[5]])
    readers, compositions = [], []
    original_open_reader = RankingOrigin.open_reader
    original_ranges = owner.views.activity_ranges
    original_document = activities.rules_document

    @contextmanager
    def tracked_ranking_reader(origin):
        with original_open_reader(origin) as reader:
            readers.append(reader.connection)
            yield reader

    def changed_after_range_read(connection):
        ranges = original_ranges(connection)
        assert ranges["bounty_hunting"] == (500.0, 850.0, 1200.0, 2)
        writer = db.connect(core_engine.settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            repo.set_meta(writer, "synthetic:rules-range-concurrent", "changed")
            writer.commit()
        finally:
            writer.close()
        return ranges

    def tracked_document(*args, **kwargs):
        result = original_document(*args, **kwargs)
        compositions.append((args[4], result))
        return result

    monkeypatch.setattr(RankingOrigin, "open_reader", tracked_ranking_reader)
    monkeypatch.setattr(owner.views, "activity_ranges", changed_after_range_read)
    monkeypatch.setattr(activities, "rules_document", tracked_document)
    result = core_engine.rules_view() if mode == "legacy" else core_engine.rules_document_for_ui()

    assert len(compositions) == 1 and compositions[0][0] == {}
    assert len(readers) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        readers[0].execute("SELECT 1")
    if mode == "legacy":
        assert type(result) is str and "850" not in result
    else:
        assert activities.is_rules_document_view(result)
        assert all(key != "rules-yields" for key, _title in result.sections)
        assert "850" not in result.html


@pytest.mark.parametrize("mode", ["legacy", "ui"])
def test_initial_sql_error_remains_an_error_in_both_engine_entries(core_engine, monkeypatch, mode):
    def unavailable():
        raise sqlite3.OperationalError("Synthetic opening failure")

    monkeypatch.setattr(core_engine, "_read", unavailable)
    with pytest.raises(sqlite3.OperationalError, match="Synthetic opening failure"):
        (core_engine.rules_view if mode == "legacy" else core_engine.rules_document_for_ui)()


def test_missing_database_stays_absent_and_the_ui_still_receives_a_document(settings):
    from emerit.app.engine import AppEngine

    settings = replace(settings, offline_mode=True, eddn_enabled=False, jobs_enabled=False, update_check=False)
    settings.data_dir.mkdir()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        assert not settings.db_path.exists()
        received = engine.rules_document_for_ui()
        assert activities.is_rules_document_view(received)
        assert sum(key == "rules-glossary" for key, _title in received.sections) == 1
        assert 'name="rules-glossary"' in received.html
        glossary = received.html.split('name="rules-glossary"', 1)[1]
        assert settings.power in glossary
        assert not settings.db_path.exists()
        assert [key for key, _title in received.sections][:3] == [
            "combat-rules",
            "rules-catalogue",
            "rules-modifiers",
        ]
    finally:
        engine.stop()
