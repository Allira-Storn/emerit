# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Partager l'écran Stratégie sur Discord : synthèses et cartes, mises en forme pour un salon d'escadron (D153),
alertes et rapport de la semaine (D154).

Deux webhooks, un par sujet (Powerplay, BGS), saisis dans l'écran Réglages et gardés chiffrés (`emerit.vault`).
Un partage part de ton clic, après un aperçu ; « Copier pour Discord » donne le même message sans rien envoyer. Les
alertes et le rapport épinglé partent seuls, si tu les actives (`emerit.alerts` décide quand).

Ce qui part : ce qui est public — états Powerplay et factions relayés par EDDN, estimations tirées des règles (points
à déstabiliser, renforcement utile) — et les cibles de l'escadron (D157), marquées ★ là où elles paraissent, les autres
dans leur section. Ce qui ne part jamais : ta position et tes distances, ton rythme de mérites par heure (tiré de tes
journaux), tes cibles perso, ton nom de commandant.

Mise en forme : un encadré (« embed ») par sujet, coloré par gravité ; les heures en horodatages Discord, que chaque
lecteur voit dans sa langue et son fuseau (`<t:…:R>` : « dans 5 jours ») ; un lien Inara par système ; le tableau
d'influence en police fixe, étroit pour rester lisible sur mobile ; au plus cinq systèmes par section. Les limites de
Discord (titre 256, description 4 096, champ 1 024, 25 champs, 10 encadrés, 6 000 caractères par message) sont
tenues en coupant ce qui dépasse.

Chaque message est composé dans une langue passée de bout en bout (`lang`, une `i18n.Lang`) : ses phrases sont des
gabarits du catalogue, ses nombres, dates, listes et élisions ceux de
cette langue, ses termes du jeu ceux du client de cette langue. Chaque salon a la sienne (`LANGUAGE_META_KEYS`, lue
par `alerts.webhook_language`) : tout ce qui y part, partages, alertes, rapport épinglé,
message d'essai, est dans sa langue ; le réglage personnel « Termes du jeu » n'y entre jamais. Les cartes de Stratégie
arrivent en messages (`msg.Msg`) : chacune se rend ici dans la langue du message, ses chiffres
choisis par leur clé et ses raisons de cible tues par leur sorte, jamais par le mot affiché.
"""

from __future__ import annotations

import copy
import html
import json
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from emerit import contribution, i18n, strategy, terms, tracking
from emerit.i18n import N_, Lang, Nn_, tr
from emerit.msg import Ago, say
from emerit.net import ConfirmedWebhook, HttpClient, HttpError, ManualWebhookRefused, ManualWebhookUnconfirmed
from emerit.powerplay import iso_utc, parse_timestamp

KINDS = ("powerplay", "bgs")  # les sujets de l'écran Stratégie, leurs alertes et leurs rapports
# Public bots and personal reports have separate destinations. Legacy activity remains an explicit
# mixed-report API/CLI route; new personal links never inherit it.
PERSONAL_KINDS = {"powerplay": "activity_powerplay", "bgs": "activity_bgs"}
CURRENT_WEBHOOK_KINDS = (*KINDS, *PERSONAL_KINDS.values())
WEBHOOK_KINDS = (*CURRENT_WEBHOOK_KINDS, "activity")
# adresses des webhooks, chiffrées pour ta session Windows (`emerit.vault`), dans la table meta
WEBHOOK_META_KEYS = {
    "powerplay": "share:webhook:powerplay",
    "bgs": "share:webhook:bgs",
    "activity": "share:webhook:activity",
    "activity_powerplay": "share:webhook:activity_powerplay",
    "activity_bgs": "share:webhook:activity_bgs",
}
# noms affichés des webhooks : `kind_label` les donne dans la langue demandée
KIND_LABELS = {
    "powerplay": "Powerplay",
    "bgs": "BGS",
    "activity": N_("Bilan"),
    "activity_powerplay": N_("Bilan Powerplay"),
    "activity_bgs": N_("Bilan BGS"),
}
DESTINATION_LABELS = {
    "powerplay": N_("Bot Powerplay"),
    "bgs": N_("Bot BGS"),
    "activity_powerplay": N_("Bilan Powerplay"),
    "activity_bgs": N_("Bilan BGS"),
    "activity": N_("Bilan"),
}
# la langue de chaque salon, « fr » ou « en », dans la table meta, en clair : ce n'est pas un secret
LANGUAGE_META_KEYS = {
    "powerplay": "share:language:powerplay",
    "bgs": "share:language:bgs",
    "activity": "share:language:activity",
    "activity_powerplay": "share:language:activity_powerplay",
    "activity_bgs": "share:language:activity_bgs",
}
WEBHOOK_URL = re.compile(
    r"^https://(?:ptb\.|canary\.)?(?:discord|discordapp)\.com/api/webhooks/(\d+)/([\w-]+)(\?thread_id=\d+)?$"
)
KIND_COLORS = {
    "powerplay": 0x534AB7,
    "bgs": 0x1D9E75,
    "activity": 0x3B82C4,
    "activity_powerplay": 0x3B82C4,
    "activity_bgs": 0x3B82C4,
}
ACTIVITY_FOOTER = N_("Emerit · d'après tes journaux")
# qui signe ton rapport personnel : ton nom de commandant, relu dans tes journaux (D160), ou ce texte à sa place
SIGNATURE_META_KEY = "share:activity:signature"
SIGNATURE_MAX = 60
SEVERITY_COLORS = {
    "critique": 0xE24B4A,
    "élevée": 0xEF9F27,
    "moyenne": 0xBA7517,
    "opportunité": 0x639922,
    "info": 0x888780,
}
# le mot d'une gravité dans un message : la clé de la carte reste la sienne, ses mots sont ceux de l'onglet
SEVERITY_LABELS = strategy.SEVERITY_LABELS
SECTION_COLORS = {
    "defend_now": 0xE24B4A,
    "verify_now": 0xEF9F27,
    "attack_now": 0x639922,
    "acquire_now": 0x378ADD,
    "faction_now": 0xEF9F27,
    "faction_later": 0x888780,
}
LIMITS = {"title": 256, "description": 4096, "name": 256, "value": 1024, "fields": 25, "embeds": 10, "total": 6000}
MESSAGE_LIMIT = 2000  # un message texte ordinaire, pour « Copier pour Discord »
# ce qui ne part jamais, reconnu à la clé d'un chiffre et à la sorte d'une raison (`strategy.Metric`,
# `strategy.Reason`), jamais au mot affiché : une « Personal target » ne passerait plus le filtre
PRIVATE_METRICS = frozenset({"effort"})  # ton rythme de mérites par heure, tiré de tes journaux
# une cible perso ne se dit jamais, une cible épinglée non plus ; la ★ dit déjà la cible d'escadron
PRIVATE_REASONS = frozenset({"perso_target", "pinned", "squad_target"})
SQUAD_MARK = "★"
SQUAD_COLOR = 0xF1C40F
TARGET_METRICS = ("margin", "cycle", "recent", "at_tick", "undermine", "reinforce", "useful")
KEY_METRICS = ("margin", "recent", "undermine", "reinforce", "at_tick", "influence", "second", "controller", "useful")
DEFENSE_METRICS = ("margin", "recent", "at_tick", "reinforce")
FOOTER = N_("Emerit · données EDDN, publiques")
AUTO_FOOTER = N_("Emerit · données EDDN, publiques · envoi automatique")
SEVERITY_ORDER = {"critique": 0, "élevée": 1, "moyenne": 2, "opportunité": 3, "info": 4}
# alertes (D154) : pourquoi un message part, et la gravité d'une approche (1 : sous le seuil, 2 : écart faible,
# 3 : la rivale est passée devant)
REASON_LABELS = {"nouvelle": N_("nouvelle alerte"), "aggravation": N_("s'aggrave"), "rappel": N_("rappel")}
WORSE_WORDS = N_("s'aggrave (était {0})")
DEFENSE_LEVELS = {1: "élevée", 2: "critique"}  # la gravité d'une défense, par la clé de sa carte
APPROACH_LEVELS = {1: N_("Se rapproche"), 2: N_("Écart faible"), 3: N_("Passée devant")}
APPROACH_COLORS = {1: SEVERITY_COLORS["moyenne"], 2: SEVERITY_COLORS["élevée"], 3: SEVERITY_COLORS["critique"]}
DETAILED_ALERTS = 9  # encadrés détaillés par message ; au-delà, un dixième les nomme
TICK_ICONS = {0: "▼", 1: "▲", 2: "✖", 3: "▲", 4: "✚", 5: "✚"}
# les termes du jeu des messages composés en français (ceux du client français) ; chaque message prend ceux du
# client de sa langue (`lang.code`), jamais le réglage personnel « Termes du jeu »
TERMS = "fr"
FRENCH = i18n.lang(i18n.SOURCE_LANGUAGE)  # la langue par défaut des petits outils, et de la mémoire des alertes

# --- les phrases des messages, gabarits du catalogue -------------------------------------------------------------
LABEL_VALUE = N_("{0} : {1}")  # « Marge : 12 % », « M.A. Faction Corp. : 2 missions »
NOTHING_URGENT = N_("Rien d'urgent.")
WHAT_TO_DO = N_("Que faire")
WHY = N_("Pourquoi")
LOCAL_BGS_TICK = N_("Tick BGS local")
FACTION_INFLUENCE = N_("Factions · influence (%) / variation au tick (pt infl.)")
LOCAL_TICK = N_("Tick local {0}")
MORE = Nn_("… et {0} autre(s)", "… et {0} autre(s)")
MORE_IN_EMERIT = Nn_("… et {0} autre(s), dans Emerit", "… et {0} autre(s), dans Emerit")
ACQUISITIONS_LINE = N_("Acquisitions en jeu : {0} · acquises si l'avance tient : {1}")
FOCUS_POWERS = N_("Puissances visées : {0}")
SQUAD_TITLE = N_("{0} Cibles de l'escadron ({1})")
FACTION_COUNTS = N_("{0} systèmes · **{1} contrôlés** · {2} conflit(s) en cours ({3}–{4} jours) · {5} en attente")
FACTION_RISKS = N_("Risques de retrait {0} · sources d’expansion possibles {1}")
BGS_URGENT = N_("Urgences BGS ({0})")
BGS_LATER = N_("À consolider, à conquérir ({0})")
DAYS = N_("{0} j")


def channel_lang(kind: str, language: str | None) -> Lang:
    """La langue des messages du salon `kind` : `language`, la sienne, lue par
    `alerts.webhook_language` ; None ou inconnue, celle de l'interface."""
    if kind not in WEBHOOK_KINDS:
        raise ValueError(N_("webhook inconnu : {0}").format(kind))
    return i18n.lang(i18n.normalize(language) or i18n.current())


def destination_label(kind: str, lang: Lang) -> str:
    """Name a settings destination without renaming public message senders."""
    return lang.tr(DESTINATION_LABELS[kind])


def personal_kind(part: str) -> str:
    """Resolve an explicit personal part; never infer it from message prose."""
    if not isinstance(part, str) or part not in PERSONAL_KINDS:
        raise ValueError("Invalid personal report part")
    return PERSONAL_KINDS[part]


def kind_label(kind: str, lang: Lang) -> str:
    """Nom affiché d'un webhook (« Powerplay », « BGS », « Bilan »), dans la langue demandée (la fenêtre passe la
    sienne, `i18n.interface()`)."""
    return lang.tr(KIND_LABELS[kind])


class ShareError(RuntimeError):
    """Partage impossible : webhook absent ou refusé par Discord, mode hors ligne. `template` (un gabarit marqué) et
    `values` permettent à la fenêtre de le dire dans sa langue (`i18n.reason`) ; `str()` reste français."""

    def __init__(self, template: str, *values: object) -> None:
        super().__init__(template.format(*values) if values else template)
        self.template = template
        self.values = values


class ManualSendUnconfirmed(ShareError):
    """Discord may have received a manual send without confirming it."""


class ManualSendReceipt(str):
    """A UI-compatible completion carrying the ID until its consumer receives it."""

    def __new__(cls, message: str, message_id: str) -> ManualSendReceipt:
        value = super().__new__(cls, message)
        value.message_id = message_id
        return value


class MessageGone(ShareError):
    """Le message à réécrire n'existe plus : supprimé dans Discord (le rapport est alors publié de nouveau)."""


# --- adresses des webhooks ---------------------------------------------------------------------------------------


def normalize_webhook(text: str) -> str:
    """Adresse d'un webhook Discord, ramenée à discord.com ; ValueError (`i18n.Refusal`) si ce n'en est pas une."""
    found = WEBHOOK_URL.match((text or "").strip())
    if found is None:
        raise i18n.Refusal(N_("adresse de webhook Discord attendue : https://discord.com/api/webhooks/…"))
    return f"https://discord.com/api/webhooks/{found.group(1)}/{found.group(2)}{found.group(3) or ''}"


def webhook_hint(url: str) -> str:
    """Ce qu'on peut montrer d'un webhook : son numéro, jamais son jeton (dans la langue de la fenêtre)."""
    found = WEBHOOK_URL.match(url or "")
    if not found:
        return "?"
    return tr(N_("webhook n° {0} (fil)") if found.group(3) else N_("webhook n° {0}")).format(found.group(1))


def webhook_identity(url: str) -> str:
    """Numéro du webhook et de son fil : un message publié ailleurs ne se réécrit pas (le rapport repart à neuf)."""
    found = WEBHOOK_URL.match(url or "")
    return f"{found.group(1)}{found.group(3) or ''}" if found else ""


