# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic regression witness for all three rare-station presentation paths."""

from copy import deepcopy

import pytest

from emerit import i18n
from emerit import rare_circuit_present as present
from tests.test_rare_basket_present import received_basket
from tests.test_rare_circuits import plan
from tests.test_rare_two_origin_basket import tour


def packet_for(kind):
    if kind == "single":
        packet = plan().packet()
        return {"circuit": packet}, (packet["buy_port"], packet["base"])
    if kind == "basket":
        packet = received_basket().packet()
        return {"basket": packet}, (packet["buy_port"], packet["base"])
    packet = tour().packet()
    return {"tour": packet}, (*[stop["port"] for stop in packet["stops"]], packet["base"])


@pytest.mark.parametrize("kind", ["single", "basket", "tour"])
@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("unknown", [None, "", "not-a-date", 0, False])
def test_unknown_status_date_is_once_and_other_station_fields_stay_identical(kind, language, unknown):
    previous = i18n.current()
    try:
        i18n.install(language)
        item, ports = packet_for(kind)
        for port in ports:
            port.update(status_at="2026-09-14T18:34:56.123+02:00", max_pad="L", access=True, legal=False, closed=None)
        known = present.present(item).details
        prefix = "aire maximale" if language == "fr" else "largest landing pad"
        known_rows = [line for line in known if prefix in line]
        assert len(known_rows) == len(ports)
        assert all("16:34:56.123 UTC" in line for line in known_rows)
        old_boundary = " · état daté du " if language == "fr" else " · status dated "
        assert all(old_boundary in line for line in known_rows)
        for port in ports:
            port["status_at"] = unknown
        before = deepcopy(item)
        orders = (0, 1) if kind == "tour" else (0,)
        for order in orders:
            shown = present.present(item, order_index=order).details
            rows = [line for line in shown if prefix in line]
            assert len(rows) == len(ports)
            suffix = " · date de l’état inconnue." if language == "fr" else " · status date unknown."
            assert all(line.endswith(suffix) for line in rows)
            assert [line.removesuffix(suffix) for line in rows] == [line.split(old_boundary)[0] for line in known_rows]
            assert all(
                "status dated unknown date" not in line and "état daté du date inconnue" not in line for line in rows
            )
        assert item == before
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("kind", ["single", "basket", "tour"])
@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("stamp", ["2026-09-14T16:34:56Z", "2026-09-14T18:34:56.123+02:00"])
def test_known_status_date_keeps_exact_existing_translated_row(kind, language, stamp):
    previous = i18n.current()
    try:
        i18n.install(language)
        item, ports = packet_for(kind)
        for port in ports:
            port.update(status_at=stamp, max_pad="L", access=True, legal=False, closed=None)
        before = deepcopy(item)
        expected_labels = (
            [present.tr("Achat A"), present.tr("Vente B")] if kind != "tour" else ["A1", "A2", present.tr("Vente B")]
        )
        expected = [
            present.tr("{0} : aire maximale {1} · accès {2} · légalité {3} · fermé {4} · état daté du {5}.").format(
                label, "L", present._truth(True), present._truth(False), present._truth(None), present._stamp(stamp)
            )
            for label in expected_labels
        ]
        orders = (0, 1) if kind == "tour" else (0,)
        for order in orders:
            shown = present.present(item, order_index=order).details
            assert all(row in shown for row in expected)
        assert item == before
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("kind", ["single", "basket", "tour"])
@pytest.mark.parametrize("language", ["fr", "en"])
def test_mixed_known_and_unknown_are_decided_per_station(kind, language):
    previous = i18n.current()
    try:
        i18n.install(language)
        item, ports = packet_for(kind)
        for port in ports:
            port.update(status_at=None, max_pad="L", access=True, legal=False, closed=None)
        ports[0]["status_at"] = "2026-09-14T18:34:56.123+02:00"
        item_before = deepcopy(item)
        rows = present.present(item).details
        label = "A1" if kind == "tour" else ("Achat A" if language == "fr" else "Purchase A")
        expected = (
            f"{label} : aire maximale L · accès oui · légalité non · fermé inconnu · "
            "état daté du 14/09/2026 16:34:56.123 UTC."
            if language == "fr"
            else f"{label}: largest landing pad L · access yes · legality no · closed unknown · "
            "status dated 14 Sep 2026 16:34:56.123 UTC."
        )
        assert expected in rows
        suffix = "date de l’état inconnue." if language == "fr" else "status date unknown."
        assert sum(line.endswith(suffix) for line in rows) == len(ports) - 1
        assert item == item_before
    finally:
        i18n.install(previous)
