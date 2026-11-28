# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Interface languages (decision D167): French source strings, an English catalogue, the language chosen from the
setting, the installer or the system, and a catalogue that covers every marked string."""

from __future__ import annotations

import gettext
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from emerit import i18n

# la vraie lecture du système, gardée avant que les tests ne la figent en français (`conftest._french_system`)
REAL_SYSTEM_LANGUAGE = i18n.system_language
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


@pytest.fixture(autouse=True)
def _french_after() -> None:
    yield
    i18n.install("fr")


def test_normalize_and_choose_pick_the_language_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert i18n.normalize("French") == "fr" and i18n.normalize("en_GB") == "en" and i18n.normalize("english") == "en"
    assert i18n.normalize("") is None and i18n.normalize("de") is None
    exe = tmp_path / "Emerit.exe"
    exe.write_bytes(b"")
    assert i18n.installer_language(exe) is None
    (tmp_path / "install.ini").write_text("[install]\nlanguage=english\n", encoding="utf-8")
    assert i18n.installer_language(exe) == "en"
    monkeypatch.setattr(i18n, "system_language", lambda: "fr")
    assert i18n.choose("en", exe) == "en"  # the stored setting first
    assert i18n.choose(None, exe) == "en"  # then the installer's choice
    (tmp_path / "install.ini").unlink()
    assert i18n.choose(None, exe) == "fr"  # then the system
    assert REAL_SYSTEM_LANGUAGE() in ("fr", "en")


def test_the_english_catalogue_translates_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    assert i18n.install("fr") == "fr" and i18n.tr("Rafraîchir") == "Rafraîchir"
    assert i18n.install("en") == "en" and i18n.current() == "en"
    assert i18n.tr("Rafraîchir") == "Refresh"
    assert i18n.tr("Une chaîne qui n'existe pas") == "Une chaîne qui n'existe pas"  # untranslated: French stays
    assert i18n.ntr("{0} système", "{0} systèmes", 2) in ("{0} systems", "{0} systèmes")
    assert i18n.install("de") == "fr"  # unknown language: French
    assert i18n.N_("texte") == "texte"


class PreviewCatalogue(gettext.NullTranslations):
    """Synthetic translations make catalogue ownership observable without files."""

    def gettext(self, message):
        return f"EN:{message}"

    def ngettext(self, singular, plural, n):
        return f"EN:{singular if n == 1 else plural}"


def test_interface_state_is_immutable_and_restores_the_exact_catalogue_without_a_read(monkeypatch):
    catalogue = PreviewCatalogue()
    monkeypatch.setattr(i18n, "_catalogue", lambda code: catalogue)
    assert i18n.preview("en")
    original = i18n.capture_interface()
    assert original.code == "en" and original.catalogue is catalogue
    with pytest.raises(FrozenInstanceError):
        original.code = "fr"
    assert i18n.preview("fr")
    monkeypatch.setattr(i18n, "_catalogue", lambda *_: pytest.fail("Restoration never reopens a catalogue"))
    i18n.restore_interface(original)
    assert i18n.capture_interface().catalogue is catalogue and i18n.current() == "en"
    assert i18n.tr("one") == "EN:one" and i18n.ntr("one", "many", 2) == "EN:many"


def test_preview_receives_a_catalogue_before_changing_either_active_field(monkeypatch):
    original = i18n.capture_interface()
    catalogue = PreviewCatalogue()
    observed = []

    def load(code):
        observed.append((code, i18n.capture_interface()))
        return catalogue

    monkeypatch.setattr(i18n, "_catalogue", load)
    assert i18n.preview("en")
    assert observed == [("en", original)]
    assert i18n.current() == "en" and i18n.capture_interface().catalogue is catalogue


def test_a_refused_preview_keeps_the_exact_previous_active_pair(monkeypatch):
    original = i18n.capture_interface()
    monkeypatch.setattr(i18n, "_catalogue", lambda *_: None)
    assert not i18n.preview("en")
    assert i18n.capture_interface() == original
    assert i18n.capture_interface().catalogue is original.catalogue


def test_an_active_english_preview_does_not_depend_on_its_catalogue_remaining_available(monkeypatch):
    catalogue = PreviewCatalogue()
    monkeypatch.setattr(i18n, "_catalogue", lambda *_: catalogue)
    assert i18n.preview("en")
    original = i18n.capture_interface()
    monkeypatch.setattr(i18n, "_catalogue", lambda *_: pytest.fail("An active catalogue remains admitted"))
    assert i18n.preview("en")
    assert i18n.capture_interface().catalogue is original.catalogue
    assert i18n.tr("kept") == "EN:kept"


@pytest.mark.parametrize("code", [None, "", "English", "en_GB", "de", 1, []])
def test_preview_refuses_noncanonical_codes_without_a_load_or_state_change(monkeypatch, code):
    original = i18n.capture_interface()
    monkeypatch.setattr(i18n, "_catalogue", lambda *_: pytest.fail("A refusal never opens a catalogue"))
    assert not i18n.preview(code)
    assert i18n.capture_interface() == original


def test_the_screens_and_the_personal_report_are_named_in_both_languages() -> None:
    """Lot A, puis lot B, tranche 2 (sept écrans, les sessions de minage dans le Bilan) : chaque écran a son nom et son
    infobulle dans les deux langues, et le rapport personnel s'appelle « Bilan » (« Recap ») jusque dans Discord ; les
    clés du code (`squad`, `activity`) ne changent pas."""
    from emerit import share
    from emerit.app import present

    french = i18n.lang("fr")
    assert present.screen("squad")[0] == "Bilan" and share.kind_label("activity", french) == "Bilan"
    assert share.recap_heading("Arissa", french) == "Bilan d'Arissa"
    assert share.recap_heading("CMDR Test", french) == "Bilan de CMDR Test"
    i18n.install("en")
    names = [present.screen(key)[0] for key, _name, _tip in present.SCREENS]
    assert names == ["Here", "Destinations", "Strategy", "Recap", "Rules", "Collection", "Settings"]
    assert all(present.screen(key)[1] != tip for key, _name, tip in present.SCREENS)  # infobulles traduites
    ui = i18n.interface()
    assert share.kind_label("activity", ui) == "Recap" and share.recap_heading("CMDR Test", ui) == "Recap of CMDR Test"
    assert share.recap_heading("", ui) == "Recap" and share.recap_heading("Arissa", ui) == "Recap of Arissa"
    assert share.recap_heading("Arissa", french) == "Bilan d'Arissa"
    with pytest.raises(KeyError):
        present.screen("guide_page")


def test_every_marked_string_has_an_english_translation() -> None:
    import messages  # tools/messages.py

    found = messages.extract()
    assert len(found) > 200
    catalogue = messages.read_po(messages.LOCALE / "en" / "LC_MESSAGES" / "emerit.po")
    missing = [key for key in found if not (catalogue.get(key) and catalogue[key].complete)]
    assert not missing, f"{len(missing)} strings without English translation, first: {missing[:3]}"
    stale = [key for key in catalogue if key not in found]
    assert not stale, f"{len(stale)} stale entries, first: {stale[:3]}"
    # the compiled catalogue matches the source one
    mo = messages.LOCALE / "en" / "LC_MESSAGES" / "emerit.mo"
    assert mo.is_file()
    i18n.install("en")
    plain = [item for item in catalogue.values() if item.plural is None and item.context is None]
    for item in plain[:50]:
        assert i18n.tr(item.msgid) == item.text
    english = i18n.lang("en")
    for item in catalogue.values():
        if item.plural is not None:
            assert english.ntr(item.msgid, item.plural, 1) == item.forms[0]
            assert english.ntr(item.msgid, item.plural, 2) == item.forms[1]
    # placeholders survive translation, in every form
    holes = __import__("re").compile(r"\{[^}]*\}")
    for item in catalogue.values():
        wanted = sorted(set(holes.findall(item.msgid)))
        for form in item.forms:
            assert sorted(set(holes.findall(form))) == wanted, item.msgid


def test_the_lint_command_keeps_share_free_of_french_literals() -> None:
    import messages  # tools/messages.py

    assert messages.main(["lint"]) == 0
    assert "src/emerit/share.py" in messages.CLEAN
    refusal = i18n.Refusal(i18n.N_("adresse de webhook Discord attendue : https://discord.com/api/webhooks/…"))
    i18n.install("en")
    assert i18n.reason(refusal).startswith("Discord webhook address expected")
    from emerit import share

    error = share.ShareError(i18n.N_("envoi impossible : {0}"), 500)
    assert str(error) == "envoi impossible : 500" and i18n.reason(error) == "cannot send: 500"
