# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Destinations : les colonnes, le détail d'une ligne et les vues, sans Qt.

Les colonnes de la table restent positionnelles (`present.COLUMN_KEYS` : un en-tête trie une clé) ; elles se rangent
en cinq groupes, Essentiel, Powerplay, Minage, Vente et Vérification. Tu choisis celles qui se montrent (« Colonnes ▾ »,
mémoire `ui:candidates_columns`) ; le masquage du minage s'y ajoute : sans minage pratiqué, ses colonnes restent
masquées, ton choix gardé. Une base neuve part des colonnes par défaut ; une base qui a déjà
une mémoire des Destinations (un tri, un filtre, des largeurs) garde ses colonnes au premier lancement, et la barre
d'état le dit une fois.

Le panneau de détail montre la ligne choisie en entier, par groupe : chaque cellule et son infobulle
(`present.candidate_tooltips`), chaque paragraphe une fois. Il se fait de la ligne en mémoire, jamais de
`engine.guide()`, qui demanderait un enrichissement Spansh. Sa prose reste celle des
infobulles, française ; ses titres et ses libellés suivent la langue de l'interface.

Une vue réunit un filtre (sans la recherche par nom), un tri et des colonnes, sous un nom : cinq vues fournies (décision
18, à ajuster à l'usage) et les tiennes (`ui:candidates_views`), la courante (`ui:candidates_view`)."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from emerit import checks as candidate_checks
from emerit import i18n, terms
from emerit.app import present
from emerit.candidates import activity_label, exclusion_reason, is_chosen
from emerit.i18n import N_, Lang, tr
from emerit.rules import MINING_ACTIVITY, GameRules
from emerit.sheet import HTML_COLORS, activity_detail

# --- les colonnes ---------------------------------------------------------------------------------------------------

# les cinq groupes et leurs colonnes, dans l'ordre du sélecteur (spécification 11.2) ; la table garde l'ordre de ses
# colonnes (« Puissance » et « État », « Station » et « Pad » y restent voisines)
COLUMN_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("essential", ("score", "doing", "system", "copy", "ship", "distance", "status")),
    ("powerplay", ("power", "state", "activity", "front", "penalties", "population", "carrier")),
    ("mining", ("per_ton", "site", "hotspots", "overlap", "res", "share", "rate")),
    ("sale", ("commodity", "station", "pad", "price", "demand", "observed", "bgs")),
    ("checks", ("verif", "rank", "notes")),
)
GROUP_KEYS: Mapping[str, tuple[str, ...]] = dict(COLUMN_GROUPS)
assert sorted(key for _group, keys in COLUMN_GROUPS for key in keys) == sorted(present.COLUMN_KEYS)
GROUP_TITLES: Mapping[str, str] = {
    "essential": N_("Essentiel"),
    "powerplay": N_("Powerplay"),
    "mining": N_("Minage"),
    "sale": N_("Vente"),
    "checks": N_("Vérification"),
}
ALL_COLUMNS = frozenset(present.COLUMN_KEYS)
ALWAYS_SHOWN = frozenset({"system"})  # le système : la ligne n'aurait plus de nom


def columns_of(*groups: str) -> frozenset[str]:
    """Les colonnes de ces groupes."""
    return frozenset(key for group in groups for key in GROUP_KEYS[group])


