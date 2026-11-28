# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La cible Powerplay de ta puissance (Focused Undermining), relevée par jour et déduite des compteurs (29 septembre
2026 ; nommée « cible Powerplay de {puissance} » et signée du viseur « ⌖ » le 30 septembre, `powerplay.focus_name` :
elle n'a rien à voir avec tes cibles ★ d'escadron et ☆ perso).

Ta puissance désigne trois systèmes par jour ; le bonus ciblé (+25 % ajoutés au +15 % de la déstabilisation) majore tes
mérites, pas les points de contrôle. Les journaux ne disent pas cette cible : tu la
relèves (la case « ⌖ ciblé par {puissance} aujourd'hui » et « ciblé par {puissance} ce jour-là » de l'encadré des jours,
écran Ici et fiche d'un système), un relevé par système et par jour du jeu (`FocusRules.day`, table `system_focus`).

Les compteurs la montrent souvent : chaque gain de déstabilisation apporte floor(mérites ÷ taux) points au compteur du
système (`GameRules.control_points`), et le taux ciblé est plus haut (6,16 mérites par point contre 5,06 avec l'avantage
d'escadron). Entre deux relevés du même cycle qui encadrent tes gains d'un même jour, le gain du compteur se compare aux
points prévus avec et sans la cible du jour (`deduce`) ; un relevé en retard sur tes actions (le compteur que le jeu
montre au saut retarde sur le serveur) étend l'intervalle au relevé suivant. Un seul des deux taux exact sur plusieurs
intervalles : preuve forte ; sur un seul, ou un compteur que le taux normal n'explique pas : preuve probable ; les deux
taux : preuve contradictoire. Emerit PROPOSE alors le ciblage du jour avec sa preuve (`days`) ; rien ne s'applique sans
ta confirmation, un refus se garde (`system_focus.origin`) et un jour sans preuve reste tel que tu l'as noté (non ciblé
sans relevé). Seuils : `[powerplay.focus]` de game_rules.toml. Rien n'est écrit en base ici.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from emerit.i18n import N_, Lang
from emerit.powerplay import canonical_power, cycle_id, focus_name, iso_utc, power_words
from emerit.rules import GameRules
from emerit.storage import repo
from emerit.tracking import (
    THIN_SPACE,
    Cycle,
    Merit,
    Point,
    Share,
    earning_power,
    gain_points,
    gain_rate,
    rate_text,
    share_pct,
    system_share,
)

FOCUSED, NORMAL = "focused", "normal"  # ce qu'une preuve dit du jour
STRONG, PROBABLE, CONTRADICTORY, ABSENT = "strong", "probable", "contradictory", "absent"
# ce qu'un intervalle de relevés dit : exact à l'un des taux, un compteur sous la prévision normale et près de la
# prévision ciblée, d'autres joueurs qui sapaient, un relevé en retard (les deux prévisions au-dessus du compteur), un
# intervalle que les deux prévisions ne départagent pas, un retard possible qu'aucun relevé suivant ne vérifie
EXACT_FOCUSED, EXACT_NORMAL, LEANS_FOCUSED = "exact_focused", "exact_normal", "leans_focused"
NOISY, SHORT, FLAT, UNVERIFIED = "noisy", "short", "flat", "unverified"
EVIDENCE = (EXACT_FOCUSED, EXACT_NORMAL, LEANS_FOCUSED)

# les textes : en français (source des chaînes), traduits par la fenêtre qui les affiche (`translate`) ; un seul ou
# plusieurs intervalles, deux phrases (l'accord suit le nombre) ; {2} et {3} : les taux appliqués (« ÷ 6,16 », ou
# « ÷ 5,6 puis ÷ 6,16 » quand tes gains du jour n'ont pas tous le même, `rates_text`)
EXACT_WORDS = {
    (FOCUSED, True): N_("1 intervalle de relevés sur {1} exact au taux ciblé ({2}), aucun au taux normal ({3})"),
    (FOCUSED, False): N_("{0} intervalles de relevés sur {1} exacts au taux ciblé ({2}), aucun au taux normal ({3})"),
    (NORMAL, True): N_("1 intervalle de relevés sur {1} exact au taux normal ({3}), aucun au taux ciblé ({2})"),
    (NORMAL, False): N_("{0} intervalles de relevés sur {1} exacts au taux normal ({3}), aucun au taux ciblé ({2})"),
}
STRENGTH_WORDS = {STRONG: N_("preuve forte"), PROBABLE: N_("preuve probable")}
RATE_WORDS = N_("÷ {0}")
THEN_WORDS = N_("{0} puis {1}")
# la ponctuation passe par la traduction (« {0} : {1} » devient « {0}: {1} » en anglais)
COLON_WORDS = N_("{0} : {1}")
SEMICOLON_WORDS = N_("{0} ; {1}")
LEANS_WORDS = N_(
    "le compteur a gagné moins que tes points au taux normal ({1}), presque autant qu'au taux ciblé ({0}) : preuve"
    " probable"
)
CONTRADICTORY_WORDS = N_(
    "les intervalles se contredisent (exacts au taux ciblé : {0} ; exacts au taux normal : {1}) : preuve"
    " contradictoire, la cible a pu changer dans la journée"
)
CONTRADICTORY_LEANS_WORDS = N_(
    "les intervalles se contredisent (exacts au taux ciblé : {0} ; sous le taux normal, près du taux ciblé : {2} ;"
    " exacts au taux normal : {1}) : preuve contradictoire, la cible a pu changer dans la journée"
)
ABSENT_ONE_WORDS = N_("1 intervalle de relevés, qui ne départage pas les deux taux")
ABSENT_WORDS = N_("{0} intervalles de relevés, aucun ne départage les deux taux")
NO_WINDOW_WORDS = N_("aucun relevé du compteur n'encadre tes gains de ce jour")
WINDOW_WORDS = N_("{0} → {1} UTC : compteur +{2} ; prévu {3} au taux ciblé ({4}), {5} au taux normal ({6}) ; {7}")
WINDOW_GAIN_WORDS = N_("1 gain")
WINDOW_GAINS_WORDS = N_("{0} gains")
WINDOW_SPANS_WORDS = N_("{0} intervalles réunis : un relevé en retard sur tes gains")
VERDICT_WORDS = {
    EXACT_FOCUSED: N_("exact au taux ciblé"),
    EXACT_NORMAL: N_("exact au taux normal"),
    LEANS_FOCUSED: N_("sous le taux normal, près du taux ciblé"),
    NOISY: N_("d'autres joueurs sapaient"),
    SHORT: N_("relevé en retard sur tes gains"),
    FLAT: N_("les deux taux prévoient presque autant : ne départage rien"),
    UNVERIFIED: N_("relevé en retard possible, aucun relevé suivant pour le vérifier"),
}
# la case d'un jour passé, dans l'encadré des jours ; {0} : ta puissance
CHECK_NAME_WORDS = N_("ciblé par {0} ce jour-là")
# {0} : ta puissance (« Arissa Lavigny-Duval », `powerplay.power_words`)
PROPOSAL_WORDS = {
    FOCUSED: N_("proposé : ciblé par {0} ce jour-là"),
    NORMAL: N_("proposé : non ciblé par {0} ce jour-là"),
}
ORIGIN_WORDS = {
    repo.FOCUS_NOTED: N_("relevé par toi"),
    repo.FOCUS_CONFIRMED: N_("confirmé d'après les compteurs"),
    # une case gardée contre les compteurs dont la preuve n'est plus là (relevés échantillonnés depuis)
    repo.FOCUS_REFUSED: N_("ta case, gardée contre les compteurs d'alors"),
}
# ce que disent les compteurs quand ils vont dans le sens de ta case : l'état, et la force (une preuve probable ne
# « confirme » pas)
AGREES_WORDS = {
    (FOCUSED, STRONG): N_("les compteurs disent ciblé, comme ta case"),
    (NORMAL, STRONG): N_("les compteurs disent non ciblé, comme ta case"),
    (FOCUSED, PROBABLE): N_("les compteurs penchent pour ciblé, comme ta case"),
    (NORMAL, PROBABLE): N_("les compteurs penchent pour non ciblé, comme ta case"),
}
# ta case va contre les compteurs (une proposition refusée, ou une case cochée contre leur preuve) : elle est gardée,
# et la ligne le dit tant que la preuve la contredit ; {0} : la force de la preuve
AGAINST_WORDS = {
    FOCUSED: N_("ta case contredit les compteurs ({0} : ciblé), gardée"),
    NORMAL: N_("ta case contredit les compteurs ({0} : non ciblé), gardée"),
}
DAY_WORDS = N_("{0}/{1}")
TODAY_WORDS = N_("{0} (aujourd'hui)")
DAY_PROBABLE_WORDS = N_("{0} (preuve probable)")
# {1} : le nom de la cible, avec son viseur (« ⌖ cible Powerplay d'Arissa Lavigny-Duval », `powerplay.focus_name`)
SUMMARY_WORDS = N_("{1} proposée d'après les compteurs : {0}, à confirmer")
# dans le Bilan, qui ne porte pas les cases : où confirmer
SUMMARY_SHEET_WORDS = N_(
    "{1} proposée d'après les compteurs : {0}, à confirmer dans la fiche du système (clic sur sa ligne)"
)
# l'inverse : un jour relevé ciblé que les compteurs disent normal
WITHDRAW_WORDS = N_("{1} à retirer d'après les compteurs : {0}, à confirmer")
SUMMARY_SYSTEM_WORDS = N_("{0} le {1}")
SUMMARY_DAYS_WORDS = N_("le {0}")
CHANGE_WORDS = N_(
    "Jour du jeu : de {0} UTC à la même heure le lendemain ; heure du changement de la cible à confirmer (minuit UTC"
    " par défaut)."
)
CHANGE_CONFIRMED_WORDS = N_("Jour du jeu : de {0} UTC à la même heure le lendemain.")
# {0} : le bonus, {1} : le nom de la cible (`powerplay.focus_name`)
HELP_WORDS = N_(
    "La {1} : le système que ta puissance désigne chaque jour dans le jeu (trois par jour, le viseur de la carte"
    " Powerplay), jamais une de tes cibles ★ d'escadron ou ☆ perso. Son bonus (+{0}) majore tes mérites de"
    " déstabilisation, pas les points de contrôle. Coche les jours où ce système l'était ; ta part, le calibrage de la"
    " loi des mérites et le score en tiennent compte. Les compteurs le montrent souvent : chaque gain apporte"
    " floor(mérites ÷ taux) points, et le taux ciblé est plus haut. Emerit compare le gain du compteur entre deux"
    " relevés à tes points prévus avec et sans elle, et propose ; rien ne s'applique sans ton clic."
)
# la phrase sous le titre de l'encadré : ce que c'est, et ce que ce n'est pas ; {0} : le bonus
INTRO_WORDS = N_(
    "Le système que ta puissance désigne chaque jour (trois par jour) : tes mérites de déstabilisation y gagnent +{0}."
    " Rien à voir avec tes cibles ★ d'escadron et ☆ perso."
)
# ce que changer la case d'un jour change (l'enjeu d'une proposition, ou d'une case gardée contre les compteurs)
STAKE_POINTS_WORDS = N_("tes points de ce jour passent de ≈ {0} à {1}")
STAKE_SHARE_WORDS = N_("ta part de la déstabilisation du cycle {0}, de {1} à {2}")
# selon que le jour deviendrait ciblé ou non
STAKE_CALIBRATION_WORDS = {
    True: N_("le calibrage de la loi des mérites retire le bonus de la cible Powerplay des ventes de ce jour"),
    False: N_("le calibrage de la loi des mérites ne retire plus le bonus de la cible Powerplay des ventes de ce jour"),
}
DECIDED_WORDS = N_("preuve au moment de ta décision ({0} UTC) : {1}")


def _same(text: str) -> str:
    return text


@dataclass(frozen=True, slots=True)
class Window:
    """Un intervalle entre deux relevés du compteur de déstabilisation d'un système, du même cycle, qui encadre tes
    gains d'un même jour : le gain du compteur, tes points prévus sans et avec la cible du jour, et ce qu'il en dit
    (`verdict`). `spans` : les intervalles de relevés réunis (un relevé en retard sur tes actions). `normal_rates`,
    `focused_rates` : les mérites par point appliqués à tes gains, chacun une fois, dans l'ordre (deux quand
    l'intervalle enjambe ton entrée dans l'escadron) : les points prévus se comptent gain par gain, à son taux."""

    start: datetime
    end: datetime
    day: str
    gains: int
    merits: int
    counter: float
    normal: int
    focused: int
    normal_rates: tuple[float, ...]
    focused_rates: tuple[float, ...]
    spans: int
    verdict: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": iso_utc(self.start),
            "end": iso_utc(self.end),
            "day": self.day,
            "gains": self.gains,
            "merits": self.merits,
            "counter": round(self.counter, 1),
            "normal": self.normal,
            "focused": self.focused,
            "normal_rates": list(self.normal_rates),
            "focused_rates": list(self.focused_rates),
            "spans": self.spans,
            "verdict": self.verdict,
        }


