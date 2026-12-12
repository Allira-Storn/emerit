# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Estimate the lower bound of Powerplay counters from synthetic readings and personal gains."""

from __future__ import annotations

import html
import math
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import alerts, contribution, share, strategy, tracking
from emerit.app import track_view
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.powerplay import cycle_id, iso_utc
from emerit.records import PPObservation
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_tracking import (
    ACQ,
    ALD,
    EAGER,
    EXPLOITED,
    FORTIFIED,
    HOME,
    LHS,
    LOST,
    LYR,
    NOW,
    RULES,
    START,
    _obs,
    _prefs,
    _prepare,
    _system,
    _thin,
)
from tests.test_tracking_view import _close, _reading, _window

LHS_READING = datetime(2026, 9, 29, 6, tzinfo=UTC)
HOME_READING = datetime(2026, 9, 28, 18, tzinfo=UTC)
LAG = "le jeu met jusqu'à 1 h à inscrire tes points, un relevé pris plus tôt ne les montre pas"
RELOAD = "ce délai est passé : recharge la partie sur place (menu principal, puis Continuer) pour un relevé frais"
AWAY = (
    "ce délai est passé : un relevé plus récent peut arriver par EDDN ou Spansh, ou lors de ta prochaine arrivée"
    " dans le système ; un relevé communautaire plus récent peut ne pas encore être disponible"
)


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _lived(data: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """La même fiche, son estimation en direct modifiée (l'âge du dernier gain, pour le seuil du conseil)."""
    track = data["track"]
    return {**data, "track": {**track, "live": {**track["live"], **changes}}}


def _counter(reading: float | None, pending: float, **more: Any) -> dict[str, Any]:
    """Un compteur estimé tel que `tracking.live_estimate` le rend : sans relevé en retard par défaut."""
    base = {"late": 0.0, "base_at": None, "base": None, "since": None}
    return {"reading": reading, "pending": pending, "total": (reading or 0.0) + pending, **base, **more}


# --- le calcul : le relevé plus tes points qu'il ne compte pas encore ---------------------------------------------------


def test_the_live_counter_is_the_last_reading_plus_your_points_since(settings: Settings) -> None:
    conn = _prepare(settings)
    prefs = _prefs()
    lhs = strategy.detail(conn, RULES, prefs, LHS, NOW)
    live, share = lhs["track"]["live"], lhs["track"]["shares"]["undermining"]
    # le relevé est celui de la lecture de Stratégie, tes points ceux de ta part (`Share.pending_cp`) : rien à part
    assert live["observed_at"] == lhs["observed_at"] == share["observed_at"] == iso_utc(LHS_READING)
    assert live["counters"] == {"undermining": _counter(lhs["reading"]["undermining"], share["pending_cp"])}
    assert (lhs["reading"]["undermining"], share["pending_cp"], share["late_cp"]) == (105_000, 1_000, 0)
    assert share["system_cp"] == lhs["reading"]["undermining"]  # la part et la lecture partent du même relevé
    # la position estimée : la marge de la lecture, moins ta sape depuis ; l'âge du relevé ; la position qu'il porte
    assert live["margin"] == pytest.approx(lhs["reading"]["margin"] - 1_000)
    assert live["progress"] == pytest.approx((lhs["reading"]["margin"] - 1_000) / EXPLOITED)
    assert live["age_hours"] == pytest.approx(6.0) and live["reading_progress"] == lhs["progress"]
    assert live["bound"] is False
    # le retard du compteur est celui des règles, et l'âge de ton dernier gain (10:00 UTC) se compte jusqu'à maintenant
    assert live["lag_minutes"] == RULES.control.counter_lag_minutes == 60
    assert live["last_gain_at"] == "2026-09-29T10:00:00Z" and live["gain_age_minutes"] == pytest.approx(120.0)
    assert live["focus_proposed"] == []
    # chez toi : ton renfort d'après le relevé monte la marge
    home = strategy.detail(conn, RULES, prefs, HOME, NOW)
    live = home["track"]["live"]
    assert live["counters"] == {"reinforcement": _counter(5_000.0, 500.0)}
    assert live["margin"] == pytest.approx(home["reading"]["margin"] + 500)
    assert live["progress"] == pytest.approx((home["reading"]["margin"] + 500) / FORTIFIED)
    assert live["observed_at"] == iso_utc(HOME_READING) and live["age_hours"] == pytest.approx(18.0)
    # sans relevé du cycle : le compteur, remis à zéro au tick, vaut au moins tes points depuis le tick ; la position
    # ne s'estime pas
    lost = strategy.detail(conn, RULES, prefs, LOST, NOW)
    live = lost["track"]["live"]
    assert live["observed_at"] is None and live["margin"] is None and live["progress"] is None
    assert live["counters"] == {"undermining": _counter(None, 100.0)}
    assert live["counters"]["undermining"]["pending"] == lost["track"]["shares"]["undermining"]["unmeasured_cp"]
    # le relevé compte tous tes points (Vide : relevé après ton gain ; Pressé : relevé quinze heures après ton gain,
    # bien au-delà du retard du compteur : ce qui lui manque est une estimation trop haute, pas un retard) :
    # l'estimation est le relevé, rien à dire de plus
    for address in (ACQ, EAGER):
        assert strategy.detail(conn, RULES, prefs, address, NOW)["track"]["live"] is None
    eager = strategy.detail(conn, RULES, prefs, EAGER, NOW)["track"]["shares"]["undermining"]
    assert (eager["status"], eager["late_cp"], eager["pending_cp"]) == (tracking.STATUS_OVER, 0, 0)
    # l'écran Ici lit la même estimation, sans le tableau de bord
    for address in (LHS, HOME, LOST, ACQ, EAGER):
        light = strategy.system_gauge(conn, RULES, prefs, address, NOW)
        full = strategy.detail(conn, RULES, prefs, address, NOW)
        assert light["track"]["live"] == full["track"]["live"]
    conn.close()


def test_the_estimate_needs_your_points_after_the_same_reading() -> None:
    """`tracking.live_estimate`, seul : il n'ajoute que des points que le relevé qu'il affiche ne compte pas."""
    at = datetime(2026, 9, 29, 6, tzinfo=UTC)
    share = {"kind": "undermining", "observed_at": iso_utc(at), "pending_cp": 4_250.0, "unmeasured_cp": 0.0}
    live = tracking.live_estimate(
        {"undermining": share}, observed_at=at, readings={"undermining": 7_700.0}, margin=20_000.0, band=350_000.0
    )
    assert live is not None and live["counters"]["undermining"] == _counter(7_700.0, 4_250.0)
    assert live["margin"] == 15_750.0 and live["progress"] == pytest.approx(15_750 / 350_000)
    assert live["last_gain_at"] is None  # la part ne dit pas son dernier gain : rien à en dire
    # moins d'un demi-point que le relevé ne compte pas, ou aucune part : rien à estimer
    quiet = {**share, "pending_cp": 0.4}
    assert tracking.live_estimate({"undermining": quiet}, observed_at=at, readings={"undermining": 1.0}) is None
    assert tracking.live_estimate({}, observed_at=at, readings={"undermining": 1.0}) is None
    # une part dont le dernier relevé n'est pas celui qu'on affiche : ses points « depuis » ne partent pas de lui
    other = {**share, "observed_at": iso_utc(at - timedelta(hours=2))}
    assert tracking.live_estimate({"undermining": other}, observed_at=at, readings={"undermining": 1.0}) is None
    # un compteur que le relevé ne porte pas (ta puissance absente de la course) ne s'estime pas
    race = {**share, "kind": "acquisition"}
    assert tracking.live_estimate({"acquisition": race}, observed_at=at, readings={"acquisition": None}) is None
    # renfort et sape ensemble (un système passé d'un camp à l'autre) : la marge prend l'un et perd l'autre
    both = {"undermining": share, "reinforcement": {**share, "kind": "reinforcement", "pending_cp": 250.0}}
    live = tracking.live_estimate(
        both, observed_at=at, readings={"undermining": 10.0, "reinforcement": 20.0}, margin=0.0, band=1_000.0
    )
    assert (
        live is not None and live["margin"] == -4_000.0 and list(live["counters"]) == ["undermining", "reinforcement"]
    )
    # un relevé en retard : tes points d'avant lui qu'il ne compte pas encore entrent dans `pending_cp`, et
    # l'estimation dit d'où elle part (le relevé d'avant tes gains) et ton dernier gain
    base, gained = at - timedelta(minutes=19), at - timedelta(minutes=14)
    late = {**share, "pending_cp": 245.0, "late_cp": 245.0, "base_at": iso_utc(base), "base_cp": 7_700.0}
    late["last_gain_at"] = iso_utc(gained)
    live = tracking.live_estimate({"undermining": late}, observed_at=at, readings={"undermining": 7_700.0})
    assert live is not None and live["counters"]["undermining"] == _counter(
        7_700.0, 245.0, late=245.0, base_at=iso_utc(base), base=7_700.0
    )
    assert live["last_gain_at"] == iso_utc(gained)


# --- un relevé en retard ne dédit pas l'estimation -------------------------------------------------------------------

TICK = datetime(2026, 9, 24, 7, tzinfo=UTC)


def _point(at: datetime, undermining: float, reinforcement: float = 0.0, *, own: bool = False) -> tracking.Point:
    return tracking.Point(
        at=at, reinforcement=reinforcement, undermining=undermining, counter=undermining, progress=0.1,
        status="read", state="Exploited", power=LYR, own=own,
    )  # fmt: skip


def _cycle(*points: tracking.Point) -> tracking.Cycle:
    return tracking.Cycle(
        cycle=2960, start=TICK, tick=TICK + timedelta(days=7), state="Exploited", power=LYR, band=350_000.0,
        erosion=0.0, points=list(points),
    )  # fmt: skip


def _gain(at: datetime, cp: int, kind: str = "undermining") -> tracking.Merit:
    rate = RULES.merits_per_cp(kind)
    return tracking.Merit(at=at, kind=kind, merits=math.ceil(cp * rate), cp=float(cp), rate=rate)


def _at(hour: int, minute: int = 0, day: int = 29) -> datetime:
    return datetime(2026, 9, day, hour, minute, tzinfo=UTC)


def _share(cycle: tracking.Cycle, gains: list[tracking.Merit], now: datetime, kind: str = "undermining") -> Any:
    return tracking.system_share(RULES, [cycle], gains, kind, TICK, now, power=ALD)


def test_a_late_reading_does_not_take_back_the_estimate() -> None:
    """Un relevé postérieur à tes gains ne les contient pas toujours : le jeu les inscrit avec retard. Tes points
    gagnés dans ce délai avant le relevé, et que le compteur n'a pas gagnés depuis un relevé d'avant eux, restent
    « pas encore comptés » : l'estimation ne retombe pas, et la part ne les range ni dans le compteur ni au-delà."""
    before, gains = _point(_at(20), 14_012), [_gain(_at(21, 30), 1_100), _gain(_at(21, 40), 506)]
    # avant le relevé en retard : le relevé de 20:00 plus tes 1 606 points depuis
    share = _share(_cycle(before), gains, _at(21, 48))
    assert (share.counted_cp, share.pending_cp, share.late_cp) == (0.0, 1_606.0, 0.0)
    assert share.status == tracking.STATUS_PENDING
    # un relevé à 21:50, compteur inchangé : l'ancien calcul disait « 14 012, relevé il y a 2 min », sans estimation,
    # et comptait tes points comme relevés ; ils restent à part, et l'estimation part du relevé de 20:00
    late = _point(_at(21, 50), 14_012)
    share = _share(_cycle(before, late), gains, _at(21, 52))
    assert (share.counted_cp, share.pending_cp, share.late_cp) == (0.0, 1_606.0, 1_606.0)
    assert (share.base_at, share.base_cp, share.late_since) == (_at(20), 14_012.0, None)
    assert share.observed_at == _at(21, 50) and share.system_cp == 14_012.0 and share.last_gain_at == _at(21, 40)
    data = share.as_dict()
    assert data["status"] == tracking.STATUS_PENDING and data["lag_minutes"] == 60
    assert tracking.share_text(data) == (
        "pas encore dans le relevé EDDN : le dernier relevé ne compte pas encore tes points (le jeu met jusqu'à 1 h à"
        " les inscrire)"
    )
    live = tracking.live_estimate({"undermining": data}, observed_at=_at(21, 50), readings={"undermining": 14_012.0})
    assert live is not None and live["counters"]["undermining"] == _counter(
        14_012.0, 1_606.0, late=1_606.0, base_at=iso_utc(_at(20)), base=14_012.0
    )
    # un gain de plus après lui s'y ajoute ; un relevé frais qui contient tout met fin à l'estimation
    more = [*gains, _gain(_at(21, 55), 110)]
    share = _share(_cycle(before, late), more, _at(21, 58))
    assert (share.pending_cp, share.late_cp, share.base_at) == (1_716.0, 1_606.0, _at(20))
    fresh = _point(_at(22, 30), 17_500)
    share = _share(_cycle(before, late, fresh), more, _at(22, 32))
    assert (share.counted_cp, share.pending_cp, share.late_cp, share.base_at) == (1_716.0, 0.0, 0.0, None)
    assert share.status == tracking.STATUS_OK and share.system_cp == 17_500.0
    # le relevé en retard en compte une partie (d'autres joueurs, ou tes premiers gains) : le reste seul est à part,
    # et l'estimation reste le plus grand de « compteur d'un relevé + tes points gagnés après lui »
    partly = _point(_at(21, 50), 15_112)
    share = _share(_cycle(before, partly), gains, _at(21, 52))
    assert (share.counted_cp, share.pending_cp, share.late_cp, share.base_cp) == (1_100.0, 506.0, 506.0, 14_012.0)
    assert share.status == tracking.STATUS_OK and share.system_cp + share.pending_cp == 14_012 + 1_606
    assert tracking.share_text(share.as_dict()) == _thin(
        "7,3 % de la déstabilisation (≈ 1 100 / 15 112 pts) ; ≈ 506 pts de plus que le dernier relevé ne compte pas encore (le"
        " jeu met jusqu'à 1 h à les inscrire)"
    )
    # sans relevé d'avant tes gains dans le cycle, le repère est le tick, compteur à 0
    alone = _point(_at(21, 50), 0)
    share = _share(_cycle(alone), gains, _at(21, 52))
    assert (share.pending_cp, share.late_cp, share.base_at, share.base_cp) == (1_606.0, 1_606.0, TICK, 0.0)
    # en renfort aussi, et en acquisition (les points de ta puissance dans la course)
    mine = [_gain(_at(21, 40), 84, "reinforcement")]
    share = _share(
        _cycle(_point(_at(21), 0, 38_317), _point(_at(21, 50), 0, 38_317)), mine, _at(21, 52), "reinforcement"
    )
    assert share.late_cp == pytest.approx(84.0) and share.counted_cp == pytest.approx(0.0)
    # une période close (« cycle précédent ») : ces points ne seront jamais comptés, et la part le dit
    closed = tracking.system_share(
        RULES, [_cycle(before, late)], gains, "undermining", TICK, TICK + timedelta(days=7), power=ALD, closed=True
    )
    assert tracking.share_text(closed.as_dict()) == (
        "aucun relevé EDDN de la période ne compte tes points : ta part ne se lit pas"
    )


def test_points_older_than_the_counter_lag_are_not_a_late_reading() -> None:
    """Le retard du compteur est une règle mesurée (`counter_lag_minutes`) : au-delà, un relevé contient tes points.
    Des points plus vieux que lui qui manquent au compteur ne sont pas « pas encore inscrits » : ils sont estimés trop
    haut (cible Powerplay de ta puissance non relevée, taux non mesuré), et la part passe au-delà de 100 %."""
    lag = RULES.control.counter_lag
    assert lag == timedelta(minutes=60) and "54 min" in RULES.control.counter_lag_source
    before = _point(_at(8), 132_737)
    # 5 797 points estimés à 09:00, relevé de 11:00 : +4 762 seulement (le taux de la cible Powerplay, non relevée)
    gains = [_gain(_at(9), 5_797)]
    share = _share(_cycle(before, _point(_at(11), 137_499)), gains, _at(11, 5))
    assert (share.late_cp, share.pending_cp, share.base_at) == (0.0, 0.0, None)
    assert share.counted_cp == 5_797.0 and share.status == tracking.STATUS_OK  # 5 797 sur 137 499 : la part se lit
    alone = tracking.system_share(RULES, [_cycle(before, _point(_at(11), 137_499))], gains, "undermining", _at(8, 30),
                                  _at(11, 5), power=ALD)  # fmt: skip
    assert alone.status == tracking.STATUS_OVER and alone.late_cp == 0.0  # sur la période de tes gains : au-delà
    # un gain de plus dans le délai avant le relevé : lui seul peut ne pas être inscrit ; le reste du manque, plus
    # vieux que le retard, ne passe pas pour un retard (`late_since` : l'instant depuis lequel tes points s'ajoutent)
    more = [*gains, _gain(_at(10, 40), 300)]
    share = _share(_cycle(before, _point(_at(11), 137_499)), more, _at(11, 5))
    assert (share.late_cp, share.pending_cp, share.base_at, share.late_since) == (300.0, 300.0, None, _at(10))
    assert share.counted_cp == 5_797.0
    # à la minute près : un gain à 60 minutes du relevé est inscrit, à 59 il peut ne pas l'être
    for minutes, late in ((61, 0.0), (60, 0.0), (59, 500.0)):
        gain = [_gain(_at(11) - timedelta(minutes=minutes), 500)]
        assert _share(_cycle(before, _point(_at(11), 132_737)), gain, _at(11, 5)).late_cp == late, minutes
    # la marge de la part (`share_tolerance`) vaut ici aussi : un point d'écart n'est pas un retard
    near = _share(_cycle(before, _point(_at(11), 132_737 + 499)), [_gain(_at(10, 30), 500)], _at(11, 5))
    assert near.late_cp == 0.0 and near.counted_cp == 500.0
    # en sape, l'écart se lit sur le compteur brut : une érosion du tick estimée 17 points trop haut (la sape réelle
    # du premier relevé bornée à 0) ne passe pas pour 17 points manquants
    low = tracking.Point(at=_at(9, 30), reinforcement=0.0, undermining=0.0, counter=9_983.0, progress=0.1,
                         status="read", state="Exploited", power=LYR)  # fmt: skip
    high = tracking.Point(at=_at(11), reinforcement=0.0, undermining=2_413.0, counter=12_413.0, progress=0.1,
                          status="read", state="Exploited", power=LYR)  # fmt: skip
    cycle = _cycle(low, high)
    cycle.erosion = 10_000.0
    share = _share(cycle, [_gain(_at(10, 30), 2_430)], _at(11, 5))
    assert (share.late_cp, share.counted_cp, share.system_cp) == (0.0, 2_430.0, 2_413.0)


SEQ = 7_000_000_101
SEQ_POS = [8.0, -11.0, 32.0]


def _arrival(at: datetime, reinforcement: int, undermining: int, event: str = "FSDJump") -> dict[str, Any]:
    """Une de tes arrivées à Aster 42, telle que le journal l'écrit : elle relève les compteurs du système."""
    return {
        "timestamp": iso_utc(at), "event": event, "StarSystem": "Aster 42", "SystemAddress": SEQ, "StarPos": SEQ_POS,
        "ControllingPower": LYR, "Powers": [LYR, "A. Lavigny-Duval"], "PowerplayState": "Exploited",
        "PowerplayStateControlProgress": round(0.2 + (reinforcement - undermining) / EXPLOITED, 6),
        "PowerplayStateReinforcement": reinforcement, "PowerplayStateUndermining": undermining,
    }  # fmt: skip


class _Replay:
    """Le journal grossit, le rattrapage des journaux le lit, et les relevés des autres (EDDN, Spansh) s'enregistrent
    comme la collecte les enregistre (`repo.record_pp_observation`, un échantillon par heure)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.total = 1_000_000
        self.events: list[dict[str, Any]] = [
            {"timestamp": "2026-07-14T21:58:00Z", "event": "Fileheader", "part": 1, "language": "French/FR",
             "gameversion": "4.4.1.1", "build": "r1"},
            {"timestamp": "2026-07-14T21:58:10Z", "event": "LoadGame", "Commander": "Secret", "FID": "F1",
             "Ship": "Python", "Credits": 1, "Loan": 0},
        ]  # fmt: skip

    def arrive(self, at: datetime, reinforcement: int, undermining: int, event: str = "FSDJump") -> None:
        self.events.append(_arrival(at, reinforcement, undermining, event))

    def gain(self, at: datetime, cp: int) -> None:
        merits = math.ceil(cp * RULES.merits_per_control_point)  # la partie entière de mérites ÷ 4,6 rend ces points
        self.total += merits
        self.events.append(
            {"timestamp": iso_utc(at), "event": "PowerplayMerits", "Power": "A. Lavigny-Duval",
             "MeritsGained": merits, "TotalMerits": self.total}
        )  # fmt: skip

    def read(self) -> None:
        write_journal(self.settings.journal_dir, "Journal.2026-07-14T215800.01.log", self.events)
        assert run_backfill(self.settings) == 0

    def relay(self, at: datetime, reinforcement: int, undermining: int, source: str = "eddn") -> str:
        """Un relevé d'un autre joueur : gardé dans l'historique s'il suit d'une heure le dernier gardé."""
        conn = db.connect(self.settings.db_path)
        conn.execute("BEGIN IMMEDIATE")
        kind = repo.record_pp_observation(
            conn,
            PPObservation(
                system_address=SEQ, star_system="Aster 42", observed_at=iso_utc(at), gateway_at=None, source=source,
                event="FSDJump", controlling_power=LYR, powerplay_state="Exploited", powers=[ALD, LYR],
                control_progress=round(0.2 + (reinforcement - undermining) / EXPLOITED, 6),
                reinforcement=reinforcement, undermining=undermining, cycle_id=cycle_id(at),
            ),
        )  # fmt: skip
        conn.execute("COMMIT")
        conn.close()
        return kind

    def gauge(self, now: datetime) -> tuple[dict[str, Any], sqlite3.Connection]:
        conn = db.connect(self.settings.db_path)
        prefs = strategy.Prefs(power=ALD, faction=None, reference=(0.0, 0.0, 0.0), reference_name="Sol")
        data = strategy.system_gauge(conn, RULES, prefs, SEQ, now)
        assert data is not None
        return data, conn


def _said(data: dict[str, Any]) -> str:
    live = track_view.live_view(data, my_power=ALD)
    return live["counters"]["undermining"]["text"] if live else ""


def _clock(at: datetime) -> str:
    return f"{at.astimezone():%H:%M}"


def _read_at(at: datetime, now: datetime) -> str:
    """Format a timestamp in local time relative to the date of the current reading."""
    local = at.astimezone()
    if local.date() == now.astimezone().date():
        return f"relevé de {local:%H:%M}"
    return f"relevé du {local:%d/%m} à {local:%H:%M}"


def test_the_lower_bound_holds_on_the_readings_with_delayed_relay_updates(settings: Settings) -> None:
    """A stale reading preserves the lower bound until a later observation accounts for the gains."""

    def at(hour: int, minute: int, day: int = 14) -> datetime:
        return datetime(2026, 7, day, hour, minute, tzinfo=UTC)

    replay = _Replay(settings)
    replay.arrive(at(21, 59), 4_000, 7_000, "Location")
    replay.gain(at(22, 20), 20)
    replay.gain(at(22, 21), 25)
    replay.arrive(at(22, 46), 4_000, 7_700)
    replay.gain(at(22, 48), 150)
    replay.gain(at(22, 49), 75)
    replay.gain(at(22, 51), 20)
    replay.read()
    data, conn = replay.gauge(at(23, 0))
    kept = [row[0] for row in conn.execute("SELECT observed_at FROM pp_observations WHERE system_address = ?", (SEQ,))]
    assert kept == ["2026-07-14T21:59:00Z"]
    live = data["track"]["live"]
    assert live["counters"]["undermining"] == _counter(7_700.0, 245.0)
    assert _said(data) == _thin(
        f"déstabilisation réelle au moins 7 945 PC ({_read_at(at(22, 46), at(23, 0))} : 7 700, plus tes 245 points depuis)"
    )
    conn.close()
    replay.arrive(at(23, 5), 4_000, 7_700)
    replay.read()
    data, conn = replay.gauge(at(23, 6))
    live = data["track"]["live"]
    assert live["observed_at"] == iso_utc(at(23, 5)) and data["reading"]["undermining"] == 7_700
    assert live["counters"]["undermining"] == _counter(
        7_700.0, 245.0, late=245.0, base_at=iso_utc(at(22, 46)), base=7_700.0
    )
    assert _said(data) == _thin(
        f"déstabilisation réelle au moins 7 945 PC ({_read_at(at(22, 46), at(23, 6))} : 7 700, plus tes 245 points"
        f" depuis ; le {_read_at(at(23, 5), at(23, 6))} ne les compte pas encore)"
    )
    view = track_view.live_view(data, my_power=ALD)
    assert view["advice"] == "" and view["wait"] == f"dernier gain il y a 15 min : {LAG}"
    share = contribution.at_system(
        conn, RULES, power=ALD, faction=None, squad=(), address=SEQ, period="tick", now=at(23, 6)
    )["system"]["share"]["undermining"]
    assert (share["counted_cp"], share["pending_cp"], share["late_cp"]) == (45, 245, 245)  # le Bilan dit la même part
    conn.close()
    replay.gain(at(23, 8), 85)
    replay.read()
    data, conn = replay.gauge(at(23, 10))
    assert data["track"]["live"]["counters"]["undermining"]["total"] == 8_030
    assert _said(data) == _thin(
        f"déstabilisation réelle au moins 8 030 PC ({_read_at(at(22, 46), at(23, 10))} : 7 700, plus tes 330 points depuis ;"
        f" le {_read_at(at(23, 5), at(23, 10))} ne les compte pas encore)"
    )
    conn.close()
    assert replay.relay(at(1, 22, 15), 4_100, 9_600, "spansh") == "sample"
    data, conn = replay.gauge(at(1, 25, 15))
    assert data["track"]["live"] is None and data["reading"]["undermining"] == 9_600 >= 8_030
    conn.close()
    replay.arrive(at(7, 45, 15), 4_650, 9_600)
    replay.gain(at(8, 16, 15) + timedelta(seconds=35), 70)
    replay.gain(at(8, 17, 15) + timedelta(seconds=2), 530)
    replay.read()
    data, conn = replay.gauge(at(8, 20, 15))
    assert data["track"]["live"]["counters"]["undermining"] == _counter(9_600.0, 600.0)
    conn.close()
    assert replay.relay(at(8, 52, 15), 4_650, 9_600) == "sample"
    data, conn = replay.gauge(at(8, 55, 15))
    live = data["track"]["live"]
    assert live["observed_at"] == iso_utc(at(8, 52, 15))
    assert live["counters"]["undermining"] == _counter(
        9_600.0, 600.0, late=600.0, base_at=iso_utc(at(7, 45, 15)), base=9_600.0
    )
    assert _said(data) == _thin(
        f"déstabilisation réelle au moins 10 200 PC ({_read_at(at(7, 45, 15), at(8, 55, 15))} : 9 600, plus tes 600"
        f" points depuis ; le {_read_at(at(8, 52, 15), at(8, 55, 15))} ne les compte pas encore)"
    )
    view = track_view.live_view(data, my_power=ALD)
    assert view["advice"] == "" and view["wait"].startswith("dernier gain il y a 38 min : ")
    conn.close()
    data, conn = replay.gauge(at(9, 30, 15))
    view = track_view.live_view(data, my_power=ALD)
    assert view["wait"] == "" and view["advice"] == f"dernier gain il y a 1 h 13 : {LAG} ; {RELOAD}"
    assert data["track"]["live"]["counters"]["undermining"]["total"] == 10_200
    conn.close()
    replay.arrive(at(9, 41, 15), 4_800, 10_200, "Location")
    replay.read()
    data, conn = replay.gauge(at(9, 42, 15))
    assert data["track"]["live"] is None and data["reading"]["undermining"] == 10_200 == 9_600 + 600
    share = strategy.detail(conn, RULES, strategy.Prefs(power=ALD, faction=None, reference=(0.0, 0.0, 0.0),
                                                        reference_name="Sol"), SEQ, at(9, 42, 15))  # fmt: skip
    mine = share["track"]["shares"]["undermining"]
    assert (mine["pending_cp"], mine["late_cp"], mine["status"]) == (0, 0, tracking.STATUS_OK)
    points = [p for cycle in share["track"]["cycles"] for p in cycle["points"]]
    assert [p["at"] for p in points if p["own"]] == [iso_utc(at(22, 46))] and len(points) == 7
    conn.close()


# --- ce que disent les écrans -----------------------------------------------------------------------------------------


def test_the_box_the_here_line_and_the_recap_say_at_least_with_the_detail(settings: Settings) -> None:
    conn = _prepare(settings)
    prefs = _prefs()
    data = strategy.system_gauge(conn, RULES, prefs, LHS, NOW)
    detail = (
        f"déstabilisation réelle au moins 106 000 PC ({_reading(LHS_READING)} : 105 000, plus tes 1 000 points depuis)"
    )
    position = "position estimée −1,7 % dans sa bande (−1,4 % au relevé)"
    live = track_view.live_view(data, my_power=ALD)
    assert live is not None and live["text"] == _thin(f"En direct, estimé : {detail} · {position}")
    assert live["counters"]["undermining"]["total"] == 106_000 and live["progress"] == pytest.approx(-5_828 / EXPLOITED)
    # la ligne Powerplay de l'écran Ici : l'âge du relevé en tête, puis la ligne de l'estimation et son conseil (ton
    # dernier gain a deux heures : le retard du compteur est passé)
    line = track_view.here_line(data, my_power=ALD)
    assert line["text"].startswith("Powerplay ici (relevé il y a 6 h) : Exploité, Li Yong-Rui")
    advice = f"dernier gain il y a 2 h : {LAG} ; {RELOAD}"
    assert _plain(line["live"]) == _thin(f"En direct, estimé : {detail} · {position} · {advice}")
    # « Ton bilan ici » : le compteur du système, avec le même détail
    assert line["recap"] == [
        _thin(
            f"déstabilisation du système en direct, estimée : au moins 106 000 PC ({_reading(LHS_READING)} : 105 000, plus"
            " tes 1 000 points depuis)"
        )
    ]
    # l'infobulle dit ce qu'est l'estimation, le retard du compteur qu'elle applique, et que les jugements restent
    # sur les relevés ; en sape, que le point près suppose la cible Powerplay de ta puissance relevée
    for tip in (line["tip"], track_view.track_box(data, my_power=ALD)["tip"], live["tip"]):
        assert "le jeu n'écrit les compteurs d'un système qu'à l'arrivée" in tip
        assert "Le jeu inscrit en plus tes points au compteur avec retard, jusqu'à 1 h (mesuré)" in tip
        assert (
            "au point près en déstabilisation, au taux des règles, dit « ≈ », en renforcement et en acquisition" in tip
        )
        assert "la position estimée ne compte que tes points" in tip
        assert "les alertes Discord et la projection au tick restent sur les seuls relevés" in tip
        assert (
            "En déstabilisation, « au point près » ne vaut que les jours où la ⌖ cible Powerplay d'Arissa Lavigny-Duval est"
            " relevée"
        ) in tip
        assert "Les compteurs la proposent" not in tip  # aucune proposition ici
    # les compteurs proposent la cible Powerplay un jour que tu n'as pas relevé : l'infobulle le nomme
    proposed = _lived(data, focus_proposed=["2026-09-23", "2026-09-25"], focus_probable=["2026-09-25"])
    tip = track_view.live_view(proposed, my_power=ALD)["tip"]
    assert (
        "Les compteurs la proposent le 23/09, 25/09 (preuve probable) : tant que tu ne l'as pas confirmée, tes points"
        " de ce jour sont estimés trop haut."
    ) in tip
    # les chiffres à leur couleur : le compteur à celle de sa courbe, tes points à la tienne, le conseil en avertissement
    colors = {"undermine": "#111111", "followed": "#222222", "warn": "#333333", "danger": "#444444", "muted": "#555555"}
    painted = track_view.here_line(data, colors, my_power=ALD)["live"]
    assert _thin("<span style='color:#111111'><b>106 000</b></span>") in painted
    assert _thin("<span style='color:#222222'><b>1 000</b></span>") in painted
    assert "<span style='color:#444444'><b>−1,7 %</b></span>" in painted  # sous le plancher
    assert f"<span style='color:#333333'>{advice}</span>" in painted
    # l'encadré date son relevé en avertissement quand le conseil vaut
    box = track_view.track_box(data, colors, my_power=ALD)["lines"]
    assert "dernier relevé <span style='color:#333333'><b>il y a 6 h</b></span>" in box[0]
    # chez toi : le renfort, daté de la veille, la position qui remonte
    home = strategy.system_gauge(conn, RULES, prefs, HOME, NOW)
    text = track_view.live_view(home, my_power=ALD)["text"]
    assert (
        _thin(f"renforcement au moins 5 500 PC ({_reading(HOME_READING)} : 5 000, plus tes ≈ 500 points depuis)")
        in text
    )
    progress = home["track"]["live"]["progress"]
    assert f"position estimée {track_view.pct(progress)} dans sa bande ({track_view.pct(home['progress'])} au" in text
    assert track_view.here_line(home, my_power=ALD)["recap"][0].startswith(
        "renforcement du système en direct, estimé :"
    )
    assert "En déstabilisation, « au point près »" not in track_view.live_view(home, my_power=ALD)["tip"]  # un renfort
    # le relevé compte tous tes points : ni ligne, ni compteur estimé, et l'encadré ne change pas
    eager = strategy.system_gauge(conn, RULES, prefs, EAGER, NOW)
    line = track_view.here_line(eager, my_power=ALD)
    assert track_view.live_view(eager, my_power=ALD) is None and line["live"] == "" and line["recap"] == []
    assert "En direct" not in "\n".join(track_view.track_box(eager, my_power=ALD)["lines"])
    assert "Estimation en direct" not in line["tip"]
    conn.close()


def test_the_gauge_and_the_chart_ends_carry_the_estimate(settings: Settings) -> None:
    conn = _prepare(settings)
    prefs = _prefs()
    data = strategy.detail(conn, RULES, prefs, LHS, NOW)
    view = track_view.gauge_view(data, my_power=ALD)
    live = view["live"]
    # la jauge : ta sape d'après le relevé au bout du segment, la position estimée ; le reste est la lecture
    assert live["undermining"] == pytest.approx(1_000 / EXPLOITED) and live["reinforcement"] == 0.0
    assert live["undermining_cp"] == 106_000 and live["reinforcement_cp"] is None
    assert live["current"] == pytest.approx(view["current"] - 1_000 / EXPLOITED)
    assert (view["current"], view["undermining_cp"]) == (data["progress"], data["reading"]["undermining"])
    assert view["projected"] == pytest.approx(data["reading"]["projected"] / EXPLOITED)  # le tick : sur les relevés
    assert "En direct, estimé : déstabilisation réelle au moins" in view["tip"]
    assert "la position au tick reste sur les seuls relevés" in view["tip"]
    # le bout des courbes : la sape « au moins », en paliers depuis le relevé ; la position, relevée puis estimée
    series = {entry["key"]: entry for entry in track_view.counter_chart(data, my_power=ALD)["series"]}
    assert series["undermining"]["end"] is None and series["reinforcement"]["end"] == _thin("renforcement 60 587")
    live = series["live:undermining"]
    assert (
        live["end"] == _thin("déstabilisation au moins 106 000")
        and live["color"] == "undermine"
        and live["style"] == "dot"
    )
    assert live["segments"] == [
        [(iso_utc(LHS_READING), 105_000.0), ("2026-09-29T10:00:00Z", 106_000.0), (iso_utc(NOW), 106_000.0)]
    ]
    assert track_view.progress_chart(data)["series"][0]["end"] == "−1,4 % · estimée −1,7 %"
    # un relevé en retard : le tronçon estimé monte d'abord, à l'instant du relevé, de tes points qu'il ne compte pas
    counters = {"undermining": _counter(105_000.0, 1_400.0, late=400.0, base_at="2026-09-29T05:30:00Z", base=105_000.0)}
    late = track_view.counter_chart(_lived(data, counters=counters), my_power=ALD)
    segments = next(entry for entry in late["series"] if entry["key"] == "live:undermining")["segments"]
    assert segments == [
        [
            (iso_utc(LHS_READING), 105_000.0),
            (iso_utc(LHS_READING), 105_400.0),
            ("2026-09-29T10:00:00Z", 106_400.0),
            (iso_utc(NOW), 106_400.0),
        ]
    ]
    # No current-cycle band or live curve: retain only the admitted state and its date above the existing estimate.
    lost = strategy.detail(conn, RULES, prefs, LOST, NOW)
    lost_gauge = track_view.gauge_view(lost, my_power=ALD)
    assert lost_gauge is not None and not lost_gauge["quantitative"]
    assert lost_gauge["state_context"]["key"] == lost["state"] and "current" not in lost_gauge
    assert not any(entry["key"].startswith("live:") for entry in track_view.counter_chart(lost)["series"])
    lines = [_plain(line) for line in track_view.track_box(lost, my_power=ALD)["lines"]]
    assert (
        "En direct, estimé : déstabilisation réelle au moins 100 PC (tes 100 points depuis le tick, aucun relevé de ce cycle)"
    ) in lines
    assert f"⚠ Dernier gain il y a 45 h : {LAG} ; {RELOAD}" in lines
    # le relevé compte tous tes points : la jauge et les courbes sont celles du relevé
    eager = strategy.detail(conn, RULES, prefs, EAGER, NOW)
    assert track_view.gauge_view(eager, my_power=ALD)["live"] is None
    assert track_view.counter_chart(eager, my_power=ALD)["series"][1]["end"] == _thin("déstabilisation 1 000")
    conn.close()


def test_the_advice_waits_for_the_counter_lag_after_your_last_gain(settings: Settings) -> None:
    """Un relevé pris trop tôt ne rapporte rien : tant que ton dernier gain est plus jeune que le retard du compteur
    (la règle mesurée, jamais un seuil d'affichage), l'écran dit seulement que tes points ne sont pas encore
    inscrits ; passé ce délai, le conseil, qui dit le délai."""
    conn = _prepare(settings)
    data = strategy.system_gauge(conn, RULES, _prefs(), LHS, NOW)
    assert not hasattr(track_view, "LIVE_STALE_HOURS")  # l'ancien seuil d'une heure sur l'âge du relevé n'existe plus
    # ton dernier gain date d'une minute, le relevé de six heures : pas de conseil, seulement le délai
    fresh = track_view.live_view(_lived(data, gain_age_minutes=1.0), my_power=ALD)
    assert fresh is not None and fresh["advice"] == "" and "au moins" in fresh["text"]
    assert fresh["wait"] == f"dernier gain il y a 1 min : {LAG}"
    assert track_view.live_view(_lived(data, gain_age_minutes=60.0), my_power=ALD)["advice"] == ""  # à l'heure juste
    late = track_view.live_view(_lived(data, gain_age_minutes=61.0), my_power=ALD)
    assert late["wait"] == "" and late["advice"] == f"dernier gain il y a 1 h 01 : {LAG} ; {RELOAD}"
    # le délai dit est celui de la règle : une autre valeur se dit telle quelle
    other = track_view.live_view(_lived(data, lag_minutes=45.0, gain_age_minutes=50.0), my_power=ALD)
    assert other["advice"].startswith("dernier gain il y a 50 min : le jeu met jusqu'à 45 min à inscrire tes points")
    assert tracking.lag_text(90) == "1 h 30" and tracking.lag_text(60) == "1 h" and tracking.lag_text(45) == "45 min"
    # avant le délai, la ligne de l'écran Ici et l'encadré le disent sans avertissement ; l'âge du relevé reste neutre
    colors = {"warn": "#333333", "muted": "#555555"}
    waiting = _lived(data, gain_age_minutes=12.0)
    painted = track_view.here_line(waiting, colors, my_power=ALD)
    assert f"<span style='color:#555555'>dernier gain il y a 12 min : {LAG}</span>" in painted["live"]
    assert "#333333" not in painted["live"] and painted["stale"] is False
    box = track_view.track_box(waiting, colors, my_power=ALD)["lines"]
    assert "dernier relevé il y a 6 h" in box[0] and "#333333" not in box[0]
    assert f"<span style='color:#555555'>Dernier gain il y a 12 min : {LAG}</span>" in box
    assert track_view.age_fine(0.75) == "il y a 45 min" and track_view.age_fine(2.0) == "il y a 2 h"
    assert track_view.age_fine(9.99) == "il y a 9 h 59" and track_view.age_fine(10.2) == "il y a 10 h"
    # tu n'es pas dans le système : recharger la partie n'y relèverait rien, l'écran dit d'où viendra le relevé
    away = track_view.live_view(data, my_power=ALD, on_site=False)["advice"]
    assert away == f"dernier gain il y a 2 h : {LAG} ; {AWAY}"
    assert "recharge" not in away
    # sans relevé du cycle, la même règle
    lost = strategy.system_gauge(conn, RULES, _prefs(), LOST, NOW)
    assert track_view.live_view(lost, my_power=ALD)["advice"] == f"dernier gain il y a 45 h : {LAG} ; {RELOAD}"
    line = track_view.here_line(lost, my_power=ALD)
    assert line["recap"] == [
        "déstabilisation du système en direct, estimée : au moins 100 PC (tes 100 points depuis le tick, aucun relevé de ce"
        " cycle)"
    ]
    conn.close()


def test_the_sheet_document_says_the_same_age_as_the_box(settings: Settings) -> None:
    """Le document à droite de la fiche arrondissait l'âge du relevé à l'heure (« il y a 2 h ») quand l'encadré disait
    « il y a 1 h 43 » : le même âge partout, à la minute sous dix heures."""
    conn = _prepare(settings)
    for minutes, said in ((103, "il y a 1 h 43"), (45, "il y a 45 min"), (120, "il y a 2 h"), (599, "il y a 9 h 59")):
        now = LHS_READING + timedelta(minutes=minutes)
        data = strategy.detail(conn, RULES, _prefs(), LHS, now)
        facts = dict(data["document"].facts)
        assert facts["Relevé"] == said, minutes
        head = _plain(track_view.track_box(data, my_power=ALD)["lines"][0])
        assert head.endswith(f"dernier relevé {said}")
        assert track_view.here_line(data, my_power=ALD)["text"].startswith(f"Powerplay ici (relevé {said}) :")
    # au-delà de dix heures, à l'heure, comme avant ; un relevé d'un cycle précédent garde son âge arrondi
    data = strategy.detail(conn, RULES, _prefs(), LHS, LHS_READING + timedelta(hours=10, minutes=20))
    assert dict(data["document"].facts)["Relevé"] == "il y a 10 h"
    lost = strategy.detail(conn, RULES, _prefs(), LOST, NOW)
    assert dict(lost["document"].facts)["Relevé"].startswith("il y a 9 j (")
    assert tracking.fine_age(1.72) == (1, 43) and tracking.fine_age(0.5) is None and tracking.fine_age(12) is None
    conn.close()


def test_an_acquisition_race_counts_your_points_since_its_last_reading(settings: Settings) -> None:
    conn = _prepare(settings)
    prefs = _prefs()
    first = [{"Power": ALD, "ConflictProgress": 0.05}, {"Power": "Li Yong-Rui", "ConflictProgress": 0.02}]
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM pp_observations WHERE system_address = ? AND observed_at > '2026-09-26'", (ACQ,))
    _system(conn, ACQ, "Vide", 30.0, state="Unoccupied", power=None, progress=None, reinforcement=None,
            undermining=None, at="2026-09-25T12:00:00Z", conflict=first)  # fmt: skip
    conn.execute("COMMIT")
    data = strategy.detail(conn, RULES, prefs, ACQ, NOW)
    live = data["track"]["live"]
    assert live["counters"] == {"acquisition": _counter(6_000.0, 1_000.0)}
    assert live["margin"] is None and live["progress"] is None and live["reading_progress"] is None
    assert strategy.system_gauge(conn, RULES, prefs, ACQ, NOW)["track"]["live"] == live
    at = datetime(2026, 9, 25, 12, tzinfo=UTC)
    said = _thin(f"points de ta puissance au moins 7 000 PC ({_reading(at)} : 6 000, plus tes ≈ 1 000 points depuis)")
    lines = [_plain(line) for line in track_view.track_box(data, my_power=ALD)["lines"]]
    assert f"En direct, estimé : {said}" in lines
    assert f"⚠ Dernier gain il y a 47 h : {LAG} ; {RELOAD}" in lines
    line = track_view.here_line(data, my_power=ALD)
    assert line["text"].startswith("Powerplay ici (relevé il y a 4 j) : inoccupé, course d'acquisition")
    assert line["recap"] == [
        _thin(
            f"points de ta puissance en direct, estimés : au moins 7 000 PC ({_reading(at)} : 6 000, plus tes"
            " ≈ 1 000 points depuis)"
        )
    ]
    # un seul point que le relevé ne compte pas : le singulier
    one = _lived(data, counters={"acquisition": _counter(6_000.0, 1.0)})
    assert "plus ton point gagné depuis" in track_view.live_view(one, my_power=ALD)["text"]
    conn.close()


def test_the_detail_says_where_the_number_comes_from() -> None:
    """Les formes du détail (`track_view.live_view`) : le relevé plus tes points depuis ; un relevé en retard (d'où
    part le chiffre, et que le dernier relevé ne les compte pas encore, ou pas tous) ; le tick pour repère ; tes seuls
    points du délai quand le manque dépasse ce que le retard explique."""
    now = TICK + timedelta(days=3, hours=5)
    observed, base = now - timedelta(minutes=1), now - timedelta(minutes=20)

    def said(counter: dict[str, Any], kind: str = "undermining") -> str:
        data = {
            "generated_at": iso_utc(now),
            "cycle": {"cycle": 2960, "started_at": iso_utc(TICK), "tick_at": iso_utc(TICK + timedelta(days=7))},
            "track": {
                "defender": LYR,
                "live": {"observed_at": iso_utc(observed), "counters": {kind: counter}, "lag_minutes": 60.0,
                         "gain_age_minutes": 14.0},
            },
        }  # fmt: skip
        return track_view.live_view(data, my_power=ALD)["counters"][kind]["detail"]

    last, first = f"relevé de {_clock(observed)}", f"relevé de {_clock(base)}"
    assert said(_counter(7_700.0, 245.0)) == _thin(f"{last} : 7 700, plus tes 245 points depuis")
    late = {"late": 245.0, "base_at": iso_utc(base), "base": 7_700.0}
    assert said(_counter(7_700.0, 245.0, **late)) == _thin(
        f"{first} : 7 700, plus tes 245 points depuis ; le {last} ne les compte pas encore"
    )
    # le dernier relevé en compte une partie : le texte part du premier, et dit le compteur du dernier
    part = {"late": 120.0, "base_at": iso_utc(base), "base": 7_700.0}
    assert said(_counter(7_825.0, 120.0, **part)) == _thin(
        f"{first} : 7 700, plus tes 245 points depuis ; le {last} (7 825) ne les compte pas encore tous"
    )
    # un seul point, et le tick pour repère
    one = {"late": 1.0, "base_at": iso_utc(base), "base": 7_700.0}
    assert said(_counter(7_700.0, 1.0, **one)) == _thin(
        f"{first} : 7 700, plus ton point gagné depuis ; le {last} ne le compte pas encore"
    )
    tick = {"late": 500.0, "base_at": iso_utc(TICK), "base": 0.0}
    assert said(_counter(0.0, 500.0, **tick)) == f"tes 500 points depuis le tick ; le {last} ne les compte pas encore"
    # le manque dépasse tes points du délai : eux seuls s'ajoutent au dernier relevé, depuis l'heure dite
    since = {"late": 1_800.0, "since": iso_utc(observed - timedelta(minutes=60))}
    assert said(_counter(14_012.0, 1_800.0, **since)) == _thin(
        f"{last} : 14 012, plus tes 1 800 points gagnés depuis {_clock(observed - timedelta(minutes=60))}, qu'il ne"
        " compte pas encore"
    )
    # en renfort, au taux des règles : « ≈ »
    assert said(_counter(38_317.0, 84.0, late=84.0, base_at=iso_utc(base), base=38_317.0), "reinforcement") == _thin(
        f"{first} : 38 317, plus tes ≈ 84 points depuis ; le {last} ne les compte pas encore"
    )


def _has_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(_has_key(item, key) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_has_key(item, key) for item in value)
    return False


def test_cards_alerts_and_the_projection_stay_on_the_readings(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rien d'estimé dans les jugements : le tableau de bord, les alertes de défense et leur message Discord se
    calculent sans l'estimation (interdite, ils ne changent pas), et la lecture, la jauge et la projection de la fiche
    gardent les chiffres du relevé."""
    conn = _prepare(settings)
    prefs = _prefs()
    view = strategy.build(conn, RULES, prefs, NOW)
    config = alerts.PowerplayAuto(controlled_only=False, alerts=True)
    defense = alerts.defense_alerts(view, config)
    assert [alert.address for alert in defense] == [HOME]  # Maison, sous son plancher : là où tu as renforcé depuis
    assert not _has_key(view, "live")
    home = strategy.detail(conn, RULES, prefs, HOME, NOW, view=view)
    live, reading = home["track"]["live"], home["reading"]
    # la fiche : marge, jauge et projection au tick sont celles du relevé, l'estimation est à côté
    assert live["margin"] == pytest.approx(reading["margin"] + 500)
    assert home["track"]["gauge"]["current"] == home["progress"] == pytest.approx(reading["margin"] / FORTIFIED)
    assert home["track"]["gauge"]["reinforcement"] == pytest.approx(5_000 / FORTIFIED)
    projection = home["track"]["projection"]
    assert (projection["from_at"], projection["from_progress"]) == (home["observed_at"], home["progress"])
    assert projection["margin"] == reading["projected"]
    # la carte de défense chiffre l'effort sur le relevé : tes 500 points d'après n'en sont pas retirés
    card = next(card for card in home["cards"] if card["section"] == alerts.ALERT_SECTION)
    assert card == defense[0].data and "au moins" not in str(card["headline"])

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("l'estimation en direct n'entre dans aucun jugement")

    monkeypatch.setattr(tracking, "live_estimate", forbidden)
    assert strategy.build(conn, RULES, prefs, NOW) == view
    # le périmètre Discord porte ces mêmes préférences (décision 8) : ce qui part se juge comme l'écran
    snap = alerts.snapshot(conn, RULES, alerts.Scope(prefs=prefs), {"powerplay": config, "bgs": alerts.BgsAuto()}, NOW)
    assert [alert.data for alert in alerts.defense_alerts(snap.pp_view, config)] == [alert.data for alert in defense]
    message = alerts.alert_message(
        "powerplay", alerts.defense_alerts(snap.pp_view, config), snap, NOW, lang=share.FRENCH
    )
    assert "au moins 5" not in str(message) and "En direct" not in str(message)
    with pytest.raises(AssertionError, match="aucun jugement"):
        strategy.detail(conn, RULES, prefs, HOME, NOW)  # la fiche, elle, affiche l'estimation
    conn.close()


def test_a_new_reading_ends_the_estimate(settings: Settings) -> None:
    """Un relevé pris une fois le retard du compteur passé (ton arrivée, un relais EDDN) contient tes gains : plus
    rien à estimer."""
    conn = _prepare(settings)
    prefs = _prefs()
    assert strategy.system_gauge(conn, RULES, prefs, LHS, NOW)["track"]["live"] is not None
    conn.execute("BEGIN IMMEDIATE")
    at = "2026-09-29T11:00:00Z"
    progress = strategy.detail(conn, RULES, prefs, LHS, NOW)["progress"] - 1_000 / EXPLOITED
    _obs(conn, LHS, at, state="Exploited", power="Li Yong-Rui", progress=progress, reinforcement=60_587,
         undermining=106_000)  # fmt: skip
    _system(conn, LHS, "Aster 42", 10.0, state="Exploited", power="Li Yong-Rui", progress=progress,
            reinforcement=60_587, undermining=106_000, at=at)  # fmt: skip
    conn.execute("COMMIT")
    data = strategy.system_gauge(conn, RULES, prefs, LHS, NOW)
    assert data["track"]["live"] is None and data["reading"]["undermining"] == 106_000
    line = track_view.here_line(data, my_power=ALD)
    assert line["text"].startswith("Powerplay ici (relevé il y a 1 h) : Exploité") and line["live"] == ""
    assert START < datetime(2026, 9, 29, 11, tzinfo=UTC) < NOW
    conn.close()


# --- la fenêtre, hors écran -------------------------------------------------------------------------------------------


def test_the_here_screen_shows_the_live_line_the_gauge_and_the_recap(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app import theme

    app, engine, window = _window(settings, monkeypatch)
    try:
        # tu es à Aster 42 : le conseil de recharger la partie vaut (ton dernier gain a deux heures)
        stamp = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        engine.live.feed_events(
            [{"timestamp": stamp, "event": "Location", "StarSystem": "Aster 42", "SystemAddress": LHS, "Docked": False}]
        )
        window.here.guide_address = LHS
        window.here.refresh_here(force=True)
        assert not window.here.here_pp_live.isHidden() and not window.here.here_recap_live.isHidden()
        shown = _plain(window.here.here_pp_live.text()).replace(" ", " ")
        assert shown.startswith(_thin("En direct, estimé : déstabilisation réelle au moins 106 000 PC (relevé d"))
        assert _thin("105 000, plus tes 1 000 points depuis) · position estimée −1,7 %") in shown
        assert shown.endswith(f"dernier gain il y a 2 h : {LAG} ; {RELOAD}")
        assert (
            theme.color("warn") in window.here.here_pp_live.text()
            and theme.color("followed") in window.here.here_pp_live.text()
        )
        assert window.here.here_pp_live.wordWrap()  # à 944 px, la ligne passe à la ligne : rien ne se coupe
        assert "Estimation en direct" in window.here.here_pp_live.toolTip()
        recap = window.here.here_recap_live.text()
        assert recap.startswith(_thin("déstabilisation du système en direct, estimée : au moins 106 000 PC (relevé d"))
        assert "restent sur les seuls relevés" in window.here.here_recap_live.toolTip()
        # le retard du compteur y est dit, jamais un emplacement laissé vide (« jusqu'à {0} »)
        for tip in (window.here.here_pp_live.toolTip(), window.here.here_recap_live.toolTip()):
            assert "jusqu'à 1 h (mesuré)" in tip and "{" not in tip
        labels = window.here.here_gauge.labels()
        assert "relevé −1,4 % → estimé −1,7 %" in labels and "maintenant −1,4 %" not in labels
        window.here.here_gauge.grab()  # la jauge se dessine avec son second repère
        assert any(key == "now" for key, _x, _start, _end in window.here.here_gauge.placed)
        # ailleurs que sur place : le conseil dit d'où viendra le prochain relevé
        engine.live.feed_events(
            [{"timestamp": stamp, "event": "Location", "StarSystem": "Maison", "SystemAddress": HOME, "Docked": False}]
        )
        window.here.refresh_here(force=True)
        assert AWAY in _plain(window.here.here_pp_live.text())
        # un système dont le relevé compte tous tes points : ni ligne, ni compteur estimé
        window.here.guide_address = EAGER
        window.here.refresh_here(force=True)
        assert window.here.here_pp_live.isHidden() and window.here.here_recap_live.isHidden()
        assert "progression relevée 10,0 %" in window.here.here_gauge.labels()
        window.here.guide_address = 999_999  # hors de la table des systèmes
        window.here.refresh_here(force=True)
        assert (
            window.here.here_pp_live.isHidden()
            and window.here.here_recap_live.isHidden()
            and window.here.here_gauge.isHidden()
        )
    finally:
        _close(app, engine, window)


def test_the_sheet_shows_the_estimate_in_the_box_the_gauge_and_the_chart(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, window = _window(settings, monkeypatch)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        window.resize(1520, 793)
        window.show()
        window.open_system(HOME, None, facet="powerplay")  # la fiche consultée (lot B, tranche 4)
        page = window.consulted.powerplay_panel
        for _ in range(5):
            app.processEvents()
        # `fit.rich` tient les milliers d'un bloc (espace insécable) : relus ici comme Emerit les écrit
        text = page.track_box.plain_text().replace(" ", " ")
        assert _thin("En direct, estimé : renforcement au moins 5 500 PC (relevé d") in text
        # tu n'es pas à Maison : pas de « recharge la partie », le relevé viendra d'une arrivée
        assert f"⚠ Dernier gain il y a 17 h : {LAG} ; {AWAY}" in text
        assert "recharge la partie" not in text
        labels = page.track_box.gauge.labels()
        assert _thin("renforcement +5 500 au moins") in labels and any(label.startswith("relevé ") for label in labels)
        assert _thin("renforcement au moins 5 500") in page.counter_chart.end_texts()
        assert (
            "Renforcement en direct, estimé (dernier relevé + tes points depuis)" in page.counter_chart.legend_labels()
        )
        assert "Estimation en direct" in page.track_box.text.toolTip()
        for chart in (page.counter_chart, page.pp_chart, page.track_box.gauge):
            chart.grab()
        # le document de la fiche et l'encadré disent le même âge du relevé
        assert "il y a 18 h" in page.detail_text.toPlainText() and "dernier relevé il y a 18 h" in text
        # sur place, le conseil est de recharger la partie
        stamp = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        engine.live.feed_events(
            [{"timestamp": stamp, "event": "Location", "StarSystem": "Maison", "SystemAddress": HOME, "Docked": False}]
        )
        window.open_system(HOME, None, facet="powerplay")  # la fiche consultée (lot B, tranche 4)
        page = window.consulted.powerplay_panel
        assert f"⚠ Dernier gain il y a 17 h : {LAG} ; {RELOAD}" in page.track_box.plain_text()
        window.hide()
    finally:
        _close(app, engine, window)
