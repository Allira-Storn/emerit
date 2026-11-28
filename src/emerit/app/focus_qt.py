# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""L'encadré « Cible Powerplay de {puissance}, jour par jour » (29 septembre 2026 ; nommé et signé du viseur le 30),
dans la fiche d'un système (écran Stratégie) et dans la ligne « Relevés » de l'écran Ici : les jours où tu as
déstabilisé ce système, la case de chacun (« ⌖ ciblé par {puissance} aujourd'hui » pour le jour en cours, « ciblé par
{puissance} ce jour-là » pour les autres), ce que les compteurs en disent (`emerit.focus`) et, quand ils disent le
contraire de ta case, la proposition, son enjeu et ses deux boutons. Le pictogramme de cette cible (`FocusMark`, le
viseur dessiné par `theme.focus_mark`) et la légende des signes (`SignLegend` : ★ d'escadron, ☆ perso, viseur) vivent
ici : la cible de la puissance ne se confond jamais avec celles que tu choisis. Rien ne s'applique sans un clic, et
chaque case s'applique au clic : cocher, confirmer, refuser. Cocher ou décocher un jour que les compteurs jugent vaut
décision : confirmée si tu suis leur preuve ; gardée contre eux sinon (le refus se garde), et la ligne le dit tant que
leur preuve la contredit, avec le bouton qui y revient.

Le calcul vit dans `emerit.focus` (sans Qt, testé seul) et passe par le moteur ; ce module l'affiche et rend tes
décisions à `on_decide(Decision)`, qui les écrit par le moteur (`AppEngine.set_system_focus`)."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import focus, i18n, tracking
from emerit.app import present, theme
from emerit.app.fit import ElidedLabel, FlowLayout, rich
from emerit.app.present import LEGEND_FOCUS_TIP, LEGEND_PERSO, LEGEND_PERSO_TIP, LEGEND_SQUAD, LEGEND_SQUAD_TIP
from emerit.i18n import N_, tr
from emerit.powerplay import FOCUS_MARK, focus_name, power_words
from emerit.storage import repo
from emerit.tracking import THIN_SPACE

# les jours les plus récents toujours ouverts ; les plus anciens sans rien à décider se replient
RECENT_DAYS = 3
FOLD_CLOSED, FOLD_OPEN = "▸ {0}", "▾ {0}"

# les textes, en français (source des chaînes), traduits à l'affichage
# {0} : le nom de la cible, majuscule en tête (« Cible Powerplay d'Arissa Lavigny-Duval ») ; le viseur le précède
TITLE = N_("{0}, jour par jour")
MARK_SIZE = 16  # le viseur du titre, en pixels ; 14 dans une ligne de texte (pastille, légende)
LINE_MARK_SIZE = 14
MERITS_WORDS = N_("{0} mérites de déstabilisation, {1}")
GAIN_WORDS = N_("1 gain")
GAINS_WORDS = N_("{0} gains")
NO_GAIN_WORDS = N_("aucun gain ce jour")
FOLD_ONE_WORDS = N_("1 autre jour, sans proposition")
FOLD_WORDS = N_("{0} autres jours, sans proposition")
FOLD_TIP = N_("Les jours plus anciens où rien n'est à décider : leur case, leurs mérites, la preuve des compteurs")
# {0} : ta puissance (« Arissa Lavigny-Duval ») ; la case du jour porte le viseur
CHECK_WORDS = focus.CHECK_NAME_WORDS  # « ciblé par {0} ce jour-là », que l'aide de la colonne « Ta part » cite
TODAY_CHECK_WORDS = N_("⌖ ciblé par {0} aujourd'hui")
CONFIRM_WORDS = N_("Confirmer")
REFUSE_WORDS = N_("Refuser")
RETURN_WORDS = N_("Revenir à la preuve")
CHECK_TIP = N_(
    "Coché : ce système était la {0} ce jour du jeu ; son bonus sort de tes points de déstabilisation de ce jour, de ta"
    " part et du calibrage de la loi des mérites. S'applique au clic. Suivre la preuve des compteurs la confirme ;"
    " aller contre elle garde ta case, et la ligne le dit tant que la preuve la contredit."
)
CONFIRM_TIP = N_("Applique la proposition des compteurs pour ce jour. {0}")
REFUSE_TIP = N_("Garde ta case telle qu'elle est ; la proposition ne revient plus pour ce jour")
RETURN_TIP = N_("Remet la case de ce jour comme le disent les compteurs. {0}")
CONFIRM_STAKE_WORDS = N_("Si tu confirmes : {0}.")
RETURN_STAKE_WORDS = N_("Si tu reviens à la preuve : {0}.")
# la barre d'état après une décision ; {0} : le jour, {1} : le nom de la cible avec son viseur (« ⌖ cible Powerplay
# d'Arissa Lavigny-Duval »), {2} : ta puissance
STATUS_WORDS = {
    (repo.FOCUS_CONFIRMED, True): N_("{0} : {1} confirmée ; ta part et le calibrage se recalculent"),
    (repo.FOCUS_CONFIRMED, False): N_("{0} : non ciblé par {2}, confirmé ; ta part et le calibrage se recalculent"),
    (repo.FOCUS_REFUSED, True): N_("{0} : proposition refusée, tu gardes « ciblé par {2} »"),
    (repo.FOCUS_REFUSED, False): N_("{0} : proposition refusée, tu gardes « non ciblé par {2} »"),
    (repo.FOCUS_NOTED, True): N_("{0} : ciblé par {2} ce jour-là, relevé ; ta part et le calibrage se recalculent"),
    (repo.FOCUS_NOTED, False): N_(
        "{0} : non ciblé par {2} ce jour-là, relevé ; ta part et le calibrage se recalculent"
    ),
}
# une case changée contre la preuve des compteurs, sans proposition en attente : elle s'applique, et le message dit
# contre quoi ; {1} : la force de la preuve, {2} : ta puissance
AGAINST_STATUS_WORDS = {
    True: N_(
        "{0} : ciblé par {2}, contre les compteurs ({1} : non ciblé) ; tes points de ce jour, ta part et le calibrage"
        " changent"
    ),
    False: N_(
        "{0} : non ciblé par {2}, contre les compteurs ({1} : ciblé) ; tes points de ce jour, ta part et le calibrage"
        " changent"
    ),
}
TODAY_STATUS_WORDS = N_("{0} ; le bonus de la cible Powerplay entre dans le score d'aujourd'hui")


# {4} : le nom de la cible (« cible Powerplay d'Arissa Lavigny-Duval »)
TODAY_TIP = N_(
    "À cocher quand le panneau Powerplay du jeu donne ce système comme {4} aujourd'hui (son viseur sur la carte), {0}"
    " (jour du jeu, de {1} UTC à la même heure le lendemain{2}). Le bonus « Focused Undermining » (+{3}) entre alors"
    " dans le score, sort de tes points de déstabilisation de ce jour et des ventes qui servent à calibrer la loi des"
    " mérites. Décoché : non ciblé, le cas courant (trois cibles par jour). Rien à voir avec tes cibles ★ d'escadron et"
    " ☆ perso. S'applique au clic, sans « Enregistrer »."
)
TODAY_UNCONFIRMED = N_(" ; heure du changement à confirmer")
# la pastille de la ligne « Relevés » repliée ; {0} : les jours, {1} : le nom de la cible (le viseur la précède)
CHIP_WORDS = N_("{1} proposée : {0}")
CHIP_WITHDRAW_WORDS = N_("{1} à retirer : {0}")
CHIP_TIP = N_(
    "Les compteurs de ce système montrent la {0} un jour où tu ne l'as pas relevée : ouvre la ligne « Relevés » pour"
    " confirmer ou refuser. Rien ne s'applique sans ton clic."
)
CHIP_WITHDRAW_TIP = N_(
    "Les compteurs de ce système disent qu'il n'était pas la {0} un jour où tu l'as relevée : ouvre la ligne"
    " « Relevés » pour confirmer ou refuser. Rien ne s'applique sans ton clic."
)
# la légende des signes : les trois sortes de cibles, chacune avec son signe ; {0} : le nom de la cible de la puissance
LEGEND_TIP = N_("Les signes des cibles : ★ et ☆, celles que tu choisis (écran Stratégie) ; le viseur, celle du jeu")


@dataclass(frozen=True, slots=True)
class Decision:
    """Ta décision pour un jour : la case, d'où elle vient (relevée, confirmée d'après les compteurs, gardée contre
    eux) et la preuve que tu avais sous les yeux (`focus.evidence`). `against` : une case changée contre la preuve,
    sans proposition en attente (ce n'est pas le refus d'une proposition affichée) ; `verdict`, `strength` : ce que
    disaient les compteurs."""

    day: str
    focused: bool
    origin: str
    evidence: str | None = None
    against: bool = False
    today: bool = False
    verdict: str | None = None
    strength: str | None = None
    power: str | None = None


_percent = present.focus_percent


def title_text(power: str | None) -> str:
    """« Cible Powerplay d'Arissa Lavigny-Duval, jour par jour » : le titre de l'encadré, sans son viseur."""
    name = focus_name(power, tr)
    return tr(TITLE).format(name[:1].upper() + name[1:])


def today_tip(rules: Any, now: Any, power: str | None) -> str:
    """L'infobulle de la case « ⌖ ciblé par {puissance} aujourd'hui » : le jour du jeu qu'elle relève, l'heure où il
    change (à confirmer tant que la règle ne l'est pas, `FocusRules.change_clock`) et le bonus de ta puissance."""
    settings = rules.focus
    tail = "" if settings.change_hour_confirmed else tr(TODAY_UNCONFIRMED)
    bonus = _percent(rules.focus_bonus(power, True))
    return tr(TODAY_TIP).format(
        focus.day_label(settings.day(now), i18n.interface()), settings.change_clock, tail, bonus, focus_name(power, tr)
    )


def _proposals(view: dict[str, Any], key: str) -> dict[str | None, list[str]]:
    powers = {row["day"]: row["power"] for row in view.get("days") or [] if "power" in row}
    return tracking.grouped_days(view.get(key) or [], powers, view.get("power"))


def proposed_chip(data: dict[str, Any] | None) -> str:
    """« cible Powerplay d'Arissa Lavigny-Duval proposée : 23/09 » pour la ligne « Relevés » repliée (le viseur la
    précède, `FocusMark`), « … à retirer : 22/09 » quand les compteurs disent non ciblé un jour relevé ciblé ; vide
    sans proposition."""
    view = data or {}
    probable = [str(day) for day in view.get("probable") or []]
    parts = []
    for key, words in (("proposed", CHIP_WORDS), ("withdraw", CHIP_WITHDRAW_WORDS)):
        for owner, found in _proposals(view, key).items():
            parts.append(tr(words).format(focus.days_label(found, probable, i18n.interface()), focus_name(owner, tr)))
    return " · ".join(parts)


def proposed_tip(data: dict[str, Any] | None) -> str:
    view = data or {}
    return "\n".join(
        tr(words).format(focus_name(owner, tr))
        for key, words in (("proposed", CHIP_TIP), ("withdraw", CHIP_WITHDRAW_TIP))
        for owner in _proposals(view, key)
    )


def decision(entry: dict[str, Any] | None, focused: bool, origin: str | None = None) -> Decision:
    """Ta case pour un jour, ou ton clic sur un bouton (`origin` : confirmée, refusée). Un jour que les compteurs
    jugent : la suivre confirme leur preuve, aller contre elle la garde contre eux (`against`, origine « refused » :
    la proposition inverse ne reviendra pas, la ligne dit la contradiction) ; un jour sans preuve est ton relevé. La
    preuve montrée est gardée."""
    data = entry or {}
    verdict = data.get("verdict")
    common = {
        "day": str(data.get("day") or ""),
        "focused": bool(focused),
        "today": bool(data.get("today")),
        "verdict": verdict,
        "strength": data.get("strength"),
        "power": data.get("power"),
    }
    if origin:
        return Decision(origin=origin, evidence=focus.evidence(data), **common)
    if verdict is None:
        return Decision(origin=repo.FOCUS_NOTED, **common)
    follows = (verdict == focus.FOCUSED) == bool(focused)
    chosen = repo.FOCUS_CONFIRMED if follows else repo.FOCUS_REFUSED
    return Decision(origin=chosen, evidence=focus.evidence(data), against=not follows, **common)


def status_text(made: Decision, power: str | None = None) -> str:
    """Le message de la barre d'état après ta décision pour un jour : ce qui a été écrit (la cible Powerplay de ta
    puissance, nommée, avec son viseur), et contre quoi quand ta case va contre la preuve des compteurs."""
    day = focus.day_label(made.day, i18n.interface())
    power = made.power or power
    whose = power_words(power, tr)
    if made.against:
        strength = tr(focus.STRENGTH_WORDS.get(str(made.strength), str(made.strength or "")))
        return tr(AGAINST_STATUS_WORDS[made.focused]).format(day, strength, whose)
    words = STATUS_WORDS.get((made.origin, made.focused), STATUS_WORDS[(repo.FOCUS_NOTED, made.focused)])
    text = tr(words).format(day, focus_name(power, tr, mark=True), whose)
    if made.today and made.focused:
        text = tr(TODAY_STATUS_WORDS).format(text)
    return text


def _plain(text: str) -> str:
    """Un texte riche sans balises ni entités, l'espace insécable de `rich` rendue à l'espace fine des nombres (mesures
    et tests)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text)).replace(" ", THIN_SPACE)


def _num(value: float | int) -> str:
    return present.integer_text(int(round(float(value))))


class FocusMark(QLabel):
    """Le viseur de la cible Powerplay de ta puissance (`theme.focus_mark`) : un pictogramme dessiné, à la couleur
    d'accent du thème, redessiné quand le thème change (`restyle`). Jamais ★ ni ☆."""

    def __init__(self, size: int = LINE_MARK_SIZE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mark_size = int(size)
        self.setFixedSize(self.mark_size, self.mark_size)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(FOCUS_MARK)
        self._mark_style: tuple[str, float] | None = None
        self.restyle()

    def restyle(self) -> None:
        key = (theme.color("accent"), self.devicePixelRatioF())
        if key != self._mark_style:
            self._mark_style = key
            self.setPixmap(theme.focus_mark(self.mark_size, *key))

    def event(self, event: QEvent) -> bool:  # noqa: N802 - Qt API
        received = super().event(event)
        if event.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.PaletteChange) and hasattr(
            self, "_mark_style"
        ):
            self.restyle()
        return received


class SignLegend(QWidget):
    """La légende des signes des cibles, en une rangée qui passe à la ligne : « ★ cible d'escadron · ☆ cible perso ·
    [viseur] cible Powerplay d'Arissa Lavigny-Duval ». Les deux premières, tu les choisis (écran Stratégie) ; la
    troisième est celle du jeu, désignée chaque jour par ta puissance. Là où ★ et ☆ sont expliqués : écran Stratégie,
    écran Bilan."""

    def __init__(self, power: str | None = None, bonus: float = 0.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.row = FlowLayout(self, spacing=14)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.squad = QLabel(tr(LEGEND_SQUAD))
        self.squad.setToolTip(tr(LEGEND_SQUAD_TIP))
        self.perso = QLabel(tr(LEGEND_PERSO))
        self.perso.setToolTip(tr(LEGEND_PERSO_TIP))
        holder = QWidget()
        pair = QHBoxLayout(holder)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(4)
        self.mark = FocusMark(LINE_MARK_SIZE)
        self.focus = ElidedLabel("")  # un nom de puissance long se coupe par « … », entier en infobulle
        pair.addWidget(self.mark)
        pair.addWidget(self.focus, 1)
        self.holder = holder
        for label in (self.squad, self.perso, self.focus):
            theme.set_font(label, "caption")
        for widget in (self.squad, self.perso, holder):
            self.row.addWidget(widget)
        self.setToolTip(tr(LEGEND_TIP))
        self.set_power(power, bonus)
        self.restyle()

    def set_power(self, power: str | None, bonus: float = 0.0) -> None:
        """Ta puissance (celle des journaux ou des réglages) et le bonus de sa cible (`GameRules.focus_bonus`)."""
        self.focus.setText(focus_name(power, tr))
        self.holder.setToolTip(tr(LEGEND_FOCUS_TIP).format(focus_name(power, tr), _percent(bonus)))

    def restyle(self) -> None:
        for label in (self.squad, self.perso, self.focus):
            label.setStyleSheet(theme.muted_style())
        self.mark.restyle()

    def plain_text(self) -> str:
        """La légende en clair (mesures et tests) : le viseur y est son caractère."""
        return " · ".join((self.squad.text(), self.perso.text(), f"{FOCUS_MARK} {self.focus.text()}"))


def matters(entry: dict[str, Any]) -> bool:
    """Un jour qui reste ouvert quel que soit son âge : à décider (proposition, preuve contradictoire, case gardée
    contre les compteurs), déjà décidé ou relevé, ou aujourd'hui."""
    contradictory = (entry.get("proof") or {}).get("strength") == focus.CONTRADICTORY
    return bool(
        entry.get("proposal") or entry.get("against") or entry.get("origin") or entry.get("today") or contradictory
    )


class DayRow(QWidget):
    """Un jour : sa date, sa case, ce que tu y as gagné ; la preuve des compteurs et d'où vient ta case ; la
    proposition, son enjeu et ses boutons, ou la case gardée contre les compteurs et le bouton qui revient à leur
    preuve."""

    def __init__(
        self,
        entry: dict[str, Any],
        decide: Callable[[dict[str, Any], bool, str], None],
        today_tip: str = "",
        power: str | None = None,
    ) -> None:
        super().__init__()
        self.entry = entry
        whose = power_words(power, tr)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 2, 0, 2)
        column.setSpacing(1)
        head = FlowLayout(spacing=10)
        today = bool(entry.get("today"))
        # la date seule : aujourd'hui se dit dans la case (« ⌖ ciblé par … aujourd'hui »), et les cases restent alignées
        self.date = QLabel(focus.day_label(str(entry["day"]), i18n.interface()))
        theme.set_font(self.date, "body", bold=True)
        self.date.setMinimumWidth(
            max(
                self.date.fontMetrics().horizontalAdvance(focus.day_label(f"2000-{month:02d}-28", i18n.interface()))
                for month in range(1, 13)
            )
            + 2
        )
        head.addWidget(self.date)
        self.check = QCheckBox(tr(TODAY_CHECK_WORDS if today else CHECK_WORDS).format(whose))
        self.check.setChecked(bool(entry.get("focused")))
        self.check.setEnabled(not entry.get("ambiguous"))
        self.check.setToolTip(today_tip if today and today_tip else tr(CHECK_TIP).format(focus_name(power, tr)))
        self.check.toggled.connect(lambda checked: decide(self.entry, bool(checked), ""))
        head.addWidget(self.check)
        gains = int(entry.get("gains") or 0)
        if gains:
            count = tr(GAIN_WORDS) if gains == 1 else tr(GAINS_WORDS).format(present.integer_text(gains))
            done = tr(MERITS_WORDS).format(_num(entry.get("merits") or 0), count)
        else:
            done = tr(NO_GAIN_WORDS)
        self.done = QLabel(done)
        self.done.setStyleSheet(theme.muted_style())
        head.addWidget(self.done)
        column.addLayout(head)
        proposal = entry.get("proposal")
        against = bool(entry.get("against"))
        origin = "" if proposal else focus.origin_text(entry, tr)
        windows = (entry.get("proof") or {}).get("windows") or []
        decided = focus.decided_text(entry, i18n.interface())
        tips = [focus.window_text(window, i18n.interface()) for window in windows]
        if decided:
            tips.append(decided)
        tip = "\n".join(tips)
        # la preuve, et d'où vient ta case sur la même ligne (en gris ; en couleur d'avertissement quand elle va
        # contre les compteurs) ; un jour sans gain n'a pas de preuve à dire, seulement d'où vient sa case
        parts = []
        if entry.get("ambiguous"):
            parts.append(tr("Plusieurs puissances possibles pour ce jour."))
        elif gains or windows:
            parts.append(html.escape(focus.proof_text(entry.get("proof"), i18n.interface()), quote=False))
        if origin:
            ink = theme.color("warn" if against else "muted")
            parts.append(f'<span style="color:{ink}">{html.escape(origin, quote=False)}</span>')
        self.proof = QLabel(rich(" · ".join(parts)))
        self.proof.setTextFormat(Qt.TextFormat.RichText)
        self.proof.setWordWrap(True)
        self.proof.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.proof.setContentsMargins(12, 0, 0, 0)
        self.proof.setToolTip(tip)
        # rangé d'abord, montré ensuite : un libellé sans parent qu'on rend visible devient une fenêtre à part (sur la
        # plateforme windows, une fenêtre native qui prend l'activation, le temps d'un éclair)
        column.addWidget(self.proof)
        self.proof.setVisible(bool(parts))
        # la preuve gardée avec ta décision, quand elle ne dit plus la même chose que celle d'aujourd'hui
        stored = focus.stored_proof(entry.get("evidence"))
        differs = stored is not None and focus.proof_text(stored, i18n.interface()) != focus.proof_text(
            entry.get("proof"), i18n.interface()
        )
        self.decided = QLabel(decided if differs else "")
        self.decided.setWordWrap(True)
        self.decided.setStyleSheet(theme.muted_style())
        self.decided.setContentsMargins(12, 0, 0, 0)
        column.addWidget(self.decided)
        self.decided.setVisible(differs)
        self.buttons: list[QPushButton] = []
        self.proposal: QLabel | None = None
        self.stake: QLabel | None = None
        stake = focus.stake_text(entry, i18n.interface())
        verdict = entry.get("verdict")
        if proposal or against:
            line = FlowLayout(spacing=6)
            if proposal:
                self.proposal = QLabel(focus.proposal_text(str(proposal), power, tr))
                theme.set_font(self.proposal, "body", bold=True)
                self.proposal.setStyleSheet(f"color: {theme.color('warn')};")
                self.proposal.setContentsMargins(12, 0, 0, 0)
                line.addWidget(self.proposal)
                confirm = QPushButton(tr(CONFIRM_WORDS))
                consequence = tr(CONFIRM_STAKE_WORDS).format(stake) if stake else ""
                confirm.setToolTip(tr(CONFIRM_TIP).format(consequence).strip())
                confirm.clicked.connect(lambda: decide(self.entry, proposal == focus.FOCUSED, repo.FOCUS_CONFIRMED))
                refuse = QPushButton(tr(REFUSE_WORDS))
                refuse.setToolTip(tr(REFUSE_TIP))
                refuse.clicked.connect(lambda: decide(self.entry, bool(self.entry.get("focused")), repo.FOCUS_REFUSED))
                line.addWidget(confirm)
                line.addWidget(refuse)
                self.buttons = [confirm, refuse]
            else:
                consequence = tr(RETURN_STAKE_WORDS).format(stake) if stake else ""
                back = QPushButton(tr(RETURN_WORDS))
                back.setToolTip(tr(RETURN_TIP).format(consequence).strip())
                back.clicked.connect(lambda: decide(self.entry, verdict == focus.FOCUSED, repo.FOCUS_CONFIRMED))
                line.setContentsMargins(12, 0, 0, 0)
                line.addWidget(back)
                self.buttons = [back]
            column.addLayout(line)
            if consequence:
                # l'enjeu : ce que suivre les compteurs changerait (tes points de ce jour, ta part du cycle)
                self.stake = QLabel(consequence)
                self.stake.setWordWrap(True)
                self.stake.setStyleSheet(theme.muted_style())
                self.stake.setContentsMargins(12, 0, 0, 0)
                self.stake.setToolTip(tip)
                column.addWidget(self.stake)
        self.setToolTip(tip)

    def plain_lines(self) -> list[str]:
        """Le texte de la ligne (mesures et tests)."""
        mark = "x" if self.check.isChecked() else " "
        lines = [f"{self.date.text()} [{mark}] {self.check.text()} · {self.done.text()}"]
        if not self.proof.isHidden():
            lines.append("  " + _plain(self.proof.text()))
        if not self.decided.isHidden():
            lines.append("  " + self.decided.text())
        if self.buttons:
            label = self.proposal.text() + " " if self.proposal is not None else ""
            lines.append("  " + label + "[" + " | ".join(button.text() for button in self.buttons) + "]")
        if self.stake is not None:
            lines.append("  " + self.stake.text())
        return lines


class FocusDaysBox(QFrame):
    """L'encadré « [viseur] Cible Powerplay de {puissance}, jour par jour » : son pictogramme, la phrase qui dit ce
    qu'est cette cible et ce qu'elle n'est pas, puis les jours d'un système (`focus.view`), du plus récent au plus
    ancien ; les `limit` plus récents et ceux où il y a à décider ou déjà décidé restent ouverts (`matters`), les
    autres se replient derrière « N autres jours, sans proposition » ; la règle du jour du jeu en pied."""

    def __init__(self, on_decide: Callable[[Decision], bool | None], *, limit: int | None = RECENT_DAYS) -> None:
        super().__init__()
        self.setObjectName("focusBox")
        self.on_decide = on_decide
        self.limit = limit
        self.data: dict[str, Any] | None = None
        self.today_tip = ""  # l'infobulle de la case du jour, posée par la fenêtre (`today_tip`)
        self._key: Any = None
        self._expanded = False
        self._address: Any = None
        self._decision_epoch = 0
        self._decisions_suspended = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(10, 6, 10, 6)
        self.column.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.mark = FocusMark(MARK_SIZE)
        head.addWidget(self.mark)
        # le nom de la puissance peut être long : le titre se coupe par « … », entier en infobulle
        self.title = ElidedLabel(title_text(None))
        theme.set_font(self.title, "subtitle")
        head.addWidget(self.title, 1)
        self.column.addLayout(head)
        # ce qu'est cette cible, et ce qu'elle n'est pas : jamais une de tes cibles ★ ou ☆
        self.intro = QLabel("")
        self.intro.setWordWrap(True)
        self.column.addWidget(self.intro)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.column.addWidget(self.summary)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(2)
        self.column.addLayout(self.rows_box)
        # les jours plus anciens sans rien à décider : un titre qui se déplie, comme la ligne « Relevés »
        self.fold = QToolButton()
        self.fold.setCheckable(True)
        self.fold.setAutoRaise(True)
        self.fold.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.fold.setToolTip(tr(FOLD_TIP))
        self.fold.toggled.connect(self._toggle_fold)
        self.column.addWidget(self.fold, 0, Qt.AlignmentFlag.AlignLeft)
        self.rule = QLabel("")
        self.rule.setWordWrap(True)
        self.column.addWidget(self.rule)
        self.rows: list[DayRow] = []
        self.hidden_days = 0
        self._restyle()

    def _restyle(self) -> None:
        self.setStyleSheet(theme.frame_style("focusBox", hover=False))
        self.title.setStyleSheet(f"color: {theme.color('heading')};")
        self.intro.setStyleSheet(theme.muted_style())
        self.mark.restyle()
        self.summary.setStyleSheet(f"color: {theme.color('warn')};")
        self.fold.setStyleSheet(
            f"QToolButton {{ border: none; background: transparent; padding: 1px 0; color: {theme.color('muted')}; }}"
        )
        self.rule.setStyleSheet(theme.faint_style())

    def set_today_tip(self, text: str) -> None:
        self.today_tip = text

    def _toggle_fold(self, checked: bool) -> None:
        self._expanded = bool(checked)
        self.show_days(self.data)

    def show_days(self, data: dict[str, Any] | None) -> None:
        """Affiche les jours ; rien n'est refait quand rien n'a changé (la case que tu viens de cocher reste sous ta
        souris) : la clé porte tout ce que les lignes disent, preuve, force et décomptes compris. Sans jour de
        déstabilisation ni relevé, l'encadré se cache."""
        view = data or {}
        entries = list(view.get("days") or [])
        self.setVisible(bool(entries))
        if view.get("address") != self._address:
            self._address = view.get("address")
            self._expanded = False  # un autre système : ses jours anciens se replient
        key = (
            self._address,
            json.dumps(entries, sort_keys=True, default=str),
            view.get("change"),
            view.get("change_confirmed"),
            theme.is_dark(),
            self._expanded,
            self.today_tip,
        )
        self.data = data
        if key == self._key:
            return
        self._key = key
        self._decision_epoch += 1
        epoch = self._decision_epoch
        self._restyle()
        for row in self.rows:
            # détachée tout de suite : `deleteLater` attend le retour à la boucle d'événements, et l'ancienne ligne
            # se peignait encore sous la nouvelle (deux enjeux superposés, capture du 30/09/2026)
            self.rows_box.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self.rows = []
        kept = [e for i, e in enumerate(entries) if self.limit is None or i < self.limit or matters(e)]
        self.hidden_days = len(entries) - len(kept)
        power = view.get("power")
        for entry in entries if self._expanded else kept:

            def decide_current(selected: dict[str, Any], focused: bool, origin: str, *, captured: int = epoch) -> None:
                if captured == self._decision_epoch and not self._decisions_suspended and self.isEnabled():
                    self._decide(selected, focused, origin)

            owner = entry.get("power", power)
            row = DayRow(entry, decide_current, self.today_tip if owner == power else "", owner)
            if self._decisions_suspended:
                row.check.setEnabled(False)
                for button in row.buttons:
                    button.setEnabled(False)
            self.rows_box.addWidget(row)
            self.rows.append(row)
        self.fold.setVisible(self.hidden_days > 0)
        words = (
            tr(FOLD_ONE_WORDS)
            if self.hidden_days == 1
            else tr(FOLD_WORDS).format(present.integer_text(self.hidden_days))
        )
        self.fold.blockSignals(True)
        self.fold.setChecked(self._expanded)
        self.fold.blockSignals(False)
        self.fold.setText((FOLD_OPEN if self._expanded else FOLD_CLOSED).format(words))
        probable = [str(day) for day in view.get("probable") or []]
        lines = [
            focus.summary_text([("", found, probable)], i18n.interface(), withdraw=withdraw, power=owner)
            for key_name, withdraw in (("proposed", False), ("withdraw", True))
            for owner, found in _proposals(view, key_name).items()
        ]
        self.summary.setVisible(bool(lines))
        self.summary.setText("\n".join(lines))
        self.rule.setText(focus.change_text(view, tr))
        self.title.setText(title_text(power))
        self.intro.setText(focus.intro_text(view, i18n.interface()))
        bonus = float(view.get("bonus") or 0.0)
        help_text = tr(focus.HELP_WORDS).format(_percent(bonus), focus_name(power, tr))
        self.title.setToolTip(help_text)
        self.mark.setToolTip(help_text)
        self.intro.setToolTip(help_text)
        self.rule.setToolTip(help_text)

    def invalidate_decisions(self) -> None:
        """Revoke queued row gestures until new evidence reconstructs the controls."""
        self._decision_epoch += 1
        self._key = None
        self._decisions_suspended = True
        for row in self.rows:
            row.check.setEnabled(False)
            for button in row.buttons:
                button.setEnabled(False)

    def resume_decisions(self) -> None:
        """Let the next admitted evidence rebuild rows with a new decision identity."""
        self._decisions_suspended = False
        self._key = None

    def _decide(self, entry: dict[str, Any], focused: bool, origin: str) -> None:
        """Ta décision pour un jour. Cocher ou décocher un jour que les compteurs jugent vaut confirmation si tu suis
        leur preuve ; ta case gardée contre eux sinon ; un jour sans preuve est ton relevé. La preuve montrée est
        gardée avec la décision. Une écriture qui échoue (`on_decide` rend False) remet la ligne comme elle était."""
        if entry.get("ambiguous"):
            return
        made = decision(entry, focused, origin or None)
        for row in self.rows:  # un seul clic : les boutons se grisent jusqu'au rafraîchissement
            if row.entry is entry:
                for button in row.buttons:
                    button.setEnabled(False)
        if self.on_decide(made) is False:
            self.restore()

    def restore(self) -> None:
        """Rien n'a été écrit (l'écriture a échoué, tout de suite ou en arrière-plan) : la case et les boutons
        reviennent à ce que dit la base."""
        self._key = None
        self.show_days(self.data)

    def row_of(self, day: str) -> DayRow | None:
        return next((row for row in self.rows if row.entry["day"] == day), None)

    def today_row(self) -> DayRow | None:
        return next((row for row in self.rows if row.entry.get("today")), None)

    def plain_text(self) -> str:
        """Le texte de l'encadré (mesures et tests) : le viseur du titre y est son caractère."""
        lines = [f"{FOCUS_MARK} {self.title.text()}", self.intro.text()]
        if not self.summary.isHidden():
            lines.extend(self.summary.text().split("\n"))
        for row in self.rows:
            lines.extend(row.plain_lines())
        if not self.fold.isHidden():
            lines.append(self.fold.text())
        lines.append(self.rule.text())
        return "\n".join(lines)
