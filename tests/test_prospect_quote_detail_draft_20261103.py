"""Synthetic quote scope and immutable detail regression checks."""

import sys
from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import pytest

from emerit import candidates, i18n, sheet, trials
from emerit.app.sheet_cache import SheetCache
from emerit.config import Settings
from emerit.storage import db, repo, schema
from tests.test_candidates import NOW, RULES
from tests.test_d417_mining_ring_readability import _buyer, _data, _ring, _signal, _text
from tests.test_d418_derived_consistency import ADDRESS, STAMP, _event
from tests.test_sheet_cache import key

OTHER = tuple(f"a_fixture_{index}" for index in range(8))
TARGET = "z_fixture_mineral"
ALL = (*OTHER, TARGET)


@pytest.fixture(autouse=True)
def freeze_business_clock(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if (name == "emerit" or name.startswith("emerit.")) and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())


def collect(base, duplicate):
    journal, data_dir = base / "journal", base / "data"
    journal.mkdir(parents=True)
    data_dir.mkdir()
    settings = Settings(
        journal_dir=journal,
        data_dir=data_dir,
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
    )
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'fixture',?)", (STAMP,))
    _event(conn, 1, "FSDJump", {"StarSystem": "Synthetic", "SystemAddress": ADDRESS})
    _event(conn, 2, "SupercruiseExit", {"BodyType": "PlanetaryRing", "Body": "Synthetic 2 A Ring"})
    entries = [{"Name": name, "Proportion": 10.0} for name in ALL]
    if duplicate:
        entries.append({"Name": TARGET, "Proportion": 10.0})
    _event(conn, 3, "ProspectedAsteroid", {"Materials": entries})
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)
    prospect = candidates._prospecting(conn, ADDRESS, "Synthetic")
    sample = next(iter(prospect.values()))
    data = _data(conn, settings)
    evidence = data["candidate"]["evidence"]
    evidence["hotspots_by_ring"] = {}
    evidence["prospecting"] = {"2 a": sample}
    data["buyers"] = [_buyer(name, "Synthetic Market", 765432, STAMP) for name in ALL]
    return conn, settings, data, deepcopy(sample)


def quote_blocks(document):
    section = next(section for section in document.sections if section.key == "mining")
    initial = [
        item
        for kind, payload in section.blocks
        if kind == "bullets"
        for item in payload
        if "Synthetic Market" in sheet.plain(item)
    ]
    detail = [value for kind, value in section.blocks if kind == "mining_quote_detail"]
    return initial, detail


@pytest.mark.parametrize("ui_code", ["fr", "en"])
def test_duplicate_does_not_change_quote_scope_and_detail_is_owned(tmp_path, ui_code):
    old_conn, old_settings, old_data, old_sample = collect(tmp_path / "single", False)
    new_conn, new_settings, new_data, new_sample = collect(tmp_path / "duplicate", True)
    try:
        assert old_sample["materials"][TARGET]["hits"] == 1
        assert new_sample["materials"][TARGET]["hits"] == 2
        rules = replace(
            RULES, asteroid={name: {"metallic": ("laser",) if name == TARGET else ("core",)} for name in ALL}
        )
        lang = i18n.lang(ui_code)
        old_doc = sheet.document(old_data, old_settings, rules, NOW, lang=lang, terms_code=ui_code)
        new_doc = sheet.document(new_data, new_settings, rules, NOW, lang=lang, terms_code=ui_code)
        old_lines, old_detail = quote_blocks(old_doc)
        new_lines, new_detail = quote_blocks(new_doc)
        assert len(old_lines) == len(new_lines) == 6
        assert old_lines == new_lines
        assert len(old_detail) == len(new_detail) == 1
        assert old_detail[0] == new_detail[0]
        assert len(old_detail[0].rows) == 3
        assert old_detail[0].ui_language == old_detail[0].terms_language == ui_code
        assert old_detail[0].captured_at == "2026-09-14T20:00:00Z"
        target = sheet.plain(sheet._ring_quote(TARGET, old_data["buyers"], NOW, lang=lang, terms_code=ui_code))
        assert any(sheet.plain(line).startswith(target + " · ") for line in old_lines)
        assert not any(sheet.plain(line).startswith(target + " · ") for line in old_detail[0].rows)
        assert all(sheet.plain(line) in _text(old_doc) for line in old_detail[0].rows)
        plain_html = sheet.render_html_doc(old_doc, lang=lang)
        assert sheet.MINING_QUOTE_PENDING_HREF not in plain_html
        html = sheet.render_html_doc(old_doc, lang=lang, interactive_quotes=True)
        assert sheet.MINING_QUOTE_PENDING_HREF in html

        cache = SheetCache()
        assert cache.put(key(), "guide", old_doc, admission=(("fixture", 1), 2), received_at=17.0)
        old_doc.sections.clear()
        restored = cache.get(key(), "guide")
        assert restored.received_at == 17.0
        assert quote_blocks(restored.value)[1][0] == old_detail[0]
    finally:
        old_conn.close()
        new_conn.close()


