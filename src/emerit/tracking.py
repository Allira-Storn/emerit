# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Suivi Powerplay d'un système (29 septembre 2026) : ce que ses compteurs ont fait cycle par cycle, et ta part.

Chaque relevé d'un système (`pp_observations` : EDDN, archives, Spansh, tes journaux) porte les compteurs du cycle,
remis à zéro au tick : renforcement et déstabilisation, en points de contrôle (CP), et la progression dans la bande. Ce
module les range par cycle, retire du compteur de déstabilisation l'érosion du tick (`ControlRules.tick_erosion_cp`,
jamais une déstabilisation) et lit chaque progression comme l'écran Stratégie (`ControlRules.settle`) : enroulée sous le
plancher, décodée ; écrite au plus bas que le jeu écrive, recalculée depuis les compteurs.

Ta part se compte sur tes mérites datés (`emerit.contribution`), convertis en points gain par gain (`gain_points`) :
en déstabilisation, la partie entière de chaque gain ÷ 4,6 (mesuré) ; en renforcement, ÷ 2,6, ou ÷ 4 quand le système
était sous son plancher au dernier relevé d'avant le gain (Emergency Defence) ; en acquisition, ÷ 4. Ce qui majore tes
mérites sans majorer les points en est retiré, gain par gain : l'avantage d'escadron de la période de chaque gain, à
partir de ton entrée relevée dans tes journaux (÷ 5,06 en déstabilisation, mesuré), et la cible Powerplay de ta
puissance les jours où tu l'as relevée (÷ 6,16 avec l'escadron, mesuré ; `emerit.focus`). Une estimation. Elle se lit au
moment du dernier relevé de chaque cycle : tes points que ce relevé compte, rapportés à ce que le compteur du système a
gagné sur la même période jusqu'à lui ; les autres sont dits à part, pas encore comptés — tes points d'après lui, et
ceux d'avant lui que le jeu n'a pas encore inscrits (`_uncounted` : le jeu inscrit tes points avec retard,
`ControlRules.counter_lag`, mesuré le 30 septembre 2026). Au-delà de 100 % (à une marge près, `share_tolerance`), des
points plus vieux que ce retard manquent au compteur : le relevé EDDN est plus ancien que tes actions, ou tes points
sont estimés trop haut, en déstabilisation par la cible Powerplay de ta puissance que tu n'as pas relevée, nommée quand
les compteurs la proposent. Rien n'est écrit en base.

Entre deux relevés, le compteur du système se dit estimé en direct (`live_estimate`, 30 septembre 2026) : le dernier
relevé plus tes points qu'il ne compte pas encore, « au moins » puisque la part des autres joueurs depuis ce relevé
reste inconnue. Un relevé en retard ne dédit pas l'estimation : elle vaut le plus grand, sur les relevés du cycle (le
tick compris, compteur à 0), du compteur relevé plus tes points gagnés après lui, tant que tes points manquants ont
moins que le retard mesuré. Un affichage seulement : aucun jugement (cartes, alertes, projection au tick) ne s'en sert.

Les relevés d'un système sont ceux de l'historique (`pp_observations`, un échantillon par heure), son dernier état connu
(`systems`) et tes propres arrivées lues dans tes journaux (`own_readings`) : chaque saut relève les compteurs, et
l'échantillonnage en perdait la plupart là même où tu agis.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from emerit import i18n
from emerit.i18n import N_, Lang
from emerit.powerplay import (
    can_acquire,
    canonical_power,
    cycle_id,
    cycle_start,
    focus_name,
    iso_utc,
    parse_timestamp,
)
from emerit.rules import (
    PROGRESS_CLAMPED,
    PROGRESS_DECODED,
    PROGRESS_KNOWN,
    PROGRESS_RECOMPUTED,
    PROGRESS_UNREADABLE,
    ControlRules,
    GameRules,
)

KINDS = ("reinforcement", "undermining", "acquisition")  # les sortes de mérites qui touchent un compteur de système
ORDER = ("undermining", "reinforcement", "acquisition")  # l'ordre où les écrans et Discord les disent
# où en est ta part : rien fait ici, compteur jamais relevé sur la période, tes points tous postérieurs au dernier
# relevé, au-delà du compteur relevé, ou lue
STATUS_NONE, STATUS_UNMEASURED, STATUS_PENDING, STATUS_OVER, STATUS_OK = "none", "unmeasured", "pending", "over", "ok"
# les points d'une part se gardent au millième : au dixième, 796,503 devenait 796,5, que l'affichage arrondit au pair
# (« ≈ 796 pts » dans l'en-tête du Bilan, « ≈ 797 pts » dans la tuile qui part des mêmes points)
CP_DIGITS = 3
THIN_SPACE = " "  # entre les milliers, comme `strategy._num`
# en dessous, l'âge d'un relevé se dit à la minute (« il y a 1 h 43 ») : tu le compares au panneau du jeu, et
# l'estimation en direct se juge à l'heure près ; au-delà, à l'heure. Un seuil d'affichage, le même pour l'encadré,
# la ligne de l'écran Ici et le document de la fiche
FINE_AGE_HOURS = 10


def fine_age(hours: float) -> tuple[int, int] | None:
    """(heures, minutes) d'un âge qui se dit à la minute : d'une heure à `FINE_AGE_HOURS`, l'arrondi fait avant le
    découpage ; None en deçà (il se dit en minutes) et au-delà (à l'heure)."""
    minutes = round(max(float(hours), 0.0) * 60)
    if minutes < 60 or minutes >= FINE_AGE_HOURS * 60:
        return None
    return divmod(minutes, 60)


