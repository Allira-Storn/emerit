# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Check previews and delivery of the personal report."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from emerit import contribution, net, share
from emerit.config import Settings
from tests.test_contribution import CIBLE, NOW, VALE, _prepare
from tests.test_share import HOOK, Capture

pytest.importorskip("PySide6")


@contextmanager
def _window(settings: Settings, monkeypatch: pytest.MonkeyPatch, *, language: str = "fr") -> Iterator[Any]:
    """La fenêtre sur les journaux synthétiques de `test_contribution`, vues calculées tout de suite (sans fil)."""
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    i18n.install(language)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(VALE)
    engine.target_system("Cible LYR", "squad", CIBLE)
    window = MainWindow(engine, engine.settings)
    try:
        yield window
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()
        i18n.install("fr")


class Deferred:
    """Retient les vues nommées au lieu de les calculer : `run(i)` calcule et livre la i-ième, comme le fil des vues
    le ferait plus tard (le calcul se fait à la livraison : celui qui part en retard livre quand même). Un nom retient
    aussi ses vues à usage unique (« share_send:7 » pour « share_send »)."""

    def __init__(self, window: Any, names: tuple[str, ...]) -> None:
        self.real = window._request_view
        self.names = names
        self.waiting: list[tuple[str, Callable[[], Any], Callable[[Any], None]]] = []

    def __call__(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        if name in self.names or name.split(":")[0] in self.names:
            self.waiting.append((name, compute, apply))
        else:
            self.real(name, compute, apply)

    def run(self, index: int) -> None:
        _name, compute, apply = self.waiting[index]
        try:
            result: Any = compute()
        except Exception as exc:  # noqa: BLE001 - comme le fil des vues : l'erreur est livrée
            result = exc
        apply(result)


def _title(dialog: Any) -> str:
    assert dialog.payload is not None
    return str(dialog.payload["embeds"][0]["title"])


def _span(text: str) -> str:
    """« Du 24/09 00:00 au 25/09 00:00 » : la ligne de la période dans l'aperçu (heure locale)."""
    found = re.search(r"Du \d\d/\d\d \d\d:\d\d au \d\d/\d\d \d\d:\d\d", text)
    assert found, text
    return found.group(0)


def _expected_span(period: str) -> str:
    start, end = contribution.period_bounds(period, NOW)
    return f"Du {start.astimezone():%d/%m %H:%M} au {end.astimezone():%d/%m %H:%M}"


def test_every_entry_opens_the_same_preview_on_the_recap_period(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app.strategy_qt import ReportPreview

    with _window(settings, monkeypatch) as window:
        squad, strategy = window.squad_page, window.strategy_page
        squad.set_period("previous")
        # (a) le menu « Partager » du tableau de bord de Stratégie : le rapport complet
        strategy.report_action.trigger()
        dialog = strategy.share_dialog
        assert isinstance(dialog, ReportPreview) and dialog.kind == "activity_powerplay"
        assert (
            dialog.choice() == ("previous", "all", "powerplay") and dialog.period_box.currentText() == "cycle précédent"
        )
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · cycle précédent"
        assert not dialog.send_button.isEnabled() and dialog.copy_button.isEnabled() and dialog.link_button.isVisible()
        dialog.reject()
        # (b) « Partager mon rapport ▾ » de l'écran Bilan (la page « Ton bilan » de Stratégie n'existe plus, lot B,
        # tranche 2) : son menu fixe le contenu de départ, du même code
        labels = [action.text() for action in squad.share_button.menu().actions()]
        assert labels == [
            "Aperçu des rapports personnels…",
            "Aperçu : cibles de l'escadron seulement…",
            "Aperçu du rapport personnel BGS…",
            "Aperçu du rapport personnel Powerplay…",
        ]
        assert squad.share_button.text() == "Partager mon rapport"
        squad.share_button.menu().actions()[1].trigger()
        dialog = squad.share_dialog
        assert isinstance(dialog, ReportPreview) and dialog.choice() == ("previous", "targets", "powerplay")
        assert dialog.scope_box.currentText() == "cibles de l'escadron seulement"
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · cycle précédent · cibles de l'escadron"
        dialog.reject()
        squad.share_button.menu().actions()[0].trigger()
        dialog = squad.share_dialog
        assert type(dialog) is ReportPreview and dialog.choice() == ("previous", "all", "powerplay")
        assert [dialog.period_box.itemData(i) for i in range(dialog.period_box.count())] == list(contribution.PERIODS)
        assert [dialog.scope_box.itemData(i) for i in range(dialog.scope_box.count())] == ["all", "targets"]
        dialog.reject()
        # (d) « Aperçu… » des Réglages, section du webhook Bilan : le même aperçu, rapport complet
        window.report_preview_button.click()
        dialog = squad.share_dialog
        assert type(dialog) is ReportPreview and dialog.choice() == ("previous", "all", "powerplay")
        assert "Seule la partie affichée" in window.report_preview_button.toolTip()
        dialog.reject()
        # l'action du tableau de bord dit où se choisit la période, et son menu montre les infobulles
        assert "pour ce message seulement" in strategy.report_action.toolTip()
        assert strategy.report_action.parent().toolTipsVisible()


def test_the_menus_and_the_choices_speak_english(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    with _window(settings, monkeypatch, language="en") as window:
        squad = window.squad_page
        labels = [action.text() for action in squad.share_button.menu().actions()]
        assert labels == [
            "Preview personal reports…",
            "Preview: squadron targets only…",
            "Preview the personal BGS report…",
            "Preview the personal Powerplay report…",
        ]
        assert squad.share_button.text() == "Share my report"
        assert [squad.subtabs.tabText(i) for i in range(2)] == ["Merits and factions", "Mining sessions"]
        squad.share("targets")
        dialog = squad.share_dialog
        periods = [dialog.period_box.itemText(i) for i in range(dialog.period_box.count())]
        assert periods == [
            "today",
            "yesterday",
            "last 24 h",
            "since the tick",
            "previous cycle",
            "last 7 days",
            "last 30 days",
        ]
        assert [dialog.scope_box.itemText(i) for i in range(2)] == [
            "All data",
            "squadron targets only",
        ]
        assert dialog.scope_box.currentText() == "squadron targets only"
        assert (
            dialog.period_box.toolTip() == "The period of this message only: the Recap screen's period does not change"
        )
        assert dialog.choice_hint.text() == "for this message only"
        # le titre du message parle la langue du salon Bilan : sans choix, celle du client de jeu des journaux d'essai,
        # le français (D226), même dans une interface anglaise ; ses boutons parlent celle de l'interface
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · depuis le tick · cibles de l'escadron"
        assert dialog.send_button.text() == "Send to Powerplay recap"
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("yesterday"))
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · hier · cibles de l'escadron"
        dialog.reject()
        assert "Only the part shown" in window.report_preview_button.toolTip()
        # la tuile et l'écran Bilan disent leur période et leurs lignes en anglais
        strategy = window.strategy_page
        strategy.refresh_activity()
        squad.refresh(force=True)
        assert strategy.summary_activity.title.text() == "Recap · since the tick"
        assert squad.info.text().startswith("from ") and 'signed "CMDR Secret"' in squad.info.text()
        assert "computed at " in squad.info.text()
        assert squad.card_merits.title.text() == "Merits" and squad.card_targets.title.text() == "★ Squadron targets"
        assert " of " in squad.card_targets.value.text()
        for card in (squad.card_merits, squad.card_faction):
            assert "période" not in card.toolTip() and "faction suivie" not in card.toolTip()


def test_a_choice_in_the_preview_recomputes_this_message_only(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _window(settings, monkeypatch) as window:
        squad, strategy = window.squad_page, window.strategy_page
        squad.set_period("7d")
        squad.set_period("tick")  # mémorisée
        assert window.engine.ui_state("squad_period") == "tick"
        window.tabs.setCurrentWidget(strategy)
        strategy.refresh(force=True)
        tile = strategy.summary_activity.title.text()
        squad.share("all")
        dialog = squad.share_dialog
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · depuis le tick"
        assert _span(dialog.preview.toPlainText()) == _expected_span("tick")
        # « hier » : la veille de minuit à minuit, à ton heure
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("yesterday"))
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · hier"
        assert _span(dialog.preview.toPlainText()) == _expected_span("yesterday")
        start, end = contribution.period_bounds("yesterday", NOW)
        assert (end - start).total_seconds() in (23 * 3600, 24 * 3600, 25 * 3600)
        assert start.astimezone().strftime("%H:%M") == end.astimezone().strftime("%H:%M") == "00:00"
        text = share.to_markdown(dialog.payload, lang=share.FRENCH)
        assert f"Du <t:{int(start.timestamp())}:f> au <t:{int(end.timestamp())}:f>" in text
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("24h"))
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · dernières 24 h"
        assert _span(dialog.preview.toPlainText()) == _expected_span("24h")
        dialog.scope_box.setCurrentIndex(dialog.scope_box.findData("targets"))
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · dernières 24 h · cibles de l'escadron"
        # rien d'autre ne bouge : ni l'écran Bilan, ni sa mémoire, ni la tuile de Stratégie
        assert squad.period() == "tick" and squad.period_box.currentData() == "tick"
        assert window.engine.ui_state("squad_period") == "tick"
        assert strategy.summary_activity.title.text() == tile == "Bilan · depuis le tick"
        dialog.reject()
        # rouvert, l'aperçu repart de la période de l'écran Bilan
        strategy.share_activity("all")
        assert strategy.share_dialog.choice() == ("tick", "all", "powerplay")
        strategy.share_dialog.reject()


def test_the_preview_waits_for_its_own_last_result(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from emerit.app import theme
    from emerit.app.strategy_qt import REPORT_VIEW

    with _window(settings, monkeypatch) as window:
        window.engine.set_webhook("activity_powerplay", HOOK)
        window.engine.flush_writes()
        deferred = Deferred(window, (REPORT_VIEW,))
        monkeypatch.setattr(window, "_request_view", deferred)
        squad = window.squad_page
        squad.set_period("tick")
        squad.share("all")
        dialog = squad.share_dialog
        size = dialog.size()
        # en calcul : rien à envoyer ni à copier, et l'aperçu le dit
        assert len(deferred.waiting) == 1 and dialog.payload is None
        assert not dialog.send_button.isEnabled() and not dialog.copy_button.isEnabled()
        assert dialog.preview.toPlainText().strip() == "Calcul du rapport : depuis le tick, Toutes les données…"
        # l'attente se voit : une barre qui tourne à côté des boutons, sans changer la hauteur de l'aperçu
        QApplication.processEvents()
        assert dialog.busy.isVisible() and dialog.busy.maximum() == 0
        assert dialog.busy.toolTip().startswith("Calcul du message en cours")
        height = dialog.preview.height()
        dialog.send()
        dialog.copy()
        assert dialog.status.text() == ""
        deferred.run(0)
        QApplication.processEvents()
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · depuis le tick"
        assert dialog.send_button.isEnabled() and dialog.copy_button.isEnabled()
        assert not dialog.busy.isVisible() and dialog.preview.height() == height
        # deux choix de suite : le premier résultat livré est périmé, il ne change rien
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("7d"))
        assert dialog.payload is None and not dialog.send_button.isEnabled() and not dialog.copy_button.isEnabled()
        assert dialog.preview.toPlainText().strip() == "Recalcul du rapport : 7 derniers jours, Toutes les données…"
        dialog.scope_box.setCurrentIndex(dialog.scope_box.findData("targets"))
        assert len(deferred.waiting) == 3
        deferred.run(1)
        assert dialog.payload is None and not dialog.send_button.isEnabled()
        assert (
            dialog.preview.toPlainText().strip()
            == "Recalcul du rapport : 7 derniers jours, cibles de l'escadron seulement…"
        )
        deferred.run(2)
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · 7 derniers jours · cibles de l'escadron"
        assert dialog.send_button.isEnabled() and dialog.copy_button.isEnabled()
        assert dialog.size() == size  # la boîte ne change pas de taille au recalcul
        # un calcul resté en route livre à l'aperçu ouvert ensuite : ignoré aussi
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("30d"))
        dialog.reject()
        squad.share("targets")
        again = squad.share_dialog
        assert again is not dialog and len(deferred.waiting) == 5
        # le fil des vues livre au dernier aperçu qui a demandé ce nom de vue (`MainWindow._appliers`)
        again.apply_report(deferred.waiting[3][1]())
        assert again.payload is None and again.preview.toPlainText().strip().startswith(
            "Calcul du rapport : depuis le tick"
        )
        deferred.run(4)
        assert _title(again) == "📋 Bilan de CMDR Secret · Bilan Powerplay · depuis le tick · cibles de l'escadron"
        # une erreur se dit dans la boîte, en couleur du danger, sans boîte modale
        modal: list[Any] = []
        for name in ("information", "warning", "critical", "question"):
            monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: modal.append(a)))

        def broken(period: str, part: str, scope: str = "all", *, expected_generation=None) -> dict[str, Any]:
            raise RuntimeError("base illisible")

        monkeypatch.setattr(window.engine, "recap_part_report", broken)
        again.period_box.setCurrentIndex(again.period_box.findData("today"))
        deferred.run(5)
        assert modal == [] and again.payload is None
        assert "rapport impossible : base illisible" in again.status.text()
        assert theme.color("danger") in again.status.text()
        assert not again.send_button.isEnabled() and not again.copy_button.isEnabled()
        assert again.preview.toPlainText().strip() == "Aucun message pour ce choix."
        assert again.size() == dialog.size() and not again.busy.isVisible()
        again.reject()


