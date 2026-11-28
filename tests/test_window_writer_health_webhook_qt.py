# SPDX-License-Identifier: GPL-3.0-or-later
"""The real synthetic Settings UI receives safe webhook status after failures."""

import json

import pytest

from emerit import i18n
from tests.test_webhook_status_qt import HOOKS, save, window


@pytest.mark.parametrize("language,connected", [("fr", "relié"), ("en", "linked")])
def test_webhook_status_hides_both_callback_failures(settings, monkeypatch, caplog, language, connected):
    primary = "Synthetic_Primary_Secret_Sentinel"
    secondary = "Synthetic_Secondary_Secret_Sentinel"
    previous = i18n.current()
    try:
        with window(settings, monkeypatch) as (app, engine, host, events, _armed):
            i18n.install(language)

            def health():
                raise RuntimeError(primary)

            def request(*_args, **_kwargs):
                raise RuntimeError(secondary)

            engine._writes.on_ok = health
            monkeypatch.setattr(engine, "_request_safely", request)
            save(app, engine, host, monkeypatch, "powerplay")
            assert len(events) == 1 and events[0]["status"] == "committed"
            visible = host.webhook_states["powerplay"].text() + host.statusBar().currentMessage()
            assert connected in visible and host.webhook_edits["powerplay"].text() == ""
            text = visible + json.dumps(events) + caplog.text
            assert primary not in text and secondary not in text and HOOKS["powerplay"] not in text
            assert HOOKS["powerplay"].split("/")[-1] not in text
    finally:
        i18n.install(previous)