# les textes des parts : dans la langue de qui les montre (`translate` : `tr` de la fenêtre, la `Lang` d'un message,
# celle de son salon), en français dans le terminal
MINE_WORDS = {
    "reinforcement": N_("≈ {0} pts de renforcement ({1} mérites)"),
    "undermining": N_("≈ {0} pts de déstabilisation ({1} mérites)"),
    "acquisition": N_("≈ {0} pts d'acquisition ({1} mérites)"),
}
MINE_CONTROL_WORDS = {
    "reinforcement": N_("≈ {0} PC de renforcement ({1} mérites)"),
    "undermining": N_("≈ {0} PC de déstabilisation ({1} mérites)"),
    "acquisition": N_("≈ {0} PC d'acquisition ({1} mérites)"),
}
RATIO_WORDS = {
    "reinforcement": N_("{0} du renforcement (≈ {1} / {2} pts)"),
    "undermining": N_("{0} de la déstabilisation (≈ {1} / {2} pts)"),
    "acquisition": N_("{0} des points de ta puissance (≈ {1} / {2} pts)"),
}
RATIO_CONTROL_WORDS = {
    "reinforcement": N_("{0} du renforcement (≈ {1} / {2} PC)"),
    "undermining": N_("{0} de la déstabilisation (≈ {1} / {2} PC)"),
    "acquisition": N_("{0} des points de ta puissance (≈ {1} / {2} PC)"),
}
UNMEASURED_WORDS = {
    "reinforcement": N_("renforcement du système non relevé sur la période"),
    "undermining": N_("déstabilisation du système non relevée sur la période"),
    "acquisition": N_("course d'acquisition non relevée sur la période"),
}
PENDING_WORDS = N_("pas encore dans le relevé EDDN : tes points sont postérieurs au dernier relevé")
# une période close (« hier », « cycle précédent ») : aucun relevé ne comptera plus tes points d'après le dernier
PENDING_CLOSED_WORDS = N_("aucun relevé EDDN après tes actions sur la période : ta part ne se lit pas")
# le dernier relevé suit tes gains de moins que le retard du compteur (`ControlRules.counter_lag`) et ne les compte
# pas : ils ne sont pas encore inscrits ; {0} ou {1} : le retard (« 1 h »)
PENDING_LATE_WORDS = N_(
    "pas encore dans le relevé EDDN : le dernier relevé ne compte pas encore tes points (le jeu met jusqu'à {0} à les"
    " inscrire)"
)
PENDING_LATE_CLOSED_WORDS = N_("aucun relevé EDDN de la période ne compte tes points : ta part ne se lit pas")
PENDING_CONTROL_WORDS = N_("pas encore dans le relevé EDDN : tes points de contrôle sont postérieurs au dernier relevé")
PENDING_LATE_CONTROL_WORDS = N_(
    "pas encore dans le relevé EDDN : le dernier relevé ne compte pas encore tes points de contrôle"
    " (le jeu met jusqu'à {0} à les inscrire)"
)
PENDING_LATE_CLOSED_CONTROL_WORDS = N_(
    "aucun relevé EDDN de la période ne compte tes points de contrôle : ta part ne se lit pas"
)
PART_WORDS = N_("ta part : {0}")
LATER_WORDS = N_("≈ {0} pts de plus après le dernier relevé, pas encore comptés")
LATER_CLOSED_WORDS = N_("≈ {0} pts de plus après le dernier relevé de la période, jamais comptés")
LATER_LATE_WORDS = N_(
    "≈ {0} pts de plus que le dernier relevé ne compte pas encore (le jeu met jusqu'à {1} à les inscrire)"
)
LATER_LATE_CLOSED_WORDS = N_("≈ {0} pts de plus que le dernier relevé de la période ne compte pas, jamais comptés")
LATER_CONTROL_WORDS = N_("≈ {0} PC de plus après le dernier relevé, pas encore comptés")
LATER_CLOSED_CONTROL_WORDS = N_("≈ {0} PC de plus après le dernier relevé de la période, jamais comptés")
LATER_LATE_CONTROL_WORDS = N_(
    "≈ {0} PC de plus que le dernier relevé ne compte pas encore (le jeu met jusqu'à {1} à les inscrire)"
)
LATER_LATE_CLOSED_CONTROL_WORDS = N_(
    "≈ {0} PC de plus que le dernier relevé de la période ne compte pas, jamais comptés"
)
LAG_MINUTES = N_("{0} min")
LAG_HOURS = N_("{0} h")
# au-delà de 100 % : les causes qui restent une fois l'avantage d'escadron et la cible Powerplay relevée retirés de tes
# points ; en sape, la cible Powerplay de ta puissance que tu n'as pas
# relevée ce jour-là ; {0} (ou le dernier emplacement) : son nom, « ⌖ cible Powerplay d'Arissa Lavigny-Duval »
OVER_WORDS = {
    "undermining": N_(
        "au-delà de 100 % : relevé EDDN plus ancien que tes actions, ou {0} que tu n'as pas relevée (son bonus majore"
        " tes mérites, pas les points)"
    ),
    "reinforcement": N_(
        "au-delà de 100 % : relevé EDDN plus ancien que tes actions, ou mérites par point du renforcement plus hauts"
        " que ne le disent les règles (non mesurés gain par gain)"
    ),
    "acquisition": N_(
        "au-delà de 100 % : relevé EDDN plus ancien que tes actions, ou mérites par point de l'acquisition plus hauts"
        " que ne le disent les règles (non mesurés gain par gain)"
    ),
}
# la cible Powerplay relevée pour tous tes gains : seul reste le relevé en retard
OVER_LATE_WORDS = N_("au-delà de 100 % : relevé EDDN plus ancien que tes actions")
# en sape, les compteurs montrent la cible Powerplay de ta puissance des jours que tu n'as pas relevés
# (`emerit.focus`) : la cause nommée, dans l'écran comme dans le rapport Discord ; la fenêtre dit ailleurs où la
# confirmer. Une preuve probable (un seul intervalle, ou un compteur qui penche) ne « montre » pas : elle suggère, et
# le texte le dit ; le dernier emplacement : le nom de la cible (`powerplay.focus_name`, avec son viseur)
OVER_PROPOSED_WORDS = N_(
    "au-delà de 100 % : {1} non relevée le {0}, que les compteurs montrent (son bonus majore tes mérites, pas les"
    " points)"
)
OVER_PROBABLE_WORDS = N_(
    "au-delà de 100 % : {1} peut-être non relevée le {0}, que les compteurs suggèrent (preuve probable ; son bonus"
    " majore tes mérites, pas les points)"
)
OVER_MIXED_WORDS = N_(
    "au-delà de 100 % : {2} non relevée le {0}, que les compteurs montrent, et peut-être le {1} (preuve probable ; son"
    " bonus majore tes mérites, pas les points)"
)
OVER_SYSTEMS_WORDS = {
    "undermining": N_(
        "au-delà de 100 % dans {0} système(s) : relevé EDDN plus ancien que tes actions, ou {1} non relevée"
    ),
    "reinforcement": N_(
        "au-delà de 100 % dans {0} système(s) : relevé EDDN plus ancien que tes actions, ou taux du renforcement non"
        " mesuré"
    ),
    "acquisition": N_(
        "au-delà de 100 % dans {0} système(s) : relevé EDDN plus ancien que tes actions, ou taux de l'acquisition non"
        " mesuré"
    ),
}
ESTIMATED_START_WORDS = N_("début de période estimé entre deux relevés")
ESTIMATE_WORDS = N_("estimation : {0} mérites par point")
ESTIMATE_UNDERMINING_WORDS = N_("estimation : chaque gain ÷ {0} mérites par point, à l'entier inférieur (mesuré)")
ESTIMATE_EMERGENCY_WORDS = N_("estimation : {0} mérites par point, {1} sous le plancher (Emergency Defence)")
# ce qui majore tes mérites sans majorer les points, retiré gain par gain (`GameRules.merits_per_cp`)
# l'avantage de mérites se lit gain par gain, à la période d'avantages de chacun (`GameRules.merits_per_cp`) : depuis le
# 02/10/2026, il ne court plus depuis ton entrée, et les textes ne le disent plus
ESTIMATE_SQUADRON_WORDS = N_(
    "÷ {0} pour tes gains des périodes où ton escadron avait l'avantage de mérites (il majore tes mérites, pas les"
    " points ; mesuré)"
)
ESTIMATE_SQUADRON_FACTOR_WORDS = N_(
    "× {0} pour tes gains des périodes où ton escadron avait l'avantage de mérites (supposé : il majore tes mérites,"
    " pas les points)"
)
ESTIMATE_FOCUS_WORDS = N_("÷ {0} dans la {1} que tu as relevée (son bonus majore tes mérites, pas les points)")
TOTAL_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} pts, {1} du renforcement relevé dans les systèmes où tu as renforcé"),
    "undermining": N_(
        "ta déstabilisation : ≈ {0} pts, {1} de la déstabilisation relevée dans les systèmes où tu as déstabilisé"
    ),
    "acquisition": N_("ton acquisition : ≈ {0} pts, {1} des points de ta puissance là où tu as acquis"),
}
TOTAL_UNMEASURED_PART_WORDS = N_("dont ≈ {0} pts là où le compteur n'est pas relevé, hors de la part")
TOTAL_UNMEASURED_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} pts, renforcement des systèmes non relevé"),
    "undermining": N_("ta déstabilisation : ≈ {0} pts, déstabilisation des systèmes non relevée"),
    "acquisition": N_("ton acquisition : ≈ {0} pts, course non relevée"),
}
TOTAL_PENDING_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} pts, pas encore dans les relevés EDDN"),
    "undermining": N_("ta déstabilisation : ≈ {0} pts, pas encore dans les relevés EDDN"),
    "acquisition": N_("ton acquisition : ≈ {0} pts, pas encore dans les relevés EDDN"),
}
TOTAL_PENDING_CLOSED_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} pts, aucun relevé EDDN après tes actions"),
    "undermining": N_("ta déstabilisation : ≈ {0} pts, aucun relevé EDDN après tes actions"),
    "acquisition": N_("ton acquisition : ≈ {0} pts, aucun relevé EDDN après tes actions"),
}
TOTAL_CONTROL_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} PC, {1} du renforcement relevé dans les systèmes où tu as renforcé"),
    "undermining": N_(
        "ta déstabilisation : ≈ {0} PC, {1} de la déstabilisation relevée dans les systèmes où tu as déstabilisé"
    ),
    "acquisition": N_("ton acquisition : ≈ {0} PC, {1} des points de ta puissance là où tu as acquis"),
}
TOTAL_UNMEASURED_PART_CONTROL_WORDS = N_("dont ≈ {0} PC là où le compteur n'est pas relevé, hors de la part")
TOTAL_UNMEASURED_CONTROL_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} PC, renforcement des systèmes non relevé"),
    "undermining": N_("ta déstabilisation : ≈ {0} PC, déstabilisation des systèmes non relevée"),
    "acquisition": N_("ton acquisition : ≈ {0} PC, course non relevée"),
}
TOTAL_PENDING_CONTROL_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} PC, pas encore dans les relevés EDDN"),
    "undermining": N_("ta déstabilisation : ≈ {0} PC, pas encore dans les relevés EDDN"),
    "acquisition": N_("ton acquisition : ≈ {0} PC, pas encore dans les relevés EDDN"),
}
TOTAL_PENDING_CLOSED_CONTROL_WORDS = {
    "reinforcement": N_("ton renforcement : ≈ {0} PC, aucun relevé EDDN après tes actions"),
    "undermining": N_("ta déstabilisation : ≈ {0} PC, aucun relevé EDDN après tes actions"),
    "acquisition": N_("ton acquisition : ≈ {0} PC, aucun relevé EDDN après tes actions"),
}
# ce que tu as fait pour la faction suivie, sorte par sorte (repères BGS de la fiche) : les champs de
# `contribution.FactionWork`, dans son ordre (vérifié par les tests : `contribution` importe ce module)
FACTION_FIELDS = (
    "missions",
    "influence_up",
    "influence_down",
    "bounties",
    "trade",
    "exploration",
    "organic",
    "failed",
    "power_kills",
    "faction_kills",
)


def _same(text: str) -> str:
    return text


def _form(translate: Any) -> Lang:
    """Comment un texte écrit ses nombres : dans la langue d'une `i18n.Lang` passée comme `translate` (un message
    composé pour un salon ou le rapport personnel) ; à la française sinon (la fenêtre, son `tr`)."""
    return translate if isinstance(translate, Lang) else i18n.lang(i18n.SOURCE_LANGUAGE)


