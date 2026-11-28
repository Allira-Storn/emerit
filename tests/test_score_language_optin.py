"""Explicit score rendering preserves canonical facts and opaque evidence."""

from copy import deepcopy
from gettext import NullTranslations
from pathlib import Path

import pytest

from emerit import candidates, i18n, rank_prose, score, terms
from emerit.i18n import Lang
from emerit.msg import Msg


class RecordingCatalogue(NullTranslations):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.plurals = []

    def gettext(self, message):
        self.calls.append(message)
        return f"translated[{message}]"

    def ngettext(self, singular, plural, count):
        self.plurals.append((singular, plural, count))
        return self.gettext(singular if count == 1 else plural)


@pytest.fixture(autouse=True)
def received_imports_and_language():
    root = Path(__file__).resolve().parents[1]
    assert Path(score.__file__).resolve().is_relative_to(root / "src")
    assert Path(candidates.__file__).resolve().is_relative_to(root / "src")
    old_ui, old_terms = i18n.current(), terms.current()
    i18n.install("fr")
    terms.install("fr")
    yield
    i18n.install(old_ui)
    terms.install(old_terms)


@pytest.fixture
def explicit():
    catalogue = RecordingCatalogue()
    return Lang("en", catalogue), catalogue


def packet(**changes):
    result = {
        "merits_per_hour": 12500.5,
        "confidence": "C",
        "tons_per_hour": {"value": 80, "source": "toi", "detail": "opaque rate"},
        "merits_per_ton": {"value": 156.25, "source": "règles", "detail": "opaque value"},
        "price": 200000,
    }
    result.update(changes)
    return result


def test_canonical_default_is_exact_even_with_active_english():
    i18n.install("en")
    expected = (
        "≈ 12 500 mérites/h, confiance C\n"
        "C : au moins un facteur vient des règles, une donnée manque ou une hypothèse incertaine est utilisée"
        " (composition, cadence exacte de minage de cette configuration ou trajet non mesurés)\n"
        "débit : 80 t/h, tes mesures (opaque rate)\n"
        "valeur : 156.25 mérites/t, fichier de règles (opaque value)\n"
        "prix retenu : 200000 cr/t"
    )
    assert score.describe(packet()) == expected
    assert score.describe(packet(), lang=None, terms_code="en") == expected
    assert score.confidence_help("C") == expected.splitlines()[1]


@pytest.mark.parametrize("code", ["A", "B", "C", None, "foreign"])
def test_confidence_uses_grade_only_and_keeps_the_canonical_constant(code, explicit):
    ui, catalogue = explicit
    original = deepcopy(score.CONFIDENCE_HELP)
    value = score.confidence_help(code, lang=ui, terms_code="fr")
    assert score.CONFIDENCE_HELP == original
    assert score.confidence_help(code) == original.get(code)
    if code not in original:
        assert value is None and not catalogue.calls
    elif code == "C":
        assert value == f"translated[{original['C']}]"
    else:
        assert value == f"translated[{original[code]}]"


@pytest.mark.parametrize("key", ["site", "appui", "toi", "loi", "règles", None, "foreign"])
def test_source_keys_translate_finite_owner_labels_only(key, explicit):
    ui, catalogue = explicit
    canonical = score.SOURCE_LABELS.get(str(key))
    assert score.source_label(key) == canonical
    assert score.source_label(key, lang=ui) == (f"translated[{canonical}]" if canonical is not None else None)
    assert catalogue.calls == ([canonical] if canonical is not None else [])


