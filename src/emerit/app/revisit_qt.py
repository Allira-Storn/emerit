# SPDX-License-Identifier: GPL-3.0-or-later
"""Review existing profile choices without restarting the engine or startup flow."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from emerit import profile
from emerit.app import first_launch, present, revisit_choices, theme, welcome_qt
from emerit.app.settings_qt import ConfigValue
from emerit.i18n import N_, tr
from emerit.storage import repo

READING = N_("Lecture des choix enregistrés…")
READ_UNKNOWN = N_(
    "Impossible de lire les choix enregistrés. Ta saisie est conservée."
    " Pour réessayer la lecture, clique sur « Relire les choix enregistrés »."
)
CHANGED = N_(
    "Les choix enregistrés ont changé. Ta saisie est conservée."
    " Vérifie les valeurs actuelles avant de confirmer de nouveau."
)
SAVE_UNKNOWN = N_(
    "Emerit ne peut pas confirmer l'enregistrement de tes choix."
    " Redémarre Emerit et vérifie tes choix avant de les modifier de nouveau."
)
PROJECTION_UNKNOWN = N_(
    "Tes choix sont enregistrés, mais Emerit ne peut pas confirmer que tous les changements ont pris effet."
    " Redémarre Emerit."
)


class RevisitDialog(QDialog):
    """Own one draft, its bounded observations and one submitted write at a time."""

    GAME, CHOICES, ACTIVITIES = range(3)

    def __init__(
        self, engine: Any, *, journal_choice_allowed: bool | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.settings = engine.settings
        self._rules = engine.rules
        self.journal_choice_allowed = journal_choice_allowed if type(journal_choice_allowed) is bool else None
        self._request = 0
        self._current: revisit_choices.RevisitFacts | None = None
        self._baseline: tuple[first_launch.MetaField, ...] = ()
        self._journal_choice: str | None = None
        self._journal_refusal = ""
        self._built = False
        self._readable = False
        self._terminal = False
        self._closing = False
        self._picker_active = False
        self._picker: QFileDialog | None = None
        self._submitting = False
        self._handle: Any = None
        self._attempt: revisit_choices.RevisitAttempt | None = None
        self._worker: threading.Thread | None = None
        self._read_done: threading.Event | None = None
        self._read_result: Any = None
        self._received: Callable[[Any], None] | None = None
        self._stopped = threading.Event()
        self._reread_available = False
        self._quit_requested = False
        self._quit_finished = False
        self._quit_callback: Callable[[], None] | None = None
        self.setWindowTitle(tr("Revoir tes choix"))
        self.setMinimumSize(640, 420)
        self.resize(760, 640)
        layout = QVBoxLayout(self)
        self.intro = QLabel(tr("Vérifie tes choix dans les trois étapes, puis clique sur Enregistrer."))
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.status = QLabel(tr(READING))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.cancel_help = QLabel(tr("Annuler ferme cette fenêtre sans enregistrer les modifications saisies ici."))
        self.cancel_help.setWordWrap(True)
        self.cancel_help.setStyleSheet(theme.muted_style())
        layout.addWidget(self.cancel_help)
        self.read_button = QPushButton(tr("Relire les choix enregistrés"))
        self.read_button.setAutoDefault(False)
        self.read_button.clicked.connect(self._load)
        self.read_button.hide()
        layout.addWidget(self.read_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.read_help = QLabel(tr("Ta saisie est conservée. Cette action n'enregistre aucune modification."))
        self.read_help.setWordWrap(True)
        self.read_help.hide()
        layout.addWidget(self.read_help)
        buttons = QDialogButtonBox()
        self.back_button = buttons.addButton(tr("Retour"), QDialogButtonBox.ButtonRole.ActionRole)
        self.next_button = buttons.addButton(tr("Suivant"), QDialogButtonBox.ButtonRole.ActionRole)
        self.save_button = buttons.addButton(tr("Enregistrer"), QDialogButtonBox.ButtonRole.ActionRole)
        self.cancel_button = buttons.addButton(tr("Annuler"), QDialogButtonBox.ButtonRole.RejectRole)
        for button in (self.back_button, self.next_button, self.save_button, self.cancel_button):
            button.setAutoDefault(False)
        self.back_button.clicked.connect(self._back)
        self.next_button.clicked.connect(self._next)
        self.save_button.clicked.connect(self._save)
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(buttons)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(40)
        self.poll_timer.timeout.connect(self._poll)
        self._refresh()
        QTimer.singleShot(0, self._load)

    def _busy(self) -> bool:
        return (
            self._read_done is not None
            or self._picker_active
            or self._submitting
            or (self._handle is not None and not self._terminal)
        )

    def _valid_read(self, value: Any, request: int) -> bool:
        if type(value) is not revisit_choices.RevisitFacts:
            return False
        context, facts = value.context, value.facts
        valid = (
            type(context) is revisit_choices.RevisitContext
            and type(context.engine_id) is int
            and context.engine_id == id(self.engine)
            and type(context.owner) is int
            and context.owner == id(self)
            and type(context.request) is int
            and context.request == request == self._request
            and context.journal_choice_allowed is self.journal_choice_allowed
            and type(facts) is first_launch.StartupFacts
            and type(facts.snapshot) is first_launch.StartupSnapshot
            and facts.snapshot.context == facts.context
            and facts.snapshot.state == "received"
            and type(facts.snapshot.fields) is tuple
            and all(
                type(field) is first_launch.MetaField
                and type(field.present) is bool
                and (
                    (field.present and field.sql_type == "text" and type(field.raw) is str)
                    or (not field.present and field.sql_type is None and field.raw is None)
                )
                for field in facts.snapshot.fields
            )
            and tuple(field.key for field in facts.snapshot.fields) == first_launch.CHOICE_KEYS
        )
        if not valid:
            return False
        try:
            return self.engine.admit_revisit_read(value) is True
        except Exception:  # noqa: BLE001 - a failed admission never becomes a positive read
            return False

    def _run_read(self, work: Callable[[], Any], received: Callable[[Any], None]) -> None:
        if self._busy() or self._terminal or self._closing or self._stopped.is_set():
            return
        self._read_done = threading.Event()
        self._read_result = None
        self._received = received
        done = self._read_done

        def run() -> None:
            try:
                self._read_result = work()
            except Exception:  # noqa: BLE001 - private paths and exceptions never become interface text
                self._read_result = None
            finally:
                done.set()

        self._worker = threading.Thread(target=run, name="emerit-revisit-observation", daemon=True)
        try:
            self._worker.start()
        except (OSError, RuntimeError):
            self._worker = self._read_done = self._received = None
            self._readable = False
            self._reread_available = True
            self.status.setText(tr(READ_UNKNOWN))
            self._refresh()
            return
        self.poll_timer.start()
        self._refresh()

    def _load(self) -> None:
        if self._busy() or self._terminal or self._closing or self._stopped.is_set():
            return
        self._request += 1
        request = self._request
        self.settings = self.engine.settings
        self.status.setText(tr(READING))
        self._run_read(
            lambda: self.engine.read_revisit_choices(
                owner=id(self),
                request=request,
                journal_choice_allowed=self.journal_choice_allowed,
                stopped=self._stopped.is_set,
            ),
            lambda result: self._receive_initial(result, request),
        )

    def _receive_initial(self, result: Any, request: int) -> None:
        if not self._valid_read(result, request):
            self._readable = False
            self._reread_available = True
            self.status.setText(tr(READ_UNKNOWN))
            return
        self._current = result
        self._baseline = result.facts.snapshot.fields
        self._readable = True
        self._reread_available = False
        if not self._built:
            self.facts = result.facts
            welcome_qt._build_choice_pages(self, self.facts, self._rules, context="revisit")
            self._built = True
            self.current_box = QWidget()
            current_layout = QVBoxLayout(self.current_box)
            current_layout.setContentsMargins(0, 0, 0, 8)
            self.current_title = QLabel(tr("Valeurs actuellement enregistrées"))
            theme.set_font(self.current_title, "body", bold=True)
            self.current_values = ConfigValue("")
            self.current_values.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            current_layout.addWidget(self.current_title)
            current_layout.addWidget(self.current_values)
            self.current_box.hide()
            self.power_box.currentIndexChanged.connect(self._refresh)
            self.activity_choices.changed.connect(self._activity_changed)
            self.stack.currentChanged.connect(self._move_current_values)
            self._label_pages()
            self.status.setText("")
        else:
            self._show_current(self._baseline)
            self.status.setText(tr(CHANGED))
        self._render_journal_choice()

    def _label_pages(self) -> None:
        self.game_title.setText(tr("Ton jeu"))
        self.game_intro.setText(tr("Vérifie les observations ci-dessous, puis confirme ta puissance."))
        self.game_scope.setText(
            tr(
                "Un dossier trouvé ne signifie pas que la collecte des journaux est active."
                " Un nom reconnu ne confirme pas que ce commandant est en jeu."
            )
        )
        self.choice_title.setText(tr("Ton escadron"))
        self.choice_intro.setText(tr("Si tu le souhaites, renseigne la faction de ton escadron."))
        self.squadron_scope.setText(
            tr(
                "Ce relevé peut être ancien. Il ne confirme pas ton appartenance actuelle à un escadron"
                " et n'indique pas ses avantages."
            )
        )
        self.faction_note.setText(
            tr("Tu peux saisir le nom exact de la faction de ton escadron. Ce relevé ne la détermine pas.")
        )
        self.activities_title.setText(tr("Tes activités"))
        self.activities_intro.setText(
            tr(
                "Choisis les activités à mérites que tu souhaites pratiquer."
                " Emerit s'en servira pour comparer les destinations."
            )
        )
        self.activities_commitment.setText(tr("Vérifie tes choix dans les trois étapes, puis clique sur Enregistrer."))
        self.activities_help.setText(tr("Tu pourras modifier ces choix avec « Modifier » dans l'écran Destinations."))
        welcome_qt._render_choice_game_facts(self)
        welcome_qt._render_choice_squadron_facts(self)
        self._activity_changed()

    def _activity_changed(self) -> None:
        if not self._built:
            return
        values = self.activity_choices.values()
        self.activities_unknown.setText(tr("Les activités ne sont pas reconnues. Choisis au moins une activité."))
        self.activities_unknown.setVisible(self._activity_unknown[0] and not values["activities"])
        self.methods_unknown.setText(
            tr(
                "Les méthodes de minage ne sont pas reconnues. Choisis une méthode si tu pratiques le minage ;"
                " sinon leur préférence restera inchangée."
            )
        )
        self.methods_unknown.setVisible(self._activity_unknown[1] and not values["methods"])
        problem = self.activity_choices.problem()
        self.activities_problem.setText(problem)
        self.activities_problem.setVisible(bool(problem))
        self._refresh()

    def _pick_directory(self, start: str) -> str:
        picker = QFileDialog(self, tr("Dossier des journaux d'Elite Dangerous"), start)
        picker.setFileMode(QFileDialog.FileMode.Directory)
        picker.setOption(QFileDialog.Option.ShowDirsOnly, True)
        self._picker = picker
        try:
            if picker.exec() == QDialog.DialogCode.Accepted:
                selected = picker.selectedFiles()
                return selected[0] if selected else ""
            return ""
        finally:
            self._picker = None
            picker.deleteLater()

    def _choose_journal_dir(self) -> None:
        if (
            self._busy()
            or self._closing
            or self._stopped.is_set()
            or self._terminal
            or not self._readable
            or self._current is None
            or self.journal_choice_allowed is not True
            or self.stack.currentIndex() != self.GAME
        ):
            return
        self._picker_active = True
        self._refresh()
        try:
            folder = self._pick_directory(self._journal_choice or str(self.settings.journal_dir))
        except Exception:  # noqa: BLE001 - no picker error or private path is exposed
            folder = None
        finally:
            self._picker_active = False
        if self._closing:
            self.reject()
            return
        if not folder:
            if folder is None:
                self._journal_refusal = "unknown"
                self._render_journal_choice()
            self._refresh()
            return
        self._request += 1
        request, current = self._request, self._current
        self.status.setText(tr("Vérification du dossier de journaux…"))
        self._run_read(
            lambda: self.engine.read_revisit_journal_choice(
                current, folder, request=request, stopped=self._stopped.is_set
            ),
            lambda result: self._receive_folder(result, request),
        )

    def _receive_folder(self, result: Any, request: int) -> None:
        if not self._valid_read(result, request):
            self._readable = False
            self._reread_available = True
            self._journal_refusal = "unknown"
            self.status.setText(tr(READ_UNKNOWN))
            self._render_journal_choice()
            return
        # A refused proposal still delivers a new active-A ticket. Keep its
        # identity while retaining the previously admitted facts and draft.
        self._current = revisit_choices.RevisitFacts(result.context, self.facts, self._journal_choice)
        self._readable = True
        game = result.facts.game
        state = game.directory_state if type(game) is first_launch.StartupGameFacts else "unknown"
        if state == "accepted" and type(result.journal_choice) is str and result.journal_choice:
            self._journal_choice = result.journal_choice
            self.facts = result.facts
            self._current = result
            self._journal_refusal = ""
            welcome_qt._render_choice_game_facts(self)
            welcome_qt._render_choice_squadron_facts(self)
        else:
            self._journal_refusal = state if state in {"missing", "data"} else "unknown"
        self.status.setText("")
        self._render_journal_choice()

    def _render_journal_choice(self) -> None:
        if not self._built:
            return
        self.journal_value.setPlainText(self._journal_choice or str(self.settings.journal_dir))
        self.journal_label.setText(tr("Dossier de journaux"))
        self.journal_value.setAccessibleName(tr("Dossier de journaux"))
        self.journal_button.setText(tr("Choisir le dossier…"))
        if self.journal_choice_allowed is False:
            text = tr("Le dossier de journaux a été fixé en ligne de commande. Il est conservé pour ce lancement.")
        elif self.journal_choice_allowed is None:
            text = tr(
                "Le choix du dossier est indisponible : Emerit ne peut pas vérifier"
                " s'il est autorisé pour cette session."
            )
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
        elif self._journal_choice is not None:
            text = tr(
                "Après l'enregistrement de tes choix, le dossier choisi sera utilisé au prochain lancement."
                " Cette session conserve son dossier actuel."
            )
        else:
            text = ""
        self.journal_note.setText(text)
        self.journal_note.setVisible(bool(text))

    def _show_current(self, fields: tuple[first_launch.MetaField, ...]) -> None:
        if not self._built:
            return
        by_key = {field.key: field for field in fields}
        welcome_qt._receive_squadron_choices(self, fields)

        def text(key: str) -> str:
            field = by_key.get(key)
            if field is None or (field.present and (field.sql_type != "text" or type(field.raw) is not str)):
                return tr("Non reconnu")
            if not field.present:
                return tr("Aucune préférence enregistrée")
            return field.raw or tr("Vide")

        observed = first_launch.activity_facts(self.settings, fields)
        activities = (
            ", ".join(
                present.activity_box_label(key)
                for key in self.activity_choices.activity_boxes
                if key in observed.activities
            )
            if observed.activities is not None
            else tr("Non reconnu")
        )
        methods = (
            ", ".join(present.method_name(key) for key in self.activity_choices.method_boxes if key in observed.methods)
            if observed.methods is not None
            else tr("Non reconnu")
        )
        shown = [
            (tr("Puissance"), text("ui:power")),
            (tr("Faction d'escadron"), text("squadron:faction")),
            (tr("Absence d'escadron déclarée"), text(repo.SQUADRON_ABSENT_META_KEY)),
            (tr("Dossier de journaux"), text(profile.JOURNAL_DIR_META_KEY)),
            (tr("Langue de l'interface"), text(first_launch.LANGUAGE_META_KEY)),
            (tr("Activités pratiquées"), activities),
            (tr("Méthodes de minage"), methods),
            (tr("Accueil"), text("ui:welcomed")),
        ]
        self.current_values.setPlainText("\n".join(tr("{0} : {1}").format(label, value) for label, value in shown))
        self.current_box.show()
        self._move_current_values()
        self.stack.currentWidget().verticalScrollBar().setValue(0)

    def _move_current_values(self, *_args: Any) -> None:
        if self._built:
            self.stack.currentWidget().widget().layout().insertWidget(0, self.current_box)

    def _back(self) -> None:
        if self._built and not self._busy() and not self._terminal and not self._closing and not self._stopped.is_set():
            self.stack.setCurrentIndex(max(self.GAME, self.stack.currentIndex() - 1))
            self._refresh()

    def _next(self) -> None:
        if (
            self._built
            and not self._busy()
            and not self._terminal
            and not self._closing
            and not self._stopped.is_set()
            and self._readable
        ):
            if self.stack.currentIndex() == self.GAME and not self.power_box.currentData():
                return
            self.stack.setCurrentIndex(min(self.ACTIVITIES, self.stack.currentIndex() + 1))
            self._refresh()

    def _save(self) -> None:
        if (
            not self._built
            or self._busy()
            or self._closing
            or self._stopped.is_set()
            or self._terminal
            or not self._readable
            or self._current is None
            or self.stack.currentIndex() != self.ACTIVITIES
            or self.activity_choices.problem()
        ):
            return
        values = self.activity_choices.values()
        try:
            choices = revisit_choices.normalize_choices(
                first_launch.InitialChoices(
                    self.power_box.currentData(),
                    self.faction_edit.text(),
                    None,
                    self._journal_choice,
                    values["activities"],
                    values["methods"] if "sell_mined_resources" in values["activities"] else None,
                    self.no_squadron.intent,
                ),
                rules=self._rules,
            )
            attempt = revisit_choices.RevisitAttempt(
                self._current.context, self._baseline, choices, self.engine.clock()
            )
        except (TypeError, ValueError):
            self.status.setText(tr("Impossible d'enregistrer ces choix. Ta saisie est conservée."))
            return
        self._attempt = attempt
        self._submitting = True
        self.status.setText(tr("Enregistrement en cours…"))
        self._refresh()
        try:
            self._handle = self.engine.save_revisited_choices(attempt, stopped=self._stopped.is_set)
        except Exception:  # noqa: BLE001 - an unexpected submission outcome never authorizes another save
            self._terminal = True
            self.status.setText(tr(SAVE_UNKNOWN))
        finally:
            self._submitting = False
        if self._handle is not None:
            self.poll_timer.start()
        self._refresh()

    def _receive_save(self, result: Any) -> None:
        if type(result) is not revisit_choices.RevisitResult or result.state == "unknown_non_retryable":
            self._terminal = True
            self.status.setText(tr(SAVE_UNKNOWN))
            return
        if result.state == "pending":
            return
        if result.state in {"saved", "saved_projection_failed"}:
            self._terminal = True
            text = tr("Tes choix sont enregistrés.") if result.state == "saved" else tr(PROJECTION_UNKNOWN)
            if self._attempt is not None and self._attempt.choices.journal_dir is not None:
                text += "\n\n" + tr(
                    "Le choix du dossier est enregistré pour le prochain lancement."
                    " Cette session conserve son dossier actuel."
                )
            receipt = result.receipt
            if receipt is not None and receipt.warning_facts is not None:
                text += "\n\n" + present.squadron_sale_warning(receipt.warning_facts)
            self.status.setText(text)
            return
        if result.state == "admission_refused" and result.receipt is not None:
            self._handle = self._attempt = None
            receipt = result.receipt
            self._reread_available = True
            if (
                receipt.reason == "changed"
                and tuple(field.key for field in receipt.current_fields) == first_launch.CHOICE_KEYS
            ):
                self._baseline = receipt.current_fields
                self._show_current(receipt.current_fields)
                self.status.setText(tr(CHANGED))
            else:
                self._readable = False
                self.status.setText(tr("Impossible d'enregistrer ces choix. Ta saisie est conservée."))
            return
        self._terminal = True
        self.status.setText(tr(SAVE_UNKNOWN))

    def _poll(self) -> None:
        if self._read_done is not None and self._read_done.is_set():
            if self._worker is not None and self._worker.is_alive():
                return
            callback, value = self._received, self._read_result
            self._worker = self._read_done = self._received = None
            self._read_result = None
            if self._closing:
                self.poll_timer.stop()
                if self._quit_requested:
                    self._finish_app_quit()
                else:
                    QDialog.reject(self)
                return
            if callback is not None:
                callback(value)
        if self._handle is not None and not self._terminal:
            if self._handle.done.is_set():
                try:
                    result = self.engine.revisit_result(self._handle, self._attempt)
                except Exception:  # noqa: BLE001 - receipt failures never prove save or rollback
                    result = None
                self._receive_save(result)
        if self._read_done is None and (self._handle is None or self._terminal):
            self.poll_timer.stop()
        if self._quit_requested and not self._busy():
            self._finish_app_quit()
        self._refresh()

    def request_app_quit(self, callback: Callable[[], None] | None = None) -> None:
        """Defer normal application quit until this owner's actual terminal."""
        self._quit_requested = True
        if callback is not None and self._quit_callback is None:
            self._quit_callback = callback
        if self._read_done is not None or self._picker_active:
            self.reject()
            if self._picker is not None:
                self._picker.reject()
        elif self._handle is None or self._terminal:
            self._finish_app_quit()

    def _finish_app_quit(self) -> None:
        if not self._quit_requested or self._quit_finished or self._busy():
            return
        self._quit_finished = True
        self._closing = True
        self._stopped.set()
        self.poll_timer.stop()
        QDialog.reject(self)
        callback, self._quit_callback = self._quit_callback, None
        if callback is not None:
            QTimer.singleShot(0, callback)

    def finish_owned_work(self, timeout: float | None = None) -> bool:
        """Settle owned work when the outer application loop is already leaving."""
        if self._closing and not self._busy():
            return True
        self._quit_callback = None
        self.request_app_quit()
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while self._busy():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            if self._worker is not None:
                self._worker.join(0.01)
            elif self._handle is not None and not self._terminal:
                self._handle.done.wait(0.01)
            else:
                return False  # A synchronous picker still owes its actual return.
            self._poll()
        self._finish_app_quit()
        return True

    def _refresh(self, *_args: Any) -> None:
        busy = self._busy()
        editable = self._built and not busy and not self._terminal and not self._closing
        page = self.stack.currentIndex()
        self.back_button.setVisible(self._built and not self._terminal and page != self.GAME)
        self.next_button.setVisible(self._built and not self._terminal and page != self.ACTIVITIES)
        self.save_button.setVisible(self._built and not self._terminal and page == self.ACTIVITIES)
        self.back_button.setEnabled(editable)
        self.next_button.setEnabled(
            editable and self._readable and (page != self.GAME or bool(self.power_box.currentData()))
        )
        self.save_button.setEnabled(
            editable and self._readable and bool(self.power_box.currentData()) and not self.activity_choices.problem()
        )
        self.cancel_button.setText(tr("Fermer") if self._terminal else tr("Annuler"))
        self.cancel_button.setEnabled(not self._submitting and not (self._handle is not None and not self._terminal))
        self.cancel_help.setVisible(not busy and not self._terminal and not self._closing)
        show_read = self._reread_available and not self._terminal
        self.read_button.setVisible(show_read)
        self.read_help.setVisible(show_read)
        self.read_button.setEnabled(not busy and not self._closing)
        if self._built:
            if self._terminal or busy or not self._readable:
                self.current_box.hide()
            self.power_box.setEnabled(editable)
            self.no_squadron.setEnabled(editable)
            self.faction_edit.setEnabled(editable and not self.no_squadron.isChecked())
            self.activity_choices.setEnabled(editable)
            self.journal_button.setEnabled(editable and self._readable and self.journal_choice_allowed is True)

    def accept(self) -> None:
        if self._closing or self._stopped.is_set():
            return
        if self._terminal:
            QDialog.accept(self)
        elif self._built and self.stack.currentIndex() == self.ACTIVITIES:
            self._save()
        else:
            self._next()

    def reject(self) -> None:
        if self._submitting or (self._handle is not None and not self._terminal):
            return
        if self._read_done is not None or self._picker_active:
            self._closing = True
            self._stopped.set()
            self.status.setText(tr("Annulation en cours…"))
            self._refresh()
            return
        self._stopped.set()
        self._closing = True
        self.poll_timer.stop()
        if self._quit_requested:
            self._finish_app_quit()
        else:
            QDialog.reject(self)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if self._busy():
            self.reject()
            event.ignore()
        else:
            self._stopped.set()
            self._closing = True
            self.poll_timer.stop()
            event.accept()
