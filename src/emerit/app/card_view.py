# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La carte de l'écran Stratégie, pour l'affichage, sans Qt.

Sept lignes, dans l'ordre où l'on lit une carte avant le tick :

1. la pastille de priorité, la marque de cible (★ ou ☆), le nom, la distance ;
2. le constat, et l'âge du relevé, en couleur d'avertissement au-delà de `stale_hours` ;
3. l'effort, toujours, selon la sorte de la carte (`card.kind`) : une défense ou une attaque, ce qu'il reste à faire
   puis le temps estimé au rythme observé ; une
   acquisition, la course puis l'effort ; une carte BGS, l'influence et la deuxième (ou la contrôleuse) ;
4. la première consigne (« → … ») ;
5. les avertissements, jamais coupés : la juridiction de la faction suivie (`strategy.card_warnings`), puis les raisons
   qui avertissent (relevé ancien, porte-vaisseaux de forteresse, activités écartées ; `WARNING_REASON_KINDS`) ;
6. le contexte en gris : les pastilles, puis les chiffres que la ligne 3 ne montre pas, les rivaux à 0 % d'une course
   regroupés ;
7. « + n raisons » : les autres raisons, dépliées sur place.

Chaque chiffre de la carte est sur la ligne 3 ou sur la ligne 6, une fois (`CardLines.placed`). Tout se rend dans la
langue de la fenêtre et ses termes d'affichage ; rien ne se calcule ici, rien d'ici ne part sur Discord.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from emerit import i18n, strategy, terms
from emerit.app.units import control_units
from emerit.i18n import N_, Lang, Nn_
from emerit.msg import Ago, Pct, say
from emerit.strategy import Metric

DISTANCE_WORDS = N_("{0} al")  # la distance d'une carte ou d'une fiche, en années-lumière
CARD_AGE_WORDS = N_("relevé {0}")
LABEL_VALUE = N_("{0} : {1}")
RACE_LABEL = N_("Course")  # la course d'une acquisition, sur sa ligne 3
MORE_REASONS_WORDS = Nn_("+ {0} raison", "+ {0} raisons")  # la ligne 7, repliée
FEWER_REASONS_WORDS = Nn_("− {0} raison", "− {0} raisons")  # et dépliée
SEPARATOR = " · "
# ce qu'il reste à faire, le premier chiffre de la ligne 3 d'une défense (renforcement utile), d'une attaque (à
# déstabiliser) ou d'une acquisition (utile) ; le temps à ton rythme suit
NEED_KEYS = ("reinforce", "undermine", "useful")
# la ligne 3 d'une carte BGS : l'influence, puis la deuxième (ou la contrôleuse, quand la faction ne contrôle pas)
BGS_KEYS: tuple[tuple[str, ...], ...] = (("influence",), ("second", "controller"))
EFFORT_LINE = "effort"  # où va un chiffre (`CardLines.placed`) : la ligne 3…
CONTEXT_LINE = "context"  # … ou la ligne 6
JURISDICTION = "jurisdiction"  # un avertissement de `strategy.card_warnings`, et non d'une raison
ZERO_SHARE = 1e-9  # une part de course nulle : pas un point de progression


@dataclass(slots=True)
class CardLines:
    """Les lignes d'une carte, rendues dans une langue : ce que montre `strategy_qt.CardWidget` (et, lignes 1 à 4, la
    carte compacte de « Tes cibles »). `effort` : les rangées de la ligne 3, chacune des paires (libellé, valeur), un
    libellé vide pour une valeur qui suit la précédente ; `warning_kinds` : d'où vient chaque avertissement
    (« jurisdiction », ou la sorte de sa raison) ; `placed` : la ligne de chaque chiffre de `card["metrics"]`, par son
    rang (`EFFORT_LINE` ou `CONTEXT_LINE`)."""

    severity: str  # la clé de gravité (« critique »…), qui donne la couleur
    priority: str  # son mot, en capitales
    mark: str  # « ★ », « ☆ » ou rien
    name: str
    distance: str  # « 29 al », ou rien
    headline: str
    age: str  # « relevé il y a 3 h », ou rien
    stale: bool  # l'âge du relevé dépasse `stale_hours`
    effort: list[list[tuple[str, str]]] = field(default_factory=list)
    action: str = ""  # la première consigne, sans sa flèche
    warnings: list[str] = field(default_factory=list)
    warning_kinds: list[str] = field(default_factory=list)
    context: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)  # les raisons de la ligne 7
    placed: dict[int, str] = field(default_factory=dict)