@pytest.mark.parametrize(
    "limit,value",
    [
        ("MINING_QUOTE_DETAIL_ROWS", 2),
        ("MINING_QUOTE_DETAIL_COMPARISONS", 0),
        ("MINING_QUOTE_DETAIL_CHARACTERS", 1),
    ],
)
def test_limit_preserves_count_without_creating_incomplete_detail(tmp_path, monkeypatch, limit, value):
    conn, settings, data, _sample = collect(tmp_path / "limited", False)
    try:
        before = sheet.document(data, settings, RULES, NOW, lang=i18n.lang("fr"), terms_code="fr")
        before_lines, _details = quote_blocks(before)
        monkeypatch.setattr(sheet, limit, value)
        doc = sheet.document(data, settings, RULES, NOW, lang=i18n.lang("fr"), terms_code="fr")
        initial, detail = quote_blocks(doc)
        assert initial == before_lines and len(initial) == 6
        assert detail == []
        text = _text(doc)
        assert "nomment 3 autres minerais." in text
        assert "Détail des autres cotes indisponible : limite de taille atteinte." in text
    finally:
        conn.close()


@pytest.mark.parametrize("count", [0, 1, 6, 7, 8, 9])
@pytest.mark.parametrize("ui", ["fr", "en"])
def test_name_count_is_distinct_from_quote_availability(conn, settings, count, ui):
    data = _data(conn, settings)
    evidence = data["candidate"]["evidence"]
    evidence["hotspots_by_ring"] = {}
    sample = {
        "hits": 1,
        "sum": 0.0,
        "mean": 0.0,
        "motherlode": 0,
        "event_known": 1,
        "event_positive": 0,
        "event_mean": 0.0,
        "event_share": 0.0,
    }
    evidence["prospecting"] = {
        "2 a": {"ring": "Fixture 2 A Ring", "asteroids": 1, "materials": {name: dict(sample) for name in ALL[:count]}}
    }
    data["buyers"] = []
    language = i18n.lang(ui)
    doc = sheet.document(data, settings, RULES, NOW, lang=language, terms_code=ui)
    section = sheet.section_by_key(doc, "mining")
    quotes = [item for kind, payload in section.blocks if kind == "bullets" for item in payload]
    details = [value for kind, value in section.blocks if kind == "mining_quote_detail"]
    assert len(quotes) == min(count, 6)
    unavailable = language.tr("{0} : prix indisponible dans cette vue").format("").strip()
    unknown_method = language.tr("méthode à confirmer")
    assert all(unavailable in sheet.plain(line) and unknown_method in sheet.plain(line) for line in quotes)
    if count > 6:
        assert len(details) == 1 and len(details[0].rows) == count - 6
        assert all(unavailable in sheet.plain(line) and unknown_method in sheet.plain(line) for line in details[0].rows)
    else:
        assert not details


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_two_rings_and_signal_deduplicate_with_best_known_method(conn, settings, ui):
    data = _data(conn, settings)
    evidence = data["candidate"]["evidence"]
    evidence["rings"] = [_ring("Fixture 2 A Ring", "metallic"), _ring("Fixture 2 B Ring", "metal_rich")]
    evidence["hotspots_by_ring"] = {
        "2 a": _signal("Fixture 2 A Ring", {TARGET: 1}),
        "2": _signal("Fixture 2", {"body_only_fixture": 1}),
    }
    sample = {
        "hits": 1,
        "sum": 10.0,
        "mean": 10.0,
        "motherlode": 0,
        "event_known": 1,
        "event_positive": 1,
        "event_mean": 10.0,
        "event_share": 0.1,
    }
    evidence["prospecting"] = {
        "2 a": {
            "ring": "Fixture 2 A Ring",
            "asteroids": 1,
            "materials": {TARGET: dict(sample), OTHER[0]: dict(sample)},
        },
        "2 b": {"ring": "Fixture 2 B Ring", "asteroids": 1, "materials": {TARGET: dict(sample)}},
    }
    rules = replace(
        RULES,
        asteroid={
            TARGET: {"metallic": ("core",), "metal_rich": ("laser",)},
            OTHER[0]: {"metallic": ("core",)},
        },
    )
    data["buyers"] = [_buyer(name, "Synthetic Market", 765432, STAMP) for name in (TARGET, OTHER[0])]
    language = i18n.lang(ui)
    doc = sheet.document(data, settings, rules, NOW, lang=language, terms_code=ui)
    initial, details = quote_blocks(doc)
    assert len(initial) == 2 and not details
    assert TARGET in sheet.plain(initial[0])
    selected = language.tr("méthodes évaluées pour ces anneaux : {0}").format(language.tr(sheet.METHOD_LABELS["laser"]))
    outside = language.tr("méthodes non sélectionnées pour ces anneaux dans les réglages : {0}").format(
        language.tr(sheet.METHOD_LABELS["core"])
    )
    assert selected in sheet.plain(initial[0])
    assert outside in sheet.plain(initial[1])
    section = sheet.section_by_key(doc, "mining")
    quotes = [item for kind, payload in section.blocks if kind == "bullets" for item in payload]
    assert len(quotes) == 2 and all("body_only_fixture" not in sheet.plain(line) for line in quotes)


