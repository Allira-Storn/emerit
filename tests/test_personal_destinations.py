# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Four synthetic endpoints and immutable personal-part routing, without Qt."""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import replace

import pytest

from emerit import alerts, bgs_factions, i18n, net, share, vault
from emerit.app.engine import AppEngine, RecapSuperseded
from emerit.cli import cmd_share
from emerit.powerplay import iso_utc
from emerit.storage import db, repo
from tests.test_bgs_mission_facts import NOW, POWER, effect, influence, mission, seed

KINDS = ("powerplay", "bgs", "activity_powerplay", "activity_bgs", "activity")
HOOKS = {kind: f"https://discord.com/api/webhooks/{1000 + index}/Synthetic_{kind}" for index, kind in enumerate(KINDS)}
EVENTS = [
    mission(
        effect("Empire Ally", influence(11, "UpGood", "++")),
        effect("Federal Main", influence(12, "DownBad", "+")),
        giver="BGS Only Giver",
    ),
    {"event": "Location", "SystemAddress": 11, "StarSystem": "Eleven"},
    {"event": "PowerplayMerits", "Power": POWER, "MeritsGained": 90, "TotalMerits": 90},
    {"event": "Location", "SystemAddress": 12, "StarSystem": "Twelve"},
    {"event": "PowerplayMerits", "Power": POWER, "MeritsGained": 10, "TotalMerits": 100},
]


@pytest.fixture
def engine(settings, conn, monkeypatch):
    seed(conn, copy.deepcopy(EVENTS))
    repo.set_strategy_target(conn, "squad", "11", "Eleven", iso_utc(NOW), system_address=11)
    settings = replace(settings, jobs_enabled=False, http_min_interval_seconds=0)
    monkeypatch.setattr(net, "now_iso", lambda: iso_utc(NOW))
    instance = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    monkeypatch.setattr(instance, "commander_name", lambda: None)
    monkeypatch.setattr(instance, "_followed_faction", lambda _conn: (None, None))
    original = instance._client

    def client(connection):
        value = original(connection)
        value._clock = lambda: 0.0
        return value

    monkeypatch.setattr(instance, "_client", client)
    yield instance
    instance.stop()


