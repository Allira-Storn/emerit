# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ce que la facette « Marchés » de la fiche d'un système dit, sans Qt (D234, décision 24 de la refonte) : les colonnes
de chaque côté (« Vendre », « Acheter », « Tout ») et l'aide de chacune, les cellules de chaque ligne dans le format du
tableau commun (`[texte, clé de tri, infobulle, couleur]`), les marchés du système en tête, la ligne de l'ailleurs.

Le calcul est dans `emerit.markets` (la base, sans Qt) ; `markets_qt` montre. Les textes sont dans la langue de la
fenêtre (`tr`), les nombres à sa façon (`i18n.interface()`), les marchandises dans les termes du client (`terms`)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from emerit import i18n, markets, sheet, terms
from emerit.app import tables_view, track_view
from emerit.candidates import age_hours, expected_price_text, sale_price_adjustment
from emerit.catalog import MINEABLE_COMMODITIES, is_megaship, is_orbital_port
from emerit.i18n import N_, Nn_, ntr, tr
from emerit.markets import UNKNOWN_SHIP_PAD, Around, Line, Market, Offer, Quote, fresh
from emerit.powerplay import parse_timestamp

SIDES: tuple[str, ...] = ("sell", "buy", "all")
DEFAULT_SIDE = "sell"
SIDE_WORDS = {"sell": N_("Vendre"), "buy": N_("Acheter"), "all": N_("Tout")}
SIDE_TIPS = {
    "sell": N_(
        "Ce que les stations d'ici t'achètent, et ta soute : le plus offrant ici, puis le plus offrant autour du"
        " système"
    ),
    "buy": N_("Ce que les stations d'ici vendent : le moins cher ici, puis le moins cher autour du système"),
    "all": N_("Tout ce qui s'achète ou se vend ici, les deux côtés ; l'ailleurs de chacun en infobulle"),
}
# les colonnes, par clé : la clé est celle de la mémoire des colonnes du tableau commun (`ui:table_columns:markets`),
# la même dans les deux langues ; son en-tête et son aide, dans la langue de la fenêtre
KEY = "markets:"
COMMODITY, HOLD = KEY + "commodity", KEY + "hold"
SELL, BUYER, DEMAND = KEY + "sell", KEY + "buyer", KEY + "demand"
SELL_ESTIMATE = KEY + "sell_estimate"
BUY, SELLER, STOCK = KEY + "buy", KEY + "seller", KEY + "stock"
SELL_LOCATION, BUY_LOCATION = KEY + "sell_location", KEY + "buy_location"
MEAN, SELL_MEAN, BUY_MEAN = KEY + "mean", KEY + "sell_mean", KEY + "buy_mean"
SELL_AGE, BUY_AGE, AGE = KEY + "sell_age", KEY + "buy_age", KEY + "age"
SELL_ELSE, SELL_GAP, SELL_WHERE = KEY + "sell_else", KEY + "sell_gap", KEY + "sell_where"
SELL_DISTANCE, SELL_VOLUME, SELL_ELSE_AGE = KEY + "sell_distance", KEY + "sell_volume", KEY + "sell_else_age"
BUY_ELSE, BUY_GAP, BUY_WHERE = KEY + "buy_else", KEY + "buy_gap", KEY + "buy_where"
BUY_DISTANCE, BUY_VOLUME, BUY_ELSE_AGE = KEY + "buy_distance", KEY + "buy_volume", KEY + "buy_else_age"
COLUMN_WORDS: Mapping[str, str] = {
    COMMODITY: N_("Marchandise"),
    HOLD: N_("Soute"),
    SELL: N_("Vente ici (prix relevé)"),
    SELL_ESTIMATE: N_("Vente estimée"),
    BUYER: N_("Acheteur"),
    DEMAND: N_("Demande"),
    BUY: N_("Achat ici"),
    SELLER: N_("Vendeur"),
    SELL_LOCATION: N_("Emplacement"),
    BUY_LOCATION: N_("Emplacement"),
    STOCK: N_("Stock"),
    MEAN: N_("Moy. gal."),
    SELL_MEAN: N_("Écart moy."),
    BUY_MEAN: N_("Écart moy."),
    SELL_AGE: N_("Âge"),
    BUY_AGE: N_("Âge"),
    AGE: N_("Âge"),
    SELL_ELSE: N_("Ailleurs"),
    SELL_GAP: N_("Écart"),
    SELL_WHERE: N_("Où"),
    SELL_DISTANCE: N_("Distance"),
    SELL_VOLUME: N_("Demande ailleurs"),
    SELL_ELSE_AGE: N_("Âge ailleurs"),
    BUY_ELSE: N_("Ailleurs"),
    BUY_GAP: N_("Écart"),
    BUY_WHERE: N_("Où"),
    BUY_DISTANCE: N_("Distance"),
    BUY_VOLUME: N_("Stock ailleurs"),
    BUY_ELSE_AGE: N_("Âge ailleurs"),
}
# en « Tout », l'ailleurs des deux côtés tient en deux colonnes chacun : son prix (le reste en infobulle) et l'écart
ALL_WORDS: Mapping[str, str] = {
    SELL_ELSE: N_("Vente ailleurs"),
    BUY_ELSE: N_("Achat ailleurs"),
    SELL_GAP: N_("Écart vente"),
    BUY_GAP: N_("Écart achat"),
    SELL_LOCATION: N_("Emplacement acheteur"),
    BUY_LOCATION: N_("Emplacement vendeur"),
    SELL_AGE: N_("Âge vente"),
    BUY_AGE: N_("Âge achat"),
    AGE: N_("Âge retenu"),
}
COLUMN_HELP: Mapping[str, str] = {
    COMMODITY: N_("La marchandise, dans les termes de ton client ; celui de l'autre client en infobulle"),
    HOLD: N_("Tes tonnes en soute, telles que le suivi en direct les lit"),
    SELL: N_(
        "Prix d’achat relevé en station, en cr/t. La meilleure offre parmi les relevés frais apparaît ici."
        " Si tous sont anciens, le plus récent apparaît en gris. Survole un prix pour voir les offres de chaque marché."
        " Les cotes des porte-vaisseaux sont consultables à part. Mérites et minage peut estimer le prix d’une vente"
        " à partir du dernier état observé de la faction."
    ),
    SELL_ESTIMATE: N_(
        "Prix de vente estimé pour la station de la colonne Acheteur, en cr/t. Survole le montant pour voir les"
        " relevés et l’hypothèse utilisée. Un tiret indique qu’aucune estimation distincte du prix relevé"
        " n’est disponible pour cet acheteur. Le menu de la ligne donne les offres des autres ports."
    ),
    BUYER: N_("La station qui paie ce prix ; ce qu'elle est, son pad et sa distance à l'étoile en infobulle"),
    DEMAND: N_("Sa demande, en tonnes ; elle ne borne pas ta vente : la station achète toute ta soute au prix affiché"),
    BUY: N_(
        "Ce que tu paies la tonne, au mieux : la moins chère des stations d'ici qui en ont en stock, parmi les relevés"
        " frais ; en gris, le relevé le plus récent quand aucun n'est frais (ancien). Les cotes de chaque station en"
        " infobulle"
    ),
    SELLER: N_("La station qui la vend à ce prix ; ce qu'elle est, son pad et sa distance à l'étoile en infobulle"),
    SELL_LOCATION: N_(
        "Le corps de la station acheteuse : à sa surface ou en orbite autour de lui ; « Non relevé » si les sources"
        " ne le précisent pas"
    ),
    BUY_LOCATION: N_(
        "Le corps de la station vendeuse : à sa surface ou en orbite autour de lui ; « Non relevé » si les sources"
        " ne le précisent pas"
    ),
    STOCK: N_("Son stock, en tonnes"),
    MEAN: N_("Le prix moyen galactique, tel que les marchés l'annoncent"),
    SELL_MEAN: N_("La vente ici comparée au prix moyen galactique"),
    BUY_MEAN: N_("L'achat ici comparé au prix moyen galactique : en dessous, c'est bon marché"),
    SELL_AGE: N_("L'âge du relevé retenu : la dernière fois que ce prix a été vu, inchangé"),
    BUY_AGE: N_("L'âge du relevé retenu : la dernière fois que ce prix a été vu, inchangé"),
    AGE: N_("L'âge du relevé retenu, celui de la vente (de l'achat sans vente) : la dernière fois qu'il a été vu"),
    SELL_ELSE: N_(
        "Le plus offrant autour du système, dans un rayon de {0} AL : stations compatibles avec le pad choisi,"
        " relevés frais,"
        " porte-vaisseaux exclus ; les suivants en infobulle"
    ),
    SELL_GAP: N_("Ce que paie le plus offrant ailleurs, comparé à la vente ici"),
    SELL_WHERE: N_("Le système et la station du plus offrant ailleurs"),
    SELL_DISTANCE: N_("La distance du système de la fiche au sien, en années-lumière"),
    SELL_VOLUME: N_("La demande du plus offrant ailleurs, en tonnes"),
    SELL_ELSE_AGE: N_("L'âge du relevé du plus offrant ailleurs"),
    BUY_ELSE: N_(
        "Le moins cher autour du système, dans un rayon de {0} AL : stations compatibles avec le pad choisi,"
        " relevés frais,"
        " porte-vaisseaux exclus ; les suivants en infobulle"
    ),
    BUY_GAP: N_("Le prix du moins cher ailleurs, comparé à l'achat ici : en dessous, c'est moins cher là-bas"),
    BUY_WHERE: N_("Le système et la station du moins cher ailleurs"),
    BUY_DISTANCE: N_("La distance du système de la fiche au sien, en années-lumière"),
    BUY_VOLUME: N_("Le stock du moins cher ailleurs, en tonnes"),
    BUY_ELSE_AGE: N_("L'âge du relevé du moins cher ailleurs"),
}
ALL_HELP: Mapping[str, str] = {
    SELL_ELSE: N_(
        "Le plus offrant autour du système, dans un rayon de {0} AL (stations compatibles avec le pad choisi,"
        " relevés frais,"
        " porte-vaisseaux exclus) ; où, à quelle distance, sa demande et son âge en infobulle"
    ),
    BUY_ELSE: N_(
        "Le moins cher autour du système, dans un rayon de {0} AL (stations compatibles avec le pad choisi,"
        " relevés frais,"
        " porte-vaisseaux exclus) ; où, à quelle distance, son stock et son âge en infobulle"
    ),
}
SIDE_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "sell": (COMMODITY, HOLD, SELL, SELL_ESTIMATE, SELL_AGE, BUYER, SELL_LOCATION, DEMAND, MEAN, SELL_MEAN),
    "buy": (COMMODITY, HOLD, BUY, BUY_AGE, SELLER, BUY_LOCATION, STOCK, MEAN, BUY_MEAN),
    "all": (
        COMMODITY,
        HOLD,
        SELL,
        SELL_ESTIMATE,
        SELL_AGE,
        BUYER,
        SELL_LOCATION,
        DEMAND,
        BUY,
        BUY_AGE,
        SELLER,
        BUY_LOCATION,
        STOCK,
        MEAN,
        SELL_MEAN,
        AGE,
    ),
}
# l'ailleurs, à la suite, quand il est calculé (« ici d'abord, ailleurs quand il arrive »)
ELSEWHERE_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "sell": (SELL_ELSE, SELL_GAP, SELL_WHERE, SELL_DISTANCE, SELL_VOLUME, SELL_ELSE_AGE),
    "buy": (BUY_ELSE, BUY_GAP, BUY_WHERE, BUY_DISTANCE, BUY_VOLUME, BUY_ELSE_AGE),
    "all": (SELL_ELSE, SELL_GAP, BUY_ELSE, BUY_GAP),
}
TEXT_COLUMNS = frozenset({COMMODITY, BUYER, SELLER, SELL_LOCATION, BUY_LOCATION, SELL_WHERE, BUY_WHERE})
# Sell and All rank commodities by their local bid. Buy opens on the latest purchase quote.
DEFAULT_SORT: Mapping[str, str] = {"sell": SELL, "buy": BUY_AGE, "all": SELL}
SCOPES = ("all", "ores", "local")
SCOPE_WORDS = {
    "all": N_("Toutes les marchandises"),
    "ores": N_("Minerais"),
    "local": N_("Minerais possibles ici"),
}
LOCAL_SCOPE_TIP = N_(
    "Limite les lignes aux minerais observés ou possibles dans le système de cette fiche, d'après les données"
    " connues et les règles de minage. Toutes les méthodes sont prises en compte. La présence et le rendement"
    " restent à vérifier."
)
RECENT_SORT = N_("Tri : vente, sinon achat · récents d'abord")
RECENT_SORT_TIP = N_(
    "Ce tri utilise la date de la vente retenue, ou celle de l'achat si aucune vente n'est retenue."
    " Les relevés sans date viennent en dernier."
)
UNKNOWN_DATE = N_("date inconnue")
UNKNOWN_DATE_TIP = N_("Date du relevé inconnue")
LOCAL_PARTIAL = N_("Liste partielle : certaines données du système manquent.")
LOCAL_INSUFFICIENT = N_(
    "Données du système insuffisantes pour établir cette liste. Choisis Minerais pour voir les minerais sans"
    " ce filtre local."
)
LOCAL_NO_MATCH = N_(
    "Aucun minerai des lignes disponibles n'est identifié comme possible dans ce système. Choisis Minerais"
    " pour retirer le filtre local."
)
LOCAL_UNKNOWN_COUNT = Nn_(
    "{0} minerai non classé masqué par le filtre local", "{0} minerais non classés masqués par le filtre local"
)
LOCAL_UNMATCHED_COUNT = Nn_(
    "{0} minerai sans correspondance parmi les sites connus",
    "{0} minerais sans correspondance parmi les sites connus",
)
LOCAL_SITE = N_("Site : {0}")
LOCAL_RECORDED = N_("Relevé : {0}")