# --- briques ---------------------------------------------------------------------------------------------------------


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _stamp(moment: datetime, style: str) -> str:
    """Horodatage Discord : chaque lecteur le voit dans sa langue et son fuseau (R : relatif, f : date, t : heure)."""
    return f"<t:{int(moment.timestamp())}:{style}>"


def inara_link(name: str) -> str:
    return "https://inara.cz/elite/starsystem/?search=" + urllib.parse.quote(name)


def next_tick(hhmm: str, now: datetime) -> datetime | None:
    """Prochaine occurrence (UTC) d'une heure « 14:20 » de tick BGS."""
    try:
        hours, minutes = (int(part) for part in hhmm.split(":"))
    except ValueError:
        return None
    moment = now.astimezone(UTC).replace(hour=hours, minute=minutes, second=0, microsecond=0)
    return moment if moment > now else moment + timedelta(days=1)


def _public_metrics(card: Mapping[str, Any], lang: Lang) -> list[tuple[str, str, str]]:
    """Les chiffres d'une carte qui peuvent partir : (clé, libellé, valeur), rendus dans la langue du message."""
    out = []
    for key, label, value in card.get("metrics") or []:
        if key not in PRIVATE_METRICS:
            out.append((str(key), say(label, lang), say(value, lang)))
    return out


def _metrics_by_key(card: Mapping[str, Any], lang: Lang) -> dict[str, tuple[str, str]]:
    return {key: (label, value) for key, label, value in _public_metrics(card, lang)}


def _public_reasons(card: Mapping[str, Any], lang: Lang) -> list[str]:
    """Les raisons d'une carte qui peuvent partir, rendues : jamais une raison de cible (sa sorte le dit)."""
    return [
        say(reason.text, lang)
        for reason in (strategy.Reason(*item) for item in card.get("reasons") or [])
        if reason.kind not in PRIVATE_REASONS
    ]


def _squad(view: Mapping[str, Any]) -> set[int]:
    """Les cibles de l'escadron (D157), marquées ★ dans les messages Powerplay."""
    return {int(address) for address in view.get("squad_systems") or []}


def _mark(card: Mapping[str, Any], squad: set[int] | frozenset[int] = frozenset()) -> str:
    """« ★ » devant une cible d'escadron ; rien devant une cible perso ni un autre système."""
    squad_card = card.get("target") == "squad" or int(card.get("address") or 0) in squad
    return f"{SQUAD_MARK} " if squad_card else ""


def _key_line(card: Mapping[str, Any], lang: Lang, limit: int = 2) -> str:
    metrics = _metrics_by_key(card, lang)
    chosen = [f"{metrics[key][0]} {metrics[key][1]}" for key in KEY_METRICS if key in metrics][:limit]
    return " · ".join(chosen)


def _badges(card: Mapping[str, Any], lang: Lang) -> list[str]:
    return [text for text in (say(badge, lang) for badge in card.get("badges") or []) if text]


def _card_title(card: Mapping[str, Any], lang: Lang, squad: set[int] | frozenset[int] = frozenset()) -> str:
    badges = _badges(card, lang)
    return f"{_mark(card, squad)}{card['name']}" + (f" · {', '.join(badges[:2])}" if badges else "")


def _headline(card: Mapping[str, Any], lang: Lang) -> str:
    return say(card.get("headline"), lang)


def _severity(card: Mapping[str, Any], lang: Lang) -> str:
    """Le mot de la gravité d'une carte (« Critique », « Élevée »…)."""
    key = str(card.get("severity") or "")
    return lang.tr(SEVERITY_LABELS[key]) if key in SEVERITY_LABELS else key.capitalize()


def _days(value: float, lang: Lang) -> str:
    return f"{value * 24:.0f} h" if value < 1.5 else lang.tr(DAYS).format(f"{value:.0f}")


def _payload(kind: str, embeds: list[dict[str, Any]], content: str | None = None, *, lang: Lang) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "username": f"Emerit · {kind_label(kind, lang)}",
        "embeds": embeds[: LIMITS["embeds"]],
        "allowed_mentions": {"parse": []},  # jamais de @everyone ni de mention, quoi que contienne un nom
    }
    if content:
        payload["content"] = _clip(content, MESSAGE_LIMIT)  # le texte que montre la notification
    _fit(payload)
    return payload