def _distinct(rates: Iterable[float]) -> tuple[float, ...]:
    """Des taux, chacun une fois, dans l'ordre de leur première apparition (au centième, comme ils se disent)."""
    out: list[float] = []
    for rate in rates:
        if round(rate, 2) not in [round(seen, 2) for seen in out]:
            out.append(rate)
    return tuple(out)


@dataclass(slots=True)
class Proof:
    """Ce que les compteurs disent d'un jour : ses intervalles, et le verdict qu'ils portent (`judge`)."""

    day: str
    windows: list[Window] = field(default_factory=list)
    verdict: str | None = None  # FOCUSED, NORMAL, ou None (rien ne départage, ou contradictoire)
    strength: str = ABSENT

    def count(self, verdict: str) -> int:
        return sum(1 for window in self.windows if window.verdict == verdict)

    @property
    def useful(self) -> list[Window]:
        """Les intervalles qui départagent les deux taux (tous sauf ceux que les deux prévisions confondent)."""
        return [window for window in self.windows if window.verdict != FLAT]

    def summary(self) -> dict[str, Any]:
        """Le verdict et ses décomptes, sans le détail des intervalles : ce que la phrase de preuve dit
        (`proof_text`), et ce qui se garde avec ta décision (`evidence`)."""
        useful = self.useful
        chosen = [window for window in useful if window.verdict in EVIDENCE] or useful or self.windows
        return {
            "day": self.day,
            "verdict": self.verdict,
            "strength": self.strength,
            "exact_focused": self.count(EXACT_FOCUSED),
            "exact_normal": self.count(EXACT_NORMAL),
            "leans_focused": self.count(LEANS_FOCUSED),
            "useful": len(useful),
            "count": len(self.windows),
            # les taux des intervalles qui portent la preuve, chacun une fois
            "focused_rates": list(_distinct(rate for window in chosen for rate in window.focused_rates)),
            "normal_rates": list(_distinct(rate for window in chosen for rate in window.normal_rates)),
        }

    def as_dict(self) -> dict[str, Any]:
        return {**self.summary(), "windows": [window.as_dict() for window in self.windows]}