def _num(value: float | int | None, form: Lang | None = None) -> str:
    """Entier à la française, milliers séparés par une espace fine insécable (« 1,234 » en anglais, `form`) ; « ? » si
    inconnu."""
    if value is None:
        return "?"
    if form is not None and not form.source:
        return form.num(value)
    return f"{int(round(float(value))):,}".replace(",", THIN_SPACE)


def _percent(form: Lang | None) -> str:
    return "%" if form is not None and not form.source else " %"


def _pct(value: float, form: Lang | None = None) -> str:
    """Une part en pourcentage : entière dès 10 %, au dixième en dessous (« 23 % », « 4,2 % »), « < 0,1 % » pour
    une part non nulle plus petite, jamais « 0,0 % » (« 23% », « 4.2% » en anglais, `form`)."""
    english = form is not None and not form.source
    if 0 < value < 0.001:
        return "< 0.1%" if english else "< 0,1 %"
    digits = 0 if abs(value) >= 0.1 else 1
    text = f"{value * 100:.{digits}f}"
    return text + "%" if english else text.replace(".", ",") + " %"


def share_pct(value: float, status: str | None = None, form: Lang | None = None) -> str:
    """Le format d'une part (`_pct`), pour les écrans qui la disent en abrégé (la colonne « Ta part » du Bilan) :
    « > 100 % » quand elle passe 100 % sans que l'arrondi le montre, 100 % au plus quand elle tient dans la marge
    (`share_tolerance`) ; jamais « 100 % ⚠ »."""
    if status == STATUS_OVER and value * 100 < 100.5:
        return "> 100" + _percent(form)
    if status == STATUS_OK:
        value = min(value, 1.0)
    return _pct(value, form)


def rate_text(value: float, form: Lang | None = None) -> str:
    """Des mérites par point à la française, au centième quand il compte : « 4,6 », « 5,06 », « 4,0 » (« 4.6 » en
    anglais, `form`)."""
    text = f"{value:.2f}"
    if text.endswith("0"):
        text = text[:-1]
    return text if form is not None and not form.source else text.replace(".", ",")


# --- relevés d'un système, cycle par cycle ------------------------------------------------------------------------


@dataclass(slots=True)
class Point:
    """Un relevé du cycle : compteurs cumulés depuis le tick, déstabilisation réelle, progression jugée
    (`ControlRules.settle`)."""

    at: datetime
    reinforcement: float | None  # None when this particular counter is missing
    undermining: float | None  # sape réelle : le compteur moins l'érosion du tick du cycle, jamais négative
    counter: float | None  # le compteur de sape tel que relevé, érosion comprise
    progress: float | None  # progression dans la bande, décodée ou recalculée ; None absente ou illisible
    status: str  # `rules.PROGRESS_*` : lue, décodée, bornée, recalculée, illisible, absente
    state: str | None
    power: str | None
    conflict: dict[str, float] = field(default_factory=dict)  # points de chaque puissance en course (inoccupé)
    # une de tes arrivées lue dans tes journaux, que l'historique échantillonné n'a pas gardée (`own_readings`) : ta
    # part et l'estimation en direct la lisent ; la preuve de la cible Powerplay (`emerit.focus`) reste sur l'historique
    own: bool = False


@dataclass(slots=True)
class Cycle:
    """Les relevés d'un cycle Powerplay d'un système, et l'érosion que le tick a inscrite à son compteur de
    déstabilisation."""

    cycle: int
    start: datetime
    tick: datetime  # la fin du cycle, le tick suivant
    state: str | None
    power: str | None
    band: float | None
    erosion: float | None
    points: list[Point] = field(default_factory=list)

    def count(self, status: str, since: datetime | None = None) -> int:
        """Ses relevés d'une sorte de progression (`rules.PROGRESS_*`), depuis `since` quand il est donné."""
        return sum(1 for point in self.points if point.status == status and (since is None or point.at >= since))

    @property
    def unreadable(self) -> int:
        return self.count(PROGRESS_UNREADABLE)

    @property
    def decoded(self) -> int:
        return self.count(PROGRESS_DECODED)


def counter_at(
    points: Sequence[Any],
    moment: datetime,
    start: datetime,
    value: Callable[[Any], float | None],
    *,
    gap: timedelta,
) -> tuple[float, bool]:
    """(valeur, estimée) d'un compteur du cycle au moment donné : 0 au tick ; celle du dernier relevé d'avant quand il
    date de moins de `gap` (`ControlRules.sample_gap`, l'échantillonnage de l'historique), qu'aucun ne le suit ou que
    le suivant porte la même valeur ; sinon une interpolation entre les deux relevés qui encadrent l'instant, ou, faute
    de relevé d'avant, entre le tick et le premier relevé (estimée). `value` lit le compteur d'un relevé ; ceux qui
    n'en portent pas (None) ne comptent pas. La même règle pour la fenêtre de l'écran Stratégie et pour ta part : un
    relevé de 118 h avant le début d'une période y comptait tout le travail de ces 118 h (relevé du 29/09/2026)."""
    if moment <= start:
        return 0.0, False
    usable = [(point.at, float(amount)) for point in points if (amount := value(point)) is not None]
    before = [(at, amount) for at, amount in usable if at <= moment]
    after = [(at, amount) for at, amount in usable if at > moment]
    if before and (not after or moment - before[-1][0] <= gap or after[0][1] == before[-1][1]):
        return before[-1][1], False
    if not usable:
        return 0.0, True
    low_at, low = before[-1] if before else (start, 0.0)
    high_at, high = after[0]
    span = (high_at - low_at).total_seconds()
    share = (moment - low_at).total_seconds() / span if span > 0 else 1.0
    return low + (high - low) * share, True


def _conflict(rules: GameRules, raw: Any) -> dict[str, float]:
    """La course d'acquisition d'un relevé, en points par puissance : la progression de conflit × le seuil
    d'acquisition (`[powerplay.control]`), comme la fiche du système."""
    try:
        entries = json.loads(raw) if isinstance(raw, str) and raw else []
    except ValueError:
        return {}
    out: dict[str, float] = {}
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("ConflictProgress"), int | float):
            name = canonical_power(entry.get("Power"))
            if name:
                out[name] = float(entry["ConflictProgress"]) * rules.control.acquisition_threshold
    return out


def _later(first: Any, second: Any) -> bool:
    """`first` est-il un instant plus récent que `second` ? Deux horodatages ISO, lus comme des instants."""
    try:
        return parse_timestamp(str(first)) > parse_timestamp(str(second))
    except ValueError:
        return False


def erosion_of(
    control: ControlRules,
    rows: Sequence[tuple[str | None, float | None, float | None]],
    judged: Sequence[tuple[float | None, str]],
) -> float | None:
    """L'érosion du tick d'un cycle (`ControlRules.tick_erosion_cp`), lue sur son dernier relevé dont la progression se
    lit (lue, décodée ou recalculée : `rules.PROGRESS_KNOWN`) ; `rows` : (état, renforcement, déstabilisation) de chaque
    relevé, `judged` : leurs progressions (`ControlRules.settle`). Elle est constante sur le cycle : un dernier relevé
    sans progression lisible (absente, illisible, bornée sans relevé pour la recalculer) ne la met pas à 0, ce qui
    comptait toute l'érosion comme une déstabilisation (55 systèmes-cycles des cycles 2957 à 2959, relevé du
    29/09/2026)."""
    for (state, reinforcement, undermining), (progress, status) in zip(reversed(rows), reversed(judged), strict=True):
        if status in PROGRESS_KNOWN and progress is not None and reinforcement is not None and undermining is not None:
            return control.tick_erosion_cp(state, progress, reinforcement, undermining)
    # Keep the historical fallback for complete counters with unreadable progress.
    # Without a pair we cannot attribute a positive raw counter to undermining.
    return 0.0 if rows and all(r is not None and u is not None for _, r, u in rows) else None


def real_undermining(counter: float | None, erosion: float | None) -> float | None:
    """A measured zero needs no estimate. A positive counter includes an unknown share of erosion until anchored."""
    if counter == 0:
        return 0.0
    if counter is None or erosion is None:
        return None
    return max(0.0, counter - erosion)


ARRIVAL_EVENTS = ("Location", "FSDJump", "CarrierJump")  # ceux de tes journaux qui portent les compteurs d'un système


