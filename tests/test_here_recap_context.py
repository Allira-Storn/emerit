# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole local recaps keep their captured wording and the origin of asynchronous replies."""

from __future__ import annotations

import copy
import logging
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from types import MethodType, SimpleNamespace
from typing import Any

import pytest

from emerit import contribution, i18n, share, terms, tracking
from emerit.app import present, system_sheet, track_view
from emerit.app.qt import MainWindow as Main
from emerit.app.qt import ViewWorker
from emerit.app.sheet_cache import ProjectionKey, SheetCache

CONTEXTS = (("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en"))
DANGER = "#aabbcc"
STAMP = "2026-07-01T10:03:00Z"


@pytest.mark.parametrize("ui,unit", [("fr", "PC"), ("en", "CP")])
@pytest.mark.parametrize("kind", ["reinforcement", "undermining", "acquisition"])
@pytest.mark.parametrize("closed,late", [(False, False), (False, True), (True, False), (True, True)])
def test_here_personal_share_names_control_points_without_changing_shared_reports(ui, unit, kind, closed, late):
    language = i18n.lang(ui, strict=True)
    entry = {
        "kind": kind,
        "merits": 50,
        "status": tracking.STATUS_OK,
        "counted_cp": 25,
        "system_cp": 100,
        "pending_cp": 7,
        "late_cp": 7 if late else 0,
        "lag_minutes": 60,
        "closed": closed,
    }
    system = {"share": {kind: entry}}
    original = share.share_parts(system, language)
    shown = track_view.here_share_lines(system, "tick", lang=language)
    assert len(shown) == 1 and f"25 / 100 {unit}" in shown[0]
    assert ("7 PC" if ui == "fr" else "7 more CP") in shown[0]
    assert share.share_parts(system, language) == original and "pts" in original[0]


@pytest.mark.parametrize("ui,unit", [("fr", "PC"), ("en", "CP")])
def test_here_merit_summary_names_control_points_without_changing_personal_report(ui, unit):
    language = i18n.lang(ui, strict=True)
    shown = present.here_summary(UNIT_INPUT, lang=language, terms_code=ui)
    assert any(f"876 {unit}" in line for line in shown["lines"])
    assert "876 pts" in share.merits_line({"reinforcement": 1234}, {"reinforcement": 876}, language)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("closed,late", [(False, False), (False, True), (True, False), (True, True)])
def test_pending_share_keeps_the_reason_and_clarifies_control_points(ui, closed, late):
    language = i18n.lang(ui, strict=True)
    entry = {
        "kind": "reinforcement",
        "merits": 50,
        "status": tracking.STATUS_PENDING,
        "late_cp": 7 if late else 0,
        "lag_minutes": 60,
        "closed": closed,
    }
    shown = track_view.here_share_lines({"share": {"reinforcement": entry}}, "tick", lang=language)[0]
    assert ("EDDN" in shown) and ("part" in shown if ui == "fr" and closed else True)
    if late or not closed:
        assert ("points de contrôle" if ui == "fr" else "control points") in shown


@pytest.mark.parametrize(
    "status,closed,fr,en",
    [
        (
            "ok",
            False,
            "ta part : 25 % de la déstabilisation (≈ 25 / 100 pts)",
            "your share: 25% of the undermining (≈ 25 / 100 pts)",
        ),
        (
            "over",
            False,
            "ta part : 120 % de la déstabilisation (≈ 120 / 100 pts) ; au-delà de 100 % : relevé EDDN plus ancien que tes actions",
            "your share: 120% of the undermining (≈ 120 / 100 pts); over 100 %: the EDDN reading is older than your actions",
        ),
        (
            "pending",
            False,
            "pas encore dans le relevé EDDN : tes points sont postérieurs au dernier relevé",
            "not in the EDDN reading yet: your points came after the last reading",
        ),
        (
            "pending",
            True,
            "aucun relevé EDDN après tes actions sur la période : ta part ne se lit pas",
            "no EDDN reading after your actions over the period: your share cannot be read",
        ),
        (
            "unmeasured",
            False,
            "déstabilisation du système non relevée sur la période",
            "system undermining not read over the period",
        ),
    ],
)
@pytest.mark.parametrize("ui", ["fr", "en"])
def test_personal_report_share_retains_its_exact_legacy_wording(status, closed, fr, en, ui):
    entry = {
        "kind": "undermining",
        "merits": 50,
        "status": status,
        "closed": closed,
        "counted_cp": 120 if status == "over" else 25,
        "system_cp": 100,
        "focus_all": True,
    }
    assert share.share_parts({"share": {"undermining": entry}}, i18n.lang(ui, strict=True)) == [
        fr if ui == "fr" else en
    ]


@pytest.mark.parametrize("ui,unit", [("fr", "PC"), ("en", "CP")])
def test_here_share_handles_over_unmeasured_and_empty_without_changing_other_surfaces(ui, unit):
    language = i18n.lang(ui, strict=True)
    entry = {
        "kind": "undermining",
        "merits": 50,
        "status": "over",
        "counted_cp": 120,
        "system_cp": 100,
        "focus_all": True,
    }
    line = track_view.here_share_lines({"share": {"undermining": entry}}, "tick", lang=language)[0]
    assert f"120 / 100 {unit}" in line and "100" in line
    entry["status"] = "unmeasured"
    assert "EDDN" not in track_view.here_share_lines({"share": {"undermining": entry}}, "tick", lang=language)[0]
    entry["status"] = "none"
    assert track_view.here_share_lines({"share": {"undermining": entry}}, "tick", lang=language) == []
    assert "pts" in present.merits_text({"reinforcement": 1234}, {"reinforcement": 876}, lang=language)