PRICE_WORDS = N_("{0} cr/t")
TONS_WORDS = N_("{0} t")
HOLD_TIP = N_("Tes {0} t en soute : {1} ici, au prix retenu")
LS_WORDS = N_("{0} sl")
LY_WORDS = N_("{0} AL")
ZERO_DEMAND_NOTE = N_(
    "Demande de 0 t : vente possible. Revendre en grande quantité des marchandises achetées peut diminuer"
    " l’influence de la faction propriétaire."
)
DEMAND_UNKNOWN = N_("inconnue")
CARRIER_MARK = N_("{0} (PV)")  # Visible carrier names, including retained purchases.
OLD_AGE_WORDS = N_("ancien · {0}")
NONE_WORDS = "-"
QUOTE_SALE_LINE = N_("{0} ({1}) : {2}, demande {3}, {4}")
QUOTE_PURCHASE_LINE = N_("{0} ({1}) : {2}, stock {3}, {4}")
QUOTE_OLD = N_("{0} (ancien)")
SALES_TITLE = N_("Cotes de vente ici (la retenue en tête) :")
SALES_NONE_TITLE = N_("Cotes de vente ici (aucune retenue) :")
PURCHASES_TITLE = N_("Achat ici, par station (la retenue en tête) :")
PURCHASES_NONE_TITLE = N_("Cotes d'achat ici (aucune retenue) :")
RETAINED_OLD = N_("Aucun relevé de moins de {0} ici : le plus récent, ancien, n'est pas un prix courant.")
RETAINED_SALE_OLD = N_(
    "Aucun relevé de station utilisable pour « Vente ici » n'a moins de {0} : le plus récent, ancien, n'est pas un"
    " prix courant."
)
OFFER_SALE_LINE = N_("{0} : {1} · {2}, à {3} · demande {4} · {5}")
OFFER_PURCHASE_LINE = N_("{0} : {1} · {2}, à {3} · stock {4} · {5}")
OFFERS_SALE_TITLE = N_("Les plus offrants à {0} AL (pad {1}, relevés frais) :")
OFFERS_PURCHASE_TITLE = N_("Les moins chers à {0} AL (pad {1}, relevés frais) :")
NO_OFFER_SALE = N_("Aucune station ne l'achète à {0} AL (pad {1}, relevés frais, porte-vaisseaux exclus).")
NO_OFFER_PURCHASE = N_("Aucune station ne la vend à {0} AL (pad {1}, relevés frais, porte-vaisseaux exclus).")
HOLD_GAIN_WORDS = N_("Pour tes {0} t : {1} de plus qu'ici.")
HOLD_LOSS_WORDS = N_("Pour tes {0} t : {1} de moins qu'ici.")
GAP_TIP_SALE = N_("{0} la tonne de plus qu'ici ({1})")
GAP_TIP_SALE_LESS = N_("{0} la tonne de moins qu'ici ({1})")
GAP_TIP_PURCHASE = N_("{0} la tonne de moins qu'ici ({1})")
GAP_TIP_PURCHASE_MORE = N_("{0} la tonne de plus qu'ici ({1})")
GAP_NO_HERE = N_("Aucun prix retenu ici : pas de comparaison.")
CARRIERS_ONLY = N_("PV seulement")
CARRIERS_ONLY_TIP = N_("Aucune vente retenue : les porte-vaisseaux ne comptent pas dans « Vente ici ».")
MEAN_TIP = N_("{0} par rapport au prix moyen galactique ({1})")
WHERE_TEXT = N_("{0} · {1}")
LOCATION_SURFACE = N_("Sur {0}")
LOCATION_ORBIT = N_("Autour de {0}")
LOCATION_UNKNOWN = N_("Non relevé")
LOCATION_TIP = N_("Emplacement : {0}")
STATION_PLACES = {
    "settlement": N_("base au sol"),
    "surface": N_("port au sol"),
    "megaship": N_("mégavaisseau"),
}
CARRIER_WORDS = N_("porte-vaisseaux : il bouge, et une vente n'y paie aucun mérite")
MOVING_WORDS = N_("Ici, seuls des porte-vaisseaux la traitent : ils bougent, et une vente n'y paie aucun mérite")
CLOSED_WORDS = N_("marché fermé : {0}")
PAD_SMALL_WORDS = N_("pad {0}, trop petit pour la taille choisie ({1})")
PAD_UNKNOWN_WORDS = N_("pad inconnu")
SHIP_PAD_UNKNOWN_WORDS = N_("Pad du vaisseau inconnu : accès à vérifier")
SOURCE_WORDS: Mapping[str, str] = {
    "local": N_("ton amarrage"),
    "eddn": N_("EDDN"),
    "ardent": N_("Ardent"),
    "spansh": N_("Spansh"),
}
SEEN_WORDS = N_("relevé ({0}) {1}, le {2}")
STATE_WORDS = N_("état de la faction de la station : {0}")
# la tête de la facette : les marchés du système, les frais d'abord, puis les anciens (repliés), les porte-vaisseaux à
# part, masqués tant que tu ne les montres pas
MARKETS_TITLE = Nn_("{0} marché relevé :", "{0} marchés relevés :")
STATIONS_SUMMARY = Nn_("{0} marché relevé · Stations…", "{0} marchés relevés · Stations…")
STATIONS_NO_QUOTES = N_("Aucune cote relevée · Stations…")
STATIONS_TITLE = N_("Stations — {0}")
NO_MARKET_WORDS = N_(
    "Aucun marché relevé dans ce système : ni tes amarrages, ni EDDN, ni les sources de la collecte n'en ont rapporté."
)
OLD_TOGGLE_CLOSED = Nn_("▸ {0} autre", "▸ {0} autres")
OLD_TOGGLE_OPEN = Nn_("▾ {0} autre", "▾ {0} autres")
OLD_TOGGLE_TIP = N_(
    "Les marchés au relevé ancien (plus de {0}), en gris, et ceux au pad trop petit pour la taille choisie"
    " ou au marché fermé,"
    " avec leur raison ; dépliés ou repliés, ton choix est gardé"
)
CARRIERS_HIDDEN = Nn_("{0} porte-vaisseaux masqué", "{0} porte-vaisseaux masqués")
SILENT_WORDS = Nn_("{0} station sans relevé", "{0} stations sans relevé")
CHIP_WORDS = N_("{0} · {1} · {2} · {3}")
# un marché de la tête se choisit d'un clic : ses cotes comptent dans le tableau, ou non (D243)
# (un contrôle qui change un calcul le dit : le meilleur prix de la saisie « Au sol » suit, D241)
CHIP_DROP_TIP = N_(
    "Un clic : l'écarter du tableau et du meilleur prix de la saisie « Au sol » ; ton choix est gardé pour ce système"
)
CHIP_TAKE_TIP = N_("Écarté du tableau : un clic le reprend")
# un marché ancien ou un porte-vaisseaux ne compte jamais dans le meilleur prix de la saisie « Au sol » (D241) : son
# infobulle ne promet que le tableau
CHIP_DROP_TABLE_TIP = N_("Un clic : l'écarter du tableau ; ton choix est gardé pour ce système")
# ce qui écarte un marché de la tête se lit en toutes lettres, pas à la seule teinte
CHIP_REASON_WORDS = N_("{0} · {1}")
CHIP_CLOSED_WORDS = N_("marché fermé")
CHIP_PAD_WORDS = N_("pad trop petit")
RESTORE_WORDS = Nn_("Reprendre {0} marché écarté", "Reprendre les {0} marchés écartés")
# l'infobulle d'un prix ici dit les marchés écartés qu'il ne compte pas : la dépendance se lit là où elle agit
EXCLUDED_QUOTES = N_("Sans les marchés que tu as écartés : {0}")
RESTORE_TIP = N_(
    "Remet dans le tableau les marchés écartés de ce système ; le meilleur prix de la saisie « Au sol » les reprend"
    " aussi"
)
EXCLUDED_NOTE = Nn_(
    "{0} marché écarté n'y compte pas : un clic sur lui, en tête, le reprend.",
    "{0} marchés écartés n'y comptent pas : un clic sur l'un d'eux, en tête, le reprend.",
)
# la ligne de l'ailleurs, à côté du choix du rayon
AROUND_CHANGED = N_("Les données des marchés ont changé pendant le calcul.")
AROUND_WAIT = N_("calcul à {0} AL…")
AROUND_DONE = N_("pad {0}, relevés de moins de {1} · calculé {2}")
AROUND_DONE_ALL = N_("tous les pads, relevés de moins de {0} · calculé {1}")
AROUND_ALL_PAD_LABEL = N_("tous les pads")
AROUND_TIP = N_(
    "Le meilleur prix ailleurs : dans un rayon de {0} AL autour du système, selon le choix de pad ({1}), relevés de"
    " moins de {2}, pads inconnus, porte-vaisseaux et marchés fermés exclus. Calculé {3} en {4} s sur {5} systèmes,"
    " {6} marchés et {7} relevés frais de ta base ; gardé par système, rayon et choix de pad, refait à la demande"
    " (« Recalculer ») ou quand une collecte de marchés a fini. Aucune requête réseau : la base seule."
)
AROUND_NO_POSITION = N_("position du système inconnue : pas de recherche autour")
HERE_WAIT = N_("Lecture des marchés…")
HERE_FAILED = N_("Lecture des marchés impossible")
HERE_FAILED_TIP = N_("La lecture des données locales des marchés a échoué. Reviens dans Marchés pour les relire.")
PREVIOUS_DATA_TIP = N_("Les données précédemment reçues restent consultables.")
AROUND_FAILED = N_("Échec du calcul Ailleurs")
AROUND_FAILED_TIP = N_("Le calcul Ailleurs pour un rayon de {0} a échoué.")
AROUND_DISPLAYED_TIP = N_("Résultat affiché : rayon {0}, calculé {1}.")
AROUND_RETRY_TIP = N_("Recalculer relance ce calcul local.")
FILTERED_EMPTY = N_("Aucune marchandise ne passe ces filtres ({0} de ce côté ici).")
# le menu d'une ligne : le système du meilleur prix ailleurs
COPY_WORDS = N_("Copier « {0} »")
OPEN_WORDS = N_("Ouvrir les marchés de {0}")
OFFER_OPEN_TIP = N_("Entrée ou double-clic : ouvrir les marchés du système de la première offre.")
MENU_SIDE_WORDS = N_("{0} : {1}")
NO_OFFER_MENU = N_("Aucun meilleur prix ailleurs pour cette ligne")
NOTHING_SIDE = {
    "sell": N_("Aucune station d'ici n'achète de marchandise, et ta soute est vide."),
    "buy": N_("Aucune station d'ici ne vend de marchandise."),
    "all": N_("Aucune marchandise traitée ici."),
}