# Default view for a new database.
DEFAULT_COLUMNS = columns_of("essential") | {"power", "state", "res", "commodity", "station", "pad"}
# les préréglages de « Colonnes ▾ » : Minage avec ce qui se vend (un minerai sans acheteur ne rapporte rien)
PRESETS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("essential", N_("Essentiel"), columns_of("essential")),
    ("mining", N_("Minage"), columns_of("essential", "mining", "sale")),
    ("powerplay", N_("Powerplay"), columns_of("essential", "powerplay")),
    ("all", N_("Tout"), ALL_COLUMNS),
)
PRESET_TIPS: Mapping[str, str] = {
    "essential": N_("Le rendement, l'activité, le système, sa distance et son statut"),
    "mining": N_("L'essentiel, le site de minage et la vente"),
    "powerplay": N_("L'essentiel et le contexte Powerplay : puissance, état, effet, front, pénalités, population"),
    "all": N_("Toutes les colonnes du classement"),
}
# le nom d'une colonne dans le sélecteur : celui de son en-tête, sauf ⧉ (sans en-tête) et « # », qui disent ce
# qu'elles sont
PICKER_LABELS: Mapping[str, str] = {"copy": N_("Copier le nom"), "rank": N_("# (rang)")}
COLUMNS_KEY = "candidates_columns"  # méta `ui:` : chaque colonne → montrée
# les mémoires des Destinations d'avant la tranche : l'une d'elles dit une base où tu as déjà regardé la table
EXISTING_KEYS = (
    "candidates_filter",
    "candidates_sort",
    "candidates_column_widths",
    "candidates_widths",
    "candidates_limit",
    "candidates_filters_open",
)
COLUMNS_NEWS = N_(
    "Nouveau : choisis tes colonnes, « Colonnes ▾ » (toutes restent affichées tant que tu n'y touches pas)"
)


def column_label(key: str, *, lang: Lang | None = None) -> str:
    """Le nom d'une colonne dans le sélecteur et le détail, dans la langue de l'interface."""
    translate = lang.tr if lang is not None else tr
    if key in PICKER_LABELS:
        return translate(PICKER_LABELS[key])
    return translate(present.CANDIDATE_COLUMNS[present.COLUMN_INDEX[key]])


def resolve_columns(choices: Mapping[str, bool]) -> frozenset[str]:
    """Les colonnes montrées d'après tes choix (clé → montrée) : une clé inconnue ne compte pas, une colonne absente
    des choix (nouvelle) prend son défaut, le système est toujours là."""
    return frozenset(key for key in present.COLUMN_KEYS if choices.get(key, key in DEFAULT_COLUMNS)) | ALWAYS_SHOWN


def read_columns(stored: str | None) -> frozenset[str] | None:
    """La mémoire `ui:candidates_columns` (un objet clé → montrée) lue en colonnes montrées ; None sans mémoire
    lisible."""
    if not stored:
        return None
    try:
        data = json.loads(stored)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return resolve_columns({str(key): value for key, value in data.items() if isinstance(value, bool)})


def write_columns(shown: Collection[str]) -> str:
    """La mémoire des colonnes : chaque colonne d'aujourd'hui, montrée ou non (une colonne née plus tard prendra son
    défaut)."""
    return json.dumps({key: key in shown or key in ALWAYS_SHOWN for key in present.COLUMN_KEYS})


def first_columns(memories: Mapping[str, str | None]) -> tuple[frozenset[str], bool]:
    """Sans mémoire de colonnes : une base qui a déjà une mémoire des Destinations (`EXISTING_KEYS`) garde toutes ses
    colonnes (le préréglage Tout ; rien ne change au premier lancement) et le dira une fois (vrai) ; une base neuve
    part du défaut, qui tient à 1 536 px."""
    if any(memories.get(key) for key in EXISTING_KEYS):
        return ALL_COLUMNS, True
    return DEFAULT_COLUMNS | ALWAYS_SHOWN, False


def shown_columns(chosen: Collection[str], *, mining: bool) -> frozenset[str]:
    """Les colonnes à l'écran : ton choix, sans celles du minage quand il n'est pas pratiqué
    (`present.MINING_COLUMNS`)."""
    return frozenset(key for key in chosen if mining or key not in present.MINING_COLUMNS) | ALWAYS_SHOWN


def preset_of(chosen: Collection[str]) -> str | None:
    """Le préréglage que ton choix de colonnes est exactement, ou None."""
    wanted = frozenset(chosen) | ALWAYS_SHOWN
    return next((key for key, _label, keys in PRESETS if keys | ALWAYS_SHOWN == wanted), None)