# Complete literals independently authored from one explicit constructed unit input
# and public wording; these are not native owner observations.
UNIT_INPUT: dict[str, Any] = {
    "address": 42,
    "period": "tick",
    "period_label": "depuis le tick",
    "faction": 'Vale & <"Unit">',
    "system": {
        "total_merits": 1237,
        "merits": {"reinforcement": 1234, "operation": 2, "undermining": 1},
        "cp": {"reinforcement": 876, "undermining": 0},
        "power": 'Power & <"Unit">',
        "state": "Stronghold",
        "faction_present": True,
        "influence": 0.4567,
        "influence_delta": -0.0123,
        "last_at": "2026-07-01T10:03:00Z",
        "share": {
            "reinforcement": {
                "kind": "reinforcement",
                "merits": 1234,
                "status": "ok",
                "counted_cp": 25,
                "system_cp": 100,
            }
        },
        "faction": {
            "missions": 2,
            "influence_up": 3,
            "influence_down": 1,
            "bounties": 1234500,
            "trade": 2000,
            "exploration": 1000,
            "organic": 2000,
            "power_kills": 1,
            "failed": 1,
            "faction_kills": 1,
        },
    },
}
WHOLE: dict[str, Any] = {
    "fr-fr": {
        "here_summary": {
            "total": "1\u202f237 mérites",
            "lines": [
                "renforcement 1\u202f234 (≈ 876 PC), opérations 2, déstabilisation 1",
                "ta part du cycle ici, estimée : 25 % du renforcement (≈ 25 / 100 PC)",
                '<b>Vale &amp; &lt;"Unit"&gt;</b> : 2 missions (+3, −1), primes '
                "1,2 M cr, commerce 2\u202f000 cr, exploration 1\u202f000 cr, "
                "biologie 2\u202f000 cr ; 1 agent de puissance abattu dans sa "
                "juridiction ; 1 mission ratée, <span style='color:#aabbcc'>⚠ 1 "
                "vaisseau de Vale &amp; &lt;&quot;Unit&quot;&gt; ou de sa police "
                "abattu</span> · influence 45,7 % (−1,2 pt infl.)",
            ],
            "last": "dernière action 01/07 12:03",
            "tip": "<b>depuis le tick</b> · <b>1\u202f237 mérites</b> : renforcement "
            "1\u202f234 (≈ 876 PC), opérations 2, déstabilisation 1 ; ta part "
            "du cycle ici, estimée : 25 % du renforcement (≈ 25 / 100 PC) ; "
            "système Défendu de Power &amp; &lt;&quot;Unit&quot;&gt; ; <b>Vale "
            "&amp; &lt;&quot;Unit&quot;&gt;</b> : 2 missions (+3, −1), primes "
            "1,2 M cr, commerce 2\u202f000 cr, exploration 1\u202f000 cr, "
            "biologie 2\u202f000 cr ; 1 agent de puissance abattu dans sa "
            "juridiction ; 1 mission ratée, <span style='color:#aabbcc'>⚠ 1 "
            "vaisseau de Vale &amp; &lt;&quot;Unit&quot;&gt; ou de sa police "
            "abattu</span> ; influence 45,7 % (−1,2 pt infl. sur la période) ; "
            "dernière action 01/07 12:03",
            "empty": "",
        },
        "here_activity_html": "<b>depuis le tick</b> · <b>1\u202f237 mérites</b> : renforcement "
        "1\u202f234 (≈ 876 PC), opérations 2, déstabilisation 1 ; ta part du "
        "cycle ici, estimée : 25 % du renforcement (≈ 25 / 100 PC) ; système "
        "Défendu de Power &amp; &lt;&quot;Unit&quot;&gt; ; <b>Vale &amp; "
        "&lt;&quot;Unit&quot;&gt;</b> : 2 missions (+3, −1), primes 1,2 M cr, "
        "commerce 2\u202f000 cr, exploration 1\u202f000 cr, biologie 2\u202f"
        "000 cr ; 1 agent de puissance abattu dans sa juridiction ; 1 mission "
        "ratée, <span style='color:#aabbcc'>⚠ 1 vaisseau de Vale &amp; "
        "&lt;&quot;Unit&quot;&gt; ou de sa police abattu</span> ; influence "
        "45,7 % (−1,2 pt infl. sur la période) ; dernière action 01/07 12:03",
    },
    "fr-en": {
        "here_summary": {
            "total": "1\u202f237 mérites",
            "lines": [
                "Reinforcement 1\u202f234 (≈ 876 PC), opérations 2, Undermining 1",
                "ta part du cycle ici, estimée : 25 % du renforcement (≈ 25 / 100 PC)",
                '<b>Vale &amp; &lt;"Unit"&gt;</b> : 2 missions (+3, −1), primes '
                "1,2 M cr, commerce 2\u202f000 cr, exploration 1\u202f000 cr, "
                "biologie 2\u202f000 cr ; 1 agent de puissance abattu dans sa "
                "juridiction ; 1 mission ratée, <span style='color:#aabbcc'>⚠ 1 "
                "vaisseau de Vale &amp; &lt;&quot;Unit&quot;&gt; ou de sa police "
                "abattu</span> · influence 45,7 % (−1,2 pt infl.)",
            ],
            "last": "dernière action 01/07 12:03",
            "tip": "<b>depuis le tick</b> · <b>1\u202f237 mérites</b> : Reinforcement "
            "1\u202f234 (≈ 876 PC), opérations 2, Undermining 1 ; ta part du "
            "cycle ici, estimée : 25 % du renforcement (≈ 25 / 100 PC) ; "
            "système Stronghold de Power &amp; &lt;&quot;Unit&quot;&gt; ; <b>Vale "
            "&amp; &lt;&quot;Unit&quot;&gt;</b> : 2 missions (+3, −1), primes "
            "1,2 M cr, commerce 2\u202f000 cr, exploration 1\u202f000 cr, "
            "biologie 2\u202f000 cr ; 1 agent de puissance abattu dans sa "
            "juridiction ; 1 mission ratée, <span style='color:#aabbcc'>⚠ 1 "
            "vaisseau de Vale &amp; &lt;&quot;Unit&quot;&gt; ou de sa police "
            "abattu</span> ; influence 45,7 % (−1,2 pt infl. sur la période) ; "
            "dernière action 01/07 12:03",
            "empty": "",
        },
        "here_activity_html": "<b>depuis le tick</b> · <b>1\u202f237 mérites</b> : Reinforcement "
        "1\u202f234 (≈ 876 PC), opérations 2, Undermining 1 ; ta part du "
        "cycle ici, estimée : 25 % du renforcement (≈ 25 / 100 PC) ; système "
        "Stronghold de Power &amp; &lt;&quot;Unit&quot;&gt; ; <b>Vale &amp; "
        "&lt;&quot;Unit&quot;&gt;</b> : 2 missions (+3, −1), primes 1,2 M cr, "
        "commerce 2\u202f000 cr, exploration 1\u202f000 cr, biologie 2\u202f"
        "000 cr ; 1 agent de puissance abattu dans sa juridiction ; 1 mission "
        "ratée, <span style='color:#aabbcc'>⚠ 1 vaisseau de Vale &amp; "
        "&lt;&quot;Unit&quot;&gt; ou de sa police abattu</span> ; influence "
        "45,7 % (−1,2 pt infl. sur la période) ; dernière action 01/07 12:03",
    },
    "en-fr": {
        "here_summary": {
            "total": "1,237 merits",
            "lines": [
                "renforcement 1,234 (≈ 876 CP), operations 2, déstabilisation 1",
                "your estimated share of the cycle here: 25% of the reinforcement (≈ 25 / 100 CP)",
                '<b>Vale &amp; &lt;"Unit"&gt;</b>: 2 missions (+3, −1), bounties '
                "1.2 M cr, trade 2,000 cr, exploration 1,000 cr, biology 2,000 "
                "cr; 1 power agent shot down in its jurisdiction; 1 failed "
                "mission, <span style='color:#aabbcc'>⚠ 1 ship of Vale &amp; "
                "&lt;&quot;Unit&quot;&gt; or its police shot down</span> · "
                "influence 45.7% (−1.2 inf. pts)",
            ],
            "last": "last action 1 Jul 12:03",
            "tip": "<b>since the tick</b> · <b>1,237 merits</b>: renforcement 1,234 (≈ "
            "876 CP), operations 2, déstabilisation 1; your estimated share of "
            "the cycle here: 25% of the reinforcement (≈ 25 / 100 CP); system "
            "Défendu, Power &amp; &lt;&quot;Unit&quot;&gt;; <b>Vale &amp; "
            "&lt;&quot;Unit&quot;&gt;</b>: 2 missions (+3, −1), bounties 1.2 M "
            "cr, trade 2,000 cr, exploration 1,000 cr, biology 2,000 cr; 1 power "
            "agent shot down in its jurisdiction; 1 failed mission, <span "
            "style='color:#aabbcc'>⚠ 1 ship of Vale &amp; "
            "&lt;&quot;Unit&quot;&gt; or its police shot down</span>; influence "
            "45.7% (−1.2 inf. pts over the period); last action 1 Jul 12:03",
            "empty": "",
        },
        "here_activity_html": "<b>since the tick</b> · <b>1,237 merits</b>: renforcement 1,234 (≈ "
        "876 CP), operations 2, déstabilisation 1; your estimated share of "
        "the cycle here: 25% of the reinforcement (≈ 25 / 100 CP); system "
        "Défendu, Power &amp; &lt;&quot;Unit&quot;&gt;; <b>Vale &amp; "
        "&lt;&quot;Unit&quot;&gt;</b>: 2 missions (+3, −1), bounties 1.2 M "
        "cr, trade 2,000 cr, exploration 1,000 cr, biology 2,000 cr; 1 power "
        "agent shot down in its jurisdiction; 1 failed mission, <span "
        "style='color:#aabbcc'>⚠ 1 ship of Vale &amp; &lt;&quot;Unit&quot;&gt; "
        "or its police shot down</span>; influence 45.7% (−1.2 inf. pts over the "
        "period); last action 1 Jul 12:03",
    },
    "en-en": {
        "here_summary": {
            "total": "1,237 merits",
            "lines": [
                "Reinforcement 1,234 (≈ 876 CP), operations 2, Undermining 1",
                "your estimated share of the cycle here: 25% of the reinforcement (≈ 25 / 100 CP)",
                '<b>Vale &amp; &lt;"Unit"&gt;</b>: 2 missions (+3, −1), bounties '
                "1.2 M cr, trade 2,000 cr, exploration 1,000 cr, biology 2,000 "
                "cr; 1 power agent shot down in its jurisdiction; 1 failed "
                "mission, <span style='color:#aabbcc'>⚠ 1 ship of Vale &amp; "
                "&lt;&quot;Unit&quot;&gt; or its police shot down</span> · "
                "influence 45.7% (−1.2 inf. pts)",
            ],
            "last": "last action 1 Jul 12:03",
            "tip": "<b>since the tick</b> · <b>1,237 merits</b>: Reinforcement 1,234 "
            "(≈ 876 CP), operations 2, Undermining 1; your estimated share of "
            "the cycle here: 25% of the reinforcement (≈ 25 / 100 CP); system "
            "Stronghold, Power &amp; &lt;&quot;Unit&quot;&gt;; <b>Vale &amp; "
            "&lt;&quot;Unit&quot;&gt;</b>: 2 missions (+3, −1), bounties 1.2 M "
            "cr, trade 2,000 cr, exploration 1,000 cr, biology 2,000 cr; 1 power "
            "agent shot down in its jurisdiction; 1 failed mission, <span "
            "style='color:#aabbcc'>⚠ 1 ship of Vale &amp; "
            "&lt;&quot;Unit&quot;&gt; or its police shot down</span>; influence "
            "45.7% (−1.2 inf. pts over the period); last action 1 Jul 12:03",
            "empty": "",
        },
        "here_activity_html": "<b>since the tick</b> · <b>1,237 merits</b>: Reinforcement 1,234 (≈ "
        "876 CP), operations 2, Undermining 1; your estimated share of the "
        "cycle here: 25% of the reinforcement (≈ 25 / 100 CP); system "
        "Stronghold, Power &amp; &lt;&quot;Unit&quot;&gt;; <b>Vale &amp; "
        "&lt;&quot;Unit&quot;&gt;</b>: 2 missions (+3, −1), bounties 1.2 M "
        "cr, trade 2,000 cr, exploration 1,000 cr, biology 2,000 cr; 1 power "
        "agent shot down in its jurisdiction; 1 failed mission, <span "
        "style='color:#aabbcc'>⚠ 1 ship of Vale &amp; &lt;&quot;Unit&quot;&gt; "
        "or its police shot down</span>; influence 45.7% (−1.2 inf. pts over the "
        "period); last action 1 Jul 12:03",
    },
}


