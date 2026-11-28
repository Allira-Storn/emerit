# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La cible du jour, relevée par jour et déduite des compteurs (tranche « Ciblage du jour », 29 septembre 2026).

Gains et relevés rejoués, synthétiques : chaque gain de déstabilisation apporte floor(mérites ÷ taux) points au compteur du
système, 4,6 sans ciblage, 5,6 dans la cible du jour (4 × 1,40), 5,06 et 6,16 avec l'avantage d'escadron. La déduction
PROPOSE, avec sa preuve ; rien ne s'applique sans ta confirmation ; un refus se garde ; une preuve faible se dit faible.
Journaux synthétiques et dossiers temporaires : jamais les journaux réels ni le `.env`."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import contribution, focus, score, strategy, tracking, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.powerplay import cycle_id, cycle_start, iso_utc
from emerit.rules import FocusRules, load_rules, parse_rules
from emerit.storage import db, repo, schema
from emerit.tracking import Cycle, Merit, Point
from tests.conftest import write_journal

RULES = load_rules()
ALD = "Arissa Lavigny-Duval"
ZT = "Zemina Torval"
CYCLE = cycle_id(datetime(2026, 9, 22, 12, tzinfo=UTC))  # du jeudi 17/09 07:00 au jeudi 24/09 07:00 UTC
START, TICK = cycle_start(CYCLE), cycle_start(CYCLE + 1)
# 28 000 mérites : 6 086 points sans ciblage (÷ 4,6), 5 000 dans la cible du jour (÷ 5,6)
GAIN = 28_000
NORMAL, FOCUSED = 6_086, 5_000


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, day, hour, minute, tzinfo=UTC)


def _cycle(readings: list[tuple[datetime, float]]) -> Cycle:
    """Un cycle du système et ses relevés du compteur de déstabilisation (brut)."""
    cycle = Cycle(cycle=CYCLE, start=START, tick=TICK, state="Fortified", power=ZT, band=650_000.0, erosion=0.0)
    for at, counter in readings:
        cycle.points.append(Point(at, 0.0, counter, counter, 0.3, "read", "Fortified", ZT))
    return cycle


def _gains(*moments: datetime, merits: int = GAIN, squadron: float = 0.0) -> list[Merit]:
    return [Merit(at=at, kind="undermining", merits=merits, cp=0.0, squadron=squadron) for at in moments]


def test_the_day_of_the_game_starts_at_the_rule_hour() -> None:
    """Le jour du jeu va de `change_hour_utc` à la même heure le lendemain : minuit UTC par défaut, « à confirmer » ;
    une autre heure décale le jour d'un relevé fait avant elle."""
    assert RULES.focus.change_hour_utc == 0 and RULES.focus.change_hour_confirmed is False
    assert RULES.focus.day(_at(23, 0, 30)) == "2026-09-23" and RULES.focus.day("2026-09-22T23:59:59Z") == "2026-09-22"
    later = FocusRules(change_hour_utc=4)
    assert later.day(_at(23, 3, 59)) == "2026-09-22" and later.day(_at(23, 4)) == "2026-09-23"
    assert later.day_start("2026-09-23") == _at(23, 4)
    # une heure fractionnaire : affichée comme elle s'applique, heures et minutes, jamais tronquée
    half = FocusRules(change_hour_utc=7.5)
    assert half.change_clock == "07:30" and half.day(_at(23, 7, 10)) == "2026-09-22"
    assert half.day(_at(23, 7, 30)) == "2026-09-23" and RULES.focus.change_clock == "00:00"
    assert "de 07:30 UTC" in focus.change_text({"change": half.change_clock, "change_confirmed": True})
    assert RULES.focus.margin(100) == 3 and RULES.focus.margin(15_499) == pytest.approx(15.499)
    with pytest.raises(ValueError):
        parse_rules({"powerplay": {"focus": {"change_hour_utc": 24}}})
    with pytest.raises(ValueError):
        parse_rules({"powerplay": {"focus": {"strong_windows": 0}}})


def test_three_exact_windows_at_the_focused_rate_are_a_strong_proof() -> None:
    """Le 23/09 : trois intervalles de relevés exacts au taux ciblé, aucun au taux normal ; le troisième, un relevé en
    retard (4 000 points pour 5 000), s'étend au relevé suivant et y devient exact."""
    cycle = _cycle(
        [(_at(23, 6), 1_000), (_at(23, 8), 6_000), (_at(23, 10), 11_000), (_at(23, 12), 15_000), (_at(23, 13), 16_000)]
    )
    proofs = focus.deduce(RULES, ALD, [cycle], _gains(_at(23, 7), _at(23, 9), _at(23, 11)))
    proof = proofs["2026-09-23"]
    assert (proof.verdict, proof.strength) == (focus.FOCUSED, focus.STRONG)
    assert [w.verdict for w in proof.windows] == [focus.EXACT_FOCUSED] * 3
    assert [(w.normal, w.focused, w.spans) for w in proof.windows] == [(NORMAL, FOCUSED, 1)] * 2 + [
        (NORMAL, FOCUSED, 2)
    ]
    assert focus.proof_text(proof.as_dict()) == (
        "3 intervalles de relevés sur 3 exacts au taux ciblé (÷ 5,6), aucun au taux normal (÷ 4,6) : preuve forte"
    )
    tip = focus.window_text(proof.windows[2].as_dict())
    assert tip == (
        "23/09 10:00 → 13:00 UTC : compteur +5 000 ; prévu 5 000 au taux ciblé (÷ 5,6), 6 086 au taux"
        " normal (÷ 4,6) ; exact au taux ciblé (1 gain, 2 intervalles réunis : un relevé en retard sur tes gains)"
    )


def test_a_late_reading_does_not_make_a_normal_day_look_focused() -> None:
    """A later reading catches up with the outstanding gains and confirms a normal day."""
    cycle = _cycle([(_at(20, 9), 0), (_at(20, 14), 2 * NORMAL), (_at(20, 16), 3 * NORMAL)])
    proof = focus.deduce(RULES, ALD, [cycle], _gains(_at(20, 10), _at(20, 11), _at(20, 13, 50)))["2026-09-20"]
    assert [(w.verdict, w.spans) for w in proof.windows] == [(focus.EXACT_NORMAL, 2)]
    assert (proof.verdict, proof.strength) == (focus.NORMAL, focus.PROBABLE)  # un seul intervalle : probable
    assert focus.proof_text(proof.as_dict()).endswith(": preuve probable")


def test_a_late_reading_that_looks_focused_is_checked_against_the_next_one() -> None:
    """Un relevé en retard qui ne compte que 23/28 de tes points (1,15 ÷ 1,40) ressemble au taux ciblé : 28 gains
    égaux un jour normal, le compteur à 23 000 puis à 28 000 sans nouveau gain. Le relevé suivant le dément : l'intervalle
    réuni compte exact au taux normal, et rien n'est proposé. Un vrai jour ciblé garde son intervalle, que le relevé
    suivant reste où il est ou que d'autres joueurs le fassent monter."""
    gains = _gains(*[_at(20, 9, minute) for minute in range(1, 29)], merits=4_600)  # 1 000 points chacun, 821 ciblé
    late = _cycle([(_at(20, 9), 0), (_at(20, 10), 23_000), (_at(20, 11), 28_000)])
    proof = focus.deduce(RULES, ALD, [late], gains)["2026-09-20"]
    assert [(w.verdict, w.spans, w.normal, w.focused) for w in proof.windows] == [
        (focus.EXACT_NORMAL, 2, 28_000, 22_988)
    ]
    assert (proof.verdict, proof.strength) == (focus.NORMAL, focus.PROBABLE)
    # deux fois de suite : preuve forte du taux normal, jamais une proposition de ciblage
    more = _gains(*[_at(20, 13, minute) for minute in range(1, 29)], merits=4_600)
    twice = _cycle(
        [(_at(20, 9), 0), (_at(20, 10), 23_000), (_at(20, 11), 28_000), (_at(20, 14), 51_000), (_at(20, 15), 56_000)]
    )
    again = focus.deduce(RULES, ALD, [twice], gains + more)["2026-09-20"]
    assert (again.verdict, again.strength) == (focus.NORMAL, focus.STRONG)
    entry = focus.days(RULES, ALD, [twice], gains + more, {}, since=_at(19, 0), now=_at(20, 16))[0]
    assert entry["proposal"] is None and entry["agrees"]
    # un vrai jour ciblé : le relevé suivant ne rejoint pas la prévision normale, l'intervalle reste exact au taux ciblé
    for following in (FOCUSED, FOCUSED + 5_000):
        real = _cycle([(_at(23, 6), 0), (_at(23, 8), FOCUSED), (_at(23, 10), following)])
        kept = focus.deduce(RULES, ALD, [real], _gains(_at(23, 7)))["2026-09-23"]
        assert [(w.verdict, w.spans) for w in kept.windows] == [(focus.EXACT_FOCUSED, 1)]


