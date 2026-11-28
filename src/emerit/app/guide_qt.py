# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le composant de navigation au sol, partagé.

Les deux actions, « ➤ Y aller » et « + Ajouter à l'itinéraire », une seule définition, la même partout
(`GuideActions`) ; la barre de guidage, sous la barre des écrans et au-dessus des bandeaux, absente sans but
(`GuideBar`) ; la mini-boussole, une petite fenêtre toujours au premier plan qui ne prend jamais le focus
(`GuideMini`) ; l'éditeur d'itinéraire, dans la facette « Au sol » et en fenêtre surgissante depuis « Itinéraire ▾ »
(`RouteEditor`) ; le champ de coordonnées de la saisie « Au sol » et de « Aller à des coordonnées… » (Ctrl+G,
`CoordinatesField`) ; les mots d'une direction (« ↗ 237° », « à droite de 32° »). Le calcul est dans
`emerit.guide`, sans Qt ; l'itinéraire est au moteur (`AppEngine.route`, méta `ground:route`), et son évènement
« guide » remet toutes les pièces à jour ensemble. Jamais de notification Windows, jamais de son (relevé du
28/09/2026 : une notification t'a sorti du jeu)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QGuiApplication, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import catalog, ground, guide, i18n, terms
from emerit.app import present, theme, track_view
from emerit.app.fit import ElidedLabel, FlowLayout, WrapLabel, WrappingWidget
from emerit.i18n import N_, Nn_, tr

log = logging.getLogger(__name__)
TICK_MS = 1000  # la direction suit ta position à la seconde, pendant un guidage ou un éditeur montré
MINI_KEY = "guide_mini"  # méta `ui:` : « off » éteint la mini-boussole (allumée par défaut)
MINI_GEOMETRY_KEY = "guide_mini_geometry"  # méta `ui:` : sa place, « x,y », là où tu l'as tirée
MINI_SIZE = QSize(240, 88)
MINI_RIGS_SPACING = 2  # la ligne de la portée des foreuses, sous le reste de la mini-boussole (D232)
BAR_ARROW = 24
MINI_ARROW = 40
STEP_ROOM = 150  # la barre garde au moins cette largeur au nom de l'étape (coupé par « … » au-delà) avant de retirer
EDITOR_WIDE = 520  # l'éditeur montre les minerais de chaque étape à partir de cette largeur
NO_GLYPH, CHECK_GLYPH, AWAY_GLYPH = "", "✓", "◌"

# --- les mots (section 5 de la spécification) ------------------------------------------------------------------------

GO_WORDS = N_("Y aller")
GO_TIP = N_(
    "Guider vers {0} : la direction à suivre depuis ta position, en haut de la fenêtre et dans la mini-boussole"
)
NO_POSITION_TIP = N_("Y aller : pas de coordonnées")
RIGS_RECOVERED_WORDS = N_("Foreuses relevées")
RIGS_RECOVERED_TIP = N_(
    "Je confirme avoir récupéré toutes les foreuses de cette sortie. Efface leur présence supposée, sans modifier"
    " les récoltes ni les gisements ; la prochaine récolte réactivera l'estimation."
)
RIGS_RECOVERED_STATUS = N_("Foreuses déclarées relevées ; l'estimation reprendra à la prochaine récolte.")
RIGS_RECOVERED_UNDO_TIP = N_(
    "Annule cette déclaration et restaure les positions supposées des foreuses de cette sortie."
)
ADD_WORDS = N_("Ajouter à l'itinéraire")
ADD_TIP = N_("Ajoute {0} à la fin de l'itinéraire, sans changer le guidage en cours")
IN_ROUTE_WORDS = N_("déjà dans l'itinéraire (étape {0})")
ADDED_WORDS = N_("{0} : ajouté à l'itinéraire (étape {1})")
GUIDING_WORDS = N_("guidage vers {0}")
COPY_WORDS = N_("Copier les coordonnées")
COPIED_WORDS = N_("coordonnées copiées : {0}")
SPOT_WORDS = N_("Emplacement {0}")
SPOT_LOWER_WORDS = N_("emplacement {0}")
SPOT_BARE_WORDS = N_("Emplacement sans numéro")
SPOT_BARE_LOWER_WORDS = N_("emplacement sans numéro")
HARVEST_WORDS = N_("récoltes à numéroter")
# un gisement d'un emplacement (D229) : son numéro et sa lettre, « Gisement 17 A » ; une capture d'écran à qualifier
DEPOSIT_WORDS = N_("Gisement {0} {1}")
DEPOSIT_LOWER_WORDS = N_("gisement {0} {1}")
DEPOSIT_BARE_WORDS = N_("Gisement {0}")
DEPOSIT_BARE_LOWER_WORDS = N_("gisement {0}")
CAPTURE_STEP_WORDS = N_("Capture F10")
CAPTURE_STEP_LOWER_WORDS = N_("capture F10")
RIGHT_WORDS = N_("à droite de {0}°")
LEFT_WORDS = N_("à gauche de {0}°")
AHEAD_WORDS = N_("droit devant")
AROUND_WORDS = N_("demi-tour")
HEADING_WORDS = N_("cap {0}°")
ETA_WORDS = N_("≈ {0}")
SECONDS_WORDS = N_("{0} s")
ARRIVED_WORDS = N_("Arrivé : {0} ({1})")
ARRIVED_BARE_WORDS = N_("Arrivé : {0}")
ARRIVED_SHORT_WORDS = N_("Arrivé")
STEP_WORDS = N_("Étape {0}/{1}")
NEXT_WORDS = N_("étape {0}/{1} : {2}, {3}, cap {4}°")
NEXT_AWAY_WORDS = N_("étape {0}/{1} : {2} · {3}")
THEN_WORDS = N_("puis : {0}")
FINISHED_WORDS = Nn_("itinéraire fini ({0} étape)", "itinéraire fini ({0} étapes)")
ROUTE_WORDS = N_("Itinéraire")
ELSEWHERE_WORDS = N_("{0} · {1} : le guidage reprend quand tu y es")
ON_BODY_WORDS = N_("sur {0}")
UNKNOWN_WORDS = N_("Ta position n'est pas lue : le jeu est-il lancé ?")
UNKNOWN_SHORT_WORDS = N_("position non lue")
GO_COORDINATES_WORDS = N_("Aller à des coordonnées…")
GO_COORDINATES_TIP = N_(
    "Un point reçu d'un équipier, collé de Discord : son corps et ses coordonnées (Ctrl+G, depuis tout écran)"
)
BODY_SYSTEM_WORDS = N_("{0} ({1})")
# la barre
COPY_TIP = N_("Copier les coordonnées de l'étape, dans la forme simple")
ROUTE_BUTTON_WORDS = N_("Itinéraire ▾")
ROUTE_TIP = N_("L'itinéraire : réordonner, optimiser, inverser, vider, reprendre")
NEXT_BUTTON_WORDS = N_("Suivant ▸")
NEXT_TIP = N_("Passer à l'étape suivante ; celle-ci reste à atteindre")
STOP_TIP = N_("Arrêter le guidage (Échap) ; l'itinéraire reste : « Reprendre » dans l'éditeur")
OPEN_TIP = N_("La fiche de {0}, facette « Au sol », sur {1}")
# l'éditeur d'itinéraire
FROM_YOU_WORDS = N_("{0} de toi")
AFTER_WORDS = N_("{0} après")
OTHER_BODY_WORDS = N_("autre corps")
REACHED_WORDS = N_("atteinte")
TOTAL_WORDS = N_("Total : {0}")
TOTAL_ETA_WORDS = N_("Total : {0} · ≈ {1} à ta vitesse du moment")
OPTIMISE_WORDS = N_("Optimiser l'ordre")
OPTIMISE_TIP = N_(
    "L'ordre le plus court des étapes à atteindre, depuis ta position (sur leur corps ; ailleurs, depuis la"
    " première) : le plus proche d'abord, puis amélioré par échanges ; « Annuler » rend l'ordre d'avant"
)
OPTIMISED_WORDS = N_("Ordre optimisé · {0} au lieu de {1}")
SHORTEST_WORDS = N_("l'ordre est déjà le plus court ({0})")
REORDERED_WORDS = N_("ordre optimisé")
REVERSE_WORDS = N_("Inverser")
REVERSE_TIP = N_("Retourne l'ordre des étapes à atteindre")
CLEAR_WORDS = N_("Vider")
START_WORDS = N_("Démarrer")
RESUME_WORDS = N_("Reprendre")
START_TIP = N_("Guider vers la première étape à atteindre (« Reprendre » : là où le guidage s'était arrêté)")
RESTART_WORDS = N_("Recommencer")
RESTART_TIP = N_("Toutes les étapes à atteindre de nouveau")
ALL_SPOTS_WORDS = N_("+ Tous les emplacements à exploiter")
ALL_SPOTS_TIP = N_(
    "Ajoute à la fin les emplacements notés de ce corps, situés, ni épuisés ni sans intérêt ; puis « Optimiser"
    " l'ordre »"
)
ALL_ADDED_WORDS = Nn_("{0} emplacement ajouté à l'itinéraire", "{0} emplacements ajoutés à l'itinéraire")
NONE_ADDED_WORDS = N_("tous les emplacements à exploiter de ce corps sont déjà dans l'itinéraire")
NO_SPOT_WORDS = N_("aucun emplacement à exploiter situé sur ce corps")
EMPTY_ROUTE_WORDS = N_("Ajoute des étapes avec + sur les lignes du tableau, ou tape des coordonnées.")
CLEAR_TITLE = N_("Vider l'itinéraire")
CLEAR_QUESTION = Nn_("Retirer {0} étape de l'itinéraire ?", "Retirer les {0} étapes de l'itinéraire ?")
HANDLE_TIP = N_("Tire pour réordonner (Alt+↑ / Alt+↓ au clavier)")
UP_TIP = N_("Monter (Alt+↑)")
DOWN_TIP = N_("Descendre (Alt+↓)")
REMOVE_TIP = N_("Retirer de l'itinéraire (Suppr)")
ROW_TIP = N_("{0}\n{1}\nDouble-clic ou Entrée : aller ici")
# le champ de coordonnées
READ_WORDS = N_("lu : {0}")
BAD_WORDS = N_("coordonnées illisibles : écris « -36,2150 / 70,6123 »")
AMBIGUOUS_WORDS = N_("deux lectures possibles : écris « -36,2150 / 70,6123 »")
REQUIRED_COORDINATES_WORDS = N_("Saisis les coordonnées.")
FIELD_TIP = N_(
    "Latitude / longitude, comme le jeu les affiche : « -36,2150 / 70,6123 ». Se lisent aussi le point décimal"
    " (« -36.2150/70.6123 »), des espaces (« -36,2150 70,6123 »), un tiret (« -36.2150 - 70.6123 »,"
    " « 36.2150-70.6123 ») ou une virgule (« -36.2150, 70.6123 ») entre les deux. Ctrl+G : aller à des"
    " coordonnées, depuis tout écran."
)
FIELD_GO_TIP = N_("Y aller : guider vers ces coordonnées, sur {0}")
FIELD_ADD_TIP = N_("Ajouter ces coordonnées à l'itinéraire, sur {0}")
FIELD_NO_BODY_TIP = N_("Choisis d'abord le corps de ces coordonnées")
HERE_WORDS = N_("Ma position")
HERE_FIELD_TIP = N_("Ta position sur ce corps, fournie par le jeu")
BODY_WORDS = N_("Corps")
BODY_TIP = N_("Choisis un corps posable du système ou écris son nom complet")
NO_BODY_WORDS = N_("Choisis ou écris le corps de ces coordonnées")
BODY_AMBIGUOUS_WORDS = N_("Plusieurs corps correspondent à ce nom : choisis-en un dans la liste")
BODY_NOT_LANDABLE_WORDS = N_("{0} est connu comme non posable : choisis un autre corps")
BODY_UNKNOWN_WORDS = N_(
    "Corps inconnu : le point sera gardé sans système. Le guidage attendra une position sur ce corps."
)
CONTEXT_WORDS = N_("Système : {0}")
CONTEXT_UNKNOWN_WORDS = N_("Système inconnu — écris le nom complet du corps")
POSITION_CONTEXT_WORDS = N_("Ta position ne correspond pas au système choisi")
NOT_ON_BODY_WORDS = N_("tu n'es pas sur {0} : « Ma position » prend ta position sur ce corps")
CLOSE_WORDS = N_("Fermer")
DIALOG_TITLE = N_("Aller à des coordonnées")
# la mini-boussole et son réglage
MINI_TIP = N_(
    "Mini-boussole : tire-la pour la déplacer ; elle ne prend jamais la main sur le jeu. Dans l'écran Réglages :"
    " « Mini-boussole au premier plan pendant un guidage »."
)
SETTINGS_TITLE = N_("Guidage au sol")
MINI_SETTING_WORDS = N_("Mini-boussole au premier plan pendant un guidage")
MINI_SETTING_TIP = N_(
    "Une petite fenêtre toujours au premier plan, qui ne prend jamais le focus : la flèche, la distance et le virage,"
    " par-dessus le jeu en fenêtre sans bordure (en plein écran exclusif, le jeu la couvre). Jamais de notification,"
    " jamais de son."
)
MINI_SETTING_NOTE = N_(
    "La barre de guidage, sous la barre des écrans, montre la même direction ; « ➤ Y aller » et « + » sur les lignes"
    " de la facette « Au sol », ou Ctrl+G, lancent un guidage."
)
# la ligne « Session de minage » de l'écran Ici (U4)
MINING_LINK_WORDS = N_("➤ {0}, le plus proche à exploiter")


# --- textes partagés : coordonnées, distances, minerais ------------------------------------------------------------


def _decimal(value: float, digits: int) -> str:
    return i18n.interface().decimal(value, digits)


def coordinates_text(latitude: float | None, longitude: float | None) -> str:
    """« -36,2150 / 70,6123 » (le format du jeu, la virgule en français), la forme simple ; « - » sans position."""
    if latitude is None or longitude is None:
        return "-"
    return f"{_decimal(latitude, 4)} / {_decimal(longitude, 4)}"


def distance_text(meters: float) -> str:
    """« 350 m », « 2,4 km », « 112 km » (`present.distance_text`, que la portée des foreuses dit aussi)."""
    return present.distance_text(meters)


def deposit_name(commodity: str) -> str:
    """Un minerai noté : le nom de ton client pour un minerai du jeu, sinon ce que tu as écrit."""
    known = terms.canonical("commodity", commodity) or (
        commodity if commodity in catalog.MINEABLE_COMMODITIES else None
    )
    return present.commodity_name(known) if known else commodity


def deposits_text(deposits: Sequence[Any]) -> str:
    """« Thortveitite · Sérendibite » ; « - » sans minerai. Des `ground.Deposit` ou les minerais d'une étape (leurs
    noms). Le nombre de gisements (« ×5 ») ne se dit plus (décision 52) : chaque gisement a sa ligne, et ses
    foreuses."""
    names = [
        deposit_name(deposit.commodity if isinstance(deposit, ground.Deposit) else str(deposit)) for deposit in deposits
    ]
    return " · ".join(names) or "-"


# --- les mots d'une étape et d'une direction ---------------------------------------------------------------------


def step_name(step: guide.Step, *, capital: bool = True) -> str:
    """« Emplacement 3 » (« emplacement 3 » dans une phrase), « récoltes à numéroter », « Gisement 17 A » (D229 ;
    « Capture F10 » pour une capture à qualifier), ou les coordonnées d'un point tapé."""
    if step.kind == "spot":
        if step.number:
            return tr(SPOT_WORDS if capital else SPOT_LOWER_WORDS).format(step.number)
        return tr(SPOT_BARE_WORDS if capital else SPOT_BARE_LOWER_WORDS)
    if step.kind == "harvest":
        return tr(HARVEST_WORDS)
    if step.kind == "deposit":
        if not step.label:
            return tr(CAPTURE_STEP_WORDS if capital else CAPTURE_STEP_LOWER_WORDS)
        if step.number:
            return tr(DEPOSIT_WORDS if capital else DEPOSIT_LOWER_WORDS).format(step.number, step.label)
        return tr(DEPOSIT_BARE_WORDS if capital else DEPOSIT_BARE_LOWER_WORDS).format(step.label)
    return coordinates_text(step.latitude, step.longitude)


def body_text(step: guide.Step) -> str:
    """Show a body's name together with its system when the name does not already identify that system."""
    if step.system and not step.body.casefold().startswith(step.system.casefold()):
        return tr(BODY_SYSTEM_WORDS).format(step.body, step.system)
    return step.body


def step_label(step: guide.Step, *, capital: bool = True) -> str:
    """Label a navigation stop with its site number and body name."""
    return f"{step_name(step, capital=capital)} · {step.body}"


def turn_text(turn: float | None) -> str:
    """« à droite de 32° », « à gauche de 15° », « droit devant » (±5°), « demi-tour » (au-delà de 150°) ; rien sans
    cap lu."""
    kind = guide.turn_kind(turn)
    if kind is None or turn is None:
        return ""
    if kind == "ahead":
        return tr(AHEAD_WORDS)
    if kind == "around":
        return tr(AROUND_WORDS)
    return tr(RIGHT_WORDS if kind == "right" else LEFT_WORDS).format(round(abs(turn)))


def heading_text(bearing: float) -> str:
    """« cap 237° » : le cap à suivre, celui de la boussole du HUD."""
    return tr(HEADING_WORDS).format(round(bearing) % 360)


def duration_text(seconds: float) -> str:
    """« 40 s », « 2 min », « 1 h 05 »."""
    if seconds < 60:
        return tr(SECONDS_WORDS).format(max(1, round(seconds)))
    minutes = round(seconds / 60)
    if minutes < 60:
        return tr(track_view.DURATION_MINUTES).format(minutes)
    hours, rest = divmod(minutes, 60)
    if rest:
        return tr(track_view.DURATION_HOURS_MINUTES).format(hours, f"{rest:02d}")
    return tr(track_view.DURATION_HOURS).format(hours)


def eta_text(seconds: float | None) -> str:
    return tr(ETA_WORDS).format(duration_text(seconds)) if seconds else ""


def direction_cell(status: Any, latitude: float | None, longitude: float | None) -> tuple[str, float | None]:
    """La colonne « Direction » d'un tableau de points : « ↗ 237° », la flèche relative à ton cap et le cap à suivre
    (les mêmes que la barre) ; « 237° » sans cap lu ; « - » sans position. Rend aussi le cap, la clé de tri."""
    if latitude is None or longitude is None:
        return "-", None
    bearing = guide.bearing_to(status, float(latitude), float(longitude))
    if bearing is None:
        return "-", None
    degrees = f"{round(bearing) % 360}°"
    if status.heading is None:
        return degrees, bearing
    return f"{guide.arrow_for(guide.turn_deg(bearing, float(status.heading) % 360.0))} {degrees}", bearing


@dataclass(frozen=True, slots=True)
class BarText:
    """Ce que dit la barre de guidage dans un état (section 3) : la flèche et sa couleur, l'étape, la distance, le cap
    à suivre, le virage (en vert dans l'axe), la durée, l'âge d'une lecture ancienne, le message des autres états,
    l'infobulle de la flèche."""

    glyph: str = NO_GLYPH
    tone: str = "text"
    step: str = ""
    distance: str = ""
    heading: str = ""
    turn: str = ""
    turn_ok: bool = False
    eta: str = ""
    age: str = ""
    message: str = ""
    tip: str = ""
    # dans le Rhino, la portée de tes foreuses (D229) : « foreuse la plus lointaine à 3,8 km », sa couleur, la phrase
    # entière en infobulle
    rigs: str = ""
    rigs_tone: str = "muted"
    rigs_tip: str = ""


def _arrived_text(step: guide.Step | None) -> str:
    if step is None:
        return ""
    name = step_name(step, capital=False)
    if step.arrived_m is None:
        return tr(ARRIVED_BARE_WORDS).format(name)
    return tr(ARRIVED_WORDS).format(name, distance_text(step.arrived_m))


def bar_text(shown: guide.GuideView, now: datetime | None = None) -> BarText:
    """Les mots de la barre pour un état du guidage (`guide.view`), et la portée de tes foreuses quand tu es dans le
    Rhino pendant une sortie (D229)."""
    text = _bar_text(shown)
    if shown.stale and shown.state != guide.OFF:
        text = replace(text, age=present.position_age_text(shown.age))
    line = present.rig_range_line(shown.rigs, now, position_age=shown.age) if shown.state != guide.OFF else None
    if line is None:
        return text
    tip = "\n".join((line["text"], line["tip"]))
    return replace(text, rigs=line["short"], rigs_tone=line["tone"], rigs_tip=tip)


def _bar_text(shown: guide.GuideView) -> BarText:
    step = shown.step
    if shown.state == guide.OFF or step is None:
        return BarText()
    label = step_label(step)
    if shown.total > 1:
        label = f"{tr(STEP_WORDS).format(shown.position, shown.total)} · {label}"
    if shown.state == guide.FINISHED:
        rest = i18n.interface().ntr(*FINISHED_WORDS, shown.total).format(shown.total)
        return BarText(CHECK_GLYPH, "ok", message=f"{_arrived_text(shown.arrived)} — {rest}", tip=label)
    if shown.state == guide.ARRIVED:
        found = shown.guidance
        name = step_name(step, capital=False)
        if found is not None:
            rest = tr(NEXT_WORDS).format(
                shown.position, shown.total, name, distance_text(found.distance), round(found.bearing) % 360
            )
        else:
            rest = tr(NEXT_AWAY_WORDS).format(shown.position, shown.total, name, body_text(step))
        return BarText(CHECK_GLYPH, "ok", message=f"{_arrived_text(shown.arrived)} — {rest}", tip=label)
    if shown.state == guide.ELSEWHERE:
        message = tr(ELSEWHERE_WORDS).format(step_name(step), body_text(step))
        return BarText(AWAY_GLYPH, "muted", message=message, tip=message)
    if shown.state == guide.UNKNOWN:
        return BarText(AWAY_GLYPH, "muted", step=label, message=tr(UNKNOWN_WORDS), tip=tr(UNKNOWN_WORDS))
    found = shown.guidance
    if found is None:
        return BarText(AWAY_GLYPH, "muted", step=label)
    turn = turn_text(found.turn)
    heading = heading_text(found.bearing)
    tone = "muted" if shown.stale else "ok" if found.aligned else "text"
    return BarText(
        glyph=found.arrow,
        tone=tone,
        step=label,
        distance=distance_text(found.distance),
        heading=heading,
        turn=turn,
        turn_ok=found.aligned and not shown.stale,
        eta=eta_text(found.eta),
        tip=" · ".join(part for part in (heading, turn) if part),
    )


def mini_rigs(shown: guide.GuideView, now: datetime | None = None) -> dict[str, str] | None:
    """La portée de tes foreuses dans la mini-boussole (D232 : la seule surface d'Emerit vue par-dessus le jeu) : dans
    le Rhino pendant une sortie, tant qu'un guidage la tient ouverte (`present.rig_range_line`) ; None sinon. Elle ne
    l'ouvre jamais d'elle-même, et rien ne se notifie."""
    return present.rig_range_line(shown.rigs, now, position_age=shown.age) if shown.state != guide.OFF else None


def mini_text(shown: guide.GuideView) -> tuple[str, str, str, str, str]:
    """La mini-boussole : la flèche, sa couleur, la ligne en gros (la distance), le virage, le nom de l'étape."""
    step = shown.step
    if shown.state == guide.OFF or step is None:
        return NO_GLYPH, "muted", "", "", ""
    if shown.state in (guide.ARRIVED, guide.FINISHED):
        reached = shown.arrived
        then = (
            i18n.interface().ntr(*FINISHED_WORDS, shown.total).format(shown.total)
            if shown.state == guide.FINISHED
            else tr(THEN_WORDS).format(step_name(step, capital=False))
        )
        name = step_name(reached, capital=False) if reached is not None else ""
        return CHECK_GLYPH, "ok", tr(ARRIVED_SHORT_WORDS), name, then
    if shown.state == guide.ELSEWHERE:
        return AWAY_GLYPH, "muted", step_name(step), tr(ON_BODY_WORDS).format(step.body), ""
    if shown.state == guide.UNKNOWN or shown.guidance is None:
        return AWAY_GLYPH, "muted", step_name(step), tr(UNKNOWN_SHORT_WORDS), step.body
    found = shown.guidance
    middle = turn_text(found.turn) or f"{round(found.bearing) % 360}°"
    tone = "muted" if shown.stale else "ok" if found.aligned else "text"
    return found.arrow, tone, distance_text(found.distance), middle, step_label(step)


def target_for_row(
    entry: Mapping[str, Any], address: int | None, system: str | None, body: str, radius: float | None
) -> guide.Step | None:
    """Le but d'une ligne d'un tableau « Au sol » (`ground.body_rows`) : un emplacement noté, ou un groupe de récoltes à
    numéroter ; None pour une ligne sans position."""
    if entry.get("latitude") is None or entry.get("longitude") is None:
        return None
    spot = entry.get("spot")
    return guide.point(
        body,
        float(entry["latitude"]),
        float(entry["longitude"]),
        kind="spot" if spot is not None else "harvest",
        system_address=address,
        system=system,
        spot_id=getattr(spot, "id", None),
        number=entry.get("number"),
        deposits=entry.get("deposits") or (),
        radius=radius,
    )


def target_for_deposit(
    entry: Mapping[str, Any],
    child: Mapping[str, Any],
    address: int | None,
    system: str | None,
    body: str,
    radius: float | None,
) -> guide.Step | None:
    """Le but d'un gisement d'une ligne du tableau « Au sol » (`ground.deposit_children`, D229) : sa position précise,
    son minerai, le numéro de son emplacement et sa lettre (« Gisement 17 A ») ; une capture à qualifier, sans lettre
    (« Capture F10 ») ; None sans position."""
    if child.get("latitude") is None or child.get("longitude") is None:
        return None
    commodity = child.get("commodity")
    return guide.point(
        body,
        float(child["latitude"]),
        float(child["longitude"]),
        kind="deposit",
        system_address=address,
        system=system,
        number=entry.get("number"),
        deposits=[str(commodity)] if commodity else (),
        radius=radius,
        label=child.get("letter"),
    )


# --- la flèche ------------------------------------------------------------------------------------------------------


class ArrowGlyph(QWidget):
    """La flèche du guidage, dessinée (une police n'a pas les mêmes flèches partout) : un des huit secteurs de
    `guide.ARROWS`, « • » sans cap lu, « ✓ » à l'arrivée, « ◌ » hors du corps ; la couleur d'un nom de la palette."""

    def __init__(self, size: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self._glyph = NO_GLYPH
        self._tone = "text"
        self.setFixedSize(size + 4, size + 4)

    def sizeHint(self) -> QSize:  # noqa: N802 - API Qt
        return QSize(self._size + 4, self._size + 4)

    @property
    def glyph(self) -> str:
        return self._glyph

    @property
    def tone(self) -> str:
        return self._tone

    def set_glyph(self, glyph: str, tone: str) -> None:
        if (glyph, tone) != (self._glyph, self._tone):
            self._glyph, self._tone = glyph, tone
            self.setAccessibleName(glyph)
            self.update()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - API Qt
        if not self._glyph:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        ink = QColor(theme.color(self._tone))
        size = float(self._size)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        if self._glyph in guide.ARROWS:
            painter.rotate(guide.ARROWS.index(self._glyph) * 45.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            head, shaft = 0.36 * size, 0.12 * size
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(0.0, -0.47 * size),
                        QPointF(head, -0.05 * size),
                        QPointF(shaft, -0.05 * size),
                        QPointF(shaft, 0.47 * size),
                        QPointF(-shaft, 0.47 * size),
                        QPointF(-shaft, -0.05 * size),
                        QPointF(-head, -0.05 * size),
                    ]
                )
            )
        elif self._glyph == guide.NO_HEADING:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            painter.drawEllipse(QPointF(0.0, 0.0), 0.17 * size, 0.17 * size)
        elif self._glyph == CHECK_GLYPH:
            pen = QPen(ink)
            pen.setWidthF(max(2.0, 0.13 * size))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            tick = [QPointF(-0.34 * size, 0.0), QPointF(-0.1 * size, 0.26 * size), QPointF(0.36 * size, -0.3 * size)]
            painter.drawPolyline(QPolygonF(tick))
        else:
            pen = QPen(ink)
            pen.setWidthF(max(1.5, 0.08 * size))
            pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0.0, 0.0), 0.36 * size, 0.36 * size)
        painter.end()