def _fit(payload: dict[str, Any]) -> None:
    """Tient les limites de Discord : chaque texte à sa taille, et 6 000 caractères au plus pour tout le message, en
    retirant d'abord les derniers champs puis les derniers encadrés."""
    for embed in payload["embeds"]:
        if "title" in embed:
            embed["title"] = _clip(embed["title"], LIMITS["title"])
        if "description" in embed:
            embed["description"] = _clip(embed["description"], LIMITS["description"])
        fields = embed.get("fields") or []
        embed["fields"] = [
            {**f, "name": _clip(f["name"], LIMITS["name"]), "value": _clip(f["value"] or "-", LIMITS["value"])}
            for f in fields[: LIMITS["fields"]]
        ]
        if not embed["fields"]:
            del embed["fields"]
    while _size(payload) > LIMITS["total"]:
        last = payload["embeds"][-1]
        if last.get("fields"):
            last["fields"].pop()
            if not last["fields"]:
                del last["fields"]
        elif len(payload["embeds"]) > 1:
            payload["embeds"].pop()
        else:
            last["description"] = _clip(last.get("description", ""), max(100, len(last.get("description", "")) // 2))


def _size(payload: Mapping[str, Any]) -> int:
    total = 0
    for embed in payload["embeds"]:
        total += len(embed.get("title", "")) + len(embed.get("description", ""))
        total += len((embed.get("footer") or {}).get("text", ""))
        total += sum(len(f["name"]) + len(f["value"]) for f in embed.get("fields") or [])
    return total


def _footer(embed: dict[str, Any], stamp: str | None, text: str) -> None:
    embed["footer"] = {"text": text}
    if stamp:
        embed["timestamp"] = stamp


def _section(view: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    """Les cartes d'une section telles qu'elles peuvent partir : sans celles qui n'existent que parce que tu as ciblé
    leur système, et rangées par gravité, jamais par tes cibles (elles passent devant dans l'onglet)."""
    radius = view.get("radius_ly")
    for section in view.get("sections") or []:
        if section.get("key") == key:
            cards = [card for card in section.get("cards") or [] if not _pinned_only(card, radius)]
            if key == "verify_now":  # la marge restante la plus mince d'abord, comme dans l'onglet
                return sorted(cards, key=lambda c: float(c["margin_cp"]) if c.get("margin_cp") is not None else 1e12)
            return sorted(
                cards,
                key=lambda c: (SEVERITY_ORDER.get(str(c.get("severity")), 9), -float(c.get("priority") or 0.0)),
            )
    return []


def _first_upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def _pinned_only(card: Mapping[str, Any], radius: Any) -> bool:
    """Une carte là seulement parce que tu as ciblé son système : rien à signaler, ou hors de ton rayon d'action."""
    if not card.get("pinned"):
        return False
    if card.get("severity") == "info":
        return True
    distance = card.get("distance_ly")
    return radius is not None and distance is not None and float(distance) > float(radius)


# --- synthèses -------------------------------------------------------------------------------------------------------


def digest(
    view: Mapping[str, Any], kind: str, now: datetime | None = None, *, lang: Lang, per_section: int = 5
) -> dict[str, Any]:
    """Message d'une synthèse du tableau de bord : Powerplay (ta puissance) ou BGS (la faction suivie)."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    if kind == "powerplay":
        embeds = _powerplay_digest(view, per_section, lang)
    elif kind == "bgs":
        embeds = _bgs_digest(view, moment, per_section, lang)
    else:
        raise ValueError(N_("sujet inconnu : {0}").format(kind))
    _footer(embeds[-1], view.get("generated_at"), lang.tr(FOOTER))
    return _payload(kind, embeds, lang=lang)


def _watch_line(view: Mapping[str, Any], lang: Lang) -> str:
    """« **N à défendre** · **M à vérifier sur place** · toute la puissance, déstabilisés sur 24 h : X » : les mots de
    la tuile de l'onglet ; les deux premiers nombres sont les comptes des sections du message (le rayon d'un envoi
    automatique compris), le dernier se compte sur toute la puissance et le dit."""
    summary = view["power_summary"]
    defend = lang.tr(strategy.DEFEND_WORDS).format(len(_section(view, "defend_now")))
    verify = lang.tr(strategy.VERIFY_WORDS).format(len(_section(view, "verify_now")))
    return f"**{defend}** · **{verify}** · {strategy.undermined_text(summary, view.get('window_hours'), lang)}"


def _powerplay_digest(view: Mapping[str, Any], per_section: int, lang: Lang) -> list[dict[str, Any]]:
    cycle = view["cycle"]
    summary = view["power_summary"]
    tick = parse_timestamp(str(cycle["tick_at"]))
    lines = [
        lang.tr(N_("Tick Powerplay {0} · {1}")).format(_stamp(tick, "R"), _stamp(tick, "f")),
        lang.tr(N_("{0} systèmes · {1}")).format(summary["systems"], _watch_line(view, lang)),
        _first_upper(strategy.power_wide_text(summary, lang)),
        lang.tr(ACQUISITIONS_LINE).format(summary["acquisitions"], summary["acquired"]),
    ]
    if view.get("focus_powers"):
        lines.append(lang.tr(FOCUS_POWERS).format(", ".join(view["focus_powers"])))
    header = {
        "title": f"{view['power']} · cycle {cycle['cycle']}",
        "description": "\n".join(lines),
        "color": KIND_COLORS["powerplay"],
    }
    sections, shown = _powerplay_sections(view, per_section, lang)
    squad = _squad_embed(view, shown, lang)
    return [header, *([squad] if squad else []), *sections]


def _powerplay_sections(view: Mapping[str, Any], per_section: int, lang: Lang) -> tuple[list[dict[str, Any]], set[int]]:
    """À défendre, à faire tomber, acquisitions, moyen terme ; et les systèmes qu'ils montrent (une cible d'escadron
    montrée ici y porte sa ★ et ne se répète pas dans sa section)."""
    squad = _squad(view)
    embeds: list[dict[str, Any]] = []
    shown: set[int] = set()
    for key, title in (
        ("defend_now", N_("À défendre avant le tick")),
        ("verify_now", N_("À vérifier sur place")),
        ("attack_now", N_("À faire tomber ce cycle")),
        ("acquire_now", N_("Acquisitions en jeu")),
    ):
        cards = _section(view, key)
        embeds.append(_cards_embed(lang.tr(title), cards, SECTION_COLORS[key], per_section, squad, lang=lang))
        shown |= {int(card["address"]) for card in cards[:per_section]}
    later = [(card, lang.tr(N_("à consolider"))) for card in _section(view, "defend_later")[:3]]
    later += [(card, lang.tr(N_("à préparer"))) for card in _section(view, "attack_later")[:3]]
    if later:
        embeds.append(
            {
                "title": lang.tr(N_("Moyen terme")),
                "description": "\n".join(
                    f"• **{_mark(card, squad)}{card['name']}** ({label}) — {_headline(card, lang)}"
                    for card, label in later
                ),
                "color": 0x888780,
            }
        )
        shown |= {int(card["address"]) for card, _label in later}
    return embeds, shown


def _squad_embed(view: Mapping[str, Any], shown: set[int], lang: Lang) -> dict[str, Any] | None:
    """Les cibles de l'escadron (D157) : l'état de celles qu'aucune autre section ne montre, le nom des autres."""
    targets = list(view.get("report_targets") or [])
    if not targets:
        return None
    rest = [card for card in targets if int(card["address"]) not in shown]
    above = [str(card["name"]) for card in targets if int(card["address"]) in shown]
    embed: dict[str, Any] = {"title": lang.tr(SQUAD_TITLE).format(SQUAD_MARK, len(targets)), "color": SQUAD_COLOR}
    notes = []
    if above:
        names = ", ".join(f"{SQUAD_MARK} {name}" for name in above)
        notes.append(lang.tr(N_("Plus bas, dans leur section : {0}")).format(names))
    if rest:
        embed["fields"] = [_target_field(card, lang) for card in rest[:8]]
        if len(rest) > 8:
            notes.append(lang.ntr(*MORE_IN_EMERIT, len(rest) - 8).format(len(rest) - 8))
    if notes:
        embed["description"] = "\n".join(notes)
    return embed


def _target_field(card: Mapping[str, Any], lang: Lang) -> dict[str, Any]:
    """Une cible d'escadron : ce qui s'y passe et où elle en est depuis le tick (marge, cycle, projection)."""
    metrics = _metrics_by_key(card, lang)
    lines = [_headline(card, lang)]
    lines += [lang.tr(LABEL_VALUE).format(*metrics[key]) for key in TARGET_METRICS if key in metrics][:4]
    lines.append(f"[Inara]({inara_link(str(card['name']))})")
    badges = _badges(card, lang)
    name = f"{SQUAD_MARK} {card['name']}" + (f" · {', '.join(badges[:2])}" if badges else "")
    return {"name": name, "value": "\n".join(lines), "inline": False}


def _cards_embed(
    title: str,
    cards: Sequence[Mapping[str, Any]],
    color: int,
    limit: int,
    squad: set[int] | frozenset[int] = frozenset(),
    *,
    lang: Lang,
) -> dict[str, Any]:
    embed: dict[str, Any] = {"title": f"{title} ({len(cards)})", "color": color}
    if not cards:
        embed["description"] = lang.tr(NOTHING_URGENT)
        return embed
    embed["fields"] = [
        {
            "name": _card_title(card, lang, squad),
            "value": "\n".join(
                part
                for part in (
                    _headline(card, lang),
                    _key_line(card, lang),
                    f"[Inara]({inara_link(str(card['name']))})",
                )
                if part
            ),
            "inline": False,
        }
        for card in cards[:limit]
    ]
    if len(cards) > limit:
        embed["description"] = lang.tr(N_("Les {0} premiers sur {1}, du plus pressant au moins pressant.")).format(
            limit, len(cards)
        )
    return embed


def _identity_words(summary: Mapping[str, Any], lang: Lang) -> list[str]:
    """L'allégeance et le gouvernement de la faction suivie, dans les termes du client de la langue du message."""
    return [
        label
        for label in (
            summary.get("allegiance") and terms.term("allegiance", summary["allegiance"], lang.code),
            summary.get("government") and terms.term("government", summary["government"], lang.code),
        )
        if label
    ]


def _faction_lines(summary: Mapping[str, Any], lang: Lang) -> list[str]:
    if summary.get("controlled_only"):
        count = summary["controlled"]
        if not count:
            return [lang.tr(N_("Aucun système connu sous le contrôle de cette faction.")), ""]
        systems = lang.ntr(*Nn_("{0} système contrôlé", "{0} systèmes contrôlés"), count).format(count)
        won, lost = summary["days_won"], summary["days_lost"]
        conflicts = lang.tr(N_("Conflits en cours : {0} ({1}–{2} jours) · en attente : {3}")).format(
            summary["conflicts"],
            won if won is not None else lang.num(None),
            lost if lost is not None else lang.num(None),
            summary["pending_conflicts"],
        )
        return [
            f"**{systems}** · {conflicts}",
            lang.tr(N_("Sources d’expansion possibles {0}")).format(summary["expansion_sources"]),
        ]
    return [
        lang.tr(FACTION_COUNTS).format(
            summary.get("present", 0),
            summary.get("controlled", 0),
            summary.get("conflicts", 0),
            summary.get("days_won", 0) if summary.get("days_won", 0) is not None else lang.num(None),
            summary.get("days_lost", 0) if summary.get("days_lost", 0) is not None else lang.num(None),
            summary.get("pending_conflicts", 0),
        ),
        lang.tr(FACTION_RISKS).format(summary.get("retreat_risk", 0), summary.get("expansion_sources", 0)),
    ]


def _bgs_digest(view: Mapping[str, Any], now: datetime, per_section: int, lang: Lang) -> list[dict[str, Any]]:
    summary = view.get("faction_summary") or {}
    faction = str(summary.get("faction") or view.get("faction") or "Faction")
    who = _identity_words(summary, lang)
    lines = [line for line in _faction_lines(summary, lang) if line]
    if (summary.get("history_days") or 0) < 2 and (not summary.get("controlled_only") or summary["controlled"]):
        lines.append(
            lang.tr(N_("Historique d'influence en cours de constitution : les variations restent partielles."))
        )
    embeds: list[dict[str, Any]] = [
        {
            "title": faction + (f" · {', '.join(who)}" if who else ""),
            "description": "\n".join(lines),
            "color": KIND_COLORS["bgs"],
        }
    ]
    urgent = _section(view, "faction_now")
    embed: dict[str, Any] = {"title": lang.tr(BGS_URGENT).format(len(urgent)), "color": SECTION_COLORS["faction_now"]}
    if urgent:
        embed["fields"] = [_bgs_field(card, now, lang) for card in urgent[:per_section]]
    else:
        embed["description"] = lang.tr(NOTHING_URGENT)
    embeds.append(embed)
    later = _section(view, "faction_later")
    if later:
        embeds.append(
            {
                "title": lang.tr(N_("À consolider ({0})") if summary.get("controlled_only") else BGS_LATER).format(
                    len(later)
                ),
                "description": "\n".join(
                    f"• **{card['name']}** — {_headline(card, lang)}{_tick_note(card, now, lang)}"
                    for card in later[: per_section + 3]
                ),
                "color": SECTION_COLORS["faction_later"],
            }
        )
    cited = {str(card["name"]): card for card in [*urgent, *later] if card.get("bgs_tick")}
    embeds.append(
        ticks_embed(
            [(name, str(card["bgs_tick"]), card.get("bgs_tick_margin")) for name, card in cited.items()],
            now,
            what=lang.tr(N_("des systèmes cités")),
            lang=lang,
        )
    )
    return embeds


def _bgs_field(card: Mapping[str, Any], now: datetime, lang: Lang) -> dict[str, Any]:
    parts = [_headline(card, lang), _key_line(card, lang)]
    tick = tick_text(card.get("bgs_tick"), card.get("bgs_tick_margin"), now, lang)
    if tick:
        parts.append(lang.tr(LOCAL_TICK).format(tick))
    reasons = _public_reasons(card, lang)
    if reasons:
        parts.append(_clip(reasons[0], 300))
    parts.append(f"[Inara]({inara_link(str(card['name']))})")
    return {"name": _card_title(card, lang), "value": "\n".join(p for p in parts if p), "inline": False}


# --- une carte, avec la fiche de son système -----------------------------------------------------------------------


def card_kind(card: Mapping[str, Any]) -> str:
    """Webhook d'une carte : BGS pour la faction suivie, Powerplay pour le reste (défense, attaque, acquisition)."""
    return "bgs" if card.get("kind") == "bgs" else "powerplay"


def card_message(
    card: Mapping[str, Any], detail: Mapping[str, Any] | None = None, now: datetime | None = None, *, lang: Lang
) -> dict[str, Any]:
    """Message d'une carte : ce qui se passe, ses chiffres, pourquoi, que faire ; pour une carte BGS, le tableau
    d'influence du système et l'heure de son tick local."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    kind = card_kind(card)
    badges = _badges(card, lang)
    embed: dict[str, Any] = {
        "title": f"{_mark(card)}{card['name']} · {_headline(card, lang)}",
        "url": inara_link(str(card["name"])),
        "color": SEVERITY_COLORS.get(str(card.get("severity")), KIND_COLORS[kind]),
        "description": f"**{_severity(card, lang)}** · " + " · ".join(badges),
    }
    # l'avertissement de la faction suivie (décision 6) voyage avec la carte, entier
    for warning in strategy.card_warnings(card, lang):
        embed["description"] += f"\n{warning}"
    fields = [{"name": label, "value": value, "inline": True} for _key, label, value in _public_metrics(card, lang)[:6]]
    if kind == "bgs" and detail is not None and detail.get("factions"):
        fields.append(
            {
                "name": lang.tr(FACTION_INFLUENCE),
                "value": influence_table(detail["factions"], lang=lang),
                "inline": False,
            }
        )
    tick = tick_text(card.get("bgs_tick"), card.get("bgs_tick_margin"), moment, lang)
    if tick:
        fields.append({"name": lang.tr(LOCAL_BGS_TICK), "value": tick, "inline": True})
    reasons = _public_reasons(card, lang)
    if reasons:
        fields.append({"name": lang.tr(WHY), "value": "\n".join(f"• {r}" for r in reasons[:5]), "inline": False})
    actions = [say(a, lang) for a in strategy.public_actions(card)]
    if actions:
        fields.append({"name": lang.tr(WHAT_TO_DO), "value": "\n".join(f"• {a}" for a in actions[:3]), "inline": False})
    embed["fields"] = fields
    _footer(embed, card.get("observed_at"), lang.tr(FOOTER))
    return _payload(kind, [embed], lang=lang)


def influence_table(factions: Sequence[Mapping[str, Any]], rows: int = 6, *, lang: Lang = FRENCH) -> str:
    """Tableau d'influence en police fixe, étroit pour rester lisible sur mobile : nom, allégeance, influence, dernier
    tick. La faction suivie est marquée d'une flèche. Le séparateur décimal et l'abréviation de l'allégeance sont ceux
    de la langue du message ; les colonnes gardent leur largeur."""
    shown = sorted(factions, key=lambda f: -(f.get("influence") or 0.0))[:rows]
    lines = []
    for entry in shown:
        name = _clip(str(entry["faction"]), 22)
        mark = "›" if entry.get("followed") else " "
        allegiance = terms.term("allegiance", entry.get("allegiance"), lang.code, short=True)
        influence = f"{(entry.get('influence') or 0.0) * 100:4.1f}%"
        if lang.source:
            influence = influence.replace(".", ",")
        delta = entry.get("delta_tick")
        if delta is None:
            change = "-"
        elif abs(delta) < 0.0005:
            change = lang.decimal(0.0)
        else:
            change = lang.decimal(delta * 100, signed=True)
        lines.append(f"{mark}{name:<22} {allegiance:<5} {influence:>6} {change:>5}")
    return "```\n" + "\n".join(lines) + "\n```"


def hello_message(kind: str, *, lang: Lang) -> dict[str, Any]:
    """Message d'essai d'un webhook, envoyé depuis l'écran Réglages."""
    embed = {
        "title": lang.tr(N_("Emerit est relié à ce salon ({0})")).format(kind_label(kind, lang)),
        "description": lang.tr(
            N_("Tes rapports personnels de l'écran Bilan arriveront ici, à la demande.")
            if kind == "activity" or kind in PERSONAL_KINDS.values()
            else N_(
                "Les partages de l'écran Stratégie arriveront ici, à la demande ; les alertes et le rapport de la"
                " semaine aussi, s'ils sont activés dans les réglages d'Emerit."
            )
        ),
        "color": KIND_COLORS[kind],
    }
    _footer(embed, None, lang.tr(FOOTER))
    return _payload(kind, [embed], lang=lang)


# --- alertes (D154) --------------------------------------------------------------------------------------------


def defense_alert(
    alerts: Sequence[Mapping[str, Any]], view: Mapping[str, Any], now: datetime | None = None, *, lang: Lang
) -> dict[str, Any]:
    """Alerte Powerplay : les systèmes de ta puissance à défendre avant le tick, un encadré chacun, du plus grave au
    moins grave. Chaque alerte est une carte de la section « À défendre », avec `reason` (nouvelle, aggravation,
    rappel) et `previous`, le niveau du dernier envoi. Le texte du message, que montre la notification, les nomme."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    tick = parse_timestamp(str(view["cycle"]["tick_at"]))
    squad = _squad(view)
    names = [f"{_mark(alert, squad)}{alert['name']}" for alert in alerts]
    reminder = all(a.get("reason") == "rappel" for a in alerts)
    head = lang.tr(N_("⏰ **Toujours à défendre**") if reminder else N_("🚨 **À défendre**"))
    content = lang.tr(N_("{0} avant le tick {1} : {2}")).format(head, _stamp(tick, "R"), lang.names(names))
    embeds = [_defense_embed(alert, squad, lang) for alert in alerts[:DETAILED_ALERTS]]
    if len(alerts) > DETAILED_ALERTS:
        extra = len(alerts) - DETAILED_ALERTS
        embeds.append(
            {
                "title": lang.ntr(*Nn_("Et {0} autre(s)", "Et {0} autre(s)"), extra).format(extra),
                "description": ", ".join(names[DETAILED_ALERTS:]),
                "color": SECTION_COLORS["defend_now"],
            }
        )
    _footer(embeds[-1], iso_utc(moment), lang.tr(AUTO_FOOTER))
    return _payload("powerplay", embeds, content, lang=lang)


def _reason(alert: Mapping[str, Any], level_label: Any, lang: Lang) -> str:
    """Pourquoi l'alerte part : « nouvelle alerte », « rappel », « s'aggrave (était élevée) » ; `level_label` donne le
    mot d'un niveau d'avant."""
    reason = str(alert.get("reason") or "")
    if reason == "aggravation" and alert.get("previous"):
        return lang.tr(WORSE_WORDS).format(level_label(int(alert["previous"])).lower())
    return lang.tr(REASON_LABELS[reason]) if reason in REASON_LABELS else ""


def _defense_level(level: int, lang: Lang) -> str:
    key = DEFENSE_LEVELS.get(level)
    return lang.tr(SEVERITY_LABELS[key]) if key in SEVERITY_LABELS else "?"


def _approach_level(level: int, lang: Lang) -> str:
    return lang.tr(APPROACH_LEVELS[level]) if level in APPROACH_LEVELS else "?"


def _defense_embed(card: Mapping[str, Any], squad: set[int] | frozenset[int], lang: Lang) -> dict[str, Any]:
    severity = str(card.get("severity") or "")
    badges = _badges(card, lang)
    tag = _reason(card, lambda level: _defense_level(level, lang), lang)
    metrics = _metrics_by_key(card, lang)
    lines = [f"**{_severity(card, lang)}** · " + " · ".join(badges) + (f" · {tag}" if tag else "")]
    lines += [lang.tr(LABEL_VALUE).format(*metrics[key]) for key in DEFENSE_METRICS if key in metrics]
    embed: dict[str, Any] = {
        "title": f"{_mark(card, squad)}{card['name']} · {_headline(card, lang)}",
        "url": inara_link(str(card["name"])),
        "color": SEVERITY_COLORS.get(severity, KIND_COLORS["powerplay"]),
        "description": "\n".join(lines),
    }
    actions = [say(action, lang) for action in strategy.public_actions(card)][:2]
    if actions:
        embed["fields"] = [
            {"name": lang.tr(WHAT_TO_DO), "value": "\n".join(f"• {a}" for a in actions), "inline": False}
        ]
    return embed


def _conflict_embed(alert: Mapping[str, Any], now: datetime, lang: Lang) -> dict[str, Any]:
    """Render only the conflict's public whitelist, not the source strategy card."""
    faction, rival = _clip(str(alert["faction"]), 160), _clip(str(alert["rival"]), 160)
    war = alert.get("war_type")
    kind = terms.term("war_type", war, lang.code) if war else lang.tr(strategy.CONFLICT_WORDS)
    phase = say(strategy._conflict_status(alert.get("status") == "active"), lang)
    severity = str(alert["severity"])
    lines = [
        f"**{lang.tr(SEVERITY_LABELS[severity])}** · {kind} · {phase}",
        lang.tr(N_("{0} contre {1}")).format(faction, rival),
        lang.tr(N_("Jours gagnés : {0} {1} · {2} {3}")).format(
            faction, lang.num(alert.get("won_days")), rival, lang.num(alert.get("lost_days"))
        ),
    ]
    try:
        observed = parse_timestamp(alert["observed_at"]) if type(alert.get("observed_at")) is str else None
    except (ValueError, TypeError, OverflowError):
        observed = None
    if observed is not None:
        age = (now - observed).total_seconds() / 3600
        lines.append(
            lang.tr(N_("Relevé du conflit : {0} ({1})")).format(
                lang.date(observed) + f" {observed:%H:%M:%S} UTC", say(Ago(age), lang)
            )
        )
    else:
        lines.append(lang.tr(N_("Relevé du conflit : date inconnue.")))
    if alert.get("phase_advanced") is True:
        lines.append(lang.tr(N_("Conflit maintenant en cours.")))
    if alert.get("severity_increased") is True:
        lines.append(lang.tr(N_("Gravité accrue depuis la dernière alerte.")))
    if alert.get("reason") in REASON_LABELS and not (alert.get("phase_advanced") or alert.get("severity_increased")):
        lines.append(lang.tr(REASON_LABELS[alert["reason"]]))
    if type(alert.get("stake")) is str and alert["stake"]:
        lines.append(lang.tr(strategy.STAKE_WORDS).format(faction, _clip(alert["stake"], 160)))
    if type(alert.get("rival_stake")) is str and alert["rival_stake"]:
        lines.append(lang.tr(strategy.THEIR_STAKE_WORDS).format(_clip(alert["rival_stake"], 160)))
    return {
        "title": lang.tr(N_("Conflits BGS")) + " · " + _clip(str(alert["name"]), 160),
        "description": "\n".join(lines),
        "url": inara_link(str(alert["name"])),
        "color": SEVERITY_COLORS[severity],
    }


def _complete_embeds(actual: Sequence[Mapping[str, Any]], expected: Sequence[Mapping[str, Any]]) -> bool:
    """Check that Discord fitting retained every admitted embed and field."""
    return len(actual) == len(expected) and all(
        received.get("title") == _clip(original.get("title", ""), LIMITS["title"])
        and received.get("description", "") == _clip(original.get("description", ""), LIMITS["description"])
        and (received.get("fields") or [])
        == [
            {
                **field,
                "name": _clip(field["name"], LIMITS["name"]),
                "value": _clip(field["value"] or "-", LIMITS["value"]),
            }
            for field in (original.get("fields") or [])[: LIMITS["fields"]]
        ]
        for received, original in zip(actual, expected, strict=True)
    )


def bgs_alert(alerts: Sequence[Mapping[str, Any]], now: datetime, *, lang: Lang) -> dict[str, Any]:
    """Keep approach-only bytes and make both enabled families visible in one payload."""
    conflicts = [alert for alert in alerts if alert.get("category") == "conflict"]
    approaches = [alert for alert in alerts if alert.get("category") != "conflict"]
    if not conflicts:
        return approach_alert(approaches, now, lang=lang)
    groups = approach_groups(approaches)
    units: list[tuple[str, int, dict[str, Any]]] = []
    for index in range(max(len(conflicts), len(groups))):
        if index < len(conflicts):
            units.append(("conflict", 1, _conflict_embed(conflicts[index], now, lang)))
        if index < len(groups):
            units.append(("approach", len(groups[index]), _approach_embed(groups[index], now, lang)))
    content = "⚠️ **BGS** · " + lang.names(list(dict.fromkeys(_clip(str(a["name"]), 160) for a in alerts)))
    keep = min(DETAILED_ALERTS, len(units))
    while True:
        shown = units[:keep]
        omitted = units[keep:]
        embeds = []
        if omitted:
            counts = {
                family: sum(count for kind, count, _ in omitted if kind == family)
                for family in ("approach", "conflict")
            }
            embeds.append(
                {
                    "title": "BGS",
                    "description": lang.tr(N_("Autres alertes — rapprochements : {0} ; conflits : {1}.")).format(
                        lang.num(counts["approach"]), lang.num(counts["conflict"])
                    ),
                    "color": KIND_COLORS["bgs"],
                }
            )
        embeds.extend(copy.deepcopy(embed) for _, _, embed in shown)
        _footer(embeds[0], iso_utc(now), lang.tr(AUTO_FOOTER))
        payload = _payload("bgs", copy.deepcopy(embeds), content, lang=lang)
        if _complete_embeds(payload["embeds"], embeds) or keep == 0:
            return payload
        keep -= 1


def approach_alert(alerts: Sequence[Mapping[str, Any]], now: datetime | None = None, *, lang: Lang) -> dict[str, Any]:
    """Alerte BGS : des rivales qui se rapprochent de la faction suivie (`strategy.approaches`), regroupées par
    système : un encadré par système, avec ses rivales, le tableau d'influence et son tick local. Le texte du message,
    que montre la notification, résume."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    faction = str(alerts[0]["faction"])
    groups = approach_groups(alerts)
    if len(groups) == 1:
        content = lang.tr(N_("⚠️ **BGS** · {0} : {1}")).format(groups[0][0]["name"], _approach_summary(groups[0], lang))
    else:
        content = lang.tr(N_("⚠️ **BGS** · des rivales se rapprochent de {0} : {1}")).format(
            faction, lang.names([g[0]["name"] for g in groups])
        )
    keep = min(DETAILED_ALERTS, len(groups))
    while True:
        embeds = [_approach_embed(group, moment, lang) for group in groups[:keep]]
        if keep < len(groups):
            extra = len(groups) - keep
            embeds.append(
                {
                    "title": lang.ntr(*Nn_("Et {0} autre système", "Et {0} autres systèmes"), extra).format(extra),
                    "description": _clip(", ".join(str(g[0]["name"]) for g in groups[keep:]), LIMITS["description"]),
                    "color": SECTION_COLORS["faction_now"],
                }
            )
        _footer(embeds[-1], iso_utc(moment), lang.tr(AUTO_FOOTER))
        payload = _payload("bgs", copy.deepcopy(embeds), content, lang=lang)
        if _complete_embeds(payload["embeds"], embeds) or keep == 0:
            return payload
        keep -= 1


def approach_groups(alerts: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    """Les approches par système, le plus grave d'abord ; dans un système, les rivales les plus proches d'abord."""
    systems: dict[int, list[Mapping[str, Any]]] = {}
    for alert in alerts:
        systems.setdefault(int(alert["address"]), []).append(alert)
    groups = [sorted(group, key=lambda a: (-int(a["level"]), float(a["gap"]))) for group in systems.values()]
    return sorted(groups, key=lambda g: (-max(int(a["level"]) for a in g), float(g[0]["gap"]), str(g[0]["name"])))


def _gap(value: float, lang: Lang) -> str:
    """Signed influence gap of the followed faction."""
    return lang.pts(value, True)


def _where(gap: float, lang: Lang) -> str:
    """Où en est une rivale : « à 4,6 pts », « passée devant de 2,0 pts »."""
    if gap <= 0:
        return lang.tr(N_("passée devant de {0}")).format(lang.pts(-gap))
    return lang.tr(N_("à {0}")).format(lang.pts(gap))


def approach_line(alert: Mapping[str, Any], lang: Lang = FRENCH, *, short: bool = False) -> str:
    """« Kapod Empire Consulate à 4,6 pts (écart +11,7 → +4,6 pts en 2 j) » : une approche en une ligne ; `short` :
    sans la parenthèse (le titre d'une alerte)."""
    gap = float(alert["gap"])
    where = _where(gap, lang)
    if short:
        return f"{alert['rival']} {where}"
    before, days = _gap(float(alert["gap_before"]), lang), _days(float(alert["days"]), lang)
    return lang.tr(N_("{0} {1} (écart {2} → {3} en {4})")).format(alert["rival"], where, before, _gap(gap, lang), days)


def _approach_summary(group: Sequence[Mapping[str, Any]], lang: Lang) -> str:
    faction = str(group[0]["faction"])
    if len(group) == 1:
        alert = group[0]
        if float(alert["gap"]) <= 0:
            return lang.tr(N_("{0} passe devant {1} ({2})")).format(
                alert["rival"], faction, lang.pts(-float(alert["gap"]))
            )
        return lang.tr(N_("{0} à {1} de {2}, et elle se rapproche")).format(
            alert["rival"], lang.pts(float(alert["gap"])), faction
        )
    ahead = sum(1 for alert in group if float(alert["gap"]) <= 0)
    near = len(group) - ahead
    parts = []
    if ahead:
        parts.append(
            lang.ntr(*Nn_("{0} rivale passée devant {1}", "{0} rivales passées devant {1}"), ahead).format(
                ahead, faction
            )
        )
    if near:
        if ahead:
            parts.append(lang.ntr(*Nn_("{0} qui se rapproche", "{0} qui se rapprochent"), near).format(near))
        else:
            parts.append(
                lang.ntr(*Nn_("{0} qui se rapproche de {1}", "{0} qui se rapprochent de {1}"), near).format(
                    near, faction
                )
            )
    return ", ".join(parts)


def _approach_embed(group: Sequence[Mapping[str, Any]], now: datetime, lang: Lang) -> dict[str, Any]:
    first = group[0]
    level = max(int(alert["level"]) for alert in group)
    faction = str(first["faction"])
    days = _days(float(first["days"]), lang)
    status = lang.tr(N_("contrôle")) if first.get("controlling") else lang.ordinal(int(first.get("rank") or 0))
    reasons = {str(alert.get("reason") or "") for alert in group}
    worse = next((alert for alert in group if alert.get("reason") == "aggravation"), None)
    if worse is not None:
        tag = _reason(worse, lambda previous: _approach_level(previous, lang), lang)
    else:
        found = next((r for r in ("nouvelle", "rappel") if r in reasons), "")
        tag = lang.tr(REASON_LABELS[found]) if found else ""
    change = first.get("change")
    head = f"{faction} {lang.pct(first['influence'])} ({status})"
    if change is not None:
        head += lang.tr(N_(", {0} en {1}")).format(_gap(float(change), lang), days)
    lines = [f"**{_approach_level(level, lang)}**" + (f" · {tag}" if tag else ""), head]
    forecasts = [alert.get("conflict") if alert.get("controlling") else None for alert in group]
    shared = all(kind == forecasts[0] for kind in forecasts)
    for alert, forecast in zip(group[:6], forecasts, strict=False):
        gap = float(alert["gap"])
        moved = alert.get("rival_change")
        line = f"• {say(alert['rival_label'], lang)} {lang.pct(alert['rival_influence'])}"
        if moved is not None:
            if abs(float(moved)) < 0.0005:
                line += lang.tr(N_(" (stable)"))
            else:
                line += lang.tr(N_(" ({0} en {1})")).format(_gap(float(moved), lang), days)
        line += lang.tr(N_(" : {0}")).format(_where(gap, lang))
        if alert.get("eta_days"):
            line += lang.tr(N_(", à égalité dans ≈ {0} au même rythme")).format(_days(float(alert["eta_days"]), lang))
        if forecast and not shared:
            line += lang.tr(N_(" · conflit possible : {0}")).format(say(strategy.conflict_msg(forecast), lang))
        lines.append(line)
    if len(group) > 6:
        extra = len(group) - 6
        lines.append(lang.ntr(*Nn_("• et {0} autre(s)", "• et {0} autre(s)"), extra).format(extra))
    if shared and forecasts[0]:
        kind = say(strategy.conflict_msg(forecasts[0]), lang)
        lines.append(lang.tr(N_("À égalité, conflit possible pour le contrôle : {0}.")).format(kind))
    fields: list[dict[str, Any]] = []
    if first.get("factions"):
        fields.append(
            {
                "name": lang.tr(FACTION_INFLUENCE),
                "value": influence_table(first["factions"], rows=8, lang=lang),
                "inline": False,
            }
        )
    tick = tick_text(first.get("bgs_tick"), first.get("bgs_tick_margin"), now, lang)
    if tick:
        fields.append({"name": lang.tr(LOCAL_BGS_TICK), "value": tick, "inline": True})
    fields.append(
        {
            "name": lang.tr(WHAT_TO_DO),
            "value": lang.tr(
                N_(
                    "• Aider {0} ici avant le tick local : ses missions, le commerce rentable et les données"
                    " d'exploration à ses stations, ses primes.\n• Jamais de missions échouées ni de meurtres de ses"
                    " vaisseaux."
                )
            ).format(faction),
            "inline": False,
        }
    )
    title = (
        f"{first['name']} · " + approach_line(first, lang, short=True)
        if len(group) == 1
        else f"{first['name']} · {_approach_summary(group, lang)}"
    )
    return {
        "title": title,
        "url": inara_link(str(first["name"])),
        "color": APPROACH_COLORS.get(level, SEVERITY_COLORS["moyenne"]),
        "description": "\n".join(lines),
        "fields": fields,
    }


# --- rapport de la semaine (D154) --------------------------------------------------------------------------------


def _week(view: Mapping[str, Any]) -> tuple[datetime, datetime]:
    cycle = view["cycle"]
    return parse_timestamp(str(cycle["started_at"])), parse_timestamp(str(cycle["tick_at"]))


def powerplay_report(
    view: Mapping[str, Any],
    tick_rows: Sequence[Mapping[str, Any]] = (),
    now: datetime | None = None,
    *,
    lang: Lang,
    every_hours: int = 3,
    per_section: int = 5,
) -> dict[str, Any]:
    """Rapport Powerplay de la semaine, fait pour être épinglé et réécrit : territoire, bilan du cycle, ce qui
    changerait au tick si rien ne bouge, à défendre, à faire tomber, acquisitions, moyen terme."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    cycle = view["cycle"]
    summary = view["power_summary"]
    start, tick = _week(view)
    states = summary.get("by_state") or {}
    lines = [
        lang.tr(N_("Semaine du {0} au {1} · tick Powerplay {2} ({3})")).format(
            lang.day_month(start), lang.day_month(tick), _stamp(tick, "R"), _stamp(tick, "f")
        ),
        lang.tr(N_("Mis à jour {0}, puis toutes les {1} h")).format(_stamp(moment, "R"), every_hours),
        lang.tr(
            N_("Territoire : {0} systèmes ({1} Défendus, {2} Consolidés, {3} Exploités), {4} relevés depuis le tick")
        ).format(
            lang.num(summary["systems"]),
            states.get("Stronghold", 0),
            states.get("Fortified", 0),
            states.get("Exploited", 0),
            lang.num(summary["observed"]),
        ),
        lang.tr(N_("Depuis le tick : {0}")).format(strategy.totals_text(summary, lang)),
        _watch_line(view, lang),
        _first_upper(strategy.power_wide_text(summary, lang)),
        lang.tr(ACQUISITIONS_LINE).format(summary["acquisitions"], summary["acquired"]),
    ]
    if view.get("focus_powers"):
        lines.append(lang.tr(FOCUS_POWERS).format(", ".join(view["focus_powers"])))
    embeds: list[dict[str, Any]] = [
        {
            "title": lang.tr(N_("📌 {0} · rapport du cycle {1}")).format(view["power"], cycle["cycle"]),
            "description": "\n".join(lines),
            "color": KIND_COLORS["powerplay"],
        },
        {
            "title": lang.tr(N_("Au tick, si rien ne change")),
            "description": _tick_lines(tick_rows, str(view["power"]), _squad(view), lang=lang),
            "color": 0x888780,
        },
    ]
    sections, shown = _powerplay_sections(view, per_section, lang)
    squad = _squad_embed(view, shown, lang)
    embeds += [*([squad] if squad else []), *sections]
    _footer(embeds[-1], iso_utc(moment), lang.tr(AUTO_FOOTER))
    return _payload("powerplay", embeds, lang=lang)


def _state_key(row: Mapping[str, Any]) -> str | None:
    """La clé de l'état Powerplay d'une ligne « Au tick » ; une ligne d'avant ce champ la retrouve par son mot."""
    return row.get("state_key") or terms.canonical("pp_state", row.get("state"))


def _tick_lines(
    rows: Sequence[Mapping[str, Any]],
    power: str,
    squad: set[int] | frozenset[int] = frozenset(),
    limit: int = 10,
    *,
    lang: Lang,
) -> str:
    """Les changements d'état projetés au tick : ▼ un des tiens descend, ▲ monte, ✖ un adverse tombe, ✚ acquis. L'état
    d'un adverse dit sa puissance avec l'élision (« Consolidé d'Aisling Duval », C1) ; une acquisition ne dit que qui
    l'emporte (C2 : « (? d'inoccupé) » ne disait rien). Tout se lit des clés de la ligne (`alerts.tick_rows`)."""
    lines = []
    for row in rows[:limit]:
        icon = TICK_ICONS.get(int(row.get("order", 9)), "•")
        state = _state_key(row)
        if row.get("power") and row.get("power") == power:
            who = f" ({terms.term('pp_state', state, lang.code)})"
        elif row.get("power") and state and state != "Unoccupied":
            who = lang.tr(N_(" ({0} {1})")).format(terms.term("pp_state", state, lang.code), lang.of(str(row["power"])))
        else:
            who = ""
        change = say(strategy.change_msg(row), lang)
        lines.append(f"{icon} **{_mark(row, squad)}{row['name']}**{who} {change}")
    if len(rows) > limit:
        extra = len(rows) - limit
        lines.append(lang.ntr(*MORE, extra).format(extra))
    return "\n".join(lines) or lang.tr(N_("Aucun changement d'état projeté."))


def bgs_report(
    view: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]] = (),
    approaches: Sequence[Mapping[str, Any]] = (),
    now: datetime | None = None,
    *,
    lang: Lang,
    every_hours: int = 6,
    per_section: int = 5,
    table_rows: int = 15,
) -> dict[str, Any]:
    """Rapport BGS de la semaine pour la faction suivie : ses chiffres, le tableau de ses systèmes (contrôles les plus
    minces d'abord), les rivales qui se rapprochent, ses urgences, ce qui est à consolider ou à conquérir."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    summary = view.get("faction_summary") or {}
    faction = str(summary.get("faction") or view.get("faction") or "Faction")
    start, tick = _week(view)
    who = _identity_words(summary, lang)
    counts, risks = _faction_lines(summary, lang)
    if summary.get("mean_influence"):
        risks += lang.tr(N_(" · influence moyenne {0}")).format(lang.pct(summary["mean_influence"]))
    lines = [
        lang.tr(N_("Semaine du {0} au {1} · mis à jour {2}, puis toutes les {3} h")).format(
            lang.day_month(start), lang.day_month(tick), _stamp(moment, "R"), every_hours
        ),
        counts,
        *([risks] if risks else []),
    ]
    embeds: list[dict[str, Any]] = [
        {
            "title": lang.tr(N_("📌 {0} · rapport de la semaine")).format(faction)
            + (f" · {', '.join(who)}" if who else ""),
            "description": "\n".join(lines),
            "color": KIND_COLORS["bgs"],
        }
    ]
    if rows:
        if len(rows) > table_rows:
            shown = lang.tr(N_(" (les {0} premiers sur {1})")).format(table_rows, len(rows))
        else:
            shown = f" ({len(rows)})"
        embeds.append(
            {
                "title": lang.tr(N_("Ses systèmes")) + shown,
                "description": faction_table(rows, table_rows, lang=lang) + lang.tr(TABLE_LEGEND),
                "color": KIND_COLORS["bgs"],
            }
        )
        embeds.append(
            ticks_embed(
                [(str(row["name"]), str(row["tick"][0]), row["tick"][1]) for row in rows if row.get("tick")],
                moment,
                total=len(rows),
                lang=lang,
            )
        )
    groups = approach_groups(approaches)
    near: dict[str, Any] = {
        "title": lang.tr(N_("Rivales qui se rapprochent ({0})")).format(len(approaches)),
        "color": SECTION_COLORS["faction_now"] if approaches else 0x888780,
    }
    if groups:
        near["fields"] = [
            {
                "name": f"{group[0]['name']} · {_approach_summary(group, lang)}",
                "value": _tick_line(group[0], moment, lang)
                + "\n".join(f"• {approach_line(alert, lang)}" for alert in group[:5])
                + (
                    "\n"
                    + lang.ntr(*Nn_("• et {0} autre(s)", "• et {0} autre(s)"), len(group) - 5).format(len(group) - 5)
                    if len(group) > 5
                    else ""
                ),
                "inline": False,
            }
            for group in groups[:per_section]
        ]
        if len(groups) > per_section:
            near["description"] = lang.tr(N_("Les {0} systèmes les plus menacés sur {1}.")).format(
                per_section, len(groups)
            )
    else:
        near["description"] = lang.tr(N_("Aucune rivale ne se rapproche en tendance."))
    embeds.append(near)
    urgent = _section(view, "faction_now")
    embed: dict[str, Any] = {"title": lang.tr(BGS_URGENT).format(len(urgent)), "color": SECTION_COLORS["faction_now"]}
    if urgent:
        embed["fields"] = [_bgs_field(card, moment, lang) for card in urgent[:per_section]]
    else:
        embed["description"] = lang.tr(NOTHING_URGENT)
    embeds.append(embed)
    later = _section(view, "faction_later")
    if later:
        embeds.append(
            {
                "title": lang.tr(N_("À consolider ({0})") if summary.get("controlled_only") else BGS_LATER).format(
                    len(later)
                ),
                "description": "\n".join(
                    f"• **{card['name']}** — {_headline(card, lang)}{_tick_note(card, moment, lang)}"
                    for card in later[: per_section + 3]
                ),
                "color": SECTION_COLORS["faction_later"],
            }
        )
    _footer(embeds[-1], iso_utc(moment), lang.tr(AUTO_FOOTER))
    original = copy.deepcopy(embeds)
    payload = _payload("bgs", embeds, lang=lang)
    if _report_trimmed(original, payload["embeds"]):
        notice = lang.tr(
            N_("Certaines lignes ou sections sont raccourcies ou omises pour respecter la limite Discord.")
        )
        payload["embeds"][0]["description"] = notice + "\n" + payload["embeds"][0]["description"]
        _fit(payload)
    return payload


def _report_trimmed(original: Sequence[Mapping[str, Any]], retained: Sequence[Mapping[str, Any]]) -> bool:
    """Detect loss imposed by Discord's message limits, including shortened fields."""
    if len(original) != len(retained):
        return True
    for before, after in zip(original, retained, strict=True):
        if before.get("title") != after.get("title") or before.get("description") != after.get("description"):
            return True
        prior_fields, current_fields = before.get("fields") or [], after.get("fields") or []
        if len(prior_fields) != len(current_fields):
            return True
        for prior, current in zip(prior_fields, current_fields, strict=True):
            if any(prior.get(key) != current.get(key) for key in ("name", "value")):
                return True
    return False