def test_other_players_and_flat_windows_prove_nothing() -> None:
    """D'autres joueurs sapaient (le compteur gagne bien plus que tes points) : aucun taux n'est exact, pas de preuve ;
    trois gains de 33 mérites ne départagent pas les deux taux (7 et 5 points)."""
    busy = _cycle([(_at(21, 6), 0), (_at(21, 8), 9_000), (_at(21, 10), 18_500)])
    proof = focus.deduce(RULES, ALD, [busy], _gains(_at(21, 7), _at(21, 9)))["2026-09-21"]
    assert [w.verdict for w in proof.windows] == [focus.NOISY, focus.NOISY]
    assert (proof.verdict, proof.strength) == (None, focus.ABSENT)
    assert focus.proof_text(proof.as_dict()) == "2 intervalles de relevés, aucun ne départage les deux taux"
    flat = _cycle([(_at(21, 6), 0), (_at(21, 8), 21)])
    small = focus.deduce(RULES, ALD, [flat], _gains(_at(21, 7), _at(21, 7, 1), _at(21, 7, 2), merits=33))
    assert [w.verdict for w in small["2026-09-21"].windows] == [focus.FLAT]
    assert small["2026-09-21"].strength == focus.ABSENT


def test_a_counter_below_the_normal_rate_leans_focused_only_when_the_next_reading_confirms_it() -> None:
    """Un compteur resté sous tes points au taux normal, à 2 % près de la prévision ciblée : preuve probable, si le
    relevé suivant ne le rattrape pas ; sans relevé suivant, c'était peut-être un retard, rien n'est proposé."""
    leaning = _cycle([(_at(22, 6), 0), (_at(22, 8), 5_050), (_at(22, 10), 5_050)])
    proof = focus.deduce(RULES, ALD, [leaning], _gains(_at(22, 7)))["2026-09-22"]
    assert [w.verdict for w in proof.windows] == [focus.LEANS_FOCUSED]
    assert (proof.verdict, proof.strength) == (focus.FOCUSED, focus.PROBABLE)
    assert focus.proof_text(proof.as_dict()).startswith("le compteur a gagné moins que tes points au taux normal")
    alone = _cycle([(_at(22, 6), 0), (_at(22, 8), 5_050)])
    unverified = focus.deduce(RULES, ALD, [alone], _gains(_at(22, 7)))["2026-09-22"]
    assert [w.verdict for w in unverified.windows] == [focus.UNVERIFIED]
    assert unverified.strength == focus.ABSENT
    # rattrapé ensuite (d'autres joueurs, ou le retard) : le taux normal redevient possible, rien ne penche
    caught = _cycle([(_at(22, 6), 0), (_at(22, 8), 5_050), (_at(22, 10), 6_500)])
    assert focus.deduce(RULES, ALD, [caught], _gains(_at(22, 7)))["2026-09-22"].strength == focus.ABSENT


def test_windows_never_mix_two_days_and_both_rates_contradict() -> None:
    """Un intervalle qui encadre des gains de deux jours ne se lit pour aucun ; un jour exact aux deux taux est
    contradictoire (la cible a pu changer dans la journée) : rien n'est proposé."""
    across = _cycle([(_at(22, 22), 0), (_at(23, 2), NORMAL + FOCUSED)])
    assert focus.deduce(RULES, ALD, [across], _gains(_at(22, 23), _at(23, 1))) == {}
    both = _cycle([(_at(23, 6), 0), (_at(23, 8), FOCUSED), (_at(23, 10), FOCUSED + NORMAL)])
    proof = focus.deduce(RULES, ALD, [both], _gains(_at(23, 7), _at(23, 9)))["2026-09-23"]
    assert (proof.verdict, proof.strength) == (None, focus.CONTRADICTORY)
    assert focus.proof_text(proof.as_dict()) == (
        "les intervalles se contredisent (exacts au taux ciblé : 1 ; exacts au taux normal : 1) : preuve"
        " contradictoire, la cible a pu changer dans la journée"
    )
    # un penchant n'est pas un intervalle exact : la phrase les compte à part
    leaning = {**proof.as_dict(), "exact_focused": 0, "leans_focused": 1}
    assert "(exacts au taux ciblé : 0 ; sous le taux normal, près du taux ciblé : 1 ; exacts au taux normal : 1)" in (
        focus.proof_text(leaning)
    )
    # sans puissance, pas de bonus ciblé : rien à déduire
    assert focus.deduce(RULES, None, [both], _gains(_at(23, 7))) == {}


def test_the_deduction_follows_the_change_hour_of_the_rules() -> None:
    """Une heure de changement non nulle décale les jours de la déduction comme ceux des relevés : à 04:00 UTC, un gain
    de 02:00 le 23/09 appartient au 22/09, et un intervalle qui encadre un gain de 03:00 et un de 05:00 mêle deux jours
    (il ne prouve rien), quand minuit les lisait ensemble."""
    later = replace(RULES, focus=replace(RULES.focus, change_hour_utc=4.0))
    cycle = _cycle([(_at(23, 1), 0), (_at(23, 2, 30), FOCUSED), (_at(23, 6), 3 * FOCUSED)])
    gains = _gains(_at(23, 2), _at(23, 3), _at(23, 5))
    midnight = focus.deduce(RULES, ALD, [cycle], gains)
    assert list(midnight) == ["2026-09-23"] and midnight["2026-09-23"].strength == focus.STRONG
    shifted = focus.deduce(later, ALD, [cycle], gains)
    assert list(shifted) == ["2026-09-22"]  # le gain de 02:00 ; ceux de 03:00 et 05:00 sont de deux jours
    assert [w.verdict for w in shifted["2026-09-22"].windows] == [focus.EXACT_FOCUSED]
    listed = focus.days(later, ALD, [cycle], gains, {}, since=_at(22, 4), now=_at(23, 12), whole_days=True)
    assert [(e["day"], e["gains"], e["today"]) for e in listed] == [("2026-09-23", 1, True), ("2026-09-22", 2, False)]
    assert focus.view(later, ALD, [cycle], gains, {}, since=_at(22, 4), now=_at(23, 12))["change"] == "04:00"


def test_the_squadron_rate_follows_each_gain() -> None:
    """Use the membership and targeting bonus in force when each gain occurred."""
    cycle = _cycle([(_at(23, 5), 16_000), (_at(23, 9), 20_000), (_at(23, 11), 25_000)])
    gains = _gains(_at(23, 6), merits=24_640, squadron=0.10) + _gains(_at(23, 10), merits=30_800, squadron=0.10)
    proof = focus.deduce(RULES, ALD, [cycle], gains)["2026-09-23"]
    assert [(w.focused, w.normal) for w in proof.windows] == [(4_000, 4_869), (5_000, 6_086)]
    assert proof.windows[0].verdict == focus.EXACT_FOCUSED and proof.strength == focus.STRONG
    assert "(÷ 6,16), aucun au taux normal (÷ 5,06)" in focus.proof_text(proof.as_dict())
    joined = _cycle([(_at(21, 18), 0), (_at(21, 23), 11_000)])
    both = _gains(_at(21, 18, 20), merits=4_600) + _gains(_at(21, 20), merits=50_600, squadron=0.10)
    mixed = focus.deduce(RULES, ALD, [joined], both)["2026-09-21"]
    assert [(w.verdict, w.normal, w.focused) for w in mixed.windows] == [(focus.EXACT_NORMAL, 11_000, 9_035)]
    assert mixed.windows[0].normal_rates == (pytest.approx(4.6), pytest.approx(5.06))
    assert focus.window_text(mixed.windows[0].as_dict()) == (
        "21/09 18:00 → 23:00 UTC : compteur +11 000 ; prévu 9 035 au taux ciblé (÷ 5,6 puis ÷ 6,16), 11 000 au"
        " taux normal (÷ 4,6 puis ÷ 5,06) ; exact au taux normal (2 gains)"
    )
    assert focus.proof_text(mixed.as_dict()) == (
        "1 intervalle de relevés sur 1 exact au taux normal (÷ 4,6 puis ÷ 5,06), aucun au taux ciblé (÷ 5,6 puis"
        " ÷ 6,16) : preuve probable"
    )