def store(engine, **values):
    connection = db.connect(engine.settings.db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        for key, value in values.items():
            repo.set_meta(connection, key, value)
        connection.execute("COMMIT")
    finally:
        connection.close()


def links(engine, pp="fr", bgs="en"):
    values = {share.WEBHOOK_META_KEYS[kind]: vault.protect(url) for kind, url in HOOKS.items()}
    values.update({share.LANGUAGE_META_KEYS["activity_powerplay"]: pp, share.LANGUAGE_META_KEYS["activity_bgs"]: bgs})
    store(engine, **values)


class Response:
    def __init__(self, manual):
        self.status = 200 if manual else 204
        self.manual = manual
        self.done = False

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        if self.done:
            return b""
        self.done = True
        return b'{"id":"42"}' if self.manual else b""


@pytest.fixture
def transport(monkeypatch):
    sent = []

    def opener(request, _timeout):
        sent.append((request.get_method(), request.full_url, json.loads(request.data)))
        return Response(getattr(request, "_emerit_manual_no_redirect", False))

    monkeypatch.setattr(net, "_default_opener", opener)
    return sent


def send(engine, document):
    return engine.share_send(
        document["kind"],
        document["payload"],
        expected_generation=document["identity"]["generation"],
        expected_route_revision=document["route_revision"],
    )


def test_canonical_destinations_and_legacy_storage_are_distinct():
    assert share.KINDS == ("powerplay", "bgs")
    assert share.CURRENT_WEBHOOK_KINDS == KINDS[:4]
    assert share.WEBHOOK_KINDS == KINDS
    assert len(set(share.WEBHOOK_META_KEYS.values())) == 5
    assert share.KIND_LABELS["powerplay"] == "Powerplay" and share.KIND_LABELS["bgs"] == "BGS"


@pytest.mark.parametrize("pp,bgs", [("fr", "en"), ("en", "fr")])
def test_two_documents_receive_one_fact_identity_and_independent_languages(engine, pp, bgs):
    links(engine, pp, bgs)
    legacy = engine.recap("today")
    before = copy.deepcopy(legacy)
    before["report_lang"] = legacy["report_lang"]
    for key in ("bgs_factions", "mission_factions"):
        before[key]["report_lang"] = legacy[key]["report_lang"]
    result = engine.recap_for_ui("today")
    assert set(result) == {
        "period",
        "activity",
        "computed_at",
        "identity",
        "bgs_factions",
        "mission_factions",
        "personal_reports",
    }
    assert result["activity"] == legacy["activity"] and legacy == before
    assert result["bgs_factions"]["report_lang"].code == result["mission_factions"]["report_lang"].code == bgs
    assert result["bgs_factions"]["identity"] == result["mission_factions"]["identity"] == result["identity"]
    assert set(result["personal_reports"]) == {"powerplay", "bgs"}
    for part, code in (("powerplay", pp), ("bgs", bgs)):
        document = result["personal_reports"][part]
        assert set(document) == {
            "kind",
            "part",
            "configured",
            "report_lang",
            "payload",
            "computed_at",
            "identity",
            "route_revision",
            "address_revision",
        }
        assert document["kind"] == "activity_" + part and document["part"] == part
        assert document["configured"] is True and document["report_lang"].code == code
        assert document["computed_at"] == iso_utc(NOW) and document["identity"] == result["identity"]
        assert len(document["route_revision"]) == 64
        assert document["address_revision"] == engine.webhooks(include_saved=True)[document["kind"]]["revision"]
        assert document["address_revision"] != document["route_revision"]
        assert "Synthetic_activity" not in json.dumps(document["payload"])
    pp_text = json.dumps(result["personal_reports"]["powerplay"]["payload"], ensure_ascii=False)
    bgs_text = json.dumps(result["personal_reports"]["bgs"]["payload"], ensure_ascii=False)
    assert "Empire Ally" not in pp_text and "Federal Main" not in pp_text and "BGS Only Giver" not in pp_text
    assert "Empire Ally" in bgs_text and "Federal Main" in bgs_text
    assert "100" in pp_text and "90" in pp_text
    assert engine.recap("today") is legacy


@pytest.mark.parametrize("part", ["powerplay", "bgs"])
@pytest.mark.parametrize("scope", ["all", "targets"])
def test_part_scope_is_received_with_exact_destination_and_target_membership(engine, part, scope):
    links(engine)
    document = engine.recap_part_report("today", part, scope)
    assert set(document) == {
        "period",
        "scope",
        "kind",
        "part",
        "configured",
        "report_lang",
        "payload",
        "computed_at",
        "identity",
        "route_revision",
        "address_revision",
    }
    assert (document["part"], document["scope"], document["kind"]) == (part, scope, "activity_" + part)
    text = json.dumps(document["payload"], ensure_ascii=False)
    if part == "bgs":
        assert "Empire Ally" in text
        assert ("Federal Main" in text) is (scope == "all")
    else:
        assert "Empire Ally" not in text and "Federal Main" not in text
        assert ("Twelve" in text) is (scope == "all")
        assert "90" in text


@pytest.mark.parametrize("kind", KINDS[:4])
def test_four_explicit_sends_use_only_their_own_endpoint(engine, transport, kind):
    links(engine)
    payload = share.hello_message(kind, lang=i18n.lang("fr"))
    engine.share_send(kind, payload)
    assert transport == [("POST", HOOKS[kind] + "?wait=true", payload)]


@pytest.mark.parametrize("part", ["powerplay", "bgs"])
@pytest.mark.parametrize("change", ["address", "language", "clear"])
def test_committed_route_change_before_projection_callback_refuses_queued_send(engine, transport, part, change):
    links(engine)
    document = engine.recap_part_report("today", part)
    generation = engine.recap_generation()
    kind = document["kind"]
    if change == "language":
        store(engine, **{share.LANGUAGE_META_KEYS[kind]: "en" if part == "powerplay" else "fr"})
    else:
        store(engine, **{share.WEBHOOK_META_KEYS[kind]: vault.protect(HOOKS["bgs"]) if change == "address" else ""})
    assert engine.recap_generation() == generation  # COMMIT happened; after callback has not run.
    with pytest.raises(RecapSuperseded):
        send(engine, document)
    assert transport == []


@pytest.mark.parametrize("part", ["powerplay", "bgs"])
def test_unconfigured_personal_destination_does_not_inherit_legacy_or_public_link(engine, transport, part):
    store(
        engine,
        **{
            share.WEBHOOK_META_KEYS["activity"]: vault.protect(HOOKS["activity"]),
            share.WEBHOOK_META_KEYS[part]: vault.protect(HOOKS[part]),
        },
    )
    document = engine.recap_part_report("today", part)
    assert document["configured"] is False
    with pytest.raises(share.ShareError):
        send(engine, document)
    assert transport == []
    state = engine.webhooks(include_saved=True)
    assert state["activity"]["saved"] is True and state[document["kind"]]["saved"] is False
    assert "saved" not in engine.webhooks()["activity"]


@pytest.mark.parametrize("kind", ["activity_powerplay", "activity_bgs"])
@pytest.mark.parametrize("operation", ["set", "language", "clear"])
def test_personal_settings_invalidate_recap_without_requesting_public_automation(engine, monkeypatch, kind, operation):
    engine.set_webhook(kind, HOOKS[kind])
    generation = engine.recap_generation()
    requested = []
    monkeypatch.setattr(engine, "_request_safely", lambda *args, **kwargs: requested.append((args, kwargs)))
    if operation == "set":
        engine.set_webhook(kind, HOOKS[kind])
    elif operation == "language":
        engine.set_webhook_language(kind, "en")
    else:
        engine.set_webhook(kind, None)
    assert engine.recap_generation() == generation + 1
    assert requested == []


@pytest.mark.parametrize("kind", ["activity", "activity_powerplay", "activity_bgs"])
def test_explicit_legacy_and_new_cli_parts_keep_separate_endpoints(engine, transport, kind, monkeypatch):
    links(engine)
    monkeypatch.setattr("emerit.journal.identity.commander_name", lambda _path: None)
    kwargs = {} if kind == "activity" else {"part": kind.removeprefix("activity_")}
    assert cmd_share(engine.settings, "activity", now=NOW, yes=True, **kwargs) == 0
    assert len(transport) == 1 and transport[0][1] == HOOKS[kind] + "?wait=true"
    text = json.dumps(transport[0][2], ensure_ascii=False)
    if kind == "activity_powerplay":
        assert "Empire Ally" not in text and "Federal Main" not in text
    if kind == "activity_bgs":
        assert "Empire Ally" in text and "Federal Main" in text


def test_target_subset_preserves_input_and_counts_shared_event_once(engine):
    result = engine.recap_for_ui("today")
    snapshot = result["bgs_factions"]
    original = copy.deepcopy(snapshot)
    original["report_lang"] = snapshot["report_lang"]
    subset = bgs_factions.subset_systems(snapshot, frozenset({11}))
    assert snapshot == original and subset["report_lang"] is snapshot["report_lang"]
    assert subset["facts"]["coverage"]["event_count"] == 1
    assert subset["facts"]["factions"] == [{"key": "empireally", "name": "Empire Ally"}]
    assert all(a["system_address"] == 11 for e in subset["facts"]["events"] for a in e["assignments"])
    empty = bgs_factions.subset_systems(snapshot, frozenset())
    assert empty["facts"]["coverage"]["event_count"] == 0 and empty["facts"]["events"] == []


@pytest.mark.parametrize("part,scope", [("missing", "all"), (True, "all"), ("bgs", "bgs"), ("powerplay", "missing")])
def test_invalid_new_part_or_scope_never_acquires(engine, monkeypatch, part, scope):
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("invalid choice must not acquire SQL"))
    with pytest.raises(ValueError):
        engine.recap_part_report("today", part, scope)