def test_send_publishes_the_message_shown(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from emerit.app.strategy_qt import REPORT_VIEW, SEND_VIEW

    with _window(settings, monkeypatch) as window:
        window.webhook_edits["activity_powerplay"].setText(HOOK)
        window.save_webhook("activity_powerplay")
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        deferred = Deferred(window, (REPORT_VIEW, SEND_VIEW))
        monkeypatch.setattr(window, "_request_view", deferred)
        squad = window.squad_page
        squad.share("all")
        dialog = squad.share_dialog
        assert not dialog.configured and dialog.payload is None
        assert "Bilan Powerplay" in dialog.note.text()
        assert dialog.choice_hint.text() == "pour ce message seulement"
        dialog.send()  # en calcul : rien ne part
        assert len(deferred.waiting) == 1
        deferred.run(0)
        dialog.period_box.setCurrentIndex(dialog.period_box.findData("yesterday"))
        deferred.run(1)
        shown = dialog.payload
        assert _title(dialog) == "📋 Bilan de CMDR Secret · Bilan Powerplay · hier"
        # Entrée dans une liste ne part pas sur « Envoyer » : la boîte n'a aucun bouton par défaut
        QTest.keyClick(dialog.period_box, Qt.Key.Key_Return)
        QTest.keyClick(dialog.scope_box, Qt.Key.Key_Enter)
        assert len(deferred.waiting) == 2 and dialog.isVisible() and capture.requests == []
        assert not any(
            button.isDefault() or button.autoDefault() for button in (dialog.send_button, dialog.copy_button)
        )
        dialog.send()
        # l'envoi en cours tient ses choix : le message affiché est celui qui part
        assert not dialog.send_button.isEnabled() and dialog.copy_button.isEnabled()
        assert not dialog.period_box.isEnabled() and not dialog.scope_box.isEnabled()
        assert [name.split(":")[0] for name, _c, _a in deferred.waiting] == [REPORT_VIEW, REPORT_VIEW, SEND_VIEW]
        assert dialog.busy.isVisible() and dialog.busy.toolTip() == "Envoi du message en cours"  # aussi à l'envoi
        deferred.run(2)
        assert len(capture.requests) == 1
        method, url, body = capture.requests[0]
        assert (method, url) == ("POST", HOOK + "?wait=true") and body == shown
        assert body["embeds"][0]["title"] == "📋 Bilan de CMDR Secret · Bilan Powerplay · hier"
        assert window.statusBar().currentMessage() == "Discord a confirmé l’envoi depuis l’aperçu « Bilan Powerplay »."
        assert window.squad_page.period() == "tick"


@pytest.mark.parametrize("outcome", ["superseded", "uncertain", "confirmed"])
@pytest.mark.parametrize("closed", [False, True])
def test_old_send_cannot_relabel_or_replace_a_new_report(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, outcome: str, closed: bool
) -> None:
    """A disabled selection can still change programmatically while the send is pending."""
    from emerit.app.engine import RecapSuperseded
    from emerit.app.strategy_qt import REPORT_VIEW, SEND_VIEW

    with _window(settings, monkeypatch) as window:
        for kind in ("activity_powerplay", "activity_bgs"):
            window.webhook_edits[kind].setText(HOOK)
            window.save_webhook(kind)
        deferred = Deferred(window, (REPORT_VIEW, SEND_VIEW))
        monkeypatch.setattr(window, "_request_view", deferred)
        captured = []

        def send(kind, payload, **guards):
            captured.append((kind, payload, guards))
            if outcome == "superseded":
                raise RecapSuperseded("synthetic")
            if outcome == "uncertain":
                raise RuntimeError("synthetic transport failure")
            return "synthetic confirmed Powerplay"

        monkeypatch.setattr(window.engine, "share_send", send)
        window.squad_page.share("all")
        dialog = window.squad_page.share_dialog
        deferred.run(0)
        old_payload = dialog.payload
        assert old_payload is not None and dialog.kind == "activity_powerplay"
        dialog.send()
        assert dialog.sending and not dialog.part_box.isEnabled()
        dialog.part_box.setCurrentIndex(dialog.part_box.findData("bgs"))
        assert dialog.kind == "activity_bgs" and dialog.computing
        deferred.run(2)
        newer_payload, newer_context = dialog.payload, dialog.personal_context
        assert newer_payload is not None and newer_context is not None
        newer_status = dialog.status.text()
        if closed:
            dialog.reject()
        deferred.run(1)
        assert len(captured) == 1 and captured[0][0] == "activity_powerplay" and captured[0][1] is old_payload
        assert dialog.kind == "activity_bgs" and dialog.payload is newer_payload
        assert dialog.personal_context is newer_context and dialog.status.text() == newer_status
        assert not dialog.sending
        assert dialog.isVisible() is not closed
        if outcome == "superseded":
            assert window.statusBar().currentMessage() == (
                "Envoi non effectué (Bilan Powerplay) : le bilan a changé. Réouvre l'aperçu."
            )
        elif outcome == "uncertain":
            assert window.statusBar().currentMessage() == (
                "Envoi non confirmé (Bilan Powerplay). Vérifie dans Discord avant de renvoyer."
            )
        else:
            assert window.statusBar().currentMessage() == "synthetic confirmed Powerplay"
        dialog.reject()


def test_old_send_cannot_clear_a_new_report_when_selection_returns_to_same_part(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Returning Powerplay → BGS → Powerplay admits a different report context."""
    from emerit.app.engine import RecapSuperseded
    from emerit.app.strategy_qt import REPORT_VIEW, SEND_VIEW

    with _window(settings, monkeypatch) as window:
        window.webhook_edits["activity_powerplay"].setText(HOOK)
        window.save_webhook("activity_powerplay")
        deferred = Deferred(window, (REPORT_VIEW, SEND_VIEW))
        monkeypatch.setattr(window, "_request_view", deferred)

        def reject_old(_kind, _payload, **_guards):
            raise RecapSuperseded("synthetic")

        monkeypatch.setattr(window.engine, "share_send", reject_old)
        window.squad_page.share("all")
        dialog = window.squad_page.share_dialog
        deferred.run(0)
        old_context = dialog.personal_context
        assert old_context is not None and dialog.kind == "activity_powerplay"
        dialog.send()
        dialog.part_box.setCurrentIndex(dialog.part_box.findData("bgs"))
        dialog.part_box.setCurrentIndex(dialog.part_box.findData("powerplay"))
        deferred.run(2)  # Obsolete BGS result must not replace the latest choice.
        deferred.run(3)
        newer_payload, newer_context = dialog.payload, dialog.personal_context
        assert newer_payload is not None and newer_context is not None and newer_context is not old_context
        assert dialog.kind == "activity_powerplay" and dialog.isVisible()
        deferred.run(1)
        assert dialog.payload is newer_payload and dialog.personal_context is newer_context
        assert dialog.kind == "activity_powerplay" and dialog.isVisible() and not dialog.sending
        assert window.statusBar().currentMessage() == (
            "Envoi non effectué (Bilan Powerplay) : le bilan a changé. Réouvre l'aperçu."
        )
        dialog.reject()


def test_each_send_comes_back_to_the_preview_that_made_it(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Relecture du 01/10/2026 : un aperçu fermé pendant son envoi, puis un autre envoyé. Sous un nom de vue commun,
    le fil des vues remplaçait le premier envoi encore en attente (jamais parti), ou rendait au second l'erreur du
    premier (« Envoyer » réactivé pendant son propre envoi : le message publié deux fois)."""
    from emerit.app.strategy_qt import SEND_VIEW

    bgs_hook = "https://discord.com/api/webhooks/223456789012345678/Autre-Token_def"

    class Answers(Capture):
        """Le premier envoi refusé par Discord (400), les suivants acceptés."""

        def __call__(self, request: Any, timeout: float) -> Any:
            self.status = 400 if not self.requests else 204
            return super().__call__(request, timeout)

    with _window(settings, monkeypatch) as window:
        for kind, hook in (("activity_powerplay", HOOK), ("bgs", bgs_hook)):
            window.webhook_edits[kind].setText(hook)
            window.save_webhook(kind)
        capture = Answers()
        monkeypatch.setattr(net, "_default_opener", capture)
        deferred = Deferred(window, (SEND_VIEW,))
        monkeypatch.setattr(window, "_request_view", deferred)
        squad, strategy = window.squad_page, window.strategy_page
        squad.share("all")
        first = squad.share_dialog
        first.send()
        first.reject()  # fermé pendant son envoi
        strategy.refresh(force=True)
        strategy.share_digest("bgs")
        second = strategy.share_dialog
        second.send()
        names = [name for name, _c, _a in deferred.waiting]
        # deux envois, deux noms : le fil des vues n'en remplace aucun
        assert len(names) == 2 and len(set(names)) == 2 and all(n.startswith(SEND_VIEW + ":") for n in names)
        # le premier part et Discord le refuse : son erreur revient au premier aperçu, et la barre d'état la dit
        deferred.run(0)
        assert first.status.text() == "envoi…"  # dialogue fermé : aucune exception écrite dans le widget masqué
        assert window.statusBar().currentMessage() == "Message non envoyé. Destination : Bilan Powerplay"
        # le second, toujours en route : rien ne change, « Envoyer » reste grisé, un clic de plus ne part pas
        assert second.sending and not second.send_button.isEnabled() and second.status.text() == "envoi…"
        assert second.isVisible()
        second.send()
        assert len(deferred.waiting) == 2
        deferred.run(1)
        assert [url for _method, url, _body in capture.requests] == [HOOK + "?wait=true", bgs_hook + "?wait=true"]
        assert (
            not second.isVisible()
            and window.statusBar().currentMessage() == "Discord a confirmé l’envoi depuis l’aperçu « Bot BGS »."
        )
        # une vue à usage unique est oubliée une fois livrée
        got: list[Any] = []
        deferred.real("share_send:test", lambda: 1, got.append)  # le calcul sans _request_once : il reste inscrit
        assert "share_send:test" in window._appliers
        window._appliers.pop("share_send:test")
        monkeypatch.setattr(window, "_request_view", deferred.real)
        window._request_once("share_send:once", lambda: 2, got.append)
        assert got == [1, 2] and "share_send:once" not in window._appliers


def test_a_digest_preview_has_no_choices(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.app.strategy_qt import ReportPreview, SharePreview

    with _window(settings, monkeypatch) as window:
        page = window.strategy_page
        page.refresh(force=True)
        page.share_digest("bgs")
        dialog = page.share_dialog
        assert type(dialog) is SharePreview and not isinstance(dialog, ReportPreview)
        assert not hasattr(dialog, "period_box") and not hasattr(dialog, "scope_box")
        assert dialog.payload is not None and dialog.copy_button.isEnabled() and not dialog.send_button.isEnabled()
        assert "Aucun webhook Bot BGS" in dialog.note.text()
        dialog.reject()


@pytest.mark.parametrize("language,expected", [("fr", "Adresse invalide"), ("en", "Invalid address")])
def test_sanitized_reason_reaches_settings_and_report_preview(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, language: str, expected: str
) -> None:
    from emerit import i18n

    error = net._safe_reason(ValueError("Invalid URL"), "Adresse invalide")
    with _window(settings, monkeypatch, language=language) as window:
        window._share_done(error)
        assert expected in window.statusBar().currentMessage()
        window.squad_page.share("all")
        dialog = window.squad_page.share_dialog
        assert dialog is not None
        dialog.sent(error)
        assert expected in dialog.status.text()
        assert i18n.reason(error) == expected
        dialog.reject()


@pytest.mark.parametrize(
    "language,failure,expected",
    [
        ("fr", "protocol", "Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer."),
        ("en", "protocol", "The message may have been posted. Check Discord before sending again."),
        ("fr", "redirect", "Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer."),
        ("en", "redirect", "The message may have been posted. Check Discord before sending again."),
    ],
)
def test_real_send_button_surfaces_sanitized_webhook_failure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, language: str, failure: str, expected: str, caplog: Any
) -> None:
    import http.client

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from emerit.app.strategy_qt import SEND_VIEW
    from tests.test_share import TOKEN

    requests = []

    def failing_opener(request: Any, _timeout: float) -> Any:
        requests.append(request.get_method())
        if failure == "redirect":
            raise net.NotAllowed(f"fake redirect containing {TOKEN}")
        raise http.client.BadStatusLine(f"fake response containing {TOKEN}")

    monkeypatch.setattr(net, "now_iso", lambda: "2026-09-14T18:00:00Z")
    with _window(settings, monkeypatch, language=language) as window:
        window.webhook_edits["activity_powerplay"].setText(HOOK)
        window.save_webhook("activity_powerplay")
        monkeypatch.setattr(net, "_default_opener", failing_opener)
        deferred = Deferred(window, (SEND_VIEW,))
        monkeypatch.setattr(window, "_request_view", deferred)
        window.squad_page.share("all")
        dialog = window.squad_page.share_dialog
        assert dialog.isVisible() and dialog.configured and dialog.send_button.isEnabled()
        QTest.mouseClick(dialog.send_button, Qt.MouseButton.LeftButton)
        assert len(deferred.waiting) == 1 and dialog.sending
        deferred.run(0)
        assert requests == ["POST"] and not dialog.sending and dialog.isVisible()
        assert expected in dialog.status.text() and TOKEN not in dialog.status.text()
        assert TOKEN not in caplog.text
        dialog.reject()
