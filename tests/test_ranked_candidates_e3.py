"""E3 producer transport and canonical behavior on synthetic local data."""

import json

import pytest


def test_messages_facades_keep_exact_public_hooks(monkeypatch):
    from emerit import candidates
    from emerit import rank_prose as prose

    calls = []
    returned = object()
    conn, settings, rules = object(), object(), object()
    source = prose.RuleSource(rules, True)

    def generate_hook(*args, **kwargs):
        calls.append(("generate", args, kwargs, prose.rules_source_for(rules)))
        return returned

    def one_hook(*args, **kwargs):
        calls.append(("one", args, kwargs, prose.rules_source_for(rules)))
        return returned

    def system_hook(*args, **kwargs):
        calls.append(("system", args, kwargs, prose.rules_source_for(rules)))
        return returned

    monkeypatch.setattr(candidates, "generate", generate_hook)
    monkeypatch.setattr(candidates, "evaluate_one", one_hook)
    monkeypatch.setattr(candidates, "evaluate_system", system_hook)
    assert candidates.generate_messages(conn, settings, rules, rules_source=source) is returned
    assert candidates.evaluate_one_messages(conn, 100, "Opaque Name", settings, rules, rules_source=source) is returned
    assert (
        candidates.evaluate_system_messages(conn, 100, "Opaque Name", settings, rules, None, None, rules_source=source)
        is returned
    )
    assert [call[0] for call in calls] == ["generate", "one", "system"]
    assert all(call[3] is source for call in calls)
    assert all("rules_source" not in call[2] and "prose" not in call[2] for call in calls)
    assert calls[0][1][:3] == (conn, settings, rules)
    assert calls[1][1][:5] == (conn, 100, "Opaque Name", settings, rules)
    assert calls[2][1][:7] == (conn, 100, "Opaque Name", settings, rules, None, None)
    assert not prose.is_structured()


def test_foreign_row_protocol_receives_no_extra_getters():
    from emerit import candidates, i18n
    from emerit import rank_prose as prose

    expected = {"opaque": object()}
    calls = []

    class Foreign:
        def as_row(self):
            calls.append("as_row")
            return expected

        def __getattr__(self, name):
            raise AssertionError("Foreign field was read: " + name)

    value = Foreign()
    context = prose.RankProseContext(i18n.lang("en"), "fr")
    assert candidates.materialize_candidate(value, context) is value
    assert calls == []
    assert candidates.candidate_row(value, context) is expected
    assert calls == ["as_row"]


def test_point_transport_preserves_only_owned_leaves_and_native_schema():
    from dataclasses import fields

    from emerit import checks
    from emerit import rank_prose as prose

    expected = ["text", "label", "detail", "kind", "automatic", "commands", "mining"]
    assert [item.name for item in fields(checks.Point)] == expected
    assert type(checks.SIGNATURE) is int and checks.SIGNATURE == 1
    with prose.structured():
        text, label, detail = prose.text("text owned"), prose.text("label owned"), prose.text("detail owned")
    data = {
        "text": text,
        "label": label,
        "detail": detail,
        "kind": "opaque",
        "commands": ("command 1",),
        "automatic": 2,
        "mining": 0,
    }
    plain = checks.Point.from_dict(data)
    assert (plain.text, plain.label, plain.detail) == ("text owned", "label owned", "detail owned")
    with prose.structured():
        transported = checks.Point.from_dict(data)
    assert transported.text is text and transported.label is label and transported.detail is detail
    assert transported.kind == plain.kind == "opaque"
    assert transported.commands == plain.commands == ("command 1",)
    assert transported.automatic is plain.automatic is True
    assert transported.mining is plain.mining is False


