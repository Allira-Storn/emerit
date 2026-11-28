"""Complete constructed Strategy documents keep captured numbers and typed edge cases."""

from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from emerit import i18n, sheet, strategy, terms
from emerit.sheet import Document, Fact, Section, Table
from tests.test_powerplay_control_units_language import (
    expected_complement,
    expected_units,
    marker,
    packet,
)
from tests.test_strategy import NOW, RULES


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(strategy.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def rich_packet(*, bound=True):
    """Constructed unit inputs, never claimed as outputs from real observations."""
    data = packet(bound=bound)
    data.update(population=9007199254740993, distance_ly=-0.0, progress=0.25625, reinforcement=2500.5)
    data["reading"].update(margin=-123456.5, projected=9876543.5, undermining=9876543.5, erosion=1250.5)
    data["track"] = {"decoded": 1250, "recomputed": 2500, "clamped": 9876543, "unreadable": 1}
    data["windows"] = [
        {"hours": 6, "estimated": True, "undermining": 1250, "reinforcement": 2500, "pace": 1250, "projected": 2500},
        {"hours": 24, "estimated": False, "undermining": None, "reinforcement": 0, "pace": 0, "projected": -0.0001},
        {
            "hours": 72,
            "estimated": False,
            "undermining": -1234.5,
            "reinforcement": 1250.5,
            "pace": -1250,
            "projected": -1234.5,
        },
        {"hours": 1, "estimated": False, "undermining": 0, "reinforcement": None, "pace": None, "projected": 0},
    ]
    data["supporters"][0]["distance_ly"] = -0.1
    data["dependents"][0]["distance_ly"] = 1234.5
    data["conflict_progress"] = {"Zulu": 0.12345, "First": 1.005, "Alpha": 0.12345, "Zero": 0, "Negative": -1}
    data["factions"][0].update(influence=0.25625, delta_tick=0.00001, delta_week=-0.00001)
    other = deepcopy(data["factions"][0])
    other.update(
        faction="Other <&> faction", controlling=True, followed=False, influence=None, delta_tick=None, delta_week=0
    )
    data["factions"].append(other)
    return data


def expected_decoding(en):
    """Independent catalogue wording and literal numeric witnesses."""
    if en:
        return (
            "1,250 readings below the floor written as “wrapped” by the game, decoded and assessed; "
            "2,500 readings at the minimum value the game records, recomputed from the counters; "
            "9,876,543 readings at the minimum recorded value, with no reading available to recompute them: upper bounds; "
            "1 unreadable reading discarded (over 14 days)"
        )
    return (
        "1 250 relevés sous le plancher écrits « enroulés » par le jeu, décodés et jugés ; "
        "2 500 relevés écrits au plus bas que le jeu écrive, recalculés depuis les compteurs ; "
        "9 876 543 relevés au plus bas sans relevé pour les recalculer : des majorants ; "
        "1 relevé illisible écarté (sur 14 jours)"
    )


def expected_rich_document(ui, client, *, bound=True):
    """Build every expected unit from literals and inherited independent companions."""
    en = ui.code == "en"
    tr = ui.tr
    most = ("at most " if en else "au plus ") if bound else ""
    under = marker("effect", "undermining", client)
    reinforcement = marker("effect", "reinforcement", client)
    facts, companions = expected_complement(ui, client, current=True, erosion=1)
    facts = [facts[0]] + [
        Fact(
            "margin",
            tr("Marge"),
            f"{most}−123,456 CP ({most}25.6% of the band of 350,000)"
            if en
            else f"{most}−123 456 PC ({most}25,6 % de la bande de 350 000)",
        ),
        Fact(
            "at_tick",
            tr("Au tick"),
            f"{most}+9,876,544 CP if the current pace continues" if en else f"{most}+9 876 544 PC si le rythme tient",
        ),
        Fact(
            "counters",
            tr("Compteurs du cycle"),
            f"{reinforcement} 2,500, actual {under} 9,876,544, tick erosion 1,250"
            if en
            else f"{reinforcement} 2 500, {under} réelle 9 876 544, érosion du tick 1 250",
        ),
        Fact("reading", tr("Relevé"), "0 min ago" if en else "il y a 0 min"),
        Fact("decoding", tr("Décodage"), expected_decoding(en)),
        Fact("population", tr("Population"), "9,007,199,254,740,992" if en else "9 007 199 254 740 992"),
        Fact("distance", tr("Distance"), "-0 LY" if en else "-0 al"),
    ]
    _, recent, race = expected_units(ui, client, pace=1250, current=True, bound=bound, erosion=1, estimated=True)
    recent.blocks[0] = (
        "table",
        Table(
            recent.blocks[0][1].columns,
            [
                ["6 h *", "1,250", "2,500", f"1,250 CP/h of {under}", most + "+2,500"],
                ["24 h", "?", "0", f"0 CP/h of {reinforcement}", most + "−0"],
                ["72 h", "-1,234", "1,250", f"1,250 CP/h of {reinforcement}", most + "−1,234"],
                ["1 h", "0", "?", "?", most + "0"],
            ]
            if en
            else [
                ["6 h *", "1 250", "2 500", f"1 250 PC/h de {under}", most + "+2 500"],
                ["24 h", "?", "0", f"0 PC/h de {reinforcement}", most + "−0"],
                ["72 h", "-1 234", "1 250", f"1 250 PC/h de {reinforcement}", most + "−1 234"],
                ["1 h", "0", "?", "?", most + "0"],
            ],
            numeric=frozenset({1, 2, 4}),
        ),
    )
    recent.blocks[2] = (
        "note",
        f"Tick erosion: 1,250 CP added to the {under} counter in one block at the tick, "
        f"excluded from {under} and all pace calculations: this is not enemy action."
        if en
        else f"Érosion du tick : 1 250 PC inscrits d'un bloc au compteur de {under} au tick, "
        f"retirés de {under} et de tout rythme : ce n'est pas une action ennemie.",
    )
    race.blocks[0] = (
        "table",
        Table(
            race.blocks[0][1].columns,
            [["First", "100%", "120,600"], ["Zulu", "12%", "14,814"], ["Alpha", "12%", "14,814"]]
            if en
            else [["First", "100 %", "120 600"], ["Zulu", "12 %", "14 814"], ["Alpha", "12 %", "14 814"]],
            numeric=frozenset({1, 2}),
        ),
    )
    supports = Section(
        tr("Soutiens"),
        [
            ("p", tr("Soutenu par : {0}").format("Opaque support (-0 LY)" if en else "Opaque support (-0 al)")),
            (
                "p",
                tr("Seul soutien de : {0}").format(
                    "Opaque dependent (1234 LY)" if en else "Opaque dependent (1234 al)"
                ),
            ),
        ],
        key="supports",
    )
    factions = Section(
        tr("Factions"),
        [
            (
                "table",
                Table(
                    tuple(
                        tr(x)
                        for x in (
                            "Faction",
                            "Allégeance",
                            "Gouvernement",
                            "Influence",
                            "Dernier tick",
                            "7 jours",
                            "États",
                            "En attente",
                        )
                    ),
                    [
                        [
                            "Opaque faction",
                            marker("allegiance", "Federation", client),
                            marker("government", "Democracy", client),
                            "25.6%" if en else "25,6 %",
                            "+0.0 inf. pts" if en else "+0,0 pt infl.",
                            "−0.0 inf. pts" if en else "−0,0 pt infl.",
                            tr("aucun état"),
                            "-",
                        ],
                        [
                            "Other <&> faction" + tr(" (contrôle)"),
                            marker("allegiance", "Federation", client),
                            marker("government", "Democracy", client),
                            "?",
                            "-",
                            "0.0 inf. pts" if en else "0,0 pt infl.",
                            tr("aucun état"),
                            "-",
                        ],
                    ],
                    numeric=frozenset({3, 4, 5}),
                    highlight=frozenset({0}),
                ),
            )
        ],
        key="factions",
    )
    return Document(
        "Opaque <system>",
        "",
        facts,
        companions[:2] + [recent, companions[2], supports, race, factions, companions[-1]],
        kind="strategy",
    )


def assert_complete(data, expected, ui, client):
    before = deepcopy(data)
    globals_before = i18n.current(), terms.current()
    actual = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    assert actual == expected and asdict(actual) == asdict(expected)
    assert sheet.render_text(actual, lang=ui) == sheet.render_text(expected, lang=ui)
    assert sheet.render_html_doc(actual, lang=ui) == sheet.render_html_doc(expected, lang=ui)
    assert sheet.TERM_OPEN not in sheet.render_text(actual, lang=ui)
    assert sheet.TERM_OPEN not in sheet.render_html_doc(actual, lang=ui)
    assert data == before and (i18n.current(), terms.current()) == globals_before
    return actual


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize("bound", [False, True])
def test_complete_numeric_document_under_opposite_globals(ui_code, client, bound):
    ui = i18n.lang(ui_code, strict=True)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    assert_complete(rich_packet(bound=bound), expected_rich_document(ui, client, bound=bound), ui, client)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", [None, ""])
def test_missing_client_keeps_captured_ui_fallback(ui_code, client):
    ui = i18n.lang(ui_code, strict=True)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if ui_code == "fr" else "fr")
    assert_complete(rich_packet(), expected_rich_document(ui, ui_code), ui, client)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("missing", ["absent", None, {}])
