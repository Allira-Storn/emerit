# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic webhook receipts never expose callback exceptions or their payloads."""

import json

from tests.test_webhook_write_receipts import HOOKS, receipts
from tests.test_webhook_write_receipts import engines as engines


def test_webhook_double_callback_failure_keeps_safe_receipt(engines, monkeypatch, caplog):
    instance, events, _requests = engines()
    primary = "Synthetic_Primary_Secret_Sentinel"
    secondary = "Synthetic_Secondary_Secret_Sentinel"

    def health():
        raise RuntimeError(primary)

    def request(*_args, **_kwargs):
        raise RuntimeError(secondary)

    instance._writes.on_ok = health
    monkeypatch.setattr(instance, "_request_safely", request)
    result = instance.set_webhook_received("powerplay", HOOKS["powerplay"], request_id=87)
    assert result is not None and result["status"] == "committed"
    assert len(receipts(events)) == 1 and receipts(events)[0] == result
    assert result["state"]["configured"] and result["state"]["saved"]
    text = caplog.text + json.dumps(events) + json.dumps(result)
    assert primary not in text and secondary not in text and HOOKS["powerplay"] not in text
    assert HOOKS["powerplay"].split("/")[-1] not in text
