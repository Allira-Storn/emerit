# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check message translations against synthetic reference payloads."""

from __future__ import annotations

import json
import re
import sys
import threading
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n, share, tracking
from emerit.config import Settings
from tests import discord_samples

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
# les seules différences du français avec l'image de référence de C1 (qui porte les termes du client de D219 depuis le
# 6 octobre 2026) : en C2 (cartes rendues à l'affichage), la parenthèse d'une acquisition dans les lignes « Au tick »,
# qui ne disait rien (« (? d'inoccupé) » après C1), disparaît, et le nom de ta puissance s'élide dans les cartes
# (`msg.Of`)
CORRECTED = (
    (" (? de inoccupé)", ""),
    ("éthos de Arissa", "éthos d'Arissa"),
    ("Progression de Arissa", "Progression d'Arissa"),
    ("acquisition de Arissa", "acquisition d'Arissa"),
    # C2 : jamais d'article devant un terme du jeu (avec les termes du client anglais, « une war »)
    ("un conflit serait une ", "conflit possible : "),
    (
        "Aucun Consolidé à 20 al ni Défendu à 30 al connu : sans soutien, il redevient inoccupé au tick.",
        "Aucun soutien connu, ni Consolidé à 20 al ni Défendu à 30 al : il redevient inoccupé au tick.",
    ),
)


@pytest.fixture(autouse=True)
def _french_after() -> Any:
    yield
    i18n.install("fr")


def test_french_messages_stay_byte_for_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:

    class ReferenceClock(datetime):
        def astimezone(self, tz=None):
            # The reference previews were rendered at UTC+02:00 in September.
            return super().astimezone(tz if tz is not None else timezone(timedelta(hours=2)))

    monkeypatch.setattr(share, "datetime", ReferenceClock)
    golden = json.dumps(
        json.loads(discord_samples.GOLDEN_C1.read_text(encoding="utf-8")), ensure_ascii=False, sort_keys=True
    )
    for old, new in CORRECTED:
        assert old in golden, old
        golden = golden.replace(old, new)
    golden = json.dumps(discord_samples.with_influence_units(json.loads(golden)), ensure_ascii=False, sort_keys=True)
    now = json.dumps(discord_samples.c1_samples(tmp_path, monkeypatch), ensure_ascii=False, sort_keys=True)
    assert now == golden


# --- aucun mot de français dans un message anglais (le détecteur de C3) ---------------------------------------------

FRENCH_WORDS = re.compile(
    r"(?<![\w'])(?:de|du|des|la|le|les|un|une|et|ou|à|au|aux|pour|par|sur|dans|avec|sans|est|sont|ne|pas|ce|cette|"
    r"ces|son|sa|ses|ton|ta|tes|qui|que|en|depuis|chez|rien|aucun|aucune|puis|mérites|cibles|escadron|période|"
    r"systèmes|ailleurs|bilan)(?![\w'])",
    re.IGNORECASE,
)
ACCENTED = re.compile(r"[àâäçéèêëîïôöùûüÿœæÀÂÄÇÉÈÊËÎÏÔÖÙÛÜŸŒÆ]")
DECIMAL_COMMA = re.compile(r"\d,\d(?!\d\d)")


def _texts(payload: dict[str, Any]) -> list[str]:
    out = [str(payload.get("content") or ""), str(payload.get("username") or "")]
    for embed in payload.get("embeds") or []:
        out += [str(embed.get("title") or ""), str(embed.get("description") or "")]
        out += [str((embed.get("footer") or {}).get("text") or "")]
        for field in embed.get("fields") or []:
            out += [str(field.get("name") or ""), str(field.get("value") or "")]
    return out


