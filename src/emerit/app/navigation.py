"""Où tu es, et d'où tu viens : l'historique de la fenêtre.

Une fiche s'ouvre par `MainWindow.open_system`, depuis toute liste. Avant d'ouvrir, la fenêtre note où tu es (une
`Location` : l'écran, sa page, le système de la page ou la ligne choisie, le défilement) et l'empile ; le retour dépile
et rétablit tout cela, la ligne retrouvée par son adresse (la liste a pu se recharger entre l'aller et le retour). Ce
module ne connaît pas Qt : il dit ce qu'un retour annonce, son libellé et son infobulle."""

from __future__ import annotations

from dataclasses import dataclass

from emerit.i18n import N_, tr

HISTORY_LIMIT = 20  # au-delà, le plus ancien endroit s'oublie

# les pages d'un écran qui ont un nom à elles : les sous-onglets de Stratégie, l'onglet des sessions du Bilan ; une
# page de section de Stratégie porte le sien (`Location.title`)
PAGE_NAMES = {
    "plan": N_("Plan"),
    "table:tick": N_("Au tick"),
    "table:power": N_("Puissance"),
    "table:faction": N_("Faction"),
    "table:targets": N_("Cibles"),
    "sessions": N_("Sessions de minage"),  # l'onglet du Bilan
    "bgs": N_("Factions (BGS)"),
}
BACK_WORDS = N_("← {0}")
BACK_PAGE_WORDS = N_("← {0} › {1}")
BACK_SCREEN_TIP = N_("Revient à l'écran {0}, d'où tu as ouvert cette fiche")
BACK_PAGE_TIP = N_("Revient à la page {1} de l'écran {0}, d'où tu as ouvert cette fiche")
BACK_SHEET_TIP = N_("Revient à la fiche de {0}, d'où tu as ouvert celle-ci")
BACK_DASHBOARD_TIP = N_("Revient au tableau de bord de l'écran Stratégie")

# les pages qui montrent un système : la fiche consultée (l'écran Stratégie n'a plus de fiche)
SHEET_PAGES = frozenset({"consulted"})


@dataclass(frozen=True, slots=True)
class Location:
    """Un endroit de la fenêtre. `screen` : la clé de l'écran (`present.SCREENS`) ; `page` : sa page, None pour la
    page d'entrée (Ici qui suit ta position, le tableau de bord de Stratégie), « consulted » ou « detail » pour une
    fiche, « table:{genre} » pour une page de Stratégie ; `address` et `name` : le système de la fiche, ou la ligne
    choisie d'une liste ; `scroll` : la position de la barre de défilement verticale de la liste ou de la page ;
    `row` : la clé de la ligne choisie quand l'adresse ne suffit pas à la retrouver (les sessions d'un même système) ;
    `facet` : la facette d'une fiche consultée, qu'elle retrouve au retour ; `title` : le nom traduit d'une page qui
    n'a pas de nom fixe (la page « Tout voir » d'une section de Stratégie), que son retour dit."""

    screen: str
    page: str | None = None
    address: int | None = None
    name: str | None = None
    scroll: int = 0
    row: str | None = None  # la clé de la ligne choisie, quand plusieurs lignes ont le même système (une session)
    facet: str | None = None  # la facette d'une fiche consultée
    title: str | None = None  # le nom d'une page sans nom fixe (une section de Stratégie)
    allow_enrichment: bool = True  # a local sheet stays local when restored from the history
    ground_body: str | None = None  # full body name, scoped to this location's address
    activity_anchor: str | None = None  # a reading position on this system's What to do facet

    @property
    def sheet(self) -> bool:
        return self.page in SHEET_PAGES


def back_text(location: Location | None, screen_name: str, *, current: int | None = None) -> tuple[str, str]:
    """Le libellé du retour vers `location` et son infobulle ; `screen_name` : le nom de son écran, traduit
    (`present.screen`) ; `current` : le système de la fiche qui porte ce retour. Une fiche d'un autre système se nomme
    par lui (« ← HR 1919 ») ; une fiche du même système, par son écran (« ← Ici ») : son nom ne dirait rien. Sans
    endroit où revenir (une fiche ouverte sans passer par l'historique), le retour d'une fiche de Stratégie mène à son
    tableau de bord."""
    if location is None:
        return tr(BACK_WORDS).format(screen_name), tr(BACK_DASHBOARD_TIP)
    if location.sheet and location.name and location.address != current:
        return tr(BACK_WORDS).format(location.name), tr(BACK_SHEET_TIP).format(location.name)
    named = PAGE_NAMES.get(location.page or "")
    page = tr(named) if named else location.title
    if page:
        return tr(BACK_PAGE_WORDS).format(screen_name, page), tr(BACK_PAGE_TIP).format(screen_name, page)
    return tr(BACK_WORDS).format(screen_name), tr(BACK_SCREEN_TIP).format(screen_name)


def push(history: list[Location], location: Location) -> None:
    """Empile un endroit ; deux fois le même de suite ne compte qu'une fois, et l'historique garde les
    `HISTORY_LIMIT` derniers."""
    if history and history[-1] == location:
        return
    history.append(location)
    del history[:-HISTORY_LIMIT]