# l'en-tête du tableau des systèmes d'une faction, colonne par colonne, et sa légende, dans la langue du message
TABLE_LEGEND = N_(
    "\n*› système contrôlé · Écart avec la rivale en points (+ en avance, − en retard) · Variation sur 7 "
    "j · Début de la fenêtre estimée du tick BGS en UTC (heure locale dans la liste suivante)*"
)
TABLE_GAP = N_("Écart")
TABLE_WEEK = N_("7 j")
TABLE_SYSTEM = N_("Système")


def faction_table(rows: Sequence[Mapping[str, Any]], limit: int = 15, *, lang: Lang = FRENCH) -> str:
    """Les systèmes de la faction en police fixe : influence, écart, variation sur sept jours, heure UTC du tick BGS
    estimée, puis le nom (à la fin, un nom de secteur long ne décale pas les colonnes). Une flèche marque ceux qu'elle
    contrôle. L'heure est en UTC, celle de l'horloge du jeu : un bloc en police fixe ne convertit pas les heures. Les
    en-têtes et le séparateur décimal sont ceux de la langue du message ; les largeurs ne changent pas."""

    def signed(value: float | None) -> str:
        return "-" if value is None else lang.decimal(value * 100, signed=True).replace("-", "−")

    lines = [f" {'Inf.':>5} {lang.tr(TABLE_GAP):>6} {lang.tr(TABLE_WEEK):>5} {'Tick':>5}  {lang.tr(TABLE_SYSTEM)}"]
    for row in rows[:limit]:
        mark = "›" if row.get("controlling") else " "
        influence = lang.decimal((row.get("influence") or 0.0) * 100)
        tick = _window_start(str(row["tick"][0]), row["tick"][1]) if row.get("tick") else "-"
        name = _clip(str(row["name"]), 28)
        lines.append(
            f"{mark}{influence:>5} {signed(row.get('gap')):>6} {signed(row.get('delta_week')):>5} {tick:>5}  {name}"
        )
    return "```\n" + "\n".join(lines) + "\n```"