class _ClickLabel(ElidedLabel):
    """Un nom qui ouvre quelque chose au clic (le nom de l'étape de la barre : la fiche de son système). Quand il ouvre
    quelque chose, il en a l'air et se fait au clavier : en couleur d'accent, il prend le focus
    (Tab), encadré, et Entrée ou Espace l'ouvrent ; il reste une étiquette coupée par « … » (un bouton ne se coupe
    pas)."""

    clicked = Signal()

    def set_openable(self, on: bool) -> None:
        """Ouvre-t-il quelque chose : sa couleur, son focus et son curseur le disent."""
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if on else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if on else Qt.CursorShape.ArrowCursor)
        accent = theme.color("accent")
        _style(
            self,
            f"QLabel {{ color: {accent}; border: 1px solid transparent; border-radius: 3px; }}"
            f" QLabel:focus {{ border-color: {accent}; }}"
            if on
            else "",
        )

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if self.focusPolicy() != Qt.FocusPolicy.NoFocus and event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        ):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def _style(widget: QWidget, style: str) -> None:
    """Une feuille de style posée seulement quand elle change : la barre et la mini-boussole se refont à la seconde."""
    if widget.styleSheet() != style:
        widget.setStyleSheet(style)


def _tool(text: str, tip: str, slot: Callable[[], None]) -> QToolButton:
    button = QToolButton()
    button.setText(text)
    button.setToolTip(tip)
    button.setAutoRaise(True)
    button.clicked.connect(slot)
    return button