def test_guarded_send_closes_route_reader_and_never_reloads_the_url(engine, monkeypatch, transport):
    links(engine)
    document = engine.recap_part_report("today", "bgs")
    original = engine._read
    closed = []

    class Read:
        def __init__(self):
            self.connection = original()

        def execute(self, *args, **kwargs):
            return self.connection.execute(*args, **kwargs)

        def close(self):
            self.connection.close()
            closed.append(True)

    monkeypatch.setattr(engine, "_read", Read)
    monkeypatch.setattr(engine, "_webhook_url", lambda _kind: pytest.fail("guarded send must not reread its URL"))
    original_send = share.send_manual
    calls = []

    def checked_send(client, url, payload):
        calls.append(True)
        assert closed == [True]
        acquired = []

        def other_thread():
            got = engine._recap_lock.acquire(blocking=False)
            acquired.append(got)
            if got:
                engine._recap_lock.release()

        worker = threading.Thread(target=other_thread)
        worker.start()
        worker.join(1)
        assert not worker.is_alive() and acquired == [True]
        return original_send(client, url, payload)

    monkeypatch.setattr(share, "send_manual", checked_send)
    send(engine, document)
    assert calls == [True]
    assert transport[0][1] == HOOKS["activity_bgs"] + "?wait=true"


