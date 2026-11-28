# SPDX-License-Identifier: GPL-3.0-or-later
"""An optional cause receipt never rewrites the canonical configuration."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace

import pytest

from emerit import i18n, profile
from emerit.app import session_configuration as model
from emerit.app import settings_view, views

SOURCE_KEYS = frozenset({"power", "required_pad", "journal_dir"})


def receipt(settings, **changes):
    return replace(model.SourceReceipt(object(), settings, 7, SOURCE_KEYS), **changes)


def test_source_and_journal_receipts_are_immutable_and_do_not_attach_metadata_to_settings(settings):
    source = receipt(settings)
    journal = profile.JournalSelection(settings)
    assert source.settings is journal.settings is settings
    assert source.chosen_keys == SOURCE_KEYS and source.generation == 7
    assert not hasattr(source, "__dict__") and not hasattr(journal, "__dict__")
    with pytest.raises(FrozenInstanceError):
        source.chosen_keys = frozenset()
    with pytest.raises(FrozenInstanceError):
        journal.settings = replace(settings)
    detached = replace(settings)
    assert detached == settings and detached is not settings
    assert not hasattr(settings, "sources") and not hasattr(detached, "sources")


def test_optional_receipt_keeps_every_mapping_pair_and_the_global_copy_byte_exact(settings):
    values = views.settings_view(settings)
    assert len(values) == 40
    source = receipt(settings)
    captured = model.receive(settings, values, sources=source)
    plain = model.receive(settings, values)
    assert captured.settings is settings and captured.sources is source
    assert captured.rows == plain.rows == tuple(values.items())
    assert model.Snapshot(settings, captured.rows).sources is None
    expected = (
        "Synthetic title\nSynthetic notice\n\n" + "\n".join(f"{key} = {value}" for key, value in values.items()) + "\n"
    )
    assert model.to_text(captured, title="Synthetic title", notice="Synthetic notice") == expected
    assert model.to_text(plain, title="Synthetic title", notice="Synthetic notice") == expected
    values["power"] = "Later mutable mapping"
    assert dict(captured.rows)["power"] == settings.power
    with pytest.raises(FrozenInstanceError):
        captured.sources = None


@pytest.mark.parametrize(
    "change",
    [
        "foreign-settings",
        "boolean-generation",
        "negative-generation",
        "text-generation",
        "mutable-keys",
        "list-keys",
        "unknown-key",
        "mixed-key",
        "owner-none",
        "object",
        "mapping",
        "none",
    ],
)
def test_invalid_optional_source_is_unknown_without_discarding_valid_rows(settings, change):
    sources = {
        "foreign-settings": lambda: receipt(replace(settings)),
        "boolean-generation": lambda: receipt(settings, generation=True),
        "negative-generation": lambda: receipt(settings, generation=-1),
        "text-generation": lambda: receipt(settings, generation="7"),
        "mutable-keys": lambda: receipt(settings, chosen_keys=set(SOURCE_KEYS)),
        "list-keys": lambda: receipt(settings, chosen_keys=list(SOURCE_KEYS)),
        "unknown-key": lambda: receipt(settings, chosen_keys=frozenset({"data_dir"})),
        "mixed-key": lambda: receipt(settings, chosen_keys=frozenset({"power", 1})),
        "owner-none": lambda: receipt(settings, owner=None),
        "object": lambda: SimpleNamespace(settings=settings, chosen_keys=SOURCE_KEYS),
        "mapping": lambda: {"settings": settings, "chosen_keys": SOURCE_KEYS},
        "none": lambda: None,
    }[change]()
    canonical = views.settings_view(settings)
    captured = model.receive(settings, canonical, sources=sources)
    assert captured.rows == tuple(canonical.items()) and captured.settings is settings
    assert captured.sources is None


@pytest.mark.parametrize("keys", [frozenset(), frozenset({"power"}), SOURCE_KEYS])
def test_valid_source_sets_do_not_invent_unselected_causes(settings, keys):
    source = receipt(settings, chosen_keys=keys)
    captured = model.receive(settings, {"power": "", "seed_url": ""}, sources=source)
    assert captured.sources is source and captured.sources.chosen_keys == keys
    assert captured.rows == (("power", ""), ("seed_url", ""))


@pytest.mark.parametrize(
    ("key", "fr", "en"),
    [
        ("power", "Puissance configurée\npower", "Configured power\npower"),
        ("required_pad", "Taille de pad requise\nrequired_pad", "Required landing pad size\nrequired_pad"),
        ("journal_dir", "Dossier des journaux du jeu\njournal_dir", "Game journals folder\njournal_dir"),
    ],
)
@pytest.mark.parametrize("code", ["fr", "en"])
def test_received_cause_is_a_third_label_line_without_entering_the_raw_value(key, fr, en, code):
    language = i18n.lang(code)
    base = fr if code == "fr" else en
    suffix = "Choisi dans la fenêtre" if code == "fr" else "Chosen in the window"
    assert settings_view.session_configuration_label(key, language) == base
    assert settings_view.session_configuration_label(key, language, chosen_in_window=True) == f"{base}\n{suffix}"
    assert settings_view.session_configuration_tip(key, language) == ""


@pytest.mark.parametrize("flag", [False, None, 1, "True", "yes"])
def test_non_boolean_source_flags_do_not_promise_a_chosen_value(flag):
    assert (
        settings_view.session_configuration_label("power", i18n.lang("fr"), chosen_in_window=flag)
        == "Puissance configurée\npower"
    )