def _window_start(hhmm: str, margin: float | None) -> str:
    """Début de la fenêtre d'un tick BGS estimé, heure UTC « HH:MM » : rendre avant."""
    try:
        hours, minutes = (int(part) for part in hhmm.split(":"))
    except ValueError:
        return "-"
    start = (hours * 60 + minutes - int(round((margin or 0.0) * 60))) % 1440
    return f"{start // 60:02d}:{start % 60:02d}"


def tick_window(hhmm: str, margin: float | None, now: datetime) -> tuple[datetime, datetime] | None:
    """Fenêtre à venir du tick BGS d'un système, (début, fin) en UTC, à partir de son heure estimée « 14:20 » et de sa
    marge en heures ; sans marge, un instant. La fenêtre en cours compte encore : le tick peut tomber maintenant."""
    try:
        hours, minutes = (int(part) for part in hhmm.split(":"))
    except ValueError:
        return None
    moment = now.astimezone(UTC)
    half = timedelta(minutes=round((margin or 0.0) * 60))  # à la minute, comme la colonne du tableau
    middle = moment.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    for shift in (-1, 0, 1):
        candidate = middle + timedelta(days=shift)
        if candidate + half > moment:
            return candidate - half, candidate + half
    return None


def tick_text(hhmm: Any, margin: Any, now: datetime, lang: Lang = FRENCH) -> str:
    """« entre 13:40 et 15:00 » (fenêtre estimée), ou « vers 14:20 » sans marge, à l'heure de chaque lecteur ; vide sans
    heure connue."""
    window = tick_window(str(hhmm), float(margin) if margin else None, now) if hhmm else None
    if window is None:
        return ""
    start, end = window
    if not margin or float(margin) < 0.25:
        return lang.tr(N_("vers {0}")).format(_stamp(start + (end - start) / 2, "t"))
    return lang.tr(N_("entre {0} et {1}")).format(_stamp(start, "t"), _stamp(end, "t"))


