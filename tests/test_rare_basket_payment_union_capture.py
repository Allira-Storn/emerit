# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Additional payment evidence cannot spend or replace inherited evidence."""

from datetime import timedelta

from emerit import rare_local, trials
from tests.test_rare_basket_payment_union_reader import (
    ADDRESS,
    NOW,
    POWER,
    assert_canonical_pairing,
    basket,
    read,
    receive_native,
)


def inherited_size(conn):
    marks = ",".join("?" for _ in rare_local.EVENTS)
    return conn.execute(
        f"SELECT count(*),sum(length(CAST(payload AS BLOB))) FROM journal_events WHERE event IN ({marks})",
        rare_local.EVENTS,
    ).fetchone()


def add_sources(raw, context):
    raw.extend(
        [
            context["event"](
                context["first"] + timedelta(seconds=2),
                "CommitCrime",
                CrimeType="murder",
                Faction="SYNTHETIC faction",
            ),
            context["event"](context["first"] + timedelta(seconds=3), "DataScanned", Type="DataLink"),
        ]
    )


def test_extra_event_sentinel_refuses_only_the_new_total(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, add_sources)
    try:
        assert_canonical_pairing(conn)
        count, _size = inherited_size(conn)
        result = read(conn, rules, budget=rare_local.ReadBudget(max_events=count + 1))
        value = result["basket_observations"]["baskets"][0]
        union = value["payment_union"]
        assert result["coverage"]["complete"] is True
        assert value["purchased_quantity"] == 30 and value["sold_quantity"] == 30
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert union["coverage"]["event_count"] == 1 and union["coverage"]["omitted_count"] == 1
        assert "union_event_limit" in union["limitations"]
        assert result["coverage"]["event_count"] == count
    finally:
        conn.close()


def test_no_residual_event_capacity_is_an_explicit_refusal(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        count, _size = inherited_size(conn)
        result = read(conn, rules, budget=rare_local.ReadBudget(max_events=count))
        union = result["basket_observations"]["baskets"][0]["payment_union"]
        assert result["coverage"]["complete"] is True and "union_event_limit" in union["limitations"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
    finally:
        conn.close()


def test_extra_payload_uses_the_actual_remaining_sql_bytes(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, add_sources)
    try:
        assert_canonical_pairing(conn)
        _count, used = inherited_size(conn)
        extra = conn.execute(
            "SELECT min(length(CAST(payload AS BLOB))) FROM journal_events WHERE event IN ('CommitCrime','DataScanned')"
        ).fetchone()[0]
        metadata_bytes = basket(conn, rules)["payment_union"]["coverage"]["metadata_payload_bytes"]
        result = read(
            conn, rules, budget=rare_local.ReadBudget(max_total_payload_bytes=used + metadata_bytes + extra - 1)
        )
        union = result["basket_observations"]["baskets"][0]["payment_union"]
        assert result["coverage"]["complete"] is True and "union_payload_budget_exceeded" in union["limitations"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert union["coverage"]["payload_bytes"] == metadata_bytes and union["coverage"]["omitted_count"] == 2
    finally:
        conn.close()


def test_new_references_cannot_evict_a_parent_basket_or_cycle(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        full = read(conn, rules)
        cost = full["basket_observations"]["coverage"]["combined_provenance_links"]
        limited = read(conn, rules, budget=rare_local.ReadBudget(max_provenance_links=cost))
        union = limited["basket_observations"]["baskets"][0]["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert union["sale_event_ids"] == [] and union["payment_event_ids"] == []
        assert union["coverage"]["omitted_provenance_links"] == 4 and union["coverage"]["provenance_links"] == 0
        assert "union_provenance_limit" in union["limitations"]
        for packet in (full, limited):
            for value in packet["basket_observations"]["baskets"]:
                value.pop("payment_union")
        assert full == limited
    finally:
        conn.close()


def test_missing_source_kinds_come_from_the_pairing_owner_and_keep_the_false_path_unchanged(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        traces = []
        conn.set_trace_callback(traces.append)
        read(conn, rules)
        conn.set_trace_callback(None)
        extra = [query for query in traces if "ORDER BY rare_utc_key(timestamp),event_id LIMIT" in query]
        assert len(extra) == 1
        missing = set(trials.ASSIGNMENT_SOURCES).difference(rare_local.EVENTS)
        assert missing and all(f"'{kind}'" in extra[0] for kind in missing)
        assert "CASE WHEN length(CAST(payload AS BLOB))" in extra[0]
        traces.clear()
        conn.set_trace_callback(traces.append)
        rare_local.load(conn, rules, now=NOW, power=POWER, system_address=ADDRESS)
        conn.set_trace_callback(None)
        assert not any("ORDER BY rare_utc_key(timestamp),event_id LIMIT" in query for query in traces)
    finally:
        conn.set_trace_callback(None)
        conn.close()


def test_invalid_native_crime_type_cannot_prove_absence(tmp_path, monkeypatch):
    def change(raw, context):
        raw.append(context["event"](context["first"] + timedelta(seconds=1.5), "CommitCrime", CrimeType=True))

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert "invalid_payload" in union["limitations"] and union["external_status"] == "not_established"
    finally:
        conn.close()


def test_an_explicit_native_non_murder_does_not_pay_this_source(tmp_path, monkeypatch):
    def change(raw, context):
        raw.append(context["event"](context["first"] + timedelta(seconds=1.5), "CommitCrime", CrimeType="assault"))

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        union = basket(conn, rules)["payment_union"]
        assert (union["complete"], union["merits"], union["known_merits"]) == (True, 300, 300)
    finally:
        conn.close()


def test_unknown_p0_membership_keeps_the_known_payment_subtotal_partial(tmp_path, monkeypatch):
    def change(raw, context):
        for row in raw:
            if row.get("Type") == "rare_alpha":
                row["Type"] = "rare_gamma"
            for item in row.get("Inventory", []):
                if item["Name"] == "rare_alpha":
                    item["Name"] = "rare_gamma"

    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch, change)
    try:
        union = basket(conn, rules)["payment_union"]
        assert union["complete"] is False and union["merits"] is None and union["known_merits"] == 300
        assert "payment_membership_incomplete" in union["limitations"]
    finally:
        conn.close()


def test_scope_metadata_cannot_silently_exceed_the_remaining_payload_allowance(tmp_path, monkeypatch):
    conn, _settings, rules, _raw = receive_native(tmp_path, monkeypatch)
    try:
        _count, used = inherited_size(conn)
        result = read(conn, rules, budget=rare_local.ReadBudget(max_total_payload_bytes=used))
        union = result["basket_observations"]["baskets"][0]["payment_union"]
        assert result["coverage"]["complete"] is True and union["complete"] is False
        assert union["known_merits"] == 300 and union["merits"] is None
        assert union["coverage"]["metadata_payload_bytes"] == 0
        assert "union_payload_budget_exceeded" in union["limitations"]
    finally:
        conn.close()