def test_foreign_message_subclasses_keep_native_format_and_string_refusals():
    from emerit import candidates, checks
    from emerit import rank_prose as prose
    from emerit.msg import Arg

    calls = []

    class Foreign(Arg):
        def __format__(self, spec):
            calls.append(("format", spec))
            raise TypeError("foreign format refused")

        def __str__(self):
            calls.append(("str",))
            return "opaque external prose"

        def render(self, *_args):
            raise AssertionError("Foreign argument was rendered")

    value = Foreign()
    for structured in (False, True):
        if structured:
            with prose.structured():
                with pytest.raises(TypeError, match="foreign format refused"):
                    candidates._rank_native(value)
                point = checks.Point.from_dict({"text": value, "label": value, "detail": value})
        else:
            with pytest.raises(TypeError, match="foreign format refused"):
                candidates._rank_native(value)
            point = checks.Point.from_dict({"text": value, "label": value, "detail": value})
        assert (point.text, point.label, point.detail) == ("opaque external prose",) * 3
    assert calls == [("format", ""), ("str",), ("str",), ("str",)] * 2


def test_foreign_method_keeps_the_single_native_lookup_and_opaque_reason():
    from emerit import candidates, terms
    from emerit import rank_prose as prose
    from emerit.rules import load_rules

    calls = []

    class Method(str):
        def __hash__(self):
            calls.append("hash")
            return super().__hash__()

    method = Method("laser")
    assert candidates._method_name(method) == "laser"
    assert calls == ["hash"]
    rules = load_rules()
    args = ("bromellite", method, ("icy",), [], ("metallic",), frozenset({"laser"}), rules)
    with terms.using("en"):
        native = candidates._incompatible_reason(*args)
        with prose.structured():
            opaque = candidates._incompatible_reason(*args)
        assert type(opaque) is str and opaque == native


def test_materializer_copies_closed_leaves_and_strips_only_three_facts():
    from dataclasses import fields

    from emerit import candidates, checks, i18n
    from emerit import rank_prose as prose

    assert len(fields(candidates.Candidate)) == 95
    with prose.structured():
        owned = prose.text("owned leaf")
    opaque = object()
    evidence = {
        "opaque": opaque,
        "reason_points": [{"kind": "opaque", "text": owned}],
        "site_display": {"kind": "body", "short": owned},
        "rate_reference": {"targets": ["opaque target"]},
        "activity_display": {"activity": {"body": owned, "warning": None}},
        "site_names": ["Opaque Body Name"],
        "third_party_fact": {"short": owned},
    }
    candidate = candidates.Candidate(
        100,
        "Opaque System Name",
        reasons=[owned],
        checklist=[owned],
        check_points=[checks.Point(owned, owned)],
        evidence=evidence,
    )
    context = prose.RankProseContext(i18n.lang("en"), "fr")
    projected = candidates.materialize_candidate(candidate, context)
    assert type(projected) is candidates.Candidate and projected is not candidate
    assert projected.system_name == "Opaque System Name"
    assert projected.reasons == ["owned leaf"] and candidate.reasons[0] is owned
    assert projected.check_points[0].text == "owned leaf"
    assert projected.evidence["opaque"] is opaque
    assert projected.evidence["site_names"] == ["Opaque Body Name"]
    assert projected.evidence["third_party_fact"] is evidence["third_party_fact"]
    assert projected.evidence["site_display"]["short"] == "owned leaf"
    assert projected.evidence["activity_display"]["activity"]["body"] == "owned leaf"
    canonical = candidates.canonical_candidate(candidate, "fr")
    assert all(key not in canonical.evidence for key in ("site_display", "rate_reference", "activity_display"))
    assert canonical.evidence["third_party_fact"] is evidence["third_party_fact"]
    assert all(key in candidate.evidence for key in ("site_display", "rate_reference", "activity_display"))