def test_owned_detail_and_note_render_before_dedup_but_foreign_text_stays_opaque(explicit):
    ui, catalogue = explicit
    with rank_prose.structured():
        owned = rank_prose.text("native observation {0}", rank_prose.native(17, ""))
    foreign = Msg("foreign observation {0}", 23)
    data = packet(
        tons_per_hour={"value": 80, "source": "site", "detail": owned},
        notes=[owned, "native observation {0}", foreign, "mesuré ici"],
    )
    before = deepcopy(data)
    unbound = score.describe(data, lang=ui, terms_code="fr")
    assert "translated[Certains détails du calcul sont indisponibles.]" in unbound
    assert "foreign observation 23" not in unbound and "native observation {0}" not in unbound
    evidence = {
        "mining_basket_receipt": {
            "version": 1,
            "notes_guard": {"sale_claim_absent": True, "count": len(data["notes"])},
            "loop_note": {"count": len(data["notes"]), "index": None},
        }
    }
    notes, hidden = score.project_mining_notes(data, evidence)
    assert not hidden and notes == data["notes"]
    result = score._describe_projected({**data, "notes": notes}, lang=ui, terms_code="fr")
    assert result.count("translated[native observation 17]") == 1
    assert "\nnative observation {0}\nforeign observation 23" in result
    assert "\nmesuré ici" not in result  # The existing substring dedup also covers this source label.
    assert "foreign observation {0}" not in catalogue.calls
    assert data == before


@pytest.mark.parametrize("terms_code", ["fr", "en"])
def test_explicit_effect_and_owned_terms_ignore_global_language(terms_code, explicit):
    ui, _catalogue = explicit
    terms.install("en" if terms_code == "fr" else "fr")
    with rank_prose.structured():
        detail = rank_prose.text("state {0}", rank_prose.term("pp_state", "Fortified", terms_code))
    data = packet(activity="undermining", bonus=-0.125, tons_per_hour={"value": 0, "detail": detail})
    result = score.describe(data, lang=ui, terms_code=terms_code)
    assert terms.term("effect", "undermining", terms_code) in result
    assert terms.term("pp_state", "Fortified", terms_code) in result
    assert "-12%" in result and "0 t/h" in result


@pytest.mark.parametrize("loops", [None, 0, 1, 2])
def test_measured_count_uses_raw_count_with_legacy_unknown_fallback(loops, explicit):
    ui, catalogue = explicit
    data = {"merits_per_hour": 1234.5, "merits_per_ton": 9.5, "loops": loops}
    before = deepcopy(data)
    result = score.measured_text(data, lang=ui)
    assert "1,234" in result and "10" in result
    assert f"{loops or '?'} boucle" in result
    assert catalogue.plurals == (
        []
        if not loops
        else [
            (
                "mesuré ici : {0} mérites/h sur {1} boucle mesurée",
                "mesuré ici : {0} mérites/h sur {1} boucles mesurées",
                loops,
            )
        ]
    )
    assert data == before
    assert f"{loops or '?'} boucle(s)" in score.measured_text(data)


def test_measured_losses_keep_existing_integer_conversion_cause_order_and_dates(explicit):
    ui, _catalogue = explicit
    data = {
        "merits_per_hour": 0,
        "loops": 1,
        "lost_tons": 5.9,
        "sold_tons": 100.9,
        "backlog_tons": 2,
        "quay_tons": 2,
        "carrier_tons": 1,
    }
    result = score.measured_text(data, lang=ui)
    assert "5 t perdues sur 100" in result
    assert result.index("soute pleine") < result.index("reliquat à quai") < result.index("carrier")
    assert "aux prix d'alors" in result and "prix d'aujourd'hui" not in result
    assert score.measured_text(None, lang=ui) is None
    assert score.measured_text({"merits_per_hour": None}, lang=ui) is None


@pytest.mark.parametrize("share,capacity", [(None, 100), (0, 100), (0.5, 100), (1, 100), (1.1, 100), (1, 0)])
def test_hold_branch_preserves_zero_unknown_and_full_hold_semantics(share, capacity, explicit):
    ui, _catalogue = explicit
    data = {"demand_share": share, "capacity": capacity, "demand": 0}
    result = score.hold_text(data, lang=ui)
    if share is None or not capacity:
        assert result is None
    else:
        expected_share = f"{min(1.0, float(share)):.0%}"
        assert result == (
            "translated[soute : Paramètres de référence du calcul : capacité retenue "
            f"{capacity} t ; part retenue {expected_share}.]"
        )
        assert "demande 0 t" not in result and "se vend entière" not in result