def _lang() -> i18n.Lang:
    return i18n.interface()


def price(value: int | None) -> str:
    """« 233 593 » (espace fine) en français, « 233,593 » en anglais ; « - » sans prix."""
    return NONE_WORDS if value is None else _lang().num(value)


def tons(value: int | None) -> str:
    return NONE_WORDS if value is None else _lang().num(value)


def _quantity(value: int | None, *, sale: bool) -> str:
    if not sale:
        return tons(value)
    return tr(TONS_WORDS).format(tons(value)) if value is not None else tr(DEMAND_UNKNOWN)


def ratio(value: float | None) -> str:
    """Un écart relatif signé : « +12 % », « −8 % » (U+2212), « 0 % » ; « - » inconnu."""
    if value is None:
        return NONE_WORDS
    percent = round(value * 100)
    sign = "+" if percent > 0 else i18n.MINUS if percent < 0 else ""
    return sign + (f"{abs(percent)}{i18n.THIN_SPACE}%" if _lang().source else f"{abs(percent)}%")


def short_age(hours: float | None) -> str:
    """« 12 min », « 5 h », « 3 j » : l'âge d'un relevé dans une cellule (les jours entiers dès 48 h)."""
    if hours is None:
        return "?"
    minutes = round(max(float(hours), 0.0) * 60)
    if minutes < 60:
        return tr(track_view.DURATION_MINUTES).format(minutes)
    if round(float(hours)) < 48:
        return tr(track_view.DURATION_HOURS).format(round(float(hours)))
    return tr(track_view.DURATION_DAYS).format(round(float(hours) / 24))