def test_recent_projection_without_reading_keeps_whole_document(ui_code, missing):
    ui = i18n.lang(ui_code, strict=True)
    client = "en" if ui_code == "fr" else "fr"
    data = rich_packet(bound=False)
    if missing == "absent":
        del data["reading"]
    else:
        data["reading"] = missing
    expected = expected_rich_document(ui, client, bound=False)
    expected.facts = [f for f in expected.facts if f.key not in {"margin", "at_tick", "counters", "reading"}]
    next(s for s in expected.sections if s.key == "recent").blocks.pop()
    assert_complete(data, expected, ui, client)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_tiny_signed_values_use_distinct_existing_rounding_policies(ui_code):
    ui = i18n.lang(ui_code, strict=True)
    client = "en" if ui_code == "fr" else "fr"
    data = rich_packet(bound=False)
    data["reading"].update(margin=-0.0001, projected=0)
    data["progress"] = -0.000001
    expected = expected_rich_document(ui, client, bound=False)
    values = {
        "margin": "−0 CP (0.0% of the band of 350,000)" if ui_code == "en" else "−0 PC (0,0 % de la bande de 350 000)",
        "at_tick": "0 CP if the current pace continues" if ui_code == "en" else "0 PC si le rythme tient",
    }
    expected.facts = [replace(f, value=values[f.key]) if f.key in values else f for f in expected.facts]
    assert_complete(data, expected, ui, client)


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_unknown_and_omitted_units_do_not_become_zero(ui_code):
    ui = i18n.lang(ui_code, strict=True)
    en = ui_code == "en"
    client = "fr" if en else "en"
    data = rich_packet(bound=False)
    data.update(
        population=None, progress=None, reinforcement=None, factions=[], conflict_progress={"Zero": 0, "Negative": -1}
    )
    data["reading"].update(margin=0, projected=0, band=None, undermining=None, erosion=None)
    data["track"] = {"decoded": True, "recomputed": 1.5, "clamped": "1", "unreadable": 0}
    data["windows"] = [
        {"hours": 6, "estimated": False, "undermining": None, "reinforcement": 0, "pace": None, "projected": 0}
    ]
    expected = expected_rich_document(ui, client, bound=False)
    expected.facts = [f for f in expected.facts if f.key not in {"population", "decoding"}]
    under, reinforce = marker("effect", "undermining", client), marker("effect", "reinforcement", client)
    values = {
        "margin": "0 CP (? of the band of ?)" if en else "0 PC (? de la bande de ?)",
        "at_tick": "0 CP if the current pace continues" if en else "0 PC si le rythme tient",
        "counters": f"{reinforce} ?, actual {under} ?, tick erosion ?"
        if en
        else f"{reinforce} ?, {under} réelle ?, érosion du tick ?",
    }
    expected.facts = [replace(f, value=values[f.key]) if f.key in values else f for f in expected.facts]
    expected.sections = [s for s in expected.sections if s.key not in {"race", "factions"}]
    recent = next(s for s in expected.sections if s.key == "recent")
    recent.blocks = [
        ("table", Table(recent.blocks[0][1].columns, [["6 h", "?", "0", "?", "0"]], numeric=frozenset({1, 2, 4})))
    ]
    assert_complete(data, expected, ui, client)