def columns_words(columns: Collection[str]) -> str:
    """Des colonnes en mots, dans l'ordre des groupes : un groupe entier par son nom, sinon ses colonnes une à une
    (« Essentiel, Effet, Pénal., Taux »)."""
    chosen = frozenset(columns)
    words: list[str] = []
    for group, keys in COLUMN_GROUPS:
        if all(key in chosen for key in keys):
            words.append(tr(GROUP_TITLES[group]))
        else:
            words.extend(column_label(key) for key in keys if key in chosen)
    return ", ".join(words)


# --- les vues -------------------------------------------------------------------------------------------------------

VIEWS_KEY = "candidates_views"  # méta `ui:` : tes vues, une liste [{"name", "filter", "sort", "columns"}]
VIEW_KEY = "candidates_view"  # méta `ui:` : la vue courante (sa clé), vide sans vue
MINE = "mine:"  # la clé d'une de tes vues : ce préfixe et son nom (une vue fournie a sa clé à elle)
NAME_MAX = 40  # un nom de vue au plus long ; au-delà, coupé à la saisie
VIEW_WORDS = N_("Vue : {0}")
NO_VIEW_WORDS = N_("aucune")
MODIFIED_WORDS = N_("{0} (modifiée)")


@dataclass(frozen=True)
class View:
    """Une vue : `key` (« near_mining »… pour une vue fournie, « mine:{nom} » pour une des tiennes), `name` (une vue
    fournie : marqué `N_`, traduit à l'affichage ; la tienne : son nom tel que tu l'as saisi), son filtre
    (`CandidateFilter.as_dict()`, sans la recherche), son tri (`present.encode_sort`), ses colonnes."""

    key: str
    name: str
    filter: dict[str, Any] = field(default_factory=dict)
    sort: str = ""
    columns: frozenset[str] = DEFAULT_COLUMNS

    @property
    def provided(self) -> bool:
        return not self.key.startswith(MINE)

    def title(self) -> str:
        return tr(self.name) if self.provided else self.name

    def spec(self) -> present.CandidateFilter:
        """Son filtre, prêt pour `_restore_filter` : la recherche vide."""
        return replace(present.CandidateFilter.from_dict(dict(self.filter)), search="")

    def sort_spec(self) -> present.SortSpec:
        return present.parse_sort(self.sort)


def filter_dict(spec: present.CandidateFilter) -> dict[str, Any]:
    """Un filtre tel qu'une vue le garde et le compare : tous ses champs, sans la recherche par nom (taper un nom pour
    trouver une ligne ne fait pas une autre vue)."""
    return {name: value for name, value in spec.as_dict().items() if name != "search"}


def _provided(key: str, name: str, sort: present.SortSpec, columns: Iterable[str], **changes: Any) -> View:
    """Une vue fournie : le filtre par défaut de la fenêtre (500 AL, non écartés, celui de « Tout effacer ») avec ce qui
    la fait, sous la forme exacte que l'écran relit (un statut choisi n'écarte rien d'autre)."""
    spec = replace(present.UI_DEFAULT_FILTER, **changes)
    return View(key, name, filter_dict(spec), present.encode_sort(sort), frozenset(columns) | ALWAYS_SHOWN)