def french_left(payload: dict[str, Any], names: set[str]) -> list[str]:
    """Ce qui reste de français dans un message : les noms propres de la fixture, les liens, les horodatages et la
    colonne des noms des blocs de code retirés, puis les lettres accentuées, les mots-outils français, la virgule
    décimale et l'espace fine. Une traduction manquante (`Lang` strict) se voit à « ⟦ »."""
    found = []
    for text in _texts(payload):
        text = re.sub(r"<t:\d+:[A-Za-z]>", "", text)
        text = re.sub(r"\]\(https://[^)\s]+\)", "]", text)
        text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        for name in sorted(names, key=len, reverse=True):
            text = text.replace(name, "")
        for pattern in (ACCENTED, FRENCH_WORDS, DECIMAL_COMMA):
            found += [match.group(0) for match in pattern.finditer(text)]
        if "\u202f" in text:
            found.append("U+202F")
        if "⟦" in text:
            found += re.findall(r"⟦[^⟧]*⟧", text)
    return found


def _activity(settings: Settings) -> dict[str, Any]:
    from tests.test_contribution import _prepare, _summary

    conn = _prepare(settings)
    try:
        return _summary(conn)
    finally:
        conn.close()


def _names(data: dict[str, Any]) -> set[str]:
    names = {str(data.get("power") or ""), str(data.get("faction") or ""), "CMDR Test", "Arissa"}
    for group in data.get("groups") or []:
        for system in group.get("systems") or []:
            names.add(str(system.get("name") or ""))
            names.add(str(system.get("power") or ""))
    for target in data.get("idle_targets") or []:
        names.add(str(target.get("name") or ""))
    return {name for name in names if name}


@pytest.mark.parametrize(
    ("scope", "signature"),
    [("all", "CMDR Test"), ("targets", "CMDR Test"), ("all", ""), ("all", "Arissa")],
)
def test_the_personal_report_has_no_french_in_english(settings: Settings, scope: str, signature: str) -> None:
    """Le rapport personnel, complet ou des seules cibles, signé ou non, avec l'élision d'une signature : en anglais,
    pas un mot de français, ni une virgule décimale ni une espace fine ; aucune traduction manquante."""
    data = _activity(settings)
    english = i18n.lang("en", strict=True)
    payload = share.activity_report(data, lang=english, scope=scope, signature=signature, now=NOW)
    assert french_left(payload, _names(data)) == []
    title = payload["embeds"][0]["title"]
    assert title.startswith("📋 Recap") and ("of Arissa" in title if signature == "Arissa" else True)
    assert payload["username"] == "Emerit · Recap"
    assert payload["embeds"][-1]["footer"]["text"] == "Emerit · from your journals"
    # le même rapport en français : celui d'avant, à l'élision près
    french = share.activity_report(data, lang=share.FRENCH, scope=scope, signature=signature, now=NOW)
    assert french["embeds"][0]["title"].startswith("📋 Bilan")
    assert french_left(french, _names(data))  # le détecteur voit bien le français


NOW = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)


