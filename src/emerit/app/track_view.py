# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Suivi Powerplay d'un système, pour l'affichage (29 septembre 2026), sans Qt.

L'encadré « Où en est ce système », la jauge du jeu, les courbes de la fiche (renforcement et déstabilisation du cycle,
position dans la bande, repères BGS sur l'influence) et tes parts dans l'écran Bilan et l'écran Ici, lus dans la fiche
de `emerit.strategy` (`detail`, `system_gauge`) et le bilan de `emerit.contribution`. Aucun chiffre n'est recalculé
ici : marge, projection, rythme et érosion viennent de la lecture de l'écran Stratégie (`strategy.reading`), tes points
et ta part de `emerit.tracking` (une estimation : tes mérites, gain par gain, ÷ les mérites par point des règles). Les
couleurs sont des noms de la palette (`emerit.app.theme`), jamais des valeurs.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from emerit import focus, i18n, share, terms, tracking
from emerit.i18n import N_, tr
from emerit.powerplay import POWERPLAY_STATES, cycle_id, focus_name, iso_utc, parse_timestamp, power_words
from emerit.rules import ControlRules

CONTROLLED = ("Exploited", "Fortified", "Stronghold")
ORDER = ("Unoccupied", *CONTROLLED)  # du plus bas au plus haut : le sens d'un changement d'état
# la courbe du cycle suit le cycle en cours quand il fait moins que cette part du plus haut des 14 jours : sinon, en
# début de cycle, un pic du cycle d'avant l'écrase sur 3 px (relecture du 29/09/2026) ; et le cadre garde cette marge
FOCUS_SHARE = 0.3
FOCUS_HEADROOM = 1.25

BOX_TITLE = N_("Où en est ce système")
STATE_TITLE = N_("▼ État du système : {0}")
STATE_UNKNOWN = N_("inconnu")
STATE_DATE = N_("Dernier relevé : {0} UTC · {1}")
STATE_DATE_UNKNOWN = N_("Date du relevé inconnue")
STATE_SOURCE = N_("source : {0}")
STATE_SOURCE_UNKNOWN = N_("source non renseignée")
STATE_JOURNALS = N_("journaux")
STATE_OLD_CYCLE = N_("relevé d'un cycle précédent")
BAND_TITLE = N_("Progression du cycle actuel — bande {0}")
BAND_UNAVAILABLE = N_("Progression du cycle indisponible ; le dernier état reçu reste indiqué.")
BAND_INCOMPLETE = N_("Position {0} · compteurs incomplets, détail indisponible")
BAND_NO_BASIS = N_("Position {0} · aucune référence pour l'érosion")
ACQUISITION_SEPARATE = N_("Pas de bande de contrôle : la course d'acquisition est suivie séparément.")
MARK_READING = N_("Progression au relevé : {0}")
MARK_ESTIMATE = N_("Estimation depuis le relevé : {0}")
MARK_TICK = N_("Projection au tick : {0}")
MARK_START = N_("Début du cycle reconstitué : {0}")
BOX_HELP = N_(
    "Les chiffres reçus pour ce système : compteurs de points de contrôle (PC) du cycle (renforcement, déstabilisation"
    " réelle, érosion du tick à part), position dans la bande, projection au tick au rythme de la fenêtre choisie (qui"
    " finit au dernier relevé), ou du cycle quand ce relevé suit le tick de moins que la fenêtre. Ta part est une"
    " estimation : tes mérites datés, lus dans tes journaux, convertis en points gain par gain avec les mérites par"
    " point des règles (en déstabilisation, la partie entière de chaque gain ÷ {0}, mesuré). L'avantage d'escadron,"
    " depuis ton entrée relevée dans tes journaux, et la {1} que tu as relevée en sont retirés : ils majorent tes"
    " mérites, pas les points."
)
CYCLE_WORDS = N_("Cycle {0} · tick le {1} UTC, dans {2} · dernier relevé {3}")
COUNTERS_WORDS = N_("Renforcement {0} PC ({1}) · déstabilisation réelle {2} PC (les autres puissances)")
RAW_COUNTER = N_("Compteur brut de déstabilisation : {0} PC · part hors érosion inconnue")
EROSION_WORDS = N_("érosion du tick {0} PC, pas une déstabilisation")
DEFENDS_WORDS = N_("{0} défend")
DEFENDS_MINE_WORDS = N_("{0} défend : ta puissance")
NO_POWER_WORDS = N_("puissance non relayée par ce relevé")
LEAD_UNDERMINING = N_("la déstabilisation mène de {0} PC")
LEAD_REINFORCEMENT = N_("le renforcement mène de {0} PC")
LEAD_EVEN = N_("renforcement et déstabilisation à égalité")
POSITION_WORDS = N_("Écart du cycle : {0} · position {1} dans sa bande ({2}), {3}")
ABOVE_FLOOR = N_("{0} PC au-dessus du plancher")
BELOW_FLOOR = N_("{0} PC sous le plancher")
AT_MOST = N_("au plus {0}")  # une progression écrite au plus bas, sans relevé pour la recalculer : un majorant
DECODED_NOTE = N_("progression écrite « enroulée » par le jeu sous le plancher, décodée")
RECOMPUTED_NOTE = N_(
    "progression écrite au plus bas que le jeu écrive ({0}) : la vraie continue dessous, recalculée depuis les"
    " compteurs du cycle"
)
BOUND_NOTE = N_(
    "progression écrite au plus bas que le jeu écrive ({0}), sans relevé du cycle pour la recalculer : la vraie est au"
    " plus celle-là"
)
TICK_WORDS = N_("Au tick, au rythme {0} ({1}) : marge {2} PC, position {3} → {4}")
PACE_WINDOW = N_("des {0}")
PACE_CYCLE = N_("du cycle")
PACE_UNDERMINING = N_("déstabilisation nette {0} PC/h")
PACE_REINFORCEMENT = N_("renforcement net {0} PC/h")
PACE_NONE = N_("Rythme inconnu, trop peu de temps depuis le tick PP")
PACE_INCOMPLETE = N_("Rythme inconnu, relevé incomplet")
PACE_NO_BASIS = N_("Rythme inconnu, aucune référence pour l'érosion")
OUTCOME_UNOCCUPIED = N_("redevient inoccupé")
OUTCOME_FALL = N_("descend en {0}")
OUTCOME_RISE = N_("monte en {0}")
OUTCOME_HOLD = N_("reste {0}")
OUTCOME_HQ = N_("capitale de sa puissance : ne se renforce ni ne se déstabilise")
YOU_WORDS = N_("Toi : {0} · {1}")
COMPARISON_WORDS = N_("Comparaison avec le relevé du {0} UTC · {1}")
YOU_NONE_WORDS = N_("Toi : aucun mérite ici depuis le tick ; les tiens y compteraient en {0}")
FACTION_WORDS = N_("{0} ici depuis le tick : {1}")
FACTION_NONE_WORDS = N_("{0} : rien fait pour elle ici depuis le tick")
RACE_WORDS = N_("Course d'acquisition : {0} · conflit à {1} PC, acquisition à {2} PC")
RACE_ENTRY = N_("{0} {1} PC ({2} du seuil)")
RACE_EMPTY = N_("aucune puissance en course")
RACE_LEAD = N_("Au tick : {0} l'emporte si l'avance tient (le plus haut score au-delà du seuil)")
RACE_NONE = N_("Au tick : personne n'a encore atteint le seuil d'acquisition")
RACE_STALE = N_("Aucun relevé de la course ce cycle : au dernier ({0}, {1}), {2}")
STALE_WORDS = N_("Aucun relevé de ce cycle : le dernier date {0} ({1}), position {2} dans sa bande")
CYCLES_AGO_ONE = N_("cycle précédent")
CYCLES_AGO = N_("il y a {0} cycles")
NO_READING_WORDS = N_("Aucun relevé Powerplay de ce système")
UNOCCUPIED_WORDS = N_("Système inoccupé, aucune course relevée")
AGO_WORDS = N_("il y a {0}")
# les côtés d'un compteur (renfort, sape, acquisition) sont des effets Powerplay : `side_word`, un terme du jeu
SIDES = frozenset({"reinforcement", "undermining", "acquisition"})


def side_word(side: str) -> str:
    """Le côté d'un compteur, par la forme courte du terme de son effet (« renforcement », « déstabilisation »,
    « Reinforcement »)."""
    return terms.term("effect", side, short=True)


DURATION_MINUTES = N_("{0} min")
DURATION_HOURS = N_("{0} h")
DURATION_DAYS = N_("{0} j")
DURATION_DAYS_HOURS = N_("{0} j {1} h")
DURATION_HOURS_MINUTES = N_("{0} h {1}")  # « 1 h 43 » : l'âge d'un relevé récent, à la minute
# en dessous, l'âge d'un relevé se dit à la minute (`age_fine`) ; au-delà, à l'heure : le seuil de `tracking`, que le
# document de la fiche applique aussi
FINE_AGE_HOURS = tracking.FINE_AGE_HOURS

# les compteurs estimés en direct (30 septembre 2026, `tracking.live_estimate`) : le dernier relevé plus tes points
# qu'il ne compte pas encore, dits « au moins » ; un affichage, jamais un jugement
LIVE_WORDS = N_("En direct, estimé : {0}")
LIVE_COUNTER = {
    "undermining": N_("déstabilisation réelle au moins {0} PC ({1})"),
    "reinforcement": N_("renforcement au moins {0} PC ({1})"),
    "acquisition": N_("points de ta puissance au moins {0} PC ({1})"),
}
LIVE_FROM_TODAY = N_("relevé de {0}")
LIVE_FROM_DAY = N_("relevé du {0} à {1}")
LIVE_DETAIL = N_("{0} : {1}, plus tes {2} points depuis")
LIVE_DETAIL_ONE = N_("{0} : {1}, plus ton point gagné depuis")
LIVE_SINCE_TICK = N_("tes {0} points depuis le tick, aucun relevé de ce cycle")
LIVE_SINCE_TICK_ONE = N_("ton point gagné depuis le tick, aucun relevé de ce cycle")
# un relevé en retard sur tes gains (le jeu inscrit tes points au compteur avec retard) : l'estimation part d'un
# relevé d'avant eux, ou du tick, et le texte dit que le dernier relevé ne les compte pas encore ; {0} : le détail
# d'avant, {1} : « relevé de 21:55 », {2} : son compteur
LIVE_TICK = N_("tes {0} points depuis le tick")
LIVE_TICK_ONE = N_("ton point gagné depuis le tick")
LIVE_LATE = N_("{0} ; le {1} ne les compte pas encore")
LIVE_LATE_ONE = N_("{0} ; le {1} ne le compte pas encore")
LIVE_LATE_PART = N_("{0} ; le {1} ({2}) ne les compte pas encore tous")
# le manque dépasse ce que le retard du compteur explique : seuls tes points du délai d'avant le relevé s'y ajoutent
LIVE_DETAIL_SINCE = N_("{0} : {1}, plus tes {2} points gagnés depuis {3}, qu'il ne compte pas encore")
LIVE_DETAIL_SINCE_ONE = N_("{0} : {1}, plus ton point gagné depuis {3}, qu'il ne compte pas encore")
CLOCK_DAY = N_("{0} à {1}")  # « 28/09 à 20:50 » : une heure qui n'est pas d'aujourd'hui
LIVE_POSITION = N_("position estimée {0} dans sa bande ({1} au relevé)")
# le retard du compteur (`ControlRules.counter_lag_minutes`, mesuré) : tant que ton dernier gain est plus jeune, un
# relevé frais ne le montrerait pas, et l'écran dit seulement que tes points ne sont pas encore inscrits ; passé ce
# délai, le conseil de provoquer un relevé ; {0} : l'âge de ton dernier gain, {1} : le retard
LIVE_LAG = N_(
    "dernier gain {0} : le jeu met jusqu'à {1} à inscrire tes points, un relevé pris plus tôt ne les montre pas"
)
LIVE_ADVICE = N_(
    "{0} ; ce délai est passé : recharge la partie sur place (menu principal, puis Continuer) pour un relevé frais"
)
# tu n'es pas dans le système : recharger la partie ne relèverait rien d'ici
LIVE_ADVICE_AWAY = N_(
    "{0} ; ce délai est passé : un relevé plus récent peut arriver par EDDN ou Spansh, ou lors de ta prochaine arrivée"
    " dans le système ; un relevé communautaire plus récent peut ne pas encore être disponible"
)
LIVE_HELP = N_(
    "Estimation en direct : le jeu n'écrit les compteurs d'un système qu'à l'arrivée (saut, saut de carrier,"
    " chargement de la partie). Rester sur place ne produit pas à lui seul un nouveau relevé dans tes journaux ;"
    " EDDN ou Spansh peuvent en fournir un plus récent, mais ce n'est pas garanti même si le panneau du jeu a évolué."
    " Le jeu inscrit en plus tes points au compteur avec retard, jusqu'à"
    " {0} (mesuré) : un relevé pris plus tôt après un gain ne le contient pas. Emerit ajoute donc au dernier relevé"
    " tes propres points qu'il ne compte pas encore : ceux gagnés depuis, et ceux gagnés dans ce délai avant lui"
    " quand les relevés du cycle montrent qu'ils n'y sont pas (tes mérites datés, convertis gain par gain : au point"
    " près en déstabilisation, au taux des règles, dit « ≈ », en renforcement et en acquisition). « Au moins » : ce que"
    " les autres joueurs ont fait depuis ce relevé reste inconnu, et la position estimée ne compte que tes points."
    " L'heure du relevé est ton heure locale. Les cartes de l'écran Stratégie, les alertes Discord et la projection au"
    " tick restent sur les seuls relevés : l'estimation n'y entre pas."
)
# en sape, le point près suppose la cible Powerplay de ta puissance relevée ; {0} : son nom
LIVE_FOCUS_HELP = N_(
    "En déstabilisation, « au point près » ne vaut que les jours où la {0} est relevée (la case de l'encadré des"
    " jours) : non relevée, son bonus majore tes mérites sans majorer les points, et l'estimation dépasse le compteur."
)
LIVE_FOCUS_PROPOSED = N_(
    "Les compteurs la proposent le {0} : tant que tu ne l'as pas confirmée, tes points de ce jour sont estimés trop"
    " haut."
)

