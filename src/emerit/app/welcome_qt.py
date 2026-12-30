# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Accueil du premier lancement (décision D163) : ce qu'Emerit a trouvé tout seul, ce qu'il te reste à dire.

La puissance vient de tes journaux (ou de la configuration) et se confirme ici ; la faction de ton escadron n'est
pas dans les journaux, tu la saisis ; le dossier des journaux et celui des données sont montrés tels qu'ils sont.
Rien n'est écrit tant que tu n'as pas cliqué sur « Commencer » ; les choix vont dans la base, comme ceux des
écrans Destinations et Réglages. `.env` reste une configuration avancée, jamais nécessaire.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from emerit import __version__, i18n, profile, seed
from emerit.app import frame_view, present, theme
from emerit.app.activity_choices_qt import ActivityChoices
from emerit.app.guide_qt import duration_text
from emerit.config import Settings
from emerit.i18n import N_, tr
from emerit.journal import identity
from emerit.journal.identity import JOURNAL_GLOB
from emerit.msg import Msg, Num
from emerit.net import HttpError
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.rules import MINING_ACTIVITY
from emerit.storage import db, repo

if TYPE_CHECKING:
    from emerit.app.engine import AppEngine

WELCOMED_KEY = "welcomed"  # méta `ui:welcomed` : la version qui a montré l'accueil ; absent = premier lancement

PRIVACY_TEXT = N_(
    "Tes journaux sont lus sans être modifiés. Tes mérites et ton travail pour la faction restent privés,"
    " sauf si tu envoies un rapport personnel signé après aperçu. Les alertes et rapports publics automatiques"
    " sont désactivés par défaut."
)
SEED_DESCRIPTION = N_(
    "La base de départ contient les systèmes, stations, anneaux et derniers prix publics. Elle pèse quelques centaines"
    " de Mo. Si tu as reçu les fichiers, ouvre seed.json et garde l’archive dans le même dossier. Tu peux aussi"
    " commencer avec une base vide qui se remplira au fil de la collecte."
)


DOWNLOAD_REMAINING = N_("Téléchargement de {0} Mo sur {1} Mo · encore environ {2}")
RATE_SAMPLE_SECONDS = 1.0
RATE_STALE_SECONDS = 10.0


def journal_status(engine: AppEngine) -> tuple[bool, str]:
    """(trouvé, texte) : le dossier des journaux existe-t-il, et contient-il des journaux ?"""
    folder = engine.settings.journal_dir
    if not folder.is_dir():
        return False, f"{folder} : dossier introuvable (Elite Dangerous a-t-il déjà été lancé sur cette machine ?)"
    try:
        count = sum(1 for path in folder.glob(JOURNAL_GLOB) if path.is_file())
    except OSError:
        count = 0
    if not count:
        return False, f"{folder} : aucun journal pour l'instant"
    return True, f"{folder} : {count} journaux"


def should_welcome(engine: AppEngine) -> bool:
    """Premier lancement : l'accueil n'a jamais été montré et rien ne dit encore la puissance ou l'escadron."""
    try:
        if engine.ui_state(WELCOMED_KEY):
            return False
    except Exception:  # noqa: BLE001 - base absente ou illisible : mieux vaut accueillir
        return True
    return True


def _seed_language() -> i18n.Lang:
    """Use the catalogue already installed for this welcome, including its live language preview."""
    active = i18n.capture_interface()
    return i18n.Lang(active.code, active.catalogue)


def _seed_error_message(error: Exception) -> Msg | None:
    if isinstance(error, seed.SeedError) and isinstance(error.message, Msg):
        return error.message
    if isinstance(error, HttpError):
        if error.status == 404:
            return Msg("La base de départ est introuvable sur le serveur (HTTP 404). Tu peux continuer sans elle.")
        if error.status:
            return Msg("Le serveur de la base de départ a répondu HTTP {0}. Tu peux réessayer plus tard.", error.status)
        return Msg("Impossible de joindre le serveur de la base de départ. Vérifie ta connexion ou continue sans elle.")
    return None