def _tick_note(card: Mapping[str, Any], now: datetime, lang: Lang) -> str:
    """« · tick entre 13:40 et 15:00 » pour une carte dont le tick BGS est estimé ; sinon rien."""
    tick = tick_text(card.get("bgs_tick"), card.get("bgs_tick_margin"), now, lang)
    return f" · tick {tick}" if tick else ""


def _tick_line(entry: Mapping[str, Any], now: datetime, lang: Lang) -> str:
    tick = tick_text(entry.get("bgs_tick"), entry.get("bgs_tick_margin"), now, lang)
    return lang.tr(LOCAL_TICK).format(tick) + "\n" if tick else ""


def ticks_embed(
    entries: Sequence[tuple[str, str, float | None]],
    now: datetime,
    *,
    total: int | None = None,
    what: str = "",
    limit: int = 12,
    lang: Lang = FRENCH,
) -> dict[str, Any]:
    """Les prochains ticks BGS, dans l'ordre où ils viennent : la fenêtre où tombe chacun, à l'heure de chaque lecteur ;
    rendre avant son début. `entries` : (système, heure UTC estimée « 14:20 », marge en heures). Chaque système a son
    tick ; Emerit le situe d'après les relevés EDDN successifs (`strategy.tick_estimate`), qui manquent aux systèmes
    peu visités. `what` : ce que comptent les systèmes quand `total` n'est pas donné, dans la langue du message."""
    upcoming: list[tuple[datetime, datetime, str]] = []
    for name, hhmm, margin in entries:
        window = tick_window(hhmm, margin, now)
        if window is not None:
            upcoming.append((window[0], window[1], name))
    upcoming.sort()
    if total is not None:
        known = lang.tr(N_("{0} sur {1} systèmes")).format(len(upcoming), total)
    else:
        known = f"{len(upcoming)} {what}".strip()
    lines = [
        (
            f"• {_stamp(start, 't')} – {_stamp(end, 't')}"
            if end - start >= timedelta(minutes=30)
            else f"• {_stamp(start, 't')}"
        )
        + f" · **{name}**"
        for start, end, name in upcoming[:limit]
    ]
    if len(upcoming) > limit:
        extra = len(upcoming) - limit
        lines.append(lang.ntr(*MORE, extra).format(extra))
    if lines:
        lines.append(
            lang.tr(N_("*À ton heure : le tick tombe dans la fenêtre ; rendre missions, commerce et données avant.*"))
        )
    return {
        "title": lang.tr(N_("Prochains ticks BGS ({0})")).format(known)
        if upcoming
        else lang.tr(N_("Prochains ticks BGS")),
        "description": "\n".join(lines)
        or lang.tr(
            N_(
                "Aucune heure de tick connue pour l'instant : il faut plusieurs relevés d'un système, à des jours"
                " différents, pour la situer."
            )
        ),
        "color": KIND_COLORS["bgs"],
    }


def recap(last: Mapping[str, Any], cycle: int | None, updated_at: str | None, *, lang: Lang) -> dict[str, Any]:
    """Rapport final de la semaine finie, publié en nouveau message au tick : la dernière version du rapport, datée.
    Pas « bilan » : ce mot désigne ce que tu as fait sur une période (écran Bilan, webhook Bilan)."""
    payload = copy.deepcopy(dict(last))
    moment = None
    if updated_at:
        try:
            moment = parse_timestamp(updated_at)
        except ValueError:
            moment = None
    stamp = lang.tr(N_(", état au {0}")).format(_stamp(moment, "f")) if moment else ""
    payload["content"] = lang.tr(
        N_("📊 **Rapport final de la semaine** (cycle {0}{1}) : le rapport épinglé passe à la suivante.")
    ).format(cycle, stamp)
    embeds = payload.get("embeds") or []
    if embeds and embeds[0].get("title"):
        embeds[0]["title"] = _clip(str(embeds[0]["title"]).replace("📌", "📊", 1), LIMITS["title"])
    return payload


# --- rapport d'activité (D159) -----------------------------------------------------------------------------------


VOWELS = i18n.VOWELS
of_name = i18n.french_of  # « de Li Yong-Rui », « d'Arissa Lavigny-Duval » : l'élision devant une voyelle


def credits_text(value: float | int | None, lang: Lang = FRENCH) -> str:
    """Crédits en abrégé : « 12,4 M cr », « 850 k cr », « 6 000 cr » (`Lang.credits`)."""
    return lang.credits(value)


def activity_signature(override: str | None, commander: str | None) -> str:
    """Qui signe ton rapport personnel : le nom saisi dans les réglages s'il y en a un, sinon « CMDR <ton nom> » relu
    dans tes journaux (décision D160) ; vide si ni l'un ni l'autre."""
    text = " ".join((override or "").split())
    if text:
        return text
    name = " ".join((commander or "").split())
    return f"CMDR {name}" if name else ""


# le titre du rapport des seules cibles : « 📋 Bilan de CMDR Jameson · hier · cibles de l'escadron »
TARGETS_TITLE = N_("cibles de l'escadron")
HEADING_WORDS = N_("Bilan {0}")  # {0} : le nom avec son élision, « de CMDR Jameson », « d'Arissa » (« of Arissa »)


def recap_heading(signature: str, lang: Lang) -> str:
    """« Bilan de CMDR Jameson », « Bilan d'Arissa », « Bilan » sans signature : le titre du rapport personnel, dans la
    langue demandée (« Recap of CMDR Jameson »)."""
    if not signature:
        return lang.tr(KIND_LABELS["activity"])
    return lang.tr(HEADING_WORDS).format(lang.of(signature))


def merits_line(
    merits: Mapping[str, int],
    cp: Mapping[str, float],
    lang: Lang,
    *,
    display: bool = False,
    numbers: Lang | None = None,
    terms_code: str | None = None,
    exact_integers: bool = False,
    control_units: bool = False,
) -> str:
    """Render ordered merits and estimated points with an optional explicit client setting.

    Without that setting, display mode keeps ambient client terms and its existing number
    default; messages keep their language's terms. An explicit empty code reaches the
    terms owner unchanged. Number selection and all merit calculations stay unchanged.
    """
    from emerit.contribution import PP_KINDS, kind_word

    words = (None if display else lang.code) if terms_code is None else terms_code
    numbers = numbers or (FRENCH if display else lang)
    parts = []
    for kind in sorted(PP_KINDS, key=lambda k: -int(merits.get(k) or 0)):
        value = int(merits.get(kind) or 0)
        if not value:
            continue
        points = cp.get(kind)
        number = _personal_number(value, numbers) if exact_integers else numbers.num(value)
        text = f"{kind_word(kind, words, lang.tr)} {number}"
        if points:
            points_label = N_("(≈ {0} PC)") if control_units else N_("(≈ {0} pts)")
            text += " " + lang.tr(points_label).format(
                _personal_number(points, numbers) if exact_integers else numbers.num(points)
            )
        parts.append(text)
    return ", ".join(parts)


# ce que tu as fait pour la faction suivie : traduit par `translate` (la fenêtre, un message dans sa langue) ; le
# singulier et le pluriel sont deux chaînes (le catalogue n'avait pas de formes plurielles)
WORK_MISSION = (N_("1 mission"), N_("{0} missions"))
WORK_FAILED = (N_("1 mission ratée"), N_("{0} missions ratées"))
WORK_AGENTS = (
    N_("1 agent de puissance abattu dans sa juridiction"),
    N_("{0} agents de puissance abattus dans sa juridiction"),
)
WORK_SHIPS = (N_("⚠ 1 vaisseau {1} ou de sa police abattu"), N_("⚠ {0} vaisseaux {1} ou de sa police abattus"))
WORK_CREDITS = (
    ("bounties", N_("primes {0}")),
    ("trade", N_("commerce {0}")),
    ("exploration", N_("exploration {0}")),
    ("organic", N_("biologie {0}")),
)
WORK_OWNER = N_("de {0}")  # « of {0} » : en français, l'élision de `of_name` (« d'Aisling Duval »)
WORK_NO_OWNER = N_("de la faction")


def _identity(text: str) -> str:
    return text


def _counted(forms: tuple[str, str], count: int, translate: Any) -> str:
    return str(translate(forms[0] if count == 1 else forms[1])).format(count)


def _numbers(translate: Any) -> Lang:
    """La langue des nombres d'un texte : une `Lang` passée comme `translate` (un message dans sa langue) ; le
    français sinon (la fenêtre et son `tr`, les messages d'avant C1)."""
    return translate if isinstance(translate, Lang) else FRENCH


def work_parts(
    work: Mapping[str, int], faction: str | None = None, translate: Any = _identity
) -> tuple[list[str], list[str], list[str]]:
    """Ce que tu as fait pour la faction, en trois parts : ce qui l'aide, ce qui ne lui fait rien, ce qui lui nuit.
    Un agent de puissance abattu dans sa juridiction est un meurtre qu'elle enregistre, sans perte d'influence connue :
    neutre ; ses vaisseaux et sa police abattus lui nuisent (décision 6). `translate` : `tr` dans la fenêtre, une
    `Lang` pour un message (elle écrit aussi les crédits), rien pour le français."""
    numbers = _numbers(translate)
    good = []
    if work.get("missions"):
        up, down = int(work.get("influence_up") or 0), int(work.get("influence_down") or 0)
        crans = f" (+{up}" + (f", −{down}" if down else "") + ")" if up or down else ""
        good.append(_counted(WORK_MISSION, int(work["missions"]), translate) + crans)
    for key, label in WORK_CREDITS:
        if work.get(key):
            good.append(str(translate(label)).format(credits_text(work[key], numbers)))
    neutral = []
    agents = int(work.get("power_kills") or 0)
    if agents:
        neutral.append(_counted(WORK_AGENTS, agents, translate))
    bad = []
    if work.get("failed"):
        bad.append(_counted(WORK_FAILED, int(work["failed"]), translate))
    ships = int(work.get("faction_kills") or 0)
    if ships:
        owner_words = str(translate(WORK_OWNER))
        if not faction:
            owner = str(translate(WORK_NO_OWNER))
        elif owner_words == WORK_OWNER:
            owner = of_name(faction)  # en français : « d'Aisling Duval », « de la Fédération »
        else:
            owner = owner_words.format(faction)
        forms = WORK_SHIPS
        bad.append(str(translate(forms[0] if ships == 1 else forms[1])).format(ships, owner))
    return good, neutral, bad


def work_line(work: Mapping[str, int], faction: str | None = None, translate: Any = _identity) -> str:
    """« 7 missions (+14), primes 12,4 M cr ; 18 agents de puissance abattus dans sa juridiction ; 1 mission ratée » :
    ce que tu as fait pour la faction, l'aide, le neutre, puis ce qui lui nuit ; `translate` : voir `work_parts`."""
    return str(translate(JOIN_WORDS)).join(", ".join(part) for part in work_parts(work, faction, translate) if part)


def work_html(
    work: Mapping[str, int], faction: str | None = None, danger: str | None = None, translate: Any = _identity
) -> str:
    """`work_line` en texte riche échappé : ses vaisseaux et sa police abattus dans la couleur du danger, quand la
    fenêtre la donne ; `translate` : voir `work_parts`."""
    good, neutral, bad = work_parts(work, faction, translate)
    harmful = [
        f"<span style='color:{danger}'>{html.escape(text)}</span>"
        if danger and text.startswith("⚠")
        else html.escape(text)
        for text in bad
    ]
    parts = ([html.escape(text) for text in good], [html.escape(text) for text in neutral], harmful)
    return str(translate(JOIN_WORDS)).join(", ".join(part) for part in parts if part)


# entre l'aide, le neutre et ce qui nuit d'une ligne d'actions : « ; » en anglais (D201)
JOIN_WORDS = N_(" ; ")
# l'état Powerplay d'un système et sa puissance (`where_text`) : en français, l'élision de `of_name`
WHERE_WORDS = N_("{0} de {1}")
WHERE_ELIDED_WORDS = N_("{0} d'{1}")
WHERE_HELD_WORDS = N_("tenu par {0}")
WHERE_UNOCCUPIED_WORDS = N_("inoccupé")
WHERE_NO_POWER_WORDS = N_("sans puissance")


def where_text(system: Mapping[str, Any], translate: Any = _identity, *, lang: str | None) -> str:
    """« Exploité de Li Yong-Rui », « Consolidé d'Arissa Lavigny-Duval », « inoccupé » : l'état Powerplay du système
    quand tu y étais ; dans la langue de `translate` (une `Lang` pour un message, `tr` à l'écran). `lang` : la langue
    des termes du jeu (None : ceux de l'affichage)."""
    if system.get("possible_origins"):
        return str(translate(N_("Origine incertaine")))
    state = terms.term("pp_state", system["state"], lang) if system.get("state") else ""
    if system.get("power"):
        power = str(system["power"])
        if not state:
            return str(translate(WHERE_HELD_WORDS)).format(power)
        words = WHERE_ELIDED_WORDS if of_name(power).startswith("d'") else WHERE_WORDS
        return str(translate(words)).format(state, power)
    return str(translate(WHERE_UNOCCUPIED_WORDS if system.get("state") == "Unoccupied" else WHERE_NO_POWER_WORDS))