# les courbes de la fiche
COUNTER_TITLE = N_("Renforcement et déstabilisation du cycle, en points de contrôle (remis à zéro à chaque tick)")
RACE_TITLE = N_("Course d'acquisition du cycle, en points par puissance (remise à zéro à chaque tick)")
COUNTER_EMPTY = N_("aucun relevé de renforcement ni de déstabilisation sur 14 jours")
RACE_EMPTY_CHART = N_("aucune course d'acquisition relevée sur 14 jours")
REINFORCEMENT_LEGEND = N_("Renforcement ({0} défend)")
UNDERMINING_LEGEND = N_("Déstabilisation réelle (les autres puissances)")
EROSION_LEGEND = N_("Érosion du tick (pas une déstabilisation)")
MINE_LEGEND = N_("Toi : {0} (estimée, {1} mérites par point)")
RACE_MINE_LEGEND = N_("{0} : ta puissance")
END_REINFORCEMENT = N_("renforcement {0}")
END_UNDERMINING = N_("déstabilisation {0}")
END_EROSION = N_("érosion {0}")
END_MINE = N_("toi ≈ {0}")
END_PAST_CYCLE = N_("{0} (cycle {1})")
FOCUS_NOTE = N_("↑ cycle {0} : {1}")
FOCUS_TIP = N_(
    "L'axe suit le cycle en cours ; les cycles d'avant, plus hauts, sortent du cadre et leur valeur se dit en haut."
)
GAP_TIP = N_("En pointillé, du tick au premier relevé : le chemin n'est pas relevé.")
# le bout d'un compteur estimé en direct : un seul libellé par compteur, celui de l'estimation
END_LIVE = {"reinforcement": N_("renforcement au moins {0}"), "undermining": N_("déstabilisation au moins {0}")}
LIVE_LEGEND = {
    "reinforcement": N_("Renforcement en direct, estimé (dernier relevé + tes points depuis)"),
    "undermining": N_("Déstabilisation en direct, estimée (dernier relevé + tes points depuis)"),
}
LIVE_TIP = N_(
    "En pointillé au bout d'un compteur : l'estimation en direct, le dernier relevé plus tes points gagnés depuis,"
    " « au moins » (ce que les autres joueurs ont fait depuis ce relevé reste inconnu)."
)
END_POSITION_LIVE = N_("{0} · estimée {1}")
POSITION_LIVE_TIP = N_(
    "« estimée » : la position du dernier relevé, plus ton renforcement et moins ta déstabilisation gagnés depuis ; la"
    " projection au tick part du relevé, pas de l'estimation."
)
CONFLICT_LINE = N_("conflit : {0} PC")
ACQUISITION_LINE = N_("acquisition : {0} PC")
PROGRESS_TITLE = N_("Position dans la bande d'état, en % de la bande (14 jours)")
PROGRESS_EMPTY = N_("aucun relevé Powerplay sur 14 jours")
POSITION_LEGEND = N_("Position ({0})")
OLD_POSITION_LEGEND = N_("Position en {0} (bande de {1}), {2}")
PROJECTION_LEGEND = N_("Projection au tick, au rythme {0}")
END_PROJECTION = N_("au tick {0}")
FLOOR_LINE = N_("plancher : sous 0 %, le système tombe au tick ({0})")
NEXT_LINE = N_("cran suivant : {0}")
TOP_LINE = N_("haut de la bande")
CHANGE_RISE = N_("monte en {0} ↑")
CHANGE_FALL = N_("descend en {0} ↓")
CHANGE_UNOCCUPIED = N_("redevient inoccupé ↓")
CHANGE_POWER = N_("passe à {0}")
DECODED_TIP = N_("{0} relevé(s) sous le plancher écrit(s) « enroulé(s) » par le jeu, décodé(s)")
RECOMPUTED_TIP = N_(
    "{0} relevé(s) écrit(s) au plus bas que le jeu écrive, recalculé(s) depuis les compteurs : la progression continue"
    " sous cette borne"
)
CLAMPED_TIP = N_("{0} relevé(s) au plus bas sans relevé du cycle pour le(s) recalculer : un majorant")
UNREADABLE_TIP = N_("{0} relevé(s) illisible(s) écarté(s)")
MARKERS_LEGEND = N_("tes actions pour {0}")
MARKER_WORDS = N_("{0} UTC · {1}")
COUNTER_TIP = N_(
    "Les compteurs du cycle relayés par EDDN, remis à zéro au tick : le renforcement du camp qui défend, la"
    " déstabilisation réelle des autres puissances (le compteur du jeu moins l'érosion du tick, inscrite d'un bloc au"
    " tick, en marche grise) et ta part en tirets, cumulée depuis le tick à partir de tes mérites datés : une"
    " estimation."
)
PROGRESS_TIP = N_(
    "Où le système se tient dans la bande de son état : 0 % au plancher, 100 % au cran suivant. Sous 0 % au tick, il"
    " tombe d'un cran. En pointillé, la position projetée au tick au rythme de la fenêtre choisie ; hors du cadre, sa"
    " valeur se dit au bord. Une période dans un autre état se trace en trait fin, en % de sa propre bande."
)

# écran Bilan : la colonne « Ta part »
SHARE_COLUMN = N_("Ta part")
SHARE_CELL = {
    "undermining": N_("{0} de la déstabilisation"),
    "reinforcement": N_("{0} du renforcement"),
    "acquisition": N_("{0} de ta puissance"),
}
SHARE_CELL_UNMEASURED = {
    "undermining": N_("déstabilisation non relevée"),
    "reinforcement": N_("renforcement non relevé"),
    "acquisition": N_("course non relevée"),
}
SHARE_CELL_PENDING = {
    "undermining": N_("déstabilisation : après le dernier relevé"),
    "reinforcement": N_("renforcement : après le dernier relevé"),
    "acquisition": N_("acquisition : après le dernier relevé"),
}
# le dernier relevé suit tes gains de moins que le retard du compteur et ne les compte pas encore (`Share.late_cp`)
SHARE_CELL_LATE = {
    "undermining": N_("déstabilisation : pas encore inscrite au relevé"),
    "reinforcement": N_("renforcement : pas encore inscrit au relevé"),
    "acquisition": N_("acquisition : pas encore inscrite au relevé"),
}
SHARE_CELL_CLOSED = {
    "undermining": N_("déstabilisation : aucun relevé après toi"),
    "reinforcement": N_("renforcement : aucun relevé après toi"),
    "acquisition": N_("acquisition : aucun relevé après toi"),
}
SHARE_CELL_OVER = N_("{0} ⚠ au-delà du compteur relevé")
# au-delà de 100 % en sape, les compteurs proposent la cible Powerplay de ta puissance des jours que tu n'as pas
# relevés (D185) ; {2} : son nom, avec son viseur (« ⌖ cible Powerplay d'Arissa Lavigny-Duval »)
SHARE_CELL_PROPOSED = N_("{0} ⚠ {2} proposée le {1}")
SHARE_CELL_LATER = N_("{0}, ≈ {1} PC pas encore relevés")
# {0} : le nom de la cible, avec son viseur ; {1} : sa case dans la fiche ; {2} : le retard du compteur
SHARE_COLUMN_HELP = N_(
    "Ta part du compteur du système sur la période : tes points de contrôle (PC) estimés que son dernier relevé EDDN"
    " compte ÷ ce que le"
    " compteur a gagné sur la même période (le jeu met jusqu'à {2} à inscrire tes points : ceux d'après le relevé, ou"
    " de juste avant lui, sont dits à part). Une estimation, d'après tes mérites, l'avantage d'escadron (depuis ton"
    " entrée) et la {0} que tu as relevée retirés : ils majorent tes mérites, pas les points. Au-delà de 100 %, le"
    " relevé EDDN est plus ancien que tes actions, ou, en déstabilisation, cette cible n'est pas relevée ce jour-là (la"
    " case « {1} » de la fiche du système, que les compteurs proposent quand ils la montrent)."
)
HERE_SHARE_CYCLE = N_("ta part du cycle ici, estimée : {0}")
HERE_SHARE_PERIOD = N_("ta part ici sur la période, estimée : {0}")


# --- nombres ---------------------------------------------------------------------------------------------------------


def num(value: float | int | None) -> str:
    """Group an integer in the interface language, keeping the unknown sentinel."""
    return i18n.interface().num(value)


def signed(value: float | None) -> str:
    """« +27 605 », « −61 944 », « 0 »."""
    if value is None:
        return "?"
    rounded = int(round(float(value)))
    return ("+" if rounded > 0 else "−" if rounded < 0 else "") + num(abs(rounded))


def pct(fraction: float | None, digits: int = 1, *, sign: bool = False) -> str:
    """Localize a percentage while retaining precision and the sign after rounding."""
    if fraction is None:
        return "?"
    value = float(fraction) * 100
    lang = i18n.interface()
    text = lang.decimal(abs(value), digits) + (" %" if lang.source else "%")
    if round(value, digits) == 0:
        return text
    prefix = "−" if value < 0 else ("+" if sign else "")
    return prefix + text


def duration(hours: float, *, lang: i18n.Lang | None = None) -> str:
    """« 45 min », « 6 h », « 2 j 14 h » (traduit) ; l'arrondi se fait avant le découpage, comme `strategy._hours`."""
    translate = tr if lang is None else lang.tr
    minutes = round(max(float(hours), 0.0) * 60)
    if minutes < 60:
        return translate(DURATION_MINUTES).format(minutes)
    whole = round(float(hours))
    if whole < 48:
        return translate(DURATION_HOURS).format(whole)
    days, rest = divmod(whole, 24)
    return translate(DURATION_DAYS_HOURS).format(days, rest) if rest else translate(DURATION_DAYS).format(days)


def age(hours: float) -> str:
    """« il y a 45 min », « il y a 6 h », « il y a 33 j » : l'âge d'un relevé, arrondi comme la fiche
    (`strategy._age` : en jours entiers dès 48 h), traduit."""
    minutes = round(max(float(hours), 0.0) * 60)
    if minutes < 60:
        return tr(AGO_WORDS).format(tr(DURATION_MINUTES).format(minutes))
    if round(float(hours)) < 48:
        return tr(AGO_WORDS).format(tr(DURATION_HOURS).format(round(float(hours))))
    return tr(AGO_WORDS).format(tr(DURATION_DAYS).format(round(float(hours) / 24)))