def own_readings(conn: sqlite3.Connection, address: int, low: str, high: str) -> list[tuple[Any, ...]]:
    """Read arrivals carrying Powerplay counters or an acquisition race within the requested interval. Use the same
    event normalization as collection to retain readings between hourly public samples, and mark them as
    personal observations.
    """
    from emerit.observations import pp_observation_from_event  # import local : la normalisation charge le catalogue

    marks = ", ".join("?" for _ in ARRIVAL_EVENTS)
    out: list[tuple[Any, ...]] = []
    for row in conn.execute(
        f"SELECT event, payload FROM journal_events WHERE system_address = ? AND event IN ({marks})"
        " AND timestamp >= ? AND timestamp <= ? ORDER BY timestamp, event_id",
        (int(address), *ARRIVAL_EVENTS, low, high),
    ):
        try:
            payload = json.loads(row[1])
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        try:
            seen = pp_observation_from_event({**payload, "event": row[0]}, source="journal", gateway_at=None)
        except ValueError:
            continue
        if seen is None or (seen.reinforcement is None and seen.undermining is None and not seen.conflict_progress):
            continue
        conflict = (
            json.dumps(seen.conflict_progress, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if seen.conflict_progress
            else None
        )
        out.append(
            (
                seen.observed_at,
                seen.reinforcement,
                seen.undermining,
                seen.control_progress,
                seen.powerplay_state,
                seen.controlling_power,
                conflict,
                seen.cycle_id,
                True,
            )
        )
    return out


def load_cycles(
    conn: sqlite3.Connection,
    rules: GameRules,
    address: int,
    start: datetime,
    end: datetime,
    *,
    erosion: Mapping[int, float] | None = None,
) -> list[Cycle]:
    """Les cycles d'un système qui touchent [start, end], avec tous leurs relevés jusqu'à `end` (depuis le tick du
    cycle de `start`, pour situer un début de période au milieu d'un cycle). L'historique ne garde qu'un échantillon
    par heure : le dernier état connu du système (table `systems`) s'ajoute à son cycle quand il est plus récent, comme
    dans la lecture de l'écran Stratégie, et tes propres arrivées (`own_readings`, tes journaux) s'y ajoutent aux
    instants que l'historique n'a pas gardés (`Point.own`). Les progressions d'un cycle se lisent ensemble
    (`ControlRules.settle` : décodées, et recalculées depuis les compteurs quand le jeu les écrit au plus bas).
    L'érosion de chaque cycle se lit sur son dernier relevé dont la progression se lit (`erosion_of`), comme les cycles
    passés de l'écran Stratégie ; `erosion` la donne déjà pour certains cycles (le cycle courant, que l'écran lit sur
    le dernier état connu du système). Deux relevés identiques au même instant (EDDN et archives) n'en font qu'un."""
    first_cycle = cycle_id(start)
    bounds = (iso_utc(cycle_start(first_cycle)), iso_utc(end))
    rows = conn.execute(
        "SELECT observed_at, reinforcement, undermining, control_progress, powerplay_state, controlling_power,"
        " conflict_progress, cycle_id FROM pp_observations WHERE system_address = ? AND observed_at >= ?"
        " AND observed_at <= ? ORDER BY observed_at",
        (int(address), *bounds),
    ).fetchall()
    latest = conn.execute(
        "SELECT pp_observed_at, reinforcement, undermining, control_progress, powerplay_state, controlling_power,"
        " conflict_progress, cycle_id FROM systems WHERE system_address = ? AND pp_observed_at >= ?"
        " AND pp_observed_at <= ?",
        (int(address), *bounds),
    ).fetchone()
    if latest is not None and (not rows or _later(latest[0], rows[-1][0])):
        rows = [*rows, latest]
    rows = _with_own(rows, own_readings(conn, int(address), *bounds))
    raw: dict[int, list[tuple[Any, ...]]] = {}
    for row in rows:
        try:
            moment = parse_timestamp(str(row[0]))
        except ValueError:
            continue
        number = int(row[7]) if row[7] is not None else cycle_id(moment)  # le cycle noté, comme l'écran Stratégie
        entries = raw.setdefault(number, [])
        key = (moment, row[1], row[2], row[3], row[6])
        if entries and entries[-1][0] == key:
            continue
        entries.append((key, row))
    known = dict(erosion or {})
    cycles: list[Cycle] = []
    for number in sorted(raw):
        entries = [row for _key, row in raw[number]]
        last = entries[-1]
        state = last[4]
        # la puissance du cycle : celle du dernier relevé qui la nomme dans cet état (un relais EDDN l'omet parfois)
        power = next((canonical_power(row[5]) for row in reversed(entries) if row[5] and row[4] == state), None)
        judged = rules.control.settle([(row[4], row[3], row[1], row[2]) for row in entries])
        if number in known:
            eroded = float(known[number])
        else:
            eroded = erosion_of(rules.control, [(row[4], row[1], row[2]) for row in entries], judged)
        cycle = Cycle(
            cycle=number,
            start=cycle_start(number),
            tick=cycle_start(number + 1),
            state=state,
            power=power,
            band=rules.control.band(state),
            erosion=eroded,
        )
        for row, (progress, status) in zip(entries, judged, strict=True):
            counter = float(row[2]) if row[2] is not None else None
            cycle.points.append(
                Point(
                    at=parse_timestamp(str(row[0])),
                    reinforcement=float(row[1]) if row[1] is not None else None,
                    undermining=real_undermining(counter, eroded),
                    counter=counter,
                    progress=progress,
                    status=status,
                    state=row[4],
                    power=canonical_power(row[5]),
                    conflict=_conflict(rules, row[6]),
                    own=len(row) > 8 and bool(row[8]),
                )
            )
        cycles.append(cycle)
    return cycles


def _with_own(rows: Sequence[Any], own: Sequence[tuple[Any, ...]]) -> list[Any]:
    """Les relevés de l'historique et tes propres arrivées, dans l'ordre du temps : une arrivée ne s'ajoute qu'à un
    instant que l'historique ne porte pas déjà (la collecte y range les mêmes relevés, échantillonnés)."""
    if not own:
        return list(rows)
    dated: list[tuple[datetime, int, Any]] = []
    known: set[datetime] = set()
    for row in rows:
        try:
            moment = parse_timestamp(str(row[0]))
        except ValueError:
            continue
        known.add(moment)
        dated.append((moment, len(dated), row))
    for row in own:
        try:
            moment = parse_timestamp(str(row[0]))
        except ValueError:
            continue
        if moment not in known:
            known.add(moment)
            dated.append((moment, len(dated), row))
    return [row for _moment, _rank, row in sorted(dated, key=lambda item: (item[0], item[1]))]


def cycle_dict(cycle: Cycle) -> dict[str, Any]:
    """Un cycle en données simples (ISO pour les instants), pour la fiche et les courbes."""
    return {
        "cycle": cycle.cycle,
        "start": iso_utc(cycle.start),
        "tick": iso_utc(cycle.tick),
        "state": cycle.state,
        "power": cycle.power,
        "band": cycle.band,
        "erosion": round(cycle.erosion, 1) if cycle.erosion is not None else None,
        "unreadable": cycle.unreadable,
        "decoded": cycle.decoded,
        "recomputed": cycle.count(PROGRESS_RECOMPUTED),
        "clamped": cycle.count(PROGRESS_CLAMPED),
        "points": [
            {
                "at": iso_utc(point.at),
                "reinforcement": point.reinforcement,
                "undermining": point.undermining,
                "counter": point.counter,
                "progress": point.progress,
                "status": point.status,
                "state": point.state,
                "power": point.power,
                "conflict": dict(point.conflict),
                "own": point.own,
            }
            for point in cycle.points
        ],
    }


# --- tes mérites et ta part ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Merit:
    """Un gain de mérites daté dans le système, et ses points estimés (`gain_points`) ; `emergency` : un renforcement
    gagné sous le plancher (Emergency Defence), à son taux ; `squadron` et `focus` : l'avantage d'escadron et le bonus
    de la cible du jour relevée qui majoraient ce gain sans majorer les points (fractions) ; `rate` : les mérites par
    point appliqués."""

    at: datetime
    kind: str
    merits: int
    cp: float
    emergency: bool = False
    squadron: float = 0.0
    focus: float = 0.0
    rate: float = 0.0
    power: str | None = None


def earning_power(gains: Iterable[Merit], fallback: str | None) -> str | None:
    """Identify one beneficiary for a counter or bonus, including older gains without a power field."""
    powers = {gain.power or fallback for gain in gains}
    if not powers:
        return fallback
    return powers.pop() if len(powers) == 1 else None


def grouped_days(
    days: Iterable[str], powers: Mapping[str, str | None], default: str | None
) -> dict[str | None, list[str]]:
    """Preserve display order while naming the beneficiary of each group of proposed days."""
    groups: dict[str | None, list[str]] = {}
    for day in days:
        groups.setdefault(powers.get(day, default), []).append(day)
    return groups


def gain_rate(
    rules: GameRules, kind: str, *, emergency: bool = False, squadron: float = 0.0, focus: float = 0.0
) -> float:
    """Les mérites par point d'un gain (`GameRules.merits_per_cp`) : le taux de la sorte, l'Emergency Defence en
    renforcement sous le plancher, l'avantage d'escadron et, en déstabilisation, la cible du jour relevée."""
    return rules.merits_per_cp(
        kind,
        emergency=emergency and kind == "reinforcement",
        squadron=squadron,
        focus=focus if kind == "undermining" else 0.0,
    )


def gain_points(
    rules: GameRules,
    kind: str,
    merits: int,
    *,
    emergency: bool = False,
    squadron: float = 0.0,
    focus: float = 0.0,
) -> float:
    """Convert an individual merit award to control points for its Powerplay effect. Apply active focus,
    vulnerability and squadron rules at the time of the gain. Reinforcement and acquisition use their configured
    conversions.
    """
    if kind == "undermining":
        return float(rules.control_points(merits, squadron=squadron, focus=focus) or 0)
    return merits / gain_rate(rules, kind, emergency=emergency, squadron=squadron)


def _below_floor(cycles: Sequence[Cycle], moment: datetime) -> bool:
    """Le système était-il sous son plancher au dernier relevé d'avant `moment`, dans le même cycle ? La règle de la
    carte de défense (Emergency Defence tant qu'il est sous son plancher), lue sur les relevés."""
    for cycle in cycles:
        if not cycle.start <= moment < cycle.tick:
            continue
        before = [point for point in cycle.points if point.at <= moment and point.progress is not None]
        return bool(before) and float(before[-1].progress or 0.0) < 0
    return False


def merits_from(
    entries: Iterable[Mapping[str, Any]], rules: GameRules, cycles: Sequence[Cycle] | None = None
) -> list[Merit]:
    """Tes gains datés (`contribution.timeline` : instant, sorte, mérites, avantage d'escadron et cible du jour
    relevée), ceux des sortes qui touchent un compteur de système, avec leurs points estimés gain par gain
    (`gain_points`), dans l'ordre du temps. `cycles` : les relevés du système ; un renforcement gagné quand il était
    sous son plancher compte alors à l'Emergency Defence."""
    out = []
    for entry in entries:
        kind = str(entry.get("kind") or "")
        merits = int(entry.get("merits") or 0)
        if kind not in KINDS or merits <= 0:
            continue
        moment = entry.get("at")
        at = moment if isinstance(moment, datetime) else parse_timestamp(str(moment))
        emergency = kind == "reinforcement" and cycles is not None and _below_floor(cycles, at)
        squadron = max(0.0, float(entry.get("squadron") or 0.0))
        focus = max(0.0, float(entry.get("focus") or 0.0)) if kind == "undermining" else 0.0
        cp = gain_points(rules, kind, merits, emergency=emergency, squadron=squadron, focus=focus)
        rate = gain_rate(rules, kind, emergency=emergency, squadron=squadron, focus=focus)
        out.append(
            Merit(
                at=at,
                kind=kind,
                merits=merits,
                cp=cp,
                emergency=emergency,
                squadron=squadron,
                focus=focus,
                rate=rate,
                power=canonical_power(entry.get("power")) if isinstance(entry.get("power"), str) else None,
            )
        )
    return sorted(out, key=lambda merit: merit.at)


def applied_rates(merits: Iterable[Merit], kind: str) -> list[float]:
    """Les mérites par point appliqués à tes gains d'une sorte, chacun une fois, dans l'ordre de leur premier gain
    (« 4,6 » puis « 5,06 » après ton entrée dans l'escadron) : la légende de ta courbe."""
    out: list[float] = []
    for merit in merits:
        if merit.kind == kind and merit.rate and round(merit.rate, 2) not in [round(rate, 2) for rate in out]:
            out.append(merit.rate)
    return out


def _reader(kind: str, power: str | None) -> Callable[[Point], float | None]:
    """Le compteur du système que ta sorte de mérites fait monter : la déstabilisation réelle, le renforcement, ou les
    points de ta puissance dans la course d'acquisition."""
    if kind == "undermining":
        return lambda point: point.undermining
    if kind == "reinforcement":
        return lambda point: point.reinforcement
    wanted = canonical_power(power) or power
    return lambda point: point.conflict.get(wanted or "") if point.conflict else None


def _uncounted(
    gains: Sequence[Merit],
    references: Sequence[tuple[datetime, float, float]],
    last_at: datetime,
    last_value: float,
    control: ControlRules,
) -> tuple[float, tuple[datetime, float] | None]:
    """(points, repère) de tes gains d'avant le dernier relevé qu'il ne compte pas encore. Le jeu inscrit tes points au
    compteur d'un système avec retard (`ControlRules.counter_lag`, mesuré le 30 septembre 2026) : un relevé postérieur
    à un gain de moins que ce délai ne le contient pas toujours. Depuis un repère d'avant tes gains (`references` : les
    relevés d'avant le dernier, ou le début de la période, chacun avec son instant, son compteur brut et le compteur
    qu'il affiche ; `last_value` : le compteur brut du dernier relevé), le compteur a alors gagné moins que tes
    points ; ce qui manque au-delà de la marge de la part (`share_tolerance`) n'y est pas encore, au plus tes points
    gagnés dans le délai d'avant le relevé. Le repère rendu (instant, compteur affiché) est celui dont part le compteur
    estimé en direct : son compteur plus tous tes points gagnés après lui (le plus grand sur les repères ; à manque
    égal, le plus récent). None quand le manque dépasse tes points du délai : eux seuls ne sont pas encore inscrits, le
    reste est plus vieux que le retard et manque pourtant au compteur (tes points sont estimés trop haut :
    `STATUS_OVER`)."""
    lag = control.counter_lag
    recent = sum(gain.cp for gain in gains if last_at - lag < gain.at <= last_at)
    if recent < 0.5:
        return 0.0, None
    missing, base = 0.0, None
    for at, value, shown in references:
        mine = sum(gain.cp for gain in gains if at < gain.at <= last_at)
        gained = last_value - value
        short = mine - gained
        if short > max(control.share_tolerance_cp, control.share_tolerance * max(0.0, gained)) and short >= missing:
            missing, base = short, (at, shown)
    if missing < 0.5:
        return 0.0, None
    if missing <= recent:
        return missing, base
    return recent, None


@dataclass(slots=True)
class Share:
    """Ta part d'un compteur de système sur une période : tes points estimés, ceux que le dernier relevé compte
    (`counted_cp`), ceux qu'il ne compte pas encore (`pending_cp` : tes points d'après lui, et `late_cp`, ceux d'avant
    lui que le jeu n'a pas encore inscrits, `_uncounted`), et ce que le compteur a gagné sur la même période jusqu'à ce
    relevé (`system_cp` ; None sans relevé)."""

    kind: str
    merits: int = 0
    cp: float = 0.0
    counted_cp: float = 0.0
    pending_cp: float = 0.0
    unmeasured_cp: float = 0.0  # tes points des cycles sans relevé dans la période
    system_cp: float | None = None
    observed_at: datetime | None = None  # le dernier relevé compté
    estimated: bool = False  # début de période interpolé entre deux relevés (ou entre le tick et le premier)
    closed: bool = False  # la période est close : aucun relevé ne viendra plus compter tes points d'après le dernier
    # tes points gagnés avant le dernier relevé et qu'il ne compte pas encore (compris dans `pending_cp`) ; le repère
    # dont part alors le compteur estimé en direct (`base_at`, `base_cp` : un relevé d'avant tes gains, ou le début de
    # la période) ; sans repère (`late_since`), tes points depuis cet instant, le retard du compteur avant le relevé
    late_cp: float = 0.0
    base_at: datetime | None = None
    base_cp: float | None = None
    late_since: datetime | None = None
    last_gain_at: datetime | None = None  # ton dernier gain de cette sorte sur la période
    lag_minutes: float = 0.0  # le retard du compteur appliqué (`ControlRules.counter_lag_minutes`)
    power: str | None = None  # ta puissance : le nom de sa cible Powerplay dans les textes
    rate: float = 0.0  # mérites par point de la sorte, d'après les règles
    emergency_rate: float | None = None  # le taux de tes renforts gagnés sous le plancher (Emergency Defence)
    emergency_merits: int = 0
    # l'avantage d'escadron retiré de tes gains d'après ton entrée (fraction), et le taux qu'il donne à la sorte
    squadron: float = 0.0
    squadron_rate: float | None = None
    # le taux de tes gains de sape dans la cible du jour que tu as relevée, et si elle l'était pour tous ; les jours où
    # les compteurs la proposent sans que tu l'aies relevée (`emerit.focus.pending`), à confirmer dans la fiche, et
    # ceux d'entre eux dont la preuve n'est que probable
    focus_rate: float | None = None
    focus_all: bool = False
    focus_proposed: list[str] = field(default_factory=list)
    focus_probable: list[str] = field(default_factory=list)
    focus_powers: dict[str, str] = field(default_factory=dict)
    beneficiaries: list[str] = field(default_factory=list)
    tolerance_cp: float = 1.0  # la marge avant « au-delà de 100 % » (`ControlRules.share_tolerance_cp`)
    tolerance: float = 0.005  # et sa part du compteur (`ControlRules.share_tolerance`)

    @property
    def share(self) -> float | None:
        if self.system_cp is None or self.system_cp <= 0 or self.counted_cp <= 0:
            return None
        return self.counted_cp / self.system_cp

    @property
    def status(self) -> str:
        if not self.merits:
            return STATUS_NONE
        if self.system_cp is None:
            return STATUS_UNMEASURED
        if self.counted_cp <= 0:
            return STATUS_PENDING
        margin = max(self.tolerance_cp, self.tolerance * self.system_cp)
        if self.counted_cp > self.system_cp + margin:
            return STATUS_OVER
        return STATUS_OK

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "merits": self.merits,
            "cp": round(self.cp, CP_DIGITS),
            "counted_cp": round(self.counted_cp, CP_DIGITS),
            "pending_cp": round(self.pending_cp, CP_DIGITS),
            "unmeasured_cp": round(self.unmeasured_cp, CP_DIGITS),
            "system_cp": round(self.system_cp, CP_DIGITS) if self.system_cp is not None else None,
            "share": self.share,
            "status": self.status,
            "observed_at": iso_utc(self.observed_at) if self.observed_at else None,
            "estimated": self.estimated,
            "closed": self.closed,
            "late_cp": round(self.late_cp, CP_DIGITS),
            "base_at": iso_utc(self.base_at) if self.base_at else None,
            "base_cp": round(self.base_cp, CP_DIGITS) if self.base_cp is not None else None,
            "late_since": iso_utc(self.late_since) if self.late_since else None,
            "last_gain_at": iso_utc(self.last_gain_at) if self.last_gain_at else None,
            "lag_minutes": self.lag_minutes,
            "power": self.power,
            "rate": self.rate,
            "emergency_rate": self.emergency_rate,
            "emergency_merits": self.emergency_merits,
            "squadron": self.squadron,
            "squadron_rate": self.squadron_rate,
            "focus_rate": self.focus_rate,
            "focus_all": self.focus_all,
            "focus_proposed": list(self.focus_proposed),
            "focus_probable": list(self.focus_probable),
            "focus_powers": dict(self.focus_powers),
            "beneficiaries": list(self.beneficiaries),
        }


