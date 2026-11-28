# SPDX-License-Identifier: GPL-3.0-or-later
"""Confirm one explicit language choice without blocking or rereading preferences."""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QVBoxLayout, QWidget

from emerit import i18n
from emerit.app import interface_language, settings_view
from emerit.app.engine import WINDOW_WRITE_TIMEOUT
from emerit.app.fit import WrapLabel, WrappingWidget


class InterfaceLanguageMixin:
    """Keep the existing combo and the result of its single admitted write."""

    def _build_language_confirmation(self) -> QWidget:
        self._stop_language_confirmation()
        self._language_generation = getattr(self, "_language_generation", 0) + 1
        self._language_token = 0
        self._language_pending = None
        self._language_status = "initial"
        self._language_requested = str(self.language_box.currentData() or i18n.current())
        self._language_stopped = False
        self._language_settings = getattr(self.engine, "settings", None)
        self._language_context = self._language_context_key(settings=self._language_settings)
        holder = WrappingWidget()
        self._language_owner = (id(holder), id(self.language_box), self._language_generation)
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        for name in ("language_current_label", "language_confirmation_label"):
            label = WrapLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
            label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            setattr(self, name, label)
            layout.addWidget(label)
        self._language_timer = QTimer(self)
        self._language_timer.setInterval(100)
        owner = self._language_owner
        self._language_timer.timeout.connect(lambda: self._poll_language_confirmation(owner=owner))
        self._render_language_confirmation()
        return holder

    def _language_context_key(self, *, settings: Any = None) -> tuple[Any, ...] | None:
        engine = getattr(self, "engine", None)
        current_settings = getattr(engine, "settings", None)
        if settings is None:
            settings = current_settings
        if (
            engine is None
            or settings is None
            or current_settings is not settings
            or getattr(self, "quitting", False)
            or getattr(self, "_language_stopped", False)
        ):
            return None
        stop = getattr(engine, "stop_event", None)
        if stop is not None and stop.is_set():
            return None
        return (id(engine), id(settings), str(settings.db_path), id(getattr(engine, "_writes", None)))

    def _admit_idle_language_context(self) -> None:
        """Admit only new profile Settings in the same idle session, without writing."""
        if (
            self._language_stopped
            or self._language_pending is not None
            or self._language_status not in {"initial", "saved", "refused"}
            or self._language_owner[1] != id(self.language_box)
            or self._language_owner[2] != self._language_generation
        ):
            return
        settings = getattr(self.engine, "settings", None)
        current = self._language_context_key(settings=settings)
        old = self._language_context
        if (
            current is not None
            and old is not None
            and current != old
            and current[0] == old[0]
            and current[2:] == old[2:]
        ):
            self._language_settings = settings
            self._language_context = current
            self._language_status = "initial"

    def _render_language_confirmation(self) -> None:
        values = settings_view.interface_language_view(
            i18n.current(), self._language_status, self._language_requested, i18n.interface()
        )
        self.language_current_label.setText(values["current"])
        self.language_confirmation_label.setText(values["result"])
        self.language_confirmation_label.setVisible(bool(values["result"]))
        self.language_box.setEnabled(
            self._language_current() and self._language_status in {"initial", "saved", "refused"}
        )

    def _language_current(self) -> bool:
        return (
            self._language_owner[1] == id(self.language_box)
            and self._language_owner[2] == self._language_generation
            and self._language_context is not None
            and self._language_context == self._language_context_key()
        )

    def _restore_language_selection(self) -> None:
        blocked = self.language_box.blockSignals(True)
        try:
            self.language_box.setCurrentIndex(self.language_box.findData(self._language_requested))
        finally:
            self.language_box.blockSignals(blocked)

    def on_language_changed(self) -> None:
        """Receive an activated option; index changes alone never submit a write."""
        if self._language_pending is not None or self._language_status == "unconfirmed":
            self._restore_language_selection()
            return
        self._admit_idle_language_context()
        if not self._language_current():
            self._language_status = "refused"
            self._render_language_confirmation()
            return
        code = self.language_box.currentData()
        self._language_requested = code if type(code) is str else ""
        self._language_token += 1
        self._language_status = "saving"
        self._render_language_confirmation()
        try:
            handle = self.engine.save_interface_language(
                code, expected_settings=self._language_settings, token=self._language_token
            )
        except interface_language.Refused:
            self._language_status = "refused"
        except Exception:  # noqa: BLE001 - a submit may have admitted work before raising
            self._language_status = "unconfirmed"
        else:
            if handle is None:
                self._language_status = "unconfirmed"
            else:
                self._language_pending = handle
                self._language_started = time.monotonic()
                self._language_timer.start()
        self._render_language_confirmation()

    def _poll_language_confirmation(self, *, owner: tuple[int, ...] | None = None) -> None:
        if owner is not None and owner != self._language_owner:
            return
        handle = self._language_pending
        if handle is None:
            return
        if not self._language_current():
            self._stop_language_confirmation()
            self._language_status = "unconfirmed"
            self._render_language_confirmation()
            return
        try:
            done = handle.done.is_set() is True
        except (AttributeError, TypeError):
            done = True
        if done:
            self._language_status = (
                "saved"
                if interface_language.confirmed(handle, token=self._language_token, code=self._language_requested)
                else "unconfirmed"
            )
            self._language_pending = None
            self._language_timer.stop()
        elif time.monotonic() - self._language_started >= WINDOW_WRITE_TIMEOUT:
            # Keep observing this same handle: elapsed time never cancels or retries its write.
            self._language_status = "unconfirmed"
        self._render_language_confirmation()

    def _sync_language_confirmation(self) -> None:
        if not hasattr(self, "language_confirmation_label"):
            return
        self._admit_idle_language_context()
        if not self._language_current():
            self._stop_language_confirmation()
            self._language_status = "unconfirmed"
        self._render_language_confirmation()

    def _stop_language_confirmation(self) -> None:
        self._language_stopped = True
        timer = getattr(self, "_language_timer", None)
        if timer is not None:
            timer.stop()
        self._language_pending = None