def pp_sample():
    part = {"kind": "reinforcement", "status": "ok", "counted_cp": 20, "system_cp": 100}
    total = {
        "total_merits": 100,
        "merits": {"reinforcement": 100},
        "cp": {"reinforcement": 20},
        "share": {"reinforcement": {"kind": "reinforcement", "merits": 100, "cp": 20, "share": 0.2, "system_cp": 100}},
    }
    active = {
        "address": 1,
        "name": "Active",
        "power": POWER,
        "state": "Exploited",
        "merits": {"reinforcement": 100},
        "cp": {"reinforcement": 20},
        "share": {"reinforcement": part},
        "faction": {"missions": 999},
    }
    zero = {"address": 2, "name": "No PP", "merits": {}, "cp": {"reinforcement": 0, "undermining": 0, "acquisition": 0}}
    other = {**zero, "address": 4, "name": "BGS ONLY SYSTEM", "faction": {"missions": 300}}
    return {
        "power": POWER,
        "start": "2026-10-25T10:00:00Z",
        "end": "2026-10-25T12:00:00Z",
        "totals": total,
        "targets": copy.deepcopy(total),
        "period_label": "",
        "groups": [{"key": "squad", "systems": [active, zero]}, {"key": "other", "systems": [other]}],
        "idle_targets": [{"address": 3, "name": "Idle"}],
    }


def test_powerplay_document_preserves_whole_counter_state_and_inactive_target_text_without_bgs():
    summary = pp_sample()
    before = copy.deepcopy(summary)
    payload = share.personal_report(summary, part="powerplay", lang=i18n.lang("fr"), signature="Pilot", now=NOW)
    header, targets, detail = payload["embeds"]
    assert header["title"] == "📋 Bilan de Pilot · Bilan Powerplay"
    assert header["description"] == (
        f"Du <t:{int(NOW.timestamp()) - 7200}:f> au <t:{int(NOW.timestamp())}:f>\n"
        "**100 mérites** pour Arissa Lavigny-Duval : renforcement 100 (≈ 20 pts)\n"
        "Ton renforcement : ≈ 20 pts, 20 % du renforcement relevé dans les systèmes où tu as renforcé"
    )
    assert targets["description"] == "Sans mérite ni point Powerplay relevé : No PP, Idle"
    assert "3" in targets["title"]
    assert detail["fields"] == [
        {
            "name": "Active · Exploité d'Arissa Lavigny-Duval",
            "value": "renforcement 100 (≈ 20 pts)\nta part : 20 % du renforcement (≈ 20 / 100 pts)",
            "inline": False,
        }
    ]
    assert "BGS ONLY SYSTEM" not in json.dumps(payload)
    assert "999" not in json.dumps(payload) and "300" not in json.dumps(payload)
    assert summary == before