def system_share(
    rules: GameRules,
    cycles: Sequence[Cycle],
    merits: Sequence[Merit],
    kind: str,
    start: datetime,
    end: datetime,
    *,
    power: str | None = None,
    closed: bool = False,
) -> Share:
    """Ta part du compteur `kind` d'un système entre `start` et `end` (tes gains de [start, end), comme les périodes de
    `contribution`). Cycle par cycle : le compteur au dernier relevé d'avant la fin, moins sa valeur au début de la
    période (0 au tick, `counter_at` ailleurs), et tes points que ce relevé compte ; ceux qu'il ne compte pas encore
    sont à part (`pending_cp`) : tes points d'après lui, et ceux d'avant lui que le jeu n'a pas encore inscrits
    (`_uncounted`, le retard du compteur). Un cycle sans relevé dans la période ne mesure rien. `power` : ta puissance,
    dont on lit les points en acquisition. `closed` : la période est finie (« hier », « cycle précédent ») ; aucun
    relevé ne comptera plus tes points d'après son dernier."""
    control = rules.control
    result = Share(
        kind=kind,
        rate=rules.merits_per_cp(kind),
        tolerance_cp=control.share_tolerance_cp,
        tolerance=control.share_tolerance,
        lag_minutes=control.counter_lag_minutes,
        power=canonical_power(power) or power,
    )
    mine = [merit for merit in merits if merit.kind == kind and start <= merit.at < end]
    result.merits = sum(merit.merits for merit in mine)
    result.cp = sum(merit.cp for merit in mine)
    result.last_gain_at = max((merit.at for merit in mine), default=None)
    urgent = [merit for merit in mine if merit.emergency]
    if urgent:
        result.emergency_rate = rules.merits_per_cp(kind, emergency=True)
        result.emergency_merits = sum(merit.merits for merit in urgent)
    boosted = [merit for merit in mine if merit.squadron > 0]
    if boosted:
        result.squadron = max(merit.squadron for merit in boosted)
        result.squadron_rate = gain_rate(rules, kind, squadron=result.squadron)
    focused = [merit for merit in mine if merit.focus > 0]
    if focused:
        last = focused[-1]
        result.focus_rate = gain_rate(rules, kind, squadron=last.squadron, focus=last.focus)
        result.focus_all = len(focused) == len(mine)
    result.closed = closed
    current_power = result.power
    result.power = earning_power(mine, current_power)
    result.beneficiaries = sorted({owner for gain in mine if (owner := gain.power or current_power)})
    gap = control.sample_gap
    for cycle in cycles:
        low, high = max(start, cycle.start), min(end, cycle.tick)
        if low >= high:
            continue
        here = [merit for merit in mine if low <= merit.at < high]
        cycle_power = earning_power(here, current_power) if kind == "acquisition" and here else result.power
        if kind == "acquisition" and not cycle_power:
            result.unmeasured_cp += sum(merit.cp for merit in here)
            continue
        read = _reader(kind, cycle_power)
        usable = [point for point in cycle.points if read(point) is not None]
        before = [point for point in usable if point.at <= high]
        if not before or before[-1].at < low:
            # aucun relevé dans la période : ce cycle ne dit rien du compteur, et tes points n'y sont pas comptés
            result.unmeasured_cp += sum(merit.cp for merit in here)
            continue
        last = before[-1]
        value = float(read(last) or 0.0)
        begin, estimated = counter_at(usable, low, cycle.start, read, gap=gap)
        result.system_cp = (result.system_cp or 0.0) + max(0.0, value - begin)
        # Game counters can lag behind earned points. Compare reported samples before the most recent observation,
        # or use a measured opening counter when no sample precedes the first gain. The raw undermining difference
        # cancels tick erosion within the cycle.
        shift = cycle.erosion if kind == "undermining" and cycle.erosion is not None else 0.0

        def raw(point: Point, shown: float) -> float:
            return float(point.counter) if kind == "undermining" and point.counter is not None else shown

        references = [
            (point.at, raw(point, float(read(point) or 0.0)), float(read(point) or 0.0))
            for point in before[:-1]
            if point.at >= low
        ]
        earned = [merit.at for merit in here if merit.at <= last.at]
        if earned and not estimated and not any(at < min(earned) for at, _value, _shown in references):
            references.insert(0, (low, begin + shift, begin))
        late, base = _uncounted(here, references, last.at, raw(last, value), control)
        result.counted_cp += sum(merit.cp for merit in here if merit.at <= last.at) - late
        result.pending_cp += sum(merit.cp for merit in here if merit.at > last.at) + late
        result.late_cp += late
        result.estimated = result.estimated or estimated
        if result.observed_at is None or last.at > result.observed_at:
            result.observed_at = last.at
            result.base_at, result.base_cp = base if base is not None else (None, None)
            result.late_since = max(low, last.at - control.counter_lag) if late and base is None else None
    # tes points d'un cycle dont aucun relevé n'a été chargé (pas même un seul) : non mesurés non plus
    known = {cycle.cycle for cycle in cycles}
    result.unmeasured_cp += sum(merit.cp for merit in mine if cycle_id(merit.at) not in known)
    return result