def share_parts(system: Mapping[str, Any], translate: Any = _identity) -> list[str]:
    """Format personal control-point shares per activity for a report."""
    shares = system.get("share") or {}
    return [text for kind in tracking.ORDER if (text := tracking.part_text(shares.get(kind) or {}, translate))]


def share_totals(totals: Mapping[str, Any], translate: Any = _identity) -> list[str]:
    """Format the control-point total for a personal report."""
    shares = totals.get("share") or {}
    return [text for kind in tracking.ORDER if (text := tracking.total_text(shares.get(kind) or {}, translate))]


def _activity_value(system: Mapping[str, Any], faction: str | None, lang: Lang) -> str:
    lines = []
    merits = merits_line(system.get("merits") or {}, system.get("cp") or {}, lang)
    if merits:
        lines.append(lang.tr(N_("Mérites : {0}")).format(merits))
    lines.extend(_first_upper(text) for text in share_parts(system, lang))
    work = work_line(system.get("faction") or {}, faction, lang)
    if work and faction:
        lines.append(lang.tr(LABEL_VALUE).format(faction, work))
    if faction and system.get("faction_present") and system.get("influence") is not None:
        delta = system.get("influence_delta")
        change = (
            lang.tr(N_(" ({0} sur la période)")).format(lang.pts(delta, True))
            if delta is not None and abs(delta) >= 0.0005
            else ""
        )
        lines.append(
            lang.tr(N_("Influence {0} : {1}{2}")).format(lang.of(faction), lang.pct(system["influence"]), change)
        )
    return "\n".join(lines) or "-"