def limit_text(max_age_hours: float | None) -> str:
    """La limite d'un relevé frais dite comme un âge : « 30 j » pour 720 h."""
    return short_age(max_age_hours) if max_age_hours is not None else "?"


def distance_ls(value: float | None) -> str:
    return tr(LS_WORDS).format(_lang().num(value)) if value is not None else "?"


def distance_ly(value: float) -> str:
    return tr(LY_WORDS).format(_lang().decimal(float(value), 1))


def commodity_cell(line: Line, *, sale_tip: str | None = None) -> list[Any]:
    """Keep commodity terms and visible sale details accessible even when price columns are hidden."""
    name = terms.term("commodity", line.commodity)
    tips = [terms.tip("commodity", line.commodity), tr(MOVING_WORDS) if line.moving else "", sale_tip]
    return [name, terms.fold(name), "\n".join(tip for tip in tips if tip), None]


def place_word(market: Market) -> str | None:
    """« base au sol », « port au sol », « mégavaisseau » ; rien pour une station orbitale (les mots de la fiche)."""
    if market.station_type in sheet.SURFACE_SETTLEMENTS:
        return tr(STATION_PLACES["settlement"])
    if market.station_type in sheet.SURFACE_STATIONS:
        return tr(STATION_PLACES["surface"])
    if market.station_type in sheet.MEGASHIPS:
        return tr(STATION_PLACES["megaship"])
    return None


def station_brief(market: Market) -> str:
    """Ce qui suit le nom d'une station dans une infobulle : « M, base au sol, 1 610 sl »."""
    parts = [market.pad or "?"]
    place = place_word(market)
    if place:
        parts.append(place)
    if market.dist_ls is not None:
        parts.append(distance_ls(market.dist_ls))
    return ", ".join(parts)


def market_location(market: Market) -> str:
    """Locate the station from its recorded body without guessing a missing body or station type."""
    body = (market.body or "").strip()
    if not body:
        return tr(LOCATION_UNKNOWN)
    if market.station_type in sheet.SURFACE_SETTLEMENTS | sheet.SURFACE_STATIONS:
        return tr(LOCATION_SURFACE).format(body)
    if is_orbital_port(market.station_type) or is_megaship(market.station_type) or market.moves:
        return tr(LOCATION_ORBIT).format(body)
    return body


