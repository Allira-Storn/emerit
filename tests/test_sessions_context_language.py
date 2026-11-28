# SPDX-License-Identifier: GPL-3.0-or-later
"""Whole Sessions contracts from independent synthetic inputs and pinned parent words."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from emerit import i18n, terms
from emerit.app import sessions_view
from tests.test_candidates import RULES

CONTEXTS = [(ui, client) for ui in ("fr", "en") for client in ("fr", "en")]
STAMP = "2026-10-08T14:05:00Z"
ADDRESS = 350002
# Literal parent strings, transcribed before D350 product code; no target renders
# or runtime translation calls generate these expected headers, help or notes.
PARENT = {
    "fr": {
        "COLUMNS": {
            "sessions": [
                "Début",
                "Système",
                "Site",
                "RES",
                "Vaisseau",
                "Outil",
                "Durée",
                "t",
                "t/h",
                "Prosp.",
                "Raffiné",
                "Fin",
            ],
            "sales": [
                "Vente",
                "Système",
                "Station",
                "Marchandise",
                "t",
                "cr/t",
                "Mérites",
                "Mérites/t",
                "Effet",
                "Boucle",
                "Contrôle",
            ],
            "loops": [
                "Début",
                "Minage → vente",
                "t",
                "Drones",
                "Drones/t",
                "Temps compté",
                "Exclu",
                "Mérites",
                "Soute pleine",
            ],
            "ledger": [
                "Début",
                "Système",
                "Anneau",
                "Prévu (mérites/h)",
                "Boucle (mérites/h)",
                "Minage (mérites/h)",
                "Rapport",
            ],
        },
        "HELP": {
            "sessions": [
                "L'heure où la session a commencé, à ton heure ; l'heure UTC en infobulle de la cellule.",
                "Le système. Clic ou Entrée : sa fiche, sur ce que tu y as mesuré ; Ctrl+C : "
                "copier son nom ; clic droit : le menu du système.",
                "L'anneau ou le corps où tu as miné, nommé sans le système.",
                "Le site de ressources où tu t'es largué de supercroisière (sa forme courte, "
                "le nom du client en infobulle) ; « - » : hors d'un RES.",
                "Le vaisseau de la session.",
                "Tes outils de minage pendant la session (au sol, le Rhino et ses foreuses), "
                "dans leur forme courte ; le nom du client en infobulle.",
                "De ta sortie de supercroisière sur l'anneau (ou de ta sortie du Rhino) à ton "
                "dernier geste de minage (ou à ton retour à bord).",
                "Les tonnes que la raffinerie a produites pendant la session (MiningRefined de tes journaux).",
                "Les tonnes raffinées par heure de session : t ÷ durée.",
                "Les astéroïdes prospectés pendant la session (un drone prospecteur posé sur chacun).",
                "Ce que la session a raffiné, la marchandise la plus raffinée d'abord, puis ce "
                "que tu en as largué ; le nom du client en infobulle.",
                "Ce qui a clos la session : supercroisière, amarrage, saut, inactivité, "
                "reconnexion, retour à bord du Rhino, mort, arrêt du jeu ; « en cours » : elle "
                "n'est pas finie.",
            ],
            "sales": [
                "L'heure de la vente, à ton heure ; l'heure UTC en infobulle de la cellule.",
                "Le système. Clic ou Entrée : sa fiche, sur ce que tu y as mesuré ; Ctrl+C : "
                "copier son nom ; clic droit : le menu du système.",
                "La station où tu as vendu.",
                "Le minerai vendu : une marchandise minable vendue à un prix d'achat moyen nul "
                "(ce que tu as extrait, pas ce que tu as acheté).",
                "Les tonnes vendues.",
                "Le prix payé, en crédits par tonne.",
                "Les mérites lus dans le PowerplayMerits qui suit la vente ; « - » : aucun n'a pu "
                "lui être apparié (jamais supposés).",
                "Les mérites reçus par tonne vendue.",
                "L'effet Powerplay de la vente dans ce système (déstabilisation, renforcement ou acquisition).",
                "Du début de la session de minage qui a extrait ce minerai à la vente.",
                "L'écart entre les mérites reçus et ceux qu'attend la loi du score (pénalités du "
                "système, cible Powerplay relevée et avantage d'escadron compris), ou ce qui "
                "explique une vente sans mérite (reliquat sorti à quai, minerai repris d'un "
                "porte-vaisseaux, extrait dans un autre système).",
            ],
            "loops": [
                "L'heure où la boucle a commencé (sa première session de minage), à ton heure ; "
                "l'heure UTC en infobulle.",
                "Le système où tu as miné, celui où tu as vendu, puis les stations de la vente. "
                "Clic ou Entrée : la fiche du système de la vente.",
                "Les tonnes de la boucle, et celles que tu as larguées.",
                "Les drones de la boucle : achetés, synthétisés, lancés par sorte, largués, et "
                "l'écart avec la soute que le jeu a relue.",
                "Les drones lancés par tonne raffinée.",
                "Le temps de l'estimation, phase par phase : retour à l'anneau, détour aux "
                "drones, minage, entre sessions, trajet jusqu'à la vente, vente.",
                "Ce que le temps compté laisse de côté : la recherche des prix, une reconnexion, "
                "le début de partie, les pauses.",
                "Les mérites de la boucle, et les points de contrôle qu'ils valent.",
                "La boucle refaite partie la soute pleine de drones, au même débit, avec tes "
                "synthèses ; au Rhino, arrêtée quand le vaisseau et le Rhino portaient ensemble "
                "ce que la soute du vaisseau peut prendre.",
            ],
            "ledger": [
                "L'heure où la session a commencé, à ton heure ; l'heure UTC en infobulle de la cellule.",
                "Le système. Clic ou Entrée : sa fiche, sur ce que tu y as mesuré ; Ctrl+C : "
                "copier son nom ; clic droit : le menu du système.",
                "L'anneau où tu as miné, nommé sans le système.",
                "Prédiction indisponible : chronologie des prédictions non confirmée.",
                "Les mérites de la boucle par heure, de la session à sa dernière vente ; entre "
                "parenthèses, ses mérites et sa durée.",
                "Les mérites de la boucle par heure passée à miner.",
                "Rapport indisponible : chronologie des prédictions non confirmée.",
            ],
        },
        "EMPTY": {
            "sessions": "aucune session de minage sur cette sélection",
            "sales": "aucune vente de minerai sur cette sélection (marchandise minable, prix d'achat moyen nul)",
            "loops": "aucune boucle détaillée sur cette sélection",
            "ledger": "aucune boucle mesurée sur cette sélection",
        },
        "SALES_NOTE": "Mérites lus dans le PowerplayMerits qui suit la vente ; boucle : du début de la "
        "session de minage à la vente. Les mérites par heure d'une boucle sont dans le tableau "
        "« Prévu contre réel ».",
        "LOOPS_NOTE": "Une boucle détaillée : tes sessions jusqu'à la vente de leur minerai, escale par "
        "escale (les mérites par heure de la tuile Ventes comptent, eux, de chaque session à "
        "la dernière vente de son minerai). Les drones prennent une tonne de soute chacun ; "
        "au-delà d'un drone par tonne raffinée, une soute partie pleine de drones ne se "
        "remplit pas sans synthèse{0}. Le temps compté est celui de l'estimation : la vente "
        "compte ses escales et les trajets entre elles, une seconde escale comprise quand elle "
        "vendait mieux que la principale ; la recherche des prix (un marché consulté sans y "
        "vendre, ou une vente que la station principale payait autant), une reconnexion, le "
        "début de partie et les pauses en sont exclus. Après une reconnexion, la soute relue "
        "par le jeu a montré plus de drones que le compte, pas moins. La dernière colonne "
        "refait la boucle partie pleine de drones, au même débit, avec tes synthèses, les "
        "drones rachetés à une escale de vente qui a le réarmement ; le retour à l'anneau, "
        "quand il n'est pas mesuré, compte comme l'aller. Une boucle au Rhino ne prend pas de "
        "drones : la dernière colonne la refait arrêtée quand le vaisseau et le Rhino "
        "portaient ensemble ce que la soute du vaisseau peut prendre (le Rhino ne s'amarre "
        "qu'avec ce qui y tient : le reste est largué), mêmes mérites, sans le minage "
        "d'au-delà.",
        "LEDGER_NOTE": "Comparaison indisponible : chronologie des prédictions non confirmée. Boucle : mérites par heure, "
        "de la session à sa dernière vente ; minage : par heure passée à miner.",
    },
    "en": {
        "COLUMNS": {
            "sessions": [
                "Start",
                "System",
                "Site",
                "RES",
                "Ship",
                "Tool",
                "Length",
                "t",
                "t/h",
                "Prosp.",
                "Refined",
                "End",
            ],
            "sales": [
                "Sale",
                "System",
                "Station",
                "Commodity",
                "t",
                "cr/t",
                "Merits",
                "Merits/t",
                "Effect",
                "Loop",
                "Check",
            ],
            "loops": [
                "Start",
                "Mining → sale",
                "t",
                "Drones",
                "Drones/t",
                "Counted time",
                "Left out",
                "Merits",
                "Full hold",
            ],
            "ledger": [
                "Start",
                "System",
                "Ring",
                "Predicted (merits/h)",
                "Loop (merits/h)",
                "Mining (merits/h)",
                "Report",
            ],
        },
        "HELP": {
            "sessions": [
                "When the session started, in your time; the UTC time in the cell's tooltip.",
                "The system. Click or Enter: its sheet, on what you measured there; Ctrl+C: "
                "copy its name; right-click: the system's menu.",
                "The ring or body you mined, named without the system.",
                "The resource site where you dropped out of supercruise (its short form, the "
                'client\'s name in the tooltip); "-": outside a RES.',
                "The session's ship.",
                "Your mining tools during the session (on the ground, the Rhino and its rigs), "
                "in their short form; the client's name in the tooltip.",
                "From your supercruise exit at the ring (or your Rhino deployment) to your "
                "last mining action (or your return aboard).",
                "The tonnes the refinery produced during the session (MiningRefined in your journals).",
                "Refined tonnes per hour of session: t ÷ duration.",
                "The asteroids prospected during the session (a prospector limpet on each).",
                "What the session refined, the most refined commodity first, then what you "
                "jettisoned of it; the client's name in the tooltip.",
                "What closed the session: supercruise, docking, jump, inactivity, "
                'reconnection, return aboard from the Rhino, death, game shutdown; "in '
                'progress": it is not over.',
            ],
            "sales": [
                "When the sale took place, in your time; the UTC time in the cell's tooltip.",
                "The system. Click or Enter: its sheet, on what you measured there; Ctrl+C: copy "
                "its name; right-click: the system's menu.",
                "The station where you sold.",
                "The ore sold: a mineable commodity sold at a zero average purchase price (what "
                "you extracted, not what you bought).",
                "The tonnes sold.",
                "The price paid, in credits per tonne.",
                'The merits read from the PowerplayMerits that follows the sale; "-": none could '
                "be paired with it (never assumed).",
                "The merits received per tonne sold.",
                "The Powerplay effect of the sale in this system (undermining, reinforcement or acquisition).",
                "From the start of the mining session that extracted this ore to the sale.",
                "The gap between the merits received and those the score's law expects (the "
                "system's penalties, the recorded Powerplay target and the squadron advantage "
                "included), or what explains a sale without merits (leftover refined at the quay, "
                "ore taken back from a carrier, extracted in another system).",
            ],
            "loops": [
                "When the loop started (its first mining session), in your time; the UTC time in the tooltip.",
                "The system where you mined, the one where you sold, then the stations of the "
                "sale. Click or Enter: the sheet of the sale's system.",
                "The loop's tonnes, and those you jettisoned.",
                "The loop's limpets: bought, synthesised, launched by kind, jettisoned, and the "
                "gap with the hold the game read back.",
                "The limpets launched per refined tonne.",
                "The estimate's time, phase by phase: back to the ring, detour for limpets, "
                "mining, between sessions, trip to the sale, sale.",
                "What the counted time leaves out: the price search, a reconnection, the start of "
                "the game, the pauses.",
                "The loop's merits, and the control points they are worth.",
                "The loop redone leaving with a hold full of limpets, at the same rate, with your "
                "syntheses; with the Rhino, stopped when the ship and the Rhino together carried "
                "what the ship's hold can take.",
            ],
            "ledger": [
                "When the session started, in your time; the UTC time in the cell's tooltip.",
                "The system. Click or Enter: its sheet, on what you measured there; Ctrl+C: copy "
                "its name; right-click: the system's menu.",
                "The ring you mined, named without the system.",
                "Prediction unavailable: prediction timeline not confirmed.",
                "The loop's merits per hour, from the session to its last sale; in brackets, its "
                "merits and its duration.",
                "The loop's merits per hour spent mining.",
                "Ratio unavailable: prediction timeline not confirmed.",
            ],
        },
        "EMPTY": {
            "sessions": "no mining session in this selection",
            "sales": "no sale of mined ore in this selection (minable commodity, zero average purchase price)",
            "loops": "no detailed loop in this selection",
            "ledger": "no measured loop in this selection",
        },
        "SALES_NOTE": "Merits read from the PowerplayMerits that follows the sale; loop: from the start of "
        'the mining session to the sale. The merits per hour of a loop are in the "Predicted '
        'vs actual" table.',
        "LOOPS_NOTE": "A detailed loop: your sessions up to the sale of their ore, stop by stop (the merits "
        "per hour of the Sales tile count instead from each session to the last sale of its "
        "ore). Drones take one ton of hold each; beyond one drone per refined ton, a hold that "
        "left full of drones does not fill up without synthesis{0}. The counted time is the "
        "estimate's: the sale counts its stops and the trips between them, a second stop "
        "included when it paid better than the main one; the price search (a market viewed "
        "without selling, or a sale the main station paid as much for), a reconnection, the "
        "game start and the pauses are left out. After a reconnection, the hold read again by "
        "the game showed more drones than the count, never fewer. The last column redoes the "
        "loop leaving with a hold full of drones, at the same rate, with your syntheses and "
        "the drones bought back at a sale stop that has restock; the way back to the ring, "
        "when not measured, counts as the way there. A Rhino loop takes no drones: the last "
        "column redoes it stopped when the ship and the Rhino together carried what the ship's "
        "hold can take (the Rhino docks only with what fits there: the rest is jettisoned), "
        "same merits, without the mining beyond.",
        "LEDGER_NOTE": "Comparison unavailable: prediction timeline not confirmed. Loop: merits per hour, "
        "from the start of the session to its last sale; mining: per hour spent mining.",
    },
}


@pytest.fixture(autouse=True)
def isolated_contexts(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    assert Path(sessions_view.__file__).resolve().is_relative_to(root / "src")
    previous = i18n.current(), terms.current()

    class LocalMoment:
        def astimezone(self):
            return datetime(2026, 10, 8, 16, 5, tzinfo=timezone(timedelta(hours=2)))

    monkeypatch.setattr(sessions_view, "parse_timestamp", lambda _stamp: LocalMoment())
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def context(ui, client, *, opposed=True):
    i18n.install(("en" if ui == "fr" else "fr") if opposed else ui)
    terms.install(("en" if client == "fr" else "fr") if opposed else client)
    return i18n.lang(ui)


def word(family, key, client, *, short=False):
    # Native vocabulary and status belong to terms, not to Sessions projections.
    return terms.term(family, key, client, short=short)


def tip(family, key, ui, client, *, short=False):
    return terms.tip(family, key, client, short=short, translate=i18n.lang(ui).tr) or None


def stamp(ui):
    return [
        "08/10 16:05" if ui == "fr" else "8 Oct 16:05",
        STAMP,
        "08/10 14:05 UTC" if ui == "fr" else "8 Oct 14:05 UTC",
    ]


def selection():
    return {
        "sessions": [
            {
                "session_id": 1,
                "system_address": ADDRESS,
                "star_system": "Synthetic A",
                "started_at": STAMP,
                "body_name": "Synthetic A 2 A Ring",
                "res_class": "res_hazardous",
                "ship": None,
                "tools": None,
                "duration_s": 90,
                "tons": 1234,
                "tons_per_hour": 0,
                "prospected": 0,
                "refined": {"platinum": 1000, "indite": 110},
                "ejected": {"platinum": 2},
                "end_reason": "sortie",
            }
        ],
        "sales": [
            {
                "sale_id": 2,
                "system_address": ADDRESS,
                "star_system": "Synthetic A",
                "sold_at": STAMP,
                "station_name": "Synthetic Port",
                "commodity": "platinum",
                "tons": 1,
                "sell_price": 1250,
                "merits": None,
                "merits_per_ton": None,
                "pp_activity": "acquisition",
                "loop_s": 90,
                "mined_here": None,
                "expected_merits": 1,
                "rule_expects": 1,
            }
        ],
        "loops": [
            {
                "started_at": STAMP,
                "source": 350001,
                "target": ADDRESS,
                "source_name": "Synthetic Source",
                "target_name": "Synthetic A",
                "sale_stations": ["Synthetic Port", "Second Port"],
                "tons": 10,
                "ejected_tons": 2,
                "drones_text": "opaque drones <A>",
                "phases_text": "opaque counted time",
                "excluded_text": "opaque excluded time",
                "reconnect_text": "opaque reconnect",
                "projection_text": "opaque full-hold projection",
                "drones_per_ton": 1.25,
                "merits": 1250,
                "points": 25,
            }
        ],
        "ledger": [
            {
                "session_id": 3,
                "system_address": ADDRESS,
                "star_system": "Synthetic A",
                "started_at": STAMP,
                "body_name": "Synthetic A 2 A Ring",
                "predicted_per_hour": 100,
                "predicted_confidence": "C",
                "measured_per_hour": 1250,
                "merits": 7,
                "loop_s": 90,
                "mining_per_hour": None,
                "ratio": 1.25,
            }
        ],
        "summary": {
            "sessions": 2,
            "sales": 2,
            "tons": 1234,
            "mining_seconds": 90,
            "tons_per_hour": 1250,
            "paired_sales": 1,
            "merits_per_ton": 5.06,
            "merits_per_hour": 1250,
            "loops": 2,
            "best_sale": {
                "commodity": "platinum",
                "station_name": "Synthetic Port",
                "sold_at": STAMP,
                "tons": 1,
                "merits": 5,
                "merits_per_ton": 5,
            },
        },
        "loops_summary": {"loops": 2, "drones_per_ton": 1.25, "reconnects": 1, "reconnect_s": 60},
        "text": "canonical text: synthèse(s), perdue(s); never retransformed by the front end",
    }


def expected_tables(ui, client, *, explicit=True):
    fr = ui == "fr"
    group = "1 250" if fr else "1,250"
    platinum = word("commodity", "platinum", client, short=True)
    indite = word("commodity", "indite", client, short=True)
    site = word("site", "res_hazardous", client, short=True)
    effect = word("effect", "acquisition", client)
    goods = f"{platinum} " + ("1 000" if fr else "1,000") + f", {indite} 110"
    goods += " · 2 t larguées" if fr else " · 2 t jettisoned"
    old_goods = f"{platinum} 1000, {indite} 110" + (" · 2 t larguées" if fr else " · 2 t jettisoned")
    goods_tips = [tip("commodity", key, ui, client, short=True) for key in ("platinum", "indite")]
    goods_tip = "\n\n".join(dict.fromkeys(t for t in goods_tips if t)) or None
    canonical_control = "environ 1 mérites attendus, pas encore reçus"
    control = (
        ("environ 1 mérite attendu, pas encore reçu" if fr else "about 1 merit expected, not yet received")
        if explicit
        else canonical_control
    )
    end = ("sortie" if fr else "supercruise exit") if explicit else "sortie"
    where = "Synthetic Source → Synthetic A (Synthetic Port, Second Port)"
    cells = {
        "sessions": [
            stamp(ui),
            ["Synthetic A", "synthetic a", None],
            ["2 A Ring", "2 a ring", None],
            [site, site.casefold(), tip("site", "res_hazardous", ui, client, short=True)],
            ["-", "-", None],
            ["-", "-", None],
            ["1 min", 90, None],
            ["1 234" if fr else "1,234", 1234.0, None],
            ["-", 0.0, None],
            ["0", 0.0, None],
            [goods, old_goods.casefold(), goods_tip],
            [end, "sortie", None],
        ],
        "sales": [
            stamp(ui),
            ["Synthetic A", "synthetic a", None],
            ["Synthetic Port", "synthetic port", None],
            [
                word("commodity", "platinum", client),
                word("commodity", "platinum", client).casefold(),
                tip("commodity", "platinum", ui, client),
            ],
            ["1", 1.0, None],
            [group, 1250.0, None],
            ["-", None, None],
            ["-", None, None],
            [effect, effect.casefold(), tip("effect", "acquisition", ui, client)],
            ["1 min", 90, None],
            [control, canonical_control.casefold(), None],
        ],
        "loops": [
            stamp(ui),
            [where, where.casefold(), None],
            ["10 (2 larguées)" if fr else "10 (2 jettisoned)", 10.0, None],
            ["opaque drones <A>", None, None],
            ["1,25" if fr else "1.25", 1.25, None],
            ["opaque counted time", None, None],
            ["opaque excluded time" + (" ; " if fr or not explicit else "; ") + "opaque reconnect", None, None],
            [group + " (≈ 25 points)", 1250.0, None],
            ["opaque full-hold projection", None, None],
        ],
        "ledger": [
            stamp(ui),
            ["Synthetic A", "synthetic a", None],
            ["2 A Ring", "2 a ring", None],
            ["Indisponible" if fr else "Unavailable", None, None],
            [group + (" (7 mérites en 1 min)" if fr else " (7 merits in 1 min)"), 1250.0, None],
            ["-", None, None],
            ["-", None, None],
        ],
    }
    numeric = {"sessions": {6, 7, 8, 9}, "sales": {4, 5, 6, 7, 9}, "loops": {2, 4}, "ledger": {3, 4, 5, 6}}
    row_keys = {"sessions": "session:1", "sales": "sale:2", "loops": "loop:" + STAMP, "ledger": "ledger:3"}
    meta = PARENT[ui]
    notes = {
        "sessions": "",
        "sales": meta["SALES_NOTE"],
        "loops": meta["LOOPS_NOTE"].format(""),
        "ledger": meta["LEDGER_NOTE"],
    }
    result = {
        key: {
            "columns": list(meta["COLUMNS"][key]),
            "numeric": frozenset(numeric[key]),
            "help": dict(enumerate(meta["HELP"][key])),
            "rows": [{"address": ADDRESS, "name": "Synthetic A", "key": row_keys[key], "cells": value}],
            "note": notes[key],
            "empty": meta["EMPTY"][key],
        }
        for key, value in cells.items()
    }
    if not fr:
        result["ledger"]["columns"][-1] = "Ratio"
    return result


def expected_tiles(ui, client, *, explicit=True):
    fr = ui == "fr"
    group = "1 250" if fr else "1,250"
    paired = (
        ("1 appariée à des mérites" if explicit else "1 appariée(s) à des mérites") if fr else "1 paired with merits"
    )
    score = "2 boucles" if explicit else "2 boucle(s)"
    score_en = "2 score loops" if explicit else "2 score loop(s)"
    return [
        ("Sessions", "2", [("1 234 t en 1 min" if fr else "1,234 t in 1 min"), group + " t/h"]),
        (
            "Ventes" if fr else "Sales",
            "2",
            [
                paired,
                "5,1 mérites/t" if fr else "5.1 merits/t",
                group
                + (
                    f" mérites/h sur {score} du score (de chaque session à la dernière vente de son minerai)"
                    if fr
                    else f" merits/h over {score_en} (from each session to the last sale of its ore)"
                ),
            ],
        ),
        (
            "Boucles" if fr else "Loops",
            ("2 détaillées" if explicit else "2 détaillée(s)") if fr else "2 detailed",
            [
                ("drones et temps, de l'anneau à la vente" if fr else "drones and time, from the ring to the sale"),
                "1,25 drone par tonne en médiane" if fr else "1.25 drone per ton (median)",
                (
                    "1 reconnexion en pleine session (temps perdu : 1 min)"
                    if explicit
                    else "1 reconnexion(s) en pleine session (1 min perdues)"
                )
                if fr
                else (
                    "1 reconnection mid-session (1 min lost)"
                    if explicit
                    else "1 reconnection(s) mid-session (1 min lost)"
                ),
            ],
        ),
        (
            "Meilleure vente" if fr else "Best sale",
            "5,0 mérites/t" if fr else "5.0 merits/t",
            [
                word("commodity", "platinum", client)
                + (" à Synthetic Port, le 08/10 16:05" if fr else " at Synthetic Port, on 8 Oct 16:05"),
                "1 t, 5 mérites" if fr else "1 t, 5 merits",
            ],
        ),
    ]


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_whole_four_tables_and_tiles_use_captured_context_and_keep_every_input(ui, client):
    language = context(ui, client)
    data = selection()
    before = deepcopy(data)
    assert sessions_view.tables(data, lang=language, terms_code=client) == expected_tables(ui, client)
    assert sessions_view.tiles(data, lang=language, terms_code=client) == expected_tiles(ui, client)
    assert data == before


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_whole_legacy_and_terms_only_paths_keep_parent_words_calls_and_cli_payload(ui, client):
    context(ui, client, opposed=False)
    data = selection()
    before = deepcopy(data)
    expected = expected_tables(ui, client, explicit=False)
    assert sessions_view.tables(data) == expected
    assert sessions_view.tables(data, terms_code="en" if client == "fr" else "fr") == expected
    assert sessions_view.tiles(data) == expected_tiles(ui, client, explicit=False)
    assert sessions_view.tiles(data, terms_code="en" if client == "fr" else "fr") == expected_tiles(
        ui, client, explicit=False
    )
    assert data == before


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_all_four_empty_tables_keep_full_headers_help_notes_and_no_cards(ui, client):
    language = context(ui, client)
    expected = expected_tables(ui, client)
    for table in expected.values():
        table["rows"] = []
    assert sessions_view.tables({}, lang=language, terms_code=client) == expected
    assert sessions_view.tiles({}, lang=language, terms_code=client) == []


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
@pytest.mark.parametrize("value", [0, None])
def test_zero_and_missing_have_distinct_complete_cells_without_invented_measurements(ui, client, value):
    language = context(ui, client)
    data = selection()
    data["sessions"][0].update(tons=value, tons_per_hour=value, prospected=value, duration_s=value)
    data["sales"][0].update(merits=value, merits_per_ton=value, loop_s=value, expected_merits=0)
    data["loops"][0].update(merits=value, points=value, drones_per_ton=value)
    data["ledger"][0].update(predicted_per_hour=value, ratio=None, mining_per_hour=value)
    expected = expected_tables(ui, client)
    row = expected["sessions"]["rows"][0]["cells"]
    row[6] = ["-", None, None] if value is None else ["0 min", 0, None]
    row[7] = ["-", None, None] if value is None else ["0", 0.0, None]
    row[8] = ["-", None if value is None else 0.0, None]
    row[9] = ["0", 0.0, None]
    row = expected["sales"]["rows"][0]["cells"]
    row[6] = ["-", None, None] if value is None else ["0", 0.0, None]
    row[7] = ["-", None, None] if value is None else ["0,0" if ui == "fr" else "0.0", 0.0, None]
    row[9] = ["-", None, None]
    row[10] = (
        [
            "mérites attendus, pas encore reçus" if ui == "fr" else "merits expected, not yet received",
            "mérites attendus, pas encore reçus",
            None,
        ]
        if value is None
        else ["-", "-", None]
    )
    row = expected["loops"]["rows"][0]["cells"]
    row[4] = ["-", None, None] if value is None else ["0,00" if ui == "fr" else "0.00", 0.0, None]
    row[7] = ["-", 0.0, None]
    row = expected["ledger"]["rows"][0]["cells"]
    row[3] = ["Indisponible" if ui == "fr" else "Unavailable", None, None]
    row[5] = ["-", None, None] if value is None else ["0", 0.0, None]
    row[6] = ["-", None, None]
    before = deepcopy(data)
    assert sessions_view.tables(data, lang=language, terms_code=client) == expected
    assert data == before


ENDINGS = [
    ("arrêt", "game shutdown"),
    ("mort", "death"),
    ("supercroisière", "supercruise entry"),
    ("amarrage", "docking"),
    ("sortie", "supercruise exit"),
    ("en cours", "running"),
    ("reconnexion", "reconnection"),
    ("saut", "jump"),
    ("véhicule", "switch to vehicle"),
    ("inactivité", "inactivity"),
    ("retour à bord", "return aboard"),
    ("véhicule détruit", "vehicle destroyed"),
    ("Opaque end <Ω>", "Opaque end <Ω>"),
    ("", ""),
]


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_all_twelve_owned_endings_and_unknown_keep_their_raw_sort_keys(ui, client):
    language = context(ui, client)
    data = selection()
    first = data["sessions"][0]
    data["sessions"] = [dict(first, session_id=index, end_reason=source) for index, (source, _en) in enumerate(ENDINGS)]
    expected = expected_tables(ui, client)
    base = expected["sessions"]["rows"][0]
    expected["sessions"]["rows"] = []
    for index, (source, english) in enumerate(ENDINGS):
        row = deepcopy(base)
        row["key"] = f"session:{index}"
        row["cells"][11] = [source if ui == "fr" else english, source, None]
        expected["sessions"]["rows"].append(row)
    assert sessions_view.tables(data, lang=language, terms_code=client) == expected


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_ui_counts_zero_one_two_use_independent_plural_selectors(ui, client):
    language = context(ui, client)
    for count in (0, 1, 2):
        data = {
            "summary": {"sales": 1, "paired_sales": count, "merits_per_hour": 0, "loops": count},
            "loops_summary": {"loops": count, "reconnects": count, "reconnect_s": 60},
        }
        singular = count <= 1 if ui == "fr" else count == 1
        if ui == "fr":
            suffix = "" if singular else "s"
            expected = [
                (
                    "Ventes",
                    "1",
                    [
                        f"{count} appariée{suffix} à des mérites",
                        f"0 mérites/h sur {count} boucle{suffix} du score (de chaque session à la dernière vente de son minerai)",
                    ],
                )
            ]
            if count:
                expected.append(
                    (
                        "Boucles",
                        f"{count} détaillée{suffix}",
                        [
                            "drones et temps, de l'anneau à la vente",
                            f"{count} reconnexion{suffix} en pleine session (temps perdu : 1 min)",
                        ],
                    )
                )
        else:
            suffix = "" if singular else "s"
            expected = [
                (
                    "Sales",
                    "1",
                    [
                        f"{count} paired with merits",
                        f"0 merits/h over {count} score loop{suffix} (from each session to the last sale of its ore)",
                    ],
                )
            ]
            if count:
                expected.append(
                    (
                        "Loops",
                        f"{count} detailed",
                        [
                            "drones and time, from the ring to the sale",
                            f"{count} reconnection{suffix} mid-session (1 min lost)",
                        ],
                    )
                )
        assert sessions_view.tiles(data, lang=language, terms_code=client) == expected


@pytest.mark.parametrize(("ui", "client"), CONTEXTS)
def test_whole_tables_keep_three_distinct_sort_provenances_and_rule_owned_fallbacks(ui, client):
    language = context(ui, client)
    data = selection()
    original = data["sessions"][0]
    changes = [
        {"tools": "laser_medium"},
        {"tools": "++"},
        {"tools": "OpaqueTool"},
        {"tools": None},
        {"vehicle": "synthetic_vehicle", "rigs": 2, "collections": 0},
        {"vehicle": "synthetic_vehicle", "rigs": None, "collections": 1},
    ]
    data["sessions"] = [dict(original, session_id=index, **change) for index, change in enumerate(changes)]
    expected = expected_tables(ui, client)
    base = expected["sessions"]["rows"][0]
    laser = word("mining_tool", "laser", client, short=True) + (" (moyen)" if ui == "fr" else " (medium)")
    tool_cells = [
        [laser, laser.casefold(), tip("mining_tool", "laser", ui, client, short=True)],
        ["outil inconnu" if ui == "fr" else "unknown tool", "outil inconnu" if ui == "fr" else "unknown tool", None],
        ["Opaque Tool", "opaque tool", None],
        ["-", "-", None],
        [
            "Rhino, 2 foreuses (0 récolte)" if ui == "fr" else "Rhino, 2 rigs (0 harvests)",
            "rhino, 2 foreuses (0 récolte)",
            None,
        ],
        ["Rhino, essai (1 récolte)" if ui == "fr" else "Rhino, trial (1 harvest)", "rhino, essai (1 récolte)", None],
    ]
    expected["sessions"]["rows"] = []
    for index, cell in enumerate(tool_cells):
        row = deepcopy(base)
        row["key"] = f"session:{index}"
        row["cells"][5] = cell
        expected["sessions"]["rows"].append(row)
    materials = word("material", "iron", client) + " 10, " + word("material", "nickel", client) + " 10"
    recipe = (" (4 drones par synthèse pour " if ui == "fr" else " (4 drones per synthesis for ") + materials + ")"
    expected["loops"]["note"] = PARENT[ui]["LOOPS_NOTE"].format(recipe)
    before = deepcopy(data)
    assert sessions_view.tables(data, RULES, lang=language, terms_code=client) == expected
    assert data == before
    # Without rules the ship signature stays opaque; the vehicle owner still applies.
    expected["loops"]["note"] = PARENT[ui]["LOOPS_NOTE"].format("")
    for row, signature in zip(expected["sessions"]["rows"][:4], ["laser_medium", "++", "OpaqueTool", "-"], strict=True):
        row["cells"][5] = [signature, signature.casefold(), None]
    assert sessions_view.tables(data, lang=language, terms_code=client) == expected


@pytest.mark.parametrize("ui", ["fr", "en"])
def test_explicit_ui_without_client_uses_its_code_not_the_opposed_client_global(ui):
    language = context(ui, ui)
    data = selection()
    assert sessions_view.tables(data, lang=language) == expected_tables(ui, ui)
    assert sessions_view.tiles(data, lang=language) == expected_tiles(ui, ui)


@pytest.mark.parametrize("terms_only", [False, True])
def test_legacy_child_calls_keep_their_positional_shape_and_foreign_scalar_protocol(monkeypatch, terms_only):
    context("fr", "fr", opposed=False)
    calls = []
    original = sessions_view.sheet.sale_control

    def control(*args, **kwargs):
        calls.append((len(args), kwargs.copy()))
        return original(*args, **kwargs)

    monkeypatch.setattr(sessions_view.sheet, "sale_control", control)
    kwargs = {"terms_code": "en"} if terms_only else {}
    assert sessions_view.tables(selection(), **kwargs) == expected_tables("fr", "fr", explicit=False)
    assert calls == [(1, {})]
    traces = []

    class Metric:
        def __format__(self, spec):
            traces.append(spec)
            return "opaque metric"

    view = {"summary": {"sessions": 1, "tons": 1, "mining_seconds": 60, "tons_per_hour": Metric()}}
    assert sessions_view.tiles(view, **kwargs) == [("Sessions", "1", ["1 t en 1 min", "opaque metric t/h"])]
    assert traces == [".0f"]