# les vues fournies (spécification 11.4 ; décision 18 : à ajuster à l'usage)
PROVIDED_VIEWS: tuple[View, ...] = (
    _provided(
        "near_mining",
        N_("Minage près de moi"),
        (("score", True),),
        columns_of("essential", "mining", "sale"),
        doing=MINING_ACTIVITY,
        max_distance=200.0,
    ),
    _provided(
        "best_rate",
        N_("Meilleur multiplicateur"),
        (("rate", True), ("score", True)),
        columns_of("essential") | {"rate", "penalties", "activity"},
        doing=MINING_ACTIVITY,
    ),
    _provided(
        "fresh_prices", N_("Prix frais"), (("score", True),), columns_of("essential", "sale"), max_age_hours=24.0
    ),
    _provided(
        "check_near",
        N_("À confirmer près de moi"),
        (("distance", False),),
        columns_of("essential", "checks"),
        status="à vérifier",
        hide_excluded=False,
        max_distance=100.0,
    ),
    _provided(
        "bounties",
        N_("Chasse aux primes"),
        (("score", True),),
        columns_of("essential", "powerplay") | {"res"},
        doing="bounty_hunting",
    ),
)
# l'activité dont chaque vue fournie a besoin : sans elle pratiquée, la vue ne trouve rien, et son entrée le dit
VIEW_ACTIVITIES: Mapping[str, str] = {
    "near_mining": MINING_ACTIVITY,
    "best_rate": MINING_ACTIVITY,
    "bounties": "bounty_hunting",
}


def read_views(stored: str | None) -> list[View]:
    """Tes vues (`ui:candidates_views`) ; une entrée illisible ne compte pas, une clé de filtre inconnue non plus (son
    champ prend sa valeur par défaut), un tri illisible devient le classement conseillé, deux vues du même nom n'en font
    qu'une (la dernière)."""
    if not stored:
        return []
    try:
        data = json.loads(stored)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    views: dict[str, View] = {}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        name = clean_name(entry.get("name"))
        if not name:
            continue
        spec = present.CandidateFilter.from_dict(entry.get("filter") if isinstance(entry.get("filter"), dict) else {})
        columns = entry.get("columns")
        shown = resolve_columns(
            {str(k): v for k, v in columns.items() if isinstance(v, bool)} if isinstance(columns, dict) else {}
        )
        sort = present.encode_sort(present.parse_sort(str(entry.get("sort") or "")))
        views[name] = View(MINE + name, name, filter_dict(spec), sort, shown)
    return list(views.values())


def write_views(views: Sequence[View]) -> str:
    return json.dumps(
        [
            {
                "name": view.name,
                "filter": view.filter,
                "sort": view.sort,
                "columns": {key: key in view.columns for key in present.COLUMN_KEYS},
            }
            for view in views
            if not view.provided
        ],
        ensure_ascii=False,
    )


def clean_name(text: Any) -> str:
    """Un nom de vue saisi : ses espaces resserrées, borné à NAME_MAX caractères."""
    return " ".join(str(text or "").split())[:NAME_MAX]


def name_problem(name: str) -> str | None:
    """Pourquoi un nom ne peut pas être celui d'une de tes vues, ou None : vide, ou celui d'une vue fournie (dans la
    langue de l'interface ou sous son nom d'origine)."""
    if not name:
        return tr("donne un nom à ta vue")
    folded = name.casefold()
    for view in PROVIDED_VIEWS:
        if folded in (view.title().casefold(), view.name.casefold()):
            return tr("« {0} » est le nom d'une vue fournie : choisis-en un autre").format(name)
    return None


def find_view(key: str | None, mine: Sequence[View]) -> View | None:
    """La vue de cette clé, fournie ou tienne ; None sans clé ou pour une vue qui n'existe plus."""
    if not key:
        return None
    return next((view for view in (*PROVIDED_VIEWS, *mine) if view.key == key), None)


def saved(
    mine: Sequence[View], name: str, spec: present.CandidateFilter, sort: present.SortSpec, columns: Collection[str]
) -> list[View]:
    """Tes vues après « Enregistrer la vue… » sous ce nom : une vue du même nom est remplacée (à sa place), sinon la
    nouvelle s'ajoute à la fin."""
    view = View(MINE + name, name, filter_dict(spec), present.encode_sort(sort), frozenset(columns) | ALWAYS_SHOWN)
    out = [view if old.name == name else old for old in mine]
    return out if any(old.name == name for old in mine) else [*out, view]


def removed(mine: Sequence[View], key: str) -> list[View]:
    return [view for view in mine if view.key != key]