def judge(proof: Proof, rules: GameRules) -> Proof:
    """Le verdict d'un jour : un seul taux exact sur au moins `strong_windows` intervalles, aucun pour l'autre, preuve
    forte ; sur un seul, ou un compteur sous la prévision normale et près de la prévision ciblée, probable ; les deux
    taux à la fois, contradictoire ; sinon, pas de preuve."""
    focused, normal, leans = proof.count(EXACT_FOCUSED), proof.count(EXACT_NORMAL), proof.count(LEANS_FOCUSED)
    strong = rules.focus.strong_windows
    if (focused or leans) and normal:
        proof.verdict, proof.strength = None, CONTRADICTORY
    elif focused >= strong:
        proof.verdict, proof.strength = FOCUSED, STRONG
    elif normal >= strong:
        proof.verdict, proof.strength = NORMAL, STRONG
    elif focused or leans:
        proof.verdict, proof.strength = FOCUSED, PROBABLE
    elif normal:
        proof.verdict, proof.strength = NORMAL, PROBABLE
    else:
        proof.verdict, proof.strength = None, ABSENT
    return proof


def _window(
    rules: GameRules, bonus: float, low: Point, high: Point, gains: Sequence[Merit], day: str, spans: int
) -> Window:
    """L'intervalle [low, high] et tes gains : le gain du compteur (relevé brut, l'érosion du tick est la même sur le
    cycle), tes points prévus gain par gain à l'entier inférieur, sans et avec la cible du jour, et ce qu'il en dit."""
    settings = rules.focus
    normal = sum(rules.control_points(gain.merits, squadron=gain.squadron) or 0 for gain in gains)
    focused = sum(rules.control_points(gain.merits, squadron=gain.squadron, focus=bonus) or 0 for gain in gains)
    counter = float(high.counter or 0.0) - float(low.counter or 0.0)
    normal_margin, focused_margin = settings.margin(normal), settings.margin(focused)
    if normal - focused <= 2 * normal_margin:
        verdict = FLAT
    elif abs(counter - focused) <= focused_margin:
        verdict = EXACT_FOCUSED
    elif abs(counter - normal) <= normal_margin:
        verdict = EXACT_NORMAL
    elif counter < focused - focused_margin:
        verdict = SHORT  # les deux taux prévoient plus que le compteur : il retarde sur tes gains
    elif counter < normal - normal_margin and counter <= focused * (1.0 + settings.lean_share):
        verdict = LEANS_FOCUSED
    else:
        verdict = NOISY
    return Window(
        start=low.at,
        end=high.at,
        day=day,
        gains=len(gains),
        merits=sum(gain.merits for gain in gains),
        counter=counter,
        normal=int(normal),
        focused=int(focused),
        # les taux de chaque gain (son avantage d'escadron), pas celui du dernier : la ligne les dit tous
        normal_rates=_distinct(rules.merits_per_cp("undermining", squadron=gain.squadron) for gain in gains),
        focused_rates=_distinct(
            rules.merits_per_cp("undermining", squadron=gain.squadron, focus=bonus) for gain in gains
        ),
        spans=spans,
        verdict=verdict,
    )