def test_plurals_and_numbers_follow_the_language() -> None:
    fr, en = i18n.lang("fr"), i18n.lang("en", strict=True)
    forms = i18n.Nn_("{0} et {1} autre", "{0} et {1} autres")
    # le français prend le singulier pour 0 et 1, l'anglais pour 1 seulement
    assert [fr.ntr(*forms, n).format("A", n) for n in (0, 1, 2)] == ["A et 0 autre", "A et 1 autre", "A et 2 autres"]
    assert [en.ntr(*forms, n).format("A", n) for n in (0, 1, 2)] == [
        "A and 0 others",
        "A and 1 other",
        "A and 2 others",
    ]
    assert (fr.num(1234567), en.num(1234567)) == ("1\u202f234\u202f567", "1,234,567")
    assert (fr.pct(0.462), en.pct(0.462)) == ("46,2 %", "46.2%")
    assert (fr.pts(-0.031, True), en.pts(0.031, True)) == ("−3,1 pt infl.", "+3.1 inf. pts")
    assert (fr.pts(None, True), fr.pts(-0.0001, True)) == ("?", "0,0 pt infl.")
    assert (fr.credits(12_400_000), en.credits(12_400_000), en.credits(6_000)) == ("12,4 M cr", "12.4 M cr", "6,000 cr")
    assert (fr.names(["A", "B", "C"]), en.names(["A", "B", "C"])) == ("A, B et C", "A, B and C")
    assert en.names(list("ABCDEF")) == "A, B, C, D and 2 others"
    assert (fr.ordinal(2), en.ordinal(2), en.ordinal(11), en.ordinal(23)) == ("2e", "2nd", "11th", "23rd")
    assert (fr.of("Arissa"), fr.of("Li Yong-Rui"), en.of("Arissa")) == ("d'Arissa", "de Li Yong-Rui", "of Arissa")
    moment = datetime(2026, 9, 24, tzinfo=UTC)
    assert (fr.day_month(moment), en.day_month(moment)) == ("24/09", "24 Sep")
    assert en.tr("Une chaîne qui n'existe pas") == "⟦Une chaîne qui n'existe pas⟧"  # le repli silencieux se voit
    # tracking écrit ses nombres dans la langue d'une `Lang` passée comme `translate`, en français sinon
    total = {"kind": "undermining", "merits": 9_000, "cp": 1_849, "share": 0.234}
    assert tracking.total_text(total, en).startswith("your undermining: ≈ 1,849 pts, 23%")
    assert "1\u202f849 pts, 23 %" in tracking.total_text(total)


def test_the_fixed_width_tables_keep_their_columns_in_english() -> None:
    rows = [
        {
            "name": "Maison",
            "controlling": True,
            "influence": 0.41,
            "gap": 0.123,
            "delta_week": -0.012,
            "tick": ("14:20", 0.5),
        },
        {"name": "Lointain", "influence": 0.07, "gap": -0.2, "delta_week": None},
    ]
    french, english = share.faction_table(rows), share.faction_table(rows, lang=i18n.lang("en", strict=True))
    for table in (french, english):
        lines = table.strip("`\n").split("\n")
        assert len({line.index(" " * 2 + (line.split("  ")[-1])) for line in lines}) == 1  # les noms alignés
    assert "Écart" in french and "41,0" in french and "+12,3" in french and "−1,2" in french
    assert "Gap" in english and "System" in english and "41.0" in english and "+12.3" in english and "−1.2" in english
    factions = [{"faction": "Maison", "allegiance": "Independent", "influence": 0.412, "delta_tick": 0.031}]
    assert "41,2%" in share.influence_table(factions) and "+3,1" in share.influence_table(factions)
    english_table = share.influence_table(factions, lang=i18n.lang("en"))
    assert "41.2%" in english_table and "+3.1" in english_table


def test_composing_in_english_on_a_thread_leaves_the_interface_alone(settings: Settings) -> None:
    """La tâche Discord tourne sur un fil pendant que la fenêtre dessine : composer en anglais ne change ni la langue
    de l'interface ni son `tr()`."""
    data = _activity(settings)
    seen: dict[str, Any] = {}

    def compose() -> None:
        payload = share.activity_report(data, lang=i18n.lang("en"), now=NOW)
        seen["title"] = payload["embeds"][0]["title"]
        seen["language"] = i18n.current()

    worker = threading.Thread(target=compose)
    worker.start()
    worker.join()
    assert seen["title"].startswith("📋 Recap") and seen["language"] == "fr"
    assert i18n.current() == "fr" and i18n.tr("Rafraîchir") == "Rafraîchir"
    # et l'inverse : une interface anglaise ne fait pas parler anglais un message français
    i18n.install("en")
    french = share.activity_report(data, lang=share.FRENCH, now=NOW)
    assert french["embeds"][0]["title"].startswith("📋 Bilan") and i18n.tr("Rafraîchir") == "Refresh"


def test_share_has_no_french_literal_outside_the_markers() -> None:
    import messages  # tools/messages.py

    findings = messages.lint(("src/emerit/share.py",))
    assert findings == [], findings[:5]
    assert messages.french("Rien d'urgent.") and not messages.french("Nothing urgent.")