def is_modified(view: View, spec: present.CandidateFilter, sort: present.SortSpec, columns: Collection[str]) -> bool:
    """La vue a-t-elle été retouchée : son filtre (sans la recherche), son tri ou ses colonnes ne sont plus ceux de
    l'écran."""
    return (
        view.filter != filter_dict(spec)
        or view.sort_spec() != tuple(sort)
        or view.columns | ALWAYS_SHOWN != frozenset(columns) | ALWAYS_SHOWN
    )


def view_label(view: View | None, *, modified: bool) -> str:
    """Le texte du bouton : « Vue : Minage près de moi », « Vue : Minage près de moi (modifiée) », « Vue : aucune »."""
    if view is None:
        return tr(VIEW_WORDS).format(tr(NO_VIEW_WORDS))
    name = view.title()
    return tr(VIEW_WORDS).format(tr(MODIFIED_WORDS).format(name) if modified else name)


def filter_words(spec: present.CandidateFilter) -> list[str]:
    """Le filtre d'une vue en mots : la distance, puis ce qui s'écarte du filtre par défaut (statut, activité en tête,
    puissance, RES, pad), puis les puces des filtres avancés."""
    words = [
        tr("≤ {0} AL").format(present.amount_text(float(spec.max_distance)))
        if spec.max_distance
        else tr("toutes les distances")
    ]
    status = present.status_filter_value(spec)
    if status != present.status_filter_value(present.UI_DEFAULT_FILTER):
        label = dict((value, text) for text, value in present.status_filter_items()).get(status, status)
        words.append(tr("statut : {0}").format(label))
    if spec.doing:
        words.append(tr("activité en tête : {0}").format(present.activity_short(spec.doing)))
    if spec.power:
        words.append(tr("puissance : {0}").format(spec.power))
    elif spec.power_not:
        words.append(tr("toutes les puissances sauf la tienne"))
    if spec.res:
        words.append(tr("RES : {0}").format(tr("connu") if spec.res == "any" else present.res_level_text(spec.res)))
    if spec.pad_min:
        words.append(tr("pad : {0}").format(spec.pad_min))
    words.extend(chip["text"] for chip in present.filter_chips(spec, mining=True))
    return words


def view_summary(view: View) -> str:
    """Ce que fait une vue, en une infobulle : son filtre, son tri et ses colonnes."""
    return "\n".join(
        (
            " · ".join(filter_words(view.spec())),
            tr("tri : {0}").format(present.sort_label(view.sort_spec())),
            tr("colonnes : {0}").format(columns_words(view.columns)),
        )
    )


# --- le panneau de détail -------------------------------------------------------------------------------------------

# Column details follow the winning activity and any confirmed exclusions.
DETAIL_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("yield", N_("Rendement"), ("score", "doing", "rank")),
    ("site", N_("Site"), ("site", "hotspots", "overlap", "res", "share", "rate")),
    ("sale", N_("Vente"), ("commodity", "per_ton", "station", "price", "demand", "observed", "bgs")),
    ("powerplay", N_("Powerplay"), ("power", "state", "activity", "front", "penalties", "population", "carrier")),
    ("checks", N_("Vérifications"), ("verif", "status")),
)
NOTES_TITLE = N_("Reste à faire et notes")
# le libellé d'une cellule dans le détail : celui de son en-tête, en entier là où l'en-tête abrège
DETAIL_LABELS: Mapping[str, str] = {
    "per_ton": N_("Mérites/t du minerai"),
    "carrier": N_("Stronghold Carrier"),
    "rank": N_("Rang"),
    "overlap": N_("Hotspot + RES"),
    "station": N_("Station et pad"),
    "penalties": N_("Pénalités"),
    "population": N_("Population"),
}
# une cellule qui ne dit rien : sans infobulle, sa ligne n'a pas sa place dans le détail
EMPTY_VALUES = frozenset({"", "-", "–", "?"})
NO_ROW_WORDS = N_("Choisis une ligne de la table : son détail s'affiche ici, sans ouvrir sa fiche.")