def deduce(rules: GameRules, power: str | None, cycles: Sequence[Cycle], merits: Iterable[Merit]) -> dict[str, Proof]:
    """Ce que les compteurs d'un système disent de la cible du jour, jour par jour (jour du jeu -> `Proof`), d'après
    ses relevés (`tracking.load_cycles`) et tes gains de déstabilisation datés (`tracking.merits_from`, l'avantage
    d'escadron de chacun). Chaque intervalle entre deux relevés du même cycle qui encadre tes gains d'un seul jour se
    juge (`_window`) ; un compteur resté sous la prévision sans ciblage s'étend au relevé suivant (au plus
    `merge_windows` intervalles, jamais sur des gains d'un autre jour) : s'il y devient exact, le retard était celui du
    relevé ; sinon l'intervalle garde son verdict, et un penchant pour la cible du jour que rien n'a pu vérifier (aucun
    relevé suivant) ne compte pas. Un intervalle exact au taux ciblé se vérifie de même : un relevé en retard qui ne
    compte que 23/28 de tes points (1,15 ÷ 1,40) lui ressemble, et le relevé suivant le dément en rejoignant la
    prévision normale ; il compte alors exact au taux normal, intervalles réunis."""
    days = rules.focus
    out: dict[str, Proof] = {}
    gains = sorted((m for m in merits if m.kind == "undermining" and m.merits > 0), key=lambda m: m.at)
    day_gains: dict[str, list[Merit]] = {}
    for gain in gains:
        day_gains.setdefault(days.day(gain.at), []).append(gain)
    bonuses = {day: rules.focus_bonus(earning_power(group, power), True) for day, group in day_gains.items()}
    if not any(bonuses.values()):
        return out
    for cycle in cycles:
        # l'historique seul (un relevé par heure) : tes propres arrivées d'entre deux (`Point.own`), souvent prises
        # avant que le jeu ait inscrit tes points, hacheraient les intervalles que la preuve réunit
        points = [point for point in cycle.points if point.counter is not None and not point.own]
        mine = [gain for gain in gains if cycle.start <= gain.at < cycle.tick]
        if len(points) < 2 or not mine:
            continue
        index = 0
        while index < len(points) - 1:
            low, high = points[index], points[index + 1]
            inside = [gain for gain in mine if low.at < gain.at <= high.at]
            if not inside:
                index += 1
                continue
            wanted = {days.day(gain.at) for gain in inside}
            if len(wanted) != 1:
                index += 1  # des gains de deux jours : ni l'un ni l'autre ne se lit sur cet intervalle
                continue
            day = wanted.pop()
            bonus = bonuses[day]
            if bonus <= 0:
                index += 1
                continue
            base = _window(rules, bonus, low, high, inside, day, 1)
            best, following = base, index + 1
            exact = base.verdict == EXACT_FOCUSED
            behind = base.verdict not in (EXACT_NORMAL, FLAT) and base.counter < base.normal - (
                days.margin(base.normal)
            )
            if behind:
                end, merged, checked, caught_up = index + 1, list(inside), False, False
                while end - index < days.merge_windows and end + 1 < len(points):
                    more = [gain for gain in mine if points[end].at < gain.at <= points[end + 1].at]
                    if any(days.day(gain.at) != day for gain in more):
                        break
                    end += 1
                    merged += more
                    checked = True
                    grown = _window(rules, bonus, low, points[end], merged, day, end - index)
                    if grown.verdict == EXACT_NORMAL or (grown.verdict == EXACT_FOCUSED and not exact):
                        best, following = grown, end
                        break
                    if grown.counter >= grown.normal - days.margin(grown.normal):
                        caught_up = True  # le taux normal redevient possible : un retard, avec d'autres joueurs
                        break
                # un compteur resté sous la prévision normale ne penche pour la cible du jour que si le relevé suivant
                # ne l'a pas rattrapée : sans relevé suivant, ou rattrapé, c'était peut-être un retard
                if best is base and base.verdict == LEANS_FOCUSED and (not checked or caught_up):
                    best = replace(base, verdict=UNVERIFIED)
            out.setdefault(day, Proof(day=day)).windows.append(best)
            index = following
    for proof in out.values():
        judge(proof, rules)
    return out