def location_cell(quote: Quote | None, now: datetime, required_pad: str | None = None) -> list[Any]:
    """Keep the location attached to its retained quote, including unknown and old locations."""
    if quote is None:
        return [NONE_WORDS, None, None, None]
    text = market_location(quote.market)
    return [
        text,
        terms.fold(quote.market.body or ""),
        market_tip(quote.market, now, required_pad),
        "muted" if not quote.fresh or not quote.market.body else None,
    ]


def seen_text(now: datetime, seen_at: str | None, source: str | None) -> str:
    """« relevé (EDDN) il y a 3 h, le 06/10 17:12 UTC » (« read (EDDN) 3 h ago, on 6 Oct 17:12 UTC ») : d'où vient un
    relevé et quand."""
    hours = age_hours(now, seen_at)
    when = track_view.age(hours) if hours is not None else "?"
    try:
        moment = parse_timestamp(seen_at) if seen_at else None
    except ValueError:
        moment = None
    stamp = f"{_lang().day_month(moment)} {moment:%H:%M} UTC" if moment is not None else "?"
    origin = tr(SOURCE_WORDS[source]) if source in SOURCE_WORDS else str(source or "?")
    return tr(SEEN_WORDS).format(origin, when, stamp)


def market_tip(market: Market, now: datetime, required_pad: str | None, *, seen: bool = True) -> str:
    """L'infobulle d'un marché : son nom, ce qu'il est (pad, place, distance), pourquoi il ne compte pas
    (porte-vaisseaux, marché fermé, pad trop petit), l'état de sa faction ; `seen` : d'où vient son dernier relevé et
    quand (une offre ailleurs dit le sien sur sa ligne)."""
    lines = [market.name, station_brief(market), tr(LOCATION_TIP).format(market_location(market))]
    if market.stronghold:
        lines.append(terms.inline("item", "stronghold_carrier"))
    if market.moves:
        lines.append(tr(CARRIER_WORDS))
    if market.closed:
        lines.append(tr(CLOSED_WORDS).format(terms.term("bgs_state", market.status)))
    fits = market.pad_fits(required_pad)
    if required_pad == UNKNOWN_SHIP_PAD:
        lines.append(tr(SHIP_PAD_UNKNOWN_WORDS))
        if market.pad not in {"S", "M", "L"}:
            lines.append(tr(PAD_UNKNOWN_WORDS))
    elif fits is False:
        lines.append(tr(PAD_SMALL_WORDS).format(market.pad, required_pad))
    elif fits is None:
        lines.append(tr(PAD_UNKNOWN_WORDS))
    if market.faction_state:
        lines.append(tr(STATE_WORDS).format(terms.term("bgs_state", market.faction_state)))
    if seen:
        lines.append(seen_text(now, market.seen_at, market.source))
    return "\n".join(line for line in lines if line)


def market_name(market: Market) -> str:
    """Mark a mobile market consistently in quotes and the market head."""
    return tr(CARRIER_MARK).format(market.name) if market.moves else market.name


def _station_name(quote: Quote) -> str:
    return market_name(quote.market)


def _quote_time(now: datetime, stamp: str | None, *, fresh: bool = True) -> str:
    """Date the commodity's own quote even when the station has reported other goods since."""
    try:
        moment = parse_timestamp(stamp) if stamp else None
    except ValueError:
        moment = None
    if moment is None:
        return tr(UNKNOWN_DATE)
    age = short_age((now - moment).total_seconds() / 3600)
    dated = f"{age} · {_lang().date(moment)} {moment:%H:%M} UTC"
    return dated if fresh else tr(QUOTE_OLD).format(dated)


def _quote_line(quote: Quote, now: datetime, *, sale: bool, estimate: str | None = None) -> str:
    pattern = QUOTE_SALE_LINE if sale else QUOTE_PURCHASE_LINE
    amount = tr(PRICE_WORDS).format(price(quote.price))
    if estimate:
        amount = tr(N_("{0} relevés · {1} cr/t estimés")).format(amount, estimate)
    return tr(pattern).format(
        _station_name(quote), station_brief(quote.market), amount,
        _quantity(quote.volume, sale=sale), _quote_time(now, quote.seen_at, fresh=quote.fresh),
    )  # fmt: skip


def quotes_tip(
    quotes: Sequence[Quote],
    retained: Quote | None,
    now: datetime,
    max_age_hours: float | None,
    *,
    sale: bool,
    excluded: Sequence[str] = (),
    estimates: Mapping[Quote, list[Any]] | None = None,
) -> str:
    """Explain visible quotes, placing an actual retained quote first and preserving its own evidence."""
    ordered = ([retained] if retained is not None else []) + [q for q in quotes if q is not retained]
    title = (
        (SALES_TITLE if retained else SALES_NONE_TITLE)
        if sale
        else (PURCHASES_TITLE if retained else PURCHASES_NONE_TITLE)
    )
    lines = [tr(title)]
    explanations = []
    for quote in ordered:
        estimate = estimates.get(quote) if estimates else None
        lines.append(_quote_line(quote, now, sale=sale, estimate=estimate[0] if estimate else None))
        if estimate:
            explanations.append(estimate[2])
    if retained is not None and not retained.fresh:
        lines.append(
            tr(UNKNOWN_DATE_TIP)
            if age_hours(now, retained.seen_at) is None
            else tr(RETAINED_SALE_OLD if sale else RETAINED_OLD).format(limit_text(max_age_hours))
        )
    if excluded:
        lines.append(tr(EXCLUDED_QUOTES).format(_lang().names(list(excluded))))
    return "\n\n".join(["\n".join(lines), *explanations])


def _offer_line(offer: Offer, now: datetime, *, sale: bool) -> str:
    pattern = OFFER_SALE_LINE if sale else OFFER_PURCHASE_LINE
    return tr(pattern).format(
        tr(PRICE_WORDS).format(price(offer.price)), offer.system, offer.market.name, distance_ly(offer.distance),
        _quantity(offer.volume, sale=sale), _quote_time(now, offer.seen_at),
    )  # fmt: skip


def offers_tip(
    offers: Sequence[Offer], around: Around, now: datetime, here: Quote | None, hold: int, *, sale: bool
) -> str:
    """Les offres gardées ailleurs, la meilleure d'abord ; pour une vente, ce que ta soute y gagnerait."""
    pad = around.required_pad or "?"
    if not offers:
        return tr(NO_OFFER_SALE if sale else NO_OFFER_PURCHASE).format(around.radius, pad)
    lines = [tr(OFFERS_SALE_TITLE if sale else OFFERS_PURCHASE_TITLE).format(around.radius, pad)]
    lines.extend(_offer_line(offer, now, sale=sale) for offer in offers)
    lines.append(market_tip(offers[0].market, now, around.required_pad, seen=False))
    if sale and hold and here is not None:
        delta = (offers[0].price - here.price) * hold
        if delta:
            words = HOLD_GAIN_WORDS if delta > 0 else HOLD_LOSS_WORDS
            lines.append(tr(words).format(tons(hold), _lang().credits(abs(delta))))
    lines.append(tr(OFFER_OPEN_TIP))
    return "\n".join(lines)


def _gap(offer: Offer | None, here: Quote | None) -> float | None:
    if offer is None or here is None or not here.price:
        return None
    return offer.price / here.price - 1.0