def test_naive_capture_time_does_not_invent_utc(conn, settings):
    data = _data(conn, settings)
    evidence = data["candidate"]["evidence"]
    evidence["hotspots_by_ring"] = {"2 a": _signal("Fixture 2 A Ring", {TARGET: 1})}
    data["buyers"] = [_buyer(TARGET, "Synthetic Market", 765432, STAMP)]
    section = sheet._mining_section(
        data,
        data["candidate"],
        evidence,
        "Fixture",
        lang=i18n.lang("fr"),
        terms_code="fr",
        rules=RULES,
        now=NOW.replace(tzinfo=None),
    )
    document = sheet.Document("Fixture", "", [], [section])
    text = _text(document)
    assert "Cotes indisponibles : date et heure du calcul inconnues." in text
    assert "Cotes préparées le" not in text
    assert "Synthetic Market" not in text
    assert not any(kind == "mining_quote_detail" for kind, _ in section.blocks)


def test_legacy_section_without_a_clock_does_not_request_quotes(conn, settings):
    data = _data(conn, settings)
    evidence = data["candidate"]["evidence"]
    evidence["hotspots_by_ring"] = {"2 a": _signal("Fixture 2 A Ring", {TARGET: 1})}
    data["buyers"] = [_buyer(TARGET, "Synthetic Market", 765432, STAMP)]
    section = sheet._mining_section(data, data["candidate"], evidence, "Fixture", rules=RULES)
    text = _text(sheet.Document("Fixture", "", [], [section]))
    assert "Cotes indisponibles" not in text and "Cotes préparées le" not in text
    assert "Synthetic Market" not in text


@pytest.mark.parametrize("ui,expected", [("fr", "29/09/2026 à 22:01:23 UTC"), ("en", "29 Sep 2026 at 22:01:23 UTC")])
def test_capture_display_converts_timezone_and_keeps_seconds(ui, expected):
    assert sheet.quote_capture_time("2026-09-30T00:01:23+02:00", lang=i18n.lang(ui)) == expected
    assert sheet.quote_capture_time("2026-09-30T00:01:23", lang=i18n.lang(ui)) == "?"
    assert sheet.quote_capture_time("invalid", lang=i18n.lang(ui)) == "?"