def test_days_propose_against_your_box_and_keep_a_refusal() -> None:
    """Les jours de déstabilisation, du plus récent au plus ancien : une preuve qui dit le contraire de ta case propose, avec son
    enjeu ; qui la suit le dit (l'état, et la force) ; un refus se garde, et la ligne dit que ta case contredit les
    compteurs ; un jour relevé sans gain reste listé ; un ciblage relevé que les compteurs démentent est à retirer."""
    cycle = _cycle(
        [(_at(22, 6), 0), (_at(22, 8), NORMAL), (_at(22, 10), 2 * NORMAL), (_at(23, 6), 2 * NORMAL)]
        + [(_at(23, 8), 2 * NORMAL + FOCUSED), (_at(23, 10), 2 * NORMAL + 2 * FOCUSED)]
    )
    merits = _gains(_at(22, 7), _at(22, 9), _at(23, 7), _at(23, 9))
    now, since = _at(23, 12), _at(19, 0)
    noted = {"2026-09-21": {"focused": False, "origin": repo.FOCUS_NOTED, "observed_at": iso_utc(_at(21, 10))}}
    entries = focus.days(RULES, ALD, [cycle], merits, noted, since=since, now=now)
    assert [e["day"] for e in entries] == ["2026-09-23", "2026-09-22", "2026-09-21"]
    today, normal, old = entries
    assert today["today"] and today["proposal"] == focus.FOCUSED and today["merits"] == 2 * GAIN
    assert normal["proposal"] is None and normal["verdict"] == focus.NORMAL and normal["agrees"]
    assert normal["stake"] is None and focus.origin_text(normal) == "les compteurs disent non ciblé, comme ta case"
    assert old["gains"] == 0 and old["proof"] is None and focus.origin_text(old) == "relevé par toi"
    assert focus.day_label(today["day"], today=True) == "23/09 (aujourd'hui)"
    # l'enjeu de la proposition : tes points de ce jour, à l'autre taux
    assert (today["stake"]["points"], today["stake"]["points_after"]) == (2 * NORMAL, 2 * FOCUSED)
    assert focus.stake_text(today).startswith(
        "tes points de ce jour passent de ≈ 12 172 à 10 000 ; ta part de la déstabilisation du cycle"
    )
    assert focus.stake_text(today).endswith("retire le bonus de la cible Powerplay des ventes de ce jour")
    assert focus.pending(RULES, ALD, [cycle], merits, noted, since=since, now=now) == [("2026-09-23", focus.STRONG)]
    # refusée : la proposition ne revient pas, la case garde ta valeur, et la ligne dit qu'elle contredit les compteurs
    refused = {**noted, "2026-09-23": {"focused": False, "origin": repo.FOCUS_REFUSED, "observed_at": iso_utc(now)}}
    kept = focus.days(RULES, ALD, [cycle], merits, refused, since=since, now=now)[0]
    assert kept["proposal"] is None and kept["focused"] is False and kept["against"] and kept["stake"]
    assert focus.origin_text(kept) == "ta case contredit les compteurs (preuve forte : ciblé), gardée"
    assert focus.pending(RULES, ALD, [cycle], merits, refused, since=since, now=now) == []
    # relevé « ciblé » un jour que les compteurs disent normal : le retrait est proposé, et ne se dit pas « cible
    # proposée »
    wrong = {"2026-09-22": {"focused": True, "origin": repo.FOCUS_NOTED, "observed_at": iso_utc(_at(22, 11))}}
    listed = {e["day"]: e for e in focus.days(RULES, ALD, [cycle], merits, wrong, since=since, now=now)}
    assert listed["2026-09-22"]["proposal"] == focus.NORMAL
    view = focus.view(RULES, ALD, [cycle], merits, wrong, since=since, now=now)
    assert view["proposed"] == ["2026-09-23"] and view["withdraw"] == ["2026-09-22"]
    assert view["today"] == "2026-09-23" and view["probable"] == [] and view["against"] == []
    # la cible Powerplay de ta puissance, nommée, avec son viseur : jamais « cible du jour », qui se confondait avec
    # tes cibles ★ d'escadron et ☆ perso
    assert view["power"] == ALD
    assert focus.summary_text([("Cible", view["proposed"])], power=ALD) == (
        "⌖ cible Powerplay d'Arissa Lavigny-Duval proposée d'après les compteurs : Cible le 23/09, à confirmer"
    )
    assert focus.summary_text([("", view["withdraw"])], withdraw=True, power="Li Yong-Rui") == (
        "⌖ cible Powerplay de Li Yong-Rui à retirer d'après les compteurs : le 22/09, à confirmer"
    )
    assert focus.summary_text([("Cible", ["2026-09-23", "2026-09-21"], ["2026-09-21"])], sheet=True) == (
        "⌖ cible Powerplay de ta puissance proposée d'après les compteurs : Cible le 23/09, 21/09 (preuve probable), à"
        " confirmer dans la fiche du système (clic sur sa ligne)"
    )
    assert focus.proposal_text(focus.FOCUSED, ALD) == "proposé : ciblé par Arissa Lavigny-Duval ce jour-là"
    assert focus.proposal_text(focus.NORMAL, None) == "proposé : non ciblé par ta puissance ce jour-là"
    assert focus.intro_text(view) == (
        "Le système que ta puissance désigne chaque jour (trois par jour) : tes mérites de déstabilisation y gagnent +25 %. Rien à"
        " voir avec tes cibles ★ d'escadron et ☆ perso."
    )
    assert "heure du changement de la cible à confirmer" in focus.change_text(view)
    assert "de 00:00 UTC à la même heure le lendemain" in focus.change_text(view)


def test_days_are_whole_days_and_today_is_listed_where_you_undermine() -> None:
    """L'encadré ne liste que des jours entiers : un jour entamé avant le début de la fenêtre n'y est pas (il n'aurait
    que ses derniers gains, quand sa preuve lit tous ceux du cycle) ; la part d'une période, elle, garde son premier
    jour. Là où tes mérites déstabilisent, aujourd'hui est toujours listé, même sans gain : sa case est « ciblé
    aujourd'hui »."""
    cycle = _cycle([(_at(22, 6), 0), (_at(22, 8), NORMAL), (_at(22, 10), 2 * NORMAL)])
    merits = _gains(_at(22, 7), _at(22, 9))
    cut = focus.view(RULES, ALD, [cycle], merits, {}, since=_at(22, 8), now=_at(24, 12))
    assert cut["days"] == []  # le 22/09 a commencé avant 08:00 : pas de jour à moitié compté
    whole = focus.view(RULES, ALD, [cycle], merits, {}, since=_at(22, 0), now=_at(24, 12), today_row=True)
    assert [(e["day"], e["gains"], e["merits"], e["today"]) for e in whole["days"]] == [
        ("2026-09-24", 0, 0, True),
        ("2026-09-22", 2, 2 * GAIN, False),
    ]
    # la part d'une période commencée à 08:00 : le jour est listé pour ses gains d'après, avec tous ses mérites
    period = focus.days(RULES, ALD, [cycle], merits, {}, since=_at(22, 8), now=_at(24, 12))
    assert [(e["day"], e["gains"], e["merits"]) for e in period] == [("2026-09-22", 2, 2 * GAIN)]
    assert focus.days_label(["2026-09-23", "2026-09-21"], ["2026-09-21"]) == "23/09, 21/09 (preuve probable)"


def test_a_probable_proof_is_said_probable_in_your_share() -> None:
    """Hors de l'encadré aussi, une preuve faible se dit faible : la part dit « peut-être », « que les compteurs
    suggèrent (preuve probable) », et ne l'affirme que pour une preuve forte."""
    share = {"kind": "undermining", "focus_proposed": ["2026-09-21", "2026-09-23"], "focus_probable": []}
    assert tracking.over_text(share) == (
        "au-delà de 100 % : ⌖ cible Powerplay de ta puissance non relevée le 21/09, 23/09, que les compteurs montrent"
        " (son bonus majore tes mérites, pas les points)"
    )
    share["power"] = ALD  # la part porte ta puissance : sa cible est nommée
    assert tracking.over_text({**share, "focus_probable": ["2026-09-21", "2026-09-23"]}) == (
        "au-delà de 100 % : ⌖ cible Powerplay d'Arissa Lavigny-Duval peut-être non relevée le 21/09, 23/09, que les"
        " compteurs suggèrent (preuve probable ; son bonus majore tes mérites, pas les points)"
    )
    assert tracking.over_text({**share, "focus_probable": ["2026-09-21"]}) == (
        "au-delà de 100 % : ⌖ cible Powerplay d'Arissa Lavigny-Duval non relevée le 23/09, que les compteurs montrent,"
        " et peut-être le 21/09 (preuve probable ; son bonus majore tes mérites, pas les points)"
    )
    # un seul intervalle exact au taux ciblé : la proposition existe, et sa force la suit jusqu'à la part
    cycle = _cycle([(_at(23, 6), 0), (_at(23, 8), FOCUSED), (_at(23, 10), FOCUSED)])
    found = focus.pending(RULES, ALD, [cycle], _gains(_at(23, 7)), {}, since=_at(23, 0), now=_at(23, 12))
    assert found == [("2026-09-23", focus.PROBABLE)]