def gap_cells(offer: Offer | None, here: Quote | None, *, sale: bool) -> list[Any]:
    """L'écart d'une offre ailleurs avec ici : « +12 % » (vente : elle paie plus, en vert), « −8 % » (achat : moins cher
    là-bas, en vert) ; la différence par tonne en infobulle."""
    value = _gap(offer, here)
    if value is None or offer is None or here is None:
        return [NONE_WORDS, None, tr(GAP_NO_HERE) if offer is not None else "", None]
    delta = offer.price - here.price
    if sale:
        tip = tr(GAP_TIP_SALE if delta >= 0 else GAP_TIP_SALE_LESS).format(price(abs(delta)), ratio(value))
        tone = "success" if delta > 0 else None
    else:
        tip = tr(GAP_TIP_PURCHASE if delta <= 0 else GAP_TIP_PURCHASE_MORE).format(price(abs(delta)), ratio(value))
        tone = "success" if delta < 0 else None
    return [ratio(value), value, tip, tone]


def _quote_cells(
    quote: Quote | None,
    quotes: Sequence[Quote],
    now: datetime,
    max_age_hours: float | None,
    *,
    sale: bool,
    excluded: Sequence[str] = (),
    required_pad: str | None = None,
    estimates: Mapping[Quote, list[Any]] | None = None,
) -> tuple[list[Any], list[Any], list[Any], list[Any]]:
    """Render retained facts, or keep visible quotes and a carrier-only reason without inventing a sale."""
    if quote is None:
        empty = [NONE_WORDS, None, None, None]
        missing = (
            quotes_tip(quotes, None, now, max_age_hours, sale=sale, excluded=excluded, estimates=estimates)
            if quotes
            else (tr(EXCLUDED_QUOTES).format(_lang().names(list(excluded))) if excluded else None)
        )
        if required_pad == UNKNOWN_SHIP_PAD:
            missing = "\n".join(filter(None, (missing, tr(SHIP_PAD_UNKNOWN_WORDS))))
        carrier_only = sale and bool(quotes) and all(q.market.moves for q in quotes)
        buyer = list(empty)
        if carrier_only:
            missing = "\n".join((tr(CARRIERS_ONLY_TIP), missing or ""))
            buyer = [tr(CARRIERS_ONLY), None, missing, None]
        return [NONE_WORDS, None, missing, None], buyer, list(empty), list(empty)
    tone = "muted" if not quote.fresh else None
    tip = quotes_tip(quotes, quote, now, max_age_hours, sale=sale, excluded=excluded, estimates=estimates)
    if required_pad == UNKNOWN_SHIP_PAD:
        tip = "\n".join((tip, tr(SHIP_PAD_UNKNOWN_WORDS)))
    hours = age_hours(now, quote.seen_at)
    age = tr(UNKNOWN_DATE) if hours is None else short_age(hours)
    if hours is not None and not quote.fresh:
        age = tr(OLD_AGE_WORDS).format(age)
    return (
        [price(quote.price), quote.price, tip, tone],
        [_station_name(quote), quote.market.name.casefold(), market_tip(quote.market, now, required_pad), tone],
        [_quantity(quote.volume, sale=sale), quote.volume, None, tone],
        [age, hours, tr(UNKNOWN_DATE_TIP) if hours is None else None, "muted" if not quote.fresh else None],
    )


def _estimate_cell(
    line: Line, estimates: Mapping[tuple[int, str], Mapping[str, Any]], now: datetime, *, buyer: Quote | None = None
) -> list[Any]:
    quote = buyer if buyer is not None else line.sell
    evidence = estimates.get((quote.market.market_id, line.commodity)) if quote is not None else None
    if not evidence or evidence["direct_price"] != quote.price or evidence["observed_at"] != quote.seen_at:
        return [NONE_WORDS, None, None, None]
    ui = _lang()
    if evidence.get("sibling_price"):
        basis = sheet._price_text(evidence, now, lang=ui, terms_code=terms.current())
    else:
        basis = expected_price_text(sale_price_adjustment(evidence), ui_lang=ui, terms_code=terms.current())
    if not evidence.get("state_price"):
        basis = "\n".join([quote.market.name, basis, *sheet.mining_quote_dates(evidence, ui)])
    estimated = evidence["sell_price"]
    return [tr(N_("≈ {0}")).format(price(estimated)), estimated, basis, None]


def _mean_cells(quote: Quote | None, mean: int | None) -> list[Any]:
    if quote is None or not mean:
        return [NONE_WORDS, None, None, None]
    value = quote.price / mean - 1.0
    return [ratio(value), value, tr(MEAN_TIP).format(ratio(value), price(mean)), None]


def _offer_cells(
    offers: Sequence[Offer], around: Around, here: Quote | None, hold: int, now: datetime, *, sale: bool
) -> dict[str, list[Any]]:
    """Les cellules de l'ailleurs d'un côté : le prix, l'écart, où, la distance, la demande (ou le stock), l'âge."""
    best = offers[0] if offers else None
    tip = offers_tip(offers, around, now, here, hold, sale=sale)
    if best is None:
        none = [NONE_WORDS, None, tip, "muted"]
        return {"price": none, "gap": [NONE_WORDS, None, None, None], "where": [NONE_WORDS, None, tip, None],
                "distance": [NONE_WORDS, None, None, None], "volume": [NONE_WORDS, None, None, None],
                "age": [NONE_WORDS, None, None, None]}  # fmt: skip
    hours = age_hours(now, best.seen_at)
    where = tr(WHERE_TEXT).format(best.system, best.market.name)
    return {
        "price": [price(best.price), best.price, tip, None],
        "gap": gap_cells(best, here, sale=sale),
        "where": [where, where.casefold(), tip, None],
        "distance": [distance_ly(best.distance), best.distance, None, None],
        "volume": [_quantity(best.volume, sale=sale), best.volume, None, None],
        "age": [short_age(hours), hours, None, None],
    }


def hold_cell(line: Line) -> list[Any]:
    """Tes tonnes en soute (« 196 t ») ; ce qu'elles valent ici, au prix de vente retenu, en infobulle."""
    if not line.hold:
        return ["", None, None, None]
    tip = tr(HOLD_TIP).format(tons(line.hold), _lang().credits(line.hold * line.sell.price)) if line.sell else None
    return [tr(TONS_WORDS).format(tons(line.hold)), line.hold, tip, None]


def keep(line: Line, side: str, ores: bool) -> bool:
    """Keep visible sales or held cargo in Sell; purchases alone belong in Buy or All."""
    if ores and not line.ore:
        return False
    if side == "sell":
        return line.sell is not None or bool(line.sales) or line.hold > 0
    if side == "buy":
        return line.buy is not None
    return True