def age_fine(hours: float) -> str:
    """« il y a 45 min », « il y a 1 h 43 », « il y a 6 h » : l'âge du dernier relevé, à la minute sous
    `FINE_AGE_HOURS` (tu le compares au panneau du jeu, et l'estimation en direct se juge à l'heure près) ; au-delà,
    comme `age`. Le découpage de `tracking.fine_age`, que le document de la fiche applique aussi."""
    parts = tracking.fine_age(hours)
    if parts is None:
        return age(hours)
    whole, rest = parts
    text = tr(DURATION_HOURS_MINUTES).format(whole, f"{rest:02d}") if rest else tr(DURATION_HOURS).format(whole)
    return tr(AGO_WORDS).format(text)


def cycles_ago(observed: datetime | None, current: int | None) -> str:
    """« cycle précédent », « il y a 5 cycles » : de combien de cycles date un relevé."""
    if observed is None or current is None:
        return tr(CYCLES_AGO_ONE)
    gap = int(current) - cycle_id(observed)
    return tr(CYCLES_AGO_ONE) if gap <= 1 else tr(CYCLES_AGO).format(gap)


def _parse(stamp: Any) -> datetime | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return parse_timestamp(stamp)
    except ValueError:
        return None


def _paint(text: str, color: str | None, *, bold: bool = True) -> str:
    """Un chiffre du texte riche : gras, à la couleur de sa courbe ou de son segment de jauge quand elle est donnée."""
    body = f"<b>{html.escape(text, quote=False)}</b>" if bold else html.escape(text, quote=False)
    return f"<span style='color:{color}'>{body}</span>" if color else body


# --- ce qui arrive au tick ------------------------------------------------------------------------------------------


def tick_outcome(
    track: Mapping[str, Any],
    end: float | None,
    *,
    hq: bool = False,
    mine: bool | None = None,
    lang: str | None = None,
) -> tuple[str, str]:
    """(mot, ton) de ce qui arrive au tick à une position projetée `end` (fraction de la bande), avec la règle des
    tableaux de l'écran Stratégie : sous 0, le système descend d'un cran (l'état d'en dessous, lu dans les règles) ;
    à 100 % ou plus, il monte d'un cran quand il y en a un ; sinon il reste. Le ton (« danger », « ok », « warn »,
    « muted ») suit ton camp : un système de ta puissance qui tombe est un danger, celui d'une autre une bonne
    nouvelle (`mine` False) ; sans ta puissance connue (None), tomber est un danger et monter une bonne nouvelle."""
    if hq:
        return tr(OUTCOME_HQ), "muted"
    state = track.get("state")
    if end is None:
        return "", "muted"
    if end < 0:
        lower = track.get("lower_state")
        tone = "ok" if mine is False else "danger"
        if lower == "Unoccupied" or not lower:
            return tr(OUTCOME_UNOCCUPIED), tone
        return tr(OUTCOME_FALL).format(terms.term("pp_state", lower, lang)), tone
    upper = track.get("upper_state")
    if end >= 1 and upper:
        return tr(OUTCOME_RISE).format(terms.term("pp_state", upper, lang)), "warn" if mine is False else "ok"
    return tr(OUTCOME_HOLD).format(terms.term("pp_state", state, lang)), "muted"


def _mine(defender: str | None, my_power: str | None) -> bool | None:
    """Le système est-il à ta puissance ? None quand ta puissance n'est pas connue."""
    if not my_power:
        return None
    return bool(defender) and defender == my_power


def pace_text(reading: Mapping[str, Any]) -> str:
    """Describe the hourly pace and its observation window."""
    pace = float(reading.get("pace") or 0.0)
    words = PACE_UNDERMINING if pace > 0 else PACE_REINFORCEMENT
    return tr(words).format(num(abs(pace)))


def pace_source_text(reading: Mapping[str, Any]) -> str:
    """« des 24 h » (la fenêtre choisie) ou « du cycle » (faute de relevé dans la fenêtre)."""
    source = str(reading.get("pace_source") or "")
    return tr(PACE_CYCLE) if source == "cycle" or not source else tr(PACE_WINDOW).format(source)


def _position(fraction: float | None, bound: bool) -> str:
    """« −1,4 % », « au plus −16,2 % » quand la progression est un majorant."""
    text = pct(fraction)
    return tr(AT_MOST).format(text) if bound else text


# --- les compteurs estimés en direct ---------------------------------------------------------------------------------


def _clock(moment: datetime, now: datetime | None) -> str:
    """Format an observation time for the current display context."""
    local = moment.astimezone()
    if now is not None and local.date() == now.astimezone().date():
        return f"{local:%H:%M}"
    return tr(CLOCK_DAY).format(i18n.interface().day_month(local), f"{local:%H:%M}")


def _reading_clock(observed: datetime, now: datetime | None) -> str:
    """Include the day when the reading falls outside the current local day."""
    local = observed.astimezone()
    if now is not None and local.date() == now.astimezone().date():
        return tr(LIVE_FROM_TODAY).format(f"{local:%H:%M}")
    return tr(LIVE_FROM_DAY).format(i18n.interface().day_month(local), f"{local:%H:%M}")


def _live_detail(
    entry: Mapping[str, Any], observed: datetime | None, now: datetime | None, started: datetime | None, mark: str
) -> str:
    """Describe the selected counter reading and any gains it has yet to reflect. Keep the mark for painting."""
    one = int(round(float(entry["added"]))) == 1
    if observed is None:
        return tr(LIVE_SINCE_TICK_ONE if one else LIVE_SINCE_TICK).format(mark)
    last = _reading_clock(observed, now)
    reading = float(entry.get("reading") or 0.0)
    base_at, since = _parse(entry.get("base_at")), _parse(entry.get("since"))
    if base_at is not None:
        base = float(entry.get("base") or 0.0)
        if started is not None and base_at <= started:
            head = tr(LIVE_TICK_ONE if one else LIVE_TICK).format(mark)
        else:
            words = LIVE_DETAIL_ONE if one else LIVE_DETAIL
            head = tr(words).format(_reading_clock(base_at, now), num(base), mark)
        if reading - base >= 0.5:  # le dernier relevé en compte une partie, ou d'autres joueurs ont agi
            return tr(LIVE_LATE_PART).format(head, last, num(reading))
        return tr(LIVE_LATE_ONE if one else LIVE_LATE).format(head, last)
    if since is not None and float(entry.get("late") or 0.0) >= 0.5:
        words = LIVE_DETAIL_SINCE_ONE if one else LIVE_DETAIL_SINCE
        return tr(words).format(last, num(reading), mark, _clock(since, now))
    return tr(LIVE_DETAIL_ONE if one else LIVE_DETAIL).format(last, num(reading), mark)


def live_tip(live: Mapping[str, Any], counters: Mapping[str, Any], my_power: str | None = None) -> str:
    """L'infobulle de l'estimation en direct : ce qu'elle est, le retard du compteur qu'elle applique, qu'aucun
    jugement ne s'en sert ; en déstabilisation, que le point près suppose la cible Powerplay de ta puissance relevée, et
    les jours où les compteurs la proposent (tes points de ces jours sont alors estimés trop haut)."""
    parts = [tr(LIVE_HELP).format(tracking.lag_text(live.get("lag_minutes"), tr))]
    if "undermining" in counters:
        proposed = [str(day) for day in live.get("focus_proposed") or []]
        owner = live.get("focus_power", my_power)
        groups = tracking.grouped_days(proposed, live.get("focus_powers") or {}, owner)
        for power, found in (groups or {owner: []}).items():
            text = tr(LIVE_FOCUS_HELP).format(focus_name(power, tr, mark=True))
            if found:
                days = focus.days_label(found, live.get("focus_probable") or [], i18n.interface())
                text += " " + tr(LIVE_FOCUS_PROPOSED).format(days)
            parts.append(text)
    return "\n\n".join(parts)


def live_view(
    data: Mapping[str, Any],
    colors: Mapping[str, str] | None = None,
    *,
    my_power: str | None = None,
    on_site: bool = True,
) -> dict[str, Any] | None:
    """Prepare observed and estimated counters, their timestamps, uncounted gains and the counter-lag caveat."""
    track = data.get("track") or {}
    live = track.get("live") or {}
    found = live.get("counters") or {}
    if not found:
        return None
    colors = colors or {}
    now = _parse(data.get("generated_at"))
    observed = _parse(live.get("observed_at"))
    started = _parse((data.get("cycle") or {}).get("started_at"))
    mine = _mine(track.get("defender") or data.get("power"), my_power)
    tones = {
        "undermining": colors.get("undermine"),
        "reinforcement": colors.get("ally" if mine else "rival"),
        "acquisition": colors.get("ally"),
    }
    counters: dict[str, dict[str, Any]] = {}
    parts: list[str] = []
    for kind in tracking.ORDER:
        entry = found.get(kind)
        if not entry:
            continue
        pending, total = float(entry["pending"]), float(entry["total"])
        # tes points que le texte ajoute au compteur dont il part : ceux que le dernier relevé ne compte pas, ou, quand
        # l'estimation part d'un relevé d'avant (`base`), tous ceux gagnés depuis lui (le compteur estimé moins le sien)
        added = total - float(entry["base"]) if entry.get("base_at") and entry.get("base") is not None else pending
        detail = _live_detail({**entry, "added": added}, observed, now, started, "\x00P\x00")
        # en sape, tes points sont mesurés au point près ; en renfort et en acquisition, au taux des règles : « ≈ »
        mine_points = num(added) if kind == "undermining" else f"≈ {num(added)}"
        detail = html.escape(detail, quote=False).replace("\x00P\x00", _paint(mine_points, colors.get("followed")))
        text = html.escape(tr(LIVE_COUNTER[kind]).format("\x00T\x00", "\x00D\x00"), quote=False)
        text = text.replace("\x00T\x00", _paint(num(total), tones[kind])).replace("\x00D\x00", detail)
        parts.append(text)
        counters[kind] = {
            "reading": entry.get("reading"),
            "pending": pending,
            "total": total,
            "late": float(entry.get("late") or 0.0),
            "text": _plain(text),
            "detail": _plain(detail),
        }
    bound = bool(live.get("bound"))
    progress = live.get("progress")
    position = ""
    if progress is not None:
        below = float(live.get("margin") or 0.0) < 0
        position = html.escape(
            tr(LIVE_POSITION).format("\x00E\x00", _position(live.get("reading_progress"), bound)), quote=False
        ).replace("\x00E\x00", _paint(_position(float(progress), bound), colors.get("danger") if below else None))
        parts.append(position)
    line = html.escape(tr(LIVE_WORDS).format("\x00"), quote=False).replace("\x00", " · ".join(parts))
    # le retard du compteur : avant lui, tes points ne sont pas encore inscrits ; après, un relevé frais les montre
    lag, gained = live.get("lag_minutes"), live.get("gain_age_minutes")
    wait = advice = ""
    if lag is not None and gained is not None:
        said = tr(LIVE_LAG).format(age_fine(float(gained) / 60.0), tracking.lag_text(float(lag), tr))
        if float(gained) > float(lag):
            advice = tr(LIVE_ADVICE if on_site else LIVE_ADVICE_AWAY).format(said)
        else:
            wait = said
    return {
        "line": line,
        "text": _plain(line),
        "advice": advice,
        "wait": wait,
        "counters": counters,
        "progress": float(progress) if progress is not None else None,
        "margin": live.get("margin"),
        "position": _plain(position),
        "bound": bound,
        "observed_at": live.get("observed_at"),
        "age_hours": live.get("age_hours"),
        "lag_minutes": lag,
        "gain_age_minutes": gained,
        "tip": live_tip(live, counters, my_power),
    }


