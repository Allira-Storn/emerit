# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Generate synthetic Discord payloads for the bilingual rendering tests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from emerit import net, share
from emerit.config import Settings
from emerit.i18n import Lang

GOLDEN = Path(__file__).parent / "golden" / "discord_messages.json"


def dump(samples: dict[str, Any]) -> str:
    """Le texte de l'image de référence : un message par clé, triées, lisible dans un diff."""
    return json.dumps(samples, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def with_influence_units(samples: dict[str, Any]) -> dict[str, Any]:
    """Apply the deliberate BGS wording changes to the historical French golden samples."""
    data = json.loads(json.dumps(samples, ensure_ascii=False))

    # The formatted conflict kind is part of the old sentence, so match its fixed surrounding text.
    def update(value: Any) -> Any:
        if isinstance(value, str):
            value = value.replace(" pts", " pt infl.")
            value = value.replace("Le contrôle est en jeu : un conflit (", "Contrôle en jeu : conflit (")
            return value.replace(") éclate quand deux factions se rejoignent.", ") si deux factions se rejoignent.")
        if isinstance(value, list):
            return [update(item) for item in value]
        if isinstance(value, dict):
            return {key: update(item) for key, item in value.items()}
        return value

    for key in data:
        if key.startswith("approach.") or key in ("auto_preview.bgs.alerts", "sent.1", "preview.approach"):
            data[key] = update(data[key])
        elif key in ("auto_preview.bgs.report", "sent.3"):
            fields = data[key]["embeds"][3]["fields"]
            for field in fields:
                if field["name"].startswith("Maison · Rivale"):
                    field["name"], field["value"] = update(field["name"]), update(field["value"])

    def annotate_bgs_points(value: Any) -> Any:
        if isinstance(value, str):
            # This historical synthetic sample uses decimal influence points and integer Powerplay points.
            return re.sub(r"(?<![\d ])([+−-]?\d+,\d) pts\b", r"\1 pt infl.", value)
        if isinstance(value, list):
            return [annotate_bgs_points(item) for item in value]
        if isinstance(value, dict):
            return {key: annotate_bgs_points(item) for key, item in value.items()}
        return value

    for key in data:
        if key.startswith("card.faction_") or key in ("digest.bgs", "auto_preview.bgs.report", "sent.3"):
            data[key] = annotate_bgs_points(data[key])

    def add_table_legend(value: Any) -> Any:
        if isinstance(value, str):
            value = value.replace(
                "<b>Factions</b><br><pre", "<b>Factions · influence (%) / variation au tick (pt infl.)</b><br><pre"
            )
            return value.replace(
                '<pre style="margin:2px 0">',
                "<pre style=\"margin:2px 0; font-family:Consolas,'DejaVu Sans Mono','Liberation Mono',Menlo,'Courier New',monospace; font-size:100%\">",
            )
        if isinstance(value, list):
            return [add_table_legend(item) for item in value]
        if isinstance(value, dict):
            result = {key: add_table_legend(item) for key, item in value.items()}
            if result.get("name") == "Factions" and str(result.get("value", "")).startswith("```"):
                result["name"] = "Factions · influence (%) / variation au tick (pt infl.)"
            return result
        return value

    data = add_table_legend(data)
    if "approach.systems" in data:
        embeds = data["approach.systems"]["embeds"]
        data["approach.systems"]["embeds"] = [
            *embeds[:8],
            {
                "title": "Et 3 autres systèmes",
                "description": "Lointain 7, Lointain 8, Lointain 9",
                "color": 15703847,
                "footer": {"text": "Emerit · données EDDN, publiques · envoi automatique"},
                "timestamp": "2026-09-29T12:00:00Z",
            },
        ]
    return data


def strategy_samples(settings: Settings, monkeypatch: pytest.MonkeyPatch, lang: Lang = share.FRENCH) -> dict[str, Any]:
    from tests.test_alerts import HOOK_BGS, Discord, _engine
    from tests.test_share import HOOK
    from tests.test_strategy import NOW, _history, _universe

    conn = _universe(settings)
    _history(conn)
    conn.close()
    engine = _engine(settings, [NOW])
    discord = Discord()
    monkeypatch.setattr(net, "_default_opener", discord)
    out: dict[str, Any] = {}
    try:
        engine.set_webhook("powerplay", HOOK)
        engine.set_webhook("bgs", HOOK_BGS)
        for kind in share.KINDS:  # la langue de chaque salon (C3) : celle de l'interface au lien, sinon celle demandée
            if engine.webhook_language(kind) != lang.code:
                engine.set_webhook_language(kind, lang.code)
        # The reference messages predate territory restrictions for both bots.
        for kind in share.KINDS:
            engine.set_auto_share(kind, {"controlled_only": False, "alerts": True, "report": True})
        for kind in share.KINDS:
            preview = engine.auto_preview(kind)
            out[f"auto_preview.{kind}.alerts"] = preview["alerts"]
            out[f"auto_preview.{kind}.report"] = preview["report"]
            out[f"digest.{kind}"] = engine.digest_payload(kind)
        start = len(discord.requests)
        engine._job_discord()
        for index, (_method, _url, body) in enumerate(discord.since(start)):
            out[f"sent.{index}"] = body
        view = engine.strategy()
        for section in view["sections"]:
            for card in section["cards"]:
                detail = engine.strategy_detail(int(card["address"])) if share.card_kind(card) == "bgs" else None
                out[f"card.{section['key']}.{card['name']}"] = share.card_message(card, detail, NOW, lang=lang)
        # Keep this historical golden corpus fixed to its original three destinations.
        for kind in ("powerplay", "bgs", "activity"):
            out[f"hello.{kind}"] = share.hello_message(kind, lang=lang)
    finally:
        engine.stop()
    return out


def activity_samples(settings: Settings, lang: Lang = share.FRENCH) -> dict[str, Any]:
    from tests.test_contribution import NOW, _prepare, _summary

    conn = _prepare(settings)
    data = _summary(conn)
    conn.close()
    return {
        "activity.all": share.activity_report(data, signature="CMDR Test", now=NOW, lang=lang),
        "activity.targets": share.activity_report(data, scope="targets", now=NOW, lang=lang),
    }


def variant_samples(settings: Settings, lang: Lang = share.FRENCH) -> dict[str, Any]:
    from emerit import strategy
    from emerit.powerplay import iso_utc
    from tests.test_alerts import approach_data
    from tests.test_strategy import NOW, RULES, _history, _prefs, _universe

    conn = _universe(settings)
    _history(conn)
    try:
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        view["squad_systems"] = []
        defend = [card for section in view["sections"] if section["key"] == "defend_now" for card in section["cards"]]
        approach = approach_data(conn)
    finally:
        conn.close()
    out: dict[str, Any] = {}
    out["defense.new"] = share.defense_alert([{**card, "reason": "nouvelle"} for card in defend], view, NOW, lang=lang)
    out["defense.worse"] = share.defense_alert(
        [{**defend[0], "reason": "aggravation", "previous": 1}], view, NOW, lang=lang
    )
    out["defense.reminder"] = share.defense_alert(
        [{**card, "reason": "rappel"} for card in defend], view, NOW, lang=lang
    )
    many = [
        {**defend[index % len(defend)], "name": f"Système {index}", "address": 900 + index, "reason": "nouvelle"}
        for index in range(12)
    ]
    out["defense.many"] = share.defense_alert(many, view, NOW, lang=lang)
    out["approach.one"] = share.approach_alert([approach], NOW, lang=lang)
    out["approach.ahead"] = share.approach_alert(
        [dict(approach, gap=-0.02, reason="aggravation", previous=1, level=3)], NOW, lang=lang
    )
    twin = dict(approach, rival="Autre", rival_label="Autre", key="x", gap=-0.01)
    out["approach.group"] = share.approach_alert([approach, twin], NOW, lang=lang)
    out["approach.systems"] = share.approach_alert(
        [dict(approach, address=1000 + index, name=f"Lointain {index}", reason="rappel") for index in range(11)],
        NOW,
        lang=lang,
    )
    report = share.powerplay_report(view, (), NOW, lang=lang)
    out["report.recap"] = share.recap(report, 7, iso_utc(NOW), lang=lang)
    out["markdown.cut"] = share.to_markdown(out["defense.many"], lang=lang)
    out["markdown.full"] = share.to_markdown(report, limit=None, lang=lang)
    out["preview.approach"] = share.preview_html(out["approach.group"], NOW, lang=lang)
    out["preview.report"] = share.preview_html(report, NOW, lang=lang)
    return out


def activity_variants(settings: Settings, lang: Lang = share.FRENCH) -> dict[str, Any]:
    """Le rapport personnel sans signature et avec une signature qui s'élide (« Bilan d'Arissa »)."""
    from tests.test_contribution import NOW, _prepare, _summary

    conn = _prepare(settings)
    data = _summary(conn)
    conn.close()
    return {
        "activity.unsigned": share.activity_report(data, now=NOW, lang=lang),
        "activity.elided": share.activity_report(data, signature="Arissa", now=NOW, lang=lang),
    }


def c1_samples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: Lang = share.FRENCH) -> dict[str, Any]:
    out = samples(tmp_path / "base", monkeypatch, lang)
    for name, build in (("variants", variant_samples), ("activity", activity_variants)):
        journal_dir = tmp_path / name / "journal"
        journal_dir.mkdir(parents=True)
        settings = Settings(
            journal_dir=journal_dir,
            data_dir=tmp_path / name / "data",
            eddn_enabled=False,
            journal_poll_seconds=0.01,
            power="Arissa Lavigny-Duval",
            reference_system="Kamadhenu",
        )
        out.update(build(settings, lang))
    return out


GOLDEN_C1 = Path(__file__).parent / "golden" / "discord_c1.json"


def samples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: Lang = share.FRENCH) -> dict[str, Any]:
    """Tous les messages, chaque univers dans son dossier (les deux ne se mêlent pas), dans `lang`."""
    out: dict[str, Any] = {}
    for name, build in (("strategy", strategy_samples), ("activity", None)):
        journal_dir = tmp_path / name / "journal"
        journal_dir.mkdir(parents=True)
        settings = Settings(
            journal_dir=journal_dir,
            data_dir=tmp_path / name / "data",
            eddn_enabled=False,
            journal_poll_seconds=0.01,
            power="Arissa Lavigny-Duval",
            reference_system="Kamadhenu",
        )
        if build is not None:
            out.update(build(settings, monkeypatch, lang))
        else:
            out.update(activity_samples(settings, lang))
    return out