def _distance_text(value: int | float, lang: Lang) -> str:
    """Group native metrics in the supplied language, retaining subclass formatting."""
    if type(value) is int or type(value) is float:
        text = f"{value:,.0f}"
        return text.replace(",", i18n.THIN_SPACE) if lang.source else text
    return f"{value:.0f}"


def card_lines(
    card: Mapping[str, Any], *, stale_hours: float, lang: Lang | None = None, code: str | None = None
) -> CardLines:
    """Les sept lignes d'une carte (`strategy.Card.as_dict`, ou relue en JSON), dans la langue `lang` (celle de la
    fenêtre par défaut) et les termes du client `code` (les termes d'affichage par défaut)."""
    lang = control_units(lang or i18n.interface())
    code = code or terms.language()

    def text(value: Any) -> str:
        return say(value, lang, code)

    severity = str(card.get("severity") or "")
    priority = lang.tr(strategy.SEVERITY_LABELS[severity]) if severity in strategy.SEVERITY_LABELS else severity
    distance = card.get("distance_ly")
    age = card.get("age_hours")
    lines = CardLines(
        severity=severity,
        priority=priority.upper(),
        mark=strategy.target_mark(card.get("target")).strip(),
        name=str(card.get("name") or ""),
        distance=lang.tr(DISTANCE_WORDS).format(_distance_text(distance, lang))
        if isinstance(distance, int | float)
        else "",
        headline=text(card.get("headline")),
        age=lang.tr(CARD_AGE_WORDS).format(say(Ago(float(age)), lang)) if isinstance(age, int | float) else "",
        stale=isinstance(age, int | float) and float(age) > stale_hours,
    )
    metrics = [Metric(*item) for item in card.get("metrics") or []]
    _effort(lines, str(card.get("kind") or "powerplay"), metrics, text, lang)
    actions = strategy.local_actions(card)
    lines.action = text(actions[0]) if actions else ""
    warned, others = strategy.split_reasons(card)
    rules = strategy.card_warnings(card, lang, code)  # la juridiction de la faction suivie (décision 6)
    lines.warnings = [*rules, *(f"{strategy.WARNING_SIGN} {text(reason.text)}" for reason in warned)]
    lines.warning_kinds = [JURISDICTION] * len(rules) + [reason.kind for reason in warned]
    _context(lines, card, metrics, text, lang)
    lines.reasons = [text(reason.text) for reason in others]
    return lines


def _zero_rival(index: int, metric: Metric, metrics: Sequence[Metric]) -> bool:
    """Une puissance rivale à 0 % dans la course, sans un point (« 0 % (0 pts) ») : regroupée, elle ne perd rien ; une
    rivale à 0 % arrondi garde ses points sur la ligne 3. La première course est la tienne, jamais regroupée."""
    first = next((i for i, m in enumerate(metrics) if m.key == "race"), None)
    share = strategy.race_share(metric)
    return index != first and share is not None and abs(share) < ZERO_SHARE