def _advice_line(live: Mapping[str, Any], colors: Mapping[str, str]) -> str:
    """Ce que dit le retard du compteur, sur sa propre ligne : le conseil de provoquer un relevé, à la couleur
    d'avertissement, une fois le délai passé ; avant, que tes points ne sont pas encore inscrits, en gris ; vide sans
    l'un ni l'autre."""
    advice = str(live.get("advice") or "")
    if advice:
        return _paint("⚠ " + advice[:1].upper() + advice[1:], colors.get("warn"), bold=False)
    wait = str(live.get("wait") or "")
    if wait:
        return _paint(wait[:1].upper() + wait[1:], colors.get("muted"), bold=False)
    return ""


# --- l'encadré « Où en est ce système » ------------------------------------------------------------------------------


def track_box(
    data: Mapping[str, Any],
    colors: Mapping[str, str] | None = None,
    *,
    my_power: str | None = None,
    on_site: bool = True,
    lang: str | None = None,
) -> dict[str, Any]:
    """L'encadré en tête de la fiche : une ligne par sujet, en texte riche échappé — le cycle et le tick, les
    compteurs (qui défend), l'écart et la position, les compteurs estimés en direct quand le dernier relevé ne compte
    pas encore tous tes points (`live_view`, et ce que dit le retard du compteur), ce qui arrive au tick, ta part, ce
    que tu as fait pour la
    faction suivie depuis le tick. `data` : la fiche de `strategy.detail` (ou `strategy.system_gauge`, sans ta part ni
    la faction). `colors` : les couleurs de la palette par nom (`ally`, `rival`, `undermine`, `followed`, `danger`,
    `ok`, `warn`, `muted`), pour que les chiffres portent la couleur de leur courbe. `on_site` : tu es dans le système
    (le conseil de recharger la partie ne vaut que là)."""
    colors = colors or {}
    track = data.get("track") or {}
    reading = data.get("reading") or {}
    lines: list[str] = []
    tip: list[str] = []
    now = _parse(data.get("generated_at"))
    cycle = data.get("cycle") or {}
    tick = _parse(cycle.get("tick_at"))
    live = live_view(data, colors, my_power=my_power, on_site=on_site)
    live_lines = [line for line in (live["line"], _advice_line(live, colors)) if line] if live else []
    observed = _parse(data.get("observed_at"))
    if tick is not None:
        left = (tick - now).total_seconds() / 3600.0 if now is not None else None
        hours = reading.get("age_hours")
        if hours is None and now is not None and observed is not None:
            hours = (now - observed).total_seconds() / 3600.0
        said = age_fine(float(hours)) if hours is not None else "?"
        head = html.escape(
            tr(CYCLE_WORDS).format(
                cycle.get("cycle", "?"),
                f"{i18n.interface().day_month(tick)} {tick:%H:%M}",
                duration(left) if left is not None else "?",
                "\x00",
            ),
            quote=False,
        )
        # l'âge du relevé se voit quand un relevé frais montrerait tes points (le retard du compteur est passé) : en
        # gras, à la couleur d'avertissement
        old = bool(live and live["advice"])
        aged = _paint(said, colors.get("warn")) if old else html.escape(said, quote=False)
        lines.append(head.replace("\x00", aged))
    state = track.get("state") or data.get("state")
    defender = track.get("defender") or data.get("power")
    mine = _mine(defender, my_power)
    reinforce_color = colors.get("ally" if mine else "rival")
    bound = bool(reading.get("bound"))
    if state not in CONTROLLED:
        lines.extend(_race_lines(track, colors, my_power, _stale(data)))
        lines.extend(live_lines)
    elif not reading:
        lines.append(html.escape(tr(NO_READING_WORDS), quote=False))
        lines.extend(live_lines)
    elif not reading.get("current"):
        when = age(float(reading.get("age_hours") or 0))
        text = tr(STALE_WORDS).format(when, _cycles_of(data), _position(data.get("progress"), bound))
        lines.append(html.escape(text, quote=False))
        lines.extend(live_lines)  # sans relevé du cycle : au moins tes points depuis le tick
    else:
        reinforcement = data.get("reinforcement")
        undermining = reading.get("undermining")
        erosion = float(reading.get("erosion") or 0.0)
        if not defender:
            who = tr(NO_POWER_WORDS)  # un relais EDDN sans la puissance : l'état est contrôlé, jamais « inoccupé »
        else:
            who = tr(DEFENDS_MINE_WORDS if mine else DEFENDS_WORDS).format(defender)
        counters = tr(COUNTERS_WORDS).format("\x00R\x00", who, "\x00U\x00")
        counters = html.escape(counters, quote=False)
        counters = counters.replace("\x00R\x00", _paint(num(reinforcement), reinforce_color))
        counters = counters.replace("\x00U\x00", _paint(num(undermining), colors.get("undermine")))
        if erosion >= 0.5:
            counters += " · " + html.escape(tr(EROSION_WORDS).format(num(erosion)), quote=False)
        lines.append(counters)
        if undermining is None and reading.get("counter") is not None:
            lines.append(html.escape(tr(RAW_COUNTER).format(num(reading["counter"])), quote=False))
        gap = reinforcement - undermining if reinforcement is not None and undermining is not None else None
        if gap is None:
            lead = "?"
        elif abs(gap) < 0.5:
            lead = tr(LEAD_EVEN)
        elif gap < 0:
            lead = tr(LEAD_UNDERMINING).format(num(-gap))
        else:
            lead = tr(LEAD_REINFORCEMENT).format(num(gap))
        margin = float(reading.get("margin") or 0.0)
        floor = tr(ABOVE_FLOOR if margin >= 0 else BELOW_FLOOR).format(signed(margin))
        if bound:
            floor = tr(AT_MOST).format(floor)
        position = tr(POSITION_WORDS).format("\x00L\x00", "\x00P\x00", terms.term("pp_state", state, lang), "\x00F\x00")
        position = html.escape(position, quote=False)
        position = position.replace("\x00L\x00", html.escape(lead, quote=False))
        position = position.replace(
            "\x00P\x00",
            _paint(_position(data.get("progress"), bound), colors.get("danger") if margin < 0 else None),
        )
        position = position.replace("\x00F\x00", html.escape(floor, quote=False))
        lines.append(position)
        # tu as agi depuis ce relevé : les compteurs et la position estimés en direct, avant la projection au tick, qui
        # reste sur les seuls relevés
        lines.extend(live_lines)
        tip.extend(_progress_notes(track))
        if reading.get("pace") is None:
            reason = PACE_NONE
            if reading.get("incomplete"):
                reason = PACE_INCOMPLETE
            elif reading.get("erosion") is None:
                reason = PACE_NO_BASIS
            lines.append(html.escape(tr(reason), quote=False))
        else:
            band = float(reading.get("band") or 0.0) or None
            end = float(reading.get("projected") or 0.0) / band if band else None
            outcome, tone = tick_outcome(track, end, hq=bool(data.get("hq")), mine=mine, lang=lang)
            text = tr(TICK_WORDS).format(
                pace_source_text(reading), pace_text(reading), "\x00M\x00", "\x00E\x00", "\x00O\x00"
            )
            text = html.escape(text, quote=False)
            # un majorant se projette en majorant : « au plus » devant la marge et la position au tick
            projected = signed(reading.get("projected"))
            text = text.replace(
                "\x00M\x00", html.escape(tr(AT_MOST).format(projected) if bound else projected, quote=False)
            )
            text = text.replace("\x00E\x00", html.escape(_position(end, bound), quote=False))
            text = text.replace("\x00O\x00", _paint(outcome, colors.get(tone) if tone != "muted" else None))
            lines.append(text)
    you = _you_line(track, colors, observed)
    if you:
        lines.append(you)
    faction = _faction_line(data, colors)
    if faction:
        lines.append(faction)
    rate = (track.get("rates") or {}).get("undermining")
    tip.append(
        tr(BOX_HELP).format(
            tracking.rate_text(float(rate), i18n.interface()) if rate else "?", focus_name(my_power, tr, mark=True)
        )
    )
    if live:
        tip.append(live["tip"])  # ce qu'est l'estimation, et qu'aucun jugement ne s'en sert
    return {
        "title": tr(BOX_TITLE),
        "lines": lines,
        "tip": "\n\n".join(tip),
        "live": live,
        "state_context": state_context(data, lang=lang),
    }


def _cycles_of(data: Mapping[str, Any]) -> str:
    """« cycle précédent », « il y a 5 cycles » : l'âge en cycles du dernier relevé du système."""
    return cycles_ago(_parse(data.get("observed_at")), (data.get("cycle") or {}).get("cycle"))


def _last_status(track: Mapping[str, Any]) -> str | None:
    cycles = track.get("cycles") or []
    for cycle in reversed(cycles):
        for point in reversed(cycle.get("points") or []):
            if point.get("status") in ("read", "decoded", "recomputed", "clamped"):
                return str(point["status"])
    return None


def _progress_notes(track: Mapping[str, Any]) -> list[str]:
    """Ce que l'infobulle de l'encadré dit de la progression du dernier relevé : décodée, recalculée, un majorant."""
    status = _last_status(track)
    lowest = (track.get("gauge") or {}).get("lowest_written")
    if status == "decoded":
        return [tr(DECODED_NOTE)]
    if status == "recomputed":
        return [tr(RECOMPUTED_NOTE).format(pct(lowest))]
    if status == "clamped":
        return [tr(BOUND_NOTE).format(pct(lowest))]
    return []


