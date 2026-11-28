# SPDX-License-Identifier: GPL-3.0-or-later
"""Links from a local activity table to the target conditions evaluated for its rows."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from html import escape
from typing import TYPE_CHECKING
from uuid import uuid4

from emerit import i18n, terms
from emerit.i18n import N_

if TYPE_CHECKING:
    from emerit.applied_rules import ActivityTargetRule


def row_anchors(rows: Iterable[str]) -> dict[str, str]:
    return {key: "activity-condition-" + key.encode("utf-8").hex() for key in rows}


@dataclass(frozen=True)
class ActivityRuleLinks:
    anchors: dict[str, str]
    markup: dict[str, tuple[str, str]]
    actions: dict[str, ActivityTargetRule]
    origins: dict[str, str]
    readings: dict[str, str]

    @classmethod
    def for_rows(
        cls, rows: Mapping, lang: i18n.Lang, terms_code: str, reading_keys: Collection[str] = ()
    ) -> ActivityRuleLinks | None:
        from emerit.applied_rules import ActivityTargetRule

        anchors = row_anchors(dict.fromkeys((*rows, *reading_keys)))
        markup, actions, origins, readings = {}, {}, {}, {}
        generation = uuid4().hex
        for row, (key, anchor) in enumerate(anchors.items()):
            receipts = rows.get(key) or ()
            origin = "activity-target-row-" + key.encode("utf-8").hex()
            links = []
            labels = []
            named = []
            for index, receipt in enumerate(
                receipts if all(isinstance(r, ActivityTargetRule) for r in receipts) else ()
            ):
                href = f"emerit-target-rule:{generation}-{row}-{index}"
                activity = terms.term("activity", receipt.activity, terms_code, short=True)
                title = lang.tr(N_("Consulter la règle de cible pour {0}")).format(activity)
                label = (
                    lang.tr(N_("Règle de cible"))
                    if len(receipts) == 1
                    else lang.tr(N_("Règle de cible ({0})")).format(activity)
                )
                destination = f' name="{origin}"' if index == 0 else ""
                if destination:
                    named.append(f'<a name="{origin}"></a>')
                links.append(f'<a{destination} href="{href}" title="{escape(title, quote=True)}">{escape(label)}</a>')
                labels.append(escape(label))
                actions[href] = receipt
                origins[href] = origin
            if key in reading_keys:
                href = f"emerit-activity-reading:{generation}-{row}"
                origin = "activity-reading-row-" + key.encode("utf-8").hex()
                label = escape(lang.tr(N_("Pourquoi ce chiffre ?")))
                named.append(f'<a name="{origin}"></a>')
                links.append(f'<a name="{origin}" href="{href}">{label}</a>')
                labels.append(label)
                readings[href] = key
                origins[href] = origin
            if not links:
                continue
            markup[f'<a name="{anchor}"></a>'] = (
                " · ".join(links) + "<br>",
                "".join(named) + " · ".join(labels) + "<br>",
            )
        return cls(anchors, markup, actions, origins, readings) if markup else None

    def render(self, document: str, *, active: bool) -> str:
        for marker, (links, labels) in self.markup.items():
            if active:
                document = document.replace(marker, links)
            else:
                document = document.replace(marker, labels).replace(links, labels)
        return document
