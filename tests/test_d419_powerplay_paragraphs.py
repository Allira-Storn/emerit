"""The local dated photo keeps readable, escaped and separately owned paragraphs."""

from copy import deepcopy
from html import escape
from types import SimpleNamespace

import pytest

from emerit import i18n, sheet
from emerit.app import system_sheet
from tests.test_d419_personal_powerplay_snapshot import real_ranking as real_ranking


@pytest.mark.parametrize("code", ("fr", "en"))
@pytest.mark.parametrize("section_choice", ("both", "card", "metrics"))
def test_personal_notes_and_each_binding_are_separate_escaped_and_ordered(
    real_ranking, monkeypatch, code, section_choice
):
    engine, candidate, _context = real_ranking
    # The admitted synthetic ranking is French. Rendering its copied local note
    # in both languages is a unit check; native EN admission has its own tests.
    photo = engine.powerplay_local_snapshot(candidate.system_address, lang=i18n.lang("fr"), terms_code="fr")["personal"]
    assert photo is not None
    photo = deepcopy(photo)
    first = photo["bindings"][0]
    first["role_context"] = {"probe": "<role & one>"}
    second = deepcopy(first)
    second["role_context"] = {"probe": "<role & two>"}
    photo["bindings"].append(second)
    key = photo["card_key"]
    expected_sections = {f"card:{key}", f"metrics:{key}"}
    if section_choice != "both":
        removed = f"{'metrics' if section_choice == 'card' else 'card'}:{key}"
        photo["detail"]["document"].sections[:] = [
            section for section in photo["detail"]["document"].sections if section.key != removed
        ]
        expected_sections.remove(removed)
    original = deepcopy(photo)
    monkeypatch.setattr(
        system_sheet.ship_role_view, "option_role_text", lambda value, **_kw: value["role_context"]["probe"]
    )
    observed = {}

    def render(detail):
        document = detail["document"]
        for section in document.sections:
            if section.key in expected_sections:
                observed[section.key] = section.blocks[:3]
        return sheet.render_html_doc(document, header=False, lang=i18n.lang(code))

    owner = SimpleNamespace(_powerplay_prose_key=(code, "fr"), _powerplay_html=render)
    html = system_sheet.SystemSheet._personal_powerplay_html(owner, photo)
    assert set(observed) == expected_sections
    for blocks in observed.values():
        assert [kind for kind, _ in blocks] == ["note", "p", "p"]
        assert ("actualité non garantie" if code == "fr" else "freshness not guaranteed") in blocks[0][1]
        assert blocks[1][1].endswith("<role & one>")
        assert blocks[2][1].endswith("<role & two>")
        assert "<role" not in blocks[0][1]
    for role in ("<role & one>", "<role & two>"):
        assert html.count(escape(role)) == len(expected_sections)
        assert role not in html
    assert photo == original