@dataclass(frozen=True)
class DetailLine:
    """Une cellule dans le détail : son libellé, sa valeur, et les paragraphes de son infobulle pas encore dits."""

    label: str
    value: str
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class DetailGroup:
    key: str
    title: str
    lines: tuple[DetailLine, ...] = ()
    checks: tuple[str, ...] = ()  # « Reste à faire et notes » : ce qui reste à confirmer sur place, puis les notes
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Detail:
    """Le détail d'une ligne : son système (nom, adresse), ce que l'infobulle du système dit de lui (distance,
    sécurité), puis ses groupes."""

    name: str
    address: int | None
    facts: tuple[str, ...] = ()
    groups: tuple[DetailGroup, ...] = ()

    def paragraphs(self) -> list[str]:
        """Chaque paragraphe du détail, dans l'ordre (tests, captures)."""
        out = list(self.facts)
        for group in self.groups:
            for line in group.lines:
                out.extend(line.notes)
            out.extend((*group.checks, *group.notes))
        return out


COMMAND_IN_PARENTHESES = re.compile(r"\s*\([^()]*`[^()]*\)")
COMMAND_AT_END = re.compile(r"\s*:[^:]*`[^:]*$")


def clean_paragraph(text: str) -> str:
    """Hide terminal hints in legacy tooltip prose without inferring a task or a collection request."""
    return " ; ".join(
        COMMAND_AT_END.sub("", COMMAND_IN_PARENTHESES.sub("", part)).strip() for part in text.split(" ; ")
    ).strip()


def paragraphs(text: str | None) -> list[str]:
    """Les paragraphes d'une infobulle, une ligne chacun, nettoyés de leurs commandes de terminal."""
    return [cleaned for part in str(text or "").split("\n") if (cleaned := clean_paragraph(part.strip()))]


def destination_facet(row: Mapping[str, Any]) -> str:
    """Open the activity that supplied this destination's rate."""
    return "todo" if row.get("best_activity") not in (None, MINING_ACTIVITY) else "mining"