def combine(shares: Iterable[Mapping[str, Any]], kind: str) -> dict[str, Any]:
    """Tes parts de plusieurs systèmes pour une sorte (l'en-tête du Bilan, le rapport Discord) : tes points, et la
    part qu'ils font de ce que les compteurs des systèmes relevés ont gagné (tes points d'avant leurs relevés ÷ leurs
    gains) ; tes points des systèmes et des cycles sans relevé sont comptés à part (`unmeasured_cp`), hors de la
    part."""
    chosen = [share for share in shares if share and share.get("kind") == kind and share.get("merits")]
    measured = [share for share in chosen if share.get("system_cp") is not None]
    beneficiaries = sorted(
        {owner for share in chosen for owner in share.get("beneficiaries") or [share.get("power")] if owner}
    )
    counted = sum(float(share["counted_cp"]) for share in measured)
    system = sum(float(share["system_cp"]) for share in measured)
    return {
        "kind": kind,
        "merits": sum(int(share["merits"]) for share in chosen),
        "cp": round(sum(float(share["cp"]) for share in chosen), CP_DIGITS),
        "counted_cp": round(counted, CP_DIGITS),
        "pending_cp": round(sum(float(share["pending_cp"]) for share in measured), CP_DIGITS),
        "unmeasured_cp": round(sum(float(share.get("unmeasured_cp") or 0) for share in chosen), CP_DIGITS),
        "system_cp": round(system, CP_DIGITS) if measured else None,
        "share": counted / system if system > 0 and counted > 0 else None,
        "systems": len(chosen),
        "measured": len(measured),
        "over": sum(1 for share in measured if share.get("status") == STATUS_OVER),
        "closed": bool(chosen) and all(share.get("closed") for share in chosen),
        # les taux appliqués (`estimate_text`) : celui de la sorte, celui de l'Emergency Defence s'il a servi, ceux de
        # l'avantage d'escadron et de la cible du jour relevée
        "rate": next((share.get("rate") for share in chosen if share.get("rate")), None),
        "emergency_rate": next((share["emergency_rate"] for share in chosen if share.get("emergency_rate")), None),
        "squadron": max((float(share.get("squadron") or 0.0) for share in chosen), default=0.0),
        "squadron_rate": next((share["squadron_rate"] for share in chosen if share.get("squadron_rate")), None),
        "focus_rate": next((share["focus_rate"] for share in chosen if share.get("focus_rate")), None),
        # les systèmes où les compteurs proposent la cible Powerplay de ta puissance, non relevée
        "focus_proposed": sum(1 for share in chosen if share.get("focus_proposed")),
        "power": beneficiaries[0] if len(beneficiaries) == 1 else None,
        "beneficiaries": beneficiaries,
    }