# --- les jours d'un système, pour la fiche et l'écran Ici ----------------------------------------------------------


def _stake(
    rules: GameRules,
    power: str | None,
    cycles: Sequence[Cycle],
    merits: Sequence[Merit],
    day: str,
    focused: bool,
    bonus: float,
    now: datetime,
) -> dict[str, Any] | None:
    """Ce que changer la case d'un jour change : tes points de déstabilisation de ce jour (chaque gain à l'autre taux, à
    l'entier inférieur) et ta part de la déstabilisation du cycle où tu as le plus gagné ce jour-là
    (`tracking.system_share`, du tick au tick ou à maintenant) ; None sans gain ce jour."""
    applied, other = (bonus, 0.0) if focused else (0.0, bonus)

    def at_rate(merit: Merit, focus: float) -> Merit:
        return replace(
            merit,
            cp=gain_points(rules, "undermining", merit.merits, squadron=merit.squadron, focus=focus),
            focus=focus,
            rate=gain_rate(rules, "undermining", squadron=merit.squadron, focus=focus),
        )

    before: list[Merit] = []
    after: list[Merit] = []
    points = changed = 0.0
    weights: dict[int, int] = {}
    for merit in merits:
        if merit.kind == "undermining" and merit.merits > 0 and rules.focus.day(merit.at) == day:
            now_merit, then_merit = at_rate(merit, applied), at_rate(merit, other)
            points += now_merit.cp
            changed += then_merit.cp
            weights[cycle_id(merit.at)] = weights.get(cycle_id(merit.at), 0) + merit.merits
            before.append(now_merit)
            after.append(then_merit)
        else:
            before.append(merit)
            after.append(merit)
    if not weights:
        return None
    number = max(weights, key=lambda key: weights[key])
    out: dict[str, Any] = {"points": points, "points_after": changed, "cycle": number, "focused_after": not focused}
    cycle = next((entry for entry in cycles if entry.cycle == number), None)
    if cycle is not None:
        end = min(cycle.tick, now)
        was = system_share(rules, cycles, before, "undermining", cycle.start, end, power=power)
        then = system_share(rules, cycles, after, "undermining", cycle.start, end, power=power)
        if was.share is not None and then.share is not None:
            out |= {"share": was.share, "status": was.status, "share_after": then.share, "status_after": then.status}
    return out


def days(
    rules: GameRules,
    power: str | None,
    cycles: Sequence[Cycle],
    merits: Sequence[Merit],
    noted: Mapping[str, Mapping[str, Any]],
    *,
    since: datetime,
    now: datetime,
    whole_days: bool = False,
    today_row: bool = False,
) -> list[dict[str, Any]]:
    """Les jours de déstabilisation d'un système depuis `since` (tes gains de déstabilisation, et les jours que tu as
    relevés), du plus récent au plus ancien : ton relevé (`noted`, `repo.system_focus_days`), ce que les compteurs en
    disent (`deduce`) et la proposition qui en découle — quand une preuve forte ou probable dit le contraire de ce qui
    compte aujourd'hui (ton relevé, non ciblé sans lui) et que tu ne l'as pas déjà refusée. Une case gardée contre les
    compteurs (`against`) se dit tant que leur preuve la contredit. Les mérites d'un jour sont ceux du jour entier ;
    `whole_days` : seuls les jours entiers depuis `since` (l'encadré des jours : un jour entamé avant `since` n'aurait
    que ses derniers gains) ; `today_row` : aujourd'hui toujours listé (là où tes mérites déstabilisent : la case
    « ciblé aujourd'hui »)."""
    settings = rules.focus
    proofs = deduce(rules, power, cycles, merits)
    first, today = settings.day(since), settings.day(now)
    if whole_days and settings.day_start(first) < since:
        first = (datetime.fromisoformat(first) + timedelta(days=1)).date().isoformat()
    mine: dict[str, list[Merit]] = {}
    listed: set[str] = set()
    for merit in merits:
        if merit.kind != "undermining" or merit.merits <= 0:
            continue
        day = settings.day(merit.at)
        mine.setdefault(day, []).append(merit)
        if day >= first and (whole_days or merit.at >= since):
            listed.add(day)
    wanted = listed | {day for day in noted if first <= day <= today}
    if today_row:
        wanted.add(today)
    out: list[dict[str, Any]] = []
    for day in sorted(wanted, reverse=True):
        row = noted.get(day) or {}
        gains = mine.get(day, [])
        earned = earning_power(gains, power)
        owner = row.get("power")
        day_power = owner if owner is not None else earned
        ambiguous = bool(gains and not earned) or owner == ""
        focused = bool(row.get("focused"))
        origin = str(row["origin"]) if row else None
        proof = proofs.get(day) if not ambiguous and (owner is None or earned == owner) else None
        verdict = proof.verdict if proof is not None and proof.strength in (STRONG, PROBABLE) else None
        differs = verdict is not None and (verdict == FOCUSED) != focused
        proposal = verdict if differs and origin != repo.FOCUS_REFUSED else None
        against = differs and origin == repo.FOCUS_REFUSED
        out.append(
            {
                "day": day,
                "power": day_power,
                "ambiguous": ambiguous and not day_power,
                "today": day == today,
                "merits": sum(gain.merits for gain in gains),
                "gains": len(gains),
                "focused": focused,
                "origin": origin,
                "observed_at": row.get("observed_at"),
                "evidence": row.get("evidence"),
                "proof": proof.as_dict() if proof is not None else None,
                "verdict": verdict,
                "strength": proof.strength if proof is not None and verdict is not None else None,
                "agrees": verdict is not None and not differs,
                "proposal": proposal,
                "against": against,
                # l'enjeu, là où il y a à décider : ce que suivre les compteurs changerait
                "stake": _stake(rules, day_power, cycles, merits, day, focused, rules.focus_bonus(day_power, True), now)
                if differs
                else None,
            }
        )
    return out