def local_scope(value: Mapping[str, Any] | None, address: int | None, eligible: Sequence[Line]) -> dict[str, Any]:
    """Project admitted local coverage onto existing rows, without interpreting mining rules."""
    unknown = frozenset(MINEABLE_COMMODITIES)
    possible: frozenset[str] = frozenset()
    unmatched: frozenset[str] = frozenset()
    ready = False
    if isinstance(value, Mapping) and type(address) is int and type(value.get("address")) is int:
        groups = tuple(value.get(key) for key in ("possible", "unknown", "not_matched"))
        if (
            value["address"] == address
            and value.get("status") == "ready"
            and all(isinstance(group, frozenset) for group in groups)
            and not (groups[0] & groups[1] or groups[0] & groups[2] or groups[1] & groups[2])
            and groups[0] | groups[1] | groups[2] == unknown
        ):
            possible, unknown, unmatched = groups
            ready = True
    keys = {line.commodity for line in eligible}
    unknown_count, unmatched_count = len(keys & unknown), len(keys & unmatched)
    kept = keys & possible
    text = tr(LOCAL_PARTIAL if kept else LOCAL_NO_MATCH) if ready else tr(LOCAL_INSUFFICIENT)
    if ready and unknown_count:
        text += " " + ntr(*LOCAL_UNKNOWN_COUNT, unknown_count).format(unknown_count) + "."
    if ready and unmatched_count:
        text += " " + ntr(*LOCAL_UNMATCHED_COUNT, unmatched_count).format(unmatched_count) + "."
    return {
        "ready": ready,
        "possible": possible,
        "unknown_count": unknown_count,
        "not_matched_count": unmatched_count,
        "text": text,
    }


def hidden_by_pad(
    local_markets: Sequence[Market],
    listings: Sequence[markets.Listing],
    visible_lines: Sequence[Line],
    *,
    now: datetime,
    max_age_hours: float | None,
    required_pad: str | None,
    carriers: bool,
    hold: Mapping[str, int],
    excluded: Collection[int],
    side: str,
    scope: str,
    local_mining: Mapping[str, Any] | None,
    address: int | None,
    needle: str,
    unrestricted_lines: Sequence[Line] | None = None,
) -> list[tuple[Line, tuple[Quote, ...]]]:
    """Explain only filtered commodities lost exclusively to a known small pad.

    Both projections use the already received local listings; no SQL or
    selection state is changed. The unrestricted projection is explanatory.
    """
    if required_pad not in {"S", "M", "L"}:
        return []
    side = side if side in SIDES else DEFAULT_SIDE
    scope = scope if scope in SCOPES else "all"

    def visible(lines: Sequence[Line]) -> list[Line]:
        eligible = [line for line in lines if keep(line, side, scope != "all")]
        local = local_scope(local_mining, address, eligible) if scope == "local" else None
        return [
            line
            for line in eligible
            if (local is None or line.commodity in local["possible"])
            and tables_view.matches(terms.term("commodity", line.commodity), needle)
        ]

    current = {line.commodity for line in visible(visible_lines)}
    all_pads = unrestricted_lines
    if all_pads is None:
        all_pads = markets.board(
            local_markets,
            listings,
            now=now,
            max_age_hours=max_age_hours,
            required_pad=None,
            carriers=carriers,
            hold=hold,
            excluded=excluded,
        )
    result: list[tuple[Line, tuple[Quote, ...]]] = []
    for line in visible(all_pads):
        if line.commodity in current:
            continue
        quotes = line.sales if side == "sell" else line.purchases if side == "buy" else (*line.sales, *line.purchases)
        by_station: dict[int, Quote] = {}
        for quote in quotes:
            if quote.market.pad_fits(required_pad) is False:
                by_station.setdefault(quote.market.market_id, quote)
        if by_station:
            ordered = tuple(sorted(by_station.values(), key=lambda q: (q.market.name.casefold(), q.market.market_id)))
            result.append((line, ordered))
    return sorted(result, key=lambda item: terms.fold(terms.term("commodity", item[0].commodity)))


def _local_evidence_tip(value: Mapping[str, Any], commodity: str) -> str:
    """Show the received positive witness, without treating its date as the quote's date."""
    evidence = value.get("evidence")
    witness = evidence.get(commodity) if isinstance(evidence, Mapping) else None
    if not isinstance(witness, Mapping):
        return ""
    lines = [tr(LOCAL_SCOPE_TIP)]
    if isinstance(witness.get("site"), str) and witness["site"]:
        lines.append(tr(LOCAL_SITE).format(witness["site"]))
    stamp = witness.get("observed_at")
    try:
        moment = parse_timestamp(stamp) if isinstance(stamp, str) else None
    except ValueError:
        moment = None
    if moment is not None:
        lines.append(tr(LOCAL_RECORDED).format(f"{_lang().day_month(moment)} {moment:%H:%M} UTC"))
    return "\n".join(lines)


def table(
    lines: Sequence[Line],
    around: Around | None,
    *,
    side: str,
    ores: bool,
    means: Mapping[str, int],
    now: datetime,
    max_age_hours: float | None,
    excluded: Sequence[str] = (),
    scope: str | None = None,
    sale_estimates: Mapping[tuple[int, str], Mapping[str, Any]] | None = None,
    local_mining: Mapping[str, Any] | None = None,
    address: int | None = None,
    required_pad: str | None = None,
) -> dict[str, Any]:
    """Les colonnes, les lignes et l'aide du tableau commun pour un côté : `columns` (les clés des colonnes ; leur
    en-tête par `header`), `rows` (une par marchandise, sa clé : la marchandise), `numeric`, `column_help` ; l'ailleurs
    à la suite quand il est calculé. `total` : les lignes avant les filtres de la facette. `excluded` : les noms des
    marchés écartés de ce système, que l'infobulle d'un prix ici dit ne pas compter (D243)."""
    side = side if side in SIDES else DEFAULT_SIDE
    scope = scope if scope in SCOPES else ("ores" if ores else "all")
    eligible = [line for line in lines if keep(line, side, scope != "all")]
    local = local_scope(local_mining, address, eligible) if scope == "local" else None
    columns = list(SIDE_COLUMNS[side]) + (list(ELSEWHERE_COLUMNS[side]) if around is not None else [])
    rows: list[dict[str, Any]] = []
    zero_demand: set[str] = set()
    for line in eligible:
        if local is not None and line.commodity not in local["possible"]:
            continue
        estimates = {}
        if sale_estimates and side != "buy":
            buyers = line.sales if line.sell is None or line.sell in line.sales else (line.sell, *line.sales)
            for buyer in buyers:
                if buyer.market.moves or (buyer.market.market_id, line.commodity) not in sale_estimates:
                    continue
                cell = _estimate_cell(line, sale_estimates, now, buyer=buyer)
                if cell[1] is not None:
                    estimates[buyer] = cell
        sell_cells = _quote_cells(
            line.sell,
            line.sales,
            now,
            max_age_hours,
            sale=True,
            excluded=excluded,
            required_pad=required_pad,
            estimates=estimates,
        )
        buy_cells = _quote_cells(
            line.buy, line.purchases, now, max_age_hours, sale=False, excluded=excluded, required_pad=required_pad
        )
        estimate_cell = estimates.get(line.sell, [NONE_WORDS, None, None, None])
        if estimates and line.sell and line.sell not in estimates:
            statement = tr(N_("Aucune estimation distincte pour {0}.")).format(line.sell.market.name)
            estimate_cell[2] = statement + "\n\n" + sell_cells[0][2]
        cells: dict[str, list[Any]] = {
            COMMODITY: commodity_cell(line, sale_tip=sell_cells[0][2] if line.sales else None),
            HOLD: hold_cell(line),
            SELL: sell_cells[0],
            SELL_ESTIMATE: estimate_cell,
            BUYER: sell_cells[1],
            SELL_LOCATION: location_cell(line.sell, now, required_pad),
            DEMAND: sell_cells[2],
            SELL_AGE: sell_cells[3],
            BUY: buy_cells[0],
            SELLER: buy_cells[1],
            BUY_LOCATION: location_cell(line.buy, now, required_pad),
            STOCK: buy_cells[2],
            BUY_AGE: buy_cells[3],
            MEAN: [price(means.get(line.commodity)), means.get(line.commodity), None, None],
            SELL_MEAN: _mean_cells(line.sell, means.get(line.commodity)),
            BUY_MEAN: _mean_cells(line.buy, means.get(line.commodity)),
            AGE: sell_cells[3] if line.sell is not None else buy_cells[3],
        }
        if local is not None and local_mining is not None:
            tip = _local_evidence_tip(local_mining, line.commodity)
            if tip:
                cells[COMMODITY][2] = "\n".join(filter(None, (cells[COMMODITY][2], tip)))
        if around is not None:
            sold = _offer_cells(around.sells.get(line.commodity) or (), around, line.sell, line.hold, now, sale=True)
            bought = _offer_cells(around.buys.get(line.commodity) or (), around, line.buy, line.hold, now, sale=False)
            cells.update(
                {
                    SELL_ELSE: sold["price"],
                    SELL_GAP: sold["gap"],
                    SELL_WHERE: sold["where"],
                    SELL_DISTANCE: sold["distance"],
                    SELL_VOLUME: sold["volume"],
                    SELL_ELSE_AGE: sold["age"],
                    BUY_ELSE: bought["price"],
                    BUY_GAP: bought["gap"],
                    BUY_WHERE: bought["where"],
                    BUY_DISTANCE: bought["distance"],
                    BUY_VOLUME: bought["volume"],
                    BUY_ELSE_AGE: bought["age"],
                }
            )
        if side != "buy" and (cells[DEMAND][1] == 0 or (around is not None and cells[SELL_VOLUME][1] == 0)):
            zero_demand.add(line.commodity)
        rows.append({"key": line.commodity, "cells": [cells[column] for column in columns]})
    numeric = {index for index, column in enumerate(columns) if column not in TEXT_COLUMNS}
    helps = ALL_HELP if side == "all" else {}
    radius = around.radius if around is not None else "?"
    column_help = {
        index: tr(helps.get(column) or COLUMN_HELP[column]).replace("{0}", str(radius))
        for index, column in enumerate(columns)
    }
    return {
        "columns": columns,
        "rows": rows,
        "numeric": numeric,
        "column_help": column_help,
        "total": len(lines),
        "sort": columns.index(DEFAULT_SORT[side]),
        "local": local,
        "zero_demand": zero_demand,
    }