# --- migration du schéma ---------------------------------------------------------------------------------------------


def test_the_migration_turns_each_cycle_reading_into_the_reading_of_its_day(settings: Settings) -> None:
    """Schéma 35 : un relevé par cycle d'avant devient le relevé du jour de son `observed_at`, noté par toi ; deux
    relevés d'un même jour, le plus récent ; rien n'est inventé pour les autres jours du cycle."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    for target in range(1, 35):
        step = schema.MIGRATIONS[target]
        if callable(step):
            step(conn)
        else:
            conn.executescript(step)
        conn.execute(f"PRAGMA user_version = {target}")
    rows = [
        (7000000103, 2958, "Col 999 Sector QQ-Q a0-01", 0, "2026-09-16T19:30:00Z"),
        (7000000103, 2959, "Col 999 Sector QQ-Q a0-01", 1, "2026-09-23T08:40:00Z"),
        (42, 2958, "Autre", 1, "2026-09-16T08:00:00Z"),
        (42, 2959, "Autre", 0, "2026-09-16T21:00:00Z"),  # le même jour du jeu : le plus récent l'emporte
    ]
    conn.executemany(
        "INSERT INTO system_focus (system_address, cycle_id, star_system, focused, observed_at) VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    # lue avant la migration, en lecture seule : chaque relevé vaut déjà pour le jour de son relevé
    assert repo.all_system_focus(conn) == {
        (7000000103, "2026-09-16"): False,
        (7000000103, "2026-09-23"): True,
        (42, "2026-09-16"): False,
    }
    assert repo.system_focus(conn, 42, "2026-09-16")["observed_at"] == "2026-09-16T21:00:00Z"
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    stored = {
        (r["system_address"], r["focus_day"]): (r["focused"], r["origin"], r["observed_at"])
        for r in conn.execute("SELECT * FROM system_focus")
    }
    assert stored == {
        (7000000103, "2026-09-16"): (0, "noted", "2026-09-16T19:30:00Z"),
        (7000000103, "2026-09-23"): (1, "noted", "2026-09-23T08:40:00Z"),
        (42, "2026-09-16"): (0, "noted", "2026-09-16T21:00:00Z"),
    }
    assert repo.system_focus_days(conn, 7000000103)["2026-09-23"]["focused"] is True
    schema.initialize(conn)  # idempotente
    assert len(conn.execute("SELECT * FROM system_focus").fetchall()) == 3
    conn.close()


# --- rejoué de bout en bout : journaux, relevés, part, calibrage, moteur ---------------------------------------------

SYS = 301
NOW = datetime(2026, 9, 23, 20, 0, tzinfo=UTC)


def _ev(at: datetime, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": iso_utc(at), "event": event, **fields}


def _journal() -> list[dict[str, Any]]:
    """Deux jours de déstabilisation seul à « Cible » (Zemina Torval, Consolidé) : le 22/09 non ciblé, le 23/09 ciblé."""
    events = [
        _ev(_at(22, 5), "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(_at(22, 5), "LoadGame", Commander="Secret", FID="F1", Ship="Python", Credits=1, Loan=0),
        _ev(
            _at(22, 5, 30),
            "FSDJump",
            StarSystem="Cible",
            SystemAddress=SYS,
            StarPos=[10.0, 0.0, 0.0],
            ControllingPower=ZT,
            PowerplayState="Fortified",
        ),
    ]
    total = 1_000
    for moment in (_at(22, 7), _at(22, 9), _at(23, 7), _at(23, 9)):
        total += GAIN
        events.append(_ev(moment, "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=GAIN, TotalMerits=total))
    events.append(_ev(_at(23, 12), "Shutdown"))
    return events


def _replay(settings: Settings) -> sqlite3.Connection:
    """Les journaux relus, puis les relevés du compteur : exacts au taux normal le 22/09, au taux ciblé le 23/09 ; sous
    25 % de sa bande, le système n'a aucune érosion au tick (le compteur est ta déstabilisation)."""
    write_journal(settings.journal_dir, "Journal.2026-09-22T050000.01.log", _journal())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM pp_observations")
    readings = [
        (_at(22, 6), 0),
        (_at(22, 8), NORMAL),
        (_at(22, 10), 2 * NORMAL),
        (_at(23, 6), 2 * NORMAL),
        (_at(23, 8), 2 * NORMAL + FOCUSED),
        (_at(23, 10), 2 * NORMAL + 2 * FOCUSED),
    ]
    for at, counter in readings:
        conn.execute(
            "INSERT INTO pp_observations (system_address, observed_at, source, event, controlling_power,"
            " powerplay_state, control_progress, reinforcement, undermining, conflict_progress, cycle_id, change_kind)"
            " VALUES (?, ?, 'eddn', 'FSDJump', ?, 'Fortified', 0.2, 0, ?, NULL, ?, 'sample')",
            (SYS, iso_utc(at), ZT, counter, cycle_id(at)),
        )
    repo.upsert_system(conn, SYS, "Cible", 10.0, 0.0, 0.0, "2026-09-20T00:00:00Z", 1_000_000)
    conn.execute(
        "UPDATE systems SET controlling_power = ?, powerplay_state = 'Fortified', control_progress = 0.2,"
        " reinforcement = 0, undermining = ?, pp_observed_at = ?, cycle_id = ?, powers = ? WHERE system_address = ?",
        (ZT, readings[-1][1], iso_utc(readings[-1][0]), CYCLE, json.dumps([ZT]), SYS),
    )
    conn.execute("COMMIT")
    return conn


def _prefs() -> strategy.Prefs:
    return strategy.Prefs(power=ALD, faction=None, reference=(0.0, 0.0, 0.0), reference_name="Maison")


def _share(conn: sqlite3.Connection) -> dict[str, Any]:
    data = contribution.load(conn, RULES, power=ALD, faction=None, squad=(), period="tick", now=NOW)
    return next(s for g in data["groups"] for s in g["systems"] if s["name"] == "Cible")["share"]["undermining"]