def _effort(lines: CardLines, kind: str, metrics: Sequence[Metric], text: Callable[[Any], str], lang: Lang) -> None:
    """La ligne 3, selon la sorte de la carte ; ses chiffres notés dans `placed`. Une carte BGS : l'influence, puis la
    deuxième ou la contrôleuse, chacune son libellé. Une acquisition : la course (ta puissance d'abord, les rivales
    qui ne sont pas à 0 %), puis l'effort. Toute carte Powerplay : « Effort : » ce qu'il reste à faire, puis le temps
    à ton rythme."""

    def first(*keys: str) -> int | None:
        return next((i for i, m in enumerate(metrics) if m.key in keys and i not in lines.placed), None)

    def take(index: int) -> str:
        lines.placed[index] = EFFORT_LINE
        return text(metrics[index].value)

    if kind == "bgs":
        row: list[tuple[str, str]] = []
        for keys in BGS_KEYS:
            index = first(*keys)
            if index is not None:
                row.append((text(metrics[index].label), take(index)))
        if row:
            lines.effort.append(row)
        return
    if kind == "acquisition":
        race: list[tuple[str, str]] = []
        for index, metric in enumerate(metrics):
            if metric.key == "race" and not _zero_rival(index, metric, metrics):
                race.append(("" if race else lang.tr(RACE_LABEL), f"{text(metric.label)} {take(index)}"))
        if race:
            lines.effort.append(race)
    row = []
    label = lang.tr(strategy.EFFORT_LABEL)
    need = first(*NEED_KEYS)
    if need is not None:
        row.append((label, take(need)))
    effort = first("effort")
    if effort is not None:
        row.append(("" if row else label, take(effort)))
    if row:
        lines.effort.append(row)


def _context(
    lines: CardLines, card: Mapping[str, Any], metrics: Sequence[Metric], text: Callable[[Any], str], lang: Lang
) -> None:
    """La ligne 6 : les pastilles, les chiffres que la ligne 3 ne prend pas (« libellé : valeur »), puis les rivaux à
    0 % d'une course regroupés (« Yuri Grom, Archon Delaine : 0 % »)."""
    pieces = [shown for shown in (text(badge) for badge in card.get("badges") or []) if shown]
    zero: list[str] = []
    for index, metric in enumerate(metrics):
        if index in lines.placed:
            continue
        lines.placed[index] = CONTEXT_LINE
        if _zero_rival(index, metric, metrics):
            zero.append(text(metric.label))
            continue
        pieces.append(lang.tr(LABEL_VALUE).format(text(metric.label), text(metric.value)))
    if zero:
        pieces.append(lang.tr(LABEL_VALUE).format(", ".join(zero), say(Pct(0.0, 0), lang)))
    lines.context = pieces


def row_text(
    row: Sequence[tuple[str, str]],
    lang: Lang | None = None,
    *,
    label: Callable[[str], str] = str,
    value: Callable[[str], str] = str,
) -> str:
    """Une rangée de la ligne 3 en texte : « libellé : valeur », ou la valeur seule qui suit la précédente, séparées par
    « · » ; `label` et `value` habillent chaque morceau (la fenêtre les échappe et grise le libellé)."""
    lang = lang or i18n.interface()
    return SEPARATOR.join(
        lang.tr(LABEL_VALUE).format(label(name), value(shown)) if name else value(shown) for name, shown in row
    )


def target_card(target: Mapping[str, Any], card: Mapping[str, Any] | None) -> dict[str, Any]:
    """La carte que montre une carte compacte de « Tes cibles » : celle, la plus grave, du système (`target["card"]`),
    avec la sorte de la cible ; sans carte, ce que la cible sait (son constat, sa gravité, sa distance, sa consigne)."""
    if card is not None:
        return {**card, "target": target.get("kind")}
    return {
        "key": f"target:{target.get('address')}",
        "address": target.get("address"),
        "name": target.get("name"),
        "severity": target.get("severity") or "info",
        "headline": target.get("status"),
        "target": target.get("kind"),
        "distance_ly": target.get("distance_ly"),
        "actions": [target["action"]] if target.get("action") else [],
        "kind": "powerplay",
    }