@pytest.mark.parametrize("terms_code", ("fr", "en"))
def test_native_and_structured_ranking_have_the_same_canonical_row(conn, settings, monkeypatch, terms_code):
    from datetime import datetime

    from emerit import candidates, i18n, terms
    from emerit import rank_prose as prose
    from emerit.rules import load_rules
    from tests.test_candidates import NOW, _market, _populate, _station

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(candidates, "datetime", Clock)
    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    _populate(conn)
    _station(conn, 1002, 100, "Opaque Alternative", "L")
    _market(conn, 1002, "platinum", 50_000, 9000, 1)
    _market(conn, 1002, "bromellite", 70_000, 9000, 1)
    with prose.capture_rules() as received:
        rules = load_rules()
    source = received.source_for(rules)
    with terms.using(terms_code):
        native = candidates.evaluate_one(conn, 100, "Alpha", settings, rules, now=NOW)
        structured = candidates.evaluate_one_messages(conn, 100, "Alpha", settings, rules, now=NOW, rules_source=source)
        canonical = candidates.canonical_candidate(structured, terms_code).as_row()
        expected = native.as_row()
        assert expected["system_factor_max_label"] == "Zemina Torval en SSP et BFP Standard"
        assert expected["evidence"]["system_factor_max_label"] == "Zemina Torval en SSP et BFP Standard"
        # E3-254 changes only the two received game-term leaves in structured prose.
        label = f"Zemina Torval en SSP et BFP {terms.term('penalty_level', 'standard', terms_code)}"
        expected = {
            **expected,
            "system_factor_max_label": label,
            "evidence": {**expected["evidence"], "system_factor_max_label": label},
        }
        assert canonical == expected
        assert structured.as_row() == canonical
        for ui_code in ("fr", "en"):
            context = prose.RankProseContext(i18n.lang(ui_code), terms_code)
            row = candidates.candidate_row(structured, context)
            json.dumps(row, ensure_ascii=False)
            assert row["system_name"] == "Alpha"
            assert row["evidence"]["site_display"] == {"kind": "ring", "site": "Alpha 2 A Ring"}
            assert row["evidence"]["mining_quote"]["laser_hotspot_status"] == "unknown"
            assert "rate_reference" in row["evidence"]
            assert row["score"] == canonical["score"]
    # The private direct protocol keeps captured terms across a global change.
    with terms.using("en" if terms_code == "fr" else "fr"):
        assert structured.as_row() == canonical


def test_loader_provenance_uses_the_returned_object_and_keeps_custom_text_opaque(tmp_path):
    from dataclasses import replace
    from pathlib import Path

    from emerit import candidates
    from emerit import rank_prose as prose
    from emerit import rules as rules_module
    from emerit.msg import Rule

    custom = tmp_path / "synthetic-rules.toml"
    public_file = Path(rules_module.__file__).parent / "data" / "game_rules.toml"
    custom.write_bytes(public_file.read_bytes())
    with prose.capture_rules() as receipt:
        bundled = rules_module.load_rules()
        external = rules_module.load_rules(custom)
    assert receipt.source_for(bundled).bundled is True
    assert receipt.source_for(external).bundled is False
    assert receipt.source_for(replace(bundled)) is None
    key = next(key for key, activity in bundled.activities.items() if activity.followed_faction_reason)
    faction = "Opaque faction {braces}"
    with prose.structured(receipt.source_for(bundled)):
        owned = candidates._followed_reason(bundled, key, faction)
    with prose.structured(receipt.source_for(external)):
        opaque = candidates._followed_reason(external, key, faction)
    assert prose.is_owned(owned) and type(owned.value) is Rule and type(opaque) is str
    assert prose.render(owned, prose.canonical("fr")) == opaque
    with prose.structured(receipt.source_for(bundled)):
        # A distinct object with equal fields has no loader receipt.
        foreign = replace(bundled)
        assert type(candidates._followed_reason(foreign, key, faction)) is str