def candidate_detail(
    candidate: Mapping[str, Any],
    rules: GameRules,
    now: datetime | None = None,
    *,
    mining: bool = True,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Detail:
    """Le détail d'une ligne des Destinations, de la ligne en mémoire seule (aucune lecture de la base, aucune demande
    au réseau) : chaque cellule avec son infobulle, par groupe, chaque paragraphe une fois (le premier groupe qui le
    dit le garde : la définition de la BFP, sous « Front », ne revient pas sous « Pénalités »). Sans minage pratiqué,
    les cellules du minage n'y sont pas, comme leurs colonnes. Aucune commande de terminal (`clean_paragraph`), pas
    plus dans le reste à faire et les notes que dans les infobulles qui les citent."""
    row = dict(candidate)
    translate = lang.tr if lang is not None else tr
    code = terms_code if lang is not None else None
    cells = present.candidate_row(row, now, lang=lang, terms_code=code)
    tips = present.candidate_tooltips(row, rules, now, lang=lang, terms_code=terms_code)
    seen: set[str] = set()

    def fresh(text: str | None) -> tuple[str, ...]:
        kept = []
        for part in paragraphs(text):
            if part not in seen:
                seen.add(part)
                kept.append(part)
        return tuple(kept)

    facts = fresh("\n".join(present.system_facts(row, lang=lang, terms_code=code)))
    groups: list[DetailGroup] = []
    ui = lang or i18n.interface()
    client = terms_code or terms.current()
    blocked = []
    if reason := exclusion_reason(row, lang=ui, terms_code=client):
        blocked.append(reason)
    for activity in row.get("activity_scores") or ():
        if activity.get("blocked") and is_chosen(activity, row.get("chosen_activities")):
            name = activity_label(activity, lang=client)
            explanation = activity_detail(activity, lang=ui, terms_code=client)
            blocked.append(f"{name} — {explanation}" if explanation else name)
    summary = present.destination_score_summary(row, lang=ui, terms_code=client)
    warning = (
        ui.tr("Chiffres calculés avant le choix de marché enregistré.") if row.get("market_selection_pending") else ""
    )
    if summary:
        groups.append(
            DetailGroup("basis", translate(N_("Pourquoi ce chiffre")), notes=fresh("\n".join((warning, *summary))))
        )
    if blocked:
        groups.append(
            DetailGroup("blocked", translate(N_("Ce qui annule ici")), notes=fresh("\n".join((warning, *blocked))))
        )
    for key, title, columns in DETAIL_GROUPS:
        lines = []
        score_notes = ()
        for column in columns:
            if not mining and column in present.MINING_COLUMNS:
                continue
            index = present.COLUMN_INDEX[column]
            value = cells[index]
            if column == "station" and value not in EMPTY_VALUES:
                value = translate(N_("{0} · pad {1}")).format(value, cells[present.COLUMN_INDEX["pad"]])
            notes = fresh(tips[index])
            if summary and column == "score":
                # Its rate and outfit already head the detail. Keep the longer explanation below them.
                score_notes = notes
                continue
            if column == "station":
                notes += fresh(tips[present.COLUMN_INDEX["pad"]])
            if value.strip() in EMPTY_VALUES and not notes:
                continue
            label = translate(DETAIL_LABELS[column]) if column in DETAIL_LABELS else column_label(column, lang=lang)
            lines.append(DetailLine(label, value or "-", notes))
        if lines or score_notes:
            groups.append(DetailGroup(key, translate(title), tuple(lines), notes=score_notes))
    checks = fresh("\n".join(point.display for point in candidate_checks.points(row)))
    reasons = fresh("\n".join(str(item) for item in row.get("reasons") or []))
    if checks or reasons:
        groups.append(DetailGroup("notes", translate(NOTES_TITLE), checks=checks, notes=reasons))
    address = row.get("system_address")
    return Detail(
        str(row.get("system_name") or ""), int(address) if address is not None else None, facts, tuple(groups)
    )


def detail_html(detail: Detail, colors: Mapping[str, str] | None = None) -> str:
    """Le détail en HTML (le sous-ensemble de Qt) : un sommaire de ses groupes (des liens vers leurs ancres), ce que dit
    le système, puis chaque groupe, une ligne par cellule (son libellé, sa valeur en gras, ses paragraphes dessous)."""
    e = html.escape
    ink = {**HTML_COLORS, **(colors or {})}
    out: list[str] = []
    if len(detail.groups) > 1:
        links = " · ".join(
            f'<a href="#{e(group.key)}" style="color:{ink["heading"]}">{e(group.title)}</a>' for group in detail.groups
        )
        out.append(f'<p style="margin:0 0 4px 0">{links}</p>')
    if detail.facts:
        out.append(f'<p style="margin:0 0 4px 0; color:{ink["muted"]}">{e(" · ".join(detail.facts))}</p>')
    for group in detail.groups:
        out.append(
            f'<h3 style="margin:8px 0 2px 0; color:{ink["heading"]}"><a name="{e(group.key)}"></a>{e(group.title)}</h3>'
        )
        if group.lines:
            out.append('<table cellspacing="0" cellpadding="2">')
            for line in group.lines:
                body = "".join([f"<b>{e(line.value)}</b>", *(f"<br>{e(note)}" for note in line.notes)])
                out.append(
                    f'<tr><td valign="top" style="color:{ink["muted"]}"><b>{e(line.label)}</b>&nbsp;&nbsp;</td>'
                    f"<td>{body}</td></tr>"
                )
            out.append("</table>")
        if group.checks:
            out.append('<p style="margin:2px 0">' + "<br>".join(f"☐ {e(item)}" for item in group.checks) + "</p>")
        if group.notes:
            out.append(
                '<ul style="margin:2px 0 2px 18px">' + "".join(f"<li>{e(item)}</li>" for item in group.notes) + "</ul>"
            )
    return "\n".join(out)
