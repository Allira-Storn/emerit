"""Only a received rearm service can be called a restock location."""

import copy
import html

import pytest

from emerit import i18n, sheet, terms
from tests.test_d419_mining_basket_presentation import _basket


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
@pytest.mark.parametrize("service", [True, False, None, "absent"])
@pytest.mark.parametrize("method", ["laser", "planetary"])
def test_restock_note_requires_a_known_service(ui, client, service, method):
    candidate, merit = _basket()
    receipt = candidate["evidence"]["mining_basket_receipt"]
    receipt["selected"]["method"] = method
    receipt["rearm"] = {"rebuy": {**receipt["selected"], "station": "Synthetic Amber", "rearm": service}}
    if service == "absent":
        del receipt["rearm"]["rebuy"]["rearm"]
    before = copy.deepcopy((candidate, merit))
    previous_ui, previous_terms = i18n.current(), terms.current()
    try:
        i18n.install("en" if ui == "fr" else "fr")
        terms.install("en" if client == "fr" else "fr")
        lang = i18n.lang(ui, strict=True)
        section = sheet._score_section(merit, candidate=candidate, lang=lang, terms_code=client)
        basket = next(value for kind, value in section.blocks if kind == "table" and value.key == "mining_basket")
        assert len(basket.rows) == 2
        assert "Linden" in str(basket.rows[0]) and "Amber" in str(basket.rows[1])
        document = sheet.Document("Synthetic", "", [], [section])
        text, rendered = sheet.render_text(document, lang=lang), sheet.render_html_doc(document, lang=lang)
        label = "Point de réapprovisionnement retenu" if ui == "fr" else "Selected restock location"
        visible = service is True and method == "laser"
        assert (label in text) is visible and (label in rendered) is visible
        if visible:
            term = "Drone" if client == "fr" else "Limpet"
            assert f"({term})" in text and "Synthetic Amber" in text
            tip = terms.tip("item", "drones", client, translate=lang.tr)
            span = f'<span title="{html.escape(tip, quote=True).replace(chr(10), "&#10;")}">{term}</span>'
            assert span in rendered
        assert (candidate, merit) == before
    finally:
        i18n.install(previous_ui)
        terms.install(previous_terms)