@pytest.mark.parametrize("client", [None, "fr", "en", ""])
def test_rich_none_and_terms_only_keep_the_complete_canonical_document(client):
    i18n.install("en")
    terms.install("en")
    data = rich_packet()
    before = deepcopy(data)
    canonical = strategy.detail_document(data, RULES, NOW)
    actual = strategy.detail_document(data, RULES, NOW, lang=None, terms_code=client)
    assert actual == canonical and asdict(actual) == asdict(canonical)
    assert sheet.render_text(actual) == sheet.render_text(canonical)
    assert sheet.render_html_doc(actual) == sheet.render_html_doc(canonical)
    facts = {f.key: f.value for f in actual.facts}
    assert facts["margin"] == "au plus −123 456 pts (au plus 25,6 % de la bande de 350 000)"
    assert facts["population"] == "9 007 199 254 740 992"
    assert next(s for s in actual.sections if s.key == "factions").blocks[0][1].rows[0][4:6] == [
        "+0,0 pt infl.",
        "−0,0 pt infl.",
    ]
    assert data == before


@pytest.mark.parametrize("ui_code", [None, "en"])
@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        (("population",), "invalid", ValueError),
        (("reading", "margin"), None, TypeError),
        (("reading", "band"), object(), TypeError),
        (("progress",), "invalid", TypeError),
        (("windows", 0, "undermining"), float("inf"), OverflowError),
        (("factions", 0, "influence"), "invalid", TypeError),
        (("factions", 0, "delta_week"), object(), TypeError),
    ],
)
def test_invalid_numeric_inputs_keep_existing_exception_types(ui_code, path, value, error):
    data = rich_packet()
    destination = data
    for key in path[:-1]:
        destination = destination[key]
    destination[path[-1]] = value
    ui = None if ui_code is None else i18n.lang(ui_code, strict=True)
    with pytest.raises(error):
        strategy.detail_document(data, RULES, NOW, lang=ui, terms_code="fr")