def _stale(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """(« il y a 40 h », « cycle précédent ») quand le dernier relevé du système date d'avant le tick du cycle en
    cours ; None sinon."""
    observed = _parse(data.get("observed_at"))
    started = _parse((data.get("cycle") or {}).get("started_at"))
    now = _parse(data.get("generated_at"))
    if observed is None or started is None or observed >= started:
        return None
    when = age((now - observed).total_seconds() / 3600.0) if now else "?"
    return when, _cycles_of(data)


def _race_lines(
    track: Mapping[str, Any], colors: Mapping[str, str], my_power: str | None, stale: tuple[str, str] | None = None
) -> list[str]:
    """La course d'acquisition du dernier relevé, puissance par puissance ; celle d'un cycle précédent est dite
    comme telle, jamais comme la course en cours."""
    race = list(track.get("race_now") or [])
    thresholds = track.get("thresholds") or {}
    if not race:
        return [html.escape(tr(UNOCCUPIED_WORDS), quote=False)]
    if stale is not None:
        leader = race[0]
        entry = tr(RACE_ENTRY).format(leader["power"], num(leader["points"]), pct(leader["progress"], 0))
        return [html.escape(tr(RACE_STALE).format(stale[0], stale[1], entry), quote=False)]
    parts = []
    for entry in race[:4]:
        text = html.escape(
            tr(RACE_ENTRY).format(entry["power"], num(entry["points"]), pct(entry["progress"], 0)), quote=False
        )
        if entry["power"] == my_power:
            text = f"<span style='color:{colors.get('ally')}'><b>{text}</b></span>" if colors.get("ally") else text
        parts.append(text)
    head = html.escape(
        tr(RACE_WORDS).format("\x00", num(thresholds.get("conflict")), num(thresholds.get("acquisition"))), quote=False
    ).replace("\x00", ", ".join(parts))
    leader = race[0]
    tail = tr(RACE_LEAD).format(leader["power"]) if float(leader["progress"]) >= 1.0 else tr(RACE_NONE)
    return [head, html.escape(tail, quote=False)]


def _you_line(track: Mapping[str, Any], colors: Mapping[str, str], observed: datetime | None = None) -> str:
    """Format the player’s contributions alongside available system totals."""
    shares = track.get("shares")
    if shares is None:
        return ""  # la jauge seule (écran Ici) : ta part est dans « Ton bilan ici »
    ui = i18n.interface()
    parts = []
    for kind in tracking.ORDER:
        entry = shares.get(kind)
        if not entry or not entry.get("merits"):
            continue
        mine = tracking.mine_text(entry, ui, control_units=True)
        comparison = _parse(entry.get("observed_at"))
        older = comparison is not None and observed is not None and comparison < observed
        part = tracking.part_text(entry, ui, control_units=True, dated=older)
        if older:
            when = f"{ui.date(comparison)} {comparison:%H:%M}"
            part = tr(COMPARISON_WORDS).format(when, part)
        text = tr(YOU_WORDS).format("\x00", part)
        text = html.escape(text, quote=False).replace("\x00", _paint(mine, colors.get("followed")))
        estimate = tracking.estimate_text(entry, ui)
        if estimate:
            text += " · " + _paint(estimate, colors.get("muted"), bold=False)
        parts.append(text)
    if parts:
        return "<br>".join(parts)
    side = track.get("side")
    if side in SIDES:
        return html.escape(tr(YOU_NONE_WORDS).format(side_word(side)), quote=False)
    return ""


def _faction_line(data: Mapping[str, Any], colors: Mapping[str, str]) -> str:
    """Ce que tu as fait pour la faction suivie ici depuis le tick (`share.work_html`, traduit), quand elle est
    présente ou que tu as agi pour elle ici."""
    track = data.get("track") or {}
    faction = track.get("faction")
    if not faction or "faction_work" not in track:
        return ""
    work = share.work_html(track.get("faction_work") or {}, str(faction), colors.get("danger"), i18n.interface())
    present = any(entry.get("followed") for entry in data.get("factions") or [])
    if work:
        return html.escape(tr(FACTION_WORDS).format(faction, "\x00"), quote=False).replace("\x00", work)
    if present:
        return html.escape(tr(FACTION_NONE_WORDS).format(faction), quote=False)
    return ""


# --- Admitted state and current-band zoom -----------------------------------------------------------------------------


def state_context(data: Mapping[str, Any], *, lang: str | None = None) -> dict[str, Any]:
    """Present the admitted state's identity and date without deriving either from its progress."""
    key = (data.get("track") or {}).get("state") or data.get("state")
    if data.get("address") is None and not key:
        return {}
    known = key in POWERPLAY_STATES
    state = terms.term("pp_state", key, lang) if known else tr(STATE_UNKNOWN)
    observed = _parse(data.get("observed_at"))
    now = _parse(data.get("generated_at"))
    source = data.get("pp_source")
    source_name = (
        {"eddn": "EDDN", "spansh": "Spansh", "ardent": "Ardent"}.get(source, source)
        if isinstance(source, str)
        else None
    )
    if source == "journal":
        source_name = tr(STATE_JOURNALS)
    provenance = tr(STATE_DATE_UNKNOWN)
    if observed is not None:
        when = f"{i18n.interface().date(observed)} {observed:%H:%M}"
        elapsed = age_fine(max(0.0, (now - observed).total_seconds() / 3600.0)) if now else "?"
        provenance = tr(STATE_DATE).format(when, elapsed)
    provenance += " · " + (
        tr(STATE_SOURCE).format(source_name) if isinstance(source, str) and source else tr(STATE_SOURCE_UNKNOWN)
    )
    if _stale(data) is not None:
        provenance += " · " + tr(STATE_OLD_CYCLE)
    return {
        "key": key if known else None,
        "state": state,
        "title": tr(STATE_TITLE).format(state),
        "state_tip": terms.tip("pp_state", key, lang) if known else "",
        "provenance": provenance,
        "observed_at": data.get("observed_at"),
        "source": source if isinstance(source, str) and source else None,
        "categories": [
            {
                "key": item,
                "label": terms.term("pp_state", item, lang),
                "tip": terms.tip("pp_state", item, lang),
                "selected": known and item == key,
            }
            for item in POWERPLAY_STATES
        ],
    }


def gauge_markers(view: Mapping[str, Any]) -> list[str]:
    """Keep every time qualification visible when painted marks coincide or run out of room."""
    if not view.get("quantitative", "current" in view):
        return []
    bound = bool(view.get("bound"))
    labels = [tr(MARK_READING).format(_position(view.get("current"), bound))]
    live = view.get("live") or {}
    if live.get("current") is not None:
        labels.append(tr(MARK_ESTIMATE).format(_position(live["current"], bound)))
    if view.get("projected") is not None:
        labels.append(tr(MARK_TICK).format(_position(view["projected"], bound)))
    labels.append(tr(MARK_START).format(_position(view.get("start"), bound)))
    return labels


def gauge_view(
    data: Mapping[str, Any], *, my_power: str | None = None, lang: str | None = None
) -> dict[str, Any] | None:
    """Present the received state separately from the quantitative current-band zoom.

    The existing reading supplies the band's floor, neighbouring states, reconstructed cycle start, erosion,
    actual undermining, reinforcement, observation and tick projection. Their fractions come from `strategy._gauge`;
    point labels use the same reading. Without usable progress, retain dated categorical context without quantities.
    Return None when neither a system nor a received state is available.
    """
    track = data.get("track") or {}
    gauge = track.get("gauge")
    reading = data.get("reading") or {}
    context = state_context(data, lang=lang)
    if not gauge or not reading:
        if not context:
            return None
        view = {
            "state": context["state"],
            "state_context": context,
            "quantitative": False,
            "tip": context["provenance"],
        }
        if reading.get("current") and data.get("progress") is not None:
            if reading.get("incomplete") or reading.get("erosion") is None:
                words = BAND_INCOMPLETE if reading.get("incomplete") else BAND_NO_BASIS
                view["position_label"] = tr(words).format(_position(data["progress"], bool(reading.get("bound"))))
        return view
    defender = track.get("defender")
    mine = _mine(defender, my_power)
    band = float(track.get("band") or reading.get("band") or 0.0) or None
    end = gauge.get("projected")
    outcome, tone = tick_outcome(track, end, hq=bool(data.get("hq")), mine=mine, lang=lang)
    upper = track.get("upper_state")
    lower = track.get("lower_state")
    view = {
        "state_context": context,
        "quantitative": True,
        "state": context["state"],
        "upper": terms.term("pp_state", upper, lang) if upper else None,
        "lower": terms.term("pp_state", lower, lang) if lower else None,
        "mine": bool(mine),
        "defender": defender,
        "band": band,
        "start": float(gauge["start"]),
        "after_erosion": float(gauge["after_erosion"]),
        "erosion": float(gauge["erosion"]),
        "undermining": float(gauge["undermining"]),
        "reinforcement": float(gauge["reinforcement"]),
        "current": float(gauge["current"]),
        "projected": float(end) if end is not None else None,
        "lowest_written": gauge.get("lowest_written"),
        "bound": bool(gauge.get("bound")),
        "reinforcement_cp": float(data.get("reinforcement") or 0.0),
        "undermining_cp": float(reading.get("undermining") or 0.0),
        "erosion_cp": float(reading.get("erosion") or 0.0),
        "margin": float(reading.get("margin") or 0.0),
        "projected_margin": float(reading["projected"]) if end is not None else None,
        "pace_source": str(reading.get("pace_source") or ""),  # « au rythme des 24 h » ou « du cycle »
        "outcome": outcome,
        "tone": tone,
        "live": None,
    }
    # tu as agi depuis le relevé : la position estimée et tes points d'après, au bout de chaque segment (en fractions
    # de la bande et en points, ceux de `track.live`) ; la position au tick reste celle des relevés
    live = live_view(data, my_power=my_power)
    if live is not None and band and live["progress"] is not None:
        found = live["counters"]
        view["live"] = {
            "current": live["progress"],
            "reinforcement": float((found.get("reinforcement") or {}).get("pending") or 0.0) / band,
            "undermining": float((found.get("undermining") or {}).get("pending") or 0.0) / band,
            "reinforcement_cp": (found.get("reinforcement") or {}).get("total"),
            "undermining_cp": (found.get("undermining") or {}).get("total"),
            "text": live["text"],
        }
    view["tip"] = gauge_tip(view)
    return view


GAUGE_TIP_BAND = N_("Position dans la bande {0}, du plancher (0 %) au haut de la bande (100 %).")
GAUGE_TIP_NEXT = N_("Position dans la bande {0}, du plancher (0 %) au cran suivant, {1} (100 %).")
GAUGE_TIP_FALL = N_("À gauche, sous le plancher, la zone de chute : {0} au tick.")
GAUGE_TIP_NUMBERS = N_(
    "Début du cycle reconstitué {0}, érosion du tick {1} PC, déstabilisation réelle {2} PC (vers le bas),"
    " renforcement {3} PC"
    " (vers le haut) : position {4}, marge {5} PC."
)
GAUGE_TIP_TICK = N_("Au tick, au rythme {0} : {1} ({2}).")
GAUGE_TIP_LOWEST = N_(
    "Le jeu n'écrit pas la progression sous {0} ; elle continue pourtant dessous, et Emerit la recalcule depuis les"
    " compteurs."
)
GAUGE_TIP_LOWEST_BOUND = N_(
    "Le jeu n'écrit pas la progression sous {0} ; elle continue pourtant dessous, et sans relevé du cycle pour la"
    " recalculer, la position dite est un majorant : la vraie est au plus celle-là, la position au tick aussi."
)
# tes points d'après le relevé, au bout des segments et au repère « estimé » ; la projection n'en tient pas compte
GAUGE_TIP_LIVE = N_(
    "{0}. Tes points d'après le relevé prolongent les segments à ta couleur ; le repère « estimé » en tient compte,"
    " la position au tick reste sur les seuls relevés."
)


def gauge_tip(view: Mapping[str, Any]) -> str:
    """L'infobulle de la jauge : tout ce qu'elle dessine, en chiffres, et le rythme de la projection tel qu'il est
    (la fenêtre, ou le cycle quand elle remonte jusqu'au tick) ; sous le plus bas que le jeu écrive, que la
    progression continue dessous — recalculée depuis les compteurs, ou dite comme un majorant faute de relevé."""
    if view.get("upper"):
        parts = [tr(GAUGE_TIP_NEXT).format(view["state"], view["upper"])]
    else:
        parts = [tr(GAUGE_TIP_BAND).format(view["state"])]
    if view.get("lower"):
        parts.append(tr(GAUGE_TIP_FALL).format(view["lower"]))
    margin = signed(view["margin"])
    parts.append(
        tr(GAUGE_TIP_NUMBERS).format(
            pct(view["start"]),
            num(view["erosion_cp"]),
            num(view["undermining_cp"]),
            num(view["reinforcement_cp"]),
            _position(view["current"], bool(view.get("bound"))),
            tr(AT_MOST).format(margin) if view.get("bound") else margin,
        )
    )
    bound = bool(view.get("bound"))
    if view.get("projected") is not None:
        pace = pace_source_text({"pace_source": view.get("pace_source")})
        parts.append(
            tr(GAUGE_TIP_TICK).format(pace, _position(float(view["projected"]), bound), view.get("outcome") or "")
        )
    lowest = view.get("lowest_written")
    below = [value for value in (view.get("current"), view.get("projected")) if value is not None]
    if lowest is not None and (bound or (below and min(below) <= float(lowest) + 0.001)):
        parts.append(tr(GAUGE_TIP_LOWEST_BOUND if bound else GAUGE_TIP_LOWEST).format(pct(lowest)))
    live = view.get("live")
    if live:
        parts.append(tr(GAUGE_TIP_LIVE).format(live["text"]))
    return " ".join(parts)


# --- les courbes de la fiche ----------------------------------------------------------------------------------------


def _series(
    key: str,
    label: str,
    color: str,
    segments: list[list[tuple[str, float]]],
    *,
    style: str = "solid",
    step: bool = False,
    width: float = 1.8,
    end: str | None = None,
    bounded: bool = False,
    future: bool = False,
    legend: bool = True,
) -> dict[str, Any]:
    """Une courbe à dessiner : `color` est un nom de la palette (ou « series:N ») ; `segments` : des listes de
    (instant ISO, valeur), dessinées chacune à part (une par cycle : la courbe repart de 0 au tick). `bounded` : une
    projection, qui n'étire pas l'axe ; `future` : se dit au survol après « maintenant » ; `legend` : False pour un
    tronçon estimé, sans entrée de légende."""
    return {
        "key": key,
        "label": label,
        "color": color,
        "segments": [segment for segment in segments if segment],
        "style": style,
        "step": step,
        "width": width,
        "end": end,
        "bounded": bounded,
        "future": future,
        "legend": legend,
    }


def _line(
    value: float, label: str, *, include: bool = False, color: str | None = None, start: str | None = None
) -> dict[str, Any]:
    """Un trait horizontal nommé : `include`, l'axe s'étend jusqu'à lui (sinon il se dit au bord du cadre) ; `color`
    un nom de la palette, ou None pour le trait ordinaire ; `start` : l'instant ISO où il commence, None au bord."""
    return {"value": value, "label": label, "include": include, "color": color, "start": start}


def _cycle_end(cycle: Mapping[str, Any], now: str | None) -> str:
    """La fin dessinée d'un cycle : son tick, ou l'instant de la fiche pour le cycle en cours."""
    tick = str(cycle.get("tick") or "")
    moment, end = _parse(now), _parse(tick)
    if now and moment is not None and end is not None and moment < end:
        return str(now)
    return tick


def _sample_gap(track: Mapping[str, Any]) -> timedelta:
    """L'écart d'échantillonnage des règles (`ControlRules.sample_gap`), que la fiche porte."""
    minutes = track.get("sample_gap_minutes")
    return timedelta(minutes=float(minutes)) if minutes else ControlRules().sample_gap


def _split_gap(
    start: str, points: list[tuple[str, float]], end: str | None, gap: timedelta
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """(tronçon estimé, segment relevé) d'un compteur du cycle : du tick au premier relevé, le chemin n'est pas relevé
    (pointillé) quand ce relevé vient plus de `gap` après le tick (l'écart d'échantillonnage des règles) ; sinon, un
    seul segment depuis 0. `end` : la fin dessinée du cycle (`_cycle_end`), où le segment garde la valeur de son
    dernier relevé, comme ta part en paliers ; le survol ne la prolonge jamais au-delà."""
    if not points:
        return [], []
    last, finish = _parse(points[-1][0]), _parse(end)
    tail = [(str(end), points[-1][1])] if last is not None and finish is not None and finish > last else []
    first, tick = _parse(points[0][0]), _parse(start)
    if first is not None and tick is not None and first - tick > gap:
        return [(start, 0.0), points[0]], [*points, *tail]
    return [], [(start, 0.0), *points, *tail]


def counter_chart(data: Mapping[str, Any], *, my_power: str | None = None) -> dict[str, Any]:
    """La courbe « Renforcement et déstabilisation du cycle » : par cycle des 14 jours, de 0 au tick, le renforcement
    (au camp qui défend ce cycle-là, une entrée de légende par camp), la déstabilisation réelle, l'érosion du tick en
    marche, et ta part en tirets (tes points cumulés depuis le tick, `tracking.mine_series`). Dans un système inoccupé,
    la course par puissance et les seuils. Les valeurs au bout des courbes sont celles du dernier relevé du cycle en
    cours ; quand ce cycle est bien plus bas que les précédents, l'axe le suit (`focus`) et les cycles d'avant se disent
    en haut (`notes`)."""
    track = data.get("track") or {}
    cycles = list(track.get("cycles") or [])
    now = data.get("generated_at")
    defender = track.get("defender")
    gap = _sample_gap(track)
    if track.get("state") == "Unoccupied" or (not defender and any(c.get("race") for c in cycles)):
        return _race_chart(track, cycles, now, my_power)
    current = cycles[-1] if cycles else None
    live = bool(current) and current.get("cycle") == track.get("cycle")
    # les compteurs estimés en direct (le dernier relevé plus tes points depuis) : leur tronçon en pointillé porte la
    # valeur au bout, à la place de celle du relevé
    estimates = _live_series(data, current, now, my_power) if live and current else []
    estimated = {str(entry["key"]).split(":", 1)[1] for entry in estimates}
    by_side: dict[str | None, list[list[tuple[str, float]]]] = {}
    gaps: dict[str, list[list[tuple[str, float]]]] = {}
    undermining: list[list[tuple[str, float]]] = []
    erosion: list[list[tuple[str, float]]] = []
    last_values: dict[str, float] = {}
    peaks: dict[int, dict[str, float]] = {}
    for cycle in cycles:
        points = cycle.get("points") or []
        start = str(cycle["start"])
        owner = cycle.get("power")
        finish = _cycle_end(cycle, now)
        eroded = float(cycle.get("erosion") or 0.0)
        if eroded >= 0.5:
            erosion.append([(start, eroded), (finish, eroded)])
        peak: dict[str, float] = {}
        last_values = {"erosion": eroded}
        for kind in ("reinforcement", "undermining"):
            samples = [(str(p["at"]), float(p[kind])) for p in points if p.get(kind) is not None]
            if not samples:
                continue
            # A missing final counter neither extends the line nor labels a previous value as current.
            if points[-1].get(kind) is not None:
                last_values[kind] = samples[-1][1]
            peak[kind] = max(value for _, value in samples)
            piece, segment = _split_gap(start, samples, finish if kind in last_values else None, gap)
            if kind == "reinforcement":
                by_side.setdefault(owner, []).append(segment)
                color = "ally" if my_power and owner == my_power else "rival"
            else:
                undermining.append(segment)
                color = "undermine"
            if piece:
                gaps.setdefault(color, []).append(piece)
        peak["erosion"] = eroded
        peaks[int(cycle["cycle"])] = peak
    series = []
    # le camp qui défend aujourd'hui d'abord, puis ceux des cycles d'avant (un système passé d'une puissance à l'autre)
    owners = sorted(by_side, key=lambda owner: (owner != defender, str(owner or "")))
    for owner in owners:
        color = "ally" if my_power and owner == my_power else "rival"
        series.append(
            _series(
                f"reinforcement:{owner or ''}" if owner != defender else "reinforcement",
                tr(REINFORCEMENT_LEGEND).format(owner or tr(NO_POWER_WORDS)),
                color,
                by_side[owner],
                width=2.2,
                end=tr(END_REINFORCEMENT).format(num(last_values.get("reinforcement")))
                if live and owner == defender and "reinforcement" in last_values and "reinforcement" not in estimated
                else None,
            )
        )
    series.append(
        _series(
            "undermining",
            tr(UNDERMINING_LEGEND),
            "undermine",
            undermining,
            width=2.2,
            end=tr(END_UNDERMINING).format(num(last_values.get("undermining")))
            if live and "undermining" in last_values and "undermining" not in estimated
            else None,
        )
    )
    for color, pieces in gaps.items():
        series.append(_series(f"gap:{color}", "", color, pieces, style="dot", width=1.4, legend=False))
    if erosion:
        series.append(
            _series(
                "erosion",
                tr(EROSION_LEGEND),
                "chart_state",
                erosion,
                style="dot",
                step=True,
                width=1.6,
                end=tr(END_EROSION).format(num(last_values.get("erosion")))
                if live and last_values.get("erosion", 0) >= 0.5
                else None,
            )
        )
    series.extend(_mine_series(track, cycles, now, live))
    for entry in series:
        for kind in tracking.KINDS:
            if entry["key"] == f"mine:{kind}":
                for cycle in cycles:
                    steps = (cycle.get("mine") or {}).get(kind)
                    if steps:
                        peaks.setdefault(int(cycle["cycle"]), {})[f"mine:{kind}"] = float(steps[-1][1])
    series.extend(estimates)
    for entry in estimates:  # l'axe du cycle en cours monte jusqu'à l'estimation
        peaks.setdefault(int(track.get("cycle") or 0), {})[str(entry["key"])] = float(entry["segments"][-1][-1][1])
    tips = [tr(COUNTER_TIP)]
    if gaps:
        tips.append(tr(GAP_TIP))
    if estimates:
        tips.append(tr(LIVE_TIP))
    focus, notes = _focus(track, peaks, live)
    if focus is not None:
        tips.append(tr(FOCUS_TIP))
    return {
        "title": tr(COUNTER_TITLE),
        "series": [s for s in series if s["segments"]],
        "h_lines": [],
        "percent": False,
        "empty": tr(COUNTER_EMPTY),
        "tip": "\n".join(tips),
        "focus": focus,
        "notes": notes,
    }


def _live_series(
    data: Mapping[str, Any], cycle: Mapping[str, Any], now: str | None, my_power: str | None
) -> list[dict[str, Any]]:
    """Le bout estimé en direct du renforcement et de la déstabilisation du cycle en cours (`live_view`) : du dernier
    relevé à l'instant de la fiche, le compteur relevé plus tes points gagnés depuis, en paliers à tes gains (ceux de ta
    courbe, `mine`), en pointillé à la couleur du compteur, sa valeur « au moins » au bout. Rien sans relevé du cycle
    (un compteur sans relevé ne se trace pas) ni hors d'un système contrôlé."""
    estimate = live_view(data, my_power=my_power)
    begin = _parse((estimate or {}).get("observed_at"))
    if estimate is None or begin is None or not now:
        return []
    track = data.get("track") or {}
    mine = _mine(track.get("defender"), my_power)
    colors = {"reinforcement": "ally" if mine else "rival", "undermining": "undermine"}
    out = []
    for kind in ("reinforcement", "undermining"):
        entry = estimate["counters"].get(kind)
        if not entry:
            continue
        # le relevé, puis tes points d'avant lui qu'il ne compte pas encore (un relevé en retard) : le compteur
        # estimé part de là, et monte d'un palier à chacun de tes gains d'après
        reading = float(entry["reading"] or 0.0)
        base = reading + float(entry.get("late") or 0.0)
        before = 0.0  # tes points cumulés au relevé : le dernier palier d'avant
        points = [(str(estimate["observed_at"]), reading)]
        if base > reading:
            points.append((str(estimate["observed_at"]), base))
        for at, cp, _merits in (cycle.get("mine") or {}).get(kind) or []:
            moment = _parse(at)
            if moment is None:
                continue
            if moment <= begin:
                before = float(cp)
            else:
                points.append((str(at), base + float(cp) - before))
        points.append((str(now), float(entry["total"])))
        out.append(
            _series(
                f"live:{kind}",
                tr(LIVE_LEGEND[kind]),
                colors[kind],
                [points],
                style="dot",
                step=True,
                width=2.0,
                end=tr(END_LIVE[kind]).format(num(entry["total"])),
            )
        )
    return out


def _focus(
    track: Mapping[str, Any], peaks: Mapping[int, Mapping[str, float]], live: bool
) -> tuple[tuple[float, float] | None, list[tuple[str, str]]]:
    """(axe, notes) de la courbe du cycle : quand le cycle en cours fait moins de FOCUS_SHARE du plus haut des 14
    jours, l'axe va de 0 à son plus haut × FOCUS_HEADROOM, et chaque cycle d'avant qui en sort se dit en haut, au bout
    de son cycle (« ↑ cycle 2959 : renforcement 409 456 »)."""
    current = int(track.get("cycle") or 0)
    if not live or current not in peaks:
        return None, []
    top = max(peaks[current].values(), default=0.0)
    highest = max((value for values in peaks.values() for value in values.values()), default=0.0)
    if top <= 0 or top >= FOCUS_SHARE * highest:
        return None, []
    limit = top * FOCUS_HEADROOM
    words = {"reinforcement": END_REINFORCEMENT, "undermining": END_UNDERMINING, "erosion": END_EROSION}
    notes = []
    starts = {int(c["cycle"]): str(c["tick"]) for c in track.get("cycles") or []}
    for number, values in sorted(peaks.items()):
        if number == current:
            continue
        over = [tr(words[key]).format(num(value)) for key, value in values.items() if key in words and value > limit]
        if over and number in starts:
            notes.append((starts[number], tr(FOCUS_NOTE).format(number, ", ".join(over))))
    return (0.0, limit), notes


def mine_rates(track: Mapping[str, Any], kind: str) -> str:
    """« 4,6 », « 4,6 / 5,06 » : les mérites par point appliqués à tes gains d'une sorte sur les 14 jours
    (`tracking.applied_rates`, avant et après ton entrée dans l'escadron), sinon le taux de la sorte ; « ? » sans
    règle connue."""
    applied = (track.get("applied_rates") or {}).get(kind) or []
    if applied:
        return " / ".join(tracking.rate_text(float(rate), i18n.interface()) for rate in applied)
    rate = (track.get("rates") or {}).get(kind)
    return tracking.rate_text(float(rate), i18n.interface()) if rate else "?"


def _mine_series(
    track: Mapping[str, Any],
    cycles: Sequence[Mapping[str, Any]],
    now: str | None,
    live: bool,
) -> list[dict[str, Any]]:
    """Ta part cumulée depuis chaque tick, sorte par sorte, en tirets à ta couleur (paliers, prolongés jusqu'à la fin
    du cycle dessinée) ; la légende dit les mérites par point appliqués (`mine_rates`)."""
    out = []
    kinds = [kind for kind in tracking.ORDER if any(kind in (c.get("mine") or {}) for c in cycles)]
    for kind in kinds:
        segments = []
        last = None
        for cycle in cycles:
            steps = (cycle.get("mine") or {}).get(kind)
            if not steps:
                continue
            segment = [(str(at), float(cp)) for at, cp, _merits in steps]
            segment.append((_cycle_end(cycle, now), segment[-1][1]))
            segments.append(segment)
            if live and cycle is cycles[-1]:
                last = segment[-1][1]
        label = tr(MINE_LEGEND).format(side_word(kind), mine_rates(track, kind))
        out.append(
            _series(
                f"mine:{kind}",
                label,
                "followed",
                segments,
                style="dash",
                step=True,
                width=2.0,
                end=tr(END_MINE).format(num(last)) if last is not None else None,
            )
        )
    return out


def _race_chart(
    track: Mapping[str, Any], cycles: Sequence[Mapping[str, Any]], now: str | None, my_power: str | None
) -> dict[str, Any]:
    """La course d'acquisition : les points de chaque puissance, cycle par cycle, ta puissance à sa couleur, les
    seuils de conflit et d'acquisition, ta part en tirets ; du tick au premier relevé, en pointillé ; une valeur au
    bout venue d'un cycle révolu le dit."""
    powers: list[str] = []
    for cycle in cycles:
        for name in cycle.get("race") or {}:
            if name not in powers:
                powers.append(name)
    powers.sort(key=lambda name: (name != my_power, name))
    live = bool(cycles) and cycles[-1].get("cycle") == track.get("cycle")
    series = []
    others = 0
    gaps = False
    sample_gap = _sample_gap(track)
    for name in powers:
        segments, pieces = [], []
        last = None
        for cycle in cycles:
            points = (cycle.get("race") or {}).get(name)
            if points:
                gap, segment = _split_gap(
                    str(cycle["start"]),
                    [(str(at), float(value)) for at, value in points],
                    _cycle_end(cycle, now),
                    sample_gap,
                )
                segments.append(segment)
                if gap:
                    pieces.append(gap)
                if cycle is cycles[-1]:
                    last = float(points[-1][1])
        if name == my_power:
            color, label = "ally", tr(RACE_MINE_LEGEND).format(name)
        else:
            color, label = f"series:{1 + others}", name
            others += 1
        end = None
        if last:
            end = num(last) if live else tr(END_PAST_CYCLE).format(num(last), cycles[-1].get("cycle"))
        series.append(_series(f"race:{name}", label, color, segments, width=2.2, end=end))
        if pieces:
            gaps = True
            series.append(_series(f"gap:race:{name}", "", color, pieces, style="dot", width=1.4, legend=False))
    series.extend(_mine_series(track, cycles, now, live))
    thresholds = track.get("thresholds") or {}
    h_lines = []
    if thresholds.get("conflict"):
        h_lines.append(_line(float(thresholds["conflict"]), tr(CONFLICT_LINE).format(num(thresholds["conflict"]))))
    if thresholds.get("acquisition"):
        value = float(thresholds["acquisition"])
        h_lines.append(_line(value, tr(ACQUISITION_LINE).format(num(value)), include=True, color="ok"))
    tips = [tr(COUNTER_TIP)] + ([tr(GAP_TIP)] if gaps else [])
    return {
        "title": tr(RACE_TITLE),
        "series": [s for s in series if s["segments"]],
        "h_lines": h_lines,
        "percent": False,
        "empty": tr(RACE_EMPTY_CHART),
        "tip": "\n".join(tips),
        "focus": None,
        "notes": [],
    }


def _periods(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Les relevés de la courbe de position en périodes d'un même couple (état, puissance), chacune en segments : un
    relevé sans progression ou un cycle sans relevé coupe le segment, un autre état ou une autre puissance ouvre une
    période. Un relevé EDDN qui ne nomme pas la puissance garde celle de la période."""
    periods: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for row in rows:
        state = row.get("state")
        if state not in CONTROLLED:
            previous = None  # inoccupé : pas de bande, la courbe s'interrompt
            continue
        power = row.get("power") or (periods[-1]["power"] if periods and periods[-1]["state"] == state else None)
        same = bool(periods) and (periods[-1]["state"], periods[-1]["power"]) == (state, power)
        if not same:
            periods.append({"state": state, "power": power, "segments": [], "first": row.get("at")})
            previous = None
        if row.get("progress") is None:
            previous = None
            continue
        cycle = row.get("cycle")
        if previous is None or (
            cycle is not None and previous.get("cycle") is not None and cycle > previous["cycle"] + 1
        ):
            periods[-1]["segments"].append([])
        periods[-1]["segments"][-1].append((str(row["at"]), float(row["progress"])))
        previous = row
    return [period for period in periods if period["segments"]]


def _changes(rows: Sequence[Mapping[str, Any]], lang: str | None = None) -> list[tuple[str, str]]:
    """Les changements d'état (et de puissance) des 14 jours, nommés avec leur sens : « monte en Défendu ↑ »,
    « descend en Consolidé ↓ », « redevient inoccupé ↓ », « passe à Felicia Winters ». Un relevé sans état ne change
    rien ; un relevé EDDN qui ne nomme pas la puissance garde celle d'avant."""
    out = []
    before: tuple[str, str | None] | None = None
    for row in rows:
        state, power = row.get("state"), row.get("power")
        if state not in ORDER:
            continue
        if before is not None:
            state0, power0 = before
            if state == state0 and not power:
                power = power0
            if state != state0:
                if state == "Unoccupied":
                    out.append((str(row["at"]), tr(CHANGE_UNOCCUPIED)))
                elif ORDER.index(state) > ORDER.index(state0):
                    out.append((str(row["at"]), tr(CHANGE_RISE).format(terms.term("pp_state", state, lang))))
                else:
                    out.append((str(row["at"]), tr(CHANGE_FALL).format(terms.term("pp_state", state, lang))))
            elif power and power0 and power != power0:
                out.append((str(row["at"]), tr(CHANGE_POWER).format(power)))
        before = (str(state), power)
    return out


def progress_chart(data: Mapping[str, Any], lang: str | None = None) -> dict[str, Any]:
    """La courbe « Position dans la bande d'état » : la progression de chaque relevé des 14 jours telle que la piste
    la juge (décodée, recalculée au plus bas, dernier état du système compris : `pp_series`), une série par période
    d'état et de puissance (l'actuelle en trait épais, les autres en trait fin, chacune en % de sa bande) ; la
    projection au tick en pointillé, qui n'étire pas l'axe (celle de la lecture, `track.projection`) ; les traits du
    plancher et du cran suivant, nommés avec les états des règles, depuis le début de la période actuelle ; les
    changements d'état nommés avec leur sens (`v_lines`) ; en infobulle, les relevés décodés, recalculés et écartés."""
    track = data.get("track") or {}
    rows = list(data.get("pp_series") or [])
    periods = _periods(rows)
    state = track.get("state") or data.get("state")
    defender = track.get("defender") or data.get("power")
    series = []
    current = periods[-1] if periods and periods[-1]["state"] == state else None
    for period in periods:
        if period is current:
            continue
        band = (track.get("bands") or {}).get(period["state"])
        label = tr(OLD_POSITION_LEGEND).format(
            terms.term("pp_state", period["state"], lang),
            num(band) if band else "?",
            period["power"] or tr(NO_POWER_WORDS),
        )
        series.append(
            _series(
                f"position:{period['state']}:{period['power'] or ''}",
                label,
                "chart_state",
                period["segments"],
                width=1.3,
                end=terms.term("pp_state", period["state"], lang),
            )
        )
    bound = bool((data.get("reading") or {}).get("bound"))  # un majorant : « au plus » au bout des courbes
    # tu as agi depuis le dernier relevé : la position estimée en direct se dit au bout, après celle du relevé
    estimate = live_view(data)
    estimated = estimate["progress"] if estimate is not None else None
    if current is not None:
        label = (
            f"{terms.term('pp_state', state, lang)}, {defender}" if defender else terms.term("pp_state", state, lang)
        )
        last = current["segments"][-1][-1][1]
        end = _position(last, bound)
        if estimated is not None:
            end = tr(END_POSITION_LIVE).format(end, _position(estimated, bound))
        series.append(
            _series(
                "position",
                tr(POSITION_LEGEND).format(label),
                "chart_line",
                current["segments"],
                width=2.4,
                end=end,
            )
        )
    projection = track.get("projection")
    reading = data.get("reading") or {}
    if projection and current is not None:
        series.append(
            _series(
                "projection",
                tr(PROJECTION_LEGEND).format(pace_source_text(reading)),
                "chart_line",
                [
                    [
                        (str(projection["from_at"]), float(projection["from_progress"])),
                        (str(projection["tick_at"]), float(projection["progress"])),
                    ]
                ],
                style="dot",
                width=2.0,
                end=tr(END_PROJECTION).format(_position(float(projection["progress"]), bound)),
                bounded=True,
                future=True,
            )
        )
    lower = track.get("lower_state")
    fall = (
        tr(OUTCOME_UNOCCUPIED)
        if lower in (None, "Unoccupied")
        else tr(OUTCOME_FALL).format(terms.term("pp_state", lower, lang))
    )
    upper = track.get("upper_state")
    values = [value for segment in (current or {}).get("segments", []) for _at, value in segment]
    # le plancher et le cran suivant sont ceux de l'état actuel : depuis le début de sa période quand il y en a eu une
    # autre avant ; le cran suivant dans le cadre quand la courbe s'en approche, sinon dit au bord (« ↑ »)
    begin = str(current["first"]) if current is not None and len(periods) > 1 else None
    near_top = any(value >= 0.5 for value in values)
    h_lines = [
        _line(0.0, tr(FLOOR_LINE).format(fall), include=True, color="undermine", start=begin),
        _line(
            1.0,
            tr(NEXT_LINE).format(terms.term("pp_state", upper, lang)) if upper else tr(TOP_LINE),
            include=near_top,
            color="ok",
            start=begin,
        ),
    ]
    tips = [tr(PROGRESS_TIP)]
    if current is not None and estimated is not None:
        tips.append(tr(POSITION_LIVE_TIP))
    for key, words in (
        ("decoded", DECODED_TIP),
        ("recomputed", RECOMPUTED_TIP),
        ("clamped", CLAMPED_TIP),
        ("unreadable", UNREADABLE_TIP),
    ):
        if track.get(key):
            tips.append(tr(words).format(track[key]))
    return {
        "title": tr(PROGRESS_TITLE),
        "series": [s for s in series if s["segments"]],
        "h_lines": h_lines,
        "v_lines": _changes(rows, lang),
        "percent": True,
        "empty": tr(PROGRESS_EMPTY),
        "tip": "\n".join(tips),
    }


def influence_markers(data: Mapping[str, Any]) -> dict[str, Any]:
    """Les repères BGS de la courbe d'influence : tes actions pour la faction suivie dans ce système (missions,
    primes, commerce, exploration…), regroupées par heure, chacune avec ce qu'elle a fait (`share.work_line`,
    traduit)."""
    track = data.get("track") or {}
    faction = track.get("faction")
    grouped: dict[str, dict[str, int]] = {}
    for entry in track.get("faction_actions") or []:
        moment = _parse(entry.get("at"))
        if moment is None:
            continue
        hour = iso_utc(moment.replace(minute=0, second=0, microsecond=0))
        work = grouped.setdefault(hour, dict.fromkeys(tracking.FACTION_FIELDS, 0))
        name = str(entry.get("field") or "")
        if name in work:
            work[name] += int(entry.get("amount") or 0)
    markers = []
    for hour, work in sorted(grouped.items()):
        text = share.work_line(work, str(faction) if faction else None, tr)
        if text:
            moment = _parse(hour)
            if moment is not None:
                lang = i18n.interface()
                clock = f"{moment:%H}h" if lang.source else f"{moment:%H:%M}"
                stamp = f"{lang.day_month(moment)} {clock}"
                text = tr(MARKER_WORDS).format(stamp, text)
            markers.append((hour, text))
    return {"markers": markers, "label": tr(MARKERS_LEGEND).format(faction) if faction and markers else ""}


# --- tes parts ailleurs : écran Bilan, écran Ici ---------------------------------------------------------------------


def share_cell(system: Mapping[str, Any]) -> list[Any]:
    """La cellule « Ta part » d'une ligne du Bilan : [texte, clé de tri, infobulle] — « 12 % de la déstabilisation »,
    « > 100 % de la déstabilisation ⚠ au-delà du compteur relevé », « déstabilisation non relevée », une sorte après
    l'autre ; la clé est la plus grande part lue, l'infobulle chaque part en entier (`tracking.part_text`) et
    l'estimation appliquée."""
    shares = system.get("share") or {}
    ui = i18n.interface()
    texts, tips = [], []
    best = -1.0
    for kind in tracking.ORDER:
        entry = shares.get(kind)
        if not entry or not entry.get("merits"):
            continue
        status = entry.get("status")
        ratio = entry.get("share")
        if status == tracking.STATUS_UNMEASURED:
            texts.append(tr(SHARE_CELL_UNMEASURED[kind]))
        elif status == tracking.STATUS_PENDING:
            late = float(entry.get("late_cp") or 0.0) >= 0.5 and not entry.get("closed")
            words = SHARE_CELL_CLOSED if entry.get("closed") else SHARE_CELL_LATE if late else SHARE_CELL_PENDING
            texts.append(tr(words[kind]))
        elif status == tracking.STATUS_OVER:
            value = (
                tracking.share_pct(float(ratio), str(status), form=ui)
                if ratio is not None
                else "> 100" + (" %" if ui.source else "%")
            )
            proposed = [str(day) for day in entry.get("focus_proposed") or []]
            if proposed:
                groups = tracking.grouped_days(proposed, entry.get("focus_powers") or {}, entry.get("power"))
                for owner, found in groups.items():
                    days = focus.days_label(found, entry.get("focus_probable") or [], i18n.interface())
                    target = focus_name(owner, tr, mark=True)
                    texts.append(tr(SHARE_CELL_PROPOSED).format(tr(SHARE_CELL[kind]).format(value), days, target))
            else:
                texts.append(tr(SHARE_CELL_OVER).format(tr(SHARE_CELL[kind]).format(value)))
            best = max(best, float(ratio) if ratio is not None else 10.0)
        elif ratio is not None:
            texts.append(tr(SHARE_CELL[kind]).format(tracking.share_pct(float(ratio), str(status), form=ui)))
            best = max(best, float(ratio))
        later = float(entry.get("pending_cp") or 0.0)
        if later >= 0.5 and status in (tracking.STATUS_OK, tracking.STATUS_OVER) and not entry.get("closed"):
            texts[-1] = tr(SHARE_CELL_LATER).format(texts[-1], num(later))
        tip = tracking.part_text(entry, ui, control_units=True)
        if tip:
            estimate = tracking.estimate_text(entry, ui)
            tips.append(tip[:1].upper() + tip[1:] + (f" ({estimate})" if estimate else ""))
    if texts:
        # la puissance et le retard du compteur que portent les parts (la règle chargée, jamais sa valeur par défaut)
        found = [entry for entry in shares.values() if entry]
        power = next((entry.get("power") for entry in found if entry.get("power")), None)
        lag = next((entry.get("lag_minutes") for entry in found if entry.get("lag_minutes")), None)
        tips.append(share_column_help(power, lag))
    return [" · ".join(texts), best, "\n".join(tips)]


def share_column_help(power: str | None = None, lag_minutes: float | None = None) -> str:
    """L'infobulle de la colonne « Ta part » du Bilan : d'où vient la part, le retard du compteur (la règle,
    `ControlRules.counter_lag_minutes`), et la cible Powerplay de ta puissance nommée, avec sa case dans la fiche."""
    lag = ControlRules().counter_lag_minutes if lag_minutes is None else lag_minutes
    check = tr(focus.CHECK_NAME_WORDS).format(power_words(power, tr))
    return tr(SHARE_COLUMN_HELP).format(focus_name(power, tr, mark=True), check, tracking.lag_text(lag, tr))


def share_totals(totals: Mapping[str, Any]) -> list[str]:
    """Format the personal shares reported for the selected period."""
    shares = totals.get("share") or {}
    ui = i18n.interface()
    return [
        text for kind in tracking.ORDER if (text := tracking.total_text(shares.get(kind) or {}, ui, control_units=True))
    ]


def share_estimates(shares: Mapping[str, Any]) -> list[str]:
    """Les estimations appliquées à tes parts (`tracking.estimate_text`), une par sorte, pour une infobulle : ta part
    est une estimation, et l'écran le dit."""
    out = []
    ui = i18n.interface()
    for kind in tracking.ORDER:
        entry = shares.get(kind) or {}
        if entry.get("merits"):
            text = tracking.estimate_text({**entry, "kind": kind}, ui)
            if text:
                out.append(tr("{0} : {1}").format(side_word(kind), text) if len(shares) > 1 else text)
    return out


def here_share_lines(system: Mapping[str, Any], period: str | None, *, lang: i18n.Lang | None = None) -> list[str]:
    """Render the existing per-kind shares in the optional captured interface language."""
    shares = system.get("share") or {}
    words = HERE_SHARE_CYCLE if period == "tick" else HERE_SHARE_PERIOD
    ui = i18n.interface() if lang is None else lang
    translate = tr if lang is None else lang.tr
    out = []
    for kind in tracking.ORDER:
        entry = shares.get(kind)
        if entry and entry.get("merits"):
            text = tracking.share_text(entry, ui, control_units=True)
            if text:
                out.append(translate(words).format(text))
    return out


# --- le bandeau de l'écran Ici ---------------------------------------------------------------------------------------

HERE_WORDS = N_("Powerplay ici : {0}")
# l'âge du relevé, en tête : tout ce que la ligne dit date de lui
HERE_WORDS_AGED = N_("Powerplay ici (relevé {0}) : {1}")
HERE_COUNTERS = N_("renforcement {0}, déstabilisation réelle {1}, position {2}")
HERE_TICK = N_("au tick {0} : {1}")
HERE_STALE = N_("aucun relevé de ce cycle (dernier {0})")
HERE_HELP = N_(
    "La jauge du jeu pour le système où tu es, avec les chiffres de l'écran Stratégie : points de contrôle (PC) de"
    " renforcement et déstabilisation"
    " réelle du cycle, position dans la bande, position au tick au rythme de la fenêtre. Ta part est dans « Ton bilan"
    " ici » ; la fiche complète, dans la facette « Powerplay et BGS »."
)
UNOCCUPIED_SHORT = N_("inoccupé, course d'acquisition")
# « Ton bilan ici » : le compteur du système estimé en direct, sous ta part
HERE_LIVE = {
    "undermining": N_("déstabilisation du système en direct, estimée : au moins {0} PC ({1})"),
    "reinforcement": N_("renforcement du système en direct, estimé : au moins {0} PC ({1})"),
    "acquisition": N_("points de ta puissance en direct, estimés : au moins {0} PC ({1})"),
}


def here_line(
    data: Mapping[str, Any] | None,
    colors: Mapping[str, str] | None = None,
    *,
    my_power: str | None = None,
    on_site: bool = True,
) -> dict[str, Any] | None:
    """La ligne Powerplay du bandeau de l'écran Ici (`strategy.system_gauge`) : « Powerplay ici (relevé il y a
    12 min) : Exploité, Li Yong-Rui · au tick −17,7 % : redevient inoccupé · renforcement 0, déstabilisation réelle 11
    994, position 7,9 % » — l'âge du relevé en tête, l'issue au tick d'abord (coupée en dernier à 944 px), et son ton
    (`tone`, pour la couleur de la ligne) ; son infobulle (l'encadré de la fiche, en clair) ; la course dans un système
    inoccupé ; None hors Powerplay. Quand tu as agi depuis le dernier relevé : `live`, la ligne des compteurs estimés en
    direct (texte riche : « En direct, estimé : déstabilisation réelle au moins … », la position estimée, puis le
    conseil de recharger la partie quand le relevé date ; `colors` : les couleurs de la palette par nom), et `recap`,
    les mêmes compteurs en clair pour « Ton bilan ici »."""
    if not data:
        return None
    colors = colors or {}
    track = data.get("track") or {}
    state = track.get("state") or data.get("state")
    reading = data.get("reading") or {}
    defender = track.get("defender")
    box = track_box(data, my_power=my_power, on_site=on_site)
    tip = "\n".join(_plain(line) for line in box["lines"]) + "\n\n" + tr(HERE_HELP)
    live = live_view(data, colors, my_power=my_power, on_site=on_site)
    extra: dict[str, Any] = {"live": "", "recap": [], "stale": False, "live_tip": ""}
    if live is not None:
        tip += "\n\n" + live["tip"]
        advice, wait = str(live["advice"]), str(live["wait"])
        # le conseil en avertissement une fois le retard du compteur passé ; avant, en gris : pas encore inscrits
        warned = _paint(advice, colors.get("warn"), bold=False) if advice else ""
        if wait:
            warned = _paint(wait, colors.get("muted"), bold=False)
        extra = {
            "live": " · ".join(part for part in (live["line"], warned) if part),
            "recap": [
                tr(HERE_LIVE[kind]).format(num(entry["total"]), entry["detail"])
                for kind, entry in live["counters"].items()
            ],
            "stale": bool(advice),
            # l'infobulle des compteurs de « Ton bilan ici » : celle de l'estimation, retard du compteur compris
            "live_tip": live["tip"],
        }
    observed = _parse(data.get("observed_at"))
    now = _parse(data.get("generated_at"))
    started = _parse((data.get("cycle") or {}).get("started_at"))

    def said(words: str, *, aged: bool = True) -> str:
        """« Powerplay ici (relevé il y a 12 min) : … » pour un relevé du cycle, « Powerplay ici : … » sinon."""
        current = observed is not None and started is not None and observed >= started
        if aged and current and now is not None and observed is not None:
            return tr(HERE_WORDS_AGED).format(age_fine((now - observed).total_seconds() / 3600.0), words)
        return tr(HERE_WORDS).format(words)

    if state not in CONTROLLED:
        race = list(track.get("race_now") or [])
        if not race:
            return None
        leader = race[0]
        text = tr(RACE_ENTRY).format(leader["power"], num(leader["points"]), pct(leader["progress"], 0))
        if observed is not None and started is not None and now is not None and observed < started:
            text = tr(HERE_STALE).format(age((now - observed).total_seconds() / 3600.0)) + f" · {text}"
        return {"text": said(f"{tr(UNOCCUPIED_SHORT)} · {text}"), "tip": tip, "tone": "muted", **extra}
    who = f"{terms.term('pp_state', state)}, {defender or tr(NO_POWER_WORDS)}"
    if not reading:
        return {"text": said(f"{who} · {tr(NO_READING_WORDS)}", aged=False), "tip": tip, "tone": "muted", **extra}
    if not reading.get("current"):
        when = age(float(reading.get("age_hours") or 0))
        text = said(f"{who} · {tr(HERE_STALE).format(when)}", aged=False)
        return {"text": text, "tip": tip, "tone": "muted", **extra}
    counters = tr(HERE_COUNTERS).format(
        num(data.get("reinforcement")),
        num(reading.get("undermining")),
        _position(data.get("progress"), bool(reading.get("bound"))),
    )
    parts = [who]
    tone = "muted"
    gauge = track.get("gauge") or {}
    if gauge.get("projected") is not None:
        outcome, tone = tick_outcome(track, gauge["projected"], hq=bool(data.get("hq")), mine=_mine(defender, my_power))
        parts.append(tr(HERE_TICK).format(_position(float(gauge["projected"]), bool(gauge.get("bound"))), outcome))
    parts.append(counters)
    return {"text": said(" · ".join(parts)), "tip": tip, "tone": tone, **extra}


def _plain(text: str) -> str:
    """Une ligne de l'encadré sans ses balises, pour une infobulle en texte simple."""
    return html.unescape(re.sub(r"<br\s*/?>", "\n", re.sub(r"<(?!br)[^>]+>", "", text)))