def test_powerplay_budget_discloses_omitted_rows_and_keeps_large_exact_merits():
    summary = pp_sample()
    huge = 10**85 + 123
    for key in ("totals", "targets"):
        summary[key]["total_merits"] = huge
        summary[key]["merits"]["reinforcement"] = huge
    template = summary["groups"][0]["systems"][0]
    rows = [
        {**copy.deepcopy(template), "address": 100 + i, "name": "Long active " + str(i) + "x" * 180} for i in range(24)
    ]
    summary["groups"][1]["systems"] = rows
    summary["groups"][0]["systems"] = []
    summary["idle_targets"] = [{"address": 500 + i, "name": "Inactive " + str(i)} for i in range(20)]
    payload = share.personal_report(summary, part="powerplay", lang=i18n.lang("fr"), signature="Pilot", now=NOW)
    assert f"{huge:,}".replace(",", " ") in payload["embeds"][0]["description"]
    target, details = payload["embeds"][1:]
    assert "20" in target["title"] and "8" in target["description"]
    retained = len(details.get("fields", []))
    assert retained <= 8 and details["description"] == f"Lignes supplémentaires dans Emerit : {24 - retained}"
    assert share._size(payload) <= share.LIMITS["total"]


def test_personal_links_alone_never_make_an_automatic_private_post(engine, transport):
    links(engine)
    assert engine._job_discord() == alerts.IDLE
    assert transport == []


@pytest.mark.parametrize("part", ["powerplay", "bgs"])
def test_unreadable_new_personal_link_has_no_legacy_or_public_fallback(engine, transport, part):
    links(engine)
    store(engine, **{share.WEBHOOK_META_KEYS["activity_" + part]: "UnreadableSyntheticCiphertext"})
    document = engine.recap_part_report("today", part)
    assert document["configured"] is False
    with pytest.raises(share.ShareError):
        send(engine, document)
    assert transport == []


@pytest.mark.parametrize("part", ["powerplay", "bgs"])
def test_effective_language_fallback_changes_the_send_revision(engine, transport, monkeypatch, part):
    links(engine)
    connection = db.connect(engine.settings.db_path)
    try:
        repo.delete_meta(connection, share.LANGUAGE_META_KEYS["activity_" + part])
    finally:
        connection.close()
    language = ["fr"]
    monkeypatch.setattr(alerts, "game_language", lambda _conn: language[0])
    document = engine.recap_part_report("today", part)
    generation = engine.recap_generation()
    language[0] = "en"
    with pytest.raises(RecapSuperseded):
        send(engine, document)
    assert engine.recap_generation() == generation and transport == []


@pytest.mark.parametrize("generation,revision", [(True, "a" * 64), (-1, "a" * 64), (0, "bad"), (None, "a" * 64)])
def test_invalid_send_guards_refuse_before_route_acquisition(engine, monkeypatch, generation, revision):
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("invalid guard must not acquire SQL"))
    with pytest.raises(ValueError):
        engine.share_send("activity_bgs", {}, expected_generation=generation, expected_route_revision=revision)


def test_bgs_target_scope_annotation_is_inside_the_single_canonical_budget(engine, monkeypatch):
    received = engine.recap_for_ui("today")
    calls = []
    original = share._payload

    def budget(kind, embeds, *, lang):
        assert embeds[0]["description"].startswith("cibles de l'escadron\n")
        assert share._size({"embeds": embeds}) <= share.LIMITS["total"]
        calls.append(kind)
        return original(kind, embeds, lang=lang)

    monkeypatch.setattr(share, "_payload", budget)
    share.personal_report(
        received["activity"],
        part="bgs",
        scope="targets",
        lang=i18n.lang("fr"),
        signature=received["bgs_factions"]["signature"],
        now=NOW,
        bgs_snapshot=received["bgs_factions"],
    )
    assert calls == ["activity_bgs"]