def rigs_recovered_button(main: Any) -> QPushButton:
    """Build the same declaration action beside each detailed rig warning."""
    button = QPushButton(tr(RIGS_RECOVERED_WORDS))
    button.setToolTip(tr(RIGS_RECOVERED_TIP))
    button.clicked.connect(lambda: main.guide.toggle_rigs_recovered())
    return button


def show_rigs_recovered_action(button: QPushButton, recovered: bool) -> None:
    """Expose the inverse action only after the engine has committed the declaration."""
    button.setText(i18n.interface().pgettext("défaire", "Annuler") if recovered else tr(RIGS_RECOVERED_WORDS))
    button.setToolTip(tr(RIGS_RECOVERED_UNDO_TIP if recovered else RIGS_RECOVERED_TIP))


# --- les deux actions, l'état, la seconde ----------------------------------------------------------------------------


class GuideActions(QObject):
    """Le guidage dans la fenêtre : les deux actions partagées (« ➤ Y aller », « + Ajouter à l'itinéraire ») et leurs
    mots, l'itinéraire et l'état du moteur, la seconde qui fait suivre ta position (pendant un guidage ou un éditeur
    montré), la barre, la mini-boussole, l'éditeur surgissant et le dialogue « Aller à des coordonnées… ».
    `route_changed` : l'itinéraire a changé ; `updated` : un nouvel état (à la seconde)."""

    route_changed = Signal(object)
    updated = Signal(object)

    def __init__(self, main: Any) -> None:
        super().__init__(main)
        self.main = main
        self.engine = main.engine
        self.view = self._fresh_view()
        self.route = self.view.route
        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self.tick)
        self._watchers: set[int] = set()
        self.bar: GuideBar | None = None
        self.mini: GuideMini | None = None
        self.popup: RoutePopup | None = None
        self.dialog: CoordinatesDialog | None = None
        self.mini_enabled = main._ui_state(MINI_KEY) != "off"

    def _fresh_view(self) -> guide.GuideView:
        try:
            return self.engine.guidance_view()
        except Exception:  # noqa: BLE001 - sans base lisible : aucun guidage, la fenêtre reste vivante
            log.debug("guidage illisible", exc_info=True)
            return guide.GuideView(guide.Route(), guide.OFF)

    # --- les deux actions -----------------------------------------------------------------------------------------

    def go_text(self) -> str:
        return f"➤ {tr(GO_WORDS)}"

    def go_tip(self, target: guide.Step | None) -> str:
        """L'infobulle de « Y aller », ou pourquoi elle ne vaut pas (« pas de coordonnées »)."""
        return tr(GO_TIP).format(step_label(target)) if target is not None else tr(NO_POSITION_TIP)

    def in_route(self, target: guide.Step | None) -> guide.Step | None:
        """L'étape qui est déjà ce but, s'il est dans l'itinéraire."""
        return self.route.find(target) if target is not None else None

    def add_text(self, target: guide.Step | None) -> str:
        found = self.in_route(target)
        if found is not None:
            return f"✓ {tr(IN_ROUTE_WORDS).format(self.route.position(found.key))}"
        return f"+ {tr(ADD_WORDS)}"

    def add_tip(self, target: guide.Step | None) -> str:
        if target is None:
            return tr(NO_POSITION_TIP)
        found = self.in_route(target)
        if found is not None:
            return tr(IN_ROUTE_WORDS).format(self.route.position(found.key))
        return tr(ADD_TIP).format(step_label(target, capital=False))

    def go_to(self, target: guide.Step | None) -> None:
        """« ➤ Y aller » : guider vers ce point maintenant (un détour quand un itinéraire est en cours)."""
        if target is None:
            return
        step = self.engine.go_to(target)
        self._say(tr(GUIDING_WORDS).format(step_label(step, capital=False)))

    def add(self, target: guide.Step | None) -> None:
        """« + Ajouter à l'itinéraire » : à la fin ; déjà là, la barre d'état le dit, sans le doubler."""
        if target is None:
            return
        step, already = self.engine.add_to_route(target)
        self.route = self.engine.route()
        position = self.route.position(step.key)
        if already:
            self._say(tr(IN_ROUTE_WORDS).format(position))
        else:
            self._say(tr(ADDED_WORDS).format(step_label(step), position))

    def add_many(self, targets: Sequence[guide.Step]) -> int:
        added = self.engine.add_steps(list(targets))
        if not targets:
            self._say(tr(NO_SPOT_WORDS))
        elif not added:
            self._say(tr(NONE_ADDED_WORDS))
        else:
            self._say(i18n.interface().ntr(*ALL_ADDED_WORDS, len(added)).format(present.integer_text(len(added))))
        return len(added)

    def copy(self, target: guide.Step | None) -> None:
        """⧉, « Copier les coordonnées » : la forme simple, celle que le champ montre en exemple."""
        if target is None:
            return
        text = coordinates_text(target.latitude, target.longitude)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self._say(tr(COPIED_WORDS).format(text))

    def menu_actions(self, menu: QMenu, target: guide.Step | None, *, copy: bool = True) -> list[QAction]:
        """Les entrées d'un clic droit sur un point : « ➤ Y aller », « + Ajouter à l'itinéraire » (« ✓ déjà dans
        l'itinéraire (étape 3) » quand il y est), « Copier les coordonnées »."""
        menu.setToolTipsVisible(True)
        go = QAction(self.go_text(), menu)
        go.setToolTip(self.go_tip(target))
        go.setEnabled(target is not None)
        go.triggered.connect(lambda: self.go_to(target))
        add = QAction(self.add_text(target), menu)
        add.setToolTip(self.add_tip(target))
        add.setEnabled(target is not None and self.in_route(target) is None)
        add.triggered.connect(lambda: self.add(target))
        made = [go, add]
        if copy:
            copier = QAction(tr(COPY_WORDS), menu)
            copier.setEnabled(target is not None)
            copier.triggered.connect(lambda: self.copy(target))
            made.append(copier)
        for action in made:
            menu.addAction(action)
        return made

    def _say(self, text: str) -> None:
        bar = getattr(self.main, "statusBar", None)
        if callable(bar):
            bar().showMessage(text, 8000)

    def toggle_rigs_recovered(self) -> None:
        """Declare all rigs recovered, or undo that declaration; display follows the committed event."""
        if self.engine.rigs_recovered():
            self.engine.undo_rigs_recovered()
        else:
            self.engine.mark_rigs_recovered()

    # --- l'itinéraire, passé au moteur ---------------------------------------------------------------------------

    def move(self, key: int, to_index: int) -> None:
        self.engine.move_step(key, to_index)

    def move_by(self, key: int, delta: int) -> None:
        self.engine.move_step_by(key, delta)

    def remove(self, key: int) -> None:
        self.engine.remove_step(key)

    def set_current(self, key: int) -> None:
        self.engine.set_current_step(key)

    def reverse(self) -> None:
        self.engine.reverse_route()

    def restart(self) -> None:
        self.engine.restart_route()

    def start(self) -> None:
        self.engine.start_route()

    def stop(self) -> None:
        self.engine.stop_guide()

    def next(self) -> None:
        self.engine.next_step()

    def optimise(self, radius: float | None = None) -> None:
        self.engine.optimise_route(radius)

    def undo(self) -> None:
        self.engine.undo_optimise()

    def clear(self, parent: QWidget | None = None) -> bool:
        """« Vider », confirmé : rien ne part sans un oui."""
        count = len(self.route.steps)
        if not count:
            return False
        answer = QMessageBox.question(
            parent or self.main,
            tr(CLEAR_TITLE),
            i18n.interface().ntr(*CLEAR_QUESTION, count).format(present.integer_text(count)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        self.engine.clear_route()
        return True

    def open_step(self, step: guide.Step | None) -> None:
        """Clic sur le nom du but : la fiche de son système, facette « Au sol », sur son corps."""
        if step is None or step.system_address is None:
            return
        consulted = getattr(self.main, "consulted", None)
        panel = getattr(consulted, "ground_panel", None)
        if panel is not None:
            panel.prefer_body(step.body)
        self.main.open_system(int(step.system_address), step.system, facet="ground")

    # --- l'état, à la seconde ---------------------------------------------------------------------------------------

    def on_event(self, _payload: Any = None) -> None:
        """L'évènement « guide » du moteur : l'itinéraire a changé (une action, une arrivée) ; toutes les pièces
        suivent."""
        self.view = self._fresh_view()
        self.route = self.view.route
        self.route_changed.emit(self.route)
        self.updated.emit(self.view)
        self._sync()

    def tick(self) -> None:
        """La seconde : ta position relue, la direction, l'arrivée et l'enchaînement (au moteur)."""
        try:
            self.view = self.engine.guidance_tick()
        except Exception:  # noqa: BLE001 - une lecture ratée attend la seconde suivante
            log.debug("guidage : lecture impossible", exc_info=True)
            return
        self.route = self.view.route
        self.updated.emit(self.view)
        self._sync()

    def watch(self, owner: QObject, on: bool) -> None:
        """Un éditeur montré veut ses distances à la seconde, guidage ou non."""
        if on:
            self._watchers.add(id(owner))
        else:
            self._watchers.discard(id(owner))
        self._sync_timer()

    def _sync(self) -> None:
        self._sync_timer()
        self._sync_mini()

    def _sync_timer(self) -> None:
        wanted = self.route.guiding or bool(self._watchers)
        if wanted and not self.timer.isActive():
            self.timer.start()
        elif not wanted and self.timer.isActive():
            self.timer.stop()

    def _sync_mini(self) -> None:
        shown = self.view.state != guide.OFF and self.mini_enabled
        if shown:
            if self.mini is None:
                self.mini = GuideMini(self)
            self.mini.show_view(self.view)
            self.mini.appear()
        elif self.mini is not None and self.mini.isVisible():
            self.mini.hide()

    def set_mini_enabled(self, on: bool) -> None:
        """Le réglage « Mini-boussole au premier plan pendant un guidage » (allumé par défaut)."""
        self.mini_enabled = bool(on)
        self.main._persist(MINI_KEY, "on" if on else "off")
        self._sync_mini()

    def close_mini(self) -> None:
        if self.mini is not None:
            self.mini.close()

    def show_route_popup(self, anchor: QWidget) -> RoutePopup:
        """« Itinéraire ▾ » : l'éditeur en fenêtre surgissante, sous le bouton."""
        if self.popup is None:
            self.popup = RoutePopup(self)
        self.popup.open_under(anchor)
        return self.popup

    def open_coordinates(self) -> CoordinatesDialog:
        """« Aller à des coordonnées… » (Ctrl+G) : un point reçu d'un équipier, collé de Discord."""
        if self.dialog is None:
            self.dialog = CoordinatesDialog(self, self.main)
        self.dialog.prepare()
        self.dialog.open()
        return self.dialog


# --- la barre de guidage -------------------------------------------------------------------------------------------


class GuideBar(QFrame):
    """Show the active navigation goal, bearing, turn, distance and time remaining. Selecting the step opens the
    ground section of its system sheet.
    """

    def __init__(self, actions: GuideActions, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.actions = actions
        self.setObjectName("guideBar")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 2, 6, 2)
        row.setSpacing(10)
        self.arrow = ArrowGlyph(BAR_ARROW)
        self.step = _ClickLabel()
        self.step.clicked.connect(lambda: self.actions.open_step(self.actions.view.step))
        self.distance = QLabel()
        theme.set_font(self.distance, "body", bold=True)
        self.heading = QLabel()
        self.turn = QLabel()
        theme.set_font(self.turn, "body", bold=True)
        self.eta = QLabel()
        self.age = QLabel()
        self.rigs = QLabel()
        self.message = ElidedLabel()
        self.copy_button = _tool("⧉", tr(COPY_TIP), lambda: self.actions.copy(self.actions.view.step))
        self.route_button = _tool(
            tr(ROUTE_BUTTON_WORDS), tr(ROUTE_TIP), lambda: self.actions.show_route_popup(self.route_button)
        )
        self.next_button = _tool(tr(NEXT_BUTTON_WORDS), tr(NEXT_TIP), self.actions.next)
        self.stop_button = _tool("✕", tr(STOP_TIP), self.actions.stop)
        row.addWidget(self.arrow)
        row.addWidget(self.step)
        for widget in (self.distance, self.heading, self.turn, self.eta, self.age, self.rigs):
            row.addWidget(widget)
        row.addWidget(self.message, 1)
        row.addStretch(1)  # les chiffres restent près du nom de l'étape, les boutons à droite
        for button in (self.copy_button, self.route_button, self.next_button, self.stop_button):
            row.addWidget(button)
        self.escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.activated.connect(self.actions.stop)
        self.text = BarText()
        self.restyle()
        self.setVisible(False)
        actions.updated.connect(self.show_view)

    def restyle(self) -> None:
        p = theme.palette()
        self.setStyleSheet(f"QFrame#guideBar {{ background: {p.card}; border-bottom: 1px solid {p.border}; }}")
        for label in (self.heading, self.eta):
            label.setStyleSheet(theme.muted_style())
        self.age.setStyleSheet(theme.muted_style())

    def show_view(self, shown: guide.GuideView) -> None:
        """L'état du guidage, dans ses mots (`bar_text`) ; absente sans but."""
        text = bar_text(shown, self.actions.main.engine.clock())
        self.text = text
        self.arrow.set_glyph(text.glyph, text.tone)
        self.step.setText(text.step)
        openable = bool(text.step) and shown.step is not None and shown.step.system_address is not None
        self.step.set_openable(openable)
        if openable and shown.step is not None:
            self.step.setToolTip(tr(OPEN_TIP).format(shown.step.system or shown.step.body, shown.step.body))
        else:
            self.step.setToolTip("")
        self.distance.setText(text.distance)
        _style(self.distance, theme.muted_style() if shown.stale else "")
        self.heading.setText(text.heading)
        self.turn.setText(text.turn)
        _style(
            self.turn, theme.muted_style() if shown.stale else f"color: {theme.color('ok')};" if text.turn_ok else ""
        )
        self.eta.setText(text.eta)
        self.age.setText(text.age)
        self.rigs.setText(text.rigs)
        self.rigs.setToolTip(text.rigs_tip)
        warned = text.rigs_tone in ("warn", "danger")
        _style(self.rigs, f"color: {theme.color(text.rigs_tone)};" + (" font-weight: 600;" if warned else ""))
        self.message.setText(text.message)
        _style(
            self.message,
            f"color: {theme.color('ok')}; font-weight: 600;" if text.glyph == CHECK_GLYPH else theme.muted_style(),
        )
        guiding = shown.state != guide.OFF
        self.next_button.setEnabled(guiding and len(shown.route.unreached) > 1)
        self.copy_button.setEnabled(shown.step is not None)
        self.setVisible(guiding)
        self._fit()

    def widths(self) -> tuple[int, int, int]:
        """Ce que la ligne demande : ce qui reste toujours (la flèche, la distance, le virage, la portée des foreuses,
        les boutons, le nom de l'étape coupé à `STEP_ROOM`), puis le cap à suivre, puis la durée."""
        text = self.text
        layout = self.layout()
        margins = layout.contentsMargins()
        spacing = layout.spacing()
        fixed = [self.arrow, self.copy_button, self.route_button, self.next_button, self.stop_button]
        shown = ((self.distance, text.distance), (self.turn, text.turn), (self.age, text.age), (self.rigs, text.rigs))
        fixed += [widget for widget, value in shown if value]
        base = sum(widget.sizeHint().width() for widget in fixed) + spacing * len(fixed)
        base += margins.left() + margins.right()
        if text.step:
            base += min(self.step.sizeHint().width(), STEP_ROOM) + spacing
        if text.message:
            base += min(self.message.sizeHint().width(), STEP_ROOM * 2) + spacing
        heading = self.heading.sizeHint().width() + spacing if text.heading else 0
        eta = self.eta.sizeHint().width() + spacing if text.eta else 0
        return base, heading, eta

    def _fit(self) -> None:
        """Ce qui tient sur la ligne : la flèche, la distance et le virage toujours ; la durée part d'abord, puis le cap
        à suivre passe dans l'infobulle de la flèche ; le nom de l'étape se coupe par « … » au-delà."""
        text = self.text
        self.step.setVisible(bool(text.step))
        self.message.setVisible(bool(text.message))
        shown = ((self.distance, text.distance), (self.turn, text.turn), (self.age, text.age), (self.rigs, text.rigs))
        for widget, value in shown:
            widget.setVisible(bool(value))
        base, heading, eta = self.widths()
        room = self.width() if self.width() > 0 else 1 << 16
        show_heading = bool(text.heading) and base + heading <= room
        show_eta = bool(text.eta) and show_heading and base + heading + eta <= room
        self.heading.setVisible(show_heading)
        self.eta.setVisible(show_eta)
        tip = text.tip if show_heading else " · ".join(part for part in (text.heading, text.turn, text.eta) if part)
        self.arrow.setToolTip(tip)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        self._fit()


# --- la mini-boussole -------------------------------------------------------------------------------------------------


class GuideMini(QWidget):
    """La mini-boussole (section 2.4) : environ 240 × 88 px, toujours au premier plan, qui ne prend jamais le focus
    (`Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus`,
    `WA_ShowWithoutActivating`) : la flèche (40 px), la distance, le virage, le nom du but en petit ; dans le Rhino
    pendant une sortie, une ligne de plus, la portée de tes foreuses dans ses couleurs (D232 : « foreuse la plus
    lointaine à 3,8 km », la phrase entière et depuis quand la plus lointaine n'a pas été récoltée en infobulle), qui
    l'allonge d'autant. Elle se déplace en la tirant ; sa place se mémorise (`ui:guide_mini_geometry`). Sans parent :
    elle reste quand la fenêtre d'Emerit est réduite ou dans la zone de notification."""

    FLAGS = (
        Qt.WindowType.Tool
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.WindowDoesNotAcceptFocus
    )

    def __init__(self, actions: GuideActions) -> None:
        super().__init__(None, self.FLAGS)
        self.actions = actions
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("Emerit")
        self.setFixedSize(MINI_SIZE)
        self.setToolTip(tr(MINI_TIP))
        self.frame = QFrame(self)
        self.frame.setObjectName("guideMini")
        self.frame.setGeometry(0, 0, MINI_SIZE.width(), MINI_SIZE.height())
        outer = QVBoxLayout(self.frame)
        outer.setContentsMargins(8, 6, 10, 6)
        outer.setSpacing(MINI_RIGS_SPACING)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.arrow = ArrowGlyph(MINI_ARROW)
        row.addWidget(self.arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.setSpacing(0)
        self.big = ElidedLabel()
        theme.set_font(self.big, "display")
        self.middle = ElidedLabel()
        theme.set_font(self.middle, "body", bold=True)
        self.small = ElidedLabel()
        theme.set_font(self.small, "caption")
        self.age = ElidedLabel()
        theme.set_font(self.age, "caption")
        self.age.setVisible(False)
        # la portée de tes foreuses (D232), sur toute la largeur, sous le reste ; absente hors sortie du Rhino
        self.rigs = ElidedLabel()
        theme.set_font(self.rigs, "body")
        self.rigs.setVisible(False)
        for label in (self.big, self.middle, self.small, self.age, self.rigs):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        for label in (self.big, self.middle, self.small, self.age):
            column.addWidget(label)
        row.addLayout(column, 1)
        outer.addLayout(row, 1)
        outer.addWidget(self.rigs)
        self._press: QPoint | None = None
        self._placed = False
        self.restyle()

    def restyle(self) -> None:
        p = theme.palette()
        self.frame.setStyleSheet(
            f"QFrame#guideMini {{ background: {p.card}; border: 1px solid {p.border}; border-radius: 6px; }}"
        )
        self.small.setStyleSheet(theme.muted_style())
        self.age.setStyleSheet(theme.muted_style())

    def show_view(self, shown: guide.GuideView) -> None:
        glyph, tone, big, middle, small = mini_text(shown)
        self.arrow.set_glyph(glyph, tone)
        self.big.setText(big)
        _style(self.big, theme.muted_style() if shown.stale else "")
        self.middle.setText(middle)
        ink = theme.color("ok") if tone == "ok" else theme.color("muted") if tone == "muted" else ""
        _style(self.middle, f"color: {ink};" if ink else "")
        self.small.setText(small)
        self.age.setText(present.position_age_text(shown.age) if shown.stale and shown.state != guide.OFF else "")
        self.age.setVisible(bool(self.age.text()))
        self._show_rigs(mini_rigs(shown, self.actions.main.engine.clock()))

    def _show_rigs(self, line: dict[str, str] | None) -> None:
        """La portée de tes foreuses (D232) : sa ligne, dont les mots disent le niveau (« ⚠ » au-delà de 3,5 km,
        « reviens » au-delà de 4,2 km) et que la couleur double (gris, avertissement, danger, en gras
        passé l'avertissement), la phrase entière en infobulle ; la boussole s'allonge pour elle et reprend ses 88 px
        quand elle part."""
        tip = tr(MINI_TIP)
        if line is not None:
            self.rigs.setText(line["short"])
            warned = line["tone"] in ("warn", "danger")
            _style(self.rigs, f"color: {theme.color(line['tone'])};" + (" font-weight: 600;" if warned else ""))
            tip = "\n".join((line["text"], line["tip"], tip))
        if self.toolTip() != tip:  # la boussole se refait à la seconde : l'infobulle ne change qu'avec son texte
            self.setToolTip(tip)
        self.rigs.setVisible(line is not None)
        extra = self.rigs.sizeHint().height() + MINI_RIGS_SPACING if line is not None else 0
        if self.age.text():
            extra += self.age.sizeHint().height()
        height = MINI_SIZE.height() + extra
        if self.height() != height:
            self.setFixedSize(MINI_SIZE.width(), height)
            self.frame.setGeometry(0, 0, MINI_SIZE.width(), height)

    def appear(self) -> None:
        """Montrée sans jamais prendre la main (le jeu garde le clavier) ; à sa place mémorisée la première fois."""
        if not self._placed:
            self.move(self._stored_place() or self._default_place())
            self._placed = True
        if not self.isVisible():
            self.show()

    def _areas(self) -> list[QRect]:
        return [screen.availableGeometry() for screen in QGuiApplication.screens()]

    def _stored_place(self) -> QPoint | None:
        text = self.actions.main._ui_state(MINI_GEOMETRY_KEY) or ""
        try:
            x, y = (int(part) for part in text.split(","))
        except ValueError:
            return None
        rect = QRect(QPoint(x, y), MINI_SIZE)
        inside = any(area.contains(rect.center()) for area in self._areas())
        return rect.topLeft() if inside else None  # un écran débranché depuis : la place par défaut

    def _default_place(self) -> QPoint:
        """En haut à droite de l'écran de la fenêtre d'Emerit, loin du centre où le jeu se lit."""
        main = self.actions.main
        screen = main.screen() if isinstance(main, QWidget) else None
        screen = screen or QGuiApplication.primaryScreen()
        if screen is None:
            return QPoint(40, 120)
        area = screen.availableGeometry()
        return QPoint(area.right() - MINI_SIZE.width() - 40, area.top() + 120)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._press)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if self._press is not None and event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            self.remember()
        super().mouseReleaseEvent(event)

    def remember(self) -> None:
        """Sa place, là où tu l'as tirée (méta `ui:guide_mini_geometry`)."""
        place = self.pos()
        self.actions.main._persist(MINI_GEOMETRY_KEY, f"{place.x()},{place.y()}")


# --- l'éditeur d'itinéraire --------------------------------------------------------------------------------------

HANDLE, NUMBER, MARK, NAME, DISTANCE, DEPOSITS, UP, DOWN, REMOVE = range(9)
KEY_ROLE = int(Qt.ItemDataRole.UserRole)
GLYPH_COLUMNS = (HANDLE, MARK, UP, DOWN, REMOVE)  # un glyphe chacune, à largeur fixe : le nom garde la place
GLYPH_COLUMN_WIDTH = 22


def drop_index(row: int, indicator: QAbstractItemView.DropIndicatorPosition, count: int, source: int) -> int:
    """La place finale d'une étape tirée de `source` et lâchée sur `row` (au-dessus, dessous, sur elle, ou dans le vide
    après la dernière), une fois l'étape retirée de sa place d'origine."""
    position = QAbstractItemView.DropIndicatorPosition
    if row < 0 or indicator == position.OnViewport:
        target = count
    elif indicator == position.BelowItem:
        target = row + 1
    else:
        target = row
    if source < target:
        target -= 1
    return max(0, min(target, count - 1))


class RouteTable(QTableWidget):
    """La liste des étapes : tirer la poignée ≡ (glisser-déposer) ou Alt+↑ / Alt+↓ réordonne ; Entrée y guide, comme un
    double-clic, et Suppr retire l'étape, comme ✕ ; la liste ne se réordonne jamais elle-même : elle
    demande (`moved`, `nudged`, `chosen`, `removed`), le moteur range, l'éditeur se refait."""

    moved = Signal(int, int)  # la ligne tirée, sa place finale
    nudged = Signal(int, int)  # la ligne choisie, −1 ou +1
    chosen = Signal(int)  # Entrée : la ligne choisie devient l'étape en cours
    removed = Signal(int)  # Suppr : la ligne choisie quitte l'itinéraire

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, REMOVE + 1, parent)
        self.horizontalHeader().setVisible(False)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.movable: Callable[[int], bool] = lambda _row: True
        self._from_handle = False
        header = self.horizontalHeader()
        header.setMinimumSectionSize(GLYPH_COLUMN_WIDTH)
        for column in range(REMOVE + 1):
            mode = QHeaderView.ResizeMode.ResizeToContents
            if column in GLYPH_COLUMNS:
                mode = QHeaderView.ResizeMode.Fixed
            elif column == NAME:
                mode = QHeaderView.ResizeMode.Stretch
            header.setSectionResizeMode(column, mode)
        for column in GLYPH_COLUMNS:
            self.setColumnWidth(column, GLYPH_COLUMN_WIDTH)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        index = self.indexAt(event.position().toPoint())
        self._from_handle = index.isValid() and index.column() == HANDLE and self.movable(index.row())
        super().mousePressEvent(event)

    def startDrag(self, actions: Any) -> None:  # noqa: N802 - API Qt
        if self._from_handle:  # seule la poignée tire une étape (un clic sur ↑ ↓ ✕ qui glisse ne déplace rien)
            super().startDrag(actions)

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if event.source() is self:
            super().dragEnterEvent(event)
        else:
            event.ignore()

    def dragMoveEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        if event.source() is self:
            super().dragMoveEvent(event)
        else:
            event.ignore()

    def dropEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        source = self.currentRow()
        target = drop_index(
            self.indexAt(event.position().toPoint()).row(), self.dropIndicatorPosition(), self.rowCount(), source
        )
        event.setDropAction(Qt.DropAction.IgnoreAction)  # la liste ne bouge rien d'elle-même : le moteur range
        event.accept()
        if 0 <= source != target:
            QTimer.singleShot(0, lambda: self.moved.emit(source, target))

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        row = self.currentRow()
        if event.modifiers() == Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if row >= 0:
                self.nudged.emit(row, -1 if event.key() == Qt.Key.Key_Up else 1)
            event.accept()
            return
        bare = event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
        if bare and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Delete):
            if row >= 0:
                (self.removed if event.key() == Qt.Key.Key_Delete else self.chosen).emit(row)
            event.accept()
            return
        super().keyPressEvent(event)