def test_missing_factor_keeps_a_real_zero_distinct_and_omits_unknown_source(explicit):
    ui, _catalogue = explicit
    assert score.describe(None, lang=ui) is None
    assert score.describe({}, lang=ui) is None
    data = packet(merits_per_hour=None, tons_per_hour={"value": None, "source": "foreign"})
    result = score.describe(data, lang=ui)
    assert "pas de score : un facteur manque" in result and "débit] : inconnu" in result
    assert "foreign" not in result and "confiance" not in result
    zero = score.describe(packet(merits_per_hour=0, tons_per_hour={"value": 0}), lang=ui)
    assert "≈ 0 mérites/h" in zero and "0 t/h" in zero


@pytest.mark.parametrize("difference,shown", [(0, False), (1, False), (-1, False), (1.01, True), (-1.01, True)])
def test_mining_only_threshold_does_not_recalculate_values(difference, shown, explicit, monkeypatch):
    ui, catalogue = explicit
    data = packet(merits_per_hour_mining=12500.5 + difference)
    before = deepcopy(data)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A renderer must not calculate a score")

    monkeypatch.setattr(score, "score_candidate", forbidden)
    score.describe(data, lang=ui)
    assert ("dont {0} mérites/h au minage seul (hors trajet et vente)" in catalogue.calls) is shown
    assert data == before


def test_exact_price_numeric_tokens_penalty_detail_and_opaque_names(explicit):
    ui, _catalogue = explicit
    price = 9007199254740993
    data = packet(
        price=price, vulnerability=1.25, target_power="A. B", penalty={"value": None, "detail": "private rule"}
    )
    result = score.describe(data, lang=ui)
    assert "9,007,199,254,740,993" in result and "A. B ×1.25" in result and "private rule" in result
    assert data["price"] == price


@pytest.mark.parametrize("status", ["exclu", "à vérifier", None])
def test_exclusion_owner_keeps_precedence_and_only_translates_its_missing_reason(status, explicit):
    ui, catalogue = explicit
    for data, expected in (
        (
            {"status": status, "evidence": {"exclusion": "opaque evidence"}, "reasons": ["opaque reason"]},
            "opaque evidence",
        ),
        ({"status": status, "reasons": ["raison non précisée", "ignored"]}, "raison non précisée"),
        ({"status": status}, "translated[raison non précisée]"),
    ):
        before = deepcopy(data)
        assert candidates.exclusion_reason(data, lang=ui) == (expected if status == "exclu" else None)
        assert data == before
    assert not any(value in catalogue.calls for value in ("opaque evidence", "opaque reason", "ignored"))
    assert candidates.exclusion_reason({"status": "exclu"}) == "raison non précisée"


def test_tick_suffix_keeps_owner_choice_and_independent_terms(explicit):
    ui, _catalogue = explicit
    terms.install("en")
    combined = {"key": "combined", "parts": ["sell_mined_resources", "flood_markets"]}
    before = deepcopy(combined)
    result = candidates.tick_suffix(combined, ["sell_mined_resources"], lang=ui, terms_code="fr")
    assert "translated[coche aussi " in result
    assert terms.term("activity", "flood_markets", "fr", short=True) in result
    assert candidates.tick_suffix(combined, combined["parts"], lang=ui, terms_code="fr") == ""
    assert "translated[non cochée]" in candidates.tick_suffix(
        {"key": "sell_mined_resources"}, ["flood_markets"], lang=ui
    )
    assert combined == before


@pytest.mark.parametrize("language", ["fr", "en"])
def test_tick_default_follows_its_original_global_translator(language):
    i18n.install(language)
    assert candidates.tick_suffix({"key": "sell_mined_resources"}, ["flood_markets"]) == f" ({i18n.tr('non cochée')})"