def test_a_confirmed_day_changes_your_points_and_your_share_only_that_day(settings: Settings) -> None:
    """Non relevée, la cible du 23/09 reste dans tes points (110 % de la déstabilisation du compteur) et la part la nomme ; la
    fiche la propose, preuve forte ; confirmée d'un clic (moteur), tes points du 23/09 seuls passent à ÷ 5,6 et la
    part tombe à 100 % ; refusée, rien ne change et la proposition ne revient plus."""
    conn = _replay(settings)
    before = _share(conn)
    assert before["cp"] == 4 * NORMAL and before["system_cp"] == 2 * NORMAL + 2 * FOCUSED
    assert before["status"] == tracking.STATUS_OVER and before["focus_proposed"] == ["2026-09-23"]
    assert before["focus_probable"] == []
    assert (
        "⌖ cible Powerplay d'Arissa Lavigny-Duval non relevée le 23/09, que les compteurs montrent"
        in tracking.share_text(before)
    )
    days = strategy.focus_days(conn, RULES, _prefs(), SYS, NOW)
    assert days is not None and days["proposed"] == ["2026-09-23"] and days["withdraw"] == []
    first = days["days"][0]
    assert first["proof"]["strength"] == focus.STRONG and first["proposal"] == focus.FOCUSED
    # l'enjeu, dit avec la proposition : tes points de ce jour et ta part du cycle, avant et après
    assert focus.stake_text(first) == (
        f"tes points de ce jour passent de ≈ 12 172 à 10 000 ; ta part de la déstabilisation du cycle {CYCLE}, de 110 % à 100 % ;"
        " le calibrage de la loi des mérites retire le bonus de la cible Powerplay des ventes de ce jour"
    )
    detail = strategy.detail(conn, RULES, _prefs(), SYS, NOW)
    assert detail is not None and detail["track"]["focus_days"]["proposed"] == ["2026-09-23"]
    # la fiche nomme le jour proposé dans ta part, comme le Bilan
    mine = detail["track"]["mine"]
    assert mine["status"] == tracking.STATUS_OVER and mine["focus_proposed"] == ["2026-09-23"]
    assert (
        "⌖ cible Powerplay d'Arissa Lavigny-Duval non relevée le 23/09, que les compteurs montrent"
        in tracking.share_text(mine)
    )
    conn.close()

    from emerit.app.engine import AppEngine

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        engine.set_system_focus(
            SYS, "Cible", True, day="2026-09-23", origin=repo.FOCUS_CONFIRMED, evidence=focus.evidence(first)
        )
        conn = db.connect_readonly(settings.db_path)
        row = repo.system_focus(conn, SYS, "2026-09-23")
        assert row is not None and row["focused"] == 1 and row["origin"] == repo.FOCUS_CONFIRMED
        # la preuve gardée : son résumé (verdict, force, décomptes) et sa phrase, redite dans la langue de l'écran
        stored = focus.stored_proof(row["evidence"])
        assert stored is not None and stored["strength"] == focus.STRONG and stored["exact_focused"] == 2
        assert str(stored["text"]).endswith("preuve forte") and "windows" not in stored
        after = _share(conn)
        assert after["cp"] == 2 * NORMAL + 2 * FOCUSED and after["status"] == tracking.STATUS_OK
        assert after["share"] == pytest.approx(1.0) and after["focus_proposed"] == []
        assert "÷ 5,6 dans la ⌖ cible Powerplay d'Arissa Lavigny-Duval que tu as relevée" in tracking.estimate_text(
            after
        )
        listed = strategy.focus_days(conn, RULES, _prefs(), SYS, NOW)
        assert listed is not None and listed["proposed"] == []
        assert listed["days"][0]["focused"] and listed["days"][0]["agrees"]
        assert focus.decided_text(listed["days"][0]).startswith(
            "preuve au moment de ta décision (23/09 20:00 UTC) : 2 intervalles de relevés sur 2 exacts au taux ciblé"
        )
        # le score d'aujourd'hui : le système est ciblé aujourd'hui (le 23/09), le bonus y entre
        assert contribution.Boosts.load(conn).of(
            RULES, power=ALD, kind="undermining", moment=iso_utc(NOW), address=SYS, faction=None
        ) == (0.0, pytest.approx(0.25))
        conn.close()
        # refusée : ta case reste « non ciblé », rien ne change, la proposition ne revient plus
        engine.set_system_focus(SYS, "Cible", False, day="2026-09-23", origin=repo.FOCUS_REFUSED)
        conn = db.connect_readonly(settings.db_path)
        refused = _share(conn)
        assert refused["cp"] == 4 * NORMAL and refused["focus_proposed"] == []
        assert (
            "relevé EDDN plus ancien que tes actions, ou ⌖ cible Powerplay d'Arissa Lavigny-Duval"
            in tracking.share_text(refused)
        )
        again = strategy.focus_days(conn, RULES, _prefs(), SYS, NOW)
        assert again is not None and again["proposed"] == [] and again["days"][0]["origin"] == repo.FOCUS_REFUSED
        assert again["against"] == ["2026-09-23"]  # ta case contredit les compteurs : la ligne le dit, gardée
        conn.close()
    finally:
        engine.stop()


