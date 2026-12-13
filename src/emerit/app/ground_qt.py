# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ground survey and contextual entry for a system's landable bodies.

Grouped location rows unfold into deposits, harvests and screenshots to identify. Guidance actions, inferred rig
range and dated positions use the existing ground and guide models. The route editor remains beside the table.

The entry form opens when the player starts an entry or uses a surface vehicle on the selected body. Edit, + Deposit
and New remain visible while its fields are collapsed. Ore checkboxes, manual numbers, individual depletion and
screenshot proposals share the same draft. Drafts are suspended separately for each system and body in memory; replacing
edited fields asks first. A successful write clears only the unchanged entry that requested it. Game data and
derived observations are computed outside Qt, in emerit.ground, emerit.guide and the application engine.
"""

from __future__ import annotations

import html
import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QStringListModel, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QKeySequence, QPainter, QShortcut, QTextDocument
from PySide6.QtWidgets import (
    QAbstractSlider,
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QSplitterHandle,
    QTabBar,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import catalog, ground, guide, i18n, terms
from emerit.app import ground_feedback, guide_qt, present, tables_view, theme, track_view
from emerit.app.fit import NO_LOSS_WIDTH, FlowLayout, ScrollBody, WrapLabel, WrappingWidget, pair, rich
from emerit.app.guide_qt import coordinates_text, deposit_name, deposits_text, distance_text
from emerit.app.sheet_cache import ProjectionKey, ReadingState, SheetCache, register_types
from emerit.app.system_menu import ENTER_KEY
from emerit.app.tables_qt import TEXT_CAP, ColumnTools, DataTable
from emerit.i18n import N_, Nn_, tr
from emerit.journal.status import SurfaceStatus
from emerit.powerplay import parse_timestamp

LIVE_MS = 1000  # la ligne en direct et les distances suivent ta position, à la seconde, quand la facette est montrée
log = logging.getLogger(__name__)
register_types(ground.RigRange, SurfaceStatus)
# les deux actions du guidage (D220), juste après le numéro : toujours visibles, même à 944 px
GO_GLYPH, ADD_GLYPH = "➤", "+"
FOLD_CLOSED, FOLD_OPEN = "▸", "▾"  # une ligne repliée sur ses gisements, ou dépliée (D229)
COLUMNS = (
    N_("N°"),
    GO_GLYPH,
    ADD_GLYPH,
    N_("Minerais"),
    N_("Coordonnées"),
    N_("Distance"),
    N_("Direction"),
    N_("Récoltes"),
    N_("Dernière"),
    N_("État"),
    N_("Note"),
)
NUMBER_COLUMN, GO_COLUMN, ADD_COLUMN, DEPOSITS_COLUMN, COORDINATES_COLUMN = 0, 1, 2, 3, 4
DISTANCE_COLUMN, DIRECTION_COLUMN, HARVESTS_COLUMN, LAST_COLUMN, STATE_COLUMN, NOTE_COLUMN = 5, 6, 7, 8, 9, 10
COLUMN_TIPS = {
    NUMBER_COLUMN: N_("Le numéro de l'emplacement ; un clic sur « ▸ 17 » montre ses gisements (A, B…), dessous"),
    GO_COLUMN: N_("Y aller : guider vers cette ligne, depuis ta position"),
    ADD_COLUMN: N_("Ajouter à l'itinéraire ; « ✓ 3 » : déjà l'étape 3"),
    DEPOSITS_COLUMN: N_(
        "Les minerais et gisements de l'emplacement ; déplie sa ligne pour voir chaque gisement et les captures F10."
    ),
    COORDINATES_COLUMN: N_("La latitude et la longitude de cette ligne ; une capture F10 conserve sa propre position."),
    DISTANCE_COLUMN: N_(
        "La distance depuis ta dernière position lue sur ce corps ; une alerte précise aussi la distance de cette"
        " ligne à la position supposée de foreuse la plus lointaine, si elle est connue."
    ),
    DIRECTION_COLUMN: N_(
        "La flèche : où tourner depuis ton cap ; le nombre : le cap à suivre, celui de la boussole du jeu"
    ),
    HARVESTS_COLUMN: N_(
        "Tes récoltes à cette ligne : leur nombre, les tonnes et, pour l'emplacement, les foreuses vues au travail"
        " en même temps."
    ),
    LAST_COLUMN: N_(
        "Le temps écoulé depuis le dernier relevé ou la dernière modification de cette ligne ; une capture F10 garde"
        " son propre instant."
    ),
    STATE_COLUMN: N_("L'état de cette ligne ; coche Épuisé sur un gisement pour le marquer sans changer les autres."),
    NOTE_COLUMN: N_("Ta note sur cette ligne ; elle reste propre à l'emplacement, au gisement ou à la capture F10."),
}
TABLE_COLUMNS_KEY = "table_columns:ground"
# méta `ui:` : le choix du joueur pour la colonne « Itinéraire » de la facette, dépliée (« 1 ») ou repliée (« 0 ») ;
# vide, l'itinéraire reste replié (sa colonne prenait 360 px même vide)
ROUTE_KEY = "ground_route"
ROUTE_COUNT_WORDS = N_("Itinéraire ({0})")
ROUTE_TOGGLE_TIP = N_(
    "Montre ou replie l'itinéraire, à côté du tableau ; vide, il reste replié, et s'ouvre de lui-même à ta première"
    " étape"
)
ROUTE_COLUMN_WIDTH = 360
# les colonnes de texte qui se coupent par « … » quand le tableau ne tient pas, et leur largeur au plus
# bas (leur en-tête, au moins) : les autres gardent celle de leur contenu, des chiffres et des glyphes
SHRINKING_FLOORS = {DEPOSITS_COLUMN: 140, NOTE_COLUMN: 80}
ENTRY_WORDS = N_("Saisie ({0})")
ENTRY_DIRTY_WORDS = N_("Saisie ({0}) · non enregistrée")
ENTRY_TIP = N_("Ouvre ou replie les champs ; le compteur indique les minerais choisis dans la saisie.")
ENTRY_RESIZE_HELP = N_("Fais glisser la séparation pour agrandir la saisie.")
ENTRY_HEIGHT_NAME = N_("Hauteur de la saisie")
ENTRY_HEIGHT_TIP = N_("↑ : agrandir la saisie ; ↓ : la réduire ; Origine : taille initiale.")
REPLACE_TITLE = N_("Remplacer la saisie ?")
REPLACE_WORDS = N_("Cette action remplacera tes modifications non enregistrées. Les abandonner ?")
REPLACE_POSITION_TITLE = N_("Remplacer les coordonnées ?")
REPLACE_POSITION_WORDS = N_(
    "Ta saisie contient déjà d'autres coordonnées. Les remplacer par ta position lue ? Les autres champs restent."
)
EDIT_WORDS = N_("Modifier")
EDIT_TIP = N_("Ouvre la ligne choisie dans la saisie : emplacement, gisement ou capture à qualifier.")
NEW_DEPOSIT_UNAVAILABLE = N_(
    "Choisis une ligne, ou utilise un véhicule de surface sur ce corps pour noter un gisement à ta position."
)
ENTRY_MEMORY_WORDS = N_(
    "La saisie reste conservée par système et corps pendant cette session ; enregistre-la avant de fermer"
    " l'application."
)
ENTRY_RESULTS_WORDS = Nn_("{0} · {1} résultat", "{0} · {1} résultats")
LINE_RESULTS_WORDS = N_("Résultats ({0})")
RETRY_READ_WORDS = N_("Réessayer la lecture")
READ_LOADING_WORDS = N_("Lecture des relevés de {0} en cours…")
READ_ERROR_WORDS = N_("La lecture des relevés de {0} n'a pas abouti. Réessaie la lecture.")
READ_OLD_WORDS = N_("Les relevés affichés de {0} ne sont pas actualisés.")
MISSING_SPOT_IN_READING_WORDS = N_("Cet emplacement ne figure pas dans les derniers relevés reçus pour ce corps.")
MISSING_DEPOSIT_IN_READING_WORDS = N_("Ce gisement ne figure pas dans les derniers relevés reçus pour ce corps.")
READ_CONTEXT_WORDS = N_("Choisis un système pour consulter ses relevés au sol.")
STATE_SAVED_WORDS = N_("État du gisement {0}, emplacement {1}, enregistré.")
RESULT_SPOT_WORDS = N_("emplacement {0}")
RESULT_DEPOSIT_WORDS = N_("gisement {0}, emplacement {1}")
STATE_LABELS = {"exhausted": N_("épuisé"), "skip": N_("sans intérêt")}
VEHICLE_WORDS = {
    "srv": N_("en véhicule de surface"),
    "foot": N_("à pied"),
    "ship": N_("dans ton vaisseau"),
    "fighter": N_("en chasseur"),
}
BODY_ANNOUNCED_WORDS = Nn_("{0} annoncé", "{0} annoncés")
BODY_TAB_TIP = N_("{0} — Emplacements numérotés notés : {1}. Emplacements annoncés par le corps : {2}.")
BODY_TAB_UNKNOWN_TIP = N_("{0} — Emplacements numérotés notés : {1}. Total annoncé inconnu.")
HARVEST_WORDS = Nn_("{0} récolte · {1} t", "{0} récoltes · {1} t")
DRILLS_WORDS = Nn_("{0} foreuse", "{0} foreuses")
LIVE_HERE_WORDS = N_("Tu es sur {0}, {1} : {2}, ton cap {3}°")
READ_HERE_WORDS = N_("{0}, {1} : {2}, ton cap {3}°")
NEAREST_WORDS = N_("emplacement {0} à {1}")
LOOSE_NEAREST_WORDS = N_("récoltes à numéroter à {0}")
TARGET_WORDS = N_("ta cible en jeu : {0}")
AWAY_WORDS = N_("Tu n'es sur aucun corps de ce système : les distances et le cap viennent quand tu y es.")
NO_STATUS_WORDS = N_(
    "Ta position n'est pas encore lue : les distances et le cap apparaîtront lorsque le jeu la fournira."
)
EMPTY_WORDS = N_(
    "Aucun {0} connu dans ce système. Un corps les annonce quand tu le cartographies (ses"
    " signaux) ; les données importées de Spansh peuvent aussi les renseigner. « Ma position » prépare une saisie"
    " là où tu es posé."
)
EMPTY_CHOOSE_WORDS = N_(
    "Aucun {0} connu dans ce système : choisis un corps dans « Autres corps » pour y"
    " noter un relevé. Un corps annonce ses emplacements quand tu le cartographies (ses signaux)."
)
# les autres corps posables du système (D236) : au choix, sans attendre leurs emplacements
OTHER_BODIES_WORDS = N_("Autres corps ({0}) ▾")
OTHER_BODIES_TIP = N_(
    "Les autres corps posables du système que la base connaît (tes scans, Spansh) : en choisir un l'ouvre ici, pour y"
    " noter un relevé avant même que ses emplacements soient connus"
)
OTHER_BODY_ITEM_WORDS = N_("{0} · {1} · {2} ls")
LOOSE_WORDS = N_("à numéroter")
HERE_TIP = N_("Ta position sur ce corps, fournie par le jeu, et le numéro de ta cible en jeu quand c'est un {0}")
NUMBER_TAKEN_WORDS = N_("le numéro {0} est déjà pris sur {1}")
EXISTING_LOCATION_WORDS = N_(
    "L'emplacement {0} existe déjà : ce relevé ajoutera un gisement, avec ses propres coordonnées."
)
ADD_DEPOSIT_WORDS = N_("Ajouter le gisement")
SINGLE_DEPOSIT_ORE_WORDS = N_("Un gisement porte un seul minerai : garde-en un dans la saisie.")
PROPOSED_WORDS = N_("À renseigner")
PROPOSED_TIP = N_("Numéro proposé d'après le total annoncé : clique pour le renseigner, rien n'est encore noté.")
UNKNOWN_NUMBERS_WORDS = N_(
    "Nombre d'emplacements inconnu : utilise Nouveau, un numéro ou Ma position pour noter un relevé."
)
MULTIPLE_ORES_WORDS = N_("Ressources de l'emplacement · plusieurs choix possibles")
SINGLE_ORE_WORDS = N_("Minerai du gisement · un seul choix")
OTHER_ORES_WORDS = N_("Autres minerais ({0})")
SEEN_ORES_WORDS = N_("Vus")
POSSIBLE_ORES_WORDS = N_("Possibles")
DEPLETED_WORDS = N_("Épuisé")
DEPLETED_TIP = N_("Ce gisement est épuisé ; décoche pour le remettre à exploiter. Les récoltes restent.")
COORDINATES_BAD_WORDS = N_("coordonnées illisibles : écris « -36,2150 / 70,6123 »")
NOT_HERE_WORDS = N_("tu n'es pas sur {0} : « Ma position » prend ta position sur le corps de l'onglet")
NO_BODY_WORDS = N_("choisis d'abord un corps (les onglets des corps)")
DELETE_WORDS = N_("Supprimer l'emplacement {0} de {1} ? Tes récoltes restent ; elles redeviennent à numéroter.")
DELETE_SPOT_TITLE = N_("Supprimer l'emplacement")
# l'en-tête du corps (D229) : ses emplacements, les minerais vus, ceux que son type admet
SUMMARY_LOCATIONS_WORDS = Nn_("{0} emplacement", "{0} emplacements")
SUMMARY_NOTED_WORDS = Nn_("{0} noté", "{0} notés")
SUMMARY_VISITED_WORDS = Nn_("{0} visité", "{0} visités")
SEEN_WORDS = N_("minerais vus : {0}")
NONE_SEEN_WORDS = N_("aucun minerai vu")
POSSIBLE_WORDS = N_("possibles ({0}) : {1}")
POSSIBLE_COUNT = 3
MORE_POSSIBLE_WORDS = Nn_("{0} autre ▸", "{0} autres ▸")
MORE_POSSIBLE_TIP = Nn_(
    "Afficher {0} autre minerai possible sur ce corps", "Afficher {0} autres minerais possibles sur ce corps"
)
LESS_POSSIBLE_WORDS = N_("Réduire ▴")
LESS_POSSIBLE_TIP = N_("Replier la liste des minerais possibles sur ce corps")
SUMMARY_TIP = N_(
    "Les emplacements que le corps annonce (ses signaux), ceux que tu as notés, ceux où tu as récolté ; les minerais"
    " vus sur le corps (récoltés, saisis à un emplacement ou un gisement, qualifiés d'une capture), que le score compte"
    " à plein ; puis ceux que son type admet, au plus bas (une foreuse) tant que tu ne les y as pas vus."
)
# le meilleur prix du système ne compte pas les marchés écartés dans « Marchés » (D243) : la dépendance est dite ici
EXCLUDED_PRICES_TIP = N_(
    "Le meilleur prix dans le système ne compte pas les marchés que tu as écartés dans la facette « Marchés » : {0}"
)
# la même dépendance, visible dans l'en-tête et non plus seulement en infobulle : les prix montrés changent avec elle
EXCLUDED_PRICES_WORDS = Nn_("prix sans {1}, écarté dans « Marchés »", "prix sans {1}, écartés dans « Marchés »")
POSSIBLE_TIP = N_(
    "Possibles pour un corps {0} (liste des hotspots de surface du jeu), du meilleur prix de vente dans le système au"
    " moins bon, puis au prix moyen galactique ceux qu'aucune station du système n'achète : {1}"
)
PRICED_WORDS = N_("{0} ({1})")  # « Alexandrite (205 k cr) » : un minerai et son prix moyen galactique (D232)
# le meilleur prix de vente dans le système (D236) : dans l'en-tête, en infobulle (avec sa station), dans la saisie
SYSTEM_PRICED_WORDS = N_("{0} ({1} ici)")  # « Platine (245 k cr ici) »
SYSTEM_PRICED_TIP_WORDS = N_("{0} ({1}, {2})")
MEAN_PRICED_WORDS = N_("{0} (≈ {1})")  # « Uranium (≈ 7 138 cr) » : personne ne l'achète dans le système
SYSTEM_ITEM_WORDS = N_("{0} — {1}/t, {2}")
MEAN_ITEM_WORDS = N_("{0} — ≈ {1}/t, moyenne galactique")
# la ligne d'un emplacement dit tous ses gisements (D237), et un gisement ajouté se voit
DEPOSITS_COUNT_WORDS = Nn_("{0} gisement", "{0} gisements")
DEPOSIT_ADDED_WORDS = N_("gisement ajouté à l'emplacement {0}")
DEPOSIT_ADDED_NEAR_WORDS = N_("gisement ajouté à l'emplacement {0}, à {1} du gisement {2}")
DEPOSIT_LOOSE_ADDED_WORDS = N_("gisement ajouté sur {0}, à numéroter")
# les gisements, une ligne chacun sous leur emplacement (D229)
DEPOSIT_ROW_WORDS = N_("· {0} : {1}")  # « · A : Iridium »
SOURCE_WORDS = {ground.SCANNER: N_("saisi"), ground.SCREENSHOT: N_("capture")}
CAPTURE_ROW_WORDS = N_("capture F10 à qualifier")
MATCHED_CAPTURE_WORDS = N_("F10 · {1} → {0}")
MATCHED_CAPTURE_SUMMARY = N_("capture F10 associée à {0} · {1}")
MATCHED_CAPTURE_TIP = N_(
    "Rapprochement automatique avec les récoltes d'un seul minerai. La capture garde ses coordonnées et son instant ;"
    " elle ne compte pas comme un autre gisement."
)
PROPOSAL_ROW_WORDS = N_("capture F10 · à {0} de {1}")  # « capture F10 · à 60 m de B » : sa mise à jour proposée
CAPTURE_TIP = N_(
    "Une capture d'écran (F10) prise pendant ta sortie : le point GPS d'un gisement à extraire. Un clic : son minerai à"
    " choisir, dans la saisie ; « Supprimer… » si elle ne sert pas."
)
HARVEST_DEPOSIT_TIP = N_(
    "Un gisement de tes récoltes : celles à moins de {0} de son centre, ses foreuses à plus de 30 m l'une de l'autre."
    " Double-clic : le noter (son état, ta note)."
)
# les foreuses actives d'un gisement (D242) : celles que tes récoltes y ont vues travailler en même temps, au plus ;
# toutes celles du Rhino, ou un nombre qu'il prend au moins
DEPOSIT_DRILLS_TIP = Nn_(
    "Foreuses actives : {0} au plus y a travaillé à la fois (le {1}) ; ce gisement en prend au moins autant.",
    "Foreuses actives : {0} au plus y ont travaillé en même temps (le {1}) ; ce gisement en prend au moins autant.",
)
DEPOSIT_DRILLS_FULL_TIP = N_("Foreuses actives : {0} y ont travaillé en même temps (le {1}), toutes celles du Rhino.")
# la ligne d'un emplacement dit en infobulle les foreuses actives de chacun de ses gisements (D242)
SPOT_DRILLS_TIP = Nn_(
    "Au plus {0} foreuse au travail à la fois à cet emplacement ; par gisement : {1}",
    "Au plus {0} foreuses au travail en même temps à cet emplacement ; par gisement : {1}",
)
DEPOSIT_DRILLS_ITEM_WORDS = N_("{0} {1}")  # « A 6 » : la lettre d'un gisement et ses foreuses actives
BEYOND_RIGS_TIP = N_(
    "À {0} de la position supposée de foreuse la plus lointaine : si elle est encore posée, y aller en la laissant"
    " dépasserait sa portée de {1}."
)
BEYOND_HERE_TIP = N_("À plus de {0} de toi : aucune foreuse posée ici ne tiendra si tu y vas en la laissant.")
BEYOND_RIGS_WORDS = N_("{0} des foreuses supposées")
BEYOND_HERE_WORDS = N_("portée depuis la position lue")
# la saisie d'un gisement (D229)
NEW_DEPOSIT_WORDS = N_("Nouveau gisement de l'emplacement {0}")
NEW_LOOSE_DEPOSIT_WORDS = N_("Nouveau gisement, emplacement à numéroter")
DEPOSIT_TITLE_WORDS = N_("Gisement {0} de l'emplacement {1}")
LOOSE_DEPOSIT_TITLE_WORDS = N_("Gisement {0}, emplacement à numéroter")
CAPTURE_TITLE_WORDS = N_("Capture F10 à qualifier, emplacement {0}")
LOOSE_CAPTURE_TITLE_WORDS = N_("Capture F10 à qualifier, emplacement à numéroter")
MATCHED_CAPTURE_TITLE = N_("Capture F10 associée, emplacement {0}")
LOOSE_MATCHED_CAPTURE_TITLE = N_("Capture F10 associée, emplacement à numéroter")
NEW_DEPOSIT_BUTTON_WORDS = N_("+ Gisement")
NEW_DEPOSIT_TIP = N_(
    "Un gisement de la ligne choisie (un emplacement, ou des récoltes à numéroter) : sa position et son minerai"
)
NEW_DEPOSIT_MENU_WORDS = N_("+ Gisement…")
NOTE_HERE_WORDS = N_("Noter ici")
NOTE_HERE_TIP = N_("Un gisement à ta position, à l'emplacement {0} : son minerai")
NOTE_HERE_LOOSE_TIP = N_("Un gisement à ta position : son minerai")
# « Noter ici » loin de tout emplacement (D232) : sous un emplacement à numéroter, et pourquoi
NOTE_HERE_TO_NUMBER_TIP = N_(
    "Un gisement à ta position, sous un emplacement à numéroter (aucun emplacement noté à moins de {0}) : son minerai"
)
NOTE_HERE_BEYOND_TIP = N_(
    "Un gisement à ta position, sous un emplacement à numéroter : l'emplacement {0} de ta sortie est à {1}, au-delà de"
    " la portée de tes foreuses ({2}), et aucun emplacement noté n'est à moins de {3}"
)
CHOOSE_ROW_WORDS = N_("choisis d'abord la ligne d'un emplacement dans le tableau")
RESELECT_ROW_WORDS = N_(
    "La ligne a peut-être changé ou disparu. Resélectionne-la si elle existe ;"
    " sinon, copie ton brouillon avant une nouvelle saisie."
)
NO_POSITION_WORDS = N_("un gisement a besoin de sa position : « Ma position », ou ses coordonnées")
NO_ORE_WORDS = N_("choisis le minerai du gisement")
DEPOSIT_SAVED_WORDS = N_("gisement enregistré sur {0}")
# « Supprimer », le mot du glossaire pour une saisie ; « Retirer de l'itinéraire » reste à une étape
DEPOSIT_DELETE_TITLE = N_("Supprimer le gisement")
DEPOSIT_DELETE_WORDS = N_("Supprimer ce gisement de {0} ?")
CAPTURE_DELETE_WORDS = N_("Supprimer cette capture de {0} ? Elle ne revient pas.")
QUALIFY_MENU_WORDS = N_("Qualifier la capture…")
EDIT_CAPTURE_MENU_WORDS = N_("Modifier la capture…")
EDIT_DEPOSIT_MENU_WORDS = N_("Modifier le gisement…")
REMOVE_DEPOSIT_MENU_WORDS = N_("Supprimer…")
# les gestes d'une ligne au clavier, et dans son menu, la touche à côté (comme le menu d'un système)
EDIT_SPOT_MENU_WORDS = N_("Modifier l'emplacement…")
NUMBER_SPOT_MENU_WORDS = N_("Numéroter l'emplacement…")
UNFOLD_MENU_WORDS = N_("Déplier")
FOLD_MENU_WORDS = N_("Replier")
DELETE_SPOT_MENU_WORDS = N_("Supprimer l'emplacement…")
SPACE_KEY = N_("Espace")
DELETE_KEY = N_("Suppr")
# ce qu'une capture tout près d'un gisement connu propose (D229)
UPDATE_WORDS = N_("À {0} du gisement {1} ({2}, noté) : il prend la position de la capture ?")
SAME_WORDS = N_("À {0} du gisement {1} de tes récoltes ({2}) : c'est le même ?")
UPDATE_BUTTON_WORDS = N_("Mettre à jour {0}")
SAME_BUTTON_WORDS = N_("C'est le même")
APART_BUTTON_WORDS = N_("Ajouter à part")
APART_TIP = N_("Un gisement de plus : choisis son minerai, puis « Enregistrer »")
UPDATED_WORDS = N_("gisement {0} mis à jour à la position de la capture")
SAME_DONE_WORDS = N_("capture retirée : c'est le gisement {0}")
MATCHED_CAPTURE_DETAILS = N_("Capture associée au gisement {0}, à {2} de la capture : {1} constaté dans ses récoltes.")
SEPARATE_CAPTURE_WORDS = N_("Capture gardée à part : le rapprochement automatique est désactivé.")
ALLOW_CAPTURE_MATCH_WORDS = N_("Autoriser le rapprochement")
ALLOW_CAPTURE_MATCH_TIP = N_("Associe la capture uniquement si un seul gisement et un seul minerai correspondent.")
CAPTURE_MATCH_ALLOWED = N_("rapprochement automatique autorisé pour cette capture")
UNCERTAIN_CAPTURE_MATCH = N_("Rapprochement incertain : vérifie le gisement et le minerai avant de confirmer.")


def _reading_origin(reading: dict[str, Any]) -> str:
    source = {"journal": tr("journal de bord"), "eddn": "EDDN", "spansh": "Spansh"}.get(
        reading["source"], tr("source inconnue")
    )
    date = tr("date inconnue")
    if reading.get("observed_at"):
        try:
            date = i18n.interface().date_time(parse_timestamp(reading["observed_at"]).astimezone(), year=True)
        except (ValueError, OverflowError):
            pass
    return tr("{0}, {1}").format(source, date)


def _geology_words(info: dict[str, Any], seen: set[str]) -> tuple[str, str]:
    reading = info.get("volcanism")
    if not reading:
        return tr("Volcanisme inconnu"), ""
    kind = terms.term("volcanism", reading["kind"])
    if reading.get("intensity"):
        kind = tr("{0} (intensité : {1})").format(kind, terms.term("volcanism_intensity", reading["intensity"]))
    label = tr("Volcanisme : {0} · {1}").format(kind, _reading_origin(reading))
    survey = info.get("survey")
    if not survey or survey["commodity"] in seen:
        return label, ""
    mineral = deposit_name(survey["commodity"])
    advice = tr("{0} à prospecter, présence à confirmer").format(mineral)
    evidence = tr(
        "Étude de Dunn Actual sur les sites où ce minerai était présent. "
        "Avec ce volcanisme, la médiane était de {0} gisements par site ({1} sites sur {2} corps). "
        "Sans volcanisme, elle était de {3} ({4} sites sur {5} corps). "
        "Le nombre de foreuses et le score restent inchangés."
    ).format(
        survey["median_deposits"],
        survey["locations"],
        survey["bodies"],
        survey["nonvolcanic_median"],
        survey["nonvolcanic_locations"],
        survey["nonvolcanic_bodies"],
    )
    return tr("{0} · {1}").format(advice, label), evidence


def _hours_since(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        return max((datetime.now(UTC) - parse_timestamp(stamp)).total_seconds() / 3600, 0.0)
    except ValueError:
        return None


def drills_text(count: int) -> str:
    """« 6 foreuses », « 1 foreuse »."""
    return i18n.interface().ntr(*DRILLS_WORDS, count).format(count)


def _harvest_tonnes_text(value: Any, ui: i18n.Lang) -> Any:
    """Group native quantities while preserving foreign objects for their original format slot."""
    if type(value) is not int and type(value) is not float:
        return value
    text = f"{value:,}"
    return text.replace(",", i18n.THIN_SPACE).replace(".", ",") if ui.source else text


def harvest_text(harvest: dict[str, Any] | None, *, drills: bool = True) -> str:
    """« 45 récoltes · 479 t · 6 foreuses » ; « - » sans récolte. Sans `drills`, les récoltes et les tonnes seules
    (la ligne d'un gisement dit ses foreuses actives dans son nom, D242)."""
    harvest = harvest or {}
    if not harvest.get("harvests"):
        return "-"
    ui = i18n.interface()
    count = int(harvest["harvests"])
    parts = [
        ui.ntr(*HARVEST_WORDS, count).format(
            f"{count:,}".replace(",", i18n.THIN_SPACE if ui.source else ","),
            _harvest_tonnes_text(harvest.get("tonnes") or 0, ui),
        )
    ]
    working = int(harvest.get("drills") or 0)
    if drills and working:
        parts.append(drills_text(working))
    return " · ".join(parts)


def deposit_drills(child: dict[str, Any]) -> int:
    """Les foreuses actives d'un gisement (D242) : celles que tes récoltes y ont vues travailler en même temps, au plus
    (`ground.drill_peak` sur ses récoltes) ; 0 sans récolte."""
    return int((child.get("harvest") or {}).get("drills") or 0)


def deposit_text(child: dict[str, Any]) -> str:
    """Le minerai d'un gisement, sous sa ligne, et ses foreuses actives (D242) : « · A : Iridium · 6 foreuses »,
    « · B : Iridium · scanner », « capture F10 à qualifier », « capture F10 · à 60 m de B » (sa mise à jour proposée :
    la saisie la dit en entier)."""
    if child.get("kind") == ground.MATCHED_CAPTURE:
        association = child["association"]
        return tr(MATCHED_CAPTURE_WORDS).format(association["letter"], deposit_name(association["commodity"]))
    if child.get("kind") == ground.CAPTURE:
        proposal = child.get("proposal")
        if proposal:
            return tr(PROPOSAL_ROW_WORDS).format(distance_text(proposal["distance"]), proposal["letter"])
        return tr(CAPTURE_ROW_WORDS)
    if child.get("kind") == ground.HARVEST:
        commodities = (child.get("harvest") or {}).get("commodities") or []
        ores = deposits_text([ground.Deposit(commodity) for commodity, _tonnes in commodities])
    else:
        ores = deposits_text([ground.Deposit(child["commodity"])])
    text = tr(DEPOSIT_ROW_WORDS).format(child.get("letter") or "?", ores)
    working = deposit_drills(child)
    if working:
        text = f"{text} · {drills_text(working)}"
    source = SOURCE_WORDS.get(str(child.get("kind")))
    return f"{text} · {tr(source)}" if source else text


def deposit_drills_tip(child: dict[str, Any], carried: int) -> str:
    """Describe the observed simultaneous rig count as a lower bound, or as the full set carried."""
    working = deposit_drills(child)
    if not working:
        return ""
    ui = i18n.interface()
    at = (child.get("harvest") or {}).get("drills_at")
    try:
        day = ui.date(parse_timestamp(str(at)).astimezone()) if at else "?"
    except ValueError:
        day = "?"
    if working >= max(1, carried):
        return tr(DEPOSIT_DRILLS_FULL_TIP).format(working, day)
    return ui.ntr(*DEPOSIT_DRILLS_TIP, working).format(working, day)


def spot_drills_tip(entry: dict[str, Any]) -> str:
    """La ligne d'un emplacement repliée, en infobulle de ses récoltes (D242) : « Au plus 6 foreuses au travail en même
    temps à cet emplacement ; par gisement : A 6, B 1 » ; vide quand moins de deux de ses gisements ont des foreuses (le
    chiffre de la ligne dit déjà tout : un chiffre ne s'écrit qu'une fois)."""
    working = int((entry.get("harvest") or {}).get("drills") or 0)
    if not working:
        return ""
    each = [
        tr(DEPOSIT_DRILLS_ITEM_WORDS).format(child.get("letter") or "?", deposit_drills(child))
        for child in entry.get("children") or []
        if deposit_drills(child)
    ]
    if len(each) < 2:
        return ""
    return i18n.interface().ntr(*SPOT_DRILLS_TIP, working).format(working, ", ".join(each))


def by_value(commodities: Any, prices: dict[str, Any], system: dict[str, Any] | None = None) -> list[str]:
    """Sort local buyers first by descending bid, then by galactic price, with unknown prices last."""
    system = system or {}

    def here(commodity: str) -> int:
        held = system.get(commodity)
        return int(held["price"]) if held else 0

    return sorted(
        set(commodities),
        key=lambda c: (
            c not in system,
            -here(c),
            c not in prices,
            -int(prices.get(c) or 0),
            deposit_name(c).casefold(),
        ),
    )


def priced_name(commodity: str, prices: dict[str, Any], system: dict[str, Any], *, station: bool = False) -> str:
    """Format a commodity with its observed local price and optional buyer, its approximate fallback price, or its
    name alone when no price is known.
    """
    ui = i18n.interface()
    name = deposit_name(commodity)
    held = system.get(commodity)
    if held:
        if station:
            return tr(SYSTEM_PRICED_TIP_WORDS).format(name, ui.credits(held["price"]), held["station"])
        return tr(SYSTEM_PRICED_WORDS).format(name, ui.credits(held["price"]))
    if commodity in prices:
        return tr(MEAN_PRICED_WORDS).format(name, ui.credits(prices[commodity]))
    return name


def merged_deposits(noted: Sequence[ground.Deposit], gathered: Sequence[ground.Deposit]) -> list[ground.Deposit]:
    """Ce que dit la ligne d'un emplacement (D237) : ses minerais notés à la main, dans leur ordre (D215) ; puis les
    minerais de ses gisements qu'il ne nomme pas."""
    named = {deposit.commodity for deposit in noted}
    return [*noted, *(deposit for deposit in gathered if deposit.commodity not in named)]


def children_deposits(entry: dict[str, Any]) -> tuple[list[ground.Deposit], int]:
    """Return the minerals and deposit count for an extraction site. Order minerals by the number of deposits and
    leave unqualified captures out of the count.
    """
    counts: dict[str, int] = {}
    found = 0
    for child in entry.get("children") or []:
        if ground.is_capture(child):
            continue
        if child.get("kind") == ground.HARVEST:
            commodities = [c for c, _tonnes in (child.get("harvest") or {}).get("commodities") or []]
        else:
            commodities = [child["commodity"]] if child.get("commodity") else []
        if not commodities:
            continue
        found += 1
        for commodity in commodities:
            counts[commodity] = counts.get(commodity, 0) + 1
    deposits = [
        ground.Deposit(commodity)
        for commodity in sorted(counts, key=lambda c: (-counts[c], deposit_name(c).casefold()))
    ]
    return deposits, found


def foldable(entry: dict[str, Any]) -> bool:
    """Every physical child can be opened to declare its own state, even at the parent's coordinates."""
    return bool(entry.get("children"))


class GroundTable(DataTable):
    """Share column controls and sizing while GroundPanel owns row identities and grouped sorting."""

    def __init__(self, main: Any) -> None:
        super().__init__(main, facet="ground", columns_key=TABLE_COLUMNS_KEY, row_actions=False)
        self.setColumnCount(len(COLUMNS))
        self.numeric = frozenset(set(range(len(COLUMNS))) - set(SHRINKING_FLOORS))
        self.required_columns = frozenset({NUMBER_COLUMN, GO_COLUMN, ADD_COLUMN, DEPOSITS_COLUMN})

    def update_headers(self) -> None:
        """Keep language-independent preference keys and translated help for every ground column."""
        self.keys = list(COLUMNS)
        self.labels = [tr(column) for column in COLUMNS]
        self.helps = [tr(COLUMN_TIPS[column]) for column in range(len(COLUMNS))]
        self.setHorizontalHeaderLabels(self.labels)
        for column, tip in enumerate(self.helps):
            self.horizontalHeaderItem(column).setToolTip(tip)

    def refresh_columns(self, rows: Sequence[Sequence[Any]]) -> None:
        """Use all body rows, including folded children, and honour explicit visibility choices."""
        self._sync_choices()
        self.empty = tables_view.empty_columns(rows, self.columnCount())
        self._show_columns()
        self._measure()

    def _sync_choices(self) -> bool:
        """Share pending choices between sheets without reading an older SQLite value."""
        pending = getattr(self.main, "_persisted", {})
        if self.columns_key not in pending:
            return False
        choices = tables_view.read_choices(pending[self.columns_key])
        changed = choices != self.choices
        self.choices = choices
        return changed

    def set_column_shown(self, index: int, shown: bool) -> None:
        """Merge a gesture with the latest choice made in another ground sheet."""
        self._sync_choices()
        super().set_column_shown(index, shown)

    def columns_menu(self, parent: QWidget | None = None) -> QMenu:
        """Reflect another sheet's pending choice even before this sheet refreshes."""
        if self._sync_choices():
            self._show_columns()
            self._measure()
        return super().columns_menu(parent)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self._sync_choices():
            self._show_columns()
            self._measure()

    def _measure(self) -> None:
        """Retain complete numbers and glyphs, and the established ground text floors."""
        header = self.horizontalHeader()
        fitting, self._fitting = self._fitting, True
        indicator = header.isSortIndicatorShown()
        try:
            header.setSortIndicatorShown(False)
            self.resizeColumnsToContents()
            heads = [header.sectionSizeFromContents(column).width() for column in range(self.columnCount())]
            self._natural = [
                0 if self.isColumnHidden(column) else self.columnWidth(column) for column in range(self.columnCount())
            ]
            sorted_column = header.sortIndicatorSection()
            if indicator and 0 <= sorted_column < self.columnCount() and not self.isColumnHidden(sorted_column):
                header.setSortIndicatorShown(True)
                heads[sorted_column] = header.sectionSizeFromContents(sorted_column).width()
                self._natural[sorted_column] = max(self._natural[sorted_column], heads[sorted_column])
            self._floors = [
                min(width, max(heads[column], SHRINKING_FLOORS.get(column, width)))
                for column, width in enumerate(self._natural)
            ]
            self._caps = [
                min(width, max(heads[column], TEXT_CAP)) if column in SHRINKING_FLOORS else width
                for column, width in enumerate(self._natural)
            ]
        finally:
            header.setSortIndicatorShown(indicator)
            self._fitting = fitting
        self.fit_columns()


class _EntryHandle(QSplitterHandle):
    """Keep the native divider while making its actual keyboard focus visible."""

    def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().paintEvent(event)
        if self.hasFocus():
            painter = QPainter(self)
            painter.fillRect(self.rect(), self.palette().highlight())
            painter.end()

    def focusInEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().focusOutEvent(event)
        self.update()


class _EntrySplitter(QSplitter):
    """Use a local focus-painted handle without changing native splitter input."""

    def createHandle(self) -> QSplitterHandle:  # noqa: N802 - Qt API
        return _EntryHandle(self.orientation(), self)


class GroundPanel(QWidget):
    """La facette « Au sol ». `view_name` : le nom d'une vue de la fiche qui la porte au fil des vues (« ground »,
    « consulted:ground »)."""

    def __init__(self, main: Any, view_name: Callable[[str], str]) -> None:
        super().__init__()
        self.main = main
        self.engine = main.engine
        self._view_name = view_name
        self.address: int | None = None
        self.system_name: str | None = None
        self.data: dict[str, Any] | None = None
        self.stale = True
        self._sheet_cache: SheetCache | None = None
        self._cache_key_provider: Callable[[], ProjectionKey | None] | None = None
        self._cache_key: ProjectionKey | None = None
        self._survey_source_revision: tuple[int, int, int, int, int, int] | None = None
        self._cache_painting = False
        self._cache_commands_current = True
        self._cache_recovered = False
        self._render_signature: tuple[Any, ...] | None = None
        self.body: str | None = None
        self.rows: list[dict[str, Any]] = []
        # les lignes du tableau, dans leur ordre : (la ligne d'un emplacement, un de ses gisements ou None)
        self.lines: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        self._column_texts: list[list[str]] = []
        self.unfolded: set[str] = set()  # les lignes dépliées sur leurs gisements, d'un affichage à l'autre (D229)
        self._pending_states: set[tuple[int, str, str]] = set()
        self._awaiting_states: set[tuple[int, str, str]] = set()
        self._object_writes: dict[tuple[int, str, str], set[int]] = {}
        self._acknowledged_writes: set[int] = set()
        self._feedback = ground_feedback.Ledger()
        self._intent_counter = 0
        self._read_token = 0
        self._read_status = "context"
        self._read_pending = False
        self._projection_context_pending = False
        self._context_settle = QTimer(self)
        self._context_settle.setSingleShot(True)
        self._context_settle.timeout.connect(self._settle_projection_context)
        self._form_results_requested: set[tuple[int, str]] = set()
        self._validation_owner: str | None = None
        self._pending_form = False
        self._form_generation = 0
        self._form_counter = 0
        self._form_baseline: tuple[Any, ...] = ()
        self._drafts: dict[tuple[int, str], dict[str, Any]] = {}
        self._form_override: bool | None = None
        self._entry_open_height: int | None = None
        self._entry_fitting = False
        self._sort: tuple[int, Qt.SortOrder] = (NUMBER_COLUMN, Qt.SortOrder.AscendingOrder)
        self.editing: ground.Spot | None = None  # l'emplacement que la saisie modifie (None : un nouveau)
        self._form_authority_revoked = False
        self.deposits: list[ground.Deposit] = []
        # la saisie d'un gisement (D229) : « spot » ou « deposit », la ligne qui le porte, le gisement modifié
        self.form_mode = "spot"
        self.deposit_home: dict[str, Any] | None = None
        self.editing_deposit: ground.GroundDeposit | None = None
        self.proposal: dict[str, Any] | None = None
        self._proposal_dismissed = False
        self._status: SurfaceStatus | None = None
        self._position_display = ""
        self._rigs: ground.RigRange | None = None
        self._auto_body = True  # le premier affichage prend le corps où tu es
        self.guide: guide_qt.GuideActions | None = getattr(main, "guide", None)  # le guidage de la fenêtre (D220)
        self._wanted_body: str | None = None  # le corps à montrer à l'arrivée des données (le nom cliqué dans la barre)
        self._navigation_body: tuple[int, str] | None = None
        self._missing_navigation_body: str | None = None
        self._radius: float | None = None  # le rayon du corps de l'onglet : ta lecture, sinon tes récoltes
        self._rendering = False
        self._route_opened = False  # la colonne « Itinéraire » ouverte d'un clic, l'itinéraire vide (S-03)
        self._route_compact: bool | None = None
        self._commodities_body: tuple[str | None, str, str] | None = None
        self._commodity_texts: dict[str, str] = {}  # un minerai de la liste (avec son prix, D236) -> son symbole
        self._opened: set[str] = set()  # les corps ouverts par « Autres corps ▾ » (D236), le temps du système
        self._expanded_possible: set[tuple[int | None, str]] = set()
        # le gisement qu'une saisie vient d'ajouter (D237) : la clé de sa ligne et sa position, choisi à l'affichage
        self._focus: tuple[str, float, float] | None = None
        # les lignes du corps se refont quand ses données changent, pas à chaque seconde de la ligne en direct (D229 :
        # les gisements de tes récoltes se calculent sur toutes tes récoltes du corps)
        self._data_version = 0
        self._rows_key: tuple[Any, ...] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        self.bodies = QTabBar(self)
        self.bodies.setDocumentMode(True)
        self.bodies.setExpanding(False)
        self.bodies.setDrawBase(False)
        self.bodies.currentChanged.connect(self._on_body_changed)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.bodies, 0, Qt.AlignmentFlag.AlignLeft)
        # les autres corps posables du système, au choix (D236)
        self.other_bodies = QToolButton(self)
        self.other_bodies.setText(tr(OTHER_BODIES_WORDS).format(0))
        self.other_bodies.setToolTip(tr(OTHER_BODIES_TIP))
        self.other_bodies.setAutoRaise(True)
        self.other_bodies.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.other_bodies.setMenu(QMenu(self.other_bodies))
        self.other_bodies.setVisible(False)
        top.addWidget(self.other_bodies, 0, Qt.AlignmentFlag.AlignLeft)
        top.addStretch(1)
        # la colonne « Itinéraire » se replie (D220) ; son bouton dit combien d'étapes elle porte
        self.route_toggle = QToolButton(self)
        self.route_toggle.setCheckable(True)
        self.route_toggle.setAutoRaise(True)
        self.route_toggle.setToolTip(tr(ROUTE_TOGGLE_TIP))
        self.route_toggle.setVisible(self.guide is not None)
        top.addWidget(self.route_toggle)
        layout.addLayout(top)
        # l'en-tête du corps (D229) : ses emplacements, les minerais vus, ceux que son type admet
        self.summary = WrapLabel("")
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.summary.setWordWrap(True)
        self.summary.setOpenExternalLinks(False)
        self.summary.linkActivated.connect(self._toggle_possible)
        self.summary.installEventFilter(self)
        self.summary.setVisible(False)
        self.summary_scroll = QScrollArea()
        self.summary_scroll.setWidgetResizable(True)
        self.summary_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.summary_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.summary_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.summary_scroll.setMinimumHeight(32)
        self.summary_scroll.setMaximumHeight(80)
        self.summary_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.summary_contents = ScrollBody()
        summary_column = QVBoxLayout(self.summary_contents)
        summary_column.setContentsMargins(0, 0, 0, 0)
        summary_column.setSpacing(2)
        summary_column.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.read_message = WrapLabel("")
        self.read_message.setTextFormat(Qt.TextFormat.PlainText)
        self.read_message.setStyleSheet(theme.muted_style())
        self.line_results = WrapLabel("")
        self.line_results.setTextFormat(Qt.TextFormat.PlainText)
        self.navigation_message = WrapLabel("")
        self.navigation_message.setTextFormat(Qt.TextFormat.PlainText)
        self.navigation_message.setStyleSheet(theme.muted_style())
        self.navigation_message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.navigation_message.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.navigation_message.installEventFilter(self)
        for widget in (self.read_message, self.navigation_message, self.line_results, self.summary):
            summary_column.addWidget(widget)
        self.read_message.setVisible(False)
        self.line_results.setVisible(False)
        self.navigation_message.setVisible(False)
        self.summary_scroll.setWidget(self.summary_contents)
        self.summary_scroll.verticalScrollBar().rangeChanged.connect(
            lambda _minimum, _maximum: QTimer.singleShot(0, self, self._reveal_possible_link)
        )
        self.summary_scroll.setVisible(False)
        self.live = QLabel("")
        self.live.setTextFormat(Qt.TextFormat.RichText)
        self.live.setWordWrap(True)
        live_row = QHBoxLayout()
        live_row.addWidget(self.live, 1)
        self.rigs_recovered = guide_qt.rigs_recovered_button(self.main)
        self.rigs_recovered.setVisible(False)
        live_row.addWidget(self.rigs_recovered, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(live_row)
        self.summary_area = QWidget()
        summary_row = QHBoxLayout(self.summary_area)
        summary_row.setContentsMargins(0, 0, 0, 0)
        summary_row.setSpacing(4)
        summary_row.addWidget(self.summary_scroll, 1)
        self.result_buttons = QWidget()
        result_column = QHBoxLayout(self.result_buttons)
        result_column.setContentsMargins(0, 0, 0, 0)
        result_column.setSpacing(2)
        self.results_button = QToolButton()
        self.results_button.clicked.connect(self._reveal_line_results)
        self.retry_read = QToolButton()
        self.retry_read.setText(tr(RETRY_READ_WORDS))
        self.retry_read.clicked.connect(lambda: self._load_survey(force=True))
        for button in (self.results_button, self.retry_read):
            result_column.addWidget(button)
            button.setVisible(False)
            button.installEventFilter(self)
        summary_row.addWidget(self.result_buttons, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.summary_area)
        self.summary_area.setVisible(False)
        self.empty = QLabel(tr(EMPTY_WORDS).format(terms.term("site", "PlanetaryMiningLocation")))
        self.empty.setToolTip(terms.tip("site", "PlanetaryMiningLocation"))
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet(theme.muted_style())
        self.empty.setVisible(False)
        layout.addWidget(self.empty)
        self.table = GroundTable(main)
        self.tools = ColumnTools(self.table)
        top.insertWidget(top.count() - 1, self.tools.columns_button)
        header = self.table.horizontalHeader()
        # le tri range les emplacements, chacun suivi de ses gisements (D229) : il est fait ici, pas par Qt
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(*self._sort)
        header.sectionClicked.connect(self.sort_by)
        self.table.setToolTip(
            tr(
                "Clic ou Entrée : modifier la ligne dans la saisie, dessous ; Espace, → et ← : déplier ou replier ;"
                " Suppr : supprimer ; clic sur un en-tête : trier"
            )
        )
        self.table.cellDoubleClicked.connect(self._edit_row)
        self.table.cellClicked.connect(self._cell_clicked)
        self.table.itemChanged.connect(self._state_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        # le clavier : ce que font le double-clic, le clic sur « ▸ 17 » et le menu, sans souris ; les
        # touches ne valent que dans le tableau
        self.keys: list[QShortcut] = []
        for key, slot in (
            (Qt.Key.Key_Return, self.edit_current),
            (Qt.Key.Key_Enter, self.edit_current),
            (Qt.Key.Key_Space, self.toggle_current),
            (Qt.Key.Key_Right, lambda: self.fold_current(False)),
            (Qt.Key.Key_Left, lambda: self.fold_current(True)),
            (Qt.Key.Key_Delete, self.delete_current),
            (Qt.Key.Key_Menu, self.menu_current),
            (QKeySequence(Qt.Modifier.SHIFT | Qt.Key.Key_F10), self.menu_current),
        ):
            shortcut = QShortcut(QKeySequence(key), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(slot)
            self.keys.append(shortcut)
        self._headers()
        # le tableau et, à côté, l'éditeur d'itinéraire partagé (D220), sa colonne repliable
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.table)
        self.route_editor: guide_qt.RouteEditor | None = None
        if self.guide is not None:
            self.route_editor = guide_qt.RouteEditor(
                self.guide, spots=self._workable_targets, body=lambda: self.body, compact=True
            )
            self.route_editor.setMinimumWidth(300)
            self.split.addWidget(self.route_editor)
            self.split.setStretchFactor(0, 1)
            self.split.setStretchFactor(1, 0)
            self.split.setSizes([900, ROUTE_COLUMN_WIDTH])
            self.guide.route_changed.connect(self._route_changed)
            self.route_toggle.toggled.connect(self._show_route_column)
            self._sync_route_column()
        self.entry_split = _EntrySplitter(Qt.Orientation.Vertical)
        self.entry_split.setObjectName("groundEntrySplit")
        self.entry_split.setHandleWidth(8)
        self.entry_split.setChildrenCollapsible(False)
        self.entry_split.addWidget(self.split)
        self.form_frame = self._build_form()
        self.entry_split.addWidget(self.form_frame)
        self.entry_split.setStretchFactor(0, 1)
        self.entry_split.setStretchFactor(1, 0)
        self.entry_handle = self.entry_split.handle(1)
        self.entry_handle.setAccessibleName(tr(ENTRY_HEIGHT_NAME))
        self.entry_handle.setToolTip(tr(ENTRY_HEIGHT_TIP))
        self.entry_handle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.entry_handle.setEnabled(False)
        self.entry_handle.installEventFilter(self)
        QWidget.setTabOrder(self.form_toggle, self.entry_handle)
        self.entry_split.splitterMoved.connect(self._remember_entry_height)
        layout.addWidget(self.entry_split, 1)
        QTimer.singleShot(0, self, self._fit_entry_space)
        self._mark_form_loaded()
        self.timer = QTimer(self)
        self.timer.setInterval(LIVE_MS)
        self.timer.timeout.connect(self._tick)

    # --- le guidage (D220) ------------------------------------------------------------------------------------------

    def _headers(self) -> None:
        """Update every ground header and its help in the current interface language."""
        self.table.update_headers()
        self.tools.columns_button.setText(tr("Colonnes") + " ▾")

    def _label_route_toggle(self) -> None:
        count = len(self.guide.route.steps) if self.guide is not None else 0
        fold = "▾" if self.route_toggle.isChecked() else "▸"
        self.route_toggle.setText(f"{fold} {tr(ROUTE_COUNT_WORDS).format(present.integer_text(count))}")

    def _route_wanted(self) -> bool:
        """La colonne « Itinéraire » montrée ou non : vide, repliée, sauf ouverte d'un clic pendant la
        session ; avec des étapes, au choix du joueur (`ROUTE_KEY`), dépliée sans choix : elle s'ouvre donc d'elle-même
        à la première étape."""
        if self.guide is None:
            return False
        if not self.guide.route.steps:
            return self._route_opened
        return self.main._ui_state(ROUTE_KEY) != "0"

    def _sync_route_column(self) -> None:
        """La colonne comme `_route_wanted` la veut, sans que ce changement-là compte pour un choix du joueur."""
        wanted = self._route_wanted()
        if self.route_toggle.isChecked() != wanted:
            blocked = self.route_toggle.blockSignals(True)
            self.route_toggle.setChecked(wanted)
            self.route_toggle.blockSignals(blocked)
        if self.route_editor is not None:
            self.route_editor.setVisible(wanted)
        self._fit_route_space()
        self._arrange_sheet()
        self._label_route_toggle()

    def _show_route_column(self, shown: bool) -> None:
        """Un clic du joueur sur « Itinéraire » : son choix, gardé ; l'itinéraire vide, pour la session."""
        self._route_opened = shown
        self.main._persist(ROUTE_KEY, "1" if shown else "0")
        if self.route_editor is not None:
            self.route_editor.setVisible(shown)
        self._fit_route_space()
        self._arrange_sheet()
        self._label_route_toggle()

    def _route_changed(self, _route: Any) -> None:
        """L'itinéraire a changé : les ✓ des lignes, le compte de la colonne et la colonne elle-même suivent (un rendu
        en cours le lit déjà)."""
        self._sync_route_column()
        if not self._rendering and self.data is not None and self.body:
            self._render()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if watched is getattr(self, "entry_handle", None) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home):
                if self.form_toggle.isChecked():
                    self._entry_open_height = (
                        None
                        if key == Qt.Key.Key_Home
                        else self.form_frame.height()
                        + self.fontMetrics().lineSpacing() * (1 if key == Qt.Key.Key_Up else -1)
                    )
                    self._fit_entry_space()
                event.accept()
                return True
        if watched in (
            self.summary,
            getattr(self, "navigation_message", None),
            getattr(self, "results_button", None),
            getattr(self, "retry_read", None),
        ):
            if event.type() == QEvent.Type.KeyPress:
                action = {
                    Qt.Key.Key_Home: QAbstractSlider.SliderAction.SliderToMinimum,
                    Qt.Key.Key_End: QAbstractSlider.SliderAction.SliderToMaximum,
                    Qt.Key.Key_PageUp: QAbstractSlider.SliderAction.SliderPageStepSub,
                    Qt.Key.Key_PageDown: QAbstractSlider.SliderAction.SliderPageStepAdd,
                }.get(event.key())
                if action is not None:
                    self.summary_scroll.verticalScrollBar().triggerAction(action)
                    return True
            if (
                event.type() == QEvent.Type.FocusIn
                and event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
            ) or (event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
                if watched is self.navigation_message:
                    QTimer.singleShot(0, self, self._reveal_navigation_message)
                else:
                    QTimer.singleShot(0, self, self._reveal_possible_link)
            return super().eventFilter(watched, event)
        if event.type() == QEvent.Type.FocusIn and isinstance(watched, QWidget):
            QTimer.singleShot(0, self, self._reveal_focused_field)
        elif event.type() == QEvent.Type.LayoutRequest:
            QTimer.singleShot(0, self, self._reveal_focused_field)
        return super().eventFilter(watched, event)

    def _reveal_navigation_message(self) -> None:
        """Expose the start of a focused notice; Home/End and Page keys reach longer text."""
        if self.navigation_message.hasFocus():
            top = self.navigation_message.mapTo(self.summary_contents, QPoint()).y()
            self.summary_scroll.ensureVisible(0, top + 8, 0, 8)

    def _reveal_focused_field(self) -> None:
        focused = self.focusWidget()
        if focused is not None and focused.hasFocus() and self.form_scroll.widget().isAncestorOf(focused):
            self._reveal_field(focused)

    def _reveal_field(self, widget: QWidget) -> None:
        """Reveal a focused field through the form's single scroll owner after wrapping."""
        target = widget
        if (
            self.proposal_box.isAncestorOf(widget)
            and self.proposal_box.height() <= self.form_scroll.viewport().height()
        ):
            target = self.proposal_box
        self.form_scroll.ensureWidgetVisible(target, 0, 0)

    def _arrange_sheet(self) -> None:
        for sheet in getattr(self.main, "sheets", ()):
            if sheet.ground_panel is self:
                sheet._arrange_here()

    def _remember_entry_height(self, _position: int, _index: int) -> None:
        """Keep only an explicit open-pane height in this panel's session memory."""
        if not self._entry_fitting and self.form_toggle.isChecked():
            self._entry_open_height = self.form_frame.height()

    def _fit_entry_space(self) -> None:
        """Clamp the local entry preference while preserving the table and fixed actions."""
        if self._entry_fitting or not hasattr(self, "entry_split"):
            return
        self._entry_fitting = True
        try:
            opened = self.form_toggle.isChecked()
            self.entry_handle.setEnabled(opened)
            self.form_frame.setMaximumHeight(16_777_215)
            self.form_frame.layout().activate()
            minimum = max(1, self.form_frame.minimumSizeHint().height())
            if not opened:
                wrapped = self.form_frame.layout().heightForWidth(self.form_frame.width())
                minimum = max(minimum, wrapped)
                self.form_frame.setMaximumHeight(minimum)
                wanted = minimum
            else:
                total = max(0, self.entry_split.height() - self.entry_split.handleWidth())
                table_minimum = max(self.split.minimumHeight(), self.split.minimumSizeHint().height())
                table_preview = (
                    self.table.horizontalHeader().height()
                    + 2 * self.table.frameWidth()
                    + sum(self.table.rowHeight(row) for row in range(min(3, self.table.rowCount())))
                )
                table_minimum = max(table_minimum, table_preview)
                maximum = max(minimum, total - table_minimum)
                preferred = self._entry_open_height
                if preferred is None:
                    scroll_minimum = max(self.form_scroll.minimumHeight(), self.form_scroll.minimumSizeHint().height())
                    preferred = minimum + max(0, self.fontMetrics().lineSpacing() * 15 - scroll_minimum)
                wanted = min(maximum, max(minimum, preferred))
            total = max(0, self.entry_split.height() - self.entry_split.handleWidth())
            self.entry_split.setSizes([max(1, total - wanted), wanted])
        finally:
            self._entry_fitting = False

    def _fit_route_space(self) -> None:
        if self.route_editor is None:
            return
        width = self.width() if getattr(getattr(self.main, "tabs", None), "split_active", False) else self.main.width()
        compact = width <= NO_LOSS_WIDTH
        if compact != self._route_compact:
            self._route_compact = compact
            width = 300 if compact else ROUTE_COLUMN_WIDTH
            self.split.setSizes([max(1, self.split.width() - width - self.split.handleWidth()), width])

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if hasattr(self, "route_editor"):
            self._fit_route_space()
        if hasattr(self, "summary_scroll"):
            QTimer.singleShot(0, self, self._fit_summary_space)
        if hasattr(self, "entry_split"):
            QTimer.singleShot(0, self, self._fit_entry_space)

    def _fit_columns(self) -> None:
        """Update contextual visibility and fit through the shared table's sizing contract."""
        self.table.refresh_columns(self._column_texts)

    def _line(self, row: int) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        """La ligne du tableau : l'emplacement (ou le groupe à numéroter) et, pour la ligne d'un gisement, ce
        gisement."""
        item = self.table.item(row, NUMBER_COLUMN)
        index = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return self.lines[index] if isinstance(index, int) and 0 <= index < len(self.lines) else None

    def _entry(self, row: int) -> dict[str, Any] | None:
        line = self._line(row)
        return line[0] if line is not None else None

    def _command_capture(self) -> tuple[Any, ...]:
        """Capture this local presentation, independently of pending writes and drafts."""
        return (
            self.address,
            self.body,
            self._read_token,
            self._data_version,
            id(self.data),
            self._cache_key,
            self._survey_source_revision,
        )

    def _command_current(self, capture: tuple[Any, ...]) -> bool:
        if not self._cache_commands_current or capture != self._command_capture():
            return False
        if self._sheet_cache is not None and self._cache_key is not None:
            if self._provided_cache_key(self.address) != self._cache_key:
                return False
            if self._survey_source_revision != self._sheet_cache.source_revision(self.address, "ground:survey"):
                return False
            cached = self._sheet_cache.get(self._cache_key, "ground:survey", allow_dirty=True)
            if cached is not None and cached.dirty:
                return False
        return self.address is not None and self.body is not None

    def invalidate_commands(self) -> None:
        """Revoke data-derived gestures immediately, without reading or admitting data."""
        self._cache_commands_current = False
        self.edit_button.setEnabled(False)
        self.new_deposit_button.setEnabled(False)
        self.proposal_apply.setEnabled(False)

    def projection_context_changed(self) -> None:
        """Revoke a survey whose owning projection changed, then reconcile locally."""
        if self.address is None or self._cache_key == self._provided_cache_key(self.address):
            return
        self._projection_context_pending = True
        self.invalidate_commands()
        if self._read_pending:
            self._read_token += 1
            self._read_pending = False
        self.stale = True
        self._read_status = "stale"
        self._show_read_state()
        if self.isVisible():
            self._context_settle.start(0)

    def _settle_projection_context(self) -> None:
        """Receive the latest context after the owner's transition has finished."""
        if self.address is None or not self.isVisible():
            return
        self._projection_context_pending = False
        if self._cache_key == self._provided_cache_key(self.address) and (self._read_pending or not self.stale):
            return
        self.show_system(self.address, self.system_name)

    def defer_stale_read(self) -> None:
        """Reconcile an invalidated survey after the current notification turn."""
        self._projection_context_pending = True
        if self.isVisible():
            self._context_settle.start(0)

    def _form_context_current(self) -> bool:
        """A form may submit only against the survey currently owned by its body."""
        if self._form_authority_revoked:
            self._say(tr(RESELECT_ROW_WORDS))
            return False
        if self._read_pending or self._read_status != "ready" or not self._command_current(self._command_capture()):
            self._say(tr(READ_OLD_WORDS).format(self.system_name or self.address or ""))
            return False
        spot = (self.deposit_home or {}).get("spot")
        spot_ids = {item.id for item in self._spots(self.body)} if self.body else set()
        deposit_ids = {item.id for item in self._noted(self.body)} if self.body else set()
        if self.editing_deposit is not None and self.editing_deposit.id not in deposit_ids:
            self._say(tr(MISSING_DEPOSIT_IN_READING_WORDS))
            return False
        if (self.editing is not None and self.editing.id not in spot_ids) or (
            spot is not None and spot.id not in spot_ids
        ):
            self._say(tr(MISSING_SPOT_IN_READING_WORDS))
            return False
        return True

    def target(self, entry: dict[str, Any] | None) -> guide.Step | None:
        """Le but d'une ligne : son emplacement noté ou son groupe de récoltes, sur le corps de l'onglet."""
        if not self._cache_commands_current or entry is None or not self.body:
            return None
        return guide_qt.target_for_row(entry, self.address, self.system_name, self.body, self._radius)

    def line_target(self, line: tuple[dict[str, Any], dict[str, Any] | None] | None) -> guide.Step | None:
        """Le but d'une ligne du tableau : un emplacement, un groupe à numéroter, ou un gisement précis (D229)."""
        if not self._cache_commands_current or line is None or not self.body:
            return None
        entry, child = line
        if child is None:
            return self.target(entry)
        return guide_qt.target_for_deposit(entry, child, self.address, self.system_name, self.body, self._radius)

    def _cell_clicked(self, row: int, column: int) -> None:
        """Open ordinary rows on one click, preserving dedicated navigation, fold and state actions."""
        if not self._command_current(self._command_capture()):
            return
        line = self._line(row)
        if line is None:
            return
        entry, child = line
        if column in (GO_COLUMN, ADD_COLUMN):
            found = self.line_target(line)
            if self.guide is None or found is None:
                return
            if column == GO_COLUMN:
                self.guide.go_to(found)
            else:
                self.guide.add(found)
            return
        if child is None and column == NUMBER_COLUMN and foldable(entry):
            self.toggle(str(entry["key"]))
        elif entry.get("proposed"):
            self._edit_row(row, column)
        elif child is not None and ground.is_capture(child):
            self.qualify(entry, child)
        elif child is None or column != STATE_COLUMN:
            self._edit_row(row, column)

    def toggle(self, key: str) -> None:
        """Déplie ou replie une ligne sur ses gisements ; gardé d'un affichage à l'autre, pendant la session."""
        if key in self.unfolded:
            self.unfolded.discard(key)
        else:
            self.unfolded.add(key)
        self._render()

    def row_menu(self, row: int) -> QMenu | None:
        """Le clic droit d'une ligne : « ➤ Y aller », « + Ajouter à l'itinéraire », « Copier les coordonnées » ; sur un
        emplacement, « Modifier l'emplacement… » (« Numéroter l'emplacement… » pour des récoltes à numéroter),
        « Déplier » ou « Replier », « + Gisement… », « Supprimer l'emplacement… » ; sur un gisement noté ou une capture,
        la modifier ou la qualifier, sa mise à jour proposée, « Supprimer… » (D229). Chaque geste du clavier y a son
        entrée, la touche à côté."""
        line = self._line(row)
        command = self._command_capture()
        if not self._command_current(command) or line is None or self.guide is None:
            return None
        entry, child = line
        menu = QMenu(self.table)

        def guarded(callback: Callable[[], Any]) -> Callable[[], None]:
            def activate() -> None:
                if self._command_current(command):
                    callback()

            return activate

        target = self.line_target(line)
        actions = self.guide.menu_actions(menu, target)
        for action, method in zip(actions, (self.guide.go_to, self.guide.add, self.guide.copy), strict=False):
            action.triggered.disconnect()
            action.triggered.connect(guarded(lambda method=method: method(target)))
        menu.addSeparator()
        if child is None:
            spot = entry.get("spot")
            edit = EDIT_SPOT_MENU_WORDS if spot is not None else NUMBER_SPOT_MENU_WORDS
            menu.addAction(f"{tr(edit)}\t{tr(ENTER_KEY)}", guarded(lambda: self.edit_line(row)))
            if foldable(entry):
                fold = FOLD_MENU_WORDS if entry["key"] in self.unfolded else UNFOLD_MENU_WORDS
                menu.addAction(f"{tr(fold)}\t{tr(SPACE_KEY)}", guarded(lambda: self.toggle(str(entry["key"]))))
            if not entry.get("proposed"):
                menu.addAction(tr(NEW_DEPOSIT_MENU_WORDS), guarded(lambda: self.new_deposit(entry)))
            if spot is not None and spot.id is not None:
                menu.addAction(
                    f"{tr(DELETE_SPOT_MENU_WORDS)}\t{tr(DELETE_KEY)}", guarded(lambda: self.delete_spot(spot))
                )
        elif child.get("deposit") is not None:
            capture = ground.is_capture(child)
            words = (
                EDIT_CAPTURE_MENU_WORDS
                if child.get("association")
                else QUALIFY_MENU_WORDS
                if capture
                else EDIT_DEPOSIT_MENU_WORDS
            )
            menu.addAction(f"{tr(words)}\t{tr(ENTER_KEY)}", guarded(lambda: self._edit_deposit(entry, child)))
            proposal = child.get("proposal")
            if capture and proposal and (not child.get("association") or proposal["kind"] == ground.UPDATE):
                label = (
                    tr(UPDATE_BUTTON_WORDS).format(proposal["letter"])
                    if proposal["kind"] == ground.UPDATE
                    else tr(SAME_BUTTON_WORDS)
                )
                menu.addAction(label, guarded(lambda: self._apply_proposal(child)))
            menu.addAction(
                f"{tr(REMOVE_DEPOSIT_MENU_WORDS)}\t{tr(DELETE_KEY)}", guarded(lambda: self._delete_deposit(child))
            )
        else:
            menu.addAction(
                f"{tr(NEW_DEPOSIT_MENU_WORDS)}\t{tr(ENTER_KEY)}",
                guarded(
                    lambda: self.new_deposit(entry, (child["latitude"], child["longitude"]), child.get("commodity"))
                ),
            )
        return menu

    def _menu(self, position: QPoint) -> None:
        menu = self.row_menu(self.table.rowAt(position.y()))
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(position))

    # --- le clavier ------------------------------------------------------------------------------------

    def edit_line(self, row: int) -> None:
        """La ligne dans la saisie, comme un double-clic (un emplacement, des récoltes à numéroter, un gisement, une
        capture), le focus sur son premier champ."""
        if self._edit_row(row, NUMBER_COLUMN) and self.form_mode != "deposit":
            self.number.setFocus()

    def edit_current(self) -> None:
        """Entrée : la ligne choisie dans la saisie."""
        if self._cache_commands_current and self.table.currentRow() >= 0:
            self.edit_line(self.table.currentRow())

    def _select_line(self, key: Any, child_key: Any = None) -> None:
        """Choisit la ligne d'un emplacement (`key`), ou de l'un de ses gisements (`child_key`)."""
        for row, (entry, child) in enumerate(self.lines):
            if entry.get("key") == key and (child or {}).get("key") == child_key:
                self.table.selectRow(row)
                return

    def toggle_current(self) -> None:
        """Espace : déplie ou replie l'emplacement de la ligne choisie (depuis un gisement, son emplacement, choisi)."""
        line = self._line(self.table.currentRow())
        item = self.table.currentItem()
        if item is not None and item.column() == STATE_COLUMN and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            if not item.flags() & Qt.ItemFlag.ItemIsEnabled:
                return
            item.setCheckState(
                Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked
            )
            return
        if line is None or not foldable(line[0]):
            return
        key = str(line[0]["key"])
        self.toggle(key)
        if line[1] is not None:
            self._select_line(line[0].get("key"))

    def fold_current(self, fold: bool) -> None:
        """→ déplie l'emplacement de la ligne choisie ; ← le replie, et depuis un gisement revient à son emplacement
        (comme dans une arborescence)."""
        line = self._line(self.table.currentRow())
        if line is None:
            return
        entry, child = line
        if child is not None:
            if fold:
                self._select_line(entry.get("key"))
            return
        if foldable(entry) and (str(entry["key"]) in self.unfolded) == fold:
            self.toggle(str(entry["key"]))

    def delete_current(self) -> None:
        """Suppr : supprime l'emplacement, le gisement noté ou la capture de la ligne choisie, après confirmation ; des
        récoltes, que le jeu a écrites, ne se suppriment pas."""
        if not self._command_current(self._command_capture()):
            return
        line = self._line(self.table.currentRow())
        if line is None:
            return
        entry, child = line
        if child is not None:
            if child.get("deposit") is not None:
                self._delete_deposit(child)
            return
        spot = entry.get("spot")
        if spot is not None and spot.id is not None:
            self.delete_spot(spot)

    def menu_current(self) -> None:
        """La touche Menu, Maj+F10 : le menu de la ligne choisie, sous elle."""
        row = self.table.currentRow()
        menu = self.row_menu(row) if row >= 0 else None
        if menu is not None:
            rect = self.table.visualRect(self.table.model().index(row, NUMBER_COLUMN))
            menu.exec(self.table.viewport().mapToGlobal(rect.bottomLeft()))

    def _workable_targets(self) -> tuple[list[guide.Step], float | None]:
        """« + Tous les emplacements à exploiter » : ceux du corps de l'onglet, situés, ni épuisés ni sans intérêt."""
        targets = [
            found
            for entry in self.rows
            if entry.get("spot") is not None and not entry.get("state") and (found := self.target(entry)) is not None
        ]
        return targets, self._radius

    def _guide_typed(self, latitude: float, longitude: float, *, go: bool) -> None:
        """➤ et + du champ de coordonnées : ces coordonnées, sur le corps de l'onglet."""
        if self.guide is None or not self.body:
            self._say(tr(NO_BODY_WORDS))
            return
        found = guide.point(
            self.body, latitude, longitude, system_address=self.address, system=self.system_name, radius=self._radius
        )
        if go:
            self.guide.go_to(found)
        else:
            self.guide.add(found)

    def prefer_body(self, body: str) -> None:
        """Le corps à montrer (le nom de l'étape cliqué dans la barre de guidage) : tout de suite s'il est là, sinon à
        l'arrivée des emplacements du système."""
        names = [str(each["name"]) for each in self.tab_bodies()]
        if body in names:
            self._wanted_body = None
            self.bodies.setCurrentIndex(names.index(body))
        elif body in {str(each["name"]) for each in (self.data or {}).get("others") or []}:
            self.open_body(body)  # un corps posable sans emplacement connu (D236)
        else:
            self._wanted_body = body

    # --- la saisie -----------------------------------------------------------------------------------------------

    def _build_form(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("groundForm")
        frame.setStyleSheet(theme.frame_style("groundForm", hover=False))
        column = QVBoxLayout(frame)
        column.setContentsMargins(10, 6, 10, 6)
        column.setSpacing(4)
        column.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        actions = FlowLayout()
        self.form_toggle = QToolButton()
        self.form_toggle.setCheckable(True)
        self.form_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.form_toggle.setToolTip(tr(ENTRY_TIP) + "\n" + tr(ENTRY_MEMORY_WORDS))
        self.form_toggle.toggled.connect(self._toggle_form)
        self.form_toggle.clicked.connect(self._show_requested_form_results)
        actions.addWidget(self.form_toggle)
        self.edit_button = QPushButton(tr(EDIT_WORDS))
        self.edit_button.setToolTip(tr(EDIT_TIP))
        self.edit_button.clicked.connect(self.edit_current)
        actions.addWidget(self.edit_button)
        self.new_deposit_button = QPushButton(tr(NEW_DEPOSIT_BUTTON_WORDS))
        self.new_deposit_button.clicked.connect(self._new_deposit_for_selection)
        actions.addWidget(self.new_deposit_button)
        self.new_button = QPushButton(tr("Nouveau"))
        self.new_button.setToolTip(tr("Vide la saisie pour noter un autre emplacement"))
        self.new_button.clicked.connect(self._new_form)
        actions.addWidget(self.new_button)
        column.addLayout(actions)
        self.entry_resize_help = WrapLabel(tr(ENTRY_RESIZE_HELP))
        self.entry_resize_help.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_font(self.entry_resize_help, "caption")
        self.entry_resize_help.setStyleSheet(theme.muted_style())
        self.entry_resize_help.setVisible(False)
        column.addWidget(self.entry_resize_help)
        self.table.itemSelectionChanged.connect(self._refresh_entry_actions)
        self.form_body = QWidget()
        body_column = QVBoxLayout(self.form_body)
        body_column.setContentsMargins(0, 0, 0, 0)
        body_column.setSpacing(4)
        body_column.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.form_scroll = QScrollArea()
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setMinimumHeight(44)
        self.form_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        fields = WrappingWidget()
        column = QVBoxLayout(fields)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self.form_scroll.setWidget(fields)
        body_column.addWidget(self.form_scroll, 1)
        first = FlowLayout()
        self.title = QLabel(tr("Nouvel emplacement"))
        theme.set_font(self.title, "subtitle")
        first.addWidget(self.title)
        self.number = QSpinBox()
        self.number.setRange(0, 999)
        self.number.setSpecialValueText("–")  # 0 : sans numéro
        self.number.setToolTip(tr("Le numéro de l'emplacement, celui du jeu ; « – » : pas encore numéroté"))
        self.number_pair = pair(QLabel(tr("N°")), self.number)
        first.addWidget(self.number_pair)
        # le champ de coordonnées partagé (D220) : la seule forme simple en exemple, toutes les formes lues, « lu : … »
        # dessous ; « Ici » (ta position et le numéro de ta cible), ➤ et + sur le corps de l'onglet
        self.coordinates_field = guide_qt.CoordinatesField(place=lambda: self.body)
        self.coordinates: QLineEdit = self.coordinates_field.edit
        self.here = self.coordinates_field.here_button
        self.here.setToolTip(
            tr(HERE_TIP).format(terms.term("site", "PlanetaryMiningLocation"))
            + "\n"
            + terms.tip("site", "PlanetaryMiningLocation")
        )
        self.here.clicked.connect(self.take_here)
        self.coordinates_field.go_requested.connect(lambda lat, lon: self._guide_typed(lat, lon, go=True))
        self.coordinates_field.add_requested.connect(lambda lat, lon: self._guide_typed(lat, lon, go=False))
        self.coordinates_field.go_button.setVisible(self.guide is not None)
        self.coordinates_field.add_button.setVisible(self.guide is not None)
        first.addWidget(pair(QLabel(tr("Coordonnées")), self.coordinates_field))
        self.state = QComboBox()
        self.state.addItem(tr("à exploiter"), None)
        for key, label in STATE_LABELS.items():
            self.state.addItem(tr(label), key)
        first.addWidget(pair(QLabel(tr("État")), self.state))
        column.addLayout(first)
        self.number_validation = WrapLabel("")
        self.number_validation.setTextFormat(Qt.TextFormat.PlainText)
        self.number_validation.setStyleSheet(f"color: {theme.color('danger')};")
        self.number_validation.setVisible(False)
        self.number.valueChanged.connect(lambda: self._clear_validation("number"))
        column.addWidget(self.number_validation)
        self.existing_location_hint = QLabel("")
        self.existing_location_hint.setWordWrap(True)
        self.existing_location_hint.setVisible(False)
        column.addWidget(self.existing_location_hint)
        self.number_hint = QLabel("")
        self.number_hint.setWordWrap(True)
        self.number_hint.setStyleSheet(theme.muted_style())
        self.number_hint.setVisible(False)
        column.addWidget(self.number_hint)
        self.ore_hint = QLabel(tr(MULTIPLE_ORES_WORDS))
        column.addWidget(self.ore_hint)
        self.ore_validation = WrapLabel("")
        self.ore_validation.setTextFormat(Qt.TextFormat.PlainText)
        self.ore_validation.setStyleSheet(f"color: {theme.color('danger')};")
        self.ore_validation.setVisible(False)
        column.addWidget(self.ore_validation)
        self.ore_checks: dict[str, QCheckBox] = {}
        self.ore_choices = WrappingWidget()
        self.ore_flow = FlowLayout(self.ore_choices)
        self.ore_flow.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.ore_choices)
        self.other_ores = QToolButton()
        self.other_ores.setCheckable(True)
        self.other_ores.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.other_ores.setArrowType(Qt.ArrowType.RightArrow)
        column.addWidget(self.other_ores, 0, Qt.AlignmentFlag.AlignLeft)
        self.other_ore_box = QWidget()
        other_column = QVBoxLayout(self.other_ore_box)
        other_column.setContentsMargins(0, 0, 0, 0)
        self.other_ore_choices = WrappingWidget()
        self.other_ore_flow = FlowLayout(self.other_ore_choices)
        self.other_ore_flow.setContentsMargins(0, 0, 0, 0)
        other_column.addWidget(self.other_ore_choices)
        self.other_ore_box.setVisible(False)
        column.addWidget(self.other_ore_box)
        self.other_ores.toggled.connect(self._show_other_ores)
        second = FlowLayout()
        self.commodity = QComboBox()
        self.commodity.setEditable(True)
        self.commodity.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.commodity.setMinimumWidth(190)
        names = sorted({present.commodity_name(symbol) for symbol in catalog.MINEABLE_COMMODITIES}, key=str.casefold)
        self.commodity.addItems(names)
        self.commodity.setCurrentIndex(-1)
        self.commodity_model = QStringListModel(names, self)
        completer = QCompleter(self.commodity_model, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.commodity.setCompleter(completer)
        self.commodity.lineEdit().setPlaceholderText(tr("minerai"))
        self.commodity.lineEdit().returnPressed.connect(self._commodity_entered)
        self.commodity.editTextChanged.connect(self._show_typed_ore)
        self.commodity.editTextChanged.connect(lambda: self._clear_validation("ore"))
        # le minerai seul : le nombre de gisements (« ×3 ») ne se note plus, chaque gisement a sa ligne et dit ses
        # foreuses actives (décision 52)
        second.addWidget(pair(QLabel(tr("Minerai")), self.commodity))
        self.add_button = QPushButton(tr("Ajouter"))
        self.add_button.setToolTip(
            tr("Ajoute ce minerai à l'emplacement (Entrée dans le champ du minerai fait de même)")
        )
        self.add_button.clicked.connect(self.add_deposit)
        second.addWidget(self.add_button)
        self.deposits_label = QLabel("-")
        self.deposits_label.setStyleSheet("font-weight: 600;")
        column.addWidget(self.deposits_label)
        self.undo_button = QToolButton()
        self.undo_button.setText("↶")
        self.undo_button.setAutoRaise(True)
        self.undo_button.setToolTip(tr("Retire le dernier minerai ajouté"))
        self.undo_button.clicked.connect(self.remove_last_deposit)
        second.addWidget(self.undo_button)
        self.custom_ore_row = QWidget()
        self.custom_ore_row.setLayout(second)
        self.custom_ore_row.setVisible(False)
        column.addWidget(self.custom_ore_row)
        # ce qu'une capture tout près d'un gisement connu propose (D229) : « Mettre à jour B » ou « C'est le même »,
        # et « Ajouter à part »
        self.proposal_box = QWidget()
        proposal_row = QHBoxLayout(self.proposal_box)
        proposal_row.setContentsMargins(0, 0, 0, 0)
        self.proposal_label = QLabel("")
        self.proposal_label.setWordWrap(True)
        self.proposal_label.setStyleSheet(f"color: {theme.color('warn')};")
        self.proposal_apply = QPushButton("")
        self.proposal_apply.clicked.connect(lambda: self._apply_proposal(None))
        self.proposal_apart = QPushButton(tr(APART_BUTTON_WORDS))
        self.proposal_apart.setToolTip(tr(APART_TIP))
        self.proposal_apart.clicked.connect(self.add_apart)
        proposal_row.addWidget(self.proposal_label, 1)
        proposal_row.addWidget(self.proposal_apply)
        proposal_row.addWidget(self.proposal_apart)
        self.proposal_box.setVisible(False)
        column.addWidget(self.proposal_box)
        third = QHBoxLayout()
        self.note = QLineEdit()
        self.note.setPlaceholderText(tr("note"))
        third.addWidget(self.note, 1)
        self.save_button = QPushButton(tr("Enregistrer"))
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.save)
        self.delete_button = QPushButton(tr("Supprimer"))
        self.delete_button.setToolTip(tr("Supprime l'emplacement de la saisie ; ses récoltes restent"))
        self.delete_button.clicked.connect(self.delete)
        self.delete_button.setEnabled(False)
        for button in (self.save_button, self.delete_button):
            third.addWidget(button)
        body_column.addLayout(third)
        self.message = WrapLabel("")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setStyleSheet(f"color: {theme.color('warn')};")
        self.message.setWordWrap(True)
        self.message.setVisible(False)
        column.insertWidget(0, self.message)
        frame.layout().addWidget(self.form_body, 1)
        self.form_body.setVisible(False)
        self.form_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.number.valueChanged.connect(self._refresh_spot_intent)
        for signal in (
            self.number.valueChanged,
            self.coordinates.textChanged,
            self.state.currentIndexChanged,
            self.note.textChanged,
            self.commodity.editTextChanged,
        ):
            signal.connect(self._refresh_entry_actions)
        for widget in fields.findChildren(QWidget):
            widget.installEventFilter(self)
        fields.installEventFilter(self)
        return frame

    def _say(self, text: str, *, owner: str | None = None) -> None:
        """Immediate validation belongs to its field; write acknowledgements use the separate ledger."""
        if owner is not None:
            label = self.number_validation if owner == "number" else self.ore_validation
            label.setText(text)
            label.setVisible(bool(text))
            self._open_form()
            if owner == "number":
                self.number.setFocus()
            else:
                self._focus_ore()
            QTimer.singleShot(0, self, lambda: self.form_scroll.ensureWidgetVisible(label))
            return
        self._general_form_message = text
        if text:
            self._open_form()
        self._show_form_results()
        if text:
            QTimer.singleShot(0, self, lambda: self.form_scroll.ensureWidgetVisible(self.message))

    def _clear_validation(self, owner: str) -> None:
        label = getattr(self, f"{owner}_validation", None)
        if label is not None:
            label.clear()
            label.setVisible(False)

    def _show_requested_form_results(self, shown: bool) -> None:
        if shown and (key := self._form_key()) is not None:
            self._form_results_requested.add(key)
            self._show_form_results()
            if self.message.text():
                visible_signature = self._draft_signature()
                QTimer.singleShot(0, self, lambda: self._reveal_form_result(visible_signature))

    def _show_form_results(self) -> None:
        if not hasattr(self, "message"):
            return
        results = self._feedback.for_context(self._form_key(), "form")
        requested = self._form_key() in self._form_results_requested
        visible = [
            r for r in results if requested or r.intent.signature == self._draft_signature() or not self._form_dirty()
        ]
        parts = [getattr(self, "_general_form_message", ""), *(r.text() for r in visible)]
        text = "\n\n".join(part for part in parts if part)
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.message.setStyleSheet(
            f"color: {theme.color('danger' if any(r.outcome == 'error' for r in visible) else 'muted')};"
        )

    def _set_mode(self, mode: str) -> None:
        """La saisie d'un emplacement (son numéro, ses minerais) ou d'un gisement (son minerai ; D229)."""
        self.form_mode = mode
        spot = mode == "spot"
        self.number_pair.setVisible(spot)
        if spot:
            self._show_proposal(None)
        self._refresh_spot_intent()

    def _existing_location(self) -> dict[str, Any] | None:
        """A new draft may add a child to a numbered parent; an actual edit never changes its identity."""
        if self.form_mode != "spot" or self.editing is not None or not self.body or not self.number.value():
            return None
        spot = next((spot for spot in self._spots(self.body) if spot.number == self.number.value()), None)
        if spot is None:
            return None
        return next(
            (entry for entry in self.rows if entry.get("spot") is not None and entry["spot"].id == spot.id),
            {"spot": spot, "number": spot.number, "key": ground.spot_home(int(spot.id))},
        )

    def _refresh_spot_intent(self) -> None:
        """Explain the pending write without changing any of the draft's values."""
        home = self._existing_location()
        self.existing_location_hint.setVisible(home is not None)
        self.save_button.setText(tr(ADD_DEPOSIT_WORDS) if home is not None else tr("Enregistrer"))
        if self.form_mode == "spot" and self.editing is None:
            self.title.setText(tr(NEW_DEPOSIT_WORDS).format(home["number"]) if home else tr("Nouvel emplacement"))
        if home is not None:
            self.existing_location_hint.setText(tr(EXISTING_LOCATION_WORDS).format(home["number"]))
        spot = self.form_mode == "spot"
        self.add_button.setVisible(spot and home is None)
        self.deposits_label.setVisible(spot and (home is None or bool(self.deposits)))
        self.undo_button.setVisible(spot and (home is None or bool(self.deposits)))
        self.ore_hint.setText(tr(SINGLE_ORE_WORDS if not spot or home is not None else MULTIPLE_ORES_WORDS))

    def _toggle_form(self, shown: bool) -> None:
        if not shown and not self.form_body.isHidden() and hasattr(self, "form_frame"):
            self._entry_open_height = self.form_frame.height()
        self._form_override = shown
        self.form_body.setVisible(shown)
        self.entry_resize_help.setVisible(shown)
        self.form_toggle.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)
        if hasattr(self, "entry_split"):
            self._fit_entry_space()
            QTimer.singleShot(0, self, self._fit_entry_space)

    def _open_form(self) -> None:
        self.form_toggle.setChecked(True)

    def _mark_form_loaded(self) -> None:
        self._form_baseline = self._draft_signature()[3:]
        self._refresh_entry_actions()

    def _form_dirty(self) -> bool:
        return self._draft_signature()[3:] != self._form_baseline

    def _allow_replace(self, title: str = REPLACE_TITLE, words: str = REPLACE_WORDS) -> bool:
        if not self._form_dirty():
            return True
        self._open_form()
        return (
            QMessageBox.question(
                self,
                tr(title),
                tr(words),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            == QMessageBox.StandardButton.Yes
        )

    def _new_form(self) -> None:
        if self._allow_replace():
            self.clear_form()
            self._open_form()
            self.number.setFocus()

    def _form_key(self) -> tuple[int, str] | None:
        return (self.address, self.body) if self.address is not None and self.body else None

    def _stash_form(self) -> None:
        key = self._form_key()
        if key is None:
            return
        self._drafts[key] = {
            "signature": self._draft_signature(),
            "baseline": self._form_baseline,
            "editing": self.editing,
            "deposit_home": self.deposit_home,
            "editing_deposit": self.editing_deposit,
            "authority_revoked": self._form_authority_revoked,
            "proposal": self.proposal,
            "proposal_dismissed": self._proposal_dismissed,
            "other": self.other_ores.isChecked(),
            "title": self.title.text(),
            "message": getattr(self, "_general_form_message", ""),
            "open": self.form_toggle.isChecked(),
            "override": self._form_override,
        }

    def _restore_form(self) -> None:
        saved = self._drafts.pop(self._form_key(), None)
        if saved is not None:
            values = saved["signature"]
            self._form_generation = values[0]
            self.editing = saved["editing"]
            self.deposit_home = saved["deposit_home"]
            self.editing_deposit = saved["editing_deposit"]
            self._form_authority_revoked = saved.get("authority_revoked", False)
            self._set_mode(values[3])
            self.number.setValue(values[4])
            self.coordinates.setText(values[5])
            self.state.setCurrentIndex(max(self.state.findData(values[6]), 0))
            self.note.setText(values[7])
            self.commodity.setEditText(values[8])
            self.deposits = list(values[9])
            self._show_deposits()
            self.other_ores.setChecked(saved["other"])
            self.title.setText(saved["title"])
            self._show_proposal((saved["proposal"] or {}).get("capture"))
            self._proposal_dismissed = saved["proposal_dismissed"]
            self.delete_button.setEnabled(self.editing is not None or self.editing_deposit is not None)
            self.form_toggle.setChecked(saved["open"])
            self._form_override = saved["override"]
            self._form_baseline = saved["baseline"]
            self._general_form_message = saved["message"]
            self._show_form_results()
        self._sync_proposal()
        self._refresh_entry_actions()

    def _refresh_entry_actions(self) -> None:
        if not hasattr(self, "form_toggle") or not hasattr(self, "message"):
            return
        chosen = {deposit.commodity for deposit in self.deposits}
        if typed := self._typed_commodity():
            chosen.add(typed)
        self.form_toggle.setText(
            tr(ENTRY_DIRTY_WORDS if self._form_dirty() else ENTRY_WORDS).format(present.integer_text(len(chosen)))
        )
        results = self._feedback.for_context(self._form_key(), "form")
        if results:
            words = i18n.interface().ntr(*ENTRY_RESULTS_WORDS, len(results))
            self.form_toggle.setText(words.format(self.form_toggle.text(), i18n.interface().num(len(results))))
        self._show_form_results()
        line = self._line(self.table.currentRow())
        self.edit_button.setEnabled(self._cache_commands_current and line is not None)
        home = line[0] if line is not None else self.note_here_home()
        self.new_deposit_button.setEnabled(self._cache_commands_current and home is not None)
        tip = tr(NEW_DEPOSIT_TIP if home is not None else NEW_DEPOSIT_UNAVAILABLE)
        if line is None and home is not None:
            number = home.get("number")
            if number:
                tip = tr(NOTE_HERE_TIP).format(number)
            elif home.get("spot") is not None:
                tip = tr(NOTE_HERE_LOOSE_TIP)
            else:
                reach = distance_text(ground.GROUND_SPOT_RADIUS_M)
                beyond = self._sortie_beyond(self._status) if self._status is not None else None
                tip = (
                    tr(NOTE_HERE_BEYOND_TIP).format(
                        beyond[0], distance_text(beyond[1]), distance_text(self.engine.rules.rhino.rig_range_m), reach
                    )
                    if beyond is not None
                    else tr(NOTE_HERE_TO_NUMBER_TIP).format(reach)
                )
        self.new_deposit_button.setToolTip(tip)
        self.new_button.setEnabled(bool(self.body))

    def clear_form(self) -> None:
        self._drafts.pop(self._form_key(), None)
        self._form_counter = max(self._form_counter, self._form_generation) + 1
        self._form_generation = self._form_counter
        self._form_results_requested.discard(self._form_key())
        self._clear_validation("number")
        self._clear_validation("ore")
        self.editing = None
        self._form_authority_revoked = False
        self.deposits = []
        self.deposit_home = None
        self.editing_deposit = None
        self._proposal_dismissed = False
        self._set_mode("spot")
        self.title.setText(tr("Nouvel emplacement"))
        self.number.setValue(0)
        self.coordinates_field.clear()
        self.state.setCurrentIndex(0)
        self.note.clear()
        self.commodity.setCurrentIndex(-1)
        self.commodity.setEditText("")
        self.other_ores.setChecked(False)
        self.delete_button.setEnabled(False)
        self._show_deposits()
        self._say("")
        self._mark_form_loaded()

    def _show_deposits(self) -> None:
        self._clear_validation("ore")
        self.deposits_label.setText(deposits_text(self.deposits))
        selected = {deposit.commodity for deposit in self.deposits}
        missing = selected - self.ore_checks.keys()
        for symbol in missing:
            self._add_ore_check(symbol, self.ore_flow)
        if missing:
            self._order_entry_fields()
        for symbol, checkbox in self.ore_checks.items():
            blocked = checkbox.blockSignals(True)
            checkbox.setChecked(symbol in selected)
            checkbox.blockSignals(blocked)
        self._refresh_spot_intent()
        self._refresh_entry_actions()

    def _typed_commodity(self) -> str | None:
        """Le minerai tapé ou choisi : un minerai du jeu par son symbole, un nom inconnu tel que tu l'écris."""
        text = self.commodity.currentText().strip()
        if not text:
            return None
        if text in self._commodity_texts:
            return self._commodity_texts[text]  # choisi dans la liste, avec son prix (D236)
        symbol = catalog.commodity_symbol_from_display(text)
        return symbol if symbol in catalog.MINEABLE_COMMODITIES else text

    def _commodity(self) -> str | None:
        """The text entry takes precedence until accepted; checkboxes share the same selected draft."""
        typed = self._typed_commodity()
        if typed is not None:
            return typed
        return self.deposits[0].commodity if len(self.deposits) == 1 else None

    def _show_other_ores(self, visible: bool) -> None:
        if not visible and self.commodity.currentText().strip():
            self.add_deposit()
        self.other_ore_box.setVisible(visible)
        self.custom_ore_row.setVisible(visible)
        self.other_ores.setArrowType(Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow)
        if visible:
            QTimer.singleShot(0, self, lambda: self.form_scroll.ensureWidgetVisible(self.other_ores, 0, 0))
        else:
            QTimer.singleShot(0, self, lambda: self.form_scroll.ensureWidgetVisible(self.other_ores, 0, 0))

    def _show_typed_ore(self, text: str) -> None:
        # A pending custom entry stays visible; it cannot silently contradict the checked draft.
        if text.strip():
            self.other_ores.setChecked(True)
            if self.form_mode == "deposit" or self._existing_location() is not None:
                self.deposits = []
                self._show_deposits()

    def _add_ore_check(self, symbol: str, flow: FlowLayout, tip: str = "") -> None:
        checkbox = QCheckBox(deposit_name(symbol))
        checkbox.installEventFilter(self)
        checkbox.setToolTip(tip or deposit_name(symbol))
        checkbox.toggled.connect(lambda checked, ore=symbol: self._ore_toggled(ore, checked))
        self.ore_checks[symbol] = checkbox
        flow.addWidget(checkbox)

    def _order_entry_fields(self) -> None:
        """Keep dynamically created ore checks in the form's displayed native Tab path."""
        order: list[QWidget] = [self.state]
        for flow in (self.ore_flow, self.other_ore_flow):
            if flow is self.other_ore_flow:
                order.append(self.other_ores)
            for index in range(flow.count()):
                widget = flow.itemAt(index).widget()
                if isinstance(widget, QCheckBox):
                    order.append(widget)
        order.extend(
            (
                self.commodity,
                self.add_button,
                self.undo_button,
                self.proposal_apply,
                self.proposal_apart,
                self.note,
                self.save_button,
                self.delete_button,
            )
        )
        for previous, following in zip(order, order[1:], strict=False):
            QWidget.setTabOrder(previous, following)

    def _ore_toggled(self, symbol: str, checked: bool) -> None:
        """Checking edits only the draft; a physical deposit accepts one explicitly chosen mineral."""
        single = self.form_mode == "deposit" or self._existing_location() is not None
        if checked and single:
            self.deposits = [ground.Deposit(symbol)]
            self.commodity.setCurrentIndex(-1)
            self.commodity.setEditText("")
        elif checked:
            if all(deposit.commodity != symbol for deposit in self.deposits):
                self.deposits.append(ground.Deposit(symbol))
        else:
            self.deposits = [deposit for deposit in self.deposits if deposit.commodity != symbol]
        self._show_deposits()

    def _focus_ore(self) -> None:
        chosen = next((self.ore_checks[d.commodity] for d in self.deposits if d.commodity in self.ore_checks), None)
        chosen = chosen or next(iter(self.ore_checks.values()), self.other_ores)
        chosen.setFocus()
        QTimer.singleShot(0, self, self._reveal_focused_field)

    def _commodity_entered(self) -> None:
        """Entrée dans le champ du minerai : ajouté à l'emplacement, ou le gisement enregistré."""
        if self.form_mode == "deposit" or self._existing_location() is not None:
            self.save()
        else:
            self.add_deposit()

    def add_deposit(self) -> None:
        """Le minerai de la saisie dans la liste de l'emplacement : un minerai du jeu par son symbole, un nom inconnu
        tel que tu l'écris ; une fois chacun."""
        commodity = self._typed_commodity()
        if commodity is None:
            return
        if self.form_mode == "deposit":
            self.deposits = []
        if all(existing.commodity != commodity for existing in self.deposits):
            self.deposits.append(ground.Deposit(commodity))
        self.commodity.setCurrentIndex(-1)
        self.commodity.setEditText("")
        self._show_deposits()

    def remove_last_deposit(self) -> None:
        if self.deposits:
            self.deposits.pop()
            self._show_deposits()

    def take_here(self) -> None:
        """Fill coordinates from the position read and supply a number only for a new unnumbered location."""
        status = self._surface_status()
        if not self.body:
            self._say(tr(NO_BODY_WORDS))
            return
        if status is None or not status.on_surface or status.body != self.body:
            self._say(tr(NOT_HERE_WORDS).format(self.body))
            return
        position = coordinates_text(status.latitude, status.longitude)
        if (
            self.coordinates.text()
            and self.coordinates.text() != position
            and not self._allow_replace(REPLACE_POSITION_TITLE, REPLACE_POSITION_WORDS)
        ):
            return
        self._open_form()
        self.coordinates.setText(position)
        if self.form_mode == "spot" and self.editing is None and not self.number.value():
            spots = self._spots(self.body)
            target = ground.destination_number(status.destination_raw) or ground.destination_number(status.destination)
            self.number.setValue(target or ground.first_free_number(spots))
        self._say("")

    def _edit_row(self, row: int, column: int) -> bool:
        """La ligne dans la saisie : un emplacement pour le modifier, un groupe de récoltes pour le numéroter (sa
        position et ses minerais récoltés déjà remplis) ; un gisement noté ou une capture pour les modifier ou la
        qualifier, un gisement de tes récoltes pour le noter (D229). Un double-clic sur ➤ ou + reste à leur action."""
        command = self._command_capture()
        if not self._command_current(command) or column in (GO_COLUMN, ADD_COLUMN):
            return False
        line = self._line(row)
        if line is None:
            return False
        entry, child = line
        if entry.get("proposed"):
            # A fresh numbered proposal carries no observation and does not discard an unfinished new draft.
            if self.editing is not None or self.form_mode != "spot":
                if not self._allow_replace() or not self._command_current(command):
                    return False
                self.clear_form()
            self.number.setValue(int(entry["number"]))
            self._open_form()
            self._refresh_entry_actions()
            return True
        if child is not None:
            if child.get("deposit") is not None:
                return self._edit_deposit(entry, child)
            return self.new_deposit(entry, (child["latitude"], child["longitude"]), child.get("commodity"))
        spot = entry.get("spot")
        home = (self.deposit_home or {}).get("spot")
        if (
            self._form_authority_revoked
            and self.editing is None
            and self.editing_deposit is None
            and spot is not None
            and home is not None
            and spot.id == home.id
        ):
            self.deposit_home = entry
            self._form_authority_revoked = False
            self._say("")
            self._open_form()
            return True
        if spot is not None and self.editing is not None and spot.id == self.editing.id:
            self.editing = spot
            self._form_authority_revoked = False
            self._say("")
            self._open_form()
            return True
        if not self._allow_replace() or not self._command_current(command):
            return False
        self.clear_form()
        if spot is not None:
            self.editing = spot
            self.title.setText(tr("Emplacement {0}").format(spot.number) if spot.number else tr("Emplacement"))
            self.number.setValue(spot.number or 0)
            self.state.setCurrentIndex(max(self.state.findData(spot.state), 0))
            self.note.setText(spot.note or "")
            self.delete_button.setEnabled(True)
        else:
            spots = self._spots(self.body or "")
            self.number.setValue(ground.first_free_number(spots))
        latitude, longitude = entry.get("latitude"), entry.get("longitude")
        self.coordinates.setText(
            coordinates_text(latitude, longitude) if latitude is not None and longitude is not None else ""
        )
        self.deposits = list(entry.get("deposits") or [])
        self._show_deposits()
        self._mark_form_loaded()
        self._open_form()
        return True

    # --- la saisie d'un gisement (D229) ---------------------------------------------------------------------------

    def _home_title(self, entry: dict[str, Any] | None, numbered: str, loose: str) -> str:
        number = (entry or {}).get("number")
        return tr(numbered).format(number) if number else tr(loose)

    def new_deposit(
        self,
        entry: dict[str, Any] | None,
        position: tuple[float, float] | None = None,
        commodity: str | None = None,
    ) -> bool:
        """« + Gisement » : un gisement de cette ligne (un emplacement, ou des récoltes à numéroter), à cette position
        si elle est connue (la tienne pour « Noter ici », celle d'un gisement de tes récoltes), sinon à la tienne quand
        tu es sur le corps de l'onglet (« ta position est celle du gisement », tu la changes) ; le minerai d'abord."""
        command = self._command_capture()
        if not self._command_current(command):
            return False
        if entry is None:
            self._say(tr(CHOOSE_ROW_WORDS))
            return False
        if not self._allow_replace() or not self._command_current(command):
            return False
        if entry.get("proposed"):
            self.clear_form()
            self.number.setValue(int(entry["number"]))
            self._mark_form_loaded()
            self._open_form()
            return True
        self.clear_form()
        self._set_mode("deposit")
        self.deposit_home = entry
        self.title.setText(self._home_title(entry, NEW_DEPOSIT_WORDS, NEW_LOOSE_DEPOSIT_WORDS))
        if position is None:
            status = self._surface_status()
            if status is not None and status.on_surface and status.body == self.body:
                position = (float(status.latitude), float(status.longitude))  # type: ignore[arg-type]
        if position is not None:
            self.coordinates.setText(coordinates_text(*position))
        if commodity:
            self.deposits = [ground.Deposit(commodity)]
            self._show_deposits()
        self._mark_form_loaded()
        self._open_form()
        self._focus_ore()
        return True

    def _new_deposit_for_selection(self) -> None:
        """Use the selected parent first, otherwise the Rhino's current deposit assignment."""
        row = self.table.currentRow()
        entry = self._entry(row) if row >= 0 else None
        if entry is not None:
            self.new_deposit(entry)
        else:
            self.note_here()

    def note_here_home(self, status: SurfaceStatus | None = None) -> dict[str, Any] | None:
        """Où « Noter ici » range un gisement (D229, D232) : là où irait une capture prise au même endroit
        (`ground.deposit_home`). Dans le Rhino sur le corps de l'onglet : l'emplacement de ta sortie numérotée en cours
        tant que tu es à la portée des foreuses de lui (`[mining.rhino] rig_range_m`, 4,5 km), sinon l'emplacement situé
        le plus proche à 500 m au plus, sinon un emplacement à numéroter (une ligne sans emplacement, `spot` None) ;
        None ailleurs."""
        status = status if status is not None else self._status
        if status is None or status.vehicle != "srv" or not status.on_surface or status.body != self.body:
            return None
        if status.latitude is None or status.longitude is None:
            return None
        here = ground.GroundDeposit(
            None, self.body, float(status.latitude), float(status.longitude), created_at=status.at
        )
        spots = [entry["spot"] for entry in self.rows if entry.get("spot") is not None]
        found = ground.deposit_home(
            here,
            spots,
            self._sorties(),
            status.radius or self._radius,
            ground.GROUND_SPOT_RADIUS_M,
            self.engine.rules.rhino.rig_range_m,
        )
        entry = next((e for e in self.rows if e.get("spot") is not None and e["spot"].id == found), None)
        if found is not None and entry is not None:
            return entry
        return {"spot": None, "number": None, "key": None, "latitude": here.latitude, "longitude": here.longitude}

    def _sortie_beyond(self, status: SurfaceStatus) -> tuple[int, float] | None:
        """L'emplacement de ta sortie numérotée en cours quand tu es au-delà de la portée des foreuses de lui (D232) :
        son numéro et sa distance ; None sinon."""
        radius = status.radius or self._radius
        sortie = ground.sortie_at(self._sorties(), str(self.body), status.at)
        if sortie is None or not radius or status.latitude is None or status.longitude is None:
            return None
        spot = ground.sortie_spot(sortie, [entry["spot"] for entry in self.rows if entry.get("spot") is not None])
        if spot is None or not spot.located:
            return None
        gap = ground.distance_m(status.latitude, status.longitude, spot.latitude, spot.longitude, radius)  # type: ignore[arg-type]
        return (spot.number or sortie.number, gap) if gap > self.engine.rules.rhino.rig_range_m else None

    def note_here(self) -> None:
        """« Noter ici » : un gisement à ta position, à l'emplacement de ta sortie ou le plus proche (D229)."""
        status = self._surface_status()
        home = self.note_here_home(status)
        if home is None or status is None:
            self._say(tr(NOT_HERE_WORDS).format(self.body or "?"))
            return
        home = next((entry for entry in self.rows if entry.get("key") == home.get("key")), home)
        self.new_deposit(home, (float(status.latitude), float(status.longitude)))  # type: ignore[arg-type]

    def _edit_deposit(self, entry: dict[str, Any], child: dict[str, Any]) -> bool:
        """Un gisement noté dans la saisie, pour le modifier ; une capture, pour la qualifier (son minerai)."""
        command = self._command_capture()
        if not self._command_current(command):
            return False
        deposit = child.get("deposit")
        if deposit is None:
            return False
        if self.editing_deposit is not None and self.editing_deposit.id == deposit.id:
            self.editing_deposit = deposit
            self.deposit_home = entry
            self._form_authority_revoked = False
            self._say("")
            self._open_form()
            self._focus_ore()
            return True
        if not self._allow_replace() or not self._command_current(command):
            return False
        self.clear_form()
        self._set_mode("deposit")
        self.deposit_home = entry
        self.editing_deposit = deposit
        if deposit.to_qualify:
            self.title.setText(self._home_title(entry, CAPTURE_TITLE_WORDS, LOOSE_CAPTURE_TITLE_WORDS))
        elif entry.get("number"):
            self.title.setText(tr(DEPOSIT_TITLE_WORDS).format(child.get("letter") or "?", entry["number"]))
        else:
            self.title.setText(tr(LOOSE_DEPOSIT_TITLE_WORDS).format(child.get("letter") or "?"))
        self.coordinates.setText(coordinates_text(deposit.latitude, deposit.longitude))
        ore = deposit.commodity or (child.get("association") or {}).get("commodity")
        if not ore and deposit.to_qualify:
            seen = ground.seen_commodities([entry])
            ore = next(iter(seen)) if len(seen) == 1 else None
        if ore:
            self.deposits = [ground.Deposit(ore)]
            self._show_deposits()
        self.state.setCurrentIndex(max(self.state.findData(deposit.state), 0))
        self.note.setText(deposit.note or "")
        self.delete_button.setEnabled(True)
        self._show_proposal(child if deposit.to_qualify else None)
        self._mark_form_loaded()
        self._open_form()
        self._focus_ore()
        return True

    def qualify(self, entry: dict[str, Any], child: dict[str, Any]) -> None:
        """Qualifier une capture : un clic sur sa ligne, son minerai dans la même liste (D229)."""
        self._edit_deposit(entry, child)

    def _show_proposal(self, child: dict[str, Any] | None) -> None:
        """Ce que propose une capture tout près d'un gisement connu (`ground.capture_proposal`)."""
        proposal = (child or {}).get("proposal")
        association = (child or {}).get("association")
        separate = bool(getattr((child or {}).get("deposit"), "capture_separate", False))
        self._proposal_dismissed = separate
        self.proposal = {**proposal, "capture": child} if proposal and child is not None and not separate else None
        self.proposal_box.setVisible(bool(child and (proposal or separate or association)))
        self.proposal_apply.setVisible(bool(self.proposal and (not association or proposal["kind"] == ground.UPDATE)))
        self.proposal_apply.setEnabled(self._cache_commands_current)
        self.proposal_apart.setText(tr(ALLOW_CAPTURE_MATCH_WORDS if separate else APART_BUTTON_WORDS))
        self.proposal_apart.setToolTip(tr(ALLOW_CAPTURE_MATCH_TIP if separate else APART_TIP))
        self.proposal_label.setStyleSheet(f"color: {theme.color('accent' if association or separate else 'warn')};")
        if self.editing_deposit is not None and self.editing_deposit.to_qualify:
            self.title.setText(
                self._home_title(
                    self.deposit_home or {},
                    MATCHED_CAPTURE_TITLE if association else CAPTURE_TITLE_WORDS,
                    LOOSE_MATCHED_CAPTURE_TITLE if association else LOOSE_CAPTURE_TITLE_WORDS,
                )
            )
        if separate:
            self.proposal_label.setText(tr(SEPARATE_CAPTURE_WORDS))
            return
        if association:
            self.proposal_label.setText(
                tr(MATCHED_CAPTURE_DETAILS).format(
                    association["letter"],
                    deposit_name(association["commodity"]),
                    distance_text(association["distance"]),
                )
            )
            if proposal and proposal["kind"] == ground.UPDATE:
                self.proposal_apply.setText(tr(UPDATE_BUTTON_WORDS).format(proposal["letter"]))
            return
        if self.proposal is None:
            return
        ores = proposal.get("commodities") or ([proposal["commodity"]] if proposal.get("commodity") else [])
        ore = ", ".join(deposit_name(str(symbol)) for symbol in ores) if ores else "?"
        gap = distance_text(proposal["distance"])
        if proposal["kind"] == ground.UPDATE:
            self.proposal_label.setText(tr(UPDATE_WORDS).format(gap, proposal["letter"], ore))
            self.proposal_apply.setText(tr(UPDATE_BUTTON_WORDS).format(proposal["letter"]))
        else:
            self.proposal_label.setText(tr(SAME_WORDS).format(gap, proposal["letter"], ore))
            self.proposal_apply.setText(tr(SAME_BUTTON_WORDS))
        if proposal.get("ambiguous"):
            self.proposal_label.setText(tr(UNCERTAIN_CAPTURE_MATCH) + "\n" + self.proposal_label.text())

    def _sync_proposal(self) -> None:
        """Update a screenshot's suggestion without reloading or rebasing its editable fields."""
        if self.editing_deposit is None or not self.editing_deposit.to_qualify:
            return
        child = next(
            (
                child
                for entry in self.rows
                for child in entry.get("children") or []
                if getattr(child.get("deposit"), "id", None) == self.editing_deposit.id and ground.is_capture(child)
            ),
            None,
        )
        self._show_proposal(child)

    def _apply_proposal(self, child: dict[str, Any] | None) -> None:
        """« Mettre à jour B » : le gisement noté prend la position de la capture, qui s'efface ; « C'est le même » : la
        capture s'efface (le gisement de tes récoltes est déjà précis)."""
        command = self._command_capture()
        if not self._command_current(command) or self._pending_form:
            return
        if child is not None:
            proposal = {**(child.get("proposal") or {}), "capture": child}
        else:
            proposal = self.proposal or {}
        capture = (proposal.get("capture") or {}).get("deposit")
        if self.address is None or capture is None or capture.id is None or not proposal.get("kind"):
            return
        if self._object_pending(f"deposit:{capture.id}"):
            return
        clear = self.editing_deposit is not None and self.editing_deposit.id == capture.id
        if clear and not self._form_context_current():
            return
        target_id = proposal.get("deposit_id") if proposal["kind"] == ground.UPDATE else None
        affected = (f"deposit:{target_id}",) if target_id is not None else ()
        if any(self._object_pending(key) for key in affected):
            return
        intent = self._intent(
            "capture",
            channel="form" if clear else "line",
            object_key=f"deposit:{capture.id}",
            object_label=self._deposit_label(int(target_id if target_id is not None else capture.id)),
            affected=affected,
        )
        if (clear and not self._allow_replace()) or not self._command_current(command):
            return
        try:
            if proposal["kind"] == ground.UPDATE and proposal.get("deposit_id") is not None:
                handle = self.engine.merge_ground_capture(self.address, int(capture.id), int(proposal["deposit_id"]))
                said = tr(UPDATED_WORDS).format(proposal["letter"])
            else:
                handle = self.engine.delete_ground_deposit(self.address, int(capture.id))
                said = tr(SAME_DONE_WORDS).format(proposal["letter"])
        except Exception as exc:  # noqa: BLE001 - la saisie dit pourquoi
            self._write_failed(intent, exc)
            return
        self._finish_form_write(handle, said, clear=clear, intent=intent)

    def add_apart(self) -> None:
        """Persist an explicit matching choice without saving or discarding the editable draft."""
        capture = self.editing_deposit
        if self._pending_form or capture is None or not capture.to_qualify or self.address is None or not self.body:
            return
        if not self._form_context_current():
            return
        separate = not capture.capture_separate
        if self._object_pending(f"deposit:{capture.id}"):
            return
        generation, context = self._form_generation, self._form_key()
        intent = self._intent("capture", object_key=f"deposit:{capture.id}")
        try:
            handle = self.engine.set_ground_capture_separate(
                self.address, self.body, int(capture.id), capture.created_at, separate
            )
        except Exception as exc:  # noqa: BLE001 - preserve the draft and report the refused choice
            self._write_failed(intent, exc)
            return

        def accepted() -> None:
            capture.capture_separate = separate
            saved = self._drafts.get(context)
            if saved is not None and saved["signature"][0] == generation:
                saved["proposal_dismissed"] = separate
            if self._form_generation == generation and self._form_key() == context:
                self._proposal_dismissed = separate
                child = next(
                    (
                        child
                        for entry in self.rows
                        for child in entry.get("children") or []
                        if getattr(child.get("deposit"), "id", None) == capture.id
                    ),
                    None,
                )
                if child is not None:
                    self._show_proposal(
                        {**child, "deposit": capture, "association": None if separate else child.get("association")}
                    )

        self._finish_form_write(
            handle,
            tr(SEPARATE_CAPTURE_WORDS if separate else CAPTURE_MATCH_ALLOWED),
            clear=False,
            accepted=accepted,
            intent=intent,
        )
        self._focus_ore()

    def _save_deposit(self, *, home: dict[str, Any] | None = None, commodity: str | None = None) -> None:
        if self.address is None or not self.body:
            self._say(tr(NO_BODY_WORDS))
            return
        if not self._form_context_current():
            return
        if self.editing_deposit is not None and self._object_pending(f"deposit:{self.editing_deposit.id}"):
            return
        if not self.coordinates_field.validate(required=True, missing_words=NO_POSITION_WORDS):
            self._open_form()
            self.coordinates.setFocus()
            QTimer.singleShot(0, self, lambda: self._reveal_field(self.coordinates_field))
            return
        position = self.coordinates_field.position()
        assert position is not None
        choices = {deposit.commodity for deposit in self.deposits}
        if typed := self._typed_commodity():
            choices = {typed} if self.form_mode == "deposit" else choices | {typed}
        if len(choices) > 1:
            self._say(tr(SINGLE_DEPOSIT_ORE_WORDS), owner="ore")
            return
        commodity = commodity if commodity is not None else next(iter(choices), None)
        if commodity is None:
            self._say(tr(NO_ORE_WORDS), owner="ore")
            return
        home = (self.deposit_home or {}) if home is None else home
        spot = home.get("spot")
        said = (
            self._added_words(home, position)
            if self.editing_deposit is None or self.editing_deposit.to_qualify
            else None
        )
        intent = self._intent(
            "save", object_key=f"deposit:{self.editing_deposit.id}" if self.editing_deposit is not None else None
        )
        try:
            handle = self.engine.save_ground_deposit(
                self.address,
                self.body,
                self.editing_deposit.id if self.editing_deposit is not None else None,
                spot.id if spot is not None else None,
                position[0],
                position[1],
                commodity,
                self.state.currentData(),
                self.note.text().strip(),
            )
        except Exception as exc:  # noqa: BLE001 - la saisie dit pourquoi
            self._write_failed(intent, exc)
            return
        focus = (str(home["key"]), position[0], position[1]) if home.get("key") else None
        self._finish_form_write(handle, said or tr(DEPOSIT_SAVED_WORDS).format(self.body), focus, intent=intent)

    def _draft_signature(self) -> tuple[Any, ...]:
        """A result may clear only the exact draft that requested it, including its location context."""
        return (
            self._form_generation,
            self.address,
            self.body,
            self.form_mode,
            self.number.value(),
            self.coordinates.text(),
            self.state.currentData(),
            self.note.text(),
            self.commodity.currentText(),
            tuple(self.deposits),
            getattr(self.editing, "id", None),
            getattr(self.editing_deposit, "id", None),
            (self.deposit_home or {}).get("key"),
        )

    def _watch_write(self, handle: Any, finished: Callable[[BaseException | None], None]) -> None:
        """Poll only this write's stable result; the child timer dies with the panel and never blocks Qt."""
        if handle.done.is_set():
            finished(handle.error)
            return
        timer = QTimer(self)
        timer.setInterval(30)

        def check() -> None:
            if handle.done.is_set():
                timer.stop()
                timer.deleteLater()
                finished(handle.error)

        timer.timeout.connect(check)
        timer.start()

    def _intent(
        self,
        operation: str,
        *,
        channel: str = "form",
        object_key: str | None = None,
        state: str | None = None,
        object_label: str | None = None,
        affected: tuple[str, ...] = (),
    ) -> ground_feedback.Intent:
        """Freeze the origin before calling the engine; a later navigation cannot retarget the result."""
        self._intent_counter += 1
        assert self.address is not None and self.body
        return ground_feedback.Intent(
            self._intent_counter,
            self.address,
            self.system_name or "",
            self.body,
            operation,
            object_key or f"draft:{self._form_generation}",
            channel,
            self._draft_signature(),
            state,
            object_label
            if object_label is not None
            else (
                tr(RESULT_SPOT_WORDS).format(self.number.value())
                if self.form_mode == "spot" and self.number.value()
                else self.title.text()
            ),
            affected,
        )

    def _write_failed(self, intent: ground_feedback.Intent, error: BaseException) -> None:
        result = self._feedback.start(intent, "")
        self._feedback.finish(result, error)
        self._show_feedback()
        if intent.channel == "form" and self._draft_signature() == intent.signature and self.form_body.isVisible():
            visible_signature = self._draft_signature()
            QTimer.singleShot(0, self, lambda: self._reveal_form_result(visible_signature))

    def _object_pending(self, key: str) -> bool:
        return bool(self._object_writes.get((self.address, self.body, key)))

    def _deposit_label(self, identity: int) -> str:
        for entry in self.rows:
            for child in entry.get("children") or []:
                if getattr(child.get("deposit"), "id", None) == identity:
                    return tr(RESULT_DEPOSIT_WORDS).format(child.get("letter") or "?", entry.get("number") or "–")
        return tr(RESULT_DEPOSIT_WORDS).format("?", "–")

    def _register_write(self, intent: ground_feedback.Intent) -> None:
        for object_key in (intent.object_key, *intent.affected):
            self._object_writes.setdefault((*intent.context, object_key), set()).add(intent.serial)

    def _acknowledge_write(self, intent: ground_feedback.Intent, error: BaseException | None) -> None:
        if error is None:
            self._acknowledged_writes.add(intent.serial)
        else:
            for object_key in (intent.object_key, *intent.affected):
                key = (*intent.context, object_key)
                self._object_writes.get(key, set()).discard(intent.serial)
                if not self._object_writes.get(key):
                    self._object_writes.pop(key, None)

    def _reveal_form_result(self, signature: tuple[Any, ...]) -> None:
        if self._draft_signature() == signature and self.form_body.isVisible() and self.message.isVisible():
            top = self.message.mapTo(self.form_scroll.widget(), QPoint(0, 0)).y()
            self.form_scroll.ensureVisible(0, top + 8, 0, 8)

    def _show_feedback(self) -> None:
        self._refresh_entry_actions()
        if self.body:
            self._show_summary()
        else:
            self._show_read_state()

    def _reveal_line_results(self) -> None:
        top = self.line_results.mapTo(self.summary_contents, QPoint(0, 0)).y()
        self.summary_scroll.ensureVisible(0, top + 8, 0, 8)

    def _finish_form_write(
        self,
        handle: Any,
        said: str,
        focus: tuple[str, float, float] | None = None,
        *,
        clear: bool = True,
        accepted: Callable[[], None] | None = None,
        intent: ground_feedback.Intent | None = None,
    ) -> None:
        intent = intent or self._intent("save")
        signature = intent.signature
        result = self._feedback.start(intent, said)
        self._register_write(intent)
        if intent.channel == "form":
            self._pending_form = True
            self.save_button.setEnabled(False)
        self._show_feedback()
        self._render()

        def finished(error: BaseException | None) -> None:
            if intent.channel == "form":
                self._pending_form = False
                self.save_button.setEnabled(True)
            self._feedback.finish(result, error)
            self._acknowledge_write(intent, error)
            result.display_pending = error is None
            if error is None and accepted is not None:
                accepted()
            current = self._draft_signature() == signature
            saved_key = signature[1:3]
            saved = self._drafts.get(saved_key)
            suspended = saved is not None and saved["signature"] == signature
            if error is None and clear and current:
                if focus is not None:
                    self.unfolded.add(focus[0])
                    self._focus = focus
                self.clear_form()
            elif error is None and clear and suspended:
                self._drafts.pop(saved_key)
            self._show_feedback()
            self._render()
            if current and intent.channel == "form" and self.form_body.isVisible():
                visible_signature = self._draft_signature()
                QTimer.singleShot(0, self, lambda: self._reveal_form_result(visible_signature))
            if error is None and self.address == intent.address:
                self._load_survey(force=True)

        self._watch_write(handle, finished)

    def _added_words(self, home: dict[str, Any], position: tuple[float, float]) -> str:
        """« gisement ajouté à l'emplacement 6, à 1,0 km du gisement A » (le plus proche de ses gisements), « … à
        numéroter » sans emplacement (D237)."""
        number = home.get("number")
        if not number:
            return tr(DEPOSIT_LOOSE_ADDED_WORDS).format(self.body)
        near: tuple[float, str] | None = None
        radius = self._radius
        for child in home.get("children") or []:
            if ground.is_capture(child) or not child.get("letter") or not radius:
                continue
            if child.get("latitude") is None or child.get("longitude") is None:
                continue
            gap = ground.distance_m(position[0], position[1], child["latitude"], child["longitude"], radius)
            if gap > 1.0 and (near is None or gap < near[0]):
                near = (gap, str(child["letter"]))
        if near is None:
            return tr(DEPOSIT_ADDED_WORDS).format(number)
        return tr(DEPOSIT_ADDED_NEAR_WORDS).format(number, distance_text(near[0]), near[1])

    def _delete_deposit(self, child: dict[str, Any]) -> None:
        command = self._command_capture()
        if not self._command_current(command):
            return
        deposit = child.get("deposit")
        if deposit is None or deposit.id is None or self.address is None or self._pending_form:
            return
        if self._object_pending(f"deposit:{deposit.id}"):
            return
        words = CAPTURE_DELETE_WORDS if deposit.to_qualify else DEPOSIT_DELETE_WORDS
        answer = QMessageBox.question(
            self,
            tr(DEPOSIT_DELETE_TITLE),
            tr(words).format(deposit.body),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or not self._command_current(command):
            return
        clear = self.editing_deposit is not None and self.editing_deposit.id == deposit.id
        intent = self._intent(
            "delete",
            channel="form" if clear else "line",
            object_key=f"deposit:{deposit.id}",
            object_label=self._deposit_label(int(deposit.id)),
        )
        try:
            handle = self.engine.delete_ground_deposit(self.address, int(deposit.id))
        except Exception as exc:  # noqa: BLE001
            self._write_failed(intent, exc)
            return
        self._finish_form_write(handle, tr("gisement supprimé"), clear=clear, intent=intent)

    def _state_changed(self, item: QTableWidgetItem) -> None:
        """Declare a physical deposit depleted without changing its parent or harvesting history."""
        if self._rendering or item.column() != STATE_COLUMN or self.address is None or not self.body:
            return
        if not self._command_current(self._command_capture()):
            self._render_signature = None
            self._cache_painting = self._sheet_cache is not None
            try:
                self._render()
            finally:
                self._cache_painting = False
            return
        line = self._line(item.row())
        if line is None or line[1] is None or ground.is_capture(line[1]):
            return
        entry, child = line
        state = "exhausted" if item.checkState() == Qt.CheckState.Checked else None
        key = (self.address, self.body, str(child["key"]))
        if self._object_pending(str(child["key"])):
            self._render()
            return
        if state == child.get("state"):
            return
        deposit = child.get("deposit")
        spot = entry.get("spot")
        intent = self._intent(
            "state",
            channel="line",
            object_key=str(child["key"]),
            state=state,
            object_label=tr(RESULT_DEPOSIT_WORDS).format(child.get("letter") or "?", entry.get("number") or "–"),
        )
        try:
            handle = self.engine.save_ground_deposit(
                self.address,
                self.body,
                deposit.id if deposit is not None else None,
                deposit.spot_id if deposit is not None else spot.id if spot is not None else None,
                deposit.latitude if deposit is not None else child["latitude"],
                deposit.longitude if deposit is not None else child["longitude"],
                deposit.commodity if deposit is not None else child.get("commodity"),
                state,
                deposit.note if deposit is not None else child.get("note"),
            )
        except Exception as exc:  # noqa: BLE001 - the handle owns a safe, scoped acknowledgement
            self._write_failed(intent, exc)
            self._render()
            return
        self._pending_states.add(key)
        said = tr(STATE_SAVED_WORDS).format(child.get("letter") or "?", entry.get("number") or "–")
        result = self._feedback.start(intent, said)
        self._register_write(intent)
        self._render()

        def finished(error: BaseException | None) -> None:
            self._feedback.finish(result, error)
            self._acknowledge_write(intent, error)
            if error is not None:
                self._pending_states.discard(key)
            else:
                result.display_pending = True
                self._awaiting_states.add(key)
            if self.address == intent.address:
                self._show_feedback()
                self._render()
                if error is None:
                    self._load_survey(force=True)

        self._watch_write(handle, finished)

    def save(self) -> None:
        if self._pending_form:
            return
        if self.editing is not None and self._object_pending(f"spot:{self.editing.id}"):
            return
        if self.form_mode == "deposit":
            self._save_deposit()
            return
        if self.address is None or not self.body:
            self._say(tr(NO_BODY_WORDS))
            return
        if not self._form_context_current():
            return
        number = self.number.value() or None
        home = self._existing_location()
        if home is not None:
            commodities = {deposit.commodity for deposit in self.deposits}
            if commodity := self._commodity():
                commodities.add(commodity)
            if len(commodities) > 1:
                self._say(tr(SINGLE_DEPOSIT_ORE_WORDS), owner="ore")
                return
            self._save_deposit(home=home, commodity=next(iter(commodities), None))
            return
        if number is not None and any(
            spot.number == number and (self.editing is None or spot.id != self.editing.id)
            for spot in self._spots(self.body)
        ):
            self._say(tr(NUMBER_TAKEN_WORDS).format(number, self.body), owner="number")
            return
        if not self.coordinates_field.validate():
            self._open_form()
            self.coordinates.setFocus()
            QTimer.singleShot(0, self, lambda: self._reveal_field(self.coordinates_field))
            return
        position = self.coordinates_field.position()
        if self.commodity.currentText().strip():
            self.add_deposit()  # un minerai tapé sans « Ajouter » compte aussi
        intent = self._intent("save", object_key=f"spot:{self.editing.id}" if self.editing is not None else None)
        try:
            handle = self.engine.save_ground_spot(
                self.address,
                self.body,
                self.editing.id if self.editing is not None else None,
                number,
                position[0] if position else None,
                position[1] if position else None,
                self.deposits,
                self.state.currentData(),
                self.note.text().strip(),
            )
        except Exception as exc:  # noqa: BLE001 - la saisie dit pourquoi
            self._write_failed(intent, exc)
            return
        self._finish_form_write(handle, tr("emplacement enregistré sur {0}").format(self.body), intent=intent)

    def delete(self) -> None:
        if (self.editing is not None or self.editing_deposit is not None) and not self._form_context_current():
            return
        if self.form_mode == "deposit":
            if self.editing_deposit is not None:
                self._delete_deposit({"deposit": self.editing_deposit})
            return
        if self.editing is not None:
            self.delete_spot(self.editing)

    def delete_spot(self, spot: ground.Spot) -> None:
        """Supprime un emplacement noté, après confirmation : ses récoltes restent, à numéroter."""
        command = self._command_capture()
        if not self._command_current(command) or spot.id is None or self.address is None or self._pending_form:
            return
        if self._object_pending(f"spot:{spot.id}"):
            return
        answer = QMessageBox.question(
            self,
            tr(DELETE_SPOT_TITLE),
            tr(DELETE_WORDS).format(spot.number or "–", spot.body),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or not self._command_current(command):
            return
        clear = self.editing is not None and self.editing.id == spot.id
        intent = self._intent(
            "delete",
            channel="form" if clear else "line",
            object_key=f"spot:{spot.id}",
            object_label=tr(RESULT_SPOT_WORDS).format(spot.number or "–"),
        )
        try:
            handle = self.engine.delete_ground_spot(self.address, int(spot.id))
        except Exception as exc:  # noqa: BLE001
            self._write_failed(intent, exc)
            return
        self._finish_form_write(handle, tr("emplacement supprimé"), clear=clear, intent=intent)

    # --- les données --------------------------------------------------------------------------------------------------

    def set_cache(self, cache: SheetCache, key_provider: Callable[[], ProjectionKey | None]) -> None:
        """Share bounded admitted values while drafts and write receipts stay with this panel."""
        self._sheet_cache, self._cache_key_provider = cache, key_provider

    def _provided_cache_key(self, address: int | None) -> ProjectionKey | None:
        key = self._cache_key_provider() if self._cache_key_provider is not None else None
        return key if isinstance(key, ProjectionKey) and key.address == address else None

    def _surface_status(self) -> SurfaceStatus | None:
        """A warm presentation uses the last native status receipt without polling its file."""
        if self._cache_painting:
            watcher = getattr(self.engine, "_status_watcher", None)
            return watcher.latest if watcher is not None else self._status
        return self.engine.surface_status()

    def _remember_reading(self) -> None:
        cache, key = self._sheet_cache, self._cache_key
        if cache is None or key is None or self.data is None:
            return
        chosen = self._line(self.table.currentRow())
        row_key = (chosen[0].get("key"), (chosen[1] or {}).get("key")) if chosen is not None else ()
        focused = QApplication.focusWidget()
        cache.set_reading(
            key,
            self._view_name("ground"),
            "ground",
            ReadingState(
                inner_scroll=(
                    ("table", self.table.verticalScrollBar().value()),
                    ("horizontal", self.table.horizontalScrollBar().value()),
                    ("summary", self.summary_scroll.verticalScrollBar().value()),
                ),
                row_key=row_key,
                column_key=self.table.currentColumn(),
                collapsed=tuple(sorted(self.unfolded)),
                focus_role="table" if focused is self.table or self.table.isAncestorOf(focused) else None,
                body=self.body,
                extra=(("opened", tuple(sorted(self._opened))),),
            ),
        )

    def _restore_reading(self, key: ProjectionKey) -> None:
        cache = self._sheet_cache
        state = cache.get_reading(key, self._view_name("ground"), "ground") if cache is not None else None
        if state is None:
            return
        token, body = self._read_token, self.body

        def restore() -> None:
            if self._cache_key != key or self._read_token != token or self.body != body:
                return
            if len(state.row_key) == 2:
                self._select_line(*state.row_key)
                if isinstance(state.column_key, int) and 0 <= state.column_key < self.table.columnCount():
                    self.table.setCurrentCell(self.table.currentRow(), state.column_key)
            scroll = dict(state.inner_scroll)
            self.table.verticalScrollBar().setValue(scroll.get("table", 0))
            self.table.horizontalScrollBar().setValue(scroll.get("horizontal", 0))
            self.summary_scroll.verticalScrollBar().setValue(scroll.get("summary", 0))
            if state.focus_role == "table" and self.isVisible():
                self.table.setFocus(Qt.FocusReason.OtherFocusReason)

        restore()
        QTimer.singleShot(0, self, restore)

    def _retain_survey(
        self, *, failed: bool = False, source_revision: tuple[int, int, int, int, int, int] | None = None
    ) -> None:
        cache, key = self._sheet_cache, self._cache_key
        if cache is None or key is None or self._provided_cache_key(self.address) != key:
            return
        revision = source_revision if failed else self._survey_source_revision
        if revision != cache.source_revision(self.address, "ground:survey"):
            return
        if failed:
            self._cache_commands_current = False
            self.edit_button.setEnabled(False)
            self.new_deposit_button.setEnabled(False)
            cache.put(key, "ground:error", True, admission=(self._read_token, revision))
            cache.invalidate(self.address, sections=("ground:survey",))
            return
        if self.data is not None:
            cache.put(
                key,
                "ground:survey",
                {"data": self.data, "rigs": self._rigs, "recovered": self._cache_recovered, "status": self._status},
                admission=(self._read_token, revision),
                received_at=time.monotonic(),
            )
            cache.put(key, "ground:error", False, admission=(self._read_token, revision))

    def _restore_cached(self, key: ProjectionKey | None, preferred_body: str | None) -> bool:
        cache = self._sheet_cache
        if cache is None or key is None:
            return False
        entry = cache.get(key, "ground:survey", allow_dirty=True)
        if entry is None or not isinstance(entry.value, dict):
            return False
        saved = entry.value
        data = saved.get("data")
        if not isinstance(data, dict) or data.get("address") != self.address:
            return False
        error = cache.get(key, "ground:error", allow_dirty=True)
        failed = error is not None and error.value is True
        watcher = getattr(self.engine, "_status_watcher", None)
        status = watcher.latest if watcher is not None else self._status
        self._survey_source_revision = entry.admission[1] if len(entry.admission) == 2 else None
        fresh = (
            not entry.dirty
            and self._survey_source_revision == cache.source_revision(self.address, "ground:survey")
            and not failed
            and saved.get("status") == status
            and not self._pending_form
            and not any(key[0] == self.address and serials for key, serials in self._object_writes.items())
        )
        self._cache_commands_current = fresh
        same_data = self.data == data
        self.data = data
        if not same_data:
            self._data_version += 1
            self._commodities_body = None
        reading = cache.get_reading(key, self._view_name("ground"), "ground")
        if reading is not None and not same_data:
            self._opened = set(dict(reading.extra).get("opened", ()))
            self.unfolded = set(reading.collapsed)
            if not preferred_body:
                self._wanted_body = reading.body
        self._rigs = saved.get("rigs") if saved.get("status") == status else None
        self._cache_recovered = bool(saved.get("recovered")) if saved.get("status") == status else False
        self._read_status = "error" if failed else "ready" if fresh else "loading"
        self.stale = not fresh
        self._cache_painting = True
        try:
            if fresh:
                self._resolve_navigation_body()
            if not same_data or preferred_body:
                self._show_bodies()
            else:
                self._render()
            self._show_read_state()
        finally:
            self._cache_painting = False
        if not same_data:
            self._restore_reading(key)
        return fresh or failed

    def revoke_form_identity(self, address: int | None) -> None:
        """Keep drafts but require a new selection after received ground changes."""
        if address is None:
            return
        if self.address == address and (
            self.editing is not None
            or self.editing_deposit is not None
            or (self.deposit_home or {}).get("spot") is not None
        ):
            self._form_authority_revoked = True
        for key, saved in self._drafts.items():
            if key[0] == address and (
                saved.get("editing") is not None
                or saved.get("editing_deposit") is not None
                or (saved.get("deposit_home") or {}).get("spot") is not None
            ):
                saved["authority_revoked"] = True

    def mark_stale(self, *, revoke_form: bool = True) -> None:
        """Obsolete pending reads so a visible source change can request a fresh survey."""
        if revoke_form:
            self.revoke_form_identity(self.address)
        if self._read_pending:
            self._read_token += 1
            self._read_pending = False
        self.stale = True
        if self._sheet_cache is not None:
            self._cache_commands_current = False
        self._render_signature = None
        if self._sheet_cache is not None:
            self._sheet_cache.invalidate(self.address, sections=("ground:survey",))

    def show_waiting(self, name: str | None) -> None:
        """La fiche passe à un autre système : rien de l'ancien, en attendant le nouveau."""
        self._remember_reading()
        self._cache_key = None
        self._survey_source_revision = None
        self._cache_commands_current = self._sheet_cache is None
        self._render_signature = None
        self._stash_form()
        if self._navigation_body is not None:
            self._wanted_body = None
        self._navigation_body = None
        self._missing_navigation_body = None
        self._read_token += 1
        self._read_pending = False
        self._read_status = "context"
        self.system_name = name
        self.address = None
        self.body = None
        self._form_override = None
        self.form_toggle.setChecked(False)
        self._form_override = None
        self.data = None
        self.stale = True
        self.rows = []
        self.lines = []
        self.table.setRowCount(0)
        self.empty.setVisible(False)
        self.summary.setVisible(False)
        self.summary_scroll.setVisible(False)
        self.live.setText("")
        blocked = self.bodies.blockSignals(True)
        while self.bodies.count():
            self.bodies.removeTab(0)
        self.bodies.blockSignals(blocked)
        self.clear_form()
        self._show_read_state()

    def show_system(self, address: int | None, name: str | None, *, preferred_body: str | None = None) -> None:
        """Les emplacements d'un système, demandés au fil des vues s'ils manquent ou ont changé ; la ligne en direct et
        les distances suivent ta position tant que la facette est montrée."""
        self._show_location_terms()
        if address is None:
            self.show_waiting(name)
            return
        if address != self.address:
            self.show_waiting(name)
            self.address = int(address)
            self.body = None
            self.form_toggle.setChecked(False)
            self._form_override = None
            self._auto_body = True
            self._opened = set()
            self._focus = None
            self.clear_form()
        self.address, self.system_name = int(address), name
        self._remember_reading()
        previous_key = self._cache_key
        self._cache_key = self._provided_cache_key(self.address)
        if previous_key != self._cache_key and self._read_pending:
            self._read_token += 1
            self._read_pending = False
            self.stale = True
        if preferred_body:
            self._navigation_body = (int(address), preferred_body)
            self._wanted_body = preferred_body
            self._missing_navigation_body = None
        if not self._read_pending and self._restore_cached(self._cache_key, preferred_body):
            return
        if self._read_status == "error":
            self._render()
        elif self.stale or self.data is None or self.data.get("address") != self.address:
            self._load_survey()
        elif preferred_body:
            self._resolve_navigation_body()
            self._show_bodies()
        else:
            self._render()

    def _resolve_navigation_body(self) -> None:
        """Only a successful read of the requested system can establish that its body is absent."""
        request = self._navigation_body
        if request is None or self.data is None or self.data.get("address") != request[0]:
            return
        self._navigation_body = None
        body = request[1]
        known = {str(item["name"]) for key in ("bodies", "others") for item in self.data.get(key) or []}
        if body in known:
            self._opened.add(body)
            self._wanted_body = body
            self._missing_navigation_body = None
        else:
            self._wanted_body = None
            self._missing_navigation_body = body

    def _load_survey(self, *, force: bool = False) -> None:
        """A unique reply target correlates exceptions too; retry reads locally and never repeats a write."""
        if self.address is None or (self._read_pending and not force):
            return
        self._read_token += 1
        token, address = self._read_token, self.address
        cache_key = self._provided_cache_key(address)
        source_revision = (
            self._sheet_cache.source_revision(address, "ground:survey") if self._sheet_cache is not None else None
        )
        previous_read_status = self._read_status
        self._read_pending = True
        self._read_status = "loading"
        self.stale = False
        awaiting = {key for key in self._awaiting_states if key[0] == address}
        acknowledged = {
            serial
            for key, serials in self._object_writes.items()
            if key[0] == address
            for serial in serials
            if serial in self._acknowledged_writes
        }
        self._show_read_state()

        def apply(data: Any) -> None:
            if token != self._read_token or address != self.address:
                return
            self._read_pending = False
            if self._sheet_cache is not None and (
                source_revision != self._sheet_cache.source_revision(address, "ground:survey")
                or cache_key != self._provided_cache_key(address)
            ):
                self.stale = True
                self._cache_commands_current = False
                self._read_status = "error" if previous_read_status == "error" else "stale"
                self._show_read_state()
                return
            if not isinstance(data, dict) or data.get("address") != address:
                self._read_status = "error"
                self._retain_survey(failed=True, source_revision=source_revision)
                self._show_read_state()
                return
            self._read_status = "ready"
            self._awaiting_states.difference_update(awaiting)
            self._pending_states.difference_update(awaiting)
            self._acknowledged_writes.difference_update(acknowledged)
            for key, serials in list(self._object_writes.items()):
                serials.difference_update(acknowledged)
                if not serials:
                    self._object_writes.pop(key)
            for result in self._feedback.results.values():
                if result.intent.serial in acknowledged:
                    result.display_pending = False
            self._apply(data, source_revision=source_revision)
            self._show_feedback()

        def compute() -> Any:
            try:
                return self.engine.ground_view(address)
            except Exception as exc:  # noqa: BLE001 - correlate failures exactly like successful local reads
                log.exception("Unable to read the local ground survey")
                return exc

        request = getattr(self.main, "_request_ground_once", None)
        if request is None:
            request = getattr(self.main, "_request_once", self.main._request_view)
        request(f"{self._view_name('ground')}:read:{token}", compute, apply)

    def _show_read_state(self) -> None:
        """Persistent local read state lives above the table, separately from the game position and write results."""
        if self._read_status == "loading":
            words = tr(READ_LOADING_WORDS).format(self.system_name or self.address)
        elif self._read_status == "error":
            words = tr(READ_ERROR_WORDS).format(self.system_name or self.address)
            if self.data is not None and self.data.get("address") == self.address:
                words += "\n" + tr(READ_OLD_WORDS).format(self.system_name or self.address)
        elif self._read_status == "stale":
            words = (
                tr(READ_OLD_WORDS).format(self.system_name or self.address)
                if self.data is not None
                else tr(RETRY_READ_WORDS)
            )
        elif self._read_status == "context":
            words = tr(READ_CONTEXT_WORDS)
        else:
            words = ""
        self.read_message.setText(words)
        self.read_message.setStyleSheet(f"color: {theme.color('danger' if self._read_status == 'error' else 'muted')};")
        self.read_message.setVisible(bool(words))
        missing = self._missing_navigation_body
        self.navigation_message.setText(
            tr("Le corps {0} n'est pas disponible dans les relevés locaux.").format(missing) if missing else ""
        )
        self.navigation_message.setVisible(bool(missing))
        self.retry_read.setVisible(self._read_status in ("error", "stale"))
        self.retry_read.setEnabled(not self._read_pending)
        results = self._feedback.for_context(self._form_key(), "line")
        self.line_results.setText("\n\n".join(result.text() for result in results))
        self.line_results.setStyleSheet(
            f"color: {theme.color('danger' if any(r.outcome == 'error' for r in results) else 'muted')};"
        )
        self.line_results.setVisible(bool(results))
        self.results_button.setText(tr(LINE_RESULTS_WORDS).format(i18n.interface().num(len(results))))
        self.results_button.setVisible(bool(results))
        self.result_buttons.setVisible(bool(results) or self._read_status in ("error", "stale"))
        shown = bool(words or missing or results or self.body)
        self.summary_scroll.setVisible(shown)
        self.summary_area.setVisible(shown)
        self.empty.setVisible(self._read_status == "ready" and self.data is not None and not self.tab_bodies())
        self._fit_summary_space()
        QTimer.singleShot(0, self, self._fit_summary_space)

    def _apply(self, data: Any, *, source_revision: tuple[int, int, int, int, int, int] | None = None) -> None:
        if isinstance(data, Exception):
            self._read_status = "error"
            self._read_pending = False
            self._retain_survey(failed=True, source_revision=source_revision)
            self._show_read_state()
            return
        if not isinstance(data, dict) or data.get("address") != self.address:
            return  # demandés pour un autre système : les bons sont en route
        self.data = data
        if source_revision is not None:
            self._survey_source_revision = source_revision
        self._read_status = "ready"
        self._cache_commands_current = True
        self._read_pending = False
        self._commodities_body = None  # des minerais vus de plus : la liste de la saisie se range de nouveau
        self._data_version += 1
        self._resolve_navigation_body()
        self._show_bodies()
        self._refresh_spot_intent()
        self._show_read_state()
        self._retain_survey()

    def tab_bodies(self, status: SurfaceStatus | None = None) -> list[dict[str, Any]]:
        """Les corps en onglets : ceux qui ont des emplacements ou tes relevés, puis (D236) celui où tu es, celui d'une
        étape de la barre de guidage et ceux que tu as ouverts par « Autres corps ▾ », même sans emplacement connu."""
        data = self.data or {}
        status = status if status is not None else self._surface_status()
        here = status.body if status is not None else None
        wanted = {here, self._wanted_body, *self._opened}
        return [*(data.get("bodies") or []), *(b for b in data.get("others") or [] if b["name"] in wanted)]

    def _show_bodies(self) -> None:
        """Les onglets des corps, le corps choisi (une étape de la barre, sinon celui où tu es au premier affichage),
        « Autres corps ▾ » (D236), puis le tableau."""
        data = self.data or {}
        bodies = self.tab_bodies()
        names = [str(body["name"]) for body in bodies]
        status = self._surface_status()
        old_body = self.body
        if self._wanted_body in names:
            self.body, self._wanted_body = self._wanted_body, None  # le corps d'une étape de la barre de guidage
        elif self._auto_body and status is not None and status.body in names:
            self.body = status.body
        if self.body not in names:
            self.body = names[0] if names else None
        changed = self.body != old_body
        if changed:
            selected_body = self.body
            self.body = old_body
            self._stash_form()
            self.body = selected_body
            saved = self._drafts.pop(self._form_key(), None)
            self.clear_form()
            if saved is not None:
                self._drafts[self._form_key()] = saved
            self.form_toggle.setChecked(False)
            self._form_override = None
        self._auto_body = False
        tabs: list[tuple[str, str]] = []
        for body in bodies:
            noted = sum(1 for spot in data.get("spots") or [] if spot["body_name"] == body["name"] and spot["number"])
            total = int(body.get("locations") or 0)
            ui = i18n.interface()
            counts = [ui.ntr(*SUMMARY_NOTED_WORDS, noted).format(ui.num(noted))]
            known = bool(total or body.get("signals"))
            if known:
                counts.append(ui.ntr(*BODY_ANNOUNCED_WORDS, total).format(ui.num(total)))
            label = " · ".join([str(body["name"]), *counts]) if noted or known else str(body["name"])
            tip = tr(BODY_TAB_TIP if known else BODY_TAB_UNKNOWN_TIP).format(body["name"], ui.num(noted), ui.num(total))
            if body.get("signals"):
                tip += "\n" + tr("Signaux relevés · {0}").format(_reading_origin(body["signals"]))
            survey = body.get("survey")
            if survey and survey["commodity"] not in (body.get("seen") or ()):
                label += " · " + tr("Piste : {0}").format(deposit_name(survey["commodity"]))
            tabs.append((label, tip))
        same_tabs = self.bodies.count() == len(tabs) and all(
            (self.bodies.tabText(index), self.bodies.tabToolTip(index)) == tab for index, tab in enumerate(tabs)
        )
        self.bodies.blockSignals(True)
        if not same_tabs:
            while self.bodies.count():
                self.bodies.removeTab(0)
            for label, tip in tabs:
                index = self.bodies.addTab(label)
                self.bodies.setTabToolTip(index, tip)
        if self.body in names:
            self.bodies.setCurrentIndex(names.index(self.body))
        self.bodies.blockSignals(False)
        self.bodies.setVisible(bool(names))
        self._fill_other_bodies(names)
        self._show_location_terms()
        self.empty.setVisible(not names)
        self._render()
        if changed:
            self._restore_form()
        self._auto_open_form(status)
        if self.route_editor is not None and self.guide is not None:
            self.route_editor.show_route(self.guide.route)  # ses étapes sur le corps de l'onglet ne le redisent pas

    def _show_location_terms(self) -> None:
        """Use the current game-term language even when the survey data is reused."""
        location = terms.term("site", "PlanetaryMiningLocation")
        tip = terms.tip("site", "PlanetaryMiningLocation")
        self.empty.setText(tr(EMPTY_CHOOSE_WORDS if self.other_bodies.isVisible() else EMPTY_WORDS).format(location))
        self.empty.setToolTip(tip)
        self.here.setToolTip(tr(HERE_TIP).format(location) + "\n" + tip)

    def _fill_other_bodies(self, shown: list[str]) -> None:
        """« Autres corps ▾ » : les corps posables du système qui n'ont pas d'onglet, avec leur type et leur distance à
        l'arrivée ; en choisir un l'ouvre ici (D236)."""
        menu = self.other_bodies.menu()
        menu.clear()
        ui = i18n.interface()
        for body in (self.data or {}).get("others") or []:
            if body["name"] in shown:
                continue
            kind = terms.term("body_class", body["class"]) if body.get("class") else "?"
            distance = ui.num(round(float(body["distance_ls"]))) if body.get("distance_ls") is not None else "?"
            name = str(body["name"])
            menu.addAction(
                tr(OTHER_BODY_ITEM_WORDS).format(name, kind, distance), lambda name=name: self.open_body(name)
            )
        self.other_bodies.setVisible(not menu.isEmpty())
        self.other_bodies.setText(tr(OTHER_BODIES_WORDS).format(i18n.interface().num(len(menu.actions()))))

    def open_body(self, name: str) -> None:
        """Un corps de « Autres corps ▾ » en onglet, choisi (D236)."""
        self._opened.add(name)
        self._missing_navigation_body = None
        self._navigation_body = None
        self._wanted_body = name
        self._show_bodies()

    def _on_body_changed(self, index: int) -> None:
        names = [str(body["name"]) for body in self.tab_bodies()]
        if 0 <= index < len(names):
            self._missing_navigation_body = None
            self._navigation_body = None
            if self.body == names[index]:
                return
            self._stash_form()
            self.body = names[index]
            saved = self._drafts.pop(self._form_key(), None)
            self.clear_form()
            if saved is not None:
                self._drafts[self._form_key()] = saved
            self.form_toggle.setChecked(False)
            self._form_override = None
            self.coordinates_field.sync_place()  # ➤ et + du champ disent ce corps-ci
            self._render()
            self._restore_form()
            self._auto_open_form(self._surface_status())
            if self.route_editor is not None and self.guide is not None:
                self.route_editor.show_route(self.guide.route)  # ses étapes sur ce corps ne le redisent pas

    def _spots(self, body: str) -> list[ground.Spot]:
        return [ground.spot_from_row(row) for row in (self.data or {}).get("spots") or [] if row["body_name"] == body]

    def _samples(self, body: str) -> list[ground.Sample]:
        return [
            ground.sample_from_row(row) for row in (self.data or {}).get("samples") or [] if row["body_name"] == body
        ]

    def _noted(self, body: str) -> list[ground.GroundDeposit]:
        return [
            ground.ground_deposit_from_row(row)
            for row in (self.data or {}).get("deposits") or []
            if row["body_name"] == body
        ]

    def _sorties(self) -> list[ground.Sortie]:
        return [ground.sortie_from_row(row) for row in (self.data or {}).get("sorties") or []]

    def _letters(self, body: str) -> list[ground.Letter]:
        """Les lettres que la base garde pour les gisements de ce corps (D232)."""
        return [
            ground.letter_from_row(row) for row in (self.data or {}).get("letters") or [] if row["body_name"] == body
        ]

    def _body_info(self) -> dict[str, Any]:
        return next((b for b in self.tab_bodies() if b.get("name") == self.body), {})

    # --- l'affichage ------------------------------------------------------------------------------------------------

    def _render(self) -> None:
        """Le tableau du corps de l'onglet, son en-tête et la ligne en direct ; ta ligne choisie et ton tri restent.
        Chaque ligne porte les deux actions du guidage (➤, + ou « ✓ 3 ») et la direction depuis ton cap (« ↗ 237° »)."""
        self._rendering = True
        try:
            self._render_table()
        finally:
            self._rendering = False
        self._sync_proposal()

    def _cells(
        self,
        entry: dict[str, Any],
        child: dict[str, Any] | None,
        index: int,
        status: SurfaceStatus | None,
        here: bool,
        route: guide.Route,
    ) -> dict[str, Any]:
        """Ce que dit une ligne du tableau : ses cellules (texte et clé de tri), son but, son étape, ses couleurs."""
        item = child if child is not None else entry
        latitude, longitude = item.get("latitude"), item.get("longitude")
        body_radius = self._radius
        distance = None
        if here and status is not None and latitude is not None and body_radius:
            distance = ground.distance_m(status.latitude, status.longitude, latitude, longitude, body_radius)  # type: ignore[arg-type]
        direction, bearing = guide_qt.direction_cell(status, latitude, longitude) if here else ("-", None)
        hours = _hours_since(item.get("updated_at"))
        found = self.line_target((entry, child))
        step = route.find(found) if found is not None else None
        position = route.position(step.key) if step is not None else 0
        current = step is not None and step.key == route.current and not step.reached
        number = entry.get("number")
        if child is None:
            label = str(number) if number else tr(LOOSE_WORDS) if entry.get("spot") is None else "–"
            if foldable(entry):
                label = f"{FOLD_OPEN if entry['key'] in self.unfolded else FOLD_CLOSED} {label}"
            first = (label, number if number else 10_000 + index)
            ores = ores_sort = deposits_text(entry.get("deposits") or [])
            gathered, many = children_deposits(entry)
            if gathered:
                ores = ores_sort = deposits_text(merged_deposits(entry.get("deposits") or [], gathered))
                if many > 1:
                    ui = i18n.interface()
                    words = ui.ntr(*DEPOSITS_COUNT_WORDS, many)
                    ores_sort += " · " + words.format(many)
                    ores += " · " + words.format(f"{many:,}".replace(",", i18n.THIN_SPACE if ui.source else ","))
        else:
            first = ("", None)
            ores = ores_sort = deposit_text(child)
        cells = [
            first,
            (GO_GLYPH if found is not None else "", 0 if current else 1),
            ((f"✓ {position}" if step is not None else ADD_GLYPH) if found is not None else "", position or 10_000),
            (ores, ores_sort.casefold()),
            (coordinates_text(latitude, longitude), None),
            (distance_text(distance) if distance is not None else "-", distance),
            (direction, bearing),
            # la ligne d'un gisement dit ses foreuses actives dans son nom (D242) : ses récoltes et ses tonnes seules
            (
                harvest_text(item.get("harvest"), drills=child is None),
                int((item.get("harvest") or {}).get("tonnes") or 0),
            ),
            (track_view.age(hours) if hours is not None else "-", hours),
            (tr(STATE_LABELS[item["state"]]) if item.get("state") in STATE_LABELS else "", None),
            (str(item.get("note") or ""), None),
        ]
        if entry.get("proposed"):
            cells = [first, *[("", None) for _ in range(len(COLUMNS) - 1)]]
            cells[STATE_COLUMN] = (tr(PROPOSED_WORDS), None)
        beyond = None
        if here and status is not None and status.vehicle == "srv" and latitude is not None:
            rigs = self._rigs
            references = list(rigs.positions) if rigs is not None and rigs.positions else []
            if not references and status.latitude is not None and status.longitude is not None:
                references = [(float(status.latitude), float(status.longitude))]
            beyond = ground.beyond_rigs(
                latitude, longitude, references, body_radius, self.engine.rules.rhino.rig_range_m
            )
        inferred = bool(self._rigs is not None and self._rigs.positions)
        if beyond is not None:
            detail = tr(BEYOND_RIGS_WORDS).format(distance_text(beyond)) if inferred else tr(BEYOND_HERE_WORDS)
            cells[DISTANCE_COLUMN] = (f"⚠ {cells[DISTANCE_COLUMN][0]}\n{detail}", distance)
        return {
            "cells": cells,
            "found": found,
            "step": step,
            "current": current,
            "beyond": beyond,
            "rigs": inferred,
            "stale": guide.position_stale(guide.position_age(status, self.engine.clock())),
        }

    def _group_key(self, shown: dict[str, Any], column: int) -> Any:
        """La clé de tri d'une ligne d'emplacement : celle de sa cellule (son texte plié faute de mieux)."""
        text, key = shown["cells"][column]
        return key if key is not None else (text.casefold() if text else None)

    def sort_by(self, column: int) -> None:
        """Un clic sur un en-tête : les emplacements triés sur cette colonne, chacun suivi de ses gisements ; un second
        clic, dans l'autre sens."""
        if not 0 <= column < len(COLUMNS):
            return
        current, order = self._sort
        if column == current:
            order = (
                Qt.SortOrder.DescendingOrder if order == Qt.SortOrder.AscendingOrder else Qt.SortOrder.AscendingOrder
            )
        else:
            order = Qt.SortOrder.AscendingOrder
        self._sort = (column, order)
        self.table.horizontalHeader().setSortIndicator(column, order)
        self._render()

    def _sorted(self, groups: list[list[dict[str, Any]]]) -> list[list[dict[str, Any]]]:
        """Les groupes (un emplacement et ses gisements) dans l'ordre du tri ; les clés vides en dernier."""
        column, order = self._sort
        keyed = [(self._group_key(group[0], column), group) for group in groups]
        present_ = [pair_ for pair_ in keyed if pair_[0] is not None]
        missing = [group for key, group in keyed if key is None]

        def order_key(pair_: tuple[Any, list[dict[str, Any]]]) -> Any:
            key = pair_[0]
            return (0, key) if isinstance(key, int | float) else (1, str(key))

        present_.sort(key=order_key, reverse=order == Qt.SortOrder.DescendingOrder)
        return [group for _key, group in present_] + missing

    def _render_table(self) -> None:
        status = self._surface_status()
        self._status = status
        route = self.guide.route if self.guide is not None else guide.Route()
        signature = (
            self._data_version,
            self.address,
            self.body,
            status,
            present.position_age_text(guide.position_age(status, self.engine.clock())),
            self._sort,
            tuple(sorted(self.unfolded)),
            route,
            tuple(sorted(self._pending_states)),
            tuple(sorted(self._awaiting_states)),
            tuple(sorted((key, tuple(sorted(value))) for key, value in self._object_writes.items())),
            tuple(sorted(self._acknowledged_writes)),
            self._focus,
            self._cache_commands_current,
            i18n.current(),
            terms.current(),
            tuple(theme.color(role) for role in ("text", "accent", "ok", "warn", "muted")),
        )
        if self._sheet_cache is not None and signature == self._render_signature:
            self._fit_columns()
            self._show_read_state()
            return
        self._render_signature = signature
        if not self.body:
            self.rows = []
            self.lines = []
            self._column_texts = []
            self.table.setRowCount(0)
            self._fit_columns()
            self.summary.setVisible(False)
            self.summary_scroll.setVisible(False)
            self._show_live(status)
            self._show_read_state()
            return
        samples = self._samples(self.body)
        spots = self._spots(self.body)
        noted = self._noted(self.body)
        here = status is not None and status.on_surface and status.body == self.body
        radius = status.radius if here and status is not None else None
        key = (self._data_version, self.body, radius)
        if key != self._rows_key:
            self.rows = ground.body_rows(
                spots,
                samples,
                radius=radius,
                deposits=noted,
                sorties=self._sorties(),
                deposit_reach=self.engine.rules.rhino.deposit_radius_m,
                carried=self.engine.rules.rhino.max_rigs,
                sortie_reach=self.engine.rules.rhino.rig_range_m,  # la portée des foreuses borne une sortie (D232)
                letters=self._letters(self.body),  # les lettres gardées en base ne changent plus (D232)
            )
            numbered = {spot.number for spot in spots}
            self.rows.extend(
                {"key": f"proposed:{number}", "proposed": True, "spot": None, "number": number, "children": []}
                for number in range(1, min(self.number.maximum(), int(self._body_info().get("locations") or 0)) + 1)
                if number not in numbered
            )
            self._rows_key = key
        info = self._body_info()
        unknown = not info.get("locations") and not info.get("signals")
        self.number_hint.setText(tr(UNKNOWN_NUMBERS_WORDS) if unknown else "")
        self.number_hint.setVisible(unknown)
        body_radius = radius or next((s.radius for s in reversed(samples) if s.radius), None)
        body_radius = body_radius or next((d.radius for d in noted if d.radius), None)
        self._radius = body_radius
        self._fill_commodities()
        if not self._cache_painting:
            try:
                self._rigs = self.engine.rig_range(status) if here else None
            except Exception:  # noqa: BLE001 - la portée n'est qu'une aide : le tableau reste
                self._rigs = None
        if self.guide is not None and not self._cache_painting:
            # les étapes de ce corps prennent le numéro, les minerais et la position notés aujourd'hui
            self.engine.refresh_route_spots(self.body, spots)
        route = self.guide.route if self.guide is not None else guide.Route()
        chosen = self._line(self.table.currentRow()) if self.table.currentRow() >= 0 else None
        chosen_key = (chosen[0].get("key"), (chosen[1] or {}).get("key")) if chosen is not None else None
        groups: list[list[dict[str, Any]]] = []
        self._column_texts = []
        for index, entry in enumerate(self.rows):
            group = [{"entry": entry, "child": None, **self._cells(entry, None, index, status, here, route)}]
            self._column_texts.append([text for text, _key in group[0]["cells"]])
            unfolded = entry["key"] in self.unfolded
            for child in entry.get("children") or []:
                child_line = {"entry": entry, "child": child, **self._cells(entry, child, index, status, here, route)}
                texts = [text for text, _key in child_line["cells"]]
                if not ground.is_capture(child):
                    texts[STATE_COLUMN] = tr(DEPLETED_WORDS)
                self._column_texts.append(texts)
                # les captures à qualifier restent en vue, repliée ou non, jusqu'à leur qualification
                if (unfolded and foldable(entry)) or ground.is_capture(child):
                    group.append(child_line)
            groups.append(group)
        shown = [line for group in self._sorted(groups) for line in group]
        self.lines = [(line["entry"], line["child"]) for line in shown]
        self._headers()  # la langue de la fenêtre
        self.table.setRowCount(len(shown))
        accent, ok, warn, muted = theme_brush("accent"), theme_brush("ok"), theme_brush("warn"), theme_brush("muted")
        rhino = self.engine.rules.rhino
        selected = -1
        for r, line in enumerate(shown):
            child = line["child"]
            capture = child is not None and ground.is_capture(child)
            state = (child if child is not None else line["entry"]).get("state")
            if chosen_key == (line["entry"].get("key"), (child or {}).get("key")):
                selected = r
            if self._focus is not None and child is not None and line["entry"].get("key") == self._focus[0]:
                # le gisement que la saisie vient d'ajouter (D237) : à sa position, choisi
                lat, lon = child.get("latitude"), child.get("longitude")
                if lat is not None and lon is not None and abs(lat - self._focus[1]) + abs(lon - self._focus[2]) < 1e-6:
                    selected, self._focus = r, None
            for c, (text, _key) in enumerate(line["cells"]):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                if line["entry"].get("proposed"):
                    item.setToolTip(tr(PROPOSED_TIP))
                    item.setForeground(muted)
                if c == STATE_COLUMN and child is not None and not capture:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if state == "exhausted" else Qt.CheckState.Unchecked)
                    item.setText(tr(DEPLETED_WORDS) + (f" · {text}" if state == "skip" else ""))
                    item.setToolTip(tr(DEPLETED_TIP))
                    if not self._cache_commands_current or self._object_pending(str(child["key"])):
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                        item.setToolTip(
                            tr(
                                ground_feedback.DISPLAY_PENDING
                                if self._object_writes.get((self.address, self.body, str(child["key"])), set())
                                & self._acknowledged_writes
                                else ground_feedback.PENDING
                            )
                        )
                if c == NUMBER_COLUMN:
                    item.setData(Qt.ItemDataRole.UserRole, r)
                    if child is None and foldable(line["entry"]):
                        item.setToolTip(tr(COLUMN_TIPS[NUMBER_COLUMN]))
                if c in (DISTANCE_COLUMN, DIRECTION_COLUMN, HARVESTS_COLUMN):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if state in STATE_LABELS:
                    item.setForeground(muted)
                if capture and child.get("kind") == ground.CAPTURE:
                    item.setForeground(warn)  # à qualifier : en couleur d'avertissement, jusqu'à sa qualification
                    if c == DEPOSITS_COLUMN:
                        item.setToolTip(tr(CAPTURE_TIP))
                elif capture and c == DEPOSITS_COLUMN:
                    association = child["association"]
                    item.setToolTip(
                        tr(MATCHED_CAPTURE_SUMMARY).format(
                            association["letter"], deposit_name(association["commodity"])
                        )
                        + "\n"
                        + tr(MATCHED_CAPTURE_TIP)
                    )
                elif child is not None and c == DEPOSITS_COLUMN:
                    # un gisement de tes récoltes, ce qu'il est ; et ses foreuses actives, ce qu'elles disent (D242)
                    tips = [deposit_drills_tip(child, rhino.max_rigs)]
                    if child.get("kind") == ground.HARVEST:
                        tips.insert(0, tr(HARVEST_DEPOSIT_TIP).format(distance_text(rhino.deposit_radius_m)))
                    item.setToolTip("\n".join(tip for tip in tips if tip))
                elif child is None and c == HARVESTS_COLUMN and line["entry"]["key"] not in self.unfolded:
                    # repliée, ses gisements chacun ses foreuses actives ; dépliée, leurs lignes le disent (D242)
                    item.setToolTip(spot_drills_tip(line["entry"]))
                if c == DISTANCE_COLUMN and line["beyond"] is not None:
                    item.setForeground(warn)
                    limit = distance_text(self.engine.rules.rhino.rig_range_m)
                    item.setToolTip(
                        tr(BEYOND_RIGS_TIP).format(distance_text(line["beyond"]), limit)
                        if line["rigs"]
                        else tr(BEYOND_HERE_TIP).format(limit)
                    )
                if c in (DISTANCE_COLUMN, DIRECTION_COLUMN) and line["stale"]:
                    item.setForeground(muted)
                    age = present.position_age_text(guide.position_age(status, self.engine.clock()))
                    item.setToolTip("\n".join(part for part in (age, item.toolTip()) if part))
                if c == GO_COLUMN and self.guide is not None:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(self.guide.go_tip(line["found"]))
                    item.setForeground(ok if line["current"] else accent)
                elif c == ADD_COLUMN and self.guide is not None:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(self.guide.add_tip(line["found"]))
                    item.setForeground(ok if line["step"] is not None else accent)
                self.table.setItem(r, c, item)
        self._fit_columns()
        self.table.resizeRowsToContents()
        if selected >= 0:
            self.table.selectRow(selected)
        self._show_summary()
        self._show_live(status)

    def _show_summary(self) -> None:
        """Show the body's recorded, visited and noted sites, the minerals already observed and the ones allowed by
        its class. Order minerals by galactic mean price and show the prices in the tooltip.
        """
        info = self._body_info()
        ui = i18n.interface()
        parts = [html.escape(str(self.body))]
        total = int(info.get("locations") or 0)
        if total or info.get("signals"):
            parts.append(
                ui.ntr(*SUMMARY_LOCATIONS_WORDS, total).format(
                    f"{total:,}".replace(",", i18n.THIN_SPACE if ui.source else ",")
                )
            )
        noted = sum(1 for entry in self.rows if entry.get("spot") is not None and entry.get("number"))
        visited = sum(1 for entry in self.rows if (entry.get("harvest") or {}).get("harvests"))
        parts.append(
            ui.ntr(*SUMMARY_NOTED_WORDS, noted).format(f"{noted:,}".replace(",", i18n.THIN_SPACE if ui.source else ","))
        )
        if visited:
            parts.append(
                ui.ntr(*SUMMARY_VISITED_WORDS, visited).format(
                    f"{visited:,}".replace(",", i18n.THIN_SPACE if ui.source else ",")
                )
            )
        seen = set(info.get("seen") or ()) | ground.seen_commodities(self.rows)
        geology, evidence = _geology_words(info, seen)
        prices = (self.data or {}).get("prices") or {}
        system = (self.data or {}).get("system_prices") or {}
        seen_names = [deposit_name(c) for c in by_value(seen, prices, system)]
        if seen_names:
            parts.append(f"<b>{html.escape(tr(SEEN_WORDS).format(', '.join(seen_names)))}</b>")
        else:
            parts.append(html.escape(tr(NONE_SEEN_WORDS)))
        parts.append(html.escape(geology))
        klass = info.get("class")
        possible = [c for c in by_value(info.get("possible") or (), prices, system) if c not in seen]
        key = self.address, str(self.body)
        expanded = key in self._expanded_possible
        extra = max(0, len(possible) - POSSIBLE_COUNT) if klass else 0
        self.summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction if extra else Qt.TextInteractionFlag.NoTextInteraction
        )
        self.summary.setFocusPolicy(Qt.FocusPolicy.TabFocus if extra else Qt.FocusPolicy.NoFocus)
        self.summary.setAccessibleDescription("")
        tip = tr(SUMMARY_TIP)
        if evidence:
            tip = evidence + "\n" + tip
        if klass and possible:
            kind = terms.term("body_class", klass)
            names = [priced_name(c, prices, system) for c in possible]
            named = ", ".join(names if expanded else names[:POSSIBLE_COUNT])
            words = html.escape(tr(POSSIBLE_WORDS).format(kind, named))
            if extra:
                label = (
                    tr(LESS_POSSIBLE_WORDS) if expanded else ui.ntr(*MORE_POSSIBLE_WORDS, extra).format(ui.num(extra))
                )
                action_tip = (
                    tr(LESS_POSSIBLE_TIP) if expanded else ui.ntr(*MORE_POSSIBLE_TIP, extra).format(ui.num(extra))
                )
                words += (
                    f', <a href="possible" style="color:{theme.color("accent")}">'
                    f"{html.escape(label).replace(' ', '&nbsp;')}</a>"
                )
                self.summary.setAccessibleDescription(action_tip)
            parts.append(f"<span style='color:{theme.color('muted')}'>{words}</span>")
            priced = [priced_name(c, prices, system, station=True) for c in possible]
            tip += "\n" + tr(POSSIBLE_TIP).format(kind, ", ".join(priced))
        excluded = (self.data or {}).get("excluded_markets") or []
        if excluded:
            tip += "\n" + tr(EXCLUDED_PRICES_TIP).format(ui.names(list(excluded)))
            words = ui.ntr(*EXCLUDED_PRICES_WORDS, len(excluded)).format(len(excluded), ui.names(list(excluded)))
            parts.append(f"<span style='color:{theme.color('muted')}'>{html.escape(words)}</span>")
        self.summary.setText(rich(" · ".join(parts)))
        self.summary.setToolTip(tip)
        self.summary.setVisible(True)
        self._show_read_state()
        self._fit_summary_space()
        QTimer.singleShot(0, self, self._fit_summary_space)
        if self.summary.hasFocus():
            QTimer.singleShot(0, self, self._reveal_possible_link)

    def _fit_summary_space(self) -> None:
        """Bound the requested detail while preserving the complete wrapped content and fixed entry footer."""
        if not self.summary_scroll.isVisible():
            return
        height = max(
            16, self.summary_contents.layout().totalHeightForWidth(max(1, self.summary_scroll.viewport().width()))
        )
        self.summary_scroll.setMinimumHeight(min(32, height))
        self.summary_scroll.setMaximumHeight(min(80, height))

    def _reveal_possible_link(self) -> None:
        """Reveal the anchor's actual line for keyboard focus, even when market exclusions follow it."""
        if not self.summary.hasFocus():
            return
        document = QTextDocument()
        document.setDefaultFont(self.summary.font())
        document.setDocumentMargin(0)
        document.setHtml(self.summary.text())
        document.setTextWidth(self.summary.contentsRect().width())
        offset = max(0.0, (self.summary.height() - document.size().height()) / 2)
        block = document.begin()
        while block.isValid():
            fragments = block.begin()
            while not fragments.atEnd():
                fragment = fragments.fragment()
                if fragment.isValid() and fragment.charFormat().anchorHref() == "possible":
                    line = block.layout().lineForTextPosition(fragment.position() - block.position())
                    if line.isValid():
                        top = offset + document.documentLayout().blockBoundingRect(block).top() + line.y()
                        top += self.summary.mapTo(self.summary_contents, QPoint(0, 0)).y()
                        self.summary_scroll.ensureVisible(
                            0, int(top + line.height() / 2), 0, int(line.height() / 2) + 1
                        )
                    return
                fragments += 1
            block = block.next()

    def _toggle_possible(self, link: str) -> None:
        """Expand only this body's local summary; no observation, draft, preference or network job changes."""
        if link != "possible":
            return
        key = self.address, str(self.body)
        if key in self._expanded_possible:
            self._expanded_possible.remove(key)
        else:
            self._expanded_possible.add(key)
        self._show_summary()

    def _fill_commodities(self) -> None:
        """Order displayed ore names alphabetically within the native seen/possible/other groups."""
        choices_key = (self.body, i18n.current(), terms.current())
        if self._commodities_body == choices_key and self.commodity.count():
            return
        self._commodities_body = choices_key
        text = self.commodity.currentText()
        chosen = self._commodity_texts.get(text)
        edit = self.commodity.lineEdit()
        cursor, selection = edit.cursorPosition(), (edit.selectionStart(), len(edit.selectedText()))
        focus_symbol = next((symbol for symbol, widget in self.ore_checks.items() if widget.hasFocus()), None)
        scroll = self.form_scroll.verticalScrollBar().value()
        form_key, generation = self._form_key(), self._form_generation
        info = self._body_info()
        seen = set(info.get("seen") or ()) | ground.seen_commodities(self.rows)
        possible = set(info.get("possible") or ())
        prices = (self.data or {}).get("prices") or {}
        system = (self.data or {}).get("system_prices") or {}
        groups: list[list[str]] = [[], [], []]
        for symbol in catalog.MINEABLE_COMMODITIES:
            groups[0 if symbol in seen else 1 if symbol in possible else 2].append(symbol)
        groups[0].extend(seen - set(catalog.MINEABLE_COMMODITIES))
        ui = i18n.interface()
        names: list[str] = []
        items: list[list[str]] = []
        self._commodity_texts = {}
        self.ore_checks.clear()
        for flow in (self.ore_flow, self.other_ore_flow):
            while item := flow.takeAt(0):
                if widget := item.widget():
                    widget.deleteLater()
        for index, group in enumerate(groups):
            texts: list[str] = []
            flow = self.other_ore_flow if index == 2 else self.ore_flow
            if group and index < 2:
                label = QLabel(tr(SEEN_ORES_WORDS if index == 0 else POSSIBLE_ORES_WORDS))
                label.setStyleSheet("font-weight: 600;")
                flow.addWidget(label)
            ordered = sorted(
                group,
                key=lambda symbol: (
                    terms.fold(deposit_name(symbol)),
                    deposit_name(symbol).casefold(),
                    symbol,
                ),
            )
            for symbol in ordered:
                name = deposit_name(symbol)
                held = system.get(symbol)
                if held:
                    label = tr(SYSTEM_ITEM_WORDS).format(name, ui.credits(held["price"]), held["station"])
                elif symbol in prices:
                    label = tr(MEAN_ITEM_WORDS).format(name, ui.credits(prices[symbol]))
                else:
                    label = name
                self._commodity_texts[label] = symbol
                texts.append(label)
                names.append(name)
                self._add_ore_check(symbol, flow, label)
            items.append(texts)
        self.other_ores.setText(tr(OTHER_ORES_WORDS).format(len(groups[2])))
        if chosen is not None:
            # Keep the existing entry and draft identity even when its displayed decoration changes.
            self._commodity_texts[text] = chosen
        self.commodity.blockSignals(True)
        self.commodity.clear()
        for texts in items:
            if not texts:
                continue
            if self.commodity.count():
                self.commodity.insertSeparator(self.commodity.count())
            self.commodity.addItems(texts)
        self.commodity.setCurrentIndex(-1)
        self.commodity.setEditText(text)
        self.commodity.blockSignals(False)
        edit.setCursorPosition(min(cursor, len(text)))
        if selection[0] >= 0:
            edit.setSelection(*selection)
        self.commodity_model.setStringList(names)
        self._show_deposits()
        self._order_entry_fields()
        if focus_symbol in self.ore_checks:
            self.ore_checks[focus_symbol].setFocus(Qt.FocusReason.OtherFocusReason)
        else:

            def restore_scroll() -> None:
                if (
                    self._commodities_body == choices_key
                    and self._form_key() == form_key
                    and (self._form_generation == generation)
                ):
                    bar = self.form_scroll.verticalScrollBar()
                    bar.setValue(min(scroll, bar.maximum()))

            restore_scroll()
            QTimer.singleShot(0, self.form_scroll, restore_scroll)

    def _auto_open_form(self, status: SurfaceStatus | None) -> None:
        if (
            self._form_override is None
            and status is not None
            and status.vehicle == "srv"
            and status.on_surface
            and status.body == self.body
        ):
            self._open_form()

    def _show_live(self, status: SurfaceStatus | None) -> None:
        """Show proximity first, then the dated position, vehicle and player's heading."""
        age = guide.position_age(status, self.engine.clock())
        stale = guide.position_stale(age)
        self._position_display = present.position_age_text(age) if stale else ""
        self.rigs_recovered.setVisible(False)
        self._auto_open_form(status)
        self._refresh_entry_actions()
        if status is None:
            self.live.setText(html.escape(tr(NO_STATUS_WORDS)))
            return
        names = [str(body["name"]) for body in self.tab_bodies(status)]
        if not status.on_surface or status.body not in names:
            self.live.setText(f"<span style='color:{theme.color('muted')}'>{html.escape(tr(AWAY_WORDS))}</span>")
            return
        vehicle = tr(VEHICLE_WORDS[status.vehicle]) if status.vehicle in VEHICLE_WORDS else ""
        heading = round(status.heading) % 360 if status.heading is not None else "?"
        parts = [html.escape(self._position_display)] if stale else []
        if status.body == self.body and status.radius:
            found = ground.nearest(self.rows, status.latitude, status.longitude, status.radius)  # type: ignore[arg-type]
            if found is not None:
                entry, gap = found
                words = (
                    tr(NEAREST_WORDS).format(entry["number"], distance_text(gap))
                    if entry.get("number")
                    else tr(LOOSE_NEAREST_WORDS).format(distance_text(gap))
                )
                ink = (
                    theme.color("muted")
                    if stale
                    else theme.color("ok")
                    if gap <= ground.GROUND_SPOT_RADIUS_M
                    else theme.color("text")
                )
                parts.append(f"<b style='color:{ink}'>{html.escape(words)}</b>")
        number = ground.destination_number(status.destination_raw) or ground.destination_number(status.destination)
        if status.destination and number:
            parts.append(html.escape(tr(TARGET_WORDS).format(status.destination)))
        context = tr(READ_HERE_WORDS if stale else LIVE_HERE_WORDS).format(
            status.body, vehicle, coordinates_text(status.latitude, status.longitude), heading
        )
        parts.append(html.escape(context))
        has_rigs = self._rigs is not None and status.body == self.body
        recovered = (
            not has_rigs
            and status.body == self.body
            and (self._cache_recovered if self._cache_painting else self.engine.rigs_recovered())
        )
        self._cache_recovered = recovered
        self.rigs_recovered.setVisible(has_rigs or recovered)
        guide_qt.show_rigs_recovered_action(self.rigs_recovered, recovered)
        if recovered:
            parts.append(html.escape(tr(guide_qt.RIGS_RECOVERED_STATUS)))
        words = rich(" · ".join(parts))
        self.live.setText(f"<span style='color:{theme.color('muted')}'>{words}</span>" if stale else words)
        self.live.setToolTip(self._position_display)

    def _tick(self) -> None:
        """Refresh on a new reading or a changed age label, even if the file is unchanged."""
        status = self._surface_status()
        if status is None and self._status is None:
            return
        age = guide.position_age(status, self.engine.clock())
        display = present.position_age_text(age) if guide.position_stale(age) else ""
        if (
            status is not None
            and self._status is not None
            and status.at == self._status.at
            and display == self._position_display
        ):
            return
        self._render()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().showEvent(event)
        self.timer.start()
        if self._projection_context_pending:
            self._context_settle.start(0)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        self._remember_reading()
        super().hideEvent(event)
        self.timer.stop()


def theme_brush(name: str) -> QBrush:
    """Une couleur de la palette, pour le texte d'une cellule (un emplacement épuisé ou sans intérêt, en gris)."""
    return QBrush(QColor(theme.color(name)))