class RouteEditor(QWidget):
    """L'éditeur d'itinéraire (section 2.7), partagé : la liste ordonnée des étapes (≡, numéro, ✓ atteinte ou ➤ en
    cours, le nom, la distance de toi ou après l'étape d'avant, les minerais, ↑ ↓ ✕), le total et la durée à ta vitesse
    du moment, le gain d'« Optimiser l'ordre » et « Annuler », puis « Optimiser l'ordre », « Inverser », « Vider »
    (confirmé), « + Tous les emplacements à exploiter » (dans la facette « Au sol » : `spots` rend ceux du corps de
    l'onglet et le rayon du corps), « Recommencer », « Démarrer » / « Reprendre ». Double-clic : aller ici. `body` : le
    corps de l'onglet de la facette ; une étape sur lui ne le redit pas (« Emplacement 3 »)."""

    def __init__(
        self,
        actions: GuideActions,
        *,
        spots: Callable[[], tuple[list[guide.Step], float | None]] | None = None,
        body: Callable[[], str | None] | None = None,
        coordinates: bool = False,
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.actions = actions
        self.spots = spots
        self.body = body or (lambda: None)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self.empty = QLabel(tr(EMPTY_ROUTE_WORDS))
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet(theme.muted_style())
        column.addWidget(self.empty)
        self.table = RouteTable()
        if compact:
            self.table.setMinimumHeight(40)
        self.table.movable = self._movable
        self.table.moved.connect(self._moved)
        self.table.nudged.connect(self._nudged)
        self.table.chosen.connect(lambda row: self._double_clicked(row, NAME))
        self.table.removed.connect(lambda row: self._clicked(row, REMOVE))
        self.table.cellClicked.connect(self._clicked)
        self.table.cellDoubleClicked.connect(self._double_clicked)
        column.addWidget(self.table, 1)
        self.total = QLabel("")
        self.total.setStyleSheet(theme.muted_style())
        column.addWidget(self.total)
        gain_row = QHBoxLayout()
        self.gain = QLabel("")
        self.gain.setWordWrap(True)
        self.undo_button = QPushButton(i18n.interface().pgettext("défaire", "Annuler"))
        self.undo_button.clicked.connect(self.actions.undo)
        gain_row.addWidget(self.gain, 1)
        gain_row.addWidget(self.undo_button)
        self.gain_box = QWidget()
        self.gain_box.setLayout(gain_row)
        gain_row.setContentsMargins(0, 0, 0, 0)
        controls = WrappingWidget()
        controls_column = QVBoxLayout(controls)
        controls_column.setContentsMargins(0, 0, 0, 0)
        controls_column.setSpacing(4)
        controls_column.addWidget(self.gain_box)
        buttons = FlowLayout(spacing=4)
        self.optimise_button = self._button(tr(OPTIMISE_WORDS), tr(OPTIMISE_TIP), self._optimise)
        self.reverse_button = self._button(tr(REVERSE_WORDS), tr(REVERSE_TIP), self.actions.reverse)
        self.clear_button = self._button(tr(CLEAR_WORDS), "", self.actions.clear)  # la question part de la fenêtre
        self.all_button = self._button(tr(ALL_SPOTS_WORDS), tr(ALL_SPOTS_TIP), self._add_all)
        self.all_button.setParent(controls)
        self.all_button.setVisible(spots is not None)
        self.restart_button = self._button(tr(RESTART_WORDS), tr(RESTART_TIP), self.actions.restart)
        self.start_button = self._button(tr(START_WORDS), tr(START_TIP), self.actions.start)
        # « Aller à des coordonnées… » (Ctrl+G) : dans la fenêtre surgissante, où aucun champ ne les attend
        self.coordinates_button = self._button(tr(GO_COORDINATES_WORDS), tr(GO_COORDINATES_TIP), self._coordinates)
        self.coordinates_button.setParent(controls)
        self.coordinates_button.setVisible(coordinates)
        for button in (
            self.optimise_button,
            self.reverse_button,
            self.clear_button,
            self.all_button,
            self.restart_button,
            self.start_button,
            self.coordinates_button,
        ):
            buttons.addWidget(button)
        holder = WrappingWidget()
        holder.setLayout(buttons)
        controls_column.addWidget(holder)
        self.controls_scroll: QScrollArea | None = None
        if compact:
            self.controls_scroll = QScrollArea()
            self.controls_scroll.setWidgetResizable(True)
            self.controls_scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.controls_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.controls_scroll.setMinimumHeight(54)
            self.controls_scroll.setMaximumHeight(140)
            self.controls_scroll.setWidget(controls)
            column.addWidget(self.controls_scroll)
            for widget in (controls, *controls.findChildren(QWidget)):
                widget.installEventFilter(self)
        else:
            column.addWidget(controls)
        self.route = guide.Route()
        self.keys: list[int] = []
        actions.route_changed.connect(self.show_route)
        actions.updated.connect(self.show_view)
        self.show_route(actions.route)
        self.show_view(actions.view)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.LayoutRequest):
            QTimer.singleShot(0, self, self._reveal_focused_control)
        return super().eventFilter(watched, event)

    def _reveal_focused_control(self) -> None:
        focused = self.focusWidget()
        if (
            self.controls_scroll is not None
            and focused is not None
            and focused.hasFocus()
            and self.controls_scroll.widget().isAncestorOf(focused)
        ):
            self.controls_scroll.ensureWidgetVisible(focused, 0, 0)

    @staticmethod
    def _button(text: str, tip: str, slot: Callable[[], Any]) -> QPushButton:
        button = QPushButton(text)
        if tip:
            button.setToolTip(tip)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def _movable(self, row: int) -> bool:
        return 0 <= row < len(self.route.steps) and not self.route.steps[row].reached

    def _key(self, row: int) -> int | None:
        return self.keys[row] if 0 <= row < len(self.keys) else None

    def show_route(self, route: guide.Route) -> None:
        """L'itinéraire, ligne par ligne, dans son ordre ; la ligne choisie reste choisie (par son étape)."""
        chosen = self._key(self.table.currentRow())
        self.route = route
        self.keys = [step.key for step in route.steps]
        muted = QColor(theme.color("muted"))
        accent = QColor(theme.color("accent"))
        ok = QColor(theme.color("ok"))
        head = route.reached_count
        shown_body = self.body()
        single = len({step.body for step in route.steps}) == 1  # un seul corps : le nom de l'étape suffit
        self.table.setRowCount(len(route.steps))
        for row, step in enumerate(route.steps):
            movable = not step.reached
            bare = step.body == shown_body if shown_body else single
            label = step_name(step) if bare else step_label(step)
            current = step.key == route.current and not step.reached
            details = deposits_text(step.deposits) if step.deposits else ""
            cells = {
                HANDLE: ("≡" if movable else "", tr(HANDLE_TIP) if movable else ""),
                NUMBER: (str(row + 1), ""),
                MARK: (CHECK_GLYPH if step.reached else "➤" if current else "", ""),
                NAME: (
                    label,
                    tr(ROW_TIP).format(coordinates_text(step.latitude, step.longitude), details or step_label(step)),
                ),
                DISTANCE: (tr(REACHED_WORDS) if step.reached else "", ""),
                DEPOSITS: (details, details),
                UP: ("↑" if movable and row > head else "", tr(UP_TIP) if movable and row > head else ""),
                DOWN: (
                    "↓" if movable and row < len(route.steps) - 1 else "",
                    tr(DOWN_TIP) if movable and row < len(route.steps) - 1 else "",
                ),
                REMOVE: ("✕", tr(REMOVE_TIP)),
            }
            for column, (text, tip) in cells.items():
                item = QTableWidgetItem(text)
                if tip:
                    item.setToolTip(tip)
                if column == NAME:
                    item.setData(KEY_ROLE, step.key)
                if step.reached:
                    item.setForeground(muted)
                elif column == MARK and current:
                    item.setForeground(accent)
                elif column in (HANDLE, UP, DOWN, REMOVE):
                    item.setForeground(muted)
                if column == MARK and step.reached:
                    item.setForeground(ok)
                if column in (HANDLE, MARK, UP, DOWN, REMOVE, NUMBER):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == DISTANCE:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)
        if chosen in self.keys:
            self.table.selectRow(self.keys.index(chosen))
        unreached = len(route.unreached)
        self.table.setVisible(bool(route.steps))
        self.empty.setVisible(not route.steps)
        self.optimise_button.setEnabled(unreached >= 2)
        self.reverse_button.setEnabled(unreached >= 2)
        self.clear_button.setEnabled(bool(route.steps))
        self.restart_button.setVisible(head > 0)
        self.start_button.setText(tr(RESUME_WORDS) if route.paused is not None else tr(START_WORDS))
        self.start_button.setVisible(not route.guiding and unreached > 0)
        self._show_gain(route)
        self._arrange()

    def _show_gain(self, route: guide.Route) -> None:
        if route.undo is None:
            self.gain_box.setVisible(False)
            return
        if route.gain is None:
            self.gain.setText(tr(REORDERED_WORDS))
            self.undo_button.setVisible(True)
        else:
            after, before = route.gain
            better = after < before - 1.0
            if better:
                self.gain.setText(tr(OPTIMISED_WORDS).format(distance_text(after), distance_text(before)))
            else:
                self.gain.setText(tr(SHORTEST_WORDS).format(distance_text(after)))
            self.undo_button.setVisible(better)
        self.gain_box.setVisible(True)

    def show_view(self, shown: guide.GuideView) -> None:
        """À la seconde : les distances (de toi à l'étape en cours, puis d'une étape à la suivante) et le total."""
        if shown.route is not self.route and shown.route != self.route:
            self.show_route(shown.route)
        legs = guide.legs(
            self.route, shown.status if shown.position_compatible else None, system_address=shown.system_address
        )
        known = 0.0
        measured = False
        for row, key in enumerate(self.keys):
            leg = legs.get(key)
            if leg is None:
                continue
            if leg.distance is not None:
                words = FROM_YOU_WORDS if leg.from_you else AFTER_WORDS
                text = tr(words).format(distance_text(leg.distance))
                known += leg.distance
                measured = True
            elif leg.other_body:
                text = tr(OTHER_BODY_WORDS)
            else:
                text = ""
            item = self.table.item(row, DISTANCE)
            if item is not None and item.text() != text:
                item.setText(text)
        if measured:
            speed = shown.speed
            self.total.setText(
                tr(TOTAL_ETA_WORDS).format(distance_text(known), duration_text(known / speed))
                if speed
                else tr(TOTAL_WORDS).format(distance_text(known))
            )
        else:
            self.total.setText("")
        self.total.setVisible(measured)

    def _arrange(self) -> None:
        """Étroit (la colonne de la facette), sans les minerais : le nom prend la place ; large (la fenêtre
        surgissante), le nom entier et les minerais coupés par « … » au besoin."""
        narrow = self.width() < EDITOR_WIDE
        self.table.setColumnHidden(DEPOSITS, narrow)
        header = self.table.horizontalHeader()
        stretch, fitted = (NAME, DEPOSITS) if narrow else (DEPOSITS, NAME)
        header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(fitted, QHeaderView.ResizeMode.ResizeToContents)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        self._arrange()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().showEvent(event)
        self.actions.watch(self, True)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().hideEvent(event)
        self.actions.watch(self, False)

    def _moved(self, source: int, target: int) -> None:
        key = self._key(source)
        if key is not None:
            self.actions.move(key, target)
            self._select(key)

    def _nudged(self, row: int, delta: int) -> None:
        key = self._key(row)
        if key is not None:
            self.actions.move_by(key, delta)
            self._select(key)

    def _select(self, key: int) -> None:
        if key in self.keys:
            self.table.selectRow(self.keys.index(key))

    def _clicked(self, row: int, column: int) -> None:
        key = self._key(row)
        if key is None:
            return
        movable = self._movable(row)
        if column == UP and movable and row > self.route.reached_count:
            self._nudged(row, -1)
        elif column == DOWN and movable and row < len(self.keys) - 1:
            self._nudged(row, 1)
        elif column == REMOVE:
            self.actions.remove(key)

    def _double_clicked(self, row: int, column: int) -> None:
        key = self._key(row)
        if key is not None and column not in (HANDLE, UP, DOWN, REMOVE):
            self.actions.set_current(key)

    def _optimise(self) -> None:
        radius = self.spots()[1] if self.spots is not None else None
        self.actions.optimise(radius)

    def _add_all(self) -> None:
        if self.spots is not None:
            self.actions.add_many(self.spots()[0])

    def _coordinates(self) -> None:
        popup = self.window()
        if isinstance(popup, RoutePopup):
            popup.close()  # le dialogue prend la main : la fenêtre surgissante se ferme d'elle-même
        self.actions.open_coordinates()