def test_a_decision_rebuilds_the_expected_merits_of_the_sales_of_that_day(settings: Settings) -> None:
    """Confirmer, refuser ou cocher un jour refait les mérites attendus des ventes de ce jour sans attendre des
    journaux : l'empreinte de la dérivation porte les jours relevés. Avant, `ensure_derived` sautait la reconstruction,
    et la fiche gardait « +12 % vs loi » pour un jour que tu venais de confirmer. Les mérites attendus portent le
    rendement que tes ventes mesurent ici (`score.SaleLaw`) : deux ventes au même prix et au même paiement s'attendent
    l'une l'autre, et le jour confirmé ciblé attend 1,40 ÷ 1,15 de l'autre."""
    ring = {"BodyType": "PlanetaryRing", "Body": "Cible 1 A Ring", "BodyID": 5, "StarSystem": "Cible"}
    station = {
        "StationName": "Cible Port",
        "StationType": "Coriolis",
        "MarketID": 9_301,
        "StarSystem": "Cible",
        "SystemAddress": SYS,
    }
    events = _journal()[:3]
    total = 1_000
    for day in (22, 23):
        total += GAIN
        events += [
            _ev(_at(day, 6), "SupercruiseExit", **ring),
            _ev(_at(day, 6, 10), "MiningRefined", Type="$platinum_name;"),
            _ev(_at(day, 6, 40), "SupercruiseEntry", StarSystem="Cible"),
            _ev(_at(day, 6, 55), "Docked", **station),
            _ev(
                _at(day, 7),
                "MarketSell",
                MarketID=9_301,
                Type="platinum",
                Count=100,
                SellPrice=200_000,
                TotalSale=20_000_000,
                AvgPricePaid=0,
            ),
            _ev(_at(day, 7, 0), "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=GAIN, TotalMerits=total),
            _ev(_at(day, 7, 30), "Undocked", **station),
        ]
    write_journal(settings.journal_dir, "Journal.2026-09-22T050000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.ensure_derived(conn, settings, RULES)

        def expected(column: str = "expected_merits") -> dict[str, float | None]:
            rows = conn.execute(f"SELECT sold_at, {column} FROM sales WHERE mined = 1 ORDER BY sold_at")
            return {str(row[0])[:10]: None if row[1] is None else float(row[1]) for row in rows}

        before = expected()
        assert set(before) == {"2026-09-22", "2026-09-23"} and before["2026-09-22"] == pytest.approx(
            before["2026-09-23"]
        )
        assert before["2026-09-22"] == pytest.approx(GAIN, abs=1)  # le rendement mesuré ici : ce que le jeu a payé
        # aucun jour relevé : chaque vente dit aussi ce que la cible du jour aurait payé
        unread = expected("expected_focused")
        assert unread["2026-09-23"] == pytest.approx(before["2026-09-23"] * 1.40 / 1.15, rel=1e-3)
        assert trials.ensure_derived(conn, settings, RULES) is False  # rien de neuf : rien à refaire
        mark = trials.fingerprint(conn, settings, RULES)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_focus(conn, SYS, "Cible", "2026-09-23", True, iso_utc(NOW), origin=repo.FOCUS_CONFIRMED)
        conn.execute("COMMIT")
        assert trials.fingerprint(conn, settings, RULES) != mark
        assert trials.ensure_derived(conn, settings, RULES) is True  # le jour confirmé refait les ventes dérivées
        after = expected()
        history = score.fit_law(conn, RULES, power=ALD)
        assert history.system_samples[SYS] == 2
        for profile in (ZT, ""):
            recomputed = score.fit_law(conn, RULES, power=profile)
            assert recomputed.system_ratios[SYS] == history.system_ratios[SYS]
        # le jour confirmé attend le bonus ciblé en plus : 1,40 ÷ 1,15 de la vente de la veille, au même prix (le
        # rendement du système se mesure sur les deux ventes, bonus ciblé retiré de celle du jour confirmé)
        assert after["2026-09-23"] == pytest.approx(after["2026-09-22"] * 1.40 / 1.15, rel=1e-3)
        assert after["2026-09-23"] > before["2026-09-23"] > after["2026-09-22"]
        assert expected("expected_focused")["2026-09-23"] is None  # relevé : plus d'autre hypothèse pour ce jour
        # un jour relevé « non ciblé » ne change aucun mérite attendu, mais retire l'indice « cible non relevée ? »
        assert expected("expected_focused")["2026-09-22"] is not None
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_focus(conn, SYS, "Cible", "2026-09-22", False, iso_utc(NOW))
        conn.execute("COMMIT")
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert expected() == after and expected("expected_focused")["2026-09-22"] is None
        # refusé ensuite : les ventes du jour reviennent au taux normal
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_focus(conn, SYS, "Cible", "2026-09-23", False, iso_utc(NOW), origin=repo.FOCUS_REFUSED)
        conn.execute("COMMIT")
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert expected()["2026-09-23"] == pytest.approx(before["2026-09-23"])
    finally:
        conn.close()


def test_the_law_of_merits_leaves_out_the_bonus_of_a_confirmed_day_only(settings: Settings) -> None:
    """Le calibrage retire le bonus ciblé des ventes du jour confirmé, pas de celles des autres jours du même cycle
    (le relevé par cycle d'avant le retirait de toutes, et la loi apprise tombait à 0,278 au lieu de 0,3384). Sans vente
    sous un relevé Standard/Standard, c'est le rendement du système qui le montre, rapporté à la loi du fichier de
    règles (0,6768 au niveau sans pénalité) : 0,3384 en vaut la moitié."""
    conn = _replay(settings)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at,"
        " arrival_event, cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (90, ?, 'Cible', ?, ?, 'FSDJump', ?, '[]', 0, '[]', '[]', 90, 90)",
        (SYS, iso_utc(_at(22, 5)), iso_utc(_at(23, 12)), CYCLE),
    )
    law = 0.3384 * 1.5  # une puissance vulnérable à la vente de minerai (Zemina Torval : ×1,5)
    for sale_id, (day, bonus) in enumerate(((22, 1.15), (22, 1.15), (22, 1.15), (23, 1.40), (23, 1.40)), start=90):
        total = 10_000_000
        conn.execute(
            "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, station_type, station_name, commodity, tons,"
            " sell_price, total_sale, mined, merits, system_address, star_system, controlling_power,"
            " powerplay_state, pp_activity, rule_expects) VALUES (?, ?, 90, ?, 'Coriolis', 'Cible Port',"
            " 'platinum', 100, ?, ?, 1, ?, ?, 'Cible', ?, 'Fortified', 'undermining', 1)",
            (sale_id, sale_id, iso_utc(_at(day, 15)), total // 100, total, int(law * total / 1000 * bonus), SYS, ZT),
        )
    conn.execute("COMMIT")
    assert contribution.Boosts.load(conn).focus == {}  # rien de relevé : aucune vente n'est dite ciblée
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_focus(conn, SYS, "Cible", "2026-09-23", True, iso_utc(NOW), origin=repo.FOCUS_CONFIRMED)
    conn.execute("COMMIT")
    # le 23/09 confirmé : ses deux ventes y entrent bonus ciblé retiré, les trois du 22/09 gardent le bonus général
    seen = score.calibrate(conn, RULES, power=ALD)
    assert seen.merits_coefficient is None and seen.system_samples[SYS] == 5
    assert seen.system_ratios[SYS] == pytest.approx(0.5, abs=0.002)
    # le relevé par cycle d'avant valait pour les deux jours : les ventes du 22/09 y perdaient le bonus ciblé à tort
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_focus(conn, SYS, "Cible", "2026-09-22", True, iso_utc(NOW))
    conn.execute("COMMIT")
    cycle_wide = score.calibrate(conn, RULES, power=ALD)
    assert cycle_wide.system_ratios[SYS] == pytest.approx(0.5 * 1.15 / 1.40, abs=0.002)
    conn.close()


@pytest.mark.parametrize("profile", ["Jerome Archer", ""])
def test_historical_proposals_and_confirmations_keep_the_earning_power(profile: str) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app import focus_qt

    app = QApplication.instance() or QApplication([])
    day = "2026-09-23"
    cycle = _cycle([(_at(23, 6), 0), (_at(23, 8), FOCUSED), (_at(23, 10), 2 * FOCUSED)])
    merits = [replace(gain, power=ALD) for gain in _gains(_at(23, 7), _at(23, 9))]
    data = focus.view(RULES, profile, [cycle], merits, {}, since=_at(22, 0), now=_at(23, 12))
    assert data["proposed"] == [day] and data["days"][0]["power"] == ALD
    assert ALD in focus_qt.proposed_chip(data) and ALD in focus_qt.proposed_tip(data)
    box = focus_qt.FocusDaysBox(lambda made: None)
    box.show_days(data)
    assert "proposé : ciblé par Arissa Lavigny-Duval" in box.plain_text()
    made = focus_qt.decision(data["days"][0], True)
    assert made.power == ALD and ALD in focus_qt.status_text(made, profile)
    mixed = focus.view(
        RULES,
        profile,
        [cycle],
        [merits[0], replace(merits[1], power="Jerome Archer")],
        {},
        since=_at(22, 0),
        now=_at(23, 12),
    )
    assert not mixed["proposed"] and mixed["days"][0]["ambiguous"]
    box.show_days(mixed)
    assert not box.row_of(day).check.isEnabled()
    box.close()
    app.processEvents()


def test_the_focus_days_box_proposes_and_keeps_your_decision(settings: Settings, monkeypatch: Any) -> None:
    """L'encadré « Cible du jour, jour par jour » : le jour proposé porte sa preuve, son enjeu et ses deux boutons ;
    « Confirmer » rend la décision (jour, ciblé, confirmé, preuve) ; cocher un jour contre la preuve des compteurs, sans
    proposition en attente, s'applique et se dit tel quel (pas « proposition refusée »), et la ligne garde ensuite le
    bouton qui revient à la preuve."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from emerit.app import focus_qt

    app = QApplication.instance() or QApplication([])
    cycle = _cycle(
        [(_at(22, 6), 0), (_at(22, 8), NORMAL), (_at(22, 10), 2 * NORMAL), (_at(23, 6), 2 * NORMAL)]
        + [(_at(23, 8), 2 * NORMAL + FOCUSED), (_at(23, 10), 2 * NORMAL + 2 * FOCUSED)]
    )
    merits = _gains(_at(22, 7), _at(22, 9), _at(23, 7), _at(23, 9))
    data = focus.view(RULES, ALD, [cycle], merits, {}, since=_at(19, 0), now=_at(23, 12))
    decisions: list[focus_qt.Decision] = []
    box = focus_qt.FocusDaysBox(lambda made: decisions.append(made))
    box.set_today_tip(focus_qt.today_tip(RULES, NOW, ALD))
    shown = {**data, "address": SYS, "name": "Cible"}
    box.show_days(shown)
    text = box.plain_text()
    # le titre nomme la cible de ta puissance, son viseur devant (un pictogramme dessiné), et la phrase d'en dessous
    # dit ce qu'elle est et ce qu'elle n'est pas
    lines = text.splitlines()
    assert lines[0] == "⌖ Cible Powerplay d'Arissa Lavigny-Duval, jour par jour"
    assert lines[1] == (
        "Le système que ta puissance désigne chaque jour (trois par jour) : tes mérites de déstabilisation y gagnent +25 %. Rien à"
        " voir avec tes cibles ★ d'escadron et ☆ perso."
    )
    assert box.mark.pixmap().width() == focus_qt.MARK_SIZE and box.title.text().startswith("Cible Powerplay d'Arissa")
    assert "jamais une de tes cibles ★ d'escadron ou ☆ perso" in box.title.toolTip()
    assert "★" not in lines[0] and "☆" not in lines[0]
    assert "⌖ cible Powerplay d'Arissa Lavigny-Duval proposée d'après les compteurs : le 23/09, à confirmer" in text
    # aujourd'hui : la date seule, et la case qui dit le jour ; les cases restent alignées d'un jour à l'autre
    assert "23/09 [ ] ⌖ ciblé par Arissa Lavigny-Duval aujourd'hui · 56 000 mérites de déstabilisation, 2 gains" in text
    assert "22/09 [ ] ciblé par Arissa Lavigny-Duval ce jour-là · 56 000 mérites de déstabilisation, 2 gains" in text
    assert "proposé : ciblé par Arissa Lavigny-Duval ce jour-là [Confirmer | Refuser]" in text
    assert "ce système était la cible Powerplay d'Arissa Lavigny-Duval ce jour du jeu" in box.rows[1].check.toolTip()
    assert "Si tu confirmes : tes points de ce jour passent de ≈ 12 172 à 10 000" in text
    assert "aujourd'hui (son viseur sur la carte), 23/09" in box.rows[0].check.toolTip()
    assert "au clic" in box.rows[0].check.toolTip()
    assert "preuve forte · les compteurs disent non ciblé, comme ta case" in text
    confirm = box.rows[0].buttons[0]
    assert "tes points de ce jour passent de ≈ 12 172 à 10 000" in confirm.toolTip()
    confirm.click()
    made = decisions[-1]
    assert (made.day, made.focused, made.origin, made.against) == ("2026-09-23", True, repo.FOCUS_CONFIRMED, False)
    assert focus.stored_proof(made.evidence)["text"].endswith("preuve forte") and not confirm.isEnabled()
    assert focus_qt.status_text(made, ALD) == (
        "23/09 : ⌖ cible Powerplay d'Arissa Lavigny-Duval confirmée ; ta part et le calibrage se recalculent ; le bonus"
        " de la cible Powerplay entre dans le score d'aujourd'hui"
    )
    refuse = focus_qt.decision(box.rows[0].entry, False, repo.FOCUS_REFUSED)
    assert focus_qt.status_text(refuse, ALD) == (
        "23/09 : proposition refusée, tu gardes « non ciblé par Arissa Lavigny-Duval »"
    )
    assert not refuse.against
    # coché pour le 22/09, que les compteurs disent normal, sans proposition affichée : la case s'applique contre leur
    # preuve, et le message dit contre quoi, pas « proposition refusée »
    box.rows[1].check.setChecked(True)
    made = decisions[-1]
    assert (made.day, made.focused, made.origin, made.against) == ("2026-09-22", True, repo.FOCUS_REFUSED, True)
    assert focus_qt.status_text(made, ALD) == (
        "22/09 : ciblé par Arissa Lavigny-Duval, contre les compteurs (preuve forte : non ciblé) ; tes points de ce"
        " jour, ta part et le calibrage changent"
    )
    # la même vue : rien n'est refait (la case que tu viens de cocher reste sous ta souris)
    rows = list(box.rows)
    box.show_days(shown)
    assert box.rows == rows
    # une fois écrite, la ligne dit que ta case contredit les compteurs et porte le bouton qui revient à leur preuve
    noted = {
        "2026-09-22": {
            "focused": True,
            "origin": repo.FOCUS_REFUSED,
            "observed_at": iso_utc(_at(23, 12)),
            "evidence": made.evidence,
        }
    }
    kept = focus.view(RULES, ALD, [cycle], merits, noted, since=_at(19, 0), now=_at(23, 12))
    box.show_days({**kept, "address": SYS, "name": "Cible"})
    row = box.row_of("2026-09-22")
    assert row is not None and row.check.isChecked() and [b.text() for b in row.buttons] == ["Revenir à la preuve"]
    lines = "\n".join(row.plain_lines())
    assert "ta case contredit les compteurs (preuve forte : non ciblé), gardée" in lines
    assert "Si tu reviens à la preuve : tes points de ce jour passent de ≈ 10 000 à 12 172" in lines
    assert "ne retire plus le bonus de la cible Powerplay des ventes de ce jour" in lines
    assert "preuve au moment de ta décision (23/09 12:00 UTC)" in row.toolTip()
    assert row.decided.isHidden()  # la preuve gardée dit la même chose que celle d'aujourd'hui : pas redite
    row.buttons[0].click()
    made = decisions[-1]
    assert (made.day, made.focused, made.origin, made.against) == ("2026-09-22", False, repo.FOCUS_CONFIRMED, False)
    # les relevés d'alors ne sont plus là (l'historique s'échantillonne) : la ligne redit la preuve gardée
    bare = focus.view(RULES, ALD, [_cycle([(_at(22, 6), 0)])], merits, noted, since=_at(19, 0), now=_at(23, 12))
    box.show_days({**bare, "address": SYS, "name": "Cible"})
    old = box.row_of("2026-09-22")
    assert old is not None and not old.buttons and not old.decided.isHidden()
    assert old.plain_lines()[1:] == [
        "  aucun relevé du compteur n'encadre tes gains de ce jour · ta case, gardée contre les compteurs d'alors",
        "  preuve au moment de ta décision (23/09 12:00 UTC) : 2 intervalles de relevés sur 2 exacts au taux normal"
        " (÷ 4,6), aucun au taux ciblé (÷ 5,6) : preuve forte",
    ]
    # un relevé arrive après tes gains : la preuve passe de probable à forte sans que tes mérites changent, et la
    # ligne se refait (« Confirmer » garderait sinon la preuve périmée)
    one = _cycle([(_at(23, 6), 2 * NORMAL), (_at(23, 8), 2 * NORMAL + FOCUSED)])
    early = focus.view(RULES, ALD, [one], merits[2:], {}, since=_at(23, 0), now=_at(23, 12))
    box.show_days({**early, "address": SYS, "name": "Cible"})
    assert "preuve probable" in box.plain_text() and "23/09 (preuve probable)" in box.plain_text()
    late = _cycle([(_at(23, 6), 0), (_at(23, 8), FOCUSED), (_at(23, 10), 2 * FOCUSED)])
    strong = focus.view(RULES, ALD, [late], merits[2:], {}, since=_at(23, 0), now=_at(23, 12))
    box.show_days({**strong, "address": SYS, "name": "Cible"})
    assert "preuve forte" in box.plain_text() and "preuve probable" not in box.plain_text()
    box.rows[0].buttons[0].click()
    assert focus.stored_proof(decisions[-1].evidence)["strength"] == focus.STRONG
    # une écriture qui échoue : la case et les boutons reviennent à ce que dit la base
    failing = focus_qt.FocusDaysBox(lambda made: False)
    failing.show_days(shown)
    failing.rows[1].check.setChecked(True)
    assert not failing.rows[1].check.isChecked() and all(b.isEnabled() for b in failing.rows[0].buttons)
    # une écriture qui échoue plus tard, en arrière-plan : `restore` fait de même (événement « write_error »)
    waiting = focus_qt.FocusDaysBox(lambda made: True)
    waiting.show_days(shown)
    waiting.rows[0].buttons[0].click()
    assert not waiting.rows[0].buttons[0].isEnabled()
    waiting.restore()
    assert all(b.isEnabled() for b in waiting.rows[0].buttons)
    # sans jour de sape ni relevé, l'encadré se cache
    box.show_days({**data, "days": [], "proposed": []})
    assert not box.isVisibleTo(box.parentWidget() or box) or box.isHidden()
    tip = focus_qt.today_tip(RULES, NOW, ALD)
    assert "23/09 (jour du jeu" in tip and "heure du changement à confirmer" in tip and "+25 %" in tip
    assert "de 00:00 UTC à la même heure le lendemain" in tip
    assert "comme cible Powerplay d'Arissa Lavigny-Duval aujourd'hui (son viseur sur la carte)" in tip
    assert "Rien à voir avec tes cibles ★ d'escadron et ☆ perso" in tip
    # la pastille de la ligne « Relevés » repliée : le nom entier (son viseur la précède, dessiné)
    assert focus_qt.proposed_chip(data) == "cible Powerplay d'Arissa Lavigny-Duval proposée : 23/09"
    assert "montrent la cible Powerplay d'Arissa Lavigny-Duval un jour où tu ne l'as pas" in focus_qt.proposed_tip(data)
    # l'inverse ne se dit pas « cible proposée » : un relevé « ciblé » que les compteurs démentent est à retirer
    wrong = {"2026-09-22": {"focused": True, "origin": repo.FOCUS_NOTED, "observed_at": iso_utc(_at(22, 11))}}
    both = focus.view(RULES, ALD, [cycle], merits, wrong, since=_at(19, 0), now=_at(23, 12))
    assert focus_qt.proposed_chip(both) == (
        "cible Powerplay d'Arissa Lavigny-Duval proposée : 23/09 · cible Powerplay d'Arissa Lavigny-Duval à retirer :"
        " 22/09"
    )
    assert "disent qu'il n'était pas la cible Powerplay d'Arissa Lavigny-Duval" in focus_qt.proposed_tip(both)
    box.show_days({**both, "address": SYS, "name": "Cible"})
    assert (
        "⌖ cible Powerplay d'Arissa Lavigny-Duval à retirer d'après les compteurs : le 22/09, à confirmer"
    ) in box.plain_text()
    assert "proposé : non ciblé par Arissa Lavigny-Duval ce jour-là [Confirmer | Refuser]" in box.plain_text()
    # confirmer le retrait : le jour redevient « non ciblé », confirmé d'après les compteurs, preuve jointe
    withdrawn = box.row_of("2026-09-22")
    assert withdrawn is not None and withdrawn.check.isChecked()
    withdrawn.buttons[0].click()
    made = decisions[-1]
    assert (made.day, made.focused, made.origin, made.against) == ("2026-09-22", False, repo.FOCUS_CONFIRMED, False)
    assert focus_qt.status_text(made, ALD) == (
        "22/09 : non ciblé par Arissa Lavigny-Duval, confirmé ; ta part et le calibrage se recalculent"
    )
    assert focus_qt.status_text(made) == (
        "22/09 : non ciblé par Arissa Lavigny-Duval, confirmé ; ta part et le calibrage se recalculent"
    )
    assert focus.stored_proof(made.evidence)["verdict"] == focus.NORMAL
    for widget in (box, failing, waiting):
        widget.deleteLater()
    app.processEvents()


def test_old_days_with_nothing_to_decide_fold_away(monkeypatch: Any) -> None:
    """Dans la fiche comme dans l'écran Ici, les trois jours les plus récents et ceux où il y a à décider (ou déjà
    décidé) restent ouverts ; les autres se replient derrière « N autres jours, sans proposition », qui se déplie."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from emerit.app import focus_qt

    app = QApplication.instance() or QApplication([])
    readings = [(_at(18, 6), 0)]
    merits: list[Merit] = []
    for offset, day in enumerate((18, 19, 20, 21, 22)):
        merits += _gains(_at(day, 7), _at(day, 9))
        readings += [(_at(day, 8), (2 * offset + 1) * NORMAL), (_at(day, 10), (2 * offset + 2) * NORMAL)]
    noted = {"2026-09-18": {"focused": False, "origin": repo.FOCUS_NOTED, "observed_at": iso_utc(_at(18, 12))}}
    data = focus.view(RULES, ALD, [_cycle(readings)], merits, noted, since=_at(17, 0), now=_at(22, 12))
    assert [e["day"][8:] for e in data["days"]] == ["22", "21", "20", "19", "18"] and data["proposed"] == []
    box = focus_qt.FocusDaysBox(lambda made: True)
    box.show_days({**data, "address": SYS, "name": "Cible"})
    # 22, 21, 20 : les trois plus récents ; le 18/09, relevé par toi, reste ouvert ; le 19/09 se replie
    assert [row.entry["day"][8:] for row in box.rows] == ["22", "21", "20", "18"]
    assert box.hidden_days == 1 and box.fold.text() == "▸ 1 autre jour, sans proposition"
    box.fold.click()
    assert [row.entry["day"][8:] for row in box.rows] == ["22", "21", "20", "19", "18"]
    assert box.fold.text() == "▾ 1 autre jour, sans proposition"
    box.fold.click()
    assert len(box.rows) == 4
    box.deleteLater()
    app.processEvents()


def test_the_window_confirms_a_proposed_day_from_the_sheet_and_shows_it_in_here(
    settings: Settings, monkeypatch: Any
) -> None:
    """Dans la fenêtre : la fiche Stratégie de « Cible » propose le 23/09 ; « Confirmer » l'écrit par le moteur (jour,
    origine, preuve), la fiche se recalcule et ne propose plus rien ; la ligne « Relevés » de l'écran Ici montre les
    mêmes jours, la puce de la proposition disparue. Une seule case pour aujourd'hui, celle de sa ligne (« ciblé
    aujourd'hui ») : elle s'applique au clic, sans « Enregistrer », qui ne porte plus que les pénalités."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    _replay(settings).close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    window = MainWindow(engine, settings)
    try:
        window.open_system(SYS, "Cible", facet="powerplay")  # la fiche consultée (lot B, tranche 4)
        page = window.consulted.powerplay_panel
        box = page.focus_box
        assert not box.isHidden() and "compteurs : le 23/09, à confirmer" in box.plain_text()
        proposed = box.row_of("2026-09-23")
        assert proposed is not None and proposed is box.today_row() and not proposed.check.isChecked()
        assert proposed.check.text() == "⌖ ciblé par Arissa Lavigny-Duval aujourd'hui"
        assert "aujourd'hui (son viseur sur la carte), 23/09" in proposed.check.toolTip()
        assert (
            "ta part de la déstabilisation du cycle" in proposed.stake.text()
            and "de 110 % à 100 %" in proposed.stake.text()
        )
        proposed.buttons[0].click()  # « Confirmer »
        app.processEvents()
        conn = db.connect_readonly(settings.db_path)
        row = repo.system_focus(conn, SYS, "2026-09-23")
        conn.close()
        assert row is not None and row["focused"] == 1 and row["origin"] == repo.FOCUS_CONFIRMED
        window.on_engine_event("focus", {"system_address": SYS, "day": "2026-09-23"})
        window.flush_pending()
        text = page.focus_box.plain_text()
        assert "proposée d'après les compteurs" not in text
        assert "23/09 [x] ⌖ ciblé par Arissa Lavigny-Duval aujourd'hui" in text
        # la même fiche : la ligne « Relevés », ses jours, sa case du jour
        window.consulted.refresh_guide()
        window.consulted.refresh_here(force=True)
        assert window.consulted.guide_address == SYS
        assert not hasattr(window, "focus_box")  # plus de seconde case pour le même fait à côté d'« Enregistrer »
        today = window.consulted.here_focus_box.today_row()
        assert today is not None and today is window.consulted.here_focus_box.rows[0] and today.check.isChecked()
        assert today.check.text() == "⌖ ciblé par Arissa Lavigny-Duval aujourd'hui"
        assert "aujourd'hui (son viseur sur la carte), 23/09" in today.check.toolTip()
        assert not window.consulted.readings_focus.text() and window.consulted.readings_dot.isHidden()
        assert window.consulted.readings_focus_mark.isHidden()  # le viseur de la pastille suit la proposition

        def stored() -> Any:
            conn = db.connect_readonly(settings.db_path)
            try:
                return repo.system_focus(conn, SYS, "2026-09-23")
            finally:
                conn.close()

        # décochée contre la preuve des compteurs : écrite au clic, « non ciblé » gardé, preuve jointe, et le message
        # dit contre quoi
        today.check.setChecked(False)
        kept = stored()
        assert kept is not None and kept["focused"] == 0 and kept["origin"] == repo.FOCUS_REFUSED
        assert focus.stored_proof(kept["evidence"])["text"].endswith("preuve forte")
        assert (
            window.statusBar()
            .currentMessage()
            .startswith("23/09 : non ciblé par Arissa Lavigny-Duval, contre les compteurs (preuve forte")
        )
        window.on_engine_event("focus", {"system_address": SYS, "day": "2026-09-23"})
        window.flush_pending()
        today = window.consulted.here_focus_box.today_row()
        assert today is not None and not today.check.isChecked()
        assert "ta case contredit les compteurs (preuve forte : ciblé), gardée" in "\n".join(today.plain_lines())
        assert not window.consulted.readings_focus.text()  # gardée : ce n'est plus une proposition
        # « Enregistrer » ne porte que les pénalités, « Supprimer le relevé » aussi : ta décision reste
        window.consulted.save_penalties()
        window.consulted.forget_penalties()
        assert stored()["origin"] == repo.FOCUS_REFUSED and stored()["focused"] == 0
        assert "pénalités" in window.statusBar().currentMessage()
        # « Revenir à la preuve » : le jour redevient ciblé, confirmé d'après les compteurs
        today = window.consulted.here_focus_box.today_row()
        assert today is not None and [button.text() for button in today.buttons] == ["Revenir à la preuve"]
        today.buttons[0].click()
        assert stored()["origin"] == repo.FOCUS_CONFIRMED and stored()["focused"] == 1
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.stop_views()
        window.quitting = True
        window.close()
        engine.stop()
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_the_rules_page_says_the_day_rule_it_applies() -> None:
    """Une règle affichée est une règle appliquée : la ligne du bonus ciblé dit les jours cochés et l'heure du jour du
    jeu, à confirmer."""
    from emerit.activities import _focus_rule

    assert _focus_rule(RULES) == (
        "oui, les jours cochés ou confirmés (jour du jeu depuis 00:00 UTC, heure à confirmer) ; hors des points de"
        " déstabilisation ; les compteurs proposent les jours qu'ils montrent"
    )
    # une heure fractionnaire se dit comme elle s'applique
    half = replace(RULES, focus=replace(RULES.focus, change_hour_utc=7.5, change_hour_confirmed=True))
    assert "(jour du jeu depuis 07:30 UTC)" in _focus_rule(half)
    assert timedelta(hours=RULES.focus.change_hour_utc) == timedelta(0)


def test_the_proof_stays_on_the_sampled_history() -> None:
    """Tes propres arrivées lues dans tes journaux (`tracking.Point.own`, que l'historique échantillonné n'a pas
    gardées) servent ta part et l'estimation en direct ; la preuve de la cible Powerplay, elle, reste sur l'historique :
    ces relevés, souvent pris avant que le jeu ait inscrit tes points, hacheraient les intervalles qu'elle réunit."""
    readings = [(_at(23, 6), 0), (_at(23, 8), FOCUSED), (_at(23, 10), 2 * FOCUSED)]
    gains = _gains(_at(23, 7), _at(23, 9))
    plain = focus.deduce(RULES, ALD, [_cycle(readings)], gains)["2026-09-23"]
    assert (plain.verdict, plain.strength) == (focus.FOCUSED, focus.STRONG)
    dense = _cycle(readings)
    for at, counter in ((_at(23, 7, 5), 0), (_at(23, 9, 5), FOCUSED)):  # deux arrivées, compteur pas encore monté
        dense.points.append(Point(at, 0.0, counter, counter, 0.3, "read", "Fortified", ZT, own=True))
    dense.points.sort(key=lambda point: point.at)
    assert focus.deduce(RULES, ALD, [dense], gains)["2026-09-23"].as_dict() == plain.as_dict()