def activity_report(
    summary: Mapping[str, Any],
    *,
    lang: Lang,
    scope: str = "all",
    signature: str = "",
    now: datetime | None = None,
    per_group: int = 6,
    bgs_snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Ton rapport personnel sur une période (`emerit.contribution`) : tes mérites par sorte, tes
    actions pour la faction suivie, les cibles de l'escadron une à une, et (`scope="all"`) les systèmes de ta
    puissance, de la faction et d'ailleurs ; `scope="targets"` : les seules cibles de l'escadron. Signé du seul texte
    que tu saisis dans les réglages ; ni distance ni position. Tout entier dans la langue demandée (la fenêtre passe
    la sienne : plus de titre anglais sur un corps français), termes du jeu compris."""
    if bgs_snapshot is not None and scope != "targets":
        from emerit import bgs_factions

        bgs_factions.validate(bgs_snapshot)
        if signature != bgs_snapshot["signature"] or lang.code != bgs_snapshot["report_lang"].code:
            raise ValueError("Personal report context mismatch")
        if scope == "bgs":
            return bgs_factions.report(bgs_snapshot, lang=lang, per_group=per_group)
        if scope != "all":
            raise ValueError("Invalid enriched personal report scope")
        return _multifaction_activity_report(summary, bgs_snapshot, lang, per_group)
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    if scope == "bgs":
        from emerit import bgs_recap

        return bgs_recap.report(summary, lang=lang, signature=signature, now=moment, per_group=per_group)
    targets_only = scope == "targets"
    totals = summary["targets"] if targets_only else summary["totals"]
    faction = summary.get("faction")
    start, end = parse_timestamp(str(summary["start"])), parse_timestamp(str(summary["end"]))
    period = str(summary.get("period_label") or "")
    title = f"📋 {recap_heading(signature, lang)} · {lang.tr(period) if period else ''}" + (
        f" · {lang.tr(TARGETS_TITLE)}" if targets_only else ""
    )
    lines = [lang.tr(N_("Du {0} au {1}")).format(_stamp(start, "f"), _stamp(end, "f"))]
    if totals["total_merits"]:
        lines.append(
            lang.tr(N_("**{0} mérites** pour {1} : {2}")).format(
                lang.num(totals["total_merits"]), summary["power"], merits_line(totals["merits"], totals["cp"], lang)
            )
        )
    else:
        lines.append(
            lang.tr(
                N_("Aucun mérite sur la période dans les cibles de l'escadron.")
                if targets_only
                else N_("Aucun mérite sur la période.")
            )
        )
    shares = share_totals(totals, lang)
    if shares:
        # ta part des compteurs : une estimation, par les mérites par point des règles
        lines.append(lang.tr(N_("Tes parts, estimées d'après tes mérites :")))
        lines.extend(f"• {text}" for text in shares)
    if faction:
        work = work_line(totals["faction"], faction, lang)
        lines.append(
            lang.tr(LABEL_VALUE).format(faction, work)
            if work
            else lang.tr(N_("{0} : rien sur la période.")).format(faction)
        )
    embeds: list[dict[str, Any]] = [{"title": title, "description": "\n".join(lines), "color": KIND_COLORS["activity"]}]
    groups = {str(group["key"]): list(group["systems"]) for group in summary.get("groups") or []}
    squad = groups.get("squad") or []
    idle = list(summary.get("idle_targets") or [])
    embed: dict[str, Any] = {
        "title": lang.tr(SQUAD_TITLE).format(SQUAD_MARK, len(squad) + len(idle)),
        "color": SQUAD_COLOR,
    }
    if squad:
        embed["fields"] = [
            {
                "name": (
                    f"{SQUAD_MARK} {contribution.system_name(system, lang)} · "
                    f"{where_text(system, lang, lang=lang.code)}"
                ),
                "value": _activity_value(system, faction, lang),
                "inline": False,
            }
            for system in squad[:8]
        ]
    notes = []
    if len(squad) > 8:
        notes.append(lang.ntr(*MORE_IN_EMERIT, len(squad) - 8).format(len(squad) - 8))
    if idle:
        names = ", ".join(f"{SQUAD_MARK} {t['name']}" for t in idle[:12])
        notes.append(lang.tr(N_("Sans action de ta part : {0}")).format(names))
    if not squad and not idle:
        notes.append(lang.tr(N_("Aucune cible d'escadron (écran Stratégie, clic droit sur une carte).")))
    if notes:
        embed["description"] = "\n".join(notes)
    embeds.append(embed)
    if not targets_only:
        heading = N_("Systèmes {0}")  # {0} : « de Li Yong-Rui », « d'Arissa Lavigny-Duval » (« of … »)
        for key, title in (
            ("power", lang.tr(heading).format(lang.of(str(summary["power"])))),
            ("faction", lang.tr(heading).format(lang.of(str(faction)))),
            ("other", lang.tr(N_("Ailleurs"))),
        ):
            systems = groups.get(key) or []
            if not systems:
                continue
            rows = []
            for system in systems[:per_group]:
                parts = [merits_line(system.get("merits") or {}, system.get("cp") or {}, lang)]
                parts.extend(share_parts(system, lang))
                parts.append(work_line(system.get("faction") or {}, faction, lang) if faction else "")
                where = where_text(system, lang, lang=lang.code)
                rows.append(
                    f"• **{contribution.system_name(system, lang)}** ({where}) — " + " · ".join(p for p in parts if p)
                )
            if len(systems) > per_group:
                extra = len(systems) - per_group
                rows.append(lang.ntr(*MORE, extra).format(extra))
            embeds.append({"title": f"{title} ({len(systems)})", "description": "\n".join(rows), "color": 0x888780})
    _footer(embeds[-1], iso_utc(moment), lang.tr(ACTIVITY_FOOTER))
    return _payload("activity", embeds, lang=lang)


def _multifaction_activity_report(
    summary: Mapping[str, Any], snapshot: Mapping[str, Any], lang: Lang, per_group: int
) -> dict[str, Any]:
    """Budget both summaries first; retain no duplicate followed-faction totals."""
    from emerit import bgs_factions

    facts, totals = snapshot["facts"], summary["totals"]
    if any(facts[k] != summary[k] for k in ("period", "start", "end")):
        raise ValueError("Personal report period mismatch")
    title = "📋 " + recap_heading(snapshot["signature"], lang)
    if summary.get("period_label"):
        title += " · " + lang.tr(summary["period_label"])
    dates = lang.tr(N_("Du {0} au {1}")).format(
        _stamp(parse_timestamp(facts["start"]), "f"), _stamp(parse_timestamp(facts["end"]), "f")
    )
    merits = merits_line(totals["merits"], totals["cp"], lang)
    pp = (
        lang.tr(N_("Powerplay"))
        + " · "
        + (lang.tr(N_("Mérites : {0}")).format(merits) if merits else lang.tr(N_("Aucun mérite sur la période.")))
    )
    overview = bgs_factions.overview(snapshot, lang=lang)
    bgs_heading = lang.tr(N_("BGS · toutes les factions avec des actions relevées"))
    header = {
        "title": _clip(title, 220),
        "description": _clip("\n".join([dates, _clip(pp, 600), bgs_heading, *overview]), 1800),
        "color": KIND_COLORS["activity"],
    }
    bgs_summary = {
        "title": bgs_heading,
        "description": _clip(
            "\n".join(
                [
                    *[x for x in bgs_factions.summary_lines(snapshot, lang=lang) if x],
                    lang.tr(bgs_factions.NONADDITIVE),
                    lang.tr(bgs_factions.LIMITS),
                ]
            ),
            2300,
        ),
        "color": KIND_COLORS["activity"],
    }
    pp_rows = []
    for group in summary.get("groups") or []:
        for system in group.get("systems") or []:
            text = merits_line(system.get("merits") or {}, system.get("cp") or {}, lang)
            if text:
                value = "\n".join([text, *share_parts(system, lang)])
                pp_rows.append(
                    {
                        "name": _clip(
                            contribution.system_name(system, lang) + " · " + where_text(system, lang, lang=lang.code),
                            LIMITS["name"],
                        ),
                        "value": _clip(value, LIMITS["value"]),
                        "inline": False,
                    }
                )
    bgs_rows = [
        {
            "name": _clip(row["faction_name"] + " · " + row["name"], LIMITS["name"]),
            "value": _clip("\n".join(cell[0] for cell in row["cells"][2:]) or "−", LIMITS["value"]),
            "inline": False,
        }
        for row in bgs_factions.rows(snapshot, lang=lang)
    ]
    cap = max(1, min(per_group, 8))
    p_kept, b_kept = pp_rows[:cap], bgs_rows[:cap]
    while True:
        embeds = [header, bgs_summary]
        for label, all_rows, kept in ((N_("Détail Powerplay"), pp_rows, p_kept), (N_("Détail BGS"), bgs_rows, b_kept)):
            if not all_rows:
                continue
            body: dict[str, Any] = {"title": lang.tr(label), "color": KIND_COLORS["activity"]}
            if kept:
                body["fields"] = list(kept)
            omitted = len(all_rows) - len(kept)
            if omitted:
                body["description"] = lang.tr(N_("Lignes supplémentaires dans Emerit : {0}")).format(
                    bgs_factions._number(omitted, lang)
                )
            embeds.append(body)
        _footer(embeds[-1], snapshot["computed_at"], lang.tr(bgs_factions.LIMITS))
        if _size({"embeds": embeds}) <= LIMITS["total"]:
            return _payload("activity", embeds, lang=lang)
        if p_kept and (len(p_kept) >= len(b_kept) or not b_kept):
            p_kept.pop()
        elif b_kept:
            b_kept.pop()
        else:
            # Summaries are bounded independently; this only guards unusually long translations.
            bgs_summary["description"] = _clip(
                bgs_summary["description"], max(300, len(bgs_summary["description"]) // 2)
            )


# --- texte à copier, aperçu --------------------------------------------------------------------------------------


def to_markdown(payload: Mapping[str, Any], limit: int | None = MESSAGE_LIMIT, *, lang: Lang) -> str:
    """Le message en texte Discord ordinaire (gras, liens, sous-texte), pour « Copier pour Discord » : 2 000
    caractères au plus, la limite d'un message ; au-delà, il s'arrête entre deux blocs, jamais au milieu d'une ligne.
    `limit=None` : le message entier (la ligne de commande). `lang` : la langue du message (ses deux mots à elle)."""
    blocks: list[str] = [str(payload["content"])] if payload.get("content") else []
    for embed in payload.get("embeds") or []:
        head: list[str] = []
        title = embed.get("title")
        if title:
            url = embed.get("url")
            head.append(f"**[{title}]({url})**" if url else f"**{title}**")
        if embed.get("description"):
            head.append(str(embed["description"]))
        if head:
            blocks.append("\n".join(head))
        for entry in embed.get("fields") or []:
            if entry.get("inline"):
                blocks.append(lang.tr(N_("**{0}** : {1}")).format(entry["name"], entry["value"]))
            else:
                blocks.append(f"**{entry['name']}**\n{entry['value']}")
    footer = next(((e.get("footer") or {}).get("text") for e in payload.get("embeds") or [] if e.get("footer")), None)
    tail = f"-# {footer}" if footer else ""
    room = (limit - len(tail) - 40) if limit is not None else None
    kept: list[str] = []
    for block in blocks:
        if room is not None and sum(len(b) + 1 for b in kept) + len(block) > room:
            kept.append(lang.tr(N_("… (la suite dans Emerit)")))
            break
        kept.append(block)
    return "\n".join([*kept, tail]).strip()


_STAMP = re.compile(r"<t:(\d+):([RftTdDF])>")
_LINK = re.compile(r"\[([^\]]+)\]\((https://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(\S(?:[^*\n]*\S)?)\*(?![*\w])")
_CODE = re.compile(r"```\n?(.*?)```", re.DOTALL)


def _discord_html(text: str, now: datetime, lang: Lang) -> str:
    """Le peu de Markdown Discord qu'emploient ces messages, en HTML pour l'aperçu de la fenêtre ; les horodatages
    comme Discord les montrerait à un lecteur de cette langue."""

    def stamp(match: re.Match[str]) -> str:
        moment = datetime.fromtimestamp(int(match.group(1)), UTC).astimezone()
        if match.group(2) == "R":
            hours = (moment - now).total_seconds() / 3600
            if abs(hours) < 1:
                if hours * 60 >= 1:
                    return lang.tr(N_("dans {0} min")).format(f"{hours * 60:.0f}")
                return lang.tr(N_("à l'instant"))
            if hours < 0:
                if hours <= -48:
                    return lang.tr(N_("il y a {0} j")).format(f"{-hours / 24:.0f}")
                return lang.tr(N_("il y a {0} h")).format(f"{-hours:.0f}")
            if hours >= 48:
                return lang.tr(N_("dans {0} j")).format(f"{hours / 24:.0f}")
            return lang.tr(N_("dans {0} h")).format(f"{hours:.0f}")
        if match.group(2) in "tT":
            return moment.strftime("%H:%M")
        return f"{lang.day_month(moment)} {moment:%H:%M}"

    blocks: list[str] = []

    def keep_code(match: re.Match[str]) -> str:
        # Qt can resolve the generic monospace family to a proportional font.
        style = (
            "margin:2px 0; font-family:Consolas,'DejaVu Sans Mono','Liberation Mono',Menlo,'Courier New',monospace; "
            "font-size:100%"
        )
        blocks.append(f'<pre style="{style}">{html.escape(match.group(1))}</pre>')
        return f"\x00{len(blocks) - 1}\x00"

    text = _CODE.sub(keep_code, text)
    text = html.escape(text)
    text = _STAMP.sub(stamp, text.replace("&lt;t:", "<t:").replace("&gt;", ">"))
    text = _LINK.sub(r'<a href="\2">\1</a>', text)
    text = _ITALIC.sub(r"<i>\1</i>", _BOLD.sub(r"<b>\1</b>", text)).replace("\n", "<br>")
    for index, block in enumerate(blocks):
        text = text.replace(f"\x00{index}\x00", block)
    return text


def preview_html(payload: Mapping[str, Any], now: datetime | None = None, *, lang: Lang) -> str:
    """Aperçu du message dans la fenêtre : chaque encadré avec sa bande de couleur, ses champs, son pied ; `lang` : la
    langue du message, celle de ses horodatages rendus."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    out = [f"<p><b>{html.escape(str(payload.get('username', 'Emerit')))}</b></p>"]
    if payload.get("content"):
        out.append(f"<p>{_discord_html(str(payload['content']), moment, lang)}</p>")
    for embed in payload.get("embeds") or []:
        color = f"#{int(embed.get('color', 0x888780)):06x}"
        body = []
        if embed.get("title"):
            body.append(f"<p style='margin:0 0 4px 0'><b>{_discord_html(str(embed['title']), moment, lang)}</b></p>")
        if embed.get("description"):
            body.append(f"<p style='margin:0 0 4px 0'>{_discord_html(str(embed['description']), moment, lang)}</p>")
        for entry in embed.get("fields") or []:
            body.append(
                f"<p style='margin:4px 0 0 0'><b>{html.escape(str(entry['name']))}</b><br>"
                f"{_discord_html(str(entry['value']), moment, lang)}</p>"
            )
        if embed.get("footer"):
            body.append(f"<p style='margin:6px 0 0 0; color:#8a94a6'>{html.escape(embed['footer']['text'])}</p>")
        out.append(
            "<table cellspacing='0' cellpadding='6' width='100%' style='margin:6px 0'><tr>"
            f"<td width='4' bgcolor='{color}'></td><td>{''.join(body)}</td></tr></table>"
        )
    return "".join(out)


# --- envoi ---------------------------------------------------------------------------------------------------------


def _refused(exc: HttpError) -> ShareError:
    """L'erreur de Discord en clair, sans l'adresse du webhook."""
    if type(exc) is HttpError and getattr(exc, "_discord_transport_error", False) is True:
        return ShareError(N_("Communication avec Discord interrompue"))
    if exc.status in (401, 403, 404):
        return ShareError(N_("webhook refusé par Discord : supprimé, ou adresse incomplète ; saisis-la de nouveau"))
    if exc.status == 429:
        return ShareError(N_("Discord limite les envois : réessaie dans un instant"))
    if exc.status == 400:
        return ShareError(N_("Discord refuse ce message (400) : signale-le, il faut corriger sa mise en forme"))
    return ShareError(N_("envoi impossible : {0}"), exc)


def send_manual(
    client: HttpClient, url: str, payload: Mapping[str, Any], *, message_id: str | None = None
) -> ConfirmedWebhook:
    """Send once. A manual edit can never fall back to a new publication."""
    refused: int | None = None
    missing = False
    try:
        if message_id is not None:
            body = {key: value for key, value in payload.items() if key not in ("username", "avatar_url")}
            body.setdefault("content", "")
            return client.edit_webhook_confirmed_once(normalize_webhook(url), message_id, body)
        return client.post_webhook_confirmed_once(normalize_webhook(url), dict(payload))
    except ManualWebhookRefused as exc:
        refused = exc.status
        missing = exc.missing_message
    except ManualWebhookUnconfirmed:
        pass
    if missing:
        raise MessageGone(
            N_("Le rapport du jour a été supprimé. Réouvre l’aperçu pour en publier un nouveau.")
        ) from None
    if refused is not None:
        raise _refused(HttpError(refused, "Discord refused the request")) from None
    raise ManualSendUnconfirmed(
        N_("Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer.")
    ) from None


def send(client: HttpClient, url: str, payload: Mapping[str, Any]) -> ConfirmedWebhook:
    """Publish once and return Discord's confirmed message identity."""
    return send_manual(client, url, payload)


def publish(client: HttpClient, url: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Publie le message et renvoie ce que Discord en dit (numéro `id`, `pinned`) : pour le réécrire ensuite."""
    try:
        message = client.execute_webhook(url, dict(payload))
    except HttpError as exc:
        if exc.status == 0 or exc.status >= 500:
            raise ShareError(N_("Discord n'a pas confirmé l'envoi : le message peut déjà avoir été publié.")) from None
        raise _refused(exc) from exc
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ShareError(N_("Discord n'a pas confirmé l'envoi : le message peut déjà avoir été publié.")) from None
    if not isinstance(message, dict) or not str(message.get("id") or "").isdigit():
        raise ShareError(N_("Discord n'a pas confirmé l'envoi : le message peut déjà avoir été publié."))
    return message


def rewrite(client: HttpClient, url: str, message_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Réécrit un message publié par ce webhook ; MessageGone s'il a été supprimé dans Discord."""
    body = {key: value for key, value in payload.items() if key not in ("username", "avatar_url")}
    body.setdefault("content", "")  # un bilan réécrit en rapport perd son texte
    try:
        return client.edit_webhook_message(url, message_id, body)
    except HttpError as exc:
        if exc.status == 404:
            raise MessageGone(N_("le message du rapport n'existe plus dans Discord")) from exc
        raise _refused(exc) from exc


def target_addresses(summary: Mapping[str, Any]) -> frozenset[int]:
    """Receive target membership already captured in the contribution pass."""
    addresses = {
        system["address"] for group in summary["groups"] if group["key"] == "squad" for system in group["systems"]
    } | {system["address"] for system in summary["idle_targets"]}
    if any(type(value) is not int or value <= 0 for value in addresses):
        raise ValueError("Invalid received target address")
    return frozenset(addresses)


def _personal_number(value: int | float, lang: Lang) -> str:
    """Keep received integer precision without changing legacy float formatting."""
    if type(value) is int:
        text = f"{value:,}"
        return text.replace(",", i18n.THIN_SPACE) if lang.source else text
    return lang.num(value)


def _personal_pp_line(system: Mapping[str, Any], lang: Lang) -> str:
    """Retain canonical PP numbers, including points without a merit operand."""
    from emerit.contribution import PP_KINDS, kind_word

    merits, points = system.get("merits") or {}, system.get("cp") or {}
    result = [merits_line(merits, points, lang, exact_integers=True)]
    for key in sorted(PP_KINDS):
        if points.get(key) and not merits.get(key):
            result.append(
                kind_word(key, lang.code, lang.tr)
                + " "
                + lang.tr(N_("(≈ {0} pts)")).format(_personal_number(points[key], lang))
            )
    return ", ".join(value for value in result if value)


def personal_report(
    summary: Mapping[str, Any],
    *,
    part: str,
    scope: str = "all",
    lang: Lang,
    signature: str,
    now: datetime,
    bgs_snapshot: Mapping[str, Any] | None = None,
    per_group: int = 6,
) -> dict[str, Any]:
    """Compose one personal part from received facts, without a mixed fallback."""
    kind = personal_kind(part)
    if scope not in ("all", "targets") or type(per_group) is not int or per_group < 1:
        raise ValueError("Invalid personal report scope")
    if part == "bgs":
        from emerit import bgs_factions

        if bgs_snapshot is None:
            raise ValueError("Missing received BGS facts")
        bgs_factions.validate(bgs_snapshot)
        if signature != bgs_snapshot["signature"] or lang.code != bgs_snapshot["report_lang"].code:
            raise ValueError("Personal BGS report context mismatch")
        snapshot = (
            bgs_factions.subset_systems(bgs_snapshot, target_addresses(summary)) if scope == "targets" else bgs_snapshot
        )
        return bgs_factions.report(
            snapshot,
            lang=lang,
            kind=kind,
            per_group=per_group,
            scope_label=lang.tr(TARGETS_TITLE) if scope == "targets" else "",
        )
    totals = summary["targets"] if scope == "targets" else summary["totals"]
    title = "📋 " + recap_heading(signature, lang) + " · " + lang.tr(KIND_LABELS[kind])
    if summary.get("period_label"):
        title += " · " + lang.tr(str(summary["period_label"]))
    if scope == "targets":
        title += " · " + lang.tr(TARGETS_TITLE)
    lines = [
        lang.tr(N_("Du {0} au {1}")).format(
            _stamp(parse_timestamp(str(summary["start"])), "f"),
            _stamp(parse_timestamp(str(summary["end"])), "f"),
        )
    ]
    if totals["total_merits"]:
        lines.append(
            lang.tr(N_("**{0} mérites** pour {1} : {2}")).format(
                _personal_number(totals["total_merits"], lang),
                summary["power"],
                _personal_pp_line(totals, lang),
            )
        )
    else:
        lines.append(lang.tr(N_("Aucun mérite sur la période.")))
        if points := _personal_pp_line(totals, lang):
            lines.append(points)
    lines.extend(_first_upper(value) for value in share_totals(totals, lang))
    header = {"title": title, "description": _clip("\n".join(lines), 3500), "color": KIND_COLORS[kind]}

    def pp_facts(system: Mapping[str, Any]) -> bool:
        return any((system.get("merits") or {}).values()) or any((system.get("cp") or {}).values())

    all_systems = [
        system
        for group in summary["groups"]
        for system in group["systems"]
        if scope != "targets" or group["key"] == "squad"
    ]
    systems = [system for system in all_systems if pp_facts(system)]
    rows = [
        {
            "name": _clip(
                contribution.system_name(system, lang) + " · " + where_text(system, lang, lang=lang.code),
                LIMITS["name"],
            ),
            "value": _clip("\n".join([_personal_pp_line(system, lang), *share_parts(system, lang)]), LIMITS["value"]),
            "inline": False,
        }
        for system in systems
    ]
    targets = {
        system["address"]: system
        for group in summary["groups"]
        if group["key"] == "squad"
        for system in group["systems"]
    }
    targets.update({system["address"]: system for system in summary["idle_targets"]})
    inactive = [contribution.system_name(system, lang) for system in targets.values() if not pp_facts(system)]
    kept, shown_inactive = rows[: min(per_group, 8)], inactive[:12]
    while True:
        embeds = [header]
        if targets or scope == "targets":
            description = []
            if shown_inactive:
                description.append(
                    lang.tr(N_("Sans mérite ni point Powerplay relevé : {0}")).format(
                        ", ".join(_clip(name, 128) for name in shown_inactive)
                    )
                )
            if omitted := len(inactive) - len(shown_inactive):
                description.append(lang.ntr(*MORE_IN_EMERIT, omitted).format(omitted))
            if not targets:
                description.append(lang.tr(N_("Aucune cible d'escadron (écran Stratégie, clic droit sur une carte).")))
            embeds.append(
                {
                    "title": lang.tr(SQUAD_TITLE).format(SQUAD_MARK, len(targets)),
                    "description": "\n".join(description),
                    "color": KIND_COLORS[kind],
                }
            )
        if rows:
            detail = {"title": lang.tr(N_("Détail Powerplay")), "fields": list(kept), "color": KIND_COLORS[kind]}
            if omitted := len(rows) - len(kept):
                detail["description"] = lang.tr(N_("Lignes supplémentaires dans Emerit : {0}")).format(
                    lang.num(omitted)
                )
            embeds.append(detail)
        _footer(embeds[-1], iso_utc(now), lang.tr(ACTIVITY_FOOTER))
        if _size({"embeds": embeds}) <= LIMITS["total"]:
            return _payload(kind, embeds, lang=lang)
        if kept:
            kept.pop()
        elif shown_inactive:
            shown_inactive.pop()
        else:
            raise ValueError("Personal Powerplay summary exceeds the message budget")