class SeedDialog(QDialog):
    """Offer starter data before the engine opens the local database.

    The existing download thread reports progress and completes before the engine starts.
    A failure or cancellation does not record a decline; any later automatic offer
    requires a fresh admission. Named local choices retain their preservation contract.
    """

    def __init__(self, settings: Settings, parent: Any = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.result_manifest: seed.Manifest | None = None
        self.error: str | None = None
        self._error_message: Msg | None = None
        self.cancelled = False
        self.picking_file = False
        self._state: tuple[str, int, int | None] = ("", 0, None)
        self._download_sample: tuple[int, int, float] | None = None
        self._remaining_seconds: float | None = None
        self._thread: threading.Thread | None = None
        self._status_spec: tuple[str, tuple[Any, ...]] = ("", ())
        self._skip_key = N_("Sans")
        self.setWindowTitle(tr("Base de départ"))
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        text = QLabel(tr(SEED_DESCRIPTION))
        self.description_label = text
        text.setWordWrap(True)
        layout.addWidget(text)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.hide()
        layout.addWidget(self.bar)
        buttons = QDialogButtonBox()
        self.download = QPushButton(tr("Télécharger"))
        self.download.clicked.connect(self.start)
        self.local_file = QPushButton(tr("Ouvrir un fichier local…"))
        self.local_file.clicked.connect(self._choose_file)
        self.skip = QPushButton(tr("Sans"))
        self.skip.clicked.connect(self.reject)
        buttons.addButton(self.download, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.local_file, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.skip, QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(buttons)
        self.download.setVisible(not settings.offline_mode)
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll)

    def _set_status(self, key: str, *args: Any) -> None:
        self._status_spec = (key, args)
        self._render_status()

    def _render_status(self) -> None:
        key, args = self._status_spec
        if key == DOWNLOAD_REMAINING:
            args = (*args[:2], duration_text(args[2]))
        ui = _seed_language()
        args = tuple(arg.render(ui, ui.code) if isinstance(arg, (Msg, Num)) else arg for arg in args)
        self.status.setText(ui.tr(key).format(*args) if key else "")

    def _set_skip(self, key: str) -> None:
        self._skip_key = key
        self.skip.setText(tr(key))

    def _enable_sources(self, enabled: bool) -> None:
        self.download.setEnabled(enabled and not self.settings.offline_mode)
        self.local_file.setEnabled(enabled)

    def _choose_file(self) -> None:
        if self.picking_file or not self.local_file.isEnabled():
            return
        self.picking_file = True
        try:
            filename, _ = QFileDialog.getOpenFileName(
                self, tr("Choisir le fichier seed.json"), "", "seed.json (seed.json)"
            )
        finally:
            self.picking_file = False
        if filename:
            self._start(Path(filename))

    def start(self) -> None:
        if not self.settings.offline_mode:
            self._start(None)

    def _start(self, path: Path | None) -> None:
        if (
            self.picking_file
            or (self._thread is not None and self._thread.is_alive())
            or self.result_manifest is not None
        ):
            return
        move_focus = self.download.hasFocus() or self.local_file.hasFocus()
        self.error = None
        self._error_message = None
        self.cancelled = False
        self._state = ("", 0, None)
        self._download_sample = None
        self._remaining_seconds = None
        self._enable_sources(False)
        self._set_skip(N_("Annuler"))
        self.skip.setEnabled(True)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.show()
        self._set_status(N_("lecture du manifeste…"))
        if move_focus:
            self.skip.setFocus()

        def work() -> None:
            try:
                # Force never bypasses local-data protection on this automatic path.
                if path is None:
                    self.result_manifest = seed.fetch(
                        self.settings, self.settings.seed_url, progress=self._progress, force=True, automatic_offer=True
                    )
                else:
                    self.result_manifest = seed.install_offered_file(self.settings, path, progress=self._progress)
            except Exception as exc:  # noqa: BLE001 - montré dans la fenêtre
                self._error_message = _seed_error_message(exc)
                if self._error_message is None:
                    self.error = str(exc)
                else:
                    ui = _seed_language()
                    self.error = self._error_message.render(ui, ui.code)

        self._thread = threading.Thread(target=work, name="emerit-seed", daemon=True)
        self._thread.start()
        self.timer.start()

    def _progress(self, step: str, done: int, total: int | None) -> None:
        self._state = (step, done, total)
        if self.cancelled:  # avant l'échange de la base : rien n'est perdu, le fichier partiel permet la reprise
            raise seed.SeedError("téléchargement annulé")

    def reject(self) -> None:
        """« Sans », Échap ou la croix : pendant un téléchargement, l'arrêter d'abord ; la fenêtre se ferme quand le
        fil a rendu la main (jamais d'échange de base sous un moteur qui démarre)."""
        if self.picking_file:
            return
        if self._thread is not None and self._thread.is_alive():
            self.cancelled = True
            self._set_status(N_("annulation…"))
            self.skip.setEnabled(False)
            return
        if self.result_manifest is not None:
            self.timer.stop()
            self._seed_accept()
            return
        self._seed_reject()

    def _seed_accept(self) -> None:
        self.accept()

    def _seed_reject(self, *, cancelled: bool = False) -> None:
        super().reject()

    def _download_remaining(self, done: int, total: int | None) -> float | None:
        """Measure new bytes in this attempt, including when the file was partly downloaded."""
        if not total or done >= total:
            self._download_sample = None
            self._remaining_seconds = None
            return None
        now = monotonic()
        sample = self._download_sample
        if sample is None or total != sample[1] or done < sample[0]:
            self._download_sample = (done, total, now)
            self._remaining_seconds = None
        elif done > sample[0] and now - sample[2] >= RATE_SAMPLE_SECONDS:
            self._remaining_seconds = (total - done) * (now - sample[2]) / (done - sample[0])
            self._download_sample = (done, total, now)
        elif now - sample[2] >= RATE_STALE_SECONDS:
            self._remaining_seconds = None
        return self._remaining_seconds

    def _poll(self) -> None:
        alive = self._thread is not None and self._thread.is_alive()
        if self.cancelled and alive:
            self._set_status(N_("annulation…"))
            return
        step, done, total = self._state
        if step:
            done_text = Num(done / 1e6)
            remaining = self._download_remaining(done, total if step == "download" else None)
            if step == "download":
                key = N_("téléchargement : {0} Mo / {1} Mo") if total else N_("téléchargement : {0} Mo")
            elif step == "copy":
                key = (
                    N_("vérification du fichier : {0} Mo / {1} Mo") if total else N_("vérification du fichier : {0} Mo")
                )
            else:
                key = N_("installation : {0} Mo / {1} Mo") if total else N_("installation : {0} Mo")
            total_text = Num(total / 1e6) if total else ""
            if remaining is None:
                self._set_status(key, done_text, total_text)
            else:
                self._set_status(DOWNLOAD_REMAINING, done_text, total_text, remaining)
            if total:
                self.bar.setRange(0, 100)
                self.bar.setValue(min(100, int(100 * done / total)))
            else:
                self.bar.setRange(0, 0)
        if alive:
            return
        self.timer.stop()
        if self.result_manifest is not None:
            self._seed_accept()
            return
        if self.cancelled:
            self._seed_reject(cancelled=True)
            return
        if self.error:
            self._set_status(N_("échec : {0}"), self._error_message or self.error)
            self.bar.hide()
            self._enable_sources(True)
            self.skip.setEnabled(True)
            self._set_skip(N_("Continuer sans"))
            return
        self._seed_accept()


def offer_seed(settings: Settings) -> bool:
    """Offer only after a fresh automatic admission; return True after installation.

    Skipping without an attempt records a decline. A failure or cancellation does
    not record a decline; any later automatic offer requires a fresh admission.
    """
    if not settings.seed_url or not seed.offer_wanted(settings.db_path):
        return False
    if seed.automatic_offer_status(settings).state != "eligible":
        return False
    dialog = SeedDialog(settings)
    dialog.exec()
    installed = dialog.result_manifest is not None
    if not installed and not dialog.cancelled and not dialog.error:
        seed.decline(settings)
    return installed


class WelcomeDialog(QDialog):
    """La puissance (détectée, à confirmer), la faction de l'escadron (à saisir), l'état des dossiers."""

    def __init__(self, engine: AppEngine, parent: Any = None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.setWindowTitle(tr("Bienvenue dans Emerit"))
        self.setMinimumWidth(640)
        layout = QVBoxLayout(self)
        intro = QLabel(
            tr(
                "Emerit lit tes journaux de jeu (sans jamais les modifier) et des données publiques pour"
                " t'aider à choisir"
                " où gagner des mérites, où défendre et où pousser ta faction. Voici ce qu'il a trouvé ;"
                " complète le reste,"
                " tout se change ensuite dans les écrans Destinations et Réglages."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        accepted = {}
        try:
            owner = self.engine
            settings = owner.settings
            path = str(settings.journal_dir)
            if (
                self.engine is owner
                and owner.settings is settings
                and str(owner.settings.journal_dir) == path
                and not owner.stop_event.is_set()
            ):
                raw = owner.journal_status()
                if isinstance(raw, Mapping):
                    candidate = {name: raw[name] for name in ("reading", "why", "path") if name in raw}
                    if (
                        type(candidate.get("path")) is str
                        and candidate["path"] == path
                        and self.engine is owner
                        and owner.settings is settings
                        and str(owner.settings.journal_dir) == path
                        and not owner.stop_event.is_set()
                    ):
                        accepted = candidate
        except Exception:  # noqa: BLE001 - unavailable local facts remain unknown
            accepted = {}
        journals = QLabel(frame_view.journal_details_view({"journal": accepted})["status_text"])
        self.journal_status_label = journals
        journals.setWordWrap(True)
        form.addRow(tr("Journaux"), journals)
        from emerit.app.settings_qt import ConfigValue

        data = ConfigValue(str(engine.settings.data_dir))
        data.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        data.setTabChangesFocus(True)
        data.setAccessibleName(tr("Données"))
        self.data_value = data
        form.addRow(tr("Données"), data)
        self.power_box = QComboBox()
        self.power_box.addItem(tr("— choisis ta puissance —"), "")
        for power in sorted(engine.rules.headquarters):
            self.power_box.addItem(power, power)
        detected = engine.power
        index = self.power_box.findData(detected) if detected else 0
        self.power_box.setCurrentIndex(max(index, 0))
        preselected = self.power_box.currentData()
        power_hint = QLabel(
            tr("Puissance présélectionnée : {0}").format(preselected)
            if type(preselected) is str and preselected
            else tr("Aucune puissance présélectionnée : choisis-la")
        )
        self.power_hint_label = power_hint
        power_hint.setStyleSheet(theme.muted_style())
        form.addRow(tr("Puissance"), self.power_box)
        form.addRow("", power_hint)
        self.faction_edit = QLineEdit(engine.squadron().get("faction", ""))
        self.faction_edit.setPlaceholderText(tr("la faction mineure de ton escadron (facultatif)"))
        self.faction_edit.setToolTip(
            tr(
                "Le jeu ne l'écrit pas dans les journaux. Emerit retrouve son nom exact à la ponctuation près et suit"
                " ses systèmes dans l'écran Stratégie."
            )
        )
        form.addRow(tr("Faction d'escadron"), self.faction_edit)
        layout.addLayout(form)
        note = QLabel(tr(PRIVACY_TEXT))
        note.setWordWrap(True)
        note.setStyleSheet(theme.muted_style())
        layout.addWidget(note)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Commencer"))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Plus tard"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.power_box.currentIndexChanged.connect(self._refresh_ok)
        self._refresh_ok()

    def _refresh_ok(self) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.power_box.currentData()))

    def chosen(self) -> dict[str, str]:
        return {"power": str(self.power_box.currentData() or ""), "faction": self.faction_edit.text().strip()}

    def accept(self) -> None:
        choice = self.chosen()
        if not choice["power"]:
            return
        if choice["power"] != self.engine.power:
            self.engine.set_power(choice["power"])
        squadron = self.engine.squadron()
        if choice["faction"] != squadron.get("faction", ""):
            self.engine.set_squadron({**squadron, "faction": choice["faction"]})
        self.engine.set_ui_state(WELCOMED_KEY, __version__)
        super().accept()


class _SeedPage(SeedDialog):
    """Embed the existing seed owner without a second modal or download worker."""

    def __init__(self, owner: FirstLaunchDialog) -> None:
        super().__init__(owner.settings, owner)
        self.owner = owner
        self._terminal_due = False
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setMinimumWidth(0)
        self._set_skip(N_("Continuer sans"))
        self.cancel_note = QLabel(
            tr("Annuler demande l’arrêt de l’opération. Tes choix restent disponibles dans cet accueil.")
        )
        self.cancel_note.setWordWrap(True)
        self.layout().insertWidget(1, self.cancel_note)

    def _start(self, path: Path | None) -> None:
        if (
            self.owner._ready
            or self.owner._has_work()
            or not self.owner._seed_admitted
            or self.owner._seed_ready
            or self.owner._fatal
            or self.owner._aborting
            or self.owner._saved_pending
            or self.owner.session.stopped.is_set()
            or self.owner.session.settings is not self.settings
            or self.owner.stack.currentIndex() != self.owner.SEED
        ):
            return
        if self.result_manifest is not None or (self._thread is not None and self._thread.is_alive()):
            return
        self.owner._seed_ready = False
        self._terminal_due = True
        try:
            super()._start(path)
        except (OSError, RuntimeError):
            if self._thread is None or (self._thread.ident is None and not self._thread.is_alive()):
                self._terminal_due = False
            raise
        self.owner._refresh_actions()

    def reject(self) -> None:
        if self._terminal_due and self._thread is not None and not self._thread.is_alive():
            self._poll()
            return
        super().reject()
        self._receive_thread_end()
        self.owner._refresh_actions()

    def _seed_accept(self) -> None:
        if self.owner._ready:
            return
        self.timer.stop()
        if self.result_manifest is None:
            self._set_status(N_("Impossible de terminer cette opération. Ferme Emerit."))
            self.owner._fatal = True
        else:
            self.owner.session.seed_effect = "installed"
            self.owner._seed_ready = True
            self._set_status(
                N_("Les données de départ sont installées. Retour permet de corriger tes choix sans les réinstaller.")
            )
        self._enable_sources(False)
        self.skip.setEnabled(False)
        self.owner._refresh_actions()

    def _seed_reject(self, *, cancelled: bool = False) -> None:
        if self.owner._ready:
            return
        self.timer.stop()
        if cancelled:
            self._set_status(N_("L’opération est arrêtée. Tu peux continuer sans ou réessayer."))
            self.bar.hide()
            self._enable_sources(True)
            self.skip.setEnabled(True)
            self._set_skip(N_("Continuer sans"))
        elif not self.owner._aborting:
            self.owner._continue_without()
        self.owner._refresh_actions()

    def _poll(self) -> None:
        super()._poll()
        self._receive_thread_end()
        self.owner._refresh_actions()

    def _receive_thread_end(self) -> None:
        if (
            self._terminal_due
            and not self.timer.isActive()
            and self._thread is not None
            and not self._thread.is_alive()
        ):
            self._thread.join()
            self._terminal_due = False

    def retranslate(self) -> None:
        """Translate existing projections without recreating the seed owner."""
        self.setWindowTitle(tr("Base de départ"))
        self.description_label.setText(tr(SEED_DESCRIPTION))
        self.download.setText(tr("Télécharger"))
        self.local_file.setText(tr("Ouvrir un fichier local…"))
        self.skip.setText(tr(self._skip_key))
        self.cancel_note.setText(
            tr("Annuler demande l’arrêt de l’opération. Tes choix restent disponibles dans cet accueil.")
        )
        self._render_status()


class _SquadronAbsence(QCheckBox):
    """Keep an untouched preference distinct from a deliberate declaration or correction."""

    def __init__(self, fields: Any) -> None:
        super().__init__()
        self.intent: bool | None = None
        self.declared_at = ""
        self.receive(fields)
        self.clicked.connect(self._choose)

    def receive(self, fields: Any) -> None:
        self.declared_at = next((f.raw for f in fields if f.key == repo.SQUADRON_ABSENT_META_KEY and f.present), "")
        if self.intent is None:
            self.setChecked(bool(self.declared_at))
        elif self.intent == bool(self.declared_at):
            self.intent = None

    def _choose(self, checked: bool) -> None:
        self.intent = checked if checked != bool(self.declared_at) else None

    def describe(self) -> str:
        self.setText(tr("Je n'ai pas d'escadron"))
        text = tr(
            "Ce choix prend effet à l'enregistrement. Si le jeu signale ensuite ton adhésion,"
            " Emerit réactive l'escadron à la date de cet événement."
        )
        text += " " + tr(
            "Pendant cette période, tes nouvelles cibles sont personnelles par défaut"
            " et les avantages d'escadron cessent de compter pour tes gains."
        )
        if self.declared_at:
            try:
                moment = parse_timestamp(self.declared_at)
                date = f"{i18n.interface().date_time(moment, year=True)} UTC"
            except (TypeError, ValueError):
                date = tr("Non reconnu")
            text = tr("Sans escadron depuis le {0}.").format(date) + " " + text
        self.setAccessibleDescription(text)
        return text


def _receive_squadron_choices(form: Any, fields: Any) -> None:
    """Refresh an untouched faction when a confirmed membership changes under the form."""
    previous_absence = form.no_squadron.declared_at
    form.no_squadron.receive(fields)
    faction = next((f.raw for f in fields if f.key == "squadron:faction" and f.present), "")
    if previous_absence != form.no_squadron.declared_at and form.faction_edit.text() == form._received_faction:
        form.faction_edit.setText(faction)
    form._received_faction = faction
    _render_choice_squadron_facts(form)


def _build_choice_pages(self: Any, facts: Any, rules: Any, *, context: str = "welcome") -> None:
    """Build only shared choice controls; each flow owns work and confirmation."""
    from emerit.app import first_launch
    from emerit.app.settings_qt import ConfigValue, JournalValue

    game = QWidget()
    game_layout = QVBoxLayout(game)
    self.game_title = QLabel()
    theme.set_font(self.game_title, "title")
    game_layout.addWidget(self.game_title)
    self.game_intro = QLabel()
    self.game_intro.setWordWrap(True)
    game_layout.addWidget(self.game_intro)
    self.journal_observation = QLabel()
    self.journal_observation.setTextFormat(Qt.TextFormat.PlainText)
    self.journal_observation.setWordWrap(True)
    game_layout.addWidget(self.journal_observation)
    journal_form = QFormLayout()
    self.journal_value = JournalValue()
    self.journal_label = QLabel()
    journal_form.addRow(self.journal_label, self.journal_value)
    game_layout.addLayout(journal_form)
    self.journal_button = QPushButton()
    self.journal_button.setAutoDefault(False)
    self.journal_button.clicked.connect(self._choose_journal_dir)
    game_layout.addWidget(self.journal_button, alignment=Qt.AlignmentFlag.AlignLeft)
    self.journal_note = QLabel()
    self.journal_note.setTextFormat(Qt.TextFormat.PlainText)
    self.journal_note.setWordWrap(True)
    game_layout.addWidget(self.journal_note)
    self.commander_observation = QLabel()
    self.commander_observation.setTextFormat(Qt.TextFormat.PlainText)
    self.commander_observation.setWordWrap(True)
    game_layout.addWidget(self.commander_observation)
    self.game_scope = QLabel()
    self.game_scope.setWordWrap(True)
    self.game_scope.setStyleSheet(theme.muted_style())
    game_layout.addWidget(self.game_scope)
    form = QFormLayout()
    data = ConfigValue(str(self.settings.data_dir))
    data.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    data.setTabChangesFocus(True)
    data.setAccessibleName(tr("Données"))
    self.data_value = data
    self.power_box = QComboBox()
    self.power_box.addItem(tr("— choisis ta puissance —"), "")
    self._rules = rules
    for power in sorted(self._rules.headquarters):
        self.power_box.addItem(power, power)
    self.power_box.setCurrentIndex(max(0, self.power_box.findData(facts.power_candidate)))
    preselected = self.power_box.currentData()
    self._preselected_power = preselected
    self.power_hint_label = QLabel(
        tr("Puissance présélectionnée : {0}").format(preselected)
        if preselected
        else tr("Aucune puissance présélectionnée : choisis-la")
    )
    self.power_hint_label.setWordWrap(True)
    self.power_hint_label.setStyleSheet(theme.muted_style())
    form.addRow(tr("Puissance"), self.power_box)
    self.power_label = form.labelForField(self.power_box)
    form.addRow("", self.power_hint_label)
    form.addRow(tr("Données"), data)
    self.data_label = form.labelForField(data)
    game_layout.addLayout(form)
    game_layout.addStretch()
    self.game_scroll = QScrollArea()
    self.game_scroll.setWidgetResizable(True)
    self.game_scroll.setFrameShape(QFrame.Shape.NoFrame)
    self.game_scroll.setWidget(game)
    self.stack.addWidget(self.game_scroll)
    choices = QWidget()
    choice_layout = QVBoxLayout(choices)
    self.choice_title = QLabel()
    theme.set_font(self.choice_title, "title")
    choice_layout.addWidget(self.choice_title)
    self.choice_intro = QLabel()
    self.choice_intro.setWordWrap(True)
    choice_layout.addWidget(self.choice_intro)
    self.squadron_observation = QLabel()
    self.squadron_event_date = QLabel()
    self.squadron_scope = QLabel()
    for label in (self.squadron_observation, self.squadron_event_date, self.squadron_scope):
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        choice_layout.addWidget(label)
    self.squadron_scope.setStyleSheet(theme.muted_style())
    self.no_squadron = _SquadronAbsence(facts.snapshot.fields)
    choice_layout.addWidget(self.no_squadron)
    self.no_squadron_help = QLabel()
    self.no_squadron_help.setWordWrap(True)
    choice_layout.addWidget(self.no_squadron_help)
    faction_form = QFormLayout()
    faction = next((f.raw for f in facts.snapshot.fields if f.key == "squadron:faction" and f.present), "")
    self._received_faction = faction
    self.faction_edit = QLineEdit(faction)
    self.no_squadron.toggled.connect(
        lambda checked: self.faction_edit.setEnabled(self.no_squadron.isEnabled() and not checked)
    )
    self.faction_edit.setPlaceholderText(tr("la faction mineure de ton escadron (facultatif)"))
    self.faction_edit.setToolTip(
        tr(
            "Le jeu ne l'écrit pas dans les journaux. Emerit retrouve son nom exact à la ponctuation près et suit"
            " ses systèmes dans l'écran Stratégie."
        )
    )
    faction_form.addRow(tr("Faction d'escadron"), self.faction_edit)
    self.faction_label = faction_form.labelForField(self.faction_edit)
    choice_layout.addLayout(faction_form)
    self.faction_note = QLabel()
    self.faction_note.setTextFormat(Qt.TextFormat.PlainText)
    self.faction_note.setWordWrap(True)
    choice_layout.addWidget(self.faction_note)
    for instruction in (self.choice_intro, self.faction_note):
        instruction.setHidden(self.no_squadron.isChecked())
        self.no_squadron.toggled.connect(instruction.setHidden)
    self.changed_facts = QLabel("")
    self.changed_facts.setTextFormat(Qt.TextFormat.PlainText)
    self.changed_facts.setWordWrap(True)
    self.changed_facts.hide()
    choice_layout.addStretch()
    self.choices_scroll = QScrollArea()
    self.choices_scroll.setWidgetResizable(True)
    self.choices_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    self.choices_scroll.setFrameShape(QFrame.Shape.NoFrame)
    self.choices_scroll.setWidget(choices)
    self.stack.addWidget(self.choices_scroll)
    activities = QWidget()
    activities_layout = QVBoxLayout(activities)
    self.activities_title = QLabel()
    theme.set_font(self.activities_title, "title")
    activities_layout.addWidget(self.activities_title)
    self.activities_intro = QLabel()
    self.activities_intro.setWordWrap(True)
    activities_layout.addWidget(self.activities_intro)
    self.activity_choices = ActivityChoices(self._rules, context=context)
    observed = getattr(facts, "activity_choices", None)
    selected_activities = observed.activities if type(observed) is first_launch.StartupActivityFacts else None
    selected_methods = observed.methods if type(observed) is first_launch.StartupActivityFacts else None
    if not (
        type(selected_activities) is frozenset
        and all(type(key) is str for key in selected_activities)
        and selected_activities <= self.activity_choices.activity_boxes.keys()
    ):
        selected_activities = None
    if not (
        type(selected_methods) is frozenset
        and bool(selected_methods)
        and all(type(key) is str for key in selected_methods)
        and selected_methods <= self.activity_choices.method_boxes.keys()
    ):
        selected_methods = None
    self._activity_unknown = selected_activities is None, selected_methods is None
    self.activity_choices.load(selected_activities or (), selected_methods or ())
    activities_layout.addWidget(self.activity_choices)
    self.activities_unknown = QLabel()
    self.methods_unknown = QLabel()
    self.activities_problem = QLabel()
    for label in (self.activities_unknown, self.methods_unknown, self.activities_problem):
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet(f"color: {theme.color('warn')};")
        activities_layout.addWidget(label)
    self.activities_commitment = QLabel()
    self.activities_commitment.setWordWrap(True)
    activities_layout.addWidget(self.activities_commitment)
    self.activities_help = QLabel()
    self.activities_help.setWordWrap(True)
    activities_layout.addWidget(self.activities_help)
    activities_layout.addStretch()
    self.activities_scroll = QScrollArea()
    self.activities_scroll.setWidgetResizable(True)
    self.activities_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    self.activities_scroll.setFrameShape(QFrame.Shape.NoFrame)
    self.activities_scroll.setWidget(activities)
    self.stack.addWidget(self.activities_scroll)


def _render_choice_game_facts(self: Any) -> None:
    """Project the optional initial observations without acquiring anything."""
    game = getattr(self.facts, "game", None)
    state = getattr(game, "directory_state", "unknown")
    labels = {
        "accepted": N_("Dossier de journaux trouvé"),
        "missing": N_("Dossier de journaux introuvable"),
        "data": N_("Dossier de journaux refusé : il contient des données Emerit"),
    }
    key = labels.get(state) if type(state) is str else None
    self.journal_observation.setText(tr(key or N_("État du dossier de journaux inconnu")))
    name = getattr(game, "commander_name", None)
    self.commander_observation.setText(
        tr("Nom de commandant reconnu : {0}").format(name)
        if state == "accepted" and type(name) is str and name
        else tr("Nom de commandant non reconnu")
    )


def _render_choice_squadron_facts(self: Any) -> None:
    """Project an owned historical observation without reading journals or catalogues."""
    self.no_squadron_help.setText(self.no_squadron.describe())
    observed = getattr(self.facts, "squadron", None)
    state, name, moment = "unknown", None, None
    if type(observed) is identity.SquadronObservation:
        try:
            if type(observed.state) is not str or observed.state not in ("observed", "ended", "unknown"):
                raise ValueError("Unknown squadron observation state")
            valid = True
            if observed.state == "observed":
                valid = (
                    valid
                    and type(observed.name) is str
                    and bool(observed.name.strip())
                    and len(observed.name) <= identity.SQUADRON_MAX_NAME_CHARS
                )
                if valid:
                    observed.name.encode("utf-8")
            else:
                valid = valid and observed.name is None
            if observed.event_at is not None:
                valid = valid and type(observed.event_at) is str and observed.state != "unknown"
                if valid:
                    moment = parse_timestamp(observed.event_at)
                    valid = iso_utc(moment) == observed.event_at
            if valid:
                state, name = observed.state, observed.name
            else:
                moment = None
        except (TypeError, ValueError, OverflowError):
            moment = None
    text = tr("Nom d'escadron non reconnu")
    if state == "observed":
        text = tr("Nom d'escadron relevé : {0}").format(name)
    elif state == "ended":
        text = tr("Fin d'appartenance à un escadron relevée")
    self.squadron_observation.setText(text)
    date = tr("Date de l'événement inconnue")
    if moment is not None:
        shown = f"{i18n.Lang(i18n.current(), None).date_time(moment, year=True, seconds=True)} UTC"
        date = tr("Date de l'événement : {0}").format(shown)
    self.squadron_event_date.setText(date)


class FirstLaunchDialog(QDialog):
    """Keep the initial draft until seed work and the final save have finished."""

    WELCOME, GAME, CHOICES, ACTIVITIES, SEED = range(5)

    def __init__(self, session: FirstLaunchSession, facts: Any, *, clock: Any = None) -> None:
        from emerit.app.settings_qt import JournalValue
        from emerit.rules import load_rules

        super().__init__()
        self.session = session
        self.settings = session.settings
        self._entry_settings = self.settings
        self.facts = facts
        self._baseline = facts.snapshot.fields
        self.clock = clock or (lambda: datetime.now(UTC))
        self._busy = False
        self._fatal = False
        self._saved_pending = False
        self._ready = False
        self._aborting = False
        self._picker_active = False
        self._journal_checking = False
        self._journal_generation = 0
        self._journal_choice: str | None = None
        self._journal_settings = self.settings
        self._journal_refusal = ""
        self._power_manual = False
        self._saved_effective_settings: Settings | None = None
        self._saved_journal_selection: profile.JournalSelection | None = None
        self._language_choice: str | None = None
        self._language_refused = False
        self._activity_intent: tuple[frozenset[str], frozenset[str] | None] | None = None
        self._status_spec: tuple[str, tuple[Any, ...]] = ("", ())
        self._warning_facts: Any = None
        self._changed_visible = False
        self._seed_checked = False
        self._seed_admitted = False
        self._seed_ready = False
        self._attempt = None
        self._save_choices = None
        self._save_now = None
        self._worker: threading.Thread | None = None
        self._work_result: Any = None
        self._work_error = False
        self._work_done: Any = None
        self.setWindowTitle(tr("Bienvenue dans Emerit"))
        self.setMinimumWidth(640)
        self.resize(760, 570)
        layout = QVBoxLayout(self)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)
        welcome = QWidget()
        welcome_layout = QVBoxLayout(welcome)
        self.orientation = QLabel()
        self.orientation.setWordWrap(True)
        welcome_layout.addWidget(self.orientation)
        language_form = QFormLayout()
        self.language_box = QComboBox()
        for code, name in i18n.LANGUAGES.items():
            self.language_box.addItem(name, code)
        self.language_label = QLabel()
        language_form.addRow(self.language_label, self.language_box)
        welcome_layout.addLayout(language_form)
        self.language_help = QLabel()
        self.language_help.setWordWrap(True)
        welcome_layout.addWidget(self.language_help)
        self.language_boundary = QLabel()
        self.language_boundary.setWordWrap(True)
        welcome_layout.addWidget(self.language_boundary)
        self.language_error = QLabel()
        self.language_error.setWordWrap(True)
        self.language_error.hide()
        welcome_layout.addWidget(self.language_error)
        self.privacy_label = QLabel()
        self.privacy_label.setWordWrap(True)
        self.privacy_label.setStyleSheet(theme.muted_style())
        welcome_layout.addWidget(self.privacy_label)
        welcome_layout.addStretch()
        self.stack.addWidget(welcome)
        _build_choice_pages(self, facts, load_rules(self.settings.rules_file))
        self.seed_page = _SeedPage(self)
        self.stack.addWidget(self.seed_page)
        self.ready_widget = QWidget()
        ready_layout = QVBoxLayout(self.ready_widget)
        self.ready_title = QLabel()
        theme.set_font(self.ready_title, "title")
        self.ready_saved = QLabel()
        self.ready_help = QLabel()
        for label in (self.ready_title, self.ready_saved, self.ready_help):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            ready_layout.addWidget(label)
        self.ready_buttons: dict[str, QPushButton] = {}
        self.ready_destinations = QLabel()
        self.ready_discord = QLabel()
        for opening in ("here", "destinations", "discord"):
            button = QPushButton()
            button.setAutoDefault(True)
            button.clicked.connect(lambda _checked=False, action=opening: self._finish_saved(action))
            self.ready_buttons[opening] = button
            ready_layout.addWidget(button)
            if opening == "destinations":
                ready_layout.addWidget(self.ready_destinations)
            elif opening == "discord":
                ready_layout.addWidget(self.ready_discord)
        for label in (self.ready_destinations, self.ready_discord):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setStyleSheet(theme.muted_style())
            label.setWordWrap(True)
        ready_layout.addStretch()
        self.ready_widget.hide()
        layout.addWidget(self.ready_widget)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        changed = QWidget()
        changed_layout = QVBoxLayout(changed)
        changed_layout.setContentsMargins(0, 0, 0, 0)
        changed_layout.addWidget(self.changed_facts)
        self.journal_preference_label = QLabel()
        self.journal_preference_label.setWordWrap(True)
        changed_layout.addWidget(self.journal_preference_label)
        self.journal_preference_value = JournalValue()
        changed_layout.addWidget(self.journal_preference_value)
        self.journal_preference_note = QLabel()
        self.journal_preference_note.setWordWrap(True)
        changed_layout.addWidget(self.journal_preference_note)
        self.activities_preference = QLabel()
        self.methods_preference = QLabel()
        for label in (self.activities_preference, self.methods_preference):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            changed_layout.addWidget(label)
        self.changed_scroll = QScrollArea()
        self.changed_scroll.setWidgetResizable(True)
        self.changed_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.changed_scroll.setMaximumHeight(180)
        self.changed_scroll.setWidget(changed)
        self.changed_scroll.hide()
        layout.addWidget(self.changed_scroll)
        self.later_note = QLabel()
        self.later_note.setWordWrap(True)
        layout.addWidget(self.later_note)
        buttons = QDialogButtonBox()
        self.back_button = buttons.addButton(tr("Retour"), QDialogButtonBox.ButtonRole.ActionRole)
        self.next_button = buttons.addButton(tr("Suivant"), QDialogButtonBox.ButtonRole.ActionRole)
        self.start_button = buttons.addButton(tr("Commencer"), QDialogButtonBox.ButtonRole.ActionRole)
        self.later_button = buttons.addButton(tr("Plus tard"), QDialogButtonBox.ButtonRole.RejectRole)
        self.close_button = buttons.addButton(tr("Fermer Emerit"), QDialogButtonBox.ButtonRole.ActionRole)
        self.back_button.clicked.connect(self._back)
        self.next_button.clicked.connect(self._next)
        self.start_button.clicked.connect(self._save)
        self.later_button.clicked.connect(self.reject)
        self.close_button.clicked.connect(self._close_fatal)
        for button in (self.back_button, self.next_button, self.start_button, self.later_button, self.close_button):
            button.setAutoDefault(False)
        layout.addWidget(buttons)
        self.power_box.currentIndexChanged.connect(self._refresh_actions)
        self.power_box.activated.connect(self._mark_manual_power)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(40)
        self.poll_timer.timeout.connect(self._poll_work)
        self.language_box.activated.connect(self._choose_language)
        self.activity_choices.changed.connect(self._activity_changed)
        self._retranslate()
        self._refresh_actions()

    def _has_work(self) -> bool:
        """A dead thread still owes its terminal result to the same owner."""
        return (
            self._picker_active
            or self.seed_page.picking_file
            or self._busy
            or self._work_done is not None
            or self.poll_timer.isActive()
            or (self._worker is not None and self._worker.is_alive())
            or self.seed_page.timer.isActive()
            or self.seed_page._terminal_due
            or self._seed_running()
        )

    def _mark_manual_power(self, _index: int) -> None:
        if (
            self.stack.currentIndex() == self.GAME
            and self.power_box.isEnabled()
            and not self._has_work()
            and not self._fatal
            and not self._saved_pending
            and not self._aborting
        ):
            self._power_manual = True

    def _journal_allowed(self) -> bool:
        return getattr(self.session, "journal_choice_allowed", True) is True

    def _journal_available(self) -> bool:
        return (
            self.stack.currentIndex() == self.GAME
            and self._journal_allowed()
            and self.settings is self._entry_settings
            and self.session.settings is self._entry_settings
            and not self.session.stopped.is_set()
            and not self._has_work()
            and not self._fatal
            and not self._saved_pending
            and not self._aborting
        )

    def _pick_directory(self, start: str) -> str:
        """Keep the existing system picker replaceable in offscreen tests."""
        return QFileDialog.getExistingDirectory(self, tr("Dossier des journaux d'Elite Dangerous"), start)

    def _choose_journal_dir(self) -> None:
        from emerit.app import first_launch

        if not self._journal_available():
            return
        self._picker_active = True
        self._refresh_actions()
        failed = False
        try:
            folder = self._pick_directory(str(self._journal_settings.journal_dir))
        except Exception:  # noqa: BLE001 - no private path or exception is exposed
            folder, failed = "", True
        finally:
            self._picker_active = False
        if not self._journal_available():
            self._refresh_actions()
            return
        if failed:
            self._journal_refusal = "unknown"
            self._render_journal_choice()
            self._refresh_actions()
            return
        if not folder:
            self._refresh_actions()
            return
        try:
            candidate = replace(self._entry_settings, journal_dir=Path(folder).expanduser())
        except Exception:  # noqa: BLE001 - invalid picker values cannot become an intention
            self._journal_refusal = "unknown"
            self._render_journal_choice()
            self._refresh_actions()
            return
        self._journal_generation += 1
        generation = self._journal_generation
        serial = generation + 1
        self._journal_checking = True
        self._render_journal_choice()

        def work() -> Any:
            if self.session.stopped.is_set() or self.session.settings is not self._entry_settings:
                return None
            context = first_launch.capture_context(candidate, owner=id(self.session), serial=serial)
            return first_launch.read_selected_journal_facts(candidate, context, stopped=self.session.stopped.is_set)

        def received(result: Any, error: bool) -> None:
            if generation != self._journal_generation:
                return
            self._journal_checking = False
            if (
                self._aborting
                or self.session.stopped.is_set()
                or self.settings is not self._entry_settings
                or self.session.settings is not self._entry_settings
                or not self._journal_allowed()
            ):
                self._render_journal_choice()
                return
            valid = (
                not error
                and type(result) is first_launch.StartupFacts
                and type(result.context) is first_launch.StartupContext
                and type(result.snapshot) is first_launch.StartupSnapshot
                and result.context.settings_identity == id(candidate)
                and result.context.owner == id(self.session)
                and result.context.serial == serial
                and result.context.journal_path == str(candidate.journal_dir)
                and result.context.db_path == str(self._entry_settings.db_path)
                and result.snapshot.context == result.context
                and result.snapshot.state in ("received", "database_absent")
                and type(result.snapshot.fields) is tuple
                and all(type(field) is first_launch.MetaField for field in result.snapshot.fields)
                and tuple(field.key for field in result.snapshot.fields) == first_launch.CHOICE_KEYS
            )
            game = result.game if valid and type(result.game) is first_launch.StartupGameFacts else None
            state = getattr(game, "directory_state", "unknown")
            if state != "accepted":
                self._journal_refusal = state if type(state) is str and state in {"missing", "data"} else "unknown"
            else:
                self._journal_choice = str(candidate.journal_dir)
                self._journal_settings = candidate
                self.facts = result
                self._journal_refusal = ""
                self._attempt = self._save_choices = self._save_now = None
                if not self._power_manual and result.snapshot.fields == self._baseline:
                    self.power_box.setCurrentIndex(max(0, self.power_box.findData(result.power_candidate)))
                    self._preselected_power = self.power_box.currentData()
                self._render_game_facts()
            self._retranslate()

        try:
            self._run_work(work, received)
        except (OSError, RuntimeError):
            if self._has_work():
                if self._abort_before_engine():
                    QDialog.reject(self)
            else:
                self._journal_checking = False
                self._journal_refusal = "unknown"
                self._render_journal_choice()
                self._refresh_actions()

    def _render_journal_choice(self) -> None:
        """Project the admitted path and proposal status without filesystem reads."""
        path = str(self._journal_settings.journal_dir)
        if self.journal_value.toPlainText() != path:
            self.journal_value.setPlainText(path)
        self.journal_label.setText(tr("Dossier de journaux"))
        self.journal_value.setAccessibleName(tr("Dossier de journaux"))
        self.journal_button.setText(tr("Choisir le dossier…"))
        if not self._journal_allowed():
            text = tr("Le dossier de journaux a été fixé en ligne de commande. Il est conservé pour ce lancement.")
        elif self._journal_checking:
            text = tr("Vérification du dossier de journaux…")
        elif self._journal_refusal == "missing":
            text = tr("Le dossier proposé est introuvable. Le dossier et les observations précédents sont conservés.")
        elif self._journal_refusal == "data":
            text = tr(
                "Le dossier proposé est refusé car il contient le dossier des données d'Emerit."
                " Le dossier et les observations précédents sont conservés."
            )
        elif self._journal_refusal:
            text = tr(
                "Impossible de vérifier le dossier proposé. Le dossier et les observations précédents sont conservés."
            )
        elif self._journal_choice is not None and not self._saved_pending:
            text = tr("Le dossier choisi sera utilisé pour ce lancement après l'enregistrement final.")
        else:
            text = ""
        self.journal_note.setText(text)
        self.journal_note.setVisible(bool(text))

    def _choose_language(self, index: int) -> None:
        code = self.language_box.itemData(index)
        if self._ready or self._has_work() or self._fatal or self._saved_pending or self._aborting:
            self._retranslate()
            return
        if not i18n.preview(code):
            self._language_refused = True
            self._retranslate()
            return
        if self._language_choice != code:
            self._language_choice = code
            self._attempt = None
            self._save_choices = None
            self._save_now = None
        self._language_refused = False
        self._retranslate()

    def _set_status(self, key: str, *args: Any) -> None:
        self._status_spec = key, args
        self._render_status()

    def _render_status(self) -> None:
        key, args = self._status_spec
        text = tr(key).format(*args) if key else ""
        if self._warning_facts is not None:
            text += "\n\n" + present.squadron_sale_warning(self._warning_facts)
        self.status.setText(text)

    def _activity_changed(self) -> None:
        """A changed draft needs a new explicit Next confirmation."""
        if self._ready:
            return
        self._activity_intent = None
        self._refresh_actions()

    def _refresh_activity_notes(self) -> None:
        values = self.activity_choices.values()
        unknown_activities = self._activity_unknown[0] and not values["activities"]
        unknown_methods = self._activity_unknown[1] and not values["methods"]
        self.activities_unknown.setText(
            tr(
                "Les activités ne sont pas reconnues. Choisis au moins une activité pour continuer ;"
                " ton choix ne sera enregistré qu'à la fin de cet accueil."
            )
        )
        self.methods_unknown.setText(
            tr(
                "Les méthodes de minage ne sont pas reconnues. Choisis une méthode si tu pratiques le minage ;"
                " sinon leur préférence restera inchangée."
            )
        )
        self.activities_unknown.setVisible(unknown_activities)
        self.methods_unknown.setVisible(unknown_methods)
        problem = self.activity_choices.problem()
        self.activities_problem.setText(problem)
        self.activities_problem.setVisible(bool(problem))

    def _render_activity_preferences(self) -> None:
        """Project the two received preference fields without displaying arbitrary raw data."""
        from emerit.app import first_launch
        from emerit.storage import repo

        fields = {field.key: field for field in self._baseline}
        facts = first_launch.activity_facts(self.settings, self._baseline)
        activity = fields.get(repo.ACTIVITIES_META_KEY)
        self.activities_preference.setVisible(activity is not None)
        if activity is not None:
            if not activity.present:
                text = tr("aucune préférence enregistrée : choix par défaut")
            elif facts.activities is None:
                text = tr("préférence non reconnue")
            elif not facts.activities:
                text = tr("aucune activité sélectionnée")
            else:
                text = ", ".join(
                    present.activity_box_label(key)
                    for key in self.activity_choices.activity_boxes
                    if key in facts.activities
                )
            self.activities_preference.setText(tr("Activités actuellement enregistrées : {0}").format(text))
        method = fields.get(repo.MINING_METHODS_META_KEY)
        self.methods_preference.setVisible(method is not None)
        if method is not None:
            if not method.present:
                text = (
                    tr("aucune préférence enregistrée : méthodes configurées")
                    if facts.methods is not None
                    else tr("aucune préférence enregistrée : méthodes non reconnues")
                )
            elif method.raw == "":
                text = (
                    tr("préférence vide : méthodes configurées")
                    if facts.methods is not None
                    else tr("préférence vide : méthodes non reconnues")
                )
            elif facts.methods is None:
                text = tr("préférence non reconnue")
            else:
                text = ", ".join(
                    present.method_name(key) for key in self.activity_choices.method_boxes if key in facts.methods
                )
            self.methods_preference.setText(tr("Méthodes de minage actuellement enregistrées : {0}").format(text))

    def _render_changed_facts(self) -> None:
        if not self._changed_visible:
            return
        current = {field.key: field.raw for field in self._baseline if field.present}
        raw = current.get("ui:language")
        code = i18n.normalize(raw) if type(raw) is str else None
        language = i18n.LANGUAGES[code] if code else tr("non définie") if raw in (None, "") else tr("non reconnue")
        text = tr("Choix actuellement enregistrés : puissance {0} ; faction {1} ; langue de l'interface {2}.").format(
            current.get("ui:power") or "—", current.get("squadron:faction") or "—", language
        )
        absence = current.get(repo.SQUADRON_ABSENT_META_KEY) or tr("Aucune préférence enregistrée")
        text += "\n" + tr("{0} : {1}").format(tr("Absence d'escadron déclarée"), absence)
        text += "\n" + tr("Langue affichée dans cet accueil : {0}.").format(i18n.LANGUAGES[i18n.current()])
        if self._language_choice is None:
            text += "\n" + tr(
                "Sans nouveau choix de langue, la préférence enregistrée sera conservée ;"
                " cet accueil gardera la langue affichée."
            )
        self.changed_facts.setText(text)
        self.changed_scroll.show()
        field = next((field for field in self._baseline if field.key == "ui:journal_dir"), None)
        raw_path = field.raw if field is not None and field.present else None
        has_value = type(raw_path) is str and bool(raw_path)
        if has_value:
            self.journal_preference_label.setText(tr("Préférence de dossier de journaux actuellement enregistrée"))
            if self.journal_preference_value.toPlainText() != raw_path:
                self.journal_preference_value.setPlainText(raw_path)
        elif field is not None and field.present and raw_path == "":
            self.journal_preference_label.setText(
                tr("Préférence de dossier de journaux actuellement enregistrée : vide.")
            )
        else:
            self.journal_preference_label.setText(
                tr("Préférence de dossier de journaux actuellement enregistrée : aucune.")
            )
        self.journal_preference_value.setVisible(has_value)
        self.journal_preference_value.setAccessibleName(
            tr("Préférence de dossier de journaux actuellement enregistrée")
        )
        self.journal_preference_note.setText(
            tr(
                "Sans nouveau choix de dossier, la préférence enregistrée sera conservée ;"
                " ce lancement gardera son dossier initial."
            )
            if self._journal_choice is None
            else ""
        )
        self.journal_preference_note.setVisible(self._journal_choice is None)
        self._render_activity_preferences()

    def _render_game_facts(self) -> None:
        _render_choice_game_facts(self)

    def _render_squadron_facts(self) -> None:
        _render_choice_squadron_facts(self)

    def _retranslate(self) -> None:
        """Project translated labels from canonical state, retaining all owners."""
        self.setWindowTitle(tr("Bienvenue dans Emerit"))
        self.orientation.setText(
            tr("Emerit t'aide à choisir où gagner des mérites, défendre ta puissance et soutenir ta faction.")
            + "\n\n"
            + tr("Il s'appuie sur tes journaux de jeu et des données publiques.")
            + "\n\n"
            + tr("Vérifie la langue de l'interface, puis renseigne ta puissance et, si tu le souhaites, ta faction.")
        )
        was_blocked = self.language_box.blockSignals(True)
        self.language_box.setCurrentIndex(self.language_box.findData(i18n.current()))
        self.language_box.blockSignals(was_blocked)
        self.language_label.setText(tr("Langue de l'interface"))
        self.language_box.setAccessibleName(tr("Langue de l'interface"))
        self.language_help.setText(
            tr("Ton choix s'affiche immédiatement dans cet accueil. Il sera enregistré avec tes autres choix à la fin.")
        )
        self.language_boundary.setText(
            tr(
                "Ce choix ne modifie pas les réglages des termes du jeu ni la langue des salons Discord."
                " Les termes réglés comme l'interface suivent l'aperçu."
            )
        )
        self.language_error.setText(
            tr("Impossible d'afficher cette langue. La langue actuelle de l'accueil est conservée.")
        )
        self.language_error.setVisible(self._language_refused)
        self.privacy_label.setText(tr(PRIVACY_TEXT))
        self.game_title.setText(tr("Ton jeu"))
        self.game_intro.setText(tr("Vérifie les observations ci-dessous, puis confirme ta puissance."))
        self._render_game_facts()
        self._render_journal_choice()
        self.game_scope.setText(
            tr(
                "Un dossier trouvé ne signifie pas que la collecte des journaux est active."
                " Un nom reconnu ne confirme pas que ce commandant est en jeu."
            )
        )
        self.choice_title.setText(tr("Ton escadron"))
        self.choice_intro.setText(
            tr("Si tu le souhaites, renseigne la faction de ton escadron avant les données de départ.")
        )
        self._render_squadron_facts()
        self.squadron_scope.setText(
            tr(
                "Ce relevé peut être ancien. Il ne confirme pas ton appartenance actuelle à un escadron"
                " et n'indique pas ses avantages."
            )
        )
        self.faction_note.setText(
            tr(
                "Tu peux saisir le nom exact de la faction de ton escadron. Ce relevé ne la détermine pas."
                " Après l'étape des données de départ, tu pourras compléter ce choix dans l'écran Réglages."
            )
        )
        self.activities_title.setText(tr("Tes activités"))
        self.activities_intro.setText(
            tr(
                "Choisis les activités à mérites que tu souhaites pratiquer."
                " Emerit s'en servira pour comparer les destinations."
            )
        )
        self.activities_commitment.setText(
            tr(
                "Suivant confirme tes choix pour cet accueil. Ils seront enregistrés à la fin,"
                " après l'étape des données de départ."
            )
        )
        self.activities_help.setText(tr("Tu pourras modifier ces choix avec « Modifier » dans l'écran Destinations."))
        self.ready_title.setText(tr("C'est prêt"))
        self.ready_saved.setText(tr("Tes choix sont enregistrés."))
        self.ready_help.setText(tr("Lance le jeu depuis ton lanceur habituel, puis consulte l'écran Ici."))
        self.ready_buttons["here"].setText(tr("Ouvrir l'écran Ici"))
        self.ready_buttons["destinations"].setText(tr("Voir où gagner des mérites"))
        self.ready_buttons["discord"].setText(tr("Configurer Discord"))
        self.ready_destinations.setText(
            tr("L’écran Destinations ouvre la première recommandation disponible ou indique où en est le calcul.")
        )
        self.ready_discord.setText(present.screen("settings")[0] + " / " + tr("Discord"))
        self.activity_choices.relabel(self._rules)
        self.data_label.setText(tr("Données"))
        self.data_value.setAccessibleName(tr("Données"))
        self.power_label.setText(tr("Puissance"))
        self.faction_label.setText(tr("Faction d'escadron"))
        self.power_box.setItemText(0, tr("— choisis ta puissance —"))
        self.power_hint_label.setText(
            tr("Puissance présélectionnée : {0}").format(self._preselected_power)
            if self._preselected_power
            else tr("Aucune puissance présélectionnée : choisis-la")
        )
        self.faction_edit.setPlaceholderText(tr("la faction mineure de ton escadron (facultatif)"))
        self.faction_edit.setToolTip(
            tr(
                "Le jeu ne l'écrit pas dans les journaux. Emerit retrouve son nom exact à la ponctuation près et suit"
                " ses systèmes dans l'écran Stratégie."
            )
        )
        revisit_path = " › ".join((present.screen("settings")[0], tr("Profil de jeu"), tr("Revoir l'accueil")))
        resume_note = tr("Pour reprendre, ouvre {0}.").format(revisit_path)
        self.later_button.setToolTip(resume_note)
        self.later_note.setText(
            tr("Plus tard ou fermer cet accueil ouvre Emerit sans enregistrer les choix saisis ici.")
            + " "
            + tr("Les données de départ déjà installées et un refus déjà enregistré sont conservés.")
            + " "
            + resume_note
        )
        for button, key in (
            (self.back_button, N_("Retour")),
            (self.next_button, N_("Suivant")),
            (self.start_button, N_("Commencer")),
            (self.later_button, N_("Plus tard")),
            (self.close_button, N_("Fermer Emerit")),
        ):
            button.setText(tr(key))
        self.seed_page.retranslate()
        self._render_status()
        self._render_changed_facts()
        self._refresh_actions()

    def _seed_running(self) -> bool:
        worker = self.seed_page._thread
        return worker is not None and worker.is_alive()

    def _refresh_actions(self) -> None:
        busy = self._has_work()
        if self._ready:
            for button in (self.back_button, self.next_button, self.start_button, self.later_button, self.close_button):
                button.hide()
                button.setEnabled(False)
            for control in (
                self.power_box,
                self.faction_edit,
                self.no_squadron,
                self.language_box,
                self.journal_button,
                self.activity_choices,
                self.seed_page.download,
                self.seed_page.local_file,
                self.seed_page.skip,
            ):
                control.setEnabled(False)
            self.stack.hide()
            self.ready_widget.show()
            self.status.hide()
            self.changed_scroll.hide()
            self.later_note.hide()
            for button in self.ready_buttons.values():
                button.setEnabled(not busy and not self._fatal and not self._aborting)
            self._refresh_default_action()
            return
        self._refresh_activity_notes()
        self.journal_button.setEnabled(self._journal_available())
        self.language_box.setEnabled(not busy and not self._fatal and not self._saved_pending and not self._aborting)
        if self._saved_pending:
            for button in (self.back_button, self.next_button, self.later_button, self.close_button):
                button.hide()
            self.start_button.show()
            self.start_button.setEnabled(not self._busy)
            self.power_box.setEnabled(False)
            self.faction_edit.setEnabled(False)
            self.no_squadron.setEnabled(False)
            self.seed_page._enable_sources(False)
            self.seed_page.skip.setEnabled(False)
            self.later_note.hide()
            self._refresh_default_action()
            return
        data_page = self.stack.currentIndex() == self.SEED
        self.back_button.setVisible(self.stack.currentIndex() != self.WELCOME and not self._fatal)
        self.back_button.setEnabled(not busy)
        self.next_button.setVisible(not data_page and not self._fatal)
        self.next_button.setEnabled(
            not busy
            and (self.stack.currentIndex() == self.WELCOME or bool(self.power_box.currentData()))
            and (self.stack.currentIndex() != self.ACTIVITIES or not self.activity_choices.problem())
        )
        self.start_button.setVisible(data_page and not self._fatal)
        self.start_button.setEnabled(
            not busy and self._seed_ready and bool(self.power_box.currentData()) and self._activity_intent is not None
        )
        self.later_button.setVisible(not self._fatal)
        self.later_button.setEnabled(not busy)
        self.close_button.setVisible(self._fatal)
        self.close_button.setEnabled(not busy)
        self.later_note.setVisible(not self._fatal)
        self.power_box.setEnabled(not busy and not self._fatal)
        self.no_squadron.setEnabled(not busy and not self._fatal)
        self.faction_edit.setEnabled(self.no_squadron.isEnabled() and not self.no_squadron.isChecked())
        self.activity_choices.setEnabled(
            not busy and not self._fatal and not self._saved_pending and not self._aborting
        )
        if self._busy or self._fatal or self._aborting or not self._seed_checked or self._seed_ready:
            self.seed_page._enable_sources(False)
            self.seed_page.skip.setEnabled(False)
        self._refresh_default_action()

    def _refresh_default_action(self) -> None:
        """Keep Enter on the enabled forward action of the current page."""
        for button in (self.back_button, self.next_button, self.start_button, self.later_button, self.close_button):
            button.setDefault(False)
        for button in self.ready_buttons.values():
            button.setDefault(False)
        if self._has_work() or self._aborting:
            return
        if self._ready:
            action = next(
                (button for button in self.ready_buttons.values() if button.hasFocus()), self.ready_buttons["here"]
            )
            if action.isEnabled():
                action.setDefault(True)
            return
        if self._fatal:
            action = self.close_button
        elif self._saved_pending or self.stack.currentIndex() == self.SEED:
            action = self.start_button
        else:
            action = self.next_button
        if not action.isHidden() and action.isEnabled():
            action.setDefault(True)

    def _run_work(self, work: Any, done: Any) -> None:
        if self._ready or self._has_work() or self._aborting:
            return
        self._busy = True
        self._work_result = None
        self._work_error = False
        self._work_done = done

        def call() -> None:
            try:
                self._work_result = work()
            except Exception:  # noqa: BLE001 - no private exception is rendered
                self._work_error = True

        self._worker = threading.Thread(target=call, name="emerit-initial-choice", daemon=True)
        try:
            self._worker.start()
        except (OSError, RuntimeError):
            if self._worker.ident is None and not self._worker.is_alive():
                self._worker = None
                self._busy = False
                self._work_done = None
            raise
        self.poll_timer.start()
        self._refresh_actions()

    def _poll_work(self) -> None:
        if self._worker is None or self._worker.is_alive():
            return
        self._worker.join()
        self.poll_timer.stop()
        self._busy = False
        done, self._work_done = self._work_done, None
        if done is not None:
            done(self._work_result, self._work_error)
        self._refresh_actions()

    def _back(self) -> None:
        if (
            not self._ready
            and not self._saved_pending
            and not self._has_work()
            and not self._fatal
            and not self._aborting
        ):
            previous = {
                self.GAME: self.WELCOME,
                self.CHOICES: self.GAME,
                self.ACTIVITIES: self.CHOICES,
                self.SEED: self.ACTIVITIES,
            }.get(self.stack.currentIndex())
            if previous is not None:
                self.stack.setCurrentIndex(previous)
                self._refresh_actions()

    def _next(self) -> None:
        if self._ready or self._saved_pending or self._has_work() or self._fatal or self._aborting:
            return
        if self.stack.currentIndex() == self.WELCOME:
            self.stack.setCurrentIndex(self.GAME)
            self._refresh_actions()
            return
        if self.stack.currentIndex() == self.GAME:
            if not self.power_box.currentData():
                return
            self.stack.setCurrentIndex(self.CHOICES)
            self._refresh_actions()
            return
        if self.stack.currentIndex() == self.CHOICES:
            if not self.power_box.currentData():
                return
            self.stack.setCurrentIndex(self.ACTIVITIES)
            self._refresh_actions()
            return
        if self.stack.currentIndex() != self.ACTIVITIES or not self.power_box.currentData():
            return
        if self.activity_choices.problem():
            return
        values = self.activity_choices.values()
        self._activity_intent = (
            values["activities"],
            values["methods"] if MINING_ACTIVITY in values["activities"] else None,
        )
        self.stack.setCurrentIndex(self.SEED)
        if not self._seed_checked:

            def admission() -> bool:
                return bool(
                    self.settings.seed_url
                    and seed.offer_wanted(self.settings.db_path)
                    and seed.automatic_offer_status(self.settings).state == "eligible"
                )

            def received(eligible: Any, error: bool) -> None:
                self._seed_checked = True
                self._seed_admitted = not error and eligible is True
                if error or eligible is not True:
                    self._seed_ready = True
                    self.seed_page.download.hide()
                    self.seed_page.local_file.hide()
                    self.seed_page.skip.hide()
                    self.seed_page.cancel_note.hide()
                    self.seed_page._set_status(N_("Les données de départ ne sont pas proposées pour ce lancement."))
                else:
                    self.seed_page._enable_sources(True)
                    self.seed_page.skip.setEnabled(True)

            self._run_work(admission, received)
        self._refresh_actions()

    def _continue_without(self) -> None:
        if (
            self._ready
            or self._saved_pending
            or self._has_work()
            or self._fatal
            or self._aborting
            or not self._seed_admitted
        ):
            return
        plain = self.seed_page._thread is None and not self.seed_page.cancelled and not self.seed_page.error

        def work() -> str | None:
            if plain:
                try:
                    seed.decline(self.settings)
                except db.MigrationBusy:
                    return "database_busy"
            return None

        def done(result: Any, error: bool) -> None:
            if error or result == "database_busy":
                self._set_status(
                    db.MigrationBusy.template
                    if result == "database_busy"
                    else N_("Impossible d'enregistrer tes choix. Ta saisie est conservée dans cet accueil.")
                )
                self.seed_page._enable_sources(True)
                self.seed_page.skip.setEnabled(True)
                return
            self._seed_ready = True
            if plain:
                self.session.seed_effect = "declined"
            self.seed_page._enable_sources(False)
            self.seed_page.skip.setEnabled(False)
            self.seed_page._set_status(N_("Continuer sans"))

        self._run_work(work, done)

    def _save(self) -> None:
        from emerit.app import first_launch

        if self._ready:
            return
        if self._saved_pending:
            self._show_ready()
            return
        if (
            self._has_work()
            or self._fatal
            or self._aborting
            or not self._seed_ready
            or self.stack.currentIndex() != self.SEED
            or self._activity_intent is None
        ):
            return
        choices = first_launch.InitialChoices(
            str(self.power_box.currentData() or ""),
            self.faction_edit.text().strip(),
            self._language_choice,
            self._journal_choice,
            self._activity_intent[0],
            self._activity_intent[1],
            self.no_squadron.intent,
        )
        if not choices.power:
            return
        if choices != self._save_choices:
            self._attempt = None
            self._save_now = self.clock()
            self._save_choices = choices
        self._set_status(N_("Enregistrement en cours…"))

        def retain_usage() -> None:
            from emerit.storage.usage import Lease

            # The verified choice connection now protects the handoff to the engine.
            if self.session.lease is None:
                self.session.lease = Lease(self.settings.db_path)

        def work() -> Any:
            if self.session.settings is not self.settings or self.session.stopped.is_set():
                return None
            if self._attempt is not None:
                context, fields = self._attempt.context, self._attempt.baseline
            else:
                context = first_launch.capture_context(self.settings, owner=id(self.session), serial=1)
                snapshot = first_launch.read_choice_snapshot(
                    self.settings, context, stopped=self.session.stopped.is_set
                )
                if snapshot.state == "unknown":
                    return None
                if snapshot.fields != self._baseline:
                    return ("baseline_changed", snapshot.fields)
                fields = self._baseline
            return first_launch.save_initial_choices(
                self.settings,
                choices,
                now=self._save_now,
                expected_context=context,
                expected_fields=fields,
                stopped=self.session.stopped.is_set,
                retry_attempt=self._attempt,
                journal_choice_allowed=self._journal_allowed(),
                retain_usage=retain_usage,
            )

        def received(result: Any, error: bool) -> None:
            if self._ready:
                return
            if error:
                self._fatal = True
                self._set_status(N_("Impossible de terminer cette opération. Ferme Emerit."))
            elif type(result) is tuple and result[0] == "baseline_changed":
                self._baseline = result[1]
                _receive_squadron_choices(self, self._baseline)
                self._attempt = None
                self._save_choices = None
                self._changed_visible = True
                self._render_changed_facts()
                self.changed_facts.show()
                self._set_status(
                    N_(
                        "Les informations enregistrées ont changé pendant cet accueil. Clique de nouveau sur Commencer"
                        " pour confirmer les choix saisis ici."
                    )
                )
            elif result is None or result.state == "safe_failure":
                if result is not None:
                    self._attempt = result.attempt
                    if result.reason == "changed":
                        self._attempt = None
                        self._save_choices = None
                if result is not None and result.reason == "database_busy":
                    self._set_status(db.MigrationBusy.template)
                elif result is not None and result.reason in {"journal_missing", "journal_data", "journal_unknown"}:
                    self._set_status(
                        N_(
                            "Le dossier choisi n'a pas pu être validé. Le choix saisi est conservé ;"
                            " choisis un dossier ou réessaie l'enregistrement."
                        )
                    )
                else:
                    self._set_status(
                        N_("Impossible d'enregistrer tes choix. Ta saisie est conservée dans cet accueil.")
                    )
            elif result.state == "saved":
                effective = getattr(result, "effective_settings", None)
                if effective is None and self._journal_choice is None:
                    effective = self._entry_settings
                expected_path = (
                    self._entry_settings.journal_dir
                    if self._journal_choice is None
                    else Path(self._journal_choice).expanduser()
                )
                if (
                    type(effective) is not Settings
                    or replace(effective, journal_dir=self._entry_settings.journal_dir) != self._entry_settings
                    or effective.journal_dir != expected_path
                    or (not self._journal_allowed() and effective.journal_dir != self._entry_settings.journal_dir)
                ):
                    self._fatal = True
                    self._set_status(N_("Impossible de terminer cette opération. Ferme Emerit."))
                    return
                self._saved_effective_settings = effective
                self._saved_journal_selection = None
                if type(result) is first_launch.InitialSaveResult:
                    attempt = result.attempt
                    if (
                        result.commit_state == "confirmed"
                        and result.cleanup_confirmed is True
                        and type(attempt) is first_launch.InitialAttempt
                        and type(attempt.context) is first_launch.StartupContext
                        and type(attempt.choices) is first_launch.InitialChoices
                        and attempt.context.owner == id(self.session)
                        and attempt.context.settings_identity == id(self._entry_settings)
                        and attempt.context.db_path == str(self._entry_settings.db_path)
                        and attempt.context.journal_path == str(self._entry_settings.journal_dir)
                        and attempt.journal_choice_allowed is True
                        and self._journal_allowed()
                        and self._journal_choice is not None
                        and attempt.choices.journal_dir == str(expected_path)
                        and effective.journal_dir != self._entry_settings.journal_dir
                    ):
                        self._saved_journal_selection = profile.JournalSelection(effective)
                if result.warning_facts is not None:
                    self._warning_facts = result.warning_facts
                    self._saved_pending = True
                    self._set_status(N_("Tes choix sont enregistrés. Clique sur Commencer pour ouvrir Emerit."))
                else:
                    self._show_ready()
            else:
                self._fatal = True
                if result.commit_state == "confirmed":
                    message = N_("Tes choix sont enregistrés, mais Emerit ne peut pas continuer. Ferme Emerit.")
                elif result.commit_state == "unknown":
                    message = N_("L'enregistrement de tes choix n'est pas confirmé. Ferme Emerit.")
                else:
                    message = N_("Impossible de terminer cette opération. Ferme Emerit.")
                self._set_status(message)

        self._run_work(work, received)

    def reject(self) -> None:
        from emerit.app.first_launch import FlowOutcome

        if self._aborting:
            return
        if self._ready:
            self._finish_saved()
            return
        if self._saved_pending:
            self._finish_saved()
            return
        if self.seed_page.timer.isActive() and not self._seed_running():
            self.seed_page._poll()
        if self._has_work():
            if self._seed_running():
                self.seed_page.reject()
            return
        if self._fatal:
            self._close_fatal()
            return
        self.session.outcome = FlowOutcome("later", seed_effect=self.session.seed_effect)
        QDialog.reject(self)

    def _show_ready(self) -> None:
        """Present only a received commit, after its worker has been joined."""
        if self._ready or self._aborting or self._fatal or self._has_work():
            return
        if type(self._saved_effective_settings) is not Settings:
            self._fatal = True
            self._set_status(N_("Impossible de terminer cette opération. Ferme Emerit."))
            self._refresh_actions()
            return
        self._saved_pending = False
        self._ready = True
        self._refresh_actions()
        self.ready_buttons["here"].setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh_default_action()

    def _finish_saved(self, opening: str = "here") -> None:
        from emerit.app.first_launch import FlowOutcome

        if self._aborting or self._has_work() or self._fatal or not (self._ready or self._saved_pending):
            return
        effective = self._saved_effective_settings
        if effective is None and self._journal_choice is None:
            effective = self._entry_settings
        if effective is None:
            self._fatal = True
            self._set_status(N_("Impossible de terminer cette opération. Ferme Emerit."))
            self._refresh_actions()
            return
        self.session.outcome = FlowOutcome(
            "saved",
            seed_effect=self.session.seed_effect,
            effective_settings=effective,
            opening=opening,
            journal_selection=self._saved_journal_selection,
        )
        QDialog.accept(self)

    def accept(self) -> None:
        if self._aborting:
            return
        if self._ready:
            self._finish_saved()
            return
        if self.stack.currentIndex() != self.SEED:
            self._next()
        else:
            self._save()

    def _close_fatal(self) -> None:
        from emerit.app.first_launch import FlowOutcome

        if self._fatal and not self._has_work():
            self.session.outcome = FlowOutcome("close", seed_effect=self.session.seed_effect)
            QDialog.reject(self)

    def _abort_before_engine(self) -> bool:
        """Drain already launched work through its owners before restoration."""
        from emerit.app.first_launch import FlowOutcome

        self._aborting = True
        self._fatal = True
        self.session.stopped.set()
        self.session.outcome = FlowOutcome("close", reason="interrupted", seed_effect=self.session.seed_effect)
        if self._picker_active:
            self._refresh_actions()
            return False
        if self.seed_page.timer.isActive() or self.seed_page._terminal_due or self._seed_running():
            self.seed_page.cancelled = True
            self.seed_page._set_status(N_("annulation…"))
        if (self._work_done is not None and self._worker is not None and self._worker.ident is None) or (
            self.seed_page._terminal_due and self.seed_page._thread is not None and self.seed_page._thread.ident is None
        ):
            return False
        if self._work_done is not None and self._worker is not None:
            self.poll_timer.start()
        if self.seed_page._terminal_due:
            self.seed_page.timer.start()
        self._refresh_actions()
        if self._has_work():
            loop = QEventLoop(self)
            timer = QTimer(self)
            timer.setInterval(20)
            timer.timeout.connect(lambda: loop.quit() if not self._has_work() else None)
            timer.start()
            loop.exec()
            timer.stop()
            timer.deleteLater()
        if self._has_work():
            return False
        for worker in (self._worker, self.seed_page._thread):
            if worker is not None and worker.ident is not None:
                worker.join()
        self.session.outcome = FlowOutcome("close", reason="interrupted", seed_effect=self.session.seed_effect)
        return True

    def closeEvent(self, event: Any) -> None:
        event.ignore()
        self.reject()


class FirstLaunchSession:
    """Own startup resources separately from the detached flow outcome."""

    def __init__(self, settings: Settings, *, journal_choice_allowed: bool = True) -> None:
        self.settings = settings
        self.journal_choice_allowed = journal_choice_allowed
        self.stopped = threading.Event()
        self.lease: Any = None
        self.dialog: FirstLaunchDialog | None = None
        self.outcome: Any = None
        self.seed_effect = "none"
        self._interface_before = i18n.capture_interface()

    def run(self) -> Any:
        try:
            outcome = self._run()
        except BaseException:
            if self.dialog is None or self.dialog._abort_before_engine():
                i18n.restore_interface(self._interface_before)
            raise
        if self.dialog is not None and self.dialog._has_work():
            if not self.dialog._abort_before_engine():
                from emerit.app.first_launch import FlowOutcome

                return FlowOutcome("close", reason="cleanup_pending", seed_effect=self.seed_effect)
            outcome = self.outcome
        if outcome.kind != "saved":
            i18n.restore_interface(self._interface_before)
        return outcome

    def _run(self) -> Any:
        from emerit.app import first_launch

        captured_settings = self.settings
        captured_db = str(captured_settings.db_path)
        captured_journals = str(captured_settings.journal_dir)
        result: list[Any] = []

        def work() -> None:
            try:
                context = first_launch.capture_context(captured_settings, owner=id(self), serial=0)
                result.append(first_launch.read_startup_facts(captured_settings, context, stopped=self.stopped.is_set))
            except Exception:  # noqa: BLE001 - the optional probe cannot forbid normal startup
                pass

        worker = threading.Thread(target=work, name="emerit-startup-facts", daemon=True)
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(40)
        timer.timeout.connect(lambda: loop.quit() if not worker.is_alive() else None)
        worker.start()
        timer.start()
        loop.exec()
        timer.stop()
        worker.join()
        if (
            not result
            or result[0].snapshot.state == "unknown"
            or self.settings is not captured_settings
            or self.stopped.is_set()
            or str(self.settings.db_path) != captured_db
            or str(self.settings.journal_dir) != captured_journals
        ):
            return first_launch.FlowOutcome("not_presented", reason="probe_unknown")
        facts = result[0]
        welcomed = next(
            (field.raw for field in facts.snapshot.fields if field.key == "ui:welcomed" and field.present), ""
        )
        if welcomed:
            offer_seed(self.settings)
            return first_launch.FlowOutcome("not_presented")
        self.dialog = FirstLaunchDialog(self, facts)
        self.dialog.exec()
        if self.outcome is None:
            self.dialog._abort_before_engine()
        return self.outcome or first_launch.FlowOutcome("close", reason="missing_outcome", seed_effect=self.seed_effect)

    def close(self) -> None:
        self.stopped.set()
        if self.dialog is not None and self.dialog._has_work():
            raise RuntimeError("First-launch resources still owe a terminal result")
        if self.lease is not None:
            self.lease.close()
            self.lease = None


def run_first_launch(settings: Settings, *, session: FirstLaunchSession) -> Any:
    """Use the caller-owned session; never transfer a live lease in its result."""
    if session.settings is not settings:
        raise ValueError("The first-launch settings changed")
    return session.run()