@pytest.mark.parametrize("power", (None, "Aisling Duval", "Li Yong-Rui"))
def test_jurisdiction_body_is_composed_without_parsing_a_rendered_warning(power):
    from emerit import bgs
    from emerit import rank_prose as prose
    from emerit.msg import Msg

    faction = "Opaque faction {braces}"
    raw = bgs.jurisdiction_warning(faction, power)
    empty = bgs.jurisdiction_detail_msg(faction, power, None)
    combined = bgs.jurisdiction_detail_msg(faction, power, Msg("owned detail."))
    assert prose.render(empty, prose.canonical("fr")) == raw
    assert prose.render(combined, prose.canonical("fr")) == raw[:-1] + " ; owned detail."


@pytest.mark.parametrize("terms_code", ("fr", "en"))
@pytest.mark.parametrize("body_name", (None, "Tau aucun état"))
def test_planetary_fallback_is_owned_but_a_real_name_stays_opaque(conn, settings, monkeypatch, terms_code, body_name):
    from emerit import candidates, i18n, terms
    from emerit import rank_prose as prose
    from emerit.rules import load_rules
    from emerit.storage import repo
    from tests.test_candidates import NOW, _ago, _market, _station, _system

    monkeypatch.setattr(candidates, "now_iso", lambda: NOW.isoformat())
    _system(conn, 995, "Tau", "Edmund Mahon", "Fortified")
    repo.upsert_body(
        conn, 995, "Tau", 77, body_name, "Rocky body", "rocky", True, 120.0, 0.3, _ago(4), "synthetic-scan"
    )
    repo.upsert_body_mining_locations(conn, 995, "Tau", 77, body_name, 3, _ago(3), "synthetic-scan")
    _station(conn, 9951, 995, "Opaque Landing", "L")
    _market(conn, 9951, "bastnasite", 90000, 3000, 2)
    _market(conn, 9951, "helium3", 40000, 3000, 2)
    with prose.capture_rules() as received:
        rules = load_rules()
    with terms.using(terms_code):
        kwargs = {"now": NOW, "methods": frozenset({"planetary"})}
        native = candidates.evaluate_one(conn, 995, "Tau", settings, rules, **kwargs)
        structured = candidates.evaluate_one_messages(
            conn, 995, "Tau", settings, rules, rules_source=received.source_for(rules), **kwargs
        )
        canonical = candidates.canonical_candidate(structured, terms_code).as_row()
        expected = native.as_row()
        assert expected["system_factor_max_label"] == "Zemina Torval en SSP et BFP Standard"
        assert expected["evidence"]["system_factor_max_label"] == "Zemina Torval en SSP et BFP Standard"
        # E3-254 changes only the two received game-term leaves in structured prose.
        label = f"Zemina Torval en SSP et BFP {terms.term('penalty_level', 'standard', terms_code)}"
        expected = {
            **expected,
            "system_factor_max_label": label,
            "evidence": {**expected["evidence"], "system_factor_max_label": label},
        }
        assert canonical == expected
        assert structured.as_row() == canonical
        for ui_code in ("fr", "en"):
            context = prose.RankProseContext(i18n.lang(ui_code), terms_code)
            row = candidates.candidate_row(structured, context)
            json.dumps(row, ensure_ascii=False)
            fact = row["evidence"]["site_display"]
            assert fact["kind"] == "body" and fact["body_id"] == 77
            assert fact["name"] == body_name
            assert fact["short"] == ("aucun état" if body_name else None)
            if body_name:
                assert row["evidence"]["bodies"][0]["short"] == "aucun état"
            assert row["best_sell_price"] == canonical["best_sell_price"]
            run = candidates.store(conn, settings, [structured], {}, prose=context)
            parameters = json.loads(repo.latest_candidate_run(conn)["parameters"])
            assert parameters["prose_language"] == ui_code
            assert parameters["terms"] == terms_code
            assert type(parameters["prose_version"]) is int and parameters["prose_version"] == 1
            assert candidates.rerank_messages(conn, run, frozenset()) == 1
        candidates.store(conn, settings, [structured], {})
        parameters = json.loads(repo.latest_candidate_run(conn)["parameters"])
        assert parameters["prose_language"] == "fr" and parameters["terms"] == terms_code