class RoutePopup(QFrame):
    """L'éditeur en fenêtre surgissante, depuis « Itinéraire ▾ » de la barre ; un clic à côté la ferme."""

    def __init__(self, actions: GuideActions) -> None:
        super().__init__(None, Qt.WindowType.Popup)
        self.setObjectName("routePopup")
        p = theme.palette()
        self.setStyleSheet(f"QFrame#routePopup {{ background: {p.card}; border: 1px solid {p.border}; }}")
        column = QVBoxLayout(self)
        column.setContentsMargins(10, 8, 10, 8)
        title = QLabel(tr(ROUTE_WORDS))
        theme.set_font(title, "subtitle")
        column.addWidget(title)
        self.editor = RouteEditor(actions, coordinates=True)
        column.addWidget(self.editor, 1)

    def open_under(self, anchor: QWidget) -> None:
        size = QSize(620, 380)
        place = anchor.mapToGlobal(QPoint(anchor.width() - size.width(), anchor.height()))
        screen = anchor.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            place.setX(max(area.left(), min(place.x(), area.right() - size.width())))
            place.setY(max(area.top(), min(place.y(), area.bottom() - size.height())))
        self.resize(size)
        self.move(place)
        self.show()


# --- le champ de coordonnées --------------------------------------------------------------------------------------