@pytest.fixture(autouse=True)
def fixed_runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    previous = i18n.current()
    clock = [1000.0]
    local = datetime(2026, 7, 1, 12, 3, tzinfo=timezone(timedelta(hours=2)))

    class Moment:
        def astimezone(self) -> datetime:
            return local

    def parse(stamp: str) -> Moment:
        if stamp != STAMP:
            raise ValueError("Synthetic invalid stamp")
        return Moment()

    monkeypatch.setattr(present, "parse_timestamp", parse)
    monkeypatch.setattr(system_sheet.time, "monotonic", lambda: clock[0])
    yield clock
    i18n.install(previous)


def opposite(code: str) -> str:
    return "en" if code == "fr" else "fr"


@pytest.mark.parametrize("ui,client", CONTEXTS)
def test_the_whole_summary_and_help_use_the_captured_context(ui: str, client: str) -> None:
    data = copy.deepcopy(UNIT_INPUT)
    before = copy.deepcopy(data)
    expected = WHOLE[f"{ui}-{client}"]
    i18n.install(opposite(ui))
    with terms.using(opposite(client)):
        assert present.here_summary(data, DANGER, lang=i18n.lang(ui), terms_code=client) == expected["here_summary"]
        assert (
            present.here_activity_html(data, DANGER, lang=i18n.lang(ui), terms_code=client)
            == expected["here_activity_html"]
        )
    assert data == before