def menu_words(words: str, system: str, prefix: str = "") -> str:
    """Label the copy action with its market side when both sale and purchase actions appear."""
    text = tr(words).format(system)
    return tr(MENU_SIDE_WORDS).format(prefix, text) if prefix else text


def header(column: str, side: str) -> str:
    """L'en-tête d'une colonne dans la langue de la fenêtre (en « Tout », « Vente ailleurs » et « Achat ailleurs »)."""
    words = (ALL_WORDS.get(column) if side == "all" else None) or COLUMN_WORDS.get(column)
    return tr(words) if words is not None else column


def chips(
    markets: Sequence[Market],
    now: datetime,
    *,
    max_age_hours: float | None,
    required_pad: str | None,
    excluded: Collection[int] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Build the market choices for a system. Open fixed ports accessible to the ship or with an unknown pad are
    grouped by quote age. Closed ports, undersized pads and carriers have their own groups. Each choice carries
    its identity, tooltip, selection and exclusion state.
    """
    groups: dict[str, list[dict[str, Any]]] = {"fresh": [], "old": [], "other": [], "carriers": []}
    for market in markets:
        hours = age_hours(now, market.seen_at)
        fits = market.pad_fits(required_pad)
        recent = fresh(now, market.seen_at, max_age_hours)
        age = short_age(hours) if recent or market.moves else tr(OLD_AGE_WORDS).format(short_age(hours))
        text = tr(CHIP_WORDS).format(
            market_name(market),
            market.pad or "?",
            distance_ls(market.dist_ls) if market.dist_ls is not None else "?",
            age,
        )
        if required_pad == UNKNOWN_SHIP_PAD:
            text = tr(CHIP_REASON_WORDS).format(text, tr(SHIP_PAD_UNKNOWN_WORDS))
        if market.moves:
            group, tone = "carriers", "muted" if not recent else "text"
        elif market.closed or fits is False:
            # la raison en toutes lettres (principe 8) ; en muted, lisible (4,5:1 au moins), comme un marché ancien
            group, tone = "other", "muted"
            text = tr(CHIP_REASON_WORDS).format(text, tr(CHIP_CLOSED_WORDS if market.closed else CHIP_PAD_WORDS))
        elif recent:
            group, tone = "fresh", "text"
        else:
            group, tone = "old", "muted"
        selectable = group != "other"
        out = selectable and market.market_id in excluded
        tip = market_tip(market, now, required_pad)
        if selectable:
            # seul un marché frais, qui n'est pas un porte-vaisseaux, compte dans le meilleur prix de « Au sol »
            drop = CHIP_DROP_TIP if group == "fresh" else CHIP_DROP_TABLE_TIP
            tip = f"{tip}\n{tr(CHIP_TAKE_TIP if out else drop)}"
        groups[group].append(
            {
                "text": text,
                "tip": tip,
                "tone": tone,
                "market_id": market.market_id,
                "selectable": selectable,
                "excluded": out,
            }
        )
    return groups


def calculation_age(around: Around, now: datetime) -> str:
    """Reuse the existing localized age phrase for a displayed calculation."""
    hours = age_hours(now, around.at) or 0.0
    return track_view.age(hours) if hours >= 1 / 60 else tr("à l'instant")


def around_status(
    around: Around | None, now: datetime, *, radius: int, waiting: bool, all_pads: bool = False
) -> tuple[str, str]:
    """La ligne de l'ailleurs et son infobulle : « calcul à 50 AL… », ou « pad M, relevés de moins de 30 j · calculé il
    y a 2 min »."""
    if around is None:
        return tr(AROUND_WAIT).format(radius), ""
    if waiting:
        previous = tr(AROUND_DISPLAYED_TIP).format(tr(LY_WORDS).format(around.radius), calculation_age(around, now))
        return tr(AROUND_WAIT).format(radius), previous
    when = calculation_age(around, now)
    limit = limit_text(around.max_age_hours)
    pad = tr(AROUND_ALL_PAD_LABEL) if all_pads else around.required_pad or "?"
    text = tr(AROUND_DONE_ALL).format(limit, when) if all_pads else tr(AROUND_DONE).format(pad, limit, when)
    tip = tr(AROUND_TIP).format(
        around.radius, pad, limit, when, _lang().decimal(around.seconds, 1),
        _lang().num(around.systems), _lang().num(around.markets), _lang().num(around.listings),
    )  # fmt: skip
    if around.prices_changed:
        text = " · ".join((text, tr(AROUND_CHANGED)))
    return text, tip
