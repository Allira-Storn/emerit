"""Whole Powerplay units and their unchanged neighbours under captured languages."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest

from emerit import i18n, sheet, strategy, terms
from emerit.sheet import Document, Fact, Section, Table
from tests.test_strategy import NOW, RULES


@pytest.fixture(autouse=True)
def isolated_languages():
    assert Path(strategy.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    old = i18n.current(), terms.current()
    yield
    i18n.install(old[0])
    terms.install(old[1])


def marker(family, key, client):
    """Encode an expected term independently of the document composer."""
    word = terms.term(family, key, client)
    canonical = terms.canonical(family, key)
    assert canonical is not None
    return f"\x0e{family}\x1f{canonical}\x1f{client}\x1e{word}\x0f"


def packet(pace=12, *, current=True, bound=False, erosion=1, estimated=True):
    return {
        "name": "Opaque <system>",
        "state": "Stronghold",
        "population": 0,
        "distance_ly": 0,
        "progress": 0.25,
        "reading": {
            "margin": -1250,
            "band": 350000,
            "current": current,
            "pace": pace,
            "projected": 2500,
            "age_hours": 0,
            "undermining": 12,
            "erosion": erosion,
            "bound": bound,
        },
        "reinforcement": 0,
        "windows": [
            {
                "hours": 6,
                "estimated": estimated,
                "undermining": 12,
                "reinforcement": 0,
                "pace": pace,
                "projected": 2500,
            }
        ],
        "cycles": [{"cycle": 7, "power": None, "undermining": 12, "erosion": None, "reinforcement": 0}],
        "supporters": [{"name": "Opaque support", "distance_ly": 0}],
        "dependents": [{"name": "Opaque dependent", "distance_ly": 20}],
        # Equal progress must keep insertion order, including non-alphabetical names.
        "conflict_progress": {"Zulu": 0.5, "First": 1, "Alpha": 0.5, "Zero": 0, "Negative": -0.5},
        "cards": [
            {
                "key": "opaque",
                "severity": "",
                "headline": "Opaque headline",
                "metrics": [("opaque", "Opaque label", "7 pts and 3 merits")],
                "reasons": [],
                "actions": [],
                "warnings": [],
            }
        ],
        "factions": [
            {
                "faction": "Opaque faction",
                "allegiance": "Federation",
                "government": "Democracy",
                "influence": 0.25,
                "delta_tick": 0.031,
                "delta_week": None,
                "active": [],
                "pending": [],
                "controlling": False,
                "followed": True,
            }
        ],
        "conflicts": [
            {
                "war_type": "war",
                "status": "active",
                "faction1": "Opaque faction",
                "faction2": "Opaque rival",
                "won_days1": 0,
                "won_days2": 1,
                "stake1": None,
                "stake2": "Opaque stake",
            }
        ],
    }


def expected_units(ui, client, *, pace, current, bound, erosion, estimated):
    """Independent complete units: literal shells and fixed numeric witnesses."""
    en = ui.code == "en"
    most = ("at most " if en else "au plus ") if bound else ""
    facts = [
        Fact(
            "margin",
            "Margin" if en else "Marge",
            (
                f"{most}−1,250 CP ({most}25.0% of the band of 350,000)"
                if en
                else f"{most}−1 250 PC ({most}25,0 % de la bande de 350 000)"
            ),
        )
    ]
    if current and pace is not None:
        facts.append(
            Fact(
                "at_tick",
                "At the tick" if en else "Au tick",
                f"{most}+2,500 CP if the current pace continues" if en else f"{most}+2 500 PC si le rythme tient",
            )
        )
    under = terms.term("effect", "undermining", client)
    reinforce = terms.term("effect", "reinforcement", client)
    effect = marker("effect", "undermining" if pace is not None and pace > 0 else "reinforcement", client)
    # The finite numeric witnesses avoid calling the product's formatters.
    amount = {0: "0", 12: "12", -12: "12", 1250: "1,250" if en else "1 250", None: "?"}[pace]
    rhythm = "?" if pace is None else (f"{amount} CP/h of {effect}" if en else f"{amount} PC/h de {effect}")
    recent = Section(
        f"Recent {under} and {reinforce}" if en else f"{under} et {reinforce} récents",
        [
            (
                "table",
                Table(
                    (
                        ("Window", f"Actual {under}", reinforce, "Net pace", "At the tick")
                        if en
                        else ("Fenêtre", f"{under} réelle", reinforce, "Rythme net", "Au tick")
                    ),
                    [
                        [
                            "6 h *" if estimated else "6 h",
                            "12",
                            "0",
                            rhythm,
                            most + ("+2,500" if en else "+2 500"),
                        ]
                    ],
                    numeric=frozenset({1, 2, 4}),
                ),
            )
        ],
        key="recent",
    )
    if estimated:
        recent.note(
            "* estimated start of the window: interpolated between the two surrounding readings, or between"
            " the tick and the first reading of the cycle."
            if en
            else "* début de fenêtre estimé : interpolé entre les deux relevés qui l'encadrent, ou entre"
            " le tick et le premier relevé du cycle."
        )
    if erosion:
        marked = marker("effect", "undermining", client)
        recent.note(
            f"Tick erosion: {erosion} CP added to the {marked} counter in one block at the tick,"
            f" excluded from {marked} and all pace calculations: this is not enemy action."
            if en
            else f"Érosion du tick : {erosion} PC inscrits d'un bloc au compteur de {marked} au tick,"
            f" retirés de {marked} et de tout rythme : ce n'est pas une action ennemie."
        )
    acquisition = terms.term("effect", "acquisition", client)
    acquisition_mark = marker("effect", "acquisition", client)
    race = Section(
        f"Race: {acquisition}" if en else f"Course : {acquisition}",
        [
            (
                "table",
                Table(
                    ("Power", "Progress", "CP") if en else ("Puissance", "Progression", "PC"),
                    (
                        [["First", "100%", "120,000"], ["Zulu", "50%", "60,000"], ["Alpha", "50%", "60,000"]]
                        if en
                        else [["First", "100 %", "120 000"], ["Zulu", "50 %", "60 000"], ["Alpha", "50 %", "60 000"]]
                    ),
                    numeric=frozenset({1, 2}),
                ),
            ),
            (
                "note",
                f"Conflict at 36,000 CP, {acquisition_mark} at 120,000 CP: on Thursday, the highest"
                " score above the threshold wins."
                if en
                else f"Conflit à 36 000 PC, {acquisition_mark} à 120 000 PC : au jeudi, le plus haut"
                " score au-delà du seuil l'emporte.",
            ),
        ],
        key="race",
    )
    return facts, recent, race


def expected_complement(ui, client, *, current, erosion):
    """Parent shapes in the same UI/client context, without altered units."""
    tr = ui.tr
    under = marker("effect", "undermining", client)
    reinforce = marker("effect", "reinforcement", client)
    facts = [Fact("powerplay", "Powerplay", marker("pp_state", "Stronghold", client))]
    if current:
        facts.append(
            Fact(
                "counters",
                tr("Compteurs du cycle"),
                tr("{0} {1}, {2} réelle {3}, érosion du tick {4}").format(reinforce, "0", under, "12", str(erosion)),
            )
        )
    when = "0 min ago" if ui.code == "en" else "il y a 0 min"
    if not current:
        when += " (" + tr("cycle précédent") + ")"
    facts.extend(
        [
            Fact("reading", tr("Relevé"), when),
            Fact("population", tr("Population"), "0"),
            Fact("distance", tr("Distance"), "0 LY" if ui.code == "en" else "0 al"),
        ]
    )
    sections = [
        Section("Opaque headline — ", key="card:opaque"),
        Section(
            tr("Chiffres : {0}").format("Opaque headline"),
            [("table", Table((tr("Chiffre"), tr("Valeur")), [["Opaque label", "7 pts and 3 merits"]]))],
            key="metrics:opaque",
        ),
        Section(
            tr("Cycles précédents (dernier relevé de chacun)"),
            [
                (
                    "table",
                    Table(
                        (
                            tr("Cycle"),
                            tr("Puissance"),
                            tr("{0} réelle").format(terms.term("effect", "undermining", client)),
                            tr("Érosion du tick"),
                            terms.term("effect", "reinforcement", client),
                        ),
                        [["7", "?", "12", "0", "0"]],
                        numeric=frozenset({2, 3, 4}),
                    ),
                )
            ],
            key="past_cycles",
        ),
        Section(
            tr("Soutiens"),
            [
                (
                    "p",
                    tr("Soutenu par : {0}").format(
                        "Opaque support (0 LY)" if ui.code == "en" else "Opaque support (0 al)"
                    ),
                ),
                (
                    "p",
                    tr("Seul soutien de : {0}").format(
                        "Opaque dependent (20 LY)" if ui.code == "en" else "Opaque dependent (20 al)"
                    ),
                ),
            ],
            key="supports",
        ),
        Section(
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
                                "25.0%" if ui.code == "en" else "25,0 %",
                                "+3.1 inf. pts" if ui.code == "en" else "+3,1 pt infl.",
                                "-",
                                tr("aucun état"),
                                "-",
                            ]
                        ],
                        numeric=frozenset({3, 4, 5}),
                        highlight=frozenset({0}),
                    ),
                )
            ],
            key="factions",
        ),
        Section(
            tr("Conflits"),
            [
                (
                    "table",
                    Table(
                        tuple(tr(x) for x in ("Type", "Statut", "Camp 1", "Jours", "Camp 2", "Enjeux")),
                        [
                            [
                                marker("war_type", "war", client),
                                ui.pgettext("conflit", "en cours"),
                                "Opaque faction",
                                "0–1",
                                "Opaque rival",
                                "Opaque stake",
                            ]
                        ],
                    ),
                )
            ],
            key="conflicts",
        ),
    ]
    return facts, sections


CASES = [
    (12, True, False, 1, True),
    (-12, True, False, 2, False),
    (0, True, False, 0, False),
    (None, True, False, 0, False),
    (1250, True, True, 1, True),
    (12, False, True, 0, False),
]


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize(("pace", "current", "bound", "erosion", "estimated"), CASES)
def test_whole_units_and_parent_complement(ui_code, client, pace, current, bound, erosion, estimated):
    ui = i18n.lang(ui_code, strict=True)
    i18n.install("fr" if ui_code == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    globals_before = i18n.current(), terms.current()
    assert (RULES.control.conflict_threshold, RULES.control.acquisition_threshold) == (36000, 120000)
    data = packet(pace, current=current, bound=bound, erosion=erosion, estimated=estimated)
    before = deepcopy(data)
    document = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    units, recent, race = expected_units(
        ui, client, pace=pace, current=current, bound=bound, erosion=erosion, estimated=estimated
    )
    parent_facts, parent_sections = expected_complement(ui, client, current=current, erosion=erosion)
    assert [f for f in document.facts if f.key in {"margin", "at_tick"}] == units
    assert [s for s in document.sections if s.key in {"recent", "race"}] == [recent, race]
    assert [f for f in document.facts if f.key not in {"margin", "at_tick"}] == parent_facts
    assert [s for s in document.sections if s.key not in {"recent", "race"}] == parent_sections
    expected = Document(
        data["name"],
        "",
        parent_facts[:1] + units + parent_facts[1:],
        parent_sections[:2] + [recent] + parent_sections[2:4] + [race] + parent_sections[4:],
        kind="strategy",
    )
    assert document == expected and asdict(document) == asdict(expected)
    assert all(type(f.label) is str and type(f.value) is str for f in document.facts)
    assert sheet.render_text(document, lang=ui) == sheet.render_text(expected, lang=ui)
    assert sheet.render_html_doc(document, lang=ui) == sheet.render_html_doc(expected, lang=ui)
    assert sheet.TERM_OPEN not in sheet.render_text(document, lang=ui)
    assert sheet.TERM_OPEN not in sheet.render_html_doc(document, lang=ui)
    for section in (recent, race):
        for kind, payload in section.blocks:
            if kind == "note":
                assert sheet.term_tips(payload, lang=ui) == sheet.term_tips(
                    next(s for s in document.sections if s.key == section.key).blocks[
                        section.blocks.index((kind, payload))
                    ][1],
                    lang=ui,
                )
    assert data == before and (i18n.current(), terms.current()) == globals_before


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_zero_projection_is_a_complete_fact_and_not_an_unknown(ui_code, client):
    ui = i18n.lang(ui_code, strict=True)
    i18n.install("fr" if ui_code == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    data = packet(0, estimated=False, erosion=0)
    data["reading"].update(margin=0, projected=0)
    data["windows"][0]["projected"] = 0
    data["progress"] = None
    document = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    assert [f for f in document.facts if f.key in {"margin", "at_tick"}] == [
        Fact(
            "margin",
            "Margin" if ui_code == "en" else "Marge",
            "0 CP (? of the band of 350,000)" if ui_code == "en" else "0 PC (? de la bande de 350 000)",
        ),
        Fact(
            "at_tick",
            "At the tick" if ui_code == "en" else "Au tick",
            "0 CP if the current pace continues" if ui_code == "en" else "0 PC si le rythme tient",
        ),
    ]
    _, expected_recent, _ = expected_units(ui, client, pace=0, current=True, bound=False, erosion=0, estimated=False)
    expected_recent.blocks[0][1].rows[0][4] = "0"
    assert next(s for s in document.sections if s.key == "recent") == expected_recent


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_missing_client_uses_captured_ui(ui_code):
    ui = i18n.lang(ui_code, strict=True)
    terms.install("en" if ui_code == "fr" else "fr")
    assert strategy.detail_document(packet(), RULES, NOW, lang=ui) == strategy.detail_document(
        packet(), RULES, NOW, lang=ui, terms_code=ui_code
    )


@pytest.mark.parametrize("client", ["fr", "en"])
def test_none_and_terms_only_keep_the_complete_canonical_document(client):
    i18n.install("en")
    terms.install(client)
    data = packet()
    default = strategy.detail_document(data, RULES, NOW)
    explicit_none = strategy.detail_document(data, RULES, NOW, lang=None, terms_code=client)
    assert default == explicit_none
    assert sheet.render_text(default) == sheet.render_text(explicit_none)
    assert sheet.render_html_doc(default) == sheet.render_html_doc(explicit_none)
    assert [f for f in default.facts if f.key in {"margin", "at_tick"}] == [
        Fact("margin", "Marge", "−1 250 pts (25,0 % de la bande de 350 000)"),
        Fact("at_tick", "Au tick", "+2 500 pts si le rythme tient"),
    ]
    recent = next(s for s in default.sections if s.key == "recent")
    assert recent == Section(
        "Déstabilisation et renforcement récents",
        [
            (
                "table",
                Table(
                    ("Fenêtre", "Déstabilisation réelle", "Renforcement", "Rythme net", "Au tick"),
                    [["6 h *", "12", "0", "12 pts/h de déstabilisation", "+2 500"]],
                    numeric=frozenset({1, 2, 4}),
                ),
            ),
            (
                "note",
                "* début de fenêtre estimé : interpolé entre les deux relevés qui l'encadrent, ou entre le tick"
                " et le premier relevé du cycle.",
            ),
            (
                "note",
                "Érosion du tick : 1 pts inscrits d'un bloc au compteur de déstabilisation au tick, retirés"
                " de la déstabilisation et de tout rythme : ce n'est pas une déstabilisation ennemie.",
            ),
        ],
        key="recent",
    )
    race = next(s for s in default.sections if s.key == "race")
    assert race == Section(
        "Course d'acquisition",
        [
            (
                "table",
                Table(
                    ("Puissance", "Progression", "Points"),
                    [["First", "100 %", "120 000"], ["Zulu", "50 %", "60 000"], ["Alpha", "50 %", "60 000"]],
                    numeric=frozenset({1, 2}),
                ),
            ),
            (
                "note",
                "Conflit à 36 000 pts, acquisition à 120 000 pts : au jeudi, le plus haut score au-delà"
                " du seuil l'emporte.",
            ),
        ],
        key="race",
    )


@pytest.mark.parametrize("ui_code", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_absent_reading_windows_and_nonpositive_race_keep_the_parent_complement(ui_code, client):
    ui = i18n.lang(ui_code, strict=True)
    i18n.install("en" if ui_code == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    data = packet()
    data.update(reading=None, windows=[], conflict_progress={"Zero": 0, "Negative": -1})
    document = strategy.detail_document(data, RULES, NOW, lang=ui, terms_code=client)
    parent_facts, parent_sections = expected_complement(ui, client, current=False, erosion=0)
    expected = Document(
        data["name"], "", [f for f in parent_facts if f.key != "reading"], parent_sections, kind="strategy"
    )
    assert document == expected