@pytest.mark.parametrize("ui,client", CONTEXTS)
@pytest.mark.parametrize("terms_only", (None, "", "not-a-client"))
def test_no_interface_context_preserves_the_whole_legacy_result(ui: str, client: str, terms_only: str | None) -> None:
    data = copy.deepcopy(UNIT_INPUT)
    expected = WHOLE[f"{ui}-{client}"]
    i18n.install(ui)
    with terms.using(client):
        assert present.here_summary(data, DANGER, lang=None, terms_code=terms_only) == expected["here_summary"]
        assert (
            present.here_activity_html(data, DANGER, lang=None, terms_code=terms_only) == expected["here_activity_html"]
        )
        assert present.merits_text(data["system"]["merits"], data["system"]["cp"], terms_code=terms_only) == expected[
            "here_summary"
        ]["lines"][0].replace("876 PC" if ui == "fr" else "876 CP", "876 pts")


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_an_omitted_client_follows_the_explicit_interface_not_ambient_terms(ui: str) -> None:
    i18n.install(opposite(ui))
    with terms.using(opposite(ui)):
        assert present.here_summary(UNIT_INPUT, DANGER, lang=i18n.lang(ui)) == WHOLE[f"{ui}-{ui}"]["here_summary"]


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_the_empty_explicit_client_reaches_its_existing_owner(ui: str, monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[tuple[str, str | None]] = []

    def word(kind: str, client: str | None, _translate: Any) -> str:
        received.append((kind, client))
        return "Synthetic term"

    monkeypatch.setattr(contribution, "kind_word", word)
    assert present.merits_text({"reinforcement": 1}, {}, lang=i18n.lang(ui), terms_code="") == "Synthetic term 1"
    assert received == [("reinforcement", "")]


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize("display", (False, True))
def test_the_shared_merit_line_none_override_keeps_message_and_display_defaults(ui: str, display: bool) -> None:
    client = opposite(ui)
    i18n.install(client)
    data = UNIT_INPUT["system"]
    with terms.using(client):
        result = share.merits_line(
            data["merits"], data["cp"], i18n.lang(ui), display=display, numbers=i18n.lang(ui), terms_code=None
        )
    expected_client = client if display else ui
    expected = WHOLE[f"{ui}-{expected_client}"]["here_summary"]["lines"][0]
    assert result == expected.replace("876 PC" if ui == "fr" else "876 CP", "876 pts")


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_a_legacy_merit_text_call_does_not_forward_new_keywords(ui: str, monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[Any] = []

    def old(merits: Any, points: Any, language: Any, *, display: bool, numbers: Any) -> str:
        received.append((merits, points, language, display, numbers))
        return "Synthetic legacy line"

    monkeypatch.setattr(share, "merits_line", old)
    i18n.install(ui)
    merits, points = {"operation": 1}, {}
    assert present.merits_text(merits, points, lang=None, terms_code="not-a-client") == "Synthetic legacy line"
    assert received == [(merits, points, i18n.lang(ui), True, i18n.lang(ui))]


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize("address,system", ((None, None), (42, None)))
def test_empty_states_are_whole_distinct_packets_without_consuming_unused_client_codes(
    ui: str, address: int | None, system: Any
) -> None:
    data = {"address": address, "system": system, "period_label": "depuis le tick"}
    label = "depuis le tick" if ui == "fr" else "since the tick"
    if address is None:
        empty = "en attente d'un système" if ui == "fr" else "waiting for a system"
    else:
        empty = "rien ici sur la période" if ui == "fr" else "nothing here over the period"
    empty_html = "en attente d&#x27;un système" if address is None and ui == "fr" else empty
    expected = {"total": "", "lines": [], "last": "", "tip": f"<b>{label}</b> · {empty_html}.", "empty": empty}
    i18n.install(opposite(ui))
    assert present.here_summary(data, lang=i18n.lang(ui), terms_code="not-a-client") == expected
    assert present.here_activity_html(data, lang=i18n.lang(ui), terms_code="not-a-client") == expected["tip"]


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize("count", (0, 1, 2))
def test_explicit_totals_keep_the_historical_zero_plural(ui: str, count: int) -> None:
    words = {"fr": ("0 mérites", "1 mérite", "2 mérites"), "en": ("0 merits", "1 merit", "2 merits")}
    i18n.install(opposite(ui))
    assert present._merits_total_words(count, str(count), lang=i18n.lang(ui)) == words[ui][count]


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize(
    "value,french,english",
    (
        (None, "0", "0"),
        (False, "0", "0"),
        ("1234.5", "1\u202f234", "1,234"),
        (2**53 + 1, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992"),
    ),
)
def test_explicit_grouping_preserves_float_round_int_coercion(ui: str, value: Any, french: str, english: str) -> None:
    i18n.install(opposite(ui))
    assert present._thousands(value, lang=i18n.lang(ui)) == (french if ui == "fr" else english)


@pytest.mark.parametrize(
    "value,error",
    (("bad", ValueError), (object(), TypeError), (float("nan"), ValueError), (float("inf"), OverflowError)),
)
def test_explicit_formatting_keeps_existing_numeric_refusals(value: Any, error: type[Exception]) -> None:
    with pytest.raises(error):
        present._thousands(value, lang=i18n.lang("en"))


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize(
    "delta,short,full",
    (
        (None, "", ""),
        (0.00049, "", ""),
        (-0.00049, "", ""),
        (0.0005, "+0.1", "+0.1"),
        (-0.0005, "−0.1", "−0.1"),
        (0.0, "", ""),
    ),
)
def test_influence_thresholds_and_both_whole_sentence_forms_remain_distinct(
    ui: str, delta: float | None, short: str, full: str
) -> None:
    data = {
        "address": 42,
        "period_label": "depuis le tick",
        "system": {
            "total_merits": 1,
            "faction_present": True,
            "influence": 0.1234,
            "influence_delta": delta,
        },
    }
    if ui == "fr":
        line = "influence 12,3 %" + (f" ({short.replace('.', ',')} pt infl.)" if short else "")
        tip = "<b>depuis le tick</b> · influence 12,3 %" + (
            f" ({full.replace('.', ',')} pt infl. sur la période)" if full else ""
        )
        total = "1 mérite"
    else:
        line = "influence 12.3%" + (f" ({short} inf. pts)" if short else "")
        tip = "<b>since the tick</b> · influence 12.3%" + (f" ({full} inf. pts over the period)" if full else "")
        total = "1 merit"
    expected = {"total": total, "lines": [line], "last": "", "tip": tip, "empty": ""}
    i18n.install(opposite(ui))
    assert present.here_summary(data, lang=i18n.lang(ui)) == expected
    assert present.here_activity_html(data, lang=i18n.lang(ui)) == tip


@pytest.mark.parametrize("ui", ("fr", "en"))
@pytest.mark.parametrize("stamp", ("bad", 7))
def test_a_truthy_invalid_date_keeps_its_existing_prefix(ui: str, stamp: Any) -> None:
    data = {"address": 42, "period_label": "depuis le tick", "system": {"total_merits": 1, "last_at": stamp}}
    prefix = "dernière action " if ui == "fr" else "last action "
    label = "depuis le tick" if ui == "fr" else "since the tick"
    total = "1 mérite" if ui == "fr" else "1 merit"
    tip = f"<b>{label}</b> · {prefix}"
    assert present.here_summary(data, lang=i18n.lang(ui)) == {
        "total": total,
        "lines": [],
        "last": prefix,
        "tip": tip,
        "empty": "",
    }
    assert present.here_activity_html(data, lang=i18n.lang(ui)) == tip


@pytest.mark.parametrize("ui", ("fr", "en"))
def test_shared_ui_helpers_use_the_explicit_language_without_changing_absence(ui: str) -> None:
    i18n.install(opposite(ui))
    language = i18n.lang(ui)
    assert present._local_moment(STAMP, lang=language) == ("01/07 12:03" if ui == "fr" else "1 Jul 12:03")
    for value in (None, 0, "", "bad"):
        assert present._local_moment(value, lang=language) == ""
    assert present._influence_text(0.0, lang=language) == ("0,0 %" if ui == "fr" else "0.0%")
    assert present.period_words({}, lang=language) == ""
    assert present.period_words({"period_label": "<Custom & label>"}, lang=language) == "<Custom & label>"
    assert track_view.here_share_lines({}, "tick", lang=language) == []


class Queue:
    """Retain only pending computes; delivery deliberately resolves the current applier."""

    def __init__(self) -> None:
        self.pending: dict[str, Callable[[], Any]] = {}

    def request(self, name: str, compute: Callable[[], Any]) -> None:
        self.pending[name] = compute


def harness(monkeypatch: pytest.MonkeyPatch, *, key: ProjectionKey | None) -> tuple[Any, Any, list[Any]]:
    queue = Queue()
    main = SimpleNamespace(_appliers={}, views=queue, sheet_cache=SheetCache(), _local_stopping=False)
    main._request_view = MethodType(Main._request_view, main)
    seen: list[Any] = []
    raw = {"address": 42, "period": "tick", "system": {"total_merits": 1}}
    engine = SimpleNamespace(
        clock=lambda: datetime(2026, 10, 16, 10, tzinfo=UTC),
        activity_here=lambda *_args: raw,
        here_gauge=lambda _address: None,
        focus_days=lambda _address: None,
    )
    owner = SimpleNamespace(
        main=main,
        engine=engine,
        guide_address=42,
        period="tick",
        _here_key=(42, "tick", contribution.period_bounds("tick", engine.clock())[0]),
        _here_at=17.5,
        _here_stale=False,
        _here_stale_at=0.0,
        _here_projection_key=key,
        _cache_active_key=key,
        _cache_context_generation=0,
        _document_navigation=0,
        results=[],
        gauges=[],
        focuses=[],
    )
    main.tabs = SimpleNamespace(currentWidget=lambda: owner)
    owner.here_period = lambda: owner.period
    owner._here_key_for = MethodType(system_sheet.SystemSheet._here_key_for, owner)
    owner._here_recap_target = lambda: owner.guide_address
    owner._cache_projection_key = lambda: owner._cache_active_key
    owner._view = lambda name: f"unit:{name}"
    owner._show_recap = lambda summary: owner.results.append(copy.deepcopy(summary))
    owner._apply_here_gauge = lambda value: owner.gauges.append(value)
    owner._apply_here_focus = lambda value: owner.focuses.append(value)
    for name in ("_request_cached_local", "_apply_here", "_mark_here_stale", "refresh_here", "_restore_cached_recap"):
        setattr(owner, name, MethodType(getattr(system_sheet.SystemSheet, name), owner))

    def render(data: Any, _danger: Any = None, *, lang: Any = None, terms_code: Any = None) -> dict[str, Any]:
        seen.append((data, lang, terms_code))
        return {"total": "Synthetic rendered total", "lines": [], "last": "", "tip": "", "empty": ""}

    monkeypatch.setattr(present, "here_summary", render)
    return owner, queue, seen


def deliver(owner: Any, value: Any) -> None:
    Main.on_engine_event(owner.main, "view:unit:here", value)


def retained(owner: Any, key: ProjectionKey | None = None) -> Any:
    return owner.main.sheet_cache.get(key or owner._cache_active_key, "recap", allow_dirty=True)


@pytest.mark.parametrize("has_key", (False, True))
@pytest.mark.parametrize("aba", (False, True))
def test_an_old_real_compute_cannot_reach_the_new_applier_even_for_the_same_address_and_period(
    has_key: bool, aba: bool, monkeypatch: pytest.MonkeyPatch, fixed_runtime: list[float]
) -> None:
    key = ProjectionKey(42, "unit", language="fr", terms_language="en") if has_key else None
    owner, queue, seen = harness(monkeypatch, key=key)
    i18n.install("fr")
    with terms.using("en"):
        owner.refresh_here(force=True)
    first = queue.pending.pop("unit:here")
    old_callback = owner.main._appliers["unit:here"]
    raw = first()
    assert type(raw) is tuple and type(raw[1]) is tuple and raw[1][0] == 1
    i18n.install("en")
    if has_key:
        owner._cache_active_key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    with terms.using("fr"):
        owner.refresh_here(force=True)
    if aba:
        i18n.install("fr")
        owner._cache_active_key = key
        with terms.using("en"):
            owner.refresh_here(force=True)
    expected_ui, expected_client = ("fr", "en") if aba else ("en", "fr")
    before = (copy.deepcopy(owner.results), retained(owner) if has_key else None, owner._here_at, owner._here_stale)
    deliver(owner, raw)  # Main resolves R2/R3, never the stored callback R1.
    assert (owner.results, retained(owner) if has_key else None, owner._here_at, owner._here_stale) == before
    assert seen == []
    current = queue.pending.pop("unit:here")()
    assert current[1][0] == (3 if aba else 2)
    old_callback(current)  # A current pair cannot acquire an older callback's language either.
    assert seen == []
    i18n.install(opposite(expected_ui))
    with terms.using(opposite(expected_client)):
        deliver(owner, current)
    assert len(seen) == 1 and seen[0][0] is current[1][1]
    assert seen[0][1] == i18n.lang(expected_ui) and seen[0][2] == expected_client
    assert owner.gauges == owner.focuses == []
    assert fixed_runtime == [1000.0]


@pytest.mark.parametrize("payload", (None, {}, (), (1,), [1, {}], (True, {}), ("1", {}), (999, {})))
def test_malformed_or_unowned_transport_does_not_render_or_enter_cache(
    payload: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, _queue, seen = harness(monkeypatch, key=key)
    owner.refresh_here(force=True)
    deliver(owner, payload)
    assert seen == [] and owner.results == [] and retained(owner) is None


def test_a_superseded_exception_keeps_its_identity_and_exactly_one_diagnostic(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    owner, queue, seen = harness(monkeypatch, key=None)
    error = RuntimeError("Synthetic old recap error")

    def fail(*_args: Any) -> Any:
        raise error

    owner.engine.activity_here = fail
    owner.refresh_here(force=True)
    with caplog.at_level(logging.ERROR):
        packet = queue.pending.pop("unit:here")()
    assert packet[1][1] is error
    owner.refresh_here(force=True)
    deliver(owner, packet)
    assert seen == [] and owner.results == []
    records = [r for r in caplog.records if r.getMessage() == "vue unit:here impossible"]
    assert len(records) == 1 and records[0].exc_info is not None and records[0].exc_info[1] is error


def test_a_current_exception_uses_its_captured_ui_and_retains_the_failed_cache_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, seen = harness(monkeypatch, key=key)

    def fail(*_args: Any) -> Any:
        raise RuntimeError("Synthetic current recap error")

    owner.engine.activity_here = fail
    owner.refresh_here(force=True)
    packet = queue.pending.pop("unit:here")()
    i18n.install("fr")
    deliver(owner, packet)
    expected = {
        "total": "",
        "lines": [],
        "last": "",
        "tip": "",
        "empty": "recap unavailable: Synthetic current recap error",
    }
    assert owner.results == [expected] and seen == []
    cached = retained(owner)
    assert cached is not None and cached.dirty and cached.received_at == 1000.0
    assert cached.value == {"period": "tick", "start": owner._here_key[2], "summary": expected, "failed": True}
    owner._restore_cached_recap()
    assert owner.results[-1] == expected and owner._here_stale


@pytest.mark.parametrize("guard", ("navigation", "projection", "source", "generation"))
def test_existing_admission_fences_still_run_before_the_local_ticket(
    guard: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = ProjectionKey(42, "unit", language="fr", terms_language="en")
    owner, queue, seen = harness(monkeypatch, key=key)
    owner.refresh_here(force=True)
    packet = queue.pending.pop("unit:here")()
    if guard == "navigation":
        owner._document_navigation += 1
    elif guard == "projection":
        owner._cache_active_key = ProjectionKey(43, "unit", language="fr", terms_language="en")
    elif guard == "source":
        owner.main.sheet_cache.invalidate(42, sections=("recap",))
    else:
        owner._cache_context_generation += 1
    deliver(owner, packet)
    assert seen == [] and owner.results == [] and retained(owner, key) is None
    assert owner._here_stale is (guard == "source")


@pytest.mark.parametrize("mismatch", ("address", "period", "non-dict"))
def test_native_result_admission_remains_separate_from_request_ownership(
    mismatch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = ProjectionKey(42, "unit", language="fr", terms_language="en")
    owner, queue, seen = harness(monkeypatch, key=key)
    raw: Any = {"address": 42, "period": "tick"}
    if mismatch == "non-dict":
        raw = None
    else:
        raw[mismatch] = 43 if mismatch == "address" else "7d"
    owner.engine.activity_here = lambda *_args: raw
    owner.refresh_here(force=True)
    packet = queue.pending.pop("unit:here")()
    assert packet[1][1] is raw
    deliver(owner, packet)
    assert seen == [] and owner.results == [] and retained(owner) is None


def test_an_unsettled_current_result_is_displayed_without_a_cache_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, seen = harness(monkeypatch, key=key)
    raw = {"address": 42, "period": "tick", "settled": False}
    owner.engine.activity_here = lambda *_args: raw
    owner.refresh_here(force=True)
    deliver(owner, queue.pending.pop("unit:here")())
    assert len(seen) == 1 and seen[0][0] is raw and len(owner.results) == 1
    assert retained(owner) is None and owner._here_stale and owner._here_stale_at == 1000.0


@pytest.mark.parametrize("dirty", (False, True))
def test_a_received_recap_restores_without_recomposition_or_redating(
    dirty: bool, monkeypatch: pytest.MonkeyPatch, fixed_runtime: list[float]
) -> None:
    key = ProjectionKey(42, "unit", language="fr", terms_language="en")
    owner, queue, seen = harness(monkeypatch, key=key)
    owner.refresh_here(force=True)
    deliver(owner, queue.pending.pop("unit:here")())
    original = retained(owner)
    assert original is not None
    if dirty:
        owner.main.sheet_cache.invalidate(42, sections=("recap",))
    expected = retained(owner)
    owner.results.clear()
    fixed_runtime[0] = 2000.0
    i18n.install("en")
    with terms.using("fr"):
        owner._restore_cached_recap()
    assert owner.results == [original.value["summary"]] and len(seen) == 1
    assert retained(owner) == expected and owner._here_at == original.received_at == 1000.0
    assert owner._here_stale is dirty


def test_a_skipped_refresh_does_not_allocate_a_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    owner, queue, _seen = harness(monkeypatch, key=None)
    owner._here_at = 1000.0
    owner.refresh_here()
    assert not hasattr(owner, "_here_request_seq") and queue.pending == {}
    owner.refresh_here(force=True)
    assert owner._here_request_seq == 1


@pytest.mark.parametrize(
    "period,before",
    [
        # Calendar days end at local midnight. The weekly tick has a fixed UTC time.
        ("today", "2026-10-19T23:59:59"),
        ("yesterday", "2026-10-19T23:59:59"),
        ("tick", "2026-10-22T06:59:59+00:00"),
        ("previous", "2026-10-22T06:59:59+00:00"),
    ],
)
def test_a_local_recap_expires_at_its_calendar_boundary_even_during_a_read(period, before, monkeypatch):
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, queue, seen = harness(monkeypatch, key=key)
    moment = [datetime.fromisoformat(before).astimezone(UTC)]
    owner.engine.clock = lambda: moment[0]
    owner.period = period

    def read(chosen, address):
        start = contribution.period_bounds(chosen, moment[0])[0]
        return {"address": address, "period": chosen, "start": start.strftime("%Y-%m-%dT%H:%M:%SZ")}

    owner.engine.activity_here = read
    owner.refresh_here(recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    first = retained(owner)
    assert first is not None and len(seen) == 1
    owner.refresh_here(force=True, recap_only=True)
    late = queue.pending.pop("unit:here")()
    moment[0] += timedelta(seconds=2)

    # A completion can arrive before the next window tick.
    deliver(owner, late)
    assert len(seen) == 1 and owner.results[-1]["empty"] == "computing…"
    pending = owner._here_request_seq
    owner._restore_cached_recap()
    owner.refresh_here(recap_only=True)
    assert owner.results[-1]["empty"] == "computing…" and owner._here_request_seq == pending
    current = queue.pending.pop("unit:here")()
    deliver(owner, current)
    assert seen[-1][0]["start"] != seen[0][0]["start"] and len(seen) == 2
    assert retained(owner).value["start"] != first.value["start"]
    owner._restore_cached_recap()
    assert owner.results[-1]["total"] and not queue.pending


@pytest.mark.parametrize("period", ["24h", "7d", "30d"])
def test_rolling_local_recap_keeps_its_deadline_across_midnight(period, monkeypatch):
    owner, queue, seen = harness(monkeypatch, key=ProjectionKey(42, "unit"))
    moment = [datetime(2026, 10, 19, 23, 59, 59).astimezone(UTC)]
    owner.engine.clock = lambda: moment[0]
    owner.engine.activity_here = lambda chosen, address: {"address": address, "period": chosen}
    owner.period = period
    owner.refresh_here(recap_only=True)
    deliver(owner, queue.pending.pop("unit:here")())
    moment[0] += timedelta(seconds=5)
    owner._restore_cached_recap()
    owner.refresh_here(recap_only=True)
    assert owner.results[-1]["total"] and len(seen) == 1 and not queue.pending


def test_a_direct_legacy_apply_does_not_forward_context_keywords(monkeypatch: pytest.MonkeyPatch) -> None:
    key = ProjectionKey(42, "unit", language="fr", terms_language="en")
    owner, _queue, _seen = harness(monkeypatch, key=key)
    calls: list[Any] = []

    def old(data: Any, danger: Any = None) -> dict[str, Any]:
        calls.append((data, danger))
        return {"total": "Legacy", "lines": [], "last": "", "tip": "", "empty": ""}

    monkeypatch.setattr(present, "here_summary", old)
    raw = {"address": 42, "period": "tick"}
    owner._apply_here(raw, lang=None, terms_code="not-a-client")
    assert len(calls) == 1 and calls[0][0] is raw
    assert owner.results[0]["total"] == "Legacy"


def test_synchronous_main_dispatch_uses_the_same_captured_packet(monkeypatch: pytest.MonkeyPatch) -> None:
    key = ProjectionKey(42, "unit", language="en", terms_language="fr")
    owner, _queue, seen = harness(monkeypatch, key=key)
    owner.main.views = None
    raw = {"address": 42, "period": "tick"}
    owner.engine.activity_here = lambda *_args: raw
    i18n.install("fr")
    with terms.using("en"):
        owner.refresh_here(force=True)
    assert seen == [(raw, i18n.lang("en"), "fr")]
    assert len(owner.results) == 1 and owner.gauges == owner.focuses == [None]


def test_returning_to_a_received_recap_keeps_its_receipt_after_a_late_other_error(
    monkeypatch: pytest.MonkeyPatch, fixed_runtime: list[float]
) -> None:
    key_a = ProjectionKey(42, "unit", language="fr", terms_language="en")
    owner, queue, seen = harness(monkeypatch, key=key_a)
    owner.refresh_here(force=True)
    deliver(owner, queue.pending.pop("unit:here")())
    original = retained(owner, key_a)
    assert original is not None and original.received_at == 1000.0

    key_b = ProjectionKey(99, "unit", language="en", terms_language="fr")
    owner.guide_address = 99
    owner._cache_active_key = key_b
    owner._document_navigation += 1
    fixed_runtime[0] = 2000.0

    def fail(*_args: Any) -> Any:
        raise RuntimeError("Synthetic other recap failure")

    owner.engine.activity_here = fail
    owner.refresh_here(force=True)
    old_error = queue.pending.pop("unit:here")()
    deliver(owner, old_error)
    failed = retained(owner, key_b)
    assert failed is not None and failed.dirty and failed.value["failed"]

    owner.guide_address = 42
    owner._cache_active_key = key_a
    owner._document_navigation += 1
    fixed_runtime[0] = 3000.0
    owner.refresh_here(force=True)
    owner._restore_cached_recap()
    assert owner._here_request_seq == 3 and owner._here_at == 1000.0 and not owner._here_stale
    before = copy.deepcopy(owner.results), retained(owner, key_a), owner._here_at, owner._here_stale
    deliver(owner, old_error)  # An Exception has no address/period guard; it needs request identity.
    assert (owner.results, retained(owner, key_a), owner._here_at, owner._here_stale) == before
    assert retained(owner, key_a) == original and len(seen) == 1


@pytest.mark.parametrize("first_fails", (False, True))
def test_real_view_worker_keeps_coalescing_and_delivers_the_first_pair_to_the_latest_applier(
    first_fails: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    owner, _queue, seen = harness(monkeypatch, key=None)
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    packets: list[tuple[str, Any]] = []
    calls: list[tuple[str, int]] = []
    raw = {"address": 42, "period": "tick"}
    error = RuntimeError("Synthetic first worker recap error")

    def read(period: str, address: int) -> Any:
        calls.append((period, address))
        if len(calls) == 1:
            started.set()
            if not release.wait(5):
                raise AssertionError("Synthetic first request was not released")
            if first_fails:
                raise error
        return raw

    def arrived(name: str, value: Any) -> None:
        packets.append((name, value))
        if name == "unit:here" and value[1][0] == 3:
            finished.set()

    owner.engine.activity_here = read
    worker = ViewWorker(arrived, thread_name="synthetic-recap-context")
    owner.main.views = worker
    try:
        i18n.install("fr")
        with terms.using("en"):
            owner.refresh_here(force=True)
        assert started.wait(5)
        i18n.install("en")
        with terms.using("fr"):
            owner.refresh_here(force=True)
        i18n.install("fr")
        with terms.using("en"):
            owner.refresh_here(force=True)
        release.set()
        assert finished.wait(5)
    finally:
        release.set()
        worker.stop()
    assert calls == [("tick", 42), ("tick", 42)]  # R2 pending was replaced, not executed.
    here = [value for name, value in packets if name == "unit:here"]
    assert [value[1][0] for value in here] == [1, 3]
    assert here[0][1][1] is (error if first_fails else raw) and here[1][1][1] is raw
    i18n.install("en")
    for name, value in packets:
        Main.on_engine_event(owner.main, f"view:{name}", value)
    assert len(seen) == 1 and seen[0] == (raw, i18n.lang("fr"), "en")
    assert len(owner.results) == 1 and owner._here_request_seq == 3
    diagnostics = [record for record in caplog.records if record.getMessage() == "vue unit:here impossible"]
    assert len(diagnostics) == int(first_fails)
    if first_fails:
        assert diagnostics[0].exc_info is not None and diagnostics[0].exc_info[1] is error