def live_estimate(
    shares: Mapping[str, Mapping[str, Any]],
    *,
    observed_at: datetime | None,
    readings: Mapping[str, float | None],
    margin: float | None = None,
    band: float | None = None,
) -> dict[str, Any] | None:
    """Les compteurs d'un système estimés en direct (30 septembre 2026) : ceux de son dernier relevé du cycle, plus tes
    propres points que ce relevé ne compte pas encore (`Share.pending_cp`, tes mérites datés convertis gain par gain) :
    ceux gagnés depuis lui, et ceux gagnés juste avant lui que le jeu n'a pas encore inscrits (`Share.late_cp`, le
    retard du compteur). Le jeu n'écrit les compteurs d'un système qu'à l'arrivée (saut, saut de carrier, chargement
    de la partie) et EDDN relaie ces mêmes relevés : tant que tu restes sur place, aucun relevé neuf n'arrive, alors
    que le panneau du jeu bouge ; et un relevé pris trop tôt après un gain ne le contient pas. Un relevé en retard ne
    dédit donc pas l'estimation : elle vaut le plus grand, sur les relevés du cycle (tick compris, compteur à 0), du
    compteur relevé plus tes points gagnés après lui — un compteur ne baisse pas dans le cycle —, pour tes points de
    moins que le retard mesuré (`_uncounted`). Un minorant : ce que les autres joueurs ont fait depuis reste inconnu.

    `shares` : tes parts du cycle en cours, par sorte (`Share.as_dict`) ; `observed_at` : le dernier relevé du cycle
    (None : aucun), `readings` : ce qu'il dit du compteur de chaque sorte (déstabilisation réelle, renforcement, points
    de ta puissance dans la course) ; `margin` et `band` : la marge de la lecture et la bande de l'état, pour la
    position estimée (la marge, plus ton renforcement et moins ta déstabilisation que le relevé ne compte pas ; les
    autres joueurs n'y sont pas).

    Chaque compteur dit d'où part son chiffre : `base_at` et `base`, le relevé d'avant tes gains (ou le tick) dont le
    compteur plus tes points d'après lui fait l'estimation, quand le dernier relevé ne les compte pas encore ; `since`,
    l'instant depuis lequel tes points s'ajoutent au dernier relevé quand seul le retard mesuré les explique.
    `last_gain_at` : ton dernier gain, dont l'âge dit quand un relevé frais les montrera.

    Sans relevé du cycle, le compteur, remis à zéro au tick, vaut au moins tes points depuis le tick (`unmeasured_cp`),
    et la position ne s'estime pas. Une part dont le dernier relevé n'est pas celui du système n'est pas estimée : ses
    points « depuis » ne partiraient pas du même relevé. None quand le dernier relevé compte tous tes points :
    l'estimation est le relevé. Un affichage : les cartes, les alertes et la projection au tick restent sur les seuls
    relevés."""
    counters: dict[str, dict[str, Any]] = {}
    gains: list[datetime] = []
    for kind in ORDER:
        share = shares.get(kind)
        if not share:
            continue
        late, base_at, base, since = 0.0, None, None, None
        if observed_at is None:
            reading, pending = None, float(share.get("unmeasured_cp") or 0.0)
        else:
            stamp = share.get("observed_at")
            if not stamp or parse_timestamp(str(stamp)) != observed_at or readings.get(kind) is None:
                continue
            reading, pending = float(readings[kind] or 0.0), float(share.get("pending_cp") or 0.0)
            late = float(share.get("late_cp") or 0.0)
            base_at, base, since = share.get("base_at"), share.get("base_cp"), share.get("late_since")
        if pending < 0.5:  # moins d'un point : rien à ajouter au relevé
            continue
        counters[kind] = {
            "reading": reading,
            "pending": pending,
            "total": (reading or 0.0) + pending,
            "late": late,
            "base_at": base_at,
            "base": base,
            "since": since,
        }
        if share.get("last_gain_at"):
            gains.append(parse_timestamp(str(share["last_gain_at"])))
    if not counters:
        return None
    estimated = None
    if observed_at is not None and margin is not None and band:
        gained = float((counters.get("reinforcement") or {}).get("pending") or 0.0)
        lost = float((counters.get("undermining") or {}).get("pending") or 0.0)
        if gained or lost:
            estimated = float(margin) + gained - lost
    return {
        "observed_at": iso_utc(observed_at) if observed_at is not None else None,
        "counters": counters,
        "margin": estimated,
        "progress": estimated / band if estimated is not None and band else None,
        "last_gain_at": iso_utc(max(gains)) if gains else None,
    }


def mine_series(cycles: Sequence[Cycle], merits: Sequence[Merit]) -> dict[int, dict[str, list[list[Any]]]]:
    """Tes points cumulés depuis le tick, cycle par cycle et sorte par sorte : [[instant ISO, points, mérites], …],
    partant de 0 au tick du cycle, un palier à chaque gain."""
    out: dict[int, dict[str, list[list[Any]]]] = {}
    for cycle in cycles:
        kinds: dict[str, list[list[Any]]] = {}
        totals: dict[str, tuple[float, int]] = {}
        for merit in merits:
            if not cycle.start <= merit.at < cycle.tick:
                continue
            series = kinds.setdefault(merit.kind, [[iso_utc(cycle.start), 0.0, 0]])
            cp, count = totals.get(merit.kind, (0.0, 0))
            cp, count = cp + merit.cp, count + merit.merits
            totals[merit.kind] = (cp, count)
            series.append([iso_utc(merit.at), round(cp, 1), count])
        if kinds:
            out[cycle.cycle] = kinds
    return out


def race_series(cycles: Sequence[Cycle]) -> dict[int, dict[str, list[list[Any]]]]:
    """La course d'acquisition de chaque cycle, puissance par puissance : [[instant ISO, points], …]."""
    out: dict[int, dict[str, list[list[Any]]]] = {}
    for cycle in cycles:
        powers: dict[str, list[list[Any]]] = {}
        for point in cycle.points:
            for name, value in point.conflict.items():
                powers.setdefault(name, []).append([iso_utc(point.at), round(value, 1)])
        if powers:
            out[cycle.cycle] = powers
    return out


def side(
    power: str | None,
    system_power: str | None,
    state: str | None,
    hostile: Iterable[str],
    powers: Iterable[str] | None = None,
) -> str | None:
    """Ce que tes mérites font dans ce système aujourd'hui : renforcement chez ta puissance, déstabilisation chez une
    autre, acquisition dans un système inoccupé où ta puissance figure (`powers`, les puissances présentes ; inconnues,
    rien ne l'exclut) ; None sans état connu. La règle de `contribution._kind` (D195)."""
    mine = canonical_power(power) or power
    if not mine:
        return None
    owner = canonical_power(system_power) or system_power
    if owner and state in set(hostile):
        return "reinforcement" if owner == mine else "undermining"
    if state != "Unoccupied":
        return None
    present = None if powers is None else frozenset(str(canonical_power(p) or p) for p in powers)
    return "acquisition" if can_acquire(present, power) else None


# --- textes ---------------------------------------------------------------------------------------------------------

JOIN_WORDS = N_(" ; ")  # entre deux parties d'un texte : « ; » en anglais (D201)


def mine_text(share: Mapping[str, Any], translate: Any = _same, *, control_units: bool = False) -> str:
    """Summarise the player’s contribution and its uncertainty."""
    kind = str(share.get("kind") or "")
    if kind not in MINE_WORDS:
        return ""
    form = _form(translate)
    words = MINE_CONTROL_WORDS if control_units else MINE_WORDS
    return str(translate(words[kind])).format(_num(share.get("cp"), form), _num(share.get("merits"), form))


def lag_text(minutes: float | None, translate: Any = _same) -> str:
    """Le retard du compteur tel qu'il se dit : « 1 h » pour 60 minutes, « 45 min », « 1 h 30 »."""
    whole = int(round(float(minutes or 0.0)))
    hours, rest = divmod(whole, 60)
    if hours and not rest:
        return str(translate(LAG_HOURS)).format(hours)
    if hours:
        return str(translate(LAG_HOURS)).format(hours) + f" {rest:02d}"
    return str(translate(LAG_MINUTES)).format(whole)