class CoordinatesField(QWidget):
    """Le champ de coordonnées partagé (section 2.5) : la forme simple en exemple (« -36,2150 / 70,6123 » en
    français, « -36.2150 / 70.6123 » en anglais), toutes les formes de la section 7 acceptées (l'infobulle les dit),
    la lecture dessous dès que la saisie est lisible (« lu : -36,2150 / 70,6123 »), l'erreur sinon ; « Ici » (ta
    position), « ➤ » (y aller) et « + » (à l'itinéraire). `place` rend le corps des coordonnées (None : à choisir)."""

    go_requested = Signal(float, float)
    add_requested = Signal(float, float)

    def __init__(self, *, place: Callable[[], str | None] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.place = place or (lambda: None)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(coordinates_text(-36.2150, 70.6123))  # la seule forme simple, dans ta langue
        self.edit.setToolTip(tr(FIELD_TIP))
        self.edit.setMinimumWidth(170)
        self.edit.textChanged.connect(self._show_reading)
        row.addWidget(self.edit, 1)
        self.here_button = QToolButton()
        self.here_button.setText(tr(HERE_WORDS))
        self.here_button.setToolTip(tr(HERE_FIELD_TIP))
        row.addWidget(self.here_button)
        self.go_button = _tool("➤", "", self.go)
        self.add_button = _tool("+", "", self.add)
        row.addWidget(self.go_button)
        row.addWidget(self.add_button)
        column.addLayout(row)
        self.readout = WrapLabel("")
        self.readout.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_font(self.readout, "caption")
        column.addWidget(self.readout)
        self._show_reading()

    # ce que la saisie « Au sol » attendait d'un `QLineEdit`
    def text(self) -> str:
        return self.edit.text()

    def setText(self, text: str) -> None:  # noqa: N802 - API Qt
        self.edit.setText(text)

    def clear(self) -> None:
        self.edit.clear()
        self._show_reading()

    def reading(self) -> tuple[tuple[float, float] | None, str | None]:
        return ground.read_coordinates(self.edit.text())

    def position(self) -> tuple[float, float] | None:
        return self.reading()[0]

    def validate(self, *, required: bool = False, missing_words: str | None = None) -> bool:
        """Show one field-owned validation result; callers own focus and whether a point is required."""
        position, problem = self.reading()
        self._show_reading()
        if problem is not None:
            return False
        if position is not None or not required:
            return True
        self.readout.setText(tr(missing_words or REQUIRED_COORDINATES_WORDS))
        self.readout.setStyleSheet(f"color: {theme.color('danger')};")
        return False

    def _show_reading(self, *_args: Any) -> None:
        position, problem = self.reading()
        self.readout.setStyleSheet(theme.muted_style())
        if position is not None:
            self.readout.setText(tr(READ_WORDS).format(coordinates_text(*position)))
        elif problem is not None:
            self.readout.setText(tr(AMBIGUOUS_WORDS if problem == ground.AMBIGUOUS else BAD_WORDS))
            self.readout.setStyleSheet(f"color: {theme.color('danger')};")
        else:
            self.readout.setText("")
        self.sync_place()

    def sync_place(self) -> None:
        """Les infobulles de ➤ et + disent sur quel corps ; sans corps ni position lisible, ils attendent."""
        body = self.place()
        ready = self.position() is not None and bool(body)
        for button, words in ((self.go_button, FIELD_GO_TIP), (self.add_button, FIELD_ADD_TIP)):
            button.setEnabled(ready)
            button.setToolTip(tr(words).format(body) if body else tr(FIELD_NO_BODY_TIP))

    def go(self) -> None:
        position = self.position()
        if position is not None and self.place():
            self.go_requested.emit(*position)

    def add(self) -> None:
        position = self.position()
        if position is not None and self.place():
            self.add_requested.emit(*position)


class CoordinatesDialog(QDialog):
    """Enter a point in a frozen system context; Go is the only default action."""

    def __init__(self, actions: GuideActions, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.actions = actions
        self.system_address: int | None = None
        self.system_name: str | None = None
        self.records: list[dict[str, Any]] = []
        self._selected_body: str | None = None
        self.setWindowTitle(tr(DIALOG_TITLE))
        column = QVBoxLayout(self)
        self.context = QLabel("")
        self.context.setWordWrap(True)
        column.addWidget(self.context)
        row = QHBoxLayout()
        label = QLabel(tr(BODY_WORDS))
        row.addWidget(label)
        self.body = QComboBox()
        self.body.setEditable(True)
        self.body.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.body.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.body.setToolTip(tr(BODY_TIP))
        self.body.editTextChanged.connect(self._body_edited)
        self.body.activated.connect(self._body_selected)
        label.setBuddy(self.body)
        row.addWidget(self.body, 1)
        column.addLayout(row)
        self.body_note = QLabel("")
        self.body_note.setWordWrap(True)
        self.body_note.setStyleSheet(theme.muted_style())
        column.addWidget(self.body_note)
        self.field = CoordinatesField(place=self._body_name)
        self.field.go_button.hide()
        self.field.add_button.hide()
        self.field.here_button.clicked.connect(self.take_here)
        self.field.go_requested.connect(self.go)
        self.field.add_requested.connect(self.add)
        self.field.edit.textChanged.connect(self._sync)
        column.addWidget(self.field)
        self.position_note = QLabel("")
        self.position_note.setWordWrap(True)
        self.position_note.setStyleSheet(theme.muted_style())
        self.position_note.hide()
        column.addWidget(self.position_note)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setStyleSheet(f"color: {theme.color('warn')};")
        column.addWidget(self.message)
        buttons = QHBoxLayout()
        self.go_button = QPushButton(f"➤ {tr(GO_WORDS)}")
        self.go_button.setDefault(True)
        self.go_button.clicked.connect(self.field.go)
        buttons.addWidget(self.go_button)
        self.add_button = QPushButton(f"+ {tr(ADD_WORDS)}")
        self.add_button.setAutoDefault(False)
        self.add_button.clicked.connect(self.field.add)
        buttons.addWidget(self.add_button)
        buttons.addStretch(1)
        self.close_button = QPushButton(tr(CLOSE_WORDS))
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.close_button)
        column.addLayout(buttons)
        self.position_timer = QTimer(self)
        self.position_timer.setInterval(TICK_MS)
        self.position_timer.timeout.connect(self._sync_position)
        self.resize(600, self.sizeHint().height())

    def _status(self) -> Any:
        try:
            return self.actions.engine.surface_status()
        except Exception:  # noqa: BLE001 - sans position lisible : le corps reste à écrire
            return None

    def _live(self) -> dict[str, Any]:
        return self.actions.engine.live.snapshot(self.actions.engine.clock())

    def _resolved_body(self) -> guide.CoordinateBody:
        return guide.coordinate_body(self.body.currentText(), self.records, self._selected_body)

    def _body_name(self) -> str | None:
        result = self._resolved_body()
        return result.name if result.problem is None else None

    def _body_edited(self, *_args: Any) -> None:
        self._selected_body = None
        self._sync()

    def _body_selected(self, index: int) -> None:
        self._selected_body = self.body.itemData(index)
        self._sync()

    def _sync(self, *_args: Any) -> None:
        if not hasattr(self, "field") or not hasattr(self, "go_button"):
            return
        result = self._resolved_body()
        if result.problem == "empty":
            note = tr(NO_BODY_WORDS)
        elif result.problem == "ambiguous":
            note = tr(BODY_AMBIGUOUS_WORDS)
        elif result.problem == "non_landable":
            note = tr(BODY_NOT_LANDABLE_WORDS).format(result.name)
        else:
            note = "" if result.known else tr(BODY_UNKNOWN_WORDS)
        self.body_note.setText(note)
        self.field.sync_place()
        ready = self.field.position() is not None and result.problem is None
        self.go_button.setEnabled(ready)
        self.add_button.setEnabled(ready)
        self.message.clear()
        self._sync_position()

    def _sync_position(self) -> None:
        """Refresh only the position's availability and age, never the entered point or frozen context."""
        status = self._status()
        compatible = self._can_copy(status)
        self.field.here_button.setEnabled(compatible)
        age = guide.position_age(status, self.actions.engine.clock())
        note = present.position_age_text(age) if compatible and guide.position_stale(age) else ""
        self.position_note.setText(note)
        self.position_note.setVisible(bool(note))

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._sync_position()
        self.position_timer.start()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.position_timer.stop()
        super().hideEvent(event)

    def _can_copy(self, status: Any) -> bool:
        if not guide.located(status):
            return False
        live = self._live()
        address = guide.position_system_address(status, live)
        if self.system_address is not None:
            if address != self.system_address:
                return False
        elif live.get("system_address") is not None:
            return False
        body = self.body.currentText().strip()
        return not body or guide.same_body(body, status.body)

    def _shown_panel(self) -> Any:
        """La facette « Au sol » à l'écran, s'il y en a une : son corps et son système valent pour les coordonnées."""
        main = self.actions.main
        current = main.tabs.currentWidget() if hasattr(main, "tabs") else None
        panel = getattr(current, "ground_panel", None)
        if panel is not None and getattr(current, "facet", lambda: "")() == "ground" and panel.address is not None:
            return panel
        return None

    def prepare(self) -> None:
        """Reset the form and choose the visible ground facet before a coherent live position."""
        self.system_address = self.system_name = None
        self.records = []
        self._selected_body = None
        self.body.clear()
        self.body.setEditText("")
        self.field.clear()
        status = self._status()
        panel = self._shown_panel()
        body = ""
        if panel is not None:
            self.system_address, self.system_name = panel.address, panel.system_name
            body = str(panel.body or "")
        else:
            live = self._live()
            address = live.get("system_address")
            if isinstance(address, int) and not isinstance(address, bool):
                self.system_address, self.system_name = address, live.get("star_system")
                if guide.position_system_address(status, live) == address:
                    body = str(status.body)
        if self.system_address is not None:
            self.records = self.actions.engine.coordinate_bodies(self.system_address)
        for record in self.records:
            if record.get("landable") == 1 or (record.get("mining_locations") or 0) > 0:
                name = str(record["body_name"])
                self.body.addItem(name, name)
        self.body.setCurrentIndex(-1)
        self.body.setEditText(body)
        self.context.setText(
            tr(CONTEXT_WORDS).format(self.system_name or self.system_address)
            if self.system_address is not None
            else tr(CONTEXT_UNKNOWN_WORDS)
        )
        self._sync()
        focus = self.field.edit if body else self.body.lineEdit()
        focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def target(self, latitude: float, longitude: float) -> guide.Step | None:
        """Validate the gesture; unknown names never inherit the context's address or radius."""
        if not guide.valid_coordinates(latitude, longitude):
            self.message.setText(tr(BAD_WORDS))
            return None
        result = self._resolved_body()
        if result.problem is not None:
            self._sync()
            return None
        status = self._status()
        address = self.system_address if result.known else None
        system = self.system_name if result.known else None
        radius = None
        if result.known and self._can_copy(status):
            radius = status.radius
        return guide.point(result.name, latitude, longitude, system_address=address, system=system, radius=radius)

    def take_here(self) -> None:
        status = self._status()
        body = self.body.currentText().strip()
        if status is None or not guide.located(status):
            self.message.setText(tr(UNKNOWN_WORDS))
            return
        if body and not guide.same_body(status.body, body):
            self.message.setText(tr(NOT_ON_BODY_WORDS).format(body))
            return
        if not self._can_copy(status):
            self.message.setText(tr(POSITION_CONTEXT_WORDS))
            return
        self.body.setEditText(str(status.body))
        self.field.setText(coordinates_text(status.latitude, status.longitude))
        self.message.setText("")

    def go(self, latitude: float, longitude: float) -> None:
        found = self.target(latitude, longitude)
        if found is not None:
            self.actions.go_to(found)
            self.accept()

    def add(self, latitude: float, longitude: float) -> None:
        found = self.target(latitude, longitude)
        if found is not None:
            self.actions.add(found)
            step = self.actions.in_route(found)
            self.message.setText(
                tr(IN_ROUTE_WORDS).format(self.actions.route.position(step.key)) if step is not None else ""
            )


# --- les Réglages, la ligne de l'écran Ici, la pose dans la fenêtre ------------------------------------------------


def settings_box(main: Any) -> QGroupBox:
    """Réglages › « Guidage au sol » : « Mini-boussole au premier plan pendant un guidage », allumé par défaut."""
    box = QGroupBox(tr(SETTINGS_TITLE))
    column = QVBoxLayout(box)
    check = QCheckBox(tr(MINI_SETTING_WORDS))
    check.setToolTip(tr(MINI_SETTING_TIP))
    check.setChecked(main.guide.mini_enabled)
    check.toggled.connect(main.guide.set_mini_enabled)
    column.addWidget(check)
    note = QLabel(tr(MINI_SETTING_NOTE))
    note.setWordWrap(True)
    note.setStyleSheet(theme.muted_style())
    column.addWidget(note)
    main.guide_mini_check = check
    return box


def mining_link(todo: dict[str, Any], engine: Any, address: int | None, system: str | None) -> dict[str, Any]:
    """La ligne « Session de minage » de l'écran Ici, quand tu es posé sur un corps de ce système où un emplacement à
    exploiter est noté : « ➤ emplacement 3, le plus proche à exploiter » (U4), un lien qui y guide. Calculé avec la
    fiche, hors de l'interface (aucun widget ici)."""
    if address is None:
        return todo
    session = next(
        (task for group in todo.get("groups") or [] for task in group["tasks"] if task.get("kind") == "session"),
        None,
    )
    if session is None:
        return todo
    try:
        found = engine.nearest_workable_spot(int(address))
    except Exception:  # noqa: BLE001 - le lien n'est qu'une aide : la fiche reste
        log.debug("emplacement le plus proche illisible", exc_info=True)
        return todo
    if not found:
        return todo
    spot = found["spot"]
    target = guide.point(
        spot.body,
        float(spot.latitude),
        float(spot.longitude),
        kind="spot",
        system_address=int(address),
        system=system,
        spot_id=spot.id,
        number=spot.number,
        deposits=spot.deposits,
        radius=found.get("radius"),
    )
    session["link"] = {
        "text": tr(MINING_LINK_WORDS).format(step_name(target, capital=False)),
        "context": target.body,
        "step": target,
    }
    return todo


def install(main: Any) -> GuideActions:
    """Le guidage dans la fenêtre : les actions et leur état (`main.guide`), la barre sous la barre des écrans et
    au-dessus des bandeaux (posée devant la bannière : la barre des écrans vient se mettre au-dessus d'elle), Ctrl+G ;
    la mini-boussole viendra avec le premier guidage."""
    actions = GuideActions(main)
    bar = GuideBar(actions)
    column = main._frame_column
    column.insertWidget(column.indexOf(main.banner), bar)
    actions.bar = bar
    shortcut = QShortcut(QKeySequence("Ctrl+G"), main)
    shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
    shortcut.activated.connect(actions.open_coordinates)
    actions.shortcut = shortcut  # type: ignore[attr-defined]
    menu = main.context_bar.actions_menu
    coordinate_action = QAction(menu)
    coordinate_action.triggered.connect(actions.open_coordinates)
    menu.addAction(coordinate_action)

    def label_menu() -> None:
        coordinate_action.setText(f"{tr(GO_COORDINATES_WORDS)}\tCtrl+G")

    menu.aboutToShow.connect(label_menu)
    label_menu()
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(actions.close_mini)
    actions.on_event()
    return actions