def view(
    rules: GameRules,
    power: str | None,
    cycles: Sequence[Cycle],
    merits: Sequence[Merit],
    noted: Mapping[str, Mapping[str, Any]],
    *,
    since: datetime,
    now: datetime,
    today_row: bool = False,
) -> dict[str, Any]:
    """Les jours entiers depuis `since` (`days`) et ce que l'encadré en dit autour : la règle du jour du jeu (heure du
    changement, confirmée ou non), le bonus ciblé de ta puissance, les jours proposés ciblés (`proposed`), ceux dont le
    ciblage relevé est à retirer (`withdraw`), ceux dont la preuve n'est que probable, et les cases gardées contre les
    compteurs."""
    entries = days(rules, power, cycles, merits, noted, since=since, now=now, whole_days=True, today_row=today_row)
    return {
        "days": entries,
        "today": rules.focus.day(now),
        "change": rules.focus.change_clock,
        "change_confirmed": rules.focus.change_hour_confirmed,
        "bonus": rules.focus_bonus(power, True),
        "power": canonical_power(power) or power,  # celle dont c'est la cible : son nom est dans chaque texte
        "proposed": [entry["day"] for entry in entries if entry["proposal"] == FOCUSED],
        "withdraw": [entry["day"] for entry in entries if entry["proposal"] == NORMAL],
        "probable": [entry["day"] for entry in entries if entry["proposal"] and entry["strength"] != STRONG],
        "against": [entry["day"] for entry in entries if entry["against"]],
    }


def proposed_between(
    entries: Iterable[Mapping[str, Any]], rules: GameRules, merits: Iterable[Merit], start: datetime, end: datetime
) -> list[tuple[str, str]]:
    """(jour, force de la preuve) des jours que les compteurs proposent ciblés, parmi ceux où tu as déstabilisé entre
    `start` et `end` : ce que ta part de la période nomme (`tracking.Share.focus_proposed`)."""
    active = {
        rules.focus.day(merit.at)
        for merit in merits
        if merit.kind == "undermining" and merit.merits > 0 and start <= merit.at < end
    }
    return sorted(
        (str(entry["day"]), str(entry.get("strength") or PROBABLE))
        for entry in entries
        if entry.get("proposal") == FOCUSED and entry["day"] in active
    )


def pending(
    rules: GameRules,
    power: str | None,
    cycles: Sequence[Cycle],
    merits: Sequence[Merit],
    noted: Mapping[str, Mapping[str, Any]],
    *,
    since: datetime,
    now: datetime,
) -> list[tuple[str, str]]:
    """Les jours (depuis `since`) où les compteurs proposent la cible du jour que tu n'as pas relevée, et la force de
    leur preuve (forte, probable) : ce qui reste dans ta part tant que tu ne l'as pas confirmée. Une preuve probable se
    dit probable partout où la part la nomme."""
    return sorted(
        (str(entry["day"]), str(entry["strength"]))
        for entry in days(rules, power, cycles, merits, noted, since=since, now=now)
        if entry["proposal"] == FOCUSED
    )


def attach_proposals(
    share: Share,
    entries: Sequence[Mapping[str, Any]],
    rules: GameRules,
    merits: Sequence[Merit],
    start: datetime,
    end: datetime,
) -> None:
    """Keep the dated beneficiary with each proposed change to the system's share."""
    found = proposed_between(entries, rules, merits, start, end)
    share.focus_proposed = [day for day, _ in found]
    share.focus_probable = [day for day, strength in found if strength != STRONG]
    share.focus_powers = {
        entry["day"]: entry["power"] for entry in entries if entry["day"] in share.focus_proposed and entry.get("power")
    }


# --- textes ----------------------------------------------------------------------------------------------------------


def day_label(day: str, translate: Any = _same, *, today: bool = False) -> str:
    """« 23/09 », « 29/09 (aujourd'hui) » : le jour du jeu, jour et mois."""
    if isinstance(translate, Lang):
        try:
            text = translate.day_month(datetime.fromisoformat(day))
        except ValueError:
            text = day
    else:
        _year, month, number = day.split("-")
        text = str(translate(DAY_WORDS)).format(number, month)
    return str(translate(TODAY_WORDS)).format(text) if today else text