def share_text(
    share: Mapping[str, Any], translate: Any = _same, *, control_units: bool = False, dated: bool = False
) -> str:
    """Compare personal points with the measured total, accounting for timing and denominator uncertainty."""
    kind = str(share.get("kind") or "")
    status = share.get("status")
    closed = bool(share.get("closed"))
    if kind not in RATIO_WORDS or status in (None, STATUS_NONE):
        return ""
    if status == STATUS_UNMEASURED:
        return str(translate(UNMEASURED_WORDS[kind]))
    late = float(share.get("late_cp") or 0) >= 0.5  # des points d'avant le dernier relevé, pas encore inscrits
    lag = lag_text(share.get("lag_minutes"), translate)
    if status == STATUS_PENDING:
        if dated and control_units and not closed:
            words = (
                N_("ce relevé ne compte pas encore tes points de contrôle (le jeu met jusqu'à {0} à les inscrire)")
                if late
                else N_("tes points de contrôle ont été gagnés après ce relevé")
            )
            return str(translate(words)).format(lag)
        if late:
            words = PENDING_LATE_CLOSED_CONTROL_WORDS if closed else PENDING_LATE_CONTROL_WORDS
            if not control_units:
                words = PENDING_LATE_CLOSED_WORDS if closed else PENDING_LATE_WORDS
            return str(translate(words)).format(lag)
        return str(
            translate(PENDING_CLOSED_WORDS if closed else PENDING_CONTROL_WORDS if control_units else PENDING_WORDS)
        )
    counted, system = float(share.get("counted_cp") or 0), float(share.get("system_cp") or 0)
    form = _form(translate)
    # un compteur relevé à 0 : tes points le dépassent
    ratio = share_pct(counted / system, str(status), form) if system > 0 else "> 100" + _percent(form)
    ratios = RATIO_CONTROL_WORDS if control_units else RATIO_WORDS
    parts = [str(translate(ratios[kind])).format(ratio, _num(counted, form), _num(system, form))]
    if status == STATUS_OVER:
        parts.append(over_text(share, translate))
    if float(share.get("pending_cp") or 0) >= 0.5:
        if dated and control_units and not closed:
            words = (
                N_("≈ {0} PC de plus que ce relevé ne compte pas encore (le jeu met jusqu'à {1} à les inscrire)")
                if late
                else N_("≈ {0} PC de plus après ce relevé, pas encore comptés")
            )
        elif late:
            words = (
                (LATER_LATE_CLOSED_CONTROL_WORDS if closed else LATER_LATE_CONTROL_WORDS)
                if control_units
                else (LATER_LATE_CLOSED_WORDS if closed else LATER_LATE_WORDS)
            )
        else:
            words = (
                (LATER_CLOSED_CONTROL_WORDS if closed else LATER_CONTROL_WORDS)
                if control_units
                else (LATER_CLOSED_WORDS if closed else LATER_WORDS)
            )
        parts.append(str(translate(words)).format(_num(share.get("pending_cp"), form), lag))
    if share.get("estimated"):
        parts.append(str(translate(ESTIMATED_START_WORDS)))
    return str(translate(JOIN_WORDS)).join(parts)


def _focus_names(share: Mapping[str, Any], translate: Any) -> str:
    return ", ".join(
        focus_name(power, translate, mark=True) for power in share.get("beneficiaries") or [share.get("power")]
    )


def over_text(share: Mapping[str, Any], translate: Any = _same) -> str:
    """Pourquoi ta part passe 100 %, les causes qui restent une fois retirés l'avantage d'escadron et la cible
    Powerplay de ta puissance relevée : le relevé EDDN plus ancien que tes actions, et en déstabilisation cette cible
    non relevée (nommée, `powerplay.focus_name` et son viseur, jour par jour quand les compteurs la proposent,
    « peut-être » quand leur preuve n'est que probable ; sans objet si elle l'était pour tous tes gains), en
    renforcement et en acquisition un taux des règles non mesuré gain par gain."""
    kind = str(share.get("kind") or "")
    proposed = [str(day) for day in share.get("focus_proposed") or []]
    target = _focus_names(share, translate)
    form = _form(translate)

    def day_text(day: str) -> str:
        if form.source:
            return f"{day[8:10]}/{day[5:7]}"
        try:
            return form.day_month(datetime.strptime(day[:10], "%Y-%m-%d"))
        except ValueError:
            return day

    if kind == "undermining" and proposed:
        weak = {str(day) for day in share.get("focus_probable") or []}
        explanations = []
        for power, found in grouped_days(proposed, share.get("focus_powers") or {}, share.get("power")).items():
            owner = focus_name(power, translate, mark=True)
            shown, maybe = (
                ", ".join(day_text(day) for day in found if (day in weak) == probable) for probable in (False, True)
            )
            if shown and maybe:
                explanations.append(str(translate(OVER_MIXED_WORDS)).format(shown, maybe, owner))
            else:
                words = OVER_PROBABLE_WORDS if maybe else OVER_PROPOSED_WORDS
                explanations.append(str(translate(words)).format(maybe or shown, owner))
        return " ".join(explanations)
    if kind == "undermining" and share.get("focus_all"):
        return str(translate(OVER_LATE_WORDS))
    return str(translate(OVER_WORDS.get(kind, OVER_LATE_WORDS))).format(target)


def part_text(
    share: Mapping[str, Any], translate: Any = _same, *, control_units: bool = False, dated: bool = False
) -> str:
    """Format one component of a period’s control-point share."""
    text = (
        share_text(share, translate, control_units=True, dated=dated) if control_units else share_text(share, translate)
    )
    if text and share.get("status") in (STATUS_OK, STATUS_OVER):
        return str(translate(PART_WORDS)).format(text)
    return text


def estimate_text(share: Mapping[str, Any], translate: Any = _same) -> str:
    """« estimation : chaque gain ÷ 4,6 mérites par point, à l'entier inférieur (mesuré) ; ÷ 5,06 depuis ton entrée
    dans l'escadron (…) » en déstabilisation, « estimation : 2,6 mérites par point, 4,0 sous le plancher (Emergency
    Defence) » en renforcement gagné sous le plancher : les taux des règles qui font des mérites des points, tels qu'ils
    sont appliqués (`gain_points`), avantage d'escadron et cible Powerplay de ta puissance relevée compris."""
    rate = share.get("rate")
    if not rate:
        return ""
    form = _form(translate)
    undermining = share.get("kind") == "undermining"
    if undermining:
        text = str(translate(ESTIMATE_UNDERMINING_WORDS)).format(rate_text(float(rate), form))
    elif share.get("emergency_rate"):
        text = str(translate(ESTIMATE_EMERGENCY_WORDS)).format(
            rate_text(float(rate), form), rate_text(float(share["emergency_rate"]), form)
        )
    else:
        text = str(translate(ESTIMATE_WORDS)).format(rate_text(float(rate), form))
    parts = [text]
    if share.get("squadron_rate"):
        if undermining:
            squadron = rate_text(float(share["squadron_rate"]), form)
            parts.append(str(translate(ESTIMATE_SQUADRON_WORDS)).format(squadron))
        else:
            factor = 1.0 + float(share.get("squadron") or 0.0)
            parts.append(str(translate(ESTIMATE_SQUADRON_FACTOR_WORDS)).format(rate_text(factor, form)))
    if undermining and share.get("focus_rate"):
        parts.append(
            str(translate(ESTIMATE_FOCUS_WORDS)).format(
                rate_text(float(share["focus_rate"]), form), _focus_names(share, translate)
            )
        )
    return str(translate(JOIN_WORDS)).join(parts)


def total_text(total: Mapping[str, Any], translate: Any = _same, *, control_units: bool = False) -> str:
    """Format cumulative contributions over the selected period."""
    kind = str(total.get("kind") or "")
    if kind not in TOTAL_WORDS or not total.get("merits"):
        return ""
    ratio = total.get("share")
    form = _form(translate)
    if ratio is None:
        if total.get("system_cp") is None:
            words = TOTAL_UNMEASURED_CONTROL_WORDS if control_units else TOTAL_UNMEASURED_WORDS
        else:
            if total.get("closed"):
                words = TOTAL_PENDING_CLOSED_CONTROL_WORDS if control_units else TOTAL_PENDING_CLOSED_WORDS
            else:
                words = TOTAL_PENDING_CONTROL_WORDS if control_units else TOTAL_PENDING_WORDS
        return str(translate(words[kind])).format(_num(total.get("cp"), form))
    words = TOTAL_CONTROL_WORDS if control_units else TOTAL_WORDS
    text = str(translate(words[kind])).format(_num(total.get("cp"), form), _pct(float(ratio), form))
    if float(total.get("unmeasured_cp") or 0) >= 0.5:
        words = TOTAL_UNMEASURED_PART_CONTROL_WORDS if control_units else TOTAL_UNMEASURED_PART_WORDS
        text += str(translate(JOIN_WORDS)) + str(translate(words)).format(_num(total["unmeasured_cp"], form))
    if total.get("over"):
        target = _focus_names(total, translate)
        text += str(translate(JOIN_WORDS)) + str(translate(OVER_SYSTEMS_WORDS[kind])).format(total["over"], target)
    return text


def faction_work(entries: Iterable[Mapping[str, Any]], since: datetime | None = None) -> dict[str, int]:
    """Ce que tu as fait pour la faction suivie (les champs de `contribution.FactionWork`), additionné depuis
    `since` : l'encadré de la fiche le dit depuis le tick."""
    out = dict.fromkeys(FACTION_FIELDS, 0)
    for entry in entries:
        moment = entry.get("at")
        at = moment if isinstance(moment, datetime) else parse_timestamp(str(moment))
        name = str(entry.get("field") or "")
        if name in out and (since is None or at >= since):
            out[name] += int(entry.get("amount") or 0)
    return out
