# SPDX-License-Identifier: GPL-3.0-or-later
"""Task complements use captured language without changing their source facts or placement."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import candidates, checks, i18n, rank_prose, sheet, terms
from emerit.app import present
from emerit.rules import load_rules

CONTEXTS = [(ui, client) for ui in ("fr", "en") for client in ("fr", "en")]
BLOCKING = {
    "fr": "À confirmer sur place : ce point tient le statut « à confirmer sur place ».",
    "en": 'To confirm on site: this point holds the "to check on site" status.',
}
VERIFIED = {"fr": "Vérifié par toi", "en": "Verified by you"}
QUEUED = {
    "fr": "Une collecte de ce système est demandée (Spansh) : elle passe dès que sa tâche le permet.",
    "en": "A collection of this system is requested (Spansh): it runs as soon as its task allows.",
}
WHY = {
    "fr": {
        "off": "Collecte automatique coupée (hors ligne, ou enrichissement désactivé) : rien ne viendra seul pour ce système.",
        "done": "Emerit a déjà relu ce système sur Spansh pendant la session : la donnée n'y est pas.",
        "none": "Aucune collecte de ce système n'est en route.",
    },
    "en": {
        "off": "Automatic collection is off (offline, or enrichment disabled): nothing will come on its own for this system.",
        "done": "Emerit already reread this system from Spansh during the session: the data is not there.",
        "none": "No collection of this system is on its way.",
    },
}
GESTURES = {
    "fr": {
        "stations": ("Emerit les récupère à la prochaine collecte, ou amarre-toi ici", "amarre-toi ici"),
        "orders": (
            "Emerit les récupère à la prochaine collecte, ou amarre-toi à une station du système",
            "amarre-toi à une station du système",
        ),
        "ring_class": (
            "Emerit la récupère à la prochaine collecte, ou scanne l'anneau sur place",
            "scanne l'anneau sur place",
        ),
        "bodies": (
            "Emerit les récupère à la prochaine collecte, ou fais un scan FSS sur place",
            "fais un scan FSS sur place",
        ),
        "powerplay": (
            "Emerit le récupère à la prochaine collecte, ou saute dans le système",
            "saute dans le système : ton journal donne son état",
        ),
        "fallback": ("Emerit le récupère à la prochaine collecte", "à relever sur place"),
    },
    "en": {
        "stations": ("Emerit fetches them at the next collection, or dock here", "dock here"),
        "orders": (
            "Emerit fetches them at the next collection, or dock at a station in the system",
            "dock at a station in the system",
        ),
        "ring_class": ("Emerit fetches it at the next collection, or scan the ring on site", "scan the ring on site"),
        "bodies": ("Emerit fetches them at the next collection, or run an FSS scan on site", "run an FSS scan on site"),
        "powerplay": (
            "Emerit fetches it at the next collection, or jump into the system",
            "jump into the system: your journal gives its state",
        ),
        "fallback": ("Emerit fetches it at the next collection", "to note on site"),
    },
}
SCORE = {
    "fr": "chiffré dès qu'une activité cochée a un rendement connu ici ; pour le minage, un prix retenu (marché d'une station du système) et un débit (ta première session de minage ici)",
    "en": "priced as soon as a checked activity has a known yield here; for mining, a retained price (the market of a station in the system) and a rate (your first mining session here)",
}
GAPS = {
    "fr": {
        "rings": (
            "rings",
            "Anneaux : inconnus",
            "Emerit les récupère à la prochaine collecte, ou scanne le système sur place (FSS)",
            "scanne le système sur place (FSS)",
        ),
        "stations": (
            "stations",
            "Aucune station connue",
            "stations et pads : Emerit les récupère à la prochaine collecte, ou amarre-toi ici",
            "stations et pads : amarre-toi ici",
        ),
        "no_order": (
            "orders",
            "Aucun ordre exploitable connu : rien à retenir pour l'évaluation.",
            "marchés : Emerit les récupère à la prochaine collecte, ou amarre-toi à une station du système",
            "marchés : amarre-toi à une station du système",
        ),
        "no_buy_order": (
            "orders",
            "Aucun ordre d'achat connu ici pour ce qui est présent dans le système",
            "marchés : Emerit les récupère à la prochaine collecte, ou amarre-toi à une station du système",
            "marchés : amarre-toi à une station du système",
        ),
        "no_target": (
            "orders",
            "aucune option de vente utilisable connue dans ce système",
            "marchés : Emerit les récupère à la prochaine collecte, ou amarre-toi à une station du système",
            "marchés : amarre-toi à une station du système",
        ),
        "score": (
            "score",
            "pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit",
            SCORE["fr"],
            SCORE["fr"],
        ),
    },
    "en": {
        "rings": (
            "rings",
            "Rings: unknown",
            "Emerit fetches them at the next collection, or scan the system on site (FSS)",
            "scan the system on site (FSS)",
        ),
        "stations": (
            "stations",
            "No known station",
            "stations and pads: Emerit fetches them at the next collection, or dock here",
            "stations and pads: dock here",
        ),
        "no_order": (
            "orders",
            "No usable order known: nothing for the evaluation to retain.",
            "markets: Emerit fetches them at the next collection, or dock at a station in the system",
            "markets: dock at a station in the system",
        ),
        "no_buy_order": (
            "orders",
            "No buy order known here for what is present in the system",
            "markets: Emerit fetches them at the next collection, or dock at a station in the system",
            "markets: dock at a station in the system",
        ),
        "no_target": (
            "orders",
            "no usable sale option known in this system",
            "markets: Emerit fetches them at the next collection, or dock at a station in the system",
            "markets: dock at a station in the system",
        ),
        "score": (
            "score",
            "no score: it needs a retained price and a measured rate or a rate rule",
            SCORE["en"],
            SCORE["en"],
        ),
    },
}


@pytest.fixture(autouse=True)
def isolated_context():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


@pytest.fixture
def rules():
    return load_rules()


def context(ui, client):
    i18n.install("en" if ui == "fr" else "fr")
    terms.install("en" if client == "fr" else "fr")
    return i18n.lang(ui, strict=True)


def cargo_inputs():
    candidate = {
        "system_address": 34701,
        "status": "à vérifier",
        "merit_score": {"penalty": {"value": 0.5}},
        "evidence": {
            "ring_options": {
                "Opaque Ring": {
                    "options": [
                        {"commodity": "platinum", "usable": True, "merits_per_ton": 69.9},
                    ]
                }
            }
        },
    }
    plan = {
        "items": [
            {"commodity": "gallite", "best": {"merits": 1, "sellable": 2}},
            {"commodity": "indite", "best": {"merits": 0, "sellable": 1}},
        ]
    }
    return {"candidate": candidate, "sale_plan": plan}, {"hold": {"gallite": 2, "indite": 1}, "hold_known": True}


def ignore_text(ui, client):
    platinum = "Platine" if client == "fr" else "Platinum"
    if ui == "fr":
        return f"à ignorer : Gallite (2 t, 0 mérites/t), Indite (1 t, aucun gain en mérites estimé) ; référence {platinum} 35 mérites/t"
    return f"ignore: Gallite (2 t, 0 merits/t), Indite (1 t, no merit gain estimated); reference: {platinum} at 35 merits/t"


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("kind", ["stations", "orders", "ring_class", "bodies", "powerplay", "unknown", ""])
@pytest.mark.parametrize("way", ["queued", "off", "done", "none", "unrecognized"])
def test_whole_automatic_point_uses_captured_shells_without_inspecting_words(ui, client, kind, way):
    language = context(ui, client)
    point = checks.Point(
        "Opaque terminal (`emerit enrich`)", "foreign label", "Opaque detail", kind, True, ("secret-command",), True
    )
    before = deepcopy(point)
    waiting, onsite = GESTURES[ui].get(kind, GESTURES[ui]["fallback"])
    queued = way == "queued"
    tip = BLOCKING[ui] + "\n" + (QUEUED[ui] if queued else WHY[ui].get(way, WHY[ui]["none"]))
    expected = present.HereTask(
        "Foreign label",
        "…" if queued else "à faire",
        waiting if queued else onsite,
        "waiting" if queued else "todo",
        kind or "data",
        1,
        tip,
    )
    assert present._check_task(point, {"enrich": way}, lang=language) == expected
    assert point == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_manual_and_source_owned_points_keep_their_complete_source_metadata(ui, client):
    language = context(ui, client)
    with rank_prose.structured():
        owned = rank_prose.text("viser {0}", rank_prose.term("commodity", "platinum"))
    source = candidates.Candidate(
        system_address=34701,
        system_name="Opaque System",
        status="à vérifier",
        checklist=["Opaque terminal"],
        check_points=[checks.Point("Opaque terminal", "Opaque label", owned, "stations", False, ("ignored",), True)],
    )
    row = candidates.candidate_row(source, rank_prose.RankProseContext(language, client))
    point = checks.points(row)[0]
    word = "Platine" if client == "fr" else "Platinum"
    detail = ("viser " if ui == "fr" else "aim for ") + word
    assert point.detail == detail
    expected = present.HereTask("Opaque label", "à faire", detail, "todo", "stations", 1, BLOCKING[ui])
    assert present._check_task(point, {"enrich": "queued"}, lang=language) == expected
    assert rank_prose.is_owned(source.check_points[0].detail)
    opaque = replace(point, detail="Opaque & <detail>", label="foreign label")
    assert present._check_task(opaque, {"enrich": "off"}, lang=language) == replace(
        expected, label="Foreign label", detail="Opaque & <detail>"
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_whole_refinery_and_checks_before_after_fold_keep_unrelated_fields(rules, monkeypatch, ui, client):
    language = context(ui, client)
    guide, live = cargo_inputs()
    live["system_address"] = 34701
    guide["candidate"]["evidence"].update(
        {
            "check_points": [
                {"label": "stored prospect", "detail": "Opaque prospect", "kind": "prospect"},
                {"label": "stored station", "detail": "Opaque station", "kind": "stations", "automatic": True},
                {"label": "stored outside", "detail": "Opaque outside", "kind": "outside"},
            ],
            "verified_points": [{"label": "stored verification", "detail": "Opaque verified"}],
        }
    )
    action = present.GroundTaskAction(34701, "Opaque System", "Opaque Body")
    live_rows = [
        present.HereTask("Opaque live", "✓", "Opaque live detail", "done", "honk"),
        present.HereTask(
            "Opaque ground",
            "à faire",
            "Opaque ground detail",
            "todo",
            "prospect",
            2,
            "Original live tip",
            (action,),
            "Original notice",
        ),
    ]
    monkeypatch.setattr(present, "_live_tasks", lambda *args, **kwargs: deepcopy(live_rows))
    monkeypatch.setattr(present, "routine_items", lambda *args, **kwargs: [])
    before_fold = []
    original_fold = present._fold

    def receive_fold(tasks, **kwargs):
        before_fold.append(deepcopy(tasks))
        return original_fold(tasks, **kwargs)

    monkeypatch.setattr(present, "_fold", receive_fold)
    refinery = present.HereTask("Raffinerie", "✗", ignore_text(ui, client), "todo", "refinery")
    prospect = present.HereTask("Stored prospect", "à faire", "Opaque prospect", "todo", "prospect", 1, BLOCKING[ui])
    station = present.HereTask(
        "Stored station", "…", GESTURES[ui]["stations"][0], "waiting", "stations", 1, BLOCKING[ui] + "\n" + QUEUED[ui]
    )
    outside = present.HereTask("Stored outside", "à faire", "Opaque outside", "todo", "outside", 1, BLOCKING[ui])
    verified = present.HereTask("Stored verification", "✓", "Opaque verified", "done", "", 0, VERIFIED[ui])
    raw = [*live_rows, refinery, prospect, station, outside, verified]
    extra = ("Aussi : " if ui == "fr" else "Also: ") + "Opaque ground : Opaque ground detail"
    folded_prospect = replace(prospect, tip=BLOCKING[ui] + "\n" + extra, actions=(action,), notice="Original notice")
    expected = [live_rows[0], refinery, folded_prospect, station, outside, verified]
    before = deepcopy((guide, live))
    assert (
        present.here_tasks(guide, live, rules, collect={"enrich": "queued"}, lang=language, terms_code=client)
        == expected
    )
    assert before_fold == [raw]
    assert (guide, live) == before
    assert not any(char in refinery.detail for char in "\x0e\x0f\x1e\x1f")


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("reason", ["unknown_hold", "empty_hold", "no_plan", "no_reference", "above_threshold"])
def test_refinery_absence_preserves_the_whole_other_task_list(rules, monkeypatch, ui, client, reason):
    language = context(ui, client)
    guide, live = cargo_inputs()
    monkeypatch.setattr(present, "routine_items", lambda *args, **kwargs: [])
    guide["candidate"]["evidence"]["verified_points"] = [{"label": "opaque", "detail": "retained"}]
    if reason == "unknown_hold":
        live["hold_known"] = False
    elif reason == "empty_hold":
        live["hold"] = {}
    elif reason == "no_plan":
        guide["sale_plan"] = None
    elif reason == "no_reference":
        guide["candidate"]["evidence"]["ring_options"] = {}
    else:
        for item in guide["sale_plan"]["items"]:
            item["best"]["merits"] = 10000
    before = deepcopy((guide, live))
    assert present.here_tasks(guide, live, rules, lang=language, terms_code=client) == [
        present.HereTask("Opaque", "✓", "retained", "done", "", 0, VERIFIED[ui])
    ]
    assert (guide, live) == before


def gap_record(kind, phrases, gesture):
    return {"kind": kind, "phrase": phrases[0], "gesture": gesture, "phrases": phrases, "tip": "\n".join(phrases)}


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("automatic", [False, True])
def test_all_six_gap_rules_are_complete_and_unknown_keys_are_not_words(ui, client, automatic):
    language = context(ui, client)
    for key, (kind, phrase, waiting, onsite) in GAPS[ui].items():
        assert present._gap_rule(key, automatic, lang=language) == (kind, phrase, waiting if automatic else onsite)
    for key in ["unknown", "", "No known station", "Aucune station connue"]:
        assert present._gap_rule(key, automatic, lang=language) is None


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("way", ["queued", "off", "done", "none"])
@pytest.mark.parametrize("scored,excluded,observed", [(None, False, False), (0, False, True), (None, True, False)])
def test_whole_documents_and_merged_gaps_preserve_keys_metadata_and_distinct_score_guards(
    ui, client, way, scored, excluded, observed
):
    language = context(ui, client)
    keys = ["rings", "stations", "no_order", "no_buy_order", "no_target", "no_order", "score"]
    unknown = sheet.Gap("Opaque unknown gap", "foreign")
    score_gap = sheet.Gap("Opaque score", "score")
    blocks = [("p", sheet.Gap("Opaque " + key, key)) for key in keys[:-1]] + [
        ("p", score_gap),
        ("p", unknown),
        ("p", "Opaque plain text"),
    ]
    keep = sheet.Fact(
        "keep", "Opaque label", "Opaque value", strong=True, status_key="foreign", tone="warn", gap_key="foreign"
    )
    verdict = sheet.Fact("verdict", "Opaque verdict", "Opaque verdict value", strong=True)
    followed = sheet.Fact("followed", "Opaque followed", "Opaque followed value")
    potential = sheet.Fact("potential", "Opaque potential", "Opaque potential value", gap_key="score")
    source = sheet.Document(
        "Opaque source",
        "status",
        [sheet.Fact("status", "status", "remove"), keep],
        [
            sheet.Section("Drop section", [("p", "remove")], key="todo"),
            sheet.Section("Keep section", blocks, key="foreign"),
        ],
        kind="source",
    )
    synthesis = sheet.Document("Opaque synthesis", "status", [verdict, followed, potential, keep], [], kind="synthesis")
    candidate = {
        "merits_per_hour_est": scored,
        "status": "exclu" if excluded else "à vérifier",
        "reasons": ["Opaque exclusion"],
    }
    before = deepcopy((source, synthesis, candidate))
    unscored = scored is None and not excluded
    kept_blocks = ([] if unscored else [("p", score_gap)]) + [("p", unknown), ("p", "Opaque plain text")]
    expected_sheet = sheet.Document(
        "Opaque source", "", [keep], [sheet.Section("Keep section", kept_blocks, key="foreign")], kind="source"
    )
    expected_synthesis = sheet.Document(
        "Opaque synthesis", "", ([verdict, followed] if observed else []) + [keep], [], kind="synthesis"
    )
    rules = GAPS[ui]
    gesture_index = 2 if way == "queued" else 3
    expected_gaps = [
        gap_record("rings", [rules["rings"][1]], rules["rings"][gesture_index]),
        gap_record("stations", [rules["stations"][1]], rules["stations"][gesture_index]),
        gap_record(
            "orders",
            [rules[key][1] for key in ["no_order", "no_buy_order", "no_target"]],
            rules["no_order"][gesture_index],
        ),
        gap_record("score", ([rules["score"][1]] if unscored else []) + ["Opaque potential value"], SCORE[ui]),
    ]
    assert present.here_documents(source, synthesis, candidate, {"enrich": way}, observed=observed, lang=language) == {
        "sheet": expected_sheet,
        "synthesis": expected_synthesis,
        "gaps": expected_gaps,
    }
    assert (source, synthesis, candidate) == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_here_todo_whole_projection_keeps_source_values_and_folds_only_matching_gap(ui, client):
    language = context(ui, client)
    task = present.HereTask("Opaque task", "à faire", "Opaque detail", "todo", "stations", 1, BLOCKING[ui])
    station = gap_record("stations", [GAPS[ui]["stations"][1]], GAPS[ui]["stations"][2])
    other = gap_record("foreign", ["Opaque other gap"], "Opaque gesture")
    candidate = {"status": "exclu", "reasons": ["Opaque exclusion"]}
    if ui == "fr":
        titles = ["À faire par toi, sur place", "En attente de données (automatique)", "Fait"]
        who = "toi"
        tip = (
            "☐ à faire sur place\nÀ faire par toi, sur place.\n"
            + BLOCKING[ui]
            + "\nDans la fiche : Aucune station connue"
        )
        why = "Système écarté : rien à combler ici pour tes mérites."
    else:
        titles = ["For you to do, on site", "Waiting for data (automatic)", "Done"]
        who = "you"
        tip = "☐ to do on site\nFor you to do, on site.\n" + BLOCKING[ui] + "\nIn the sheet: No known station"
        why = "System ruled out: nothing to fill in here for your merits."
    expected = {
        "groups": [
            {
                "key": "todo",
                "title": titles[0],
                "count": 1,
                "tasks": [
                    {
                        "glyph": "☐",
                        "tone": "text",
                        "label": "Opaque task",
                        "detail": "Opaque detail",
                        "kind": "stations",
                        "who": who,
                        "tip": tip,
                    }
                ],
            },
            {"key": "waiting", "title": titles[1], "count": 0, "tasks": []},
            {"key": "done", "title": titles[2], "count": 0, "tasks": []},
        ],
        "empty": "",
        "gaps": [{**other, "gesture": "", "tip": "Opaque other gap\n" + why}],
    }
    before = deepcopy((task, station, other, candidate))
    assert present.here_todo([task], [station, other], candidate, lang=language) == expected
    assert (task, station, other, candidate) == before


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_legacy_calls_remain_positional_and_terms_only_is_inert(rules, monkeypatch, ui):
    i18n.install(ui)
    terms.install("fr")
    guide, live = cargo_inputs()
    guide["candidate"]["evidence"]["check_points"] = [{"label": "opaque", "detail": "source", "kind": "outside"}]
    guide["candidate"]["evidence"]["verified_points"] = [{"label": "verified", "detail": "source verified"}]
    calls = []
    original_check = present._check_task
    original_status = present.status_label

    def status(key):
        calls.append(("status", key))
        return original_status(key)

    def low(candidate, hold, plan, owner):
        calls.append(("low", owner is rules))
        return "Opaque old helper"

    def check(point, collect):
        calls.append(("check", collect))
        return original_check(point, collect)

    monkeypatch.setattr(present, "low_value_cargo", low)
    monkeypatch.setattr(present, "_check_task", check)
    monkeypatch.setattr(present, "status_label", status)
    monkeypatch.setattr(present, "routine_items", lambda guide, rules: [])
    expected = [
        present.HereTask("Raffinerie", "✗", "à ignorer : Opaque old helper", "todo", "refinery"),
        present.HereTask("Opaque", "à faire", "source", "todo", "outside", 1, BLOCKING[ui]),
        present.HereTask("Verified", "✓", "source verified", "done", "", 0, VERIFIED[ui]),
    ]
    assert present.here_tasks(guide, live, rules, terms_code="not-a-client") == expected
    assert calls == [("low", True), ("check", None), ("status", "à vérifier")]
    original_gap = present._gap_rule
    gap_calls = []

    def gap(key, automatic):
        gap_calls.append((key, automatic))
        return original_gap(key, automatic)

    monkeypatch.setattr(present, "_gap_rule", gap)
    doc = sheet.Document(
        "Opaque", "status", [], [sheet.Section("Opaque", [("p", sheet.Gap("source", "rings"))], key="foreign")]
    )
    assert present.here_documents(doc, None, {}, {"enrich": "off"}) == {
        "sheet": sheet.Document("Opaque", "", [], []),
        "synthesis": None,
        "gaps": [gap_record("rings", [GAPS[ui]["rings"][1]], GAPS[ui]["rings"][3])],
    }
    assert gap_calls == [("rings", False)]


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_refinery_client_fallback_is_the_captured_ui(rules, monkeypatch, ui):
    language = context(ui, ui)
    guide, live = cargo_inputs()
    monkeypatch.setattr(present, "routine_items", lambda *args, **kwargs: [])
    assert present.here_tasks(guide, live, rules, lang=language) == [
        present.HereTask("Raffinerie", "✗", ignore_text(ui, ui), "todo", "refinery")
    ]


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_absent_documents_and_missing_collection_do_not_invent_facts(ui, client):
    language = context(ui, client)
    assert present.here_documents(None, None, None, lang=language) == {"sheet": None, "synthesis": None, "gaps": []}
    point = checks.Point("opaque", "opaque", kind="stations", automatic=True)
    assert present._check_task(point, lang=language) == present.HereTask(
        "Opaque", "…", GESTURES[ui]["stations"][0], "waiting", "stations", 1, BLOCKING[ui] + "\n" + QUEUED[ui]
    )


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("structured_empty", [False, True])
def test_legacy_point_sources_are_not_reclassified_or_retranslated(rules, monkeypatch, ui, client, structured_empty):
    language = context(ui, client)
    evidence = {"verified": ["opaque verified (`command`)"]}
    if structured_empty:
        evidence.update(check_points=[], verified_points=[])
    guide = {"candidate": {"checklist": ["opaque stations (`emerit enrich`)"], "evidence": evidence}}
    monkeypatch.setattr(present, "routine_items", lambda *args, **kwargs: [])
    expected = (
        []
        if structured_empty
        else [
            present.HereTask("Opaque stations (`emerit enrich`)", "à faire", "", "todo", "", 1, BLOCKING[ui]),
            present.HereTask("Opaque verified (`command`)", "✓", "", "done", "", 0, VERIFIED[ui]),
        ]
    )
    assert present.here_tasks(guide, None, rules, lang=language, terms_code=client) == expected