def days_label(found: Iterable[str], probable: Iterable[str] = (), translate: Any = _same) -> str:
    """« 23/09, 21/09 (preuve probable) » : des jours proposés, ceux dont la preuve n'est que probable le disant."""
    weak = set(probable)
    labels = ((day_label(day, translate), day in weak) for day in found)
    return ", ".join(str(translate(DAY_PROBABLE_WORDS)).format(label) if maybe else label for label, maybe in labels)


def rates_text(rates: Iterable[Any], translate: Any = _same) -> str:
    """« ÷ 6,16 », ou « ÷ 4,6 puis ÷ 5,06 » quand les gains n'ont pas tous le même taux (ton entrée dans l'escadron
    entre deux gains) : les points prévus se comptent gain par gain, chacun à son taux."""
    form = translate if isinstance(translate, Lang) else None
    words = [str(translate(RATE_WORDS)).format(rate_text(float(rate), form)) for rate in rates]
    if not words:
        return ""
    text = words[0]
    for word in words[1:]:
        text = str(translate(THEN_WORDS)).format(text, word)
    return text


def proof_text(proof: Mapping[str, Any] | None, translate: Any = _same) -> str:
    """Ce que les compteurs disent d'un jour, en une phrase : « 3 intervalles de relevés sur 3 exacts au taux ciblé
    (÷ 6,16), aucun au taux normal (÷ 5,06) : preuve forte ». Lue sur le résumé de la preuve (`Proof.summary`) : la
    preuve gardée avec une décision se redit ainsi dans la langue de l'interface."""
    count = int((proof or {}).get("count") or len((proof or {}).get("windows") or ()))
    if not proof or not count:
        return str(translate(NO_WINDOW_WORDS))
    rates = (
        rates_text(proof.get("focused_rates") or (), translate),
        rates_text(proof.get("normal_rates") or (), translate),
    )
    strength, verdict = proof.get("strength"), proof.get("verdict")
    focused, normal = int(proof.get("exact_focused") or 0), int(proof.get("exact_normal") or 0)
    leans = int(proof.get("leans_focused") or 0)
    if strength == CONTRADICTORY:
        words = CONTRADICTORY_LEANS_WORDS if leans else CONTRADICTORY_WORDS
        return str(translate(words)).format(focused, normal, leans)
    if strength in (STRONG, PROBABLE) and verdict in (FOCUSED, NORMAL):
        exact = focused if verdict == FOCUSED else normal
        if not exact:  # probable sans intervalle exact : un compteur resté sous la prévision normale
            return str(translate(LEANS_WORDS)).format(*rates)
        words = str(translate(EXACT_WORDS[(str(verdict), exact == 1)])).format(
            exact, int(proof.get("useful") or 0), *rates
        )
        return str(translate(COLON_WORDS)).format(words, translate(STRENGTH_WORDS[str(strength)]))
    if count == 1:
        return str(translate(ABSENT_ONE_WORDS))
    return str(translate(ABSENT_WORDS)).format(count)


def _num(value: float | int, translate: Any = _same) -> str:
    if isinstance(translate, Lang):
        return translate.num(value)
    return f"{int(round(float(value))):,}".replace(",", THIN_SPACE)  # l'espace fine insécable de `tracking._num`


def window_text(window: Mapping[str, Any], translate: Any = _same) -> str:
    """Explain a counter interval, expected points at both rates, and the matching observation count."""
    start, end = str(window["start"]), str(window["end"])
    same = start[:10] == end[:10]
    low = f"{day_label(start[:10], translate)} {start[11:16]}"
    high = end[11:16] if same else f"{day_label(end[:10], translate)} {end[11:16]}"
    gains = int(window["gains"])
    tail = [str(translate(WINDOW_GAIN_WORDS)) if gains == 1 else str(translate(WINDOW_GAINS_WORDS)).format(gains)]
    if int(window.get("spans") or 1) > 1:
        tail.append(str(translate(WINDOW_SPANS_WORDS)).format(int(window["spans"])))
    verdict = str(translate(VERDICT_WORDS.get(str(window["verdict"]), str(window["verdict"]))))
    return str(translate(WINDOW_WORDS)).format(
        low,
        high,
        _num(window["counter"], translate),
        _num(window["focused"], translate),
        rates_text(window.get("focused_rates") or (), translate),
        _num(window["normal"], translate),
        rates_text(window.get("normal_rates") or (), translate),
        f"{verdict} ({', '.join(tail)})",
    )


def _join(parts: Sequence[str], translate: Any = _same) -> str:
    """Des morceaux de phrase réunis par le point-virgule de la langue."""
    text = parts[0] if parts else ""
    for part in parts[1:]:
        text = str(translate(SEMICOLON_WORDS)).format(text, part)
    return text


def origin_text(entry: Mapping[str, Any], translate: Any = _same) -> str:
    """D'où vient ce qui compte pour ce jour : ton relevé, une proposition confirmée, une case gardée contre les
    compteurs (tant que leur preuve la contredit, avec sa force), et ce que les compteurs disent quand ils vont dans
    le sens de ta case ; vide sans relevé ni preuve."""
    verdict, strength = str(entry.get("verdict") or ""), str(entry.get("strength") or "")
    if entry.get("against") and verdict in AGAINST_WORDS:
        return str(translate(AGAINST_WORDS[verdict])).format(translate(STRENGTH_WORDS.get(strength, strength)))
    parts = []
    agrees = bool(entry.get("agrees")) and (verdict, strength) in AGREES_WORDS
    origin = entry.get("origin")
    # une case gardée contre les compteurs d'alors, que ceux d'aujourd'hui suivent : seul leur accord se dit
    if origin in ORIGIN_WORDS and not (origin == repo.FOCUS_REFUSED and agrees):
        parts.append(str(translate(ORIGIN_WORDS[str(origin)])))
    if agrees and origin != repo.FOCUS_CONFIRMED:
        parts.append(str(translate(AGREES_WORDS[(verdict, strength)])))
    return _join(parts, translate)


def stake_text(entry: Mapping[str, Any], translate: Any = _same) -> str:
    """L'enjeu d'un jour à décider : « tes points de ce jour passent de ≈ 83 615 à 68 696 ; ta part de la
    déstabilisation du cycle 2959, de 104 % à 100 % ; le calibrage de la loi des mérites retire le bonus de la cible
    Powerplay des ventes de ce jour » — ce que suivre les compteurs changerait ; vide sans gain ce jour."""
    stake = entry.get("stake")
    if not stake:
        return ""
    parts = [
        str(translate(STAKE_POINTS_WORDS)).format(
            _num(stake["points"], translate), _num(stake["points_after"], translate)
        )
    ]
    if stake.get("share") is not None and stake.get("share_after") is not None:
        parts.append(
            str(translate(STAKE_SHARE_WORDS)).format(
                stake["cycle"],
                share_pct(
                    float(stake["share"]), stake.get("status"), translate if isinstance(translate, Lang) else None
                ),
                share_pct(
                    float(stake["share_after"]),
                    stake.get("status_after"),
                    translate if isinstance(translate, Lang) else None,
                ),
            )
        )
    parts.append(str(translate(STAKE_CALIBRATION_WORDS[bool(stake.get("focused_after"))])))
    return _join(parts, translate)


def change_text(data: Mapping[str, Any], translate: Any = _same) -> str:
    """La règle du jour du jeu : l'heure du changement (`FocusRules.change_clock`), et qu'elle reste à confirmer."""
    words = CHANGE_CONFIRMED_WORDS if data.get("change_confirmed") else CHANGE_WORDS
    return str(translate(words)).format(str(data.get("change") or "00:00"))


def evidence(entry: Mapping[str, Any]) -> str | None:
    """La preuve telle qu'elle était au moment de ta décision, gardée avec elle (`system_focus.evidence`) : le résumé
    de la preuve en JSON (verdict, force, décomptes, taux) et sa phrase en français (`text`), sans le détail des
    intervalles ; None sans relevé qui encadre tes gains."""
    proof = entry.get("proof")
    if not proof:
        return None
    kept = {key: value for key, value in proof.items() if key != "windows"}
    return json.dumps({**kept, "text": proof_text(kept)}, ensure_ascii=False, sort_keys=True)


def stored_proof(raw: Any) -> dict[str, Any] | None:
    """La preuve gardée avec une décision, relue (`evidence`) ; None sans preuve gardée ou illisible."""
    if not raw:
        return None
    try:
        data = json.loads(str(raw))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def decided_text(entry: Mapping[str, Any], translate: Any = _same) -> str:
    """Show the evidence stored when the player decided, in the active interface language."""
    stored = stored_proof(entry.get("evidence"))
    if stored is None:
        return ""
    at = str(entry.get("observed_at") or "")
    moment = f"{day_label(at[:10], translate)} {at[11:16]}" if len(at) >= 16 else at
    return str(translate(DECIDED_WORDS)).format(moment, proof_text(stored, translate))


def intro_text(data: Mapping[str, Any], translate: Any = _same) -> str:
    """La phrase sous le titre de l'encadré des jours : « Le système que ta puissance désigne chaque jour (trois par
    jour) : tes mérites de déstabilisation y gagnent +25 %. Rien à voir avec tes cibles ★ d'escadron et ☆ perso. » ; le
    bonus est celui des règles (`GameRules.focus_bonus`, porté par `view`)."""
    value = float(data.get("bonus") or 0.0)
    bonus = translate.pct(value, digits=0) if isinstance(translate, Lang) else f"{value:.0%}".replace("%", " %")
    return str(translate(INTRO_WORDS)).format(bonus)


def proposal_text(verdict: str, power: str | None, translate: Any = _same) -> str:
    """« proposé : ciblé par Arissa Lavigny-Duval ce jour-là », ou « non ciblé » : ce que les compteurs proposent."""
    return str(translate(PROPOSAL_WORDS[verdict])).format(power_words(power, translate))


def summary_text(
    proposals: Sequence[Sequence[Any]],
    translate: Any = _same,
    *,
    withdraw: bool = False,
    sheet: bool = False,
    power: str | None = None,
) -> str:
    """Describe the systems and dates proposed by the counters, including days with probable evidence. Omit an
    absent system name in a single-system sheet. The withdrawal and Recap variants explain the relevant
    confirmation action for the selected power.
    """
    words = []
    for name, found, *rest in proposals:
        if not found:
            continue
        label = days_label(found, rest[0] if rest else (), translate)
        if name:
            words.append(str(translate(SUMMARY_SYSTEM_WORDS)).format(name, label))
        else:
            words.append(str(translate(SUMMARY_DAYS_WORDS)).format(label))
    if not words:
        return ""
    template = WITHDRAW_WORDS if withdraw else SUMMARY_SHEET_WORDS if sheet else SUMMARY_WORDS
    return str(translate(template)).format(_join(words, translate), focus_name(power, translate, mark=True))
