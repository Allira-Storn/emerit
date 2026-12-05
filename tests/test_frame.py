# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le cadre commun de la fenêtre : bandeau de contexte (système courant, tick, mérites du cycle, recherche globale),
bannière d'avertissement et santé permanente de la barre d'état.

Ce que disent ces trois pièces se vérifie sans Qt (`frame_view`), puis dans la fenêtre hors écran : chaque élément et
son clic, la hauteur du bandeau qui ne dépend pas du nom du système, la recherche (complétion, casse et accents, nom
inconnu sans boîte modale, Ctrl+K et Ctrl+F), chaque bannière et son bouton, la santé verte, orange, rouge, et
l'horloge qui ne relit pas la base. Journaux synthétiques et dossiers temporaires : jamais les journaux réels."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from emerit import __version__, contribution, i18n, profile, terms
from emerit.app import frame_view
from emerit.app.jobs import ERROR_RETRY, Job, Scheduler
from emerit.config import Settings
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_contribution import CIBLE, MAISON, NOW, RULES, SQUAD, _ev, _jump, _merits, _prepare

ALD = "Arissa Lavigny-Duval"
PARIS = timezone(timedelta(hours=2))


def test_pending_role_read_does_not_hide_collection_failure_count() -> None:
    jobs = [
        {"name": "role_context", "running": False, "last_status": "roles_pending"},
        {"name": "another", "running": False, "last_status": "erreur"},
    ]
    running, failed, _, _ = frame_view._collection_job_counts({"jobs": jobs}, NOW)
    assert running == 0 and failed == 1


# --- les mérites du cycle : une seule source -------------------------------------------------------------------------


def test_the_cycle_merits_are_the_recap_total_since_the_tick(settings: Settings) -> None:
    """Contradiction 11 du contrôle : le bandeau ne recalcule pas un autre total. `cycle_merits` rend le chiffre de
    l'écran Bilan sur « depuis le tick », opérations comprises, par la même règle."""
    conn = _prepare(settings)
    try:
        data = contribution.load(conn, RULES, power=ALD, faction=None, squad=SQUAD, period="tick", now=NOW, local=UTC)
        assert contribution.cycle_merits(conn, NOW) == data["totals"]["total_merits"] == 2322
        start, end = contribution.period_bounds("previous", NOW)
        previous = contribution.load(
            conn, RULES, power=ALD, faction=None, squad=SQUAD, period="previous", now=NOW, local=UTC
        )
        assert contribution.merits_between(conn, start, end) == previous["totals"]["total_merits"] == 100
    finally:
        conn.close()


def test_the_cycle_merits_drop_the_duplicate_lines_like_the_recap(settings: Settings) -> None:
    """D175 : une ligne écrite deux fois, une ligne que la suivante dément ; le bandeau dit ce que le compteur a gagné."""
    events = [
        _ev(24, "07:30:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(24, "07:30:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev(24, "07:30:06", "Powerplay", Power="A. Lavigny-Duval", Rank=100, Merits=1000, TimePledged=1),
        _jump(24, "07:30:10", "Cible LYR", CIBLE, "Li Yong-Rui", "Exploited", event="Location"),
        _merits(24, "08:00:00", 300, 1300),
        _merits(24, "08:00:01", 300, 1300),
        _merits(24, "08:10:00", 200, 1500),
        _merits(24, "08:20:00", 50, 1350),
        _merits(24, "08:30:00", 150, 1500),
        _ev(24, "09:00:00", "Shutdown"),
    ]
    from emerit.collector import run_backfill

    write_journal(settings.journal_dir, "Journal.2026-09-24T073000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        data = contribution.load(conn, RULES, power=ALD, faction=None, squad=SQUAD, period="tick", now=NOW, local=UTC)
        assert contribution.cycle_merits(conn, NOW) == data["totals"]["total_merits"] == 500
    finally:
        conn.close()


def test_the_cycle_line_of_the_here_screen_says_the_same_merits(settings: Settings) -> None:
    """Contradiction 11 : la ligne « Cycle » de la synthèse de l'écran Ici (`views.cycle_view`) dit le chiffre du
    bandeau et du Bilan, même quand un relevé `Powerplay` rechargé ne tombe pas juste sur la somme des gains (le total
    relu au chargement du jeu donne 1 290 là où les gains mènent à 1 300) : la différence des totaux dirait 390."""
    from emerit.app import views

    events = [
        _ev(24, "07:30:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(24, "07:30:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev(24, "07:30:06", "Powerplay", Power="A. Lavigny-Duval", Rank=100, Merits=1000, TimePledged=1),
        _jump(24, "07:30:10", "Cible LYR", CIBLE, "Li Yong-Rui", "Exploited", event="Location"),
        _merits(24, "08:00:00", 300, 1300),
        _merits(24, "08:00:01", 300, 1300),
        _ev(24, "09:00:00", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev(24, "09:00:01", "Powerplay", Power="A. Lavigny-Duval", Rank=100, Merits=1290, TimePledged=1),
        _merits(24, "09:30:00", 100, 1390),
        _ev(24, "10:00:00", "Shutdown"),
    ]
    from emerit.collector import run_backfill

    write_journal(settings.journal_dir, "Journal.2026-09-24T073000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        data = contribution.load(conn, RULES, power=ALD, faction=None, squad=SQUAD, period="tick", now=NOW, local=UTC)
        merits = contribution.cycle_merits(conn, NOW)
        assert merits == data["totals"]["total_merits"] == 400
        cycle = views.cycle_view(conn, NOW)
        assert cycle["merits"] == merits and cycle["total_merits"] == 1390  # le total reste celui du jeu
    finally:
        conn.close()


# --- le bandeau de contexte, sans Qt -----------------------------------------------------------------------------------


def _context(**system: Any) -> dict[str, Any]:
    base = {"address": 1, "name": "Lumen Vale", "state": "Stronghold", "owner": ALD, "target": None, "focused": False}
    return {
        "cycle": 2960,
        "focus_day": "2026-09-25",
        "power": ALD,
        "journal": {"reading": True, "why": None, "path": "J"},
        "system": {**base, **system},
        "merits": 10641,
    }


def test_the_context_says_whose_system_it_is() -> None:
    view = frame_view.context_view(_context(), NOW, power=ALD, local=PARIS)
    assert view["system"]["text"] == "Lumen Vale · Défendu, ta puissance" and view["system"]["known"]
    assert view["system"]["marks"] == "" and not view["system"]["focused"]
    # l'état dans l'autre client, et ce que vaut le mot affiché (décision 3), sous la première ligne
    assert view["system"]["tip"].splitlines() == [
        "Lumen Vale · Défendu, ta puissance",
        *terms.tip("pp_state", "Stronghold").splitlines(),
        "Clic : l'écran Ici, sur ta position.",
    ]
    assert "client anglais : Stronghold" in view["system"]["tip"]
    other = frame_view.context_view(
        _context(name="Aster 42", state="Exploited", owner="Li Yong-Rui", target="squad", focused=True),
        NOW,
        power=ALD,
        local=PARIS,
    )["system"]
    assert other["text"] == "Aster 42 · Exploité de Li Yong-Rui" and other["marks"] == "★" and other["focused"]
    assert other["tip"].splitlines()[3:5] == [
        "★ Cible d'escadron",
        "⌖ cible Powerplay d'Arissa Lavigny-Duval aujourd'hui",
    ]
    # devant une voyelle, l'élision ; le nom du journal (« A. Lavigny-Duval ») est celui de ta puissance
    assert frame_view.state_text("Fortified", "Aisling Duval", ALD) == "Consolidé d'Aisling Duval"
    assert frame_view.state_text("Fortified", "A. Lavigny-Duval", ALD) == "Consolidé, ta puissance"
    assert frame_view.state_text("Unoccupied", None, ALD) == "Inoccupé"
    perso = frame_view.context_view(_context(state=None, owner=None, target="perso"), NOW, power=ALD)["system"]
    assert perso["text"] == "Lumen Vale" and perso["marks"] == "☆"
    assert perso["tip"].splitlines()[0] == "Lumen Vale · état Powerplay inconnu"


def test_without_a_position_the_context_waits_and_says_why() -> None:
    waiting = frame_view.context_view({"system": None, "journal": None}, NOW, power=ALD)["system"]
    assert waiting["name"] == waiting["text"] == "En attente de ta position" and not waiting["known"]
    assert waiting["tip"].startswith("En attente de ta position : lance Elite Dangerous ou charge ta partie")
    off = {"reading": False, "why": "missing", "path": r"C:\Journaux"}
    missing = frame_view.context_view({"system": None, "journal": off}, NOW, power=ALD)["system"]
    assert missing["name"] == "En attente de ta position"
    assert missing["tip"].startswith(r"Dossier des journaux introuvable (C:\Journaux)")
    assert frame_view.context_view(None, NOW, power=ALD)["system"]["name"] == "En attente de ta position"


def test_the_tick_is_read_on_the_clock_with_both_times() -> None:
    """NOW : vendredi 25/09/2026 12:00 UTC ; le tick suivant est le jeudi 01/10 à 07:00 UTC, 09:00 à Paris."""
    tick = frame_view.context_view(_context(), NOW, power=ALD, local=PARIS)["tick"]
    assert frame_view.tick_moment(NOW) == datetime(2026, 10, 1, 7, 0, tzinfo=UTC)
    assert tick["text"] == "Tick PP dans 5 j 19 h"
    assert tick["tip"].splitlines() == [
        "Prochain tick Powerplay : jeudi 01/10 à 07:00 UTC, soit le 01/10 à 09:00 à ton heure ; il ouvre le cycle 2961.",
        "Clic : la page du tick de l'écran Stratégie (ce qui changerait jeudi au rythme actuel).",
    ]
    soon = frame_view.context_view(_context(), datetime(2026, 10, 1, 6, 15, tzinfo=UTC), power=ALD, local=PARIS)
    assert soon["tick"]["text"] == "Tick PP dans 45 min"


def test_the_merits_are_the_cycle_total_and_say_where_to_read_them() -> None:
    merits = frame_view.context_view(_context(), NOW, power=ALD, local=PARIS)["merits"]
    assert merits["text"] == "10\u202f641 mérites ce cycle"
    assert merits["tip"].splitlines() == [
        "Tes mérites gagnés depuis le tick du jeudi 24/09 à 07:00 UTC, doublons du journal écartés : le chiffre de"
        " l'écran Bilan sur la période « depuis le tick ».",
        "Clic : l'écran Bilan.",
    ]
    for count, text in ((0, "0 mérite ce cycle"), (1, "1 mérite ce cycle"), (2, "2 mérites ce cycle")):
        assert frame_view.context_view({**_context(), "merits": count}, NOW, power=ALD)["merits"]["text"] == text
    # l'écran Bilan sur une autre période : le clic y mène sans la changer, et l'infobulle le dit (décision 7)
    other = frame_view.context_view(_context(), NOW, power=ALD, recap_period="aujourd'hui")["merits"]["tip"]
    assert other.splitlines()[-1] == (
        "Clic : l'écran Bilan. Il garde sa période (aujourd'hui) : choisis « depuis le tick » pour y lire ce chiffre."
    )
    # rien de lu encore, ou un chiffre lu pour le cycle d'avant (le tick vient de passer) : pas de chiffre faux
    assert frame_view.context_view(None, NOW, power=ALD)["merits"]["text"] == "mérites du cycle…"
    after_tick = datetime(2026, 10, 1, 7, 0, 5, tzinfo=UTC)
    assert frame_view.context_view(_context(), after_tick, power=ALD)["merits"]["text"] == "mérites du cycle…"


# --- la recherche globale, sans Qt -------------------------------------------------------------------------------------

NAMES = ["Lumen Vale", "Aster 42", "Aster 42 B", "Col 999 Sector QQ-Q a0-01", "San Baltah’Sine", "Núi Hǎi", "Aspen"]


def test_the_search_ignores_case_and_accents() -> None:
    index = frame_view.SystemIndex(NAMES)
    assert len(index) == 7
    assert frame_view.fold("  NÚI   hǎi ") == "nui hai" and frame_view.fold("San Baltah'sine") == "san baltah'sine"
    assert index.exact("lumen vale") == "Lumen Vale" and index.exact("LUMEN VALE ") == "Lumen Vale"
    assert index.exact("nui hai") == "Núi Hǎi" and index.exact("san baltah'sine") == "San Baltah’Sine"
    assert index.exact("lume") is None and index.exact("") is None
    # ce qui commence ainsi d'abord, puis ce qui le contient
    assert index.matches("as") == ["Aspen", "Aster 42", "Aster 42 B"]
    assert index.matches("42") == ["Aster 42", "Aster 42 B"]
    assert index.matches("sector qq") == ["Col 999 Sector QQ-Q a0-01"]
    assert index.matches("s")[:1] == ["San Baltah’Sine"] and len(index.matches("s", 3)) == 3
    assert index.matches("zzz") == [] and index.matches("") == []
    # le système où tu viens d'arriver s'ajoute sans relire la base, une seule fois
    index.add("Nouveau Monde")
    index.add("Nouveau Monde")
    assert len(index) == 8 and index.exact("nouveau monde") == "Nouveau Monde"


def test_enter_opens_the_exact_name_or_the_only_match_and_says_the_rest_inline() -> None:
    index = frame_view.SystemIndex(NAMES)
    exact = frame_view.search(index, "aster 42")  # le nom exact, pas « … B »
    assert exact == {"name": "Aster 42", "address": None, "message": ""}
    assert frame_view.search(index, "lume")["name"] == "Lumen Vale"  # un seul système correspond
    several = frame_view.search(index, "as")
    assert several["name"] is None and several["several"]
    assert several["message"] == "Plusieurs systèmes correspondent à « as » : précise le nom ou choisis dans la liste."
    unknown = frame_view.search(index, "  Nulle   Part ")
    assert unknown["name"] is None and not unknown["several"]
    assert unknown["message"] == (
        "« Nulle Part » n'est pas un système connu d'Emerit. Vérifie le nom : les systèmes arrivent avec tes sauts et"
        " les collectes."
    )
    # ni commande de terminal, ni renvoi à un outil (G-E-13, DBX-I-01)
    for message in (unknown["message"], several["message"]):
        assert "`" not in message and "emerit " not in message and "Ardent" not in message
    assert frame_view.search(index, "   ") == {"name": None, "address": None, "message": ""}


def test_two_systems_of_the_same_name_stay_two_lines_opened_by_their_address() -> None:
    """Des homonymes (« Sol » : le vrai et une ligne sans données) : la liste les montre tous deux, distingués par leur
    état Powerplay, et chacun s'ouvre par son adresse ; le nom tapé seul ouvre celui dont l'état est connu, puis le
    dernier vu, comme `repo.system_by_name`."""
    rows = [
        ("Sol", 12345, None, None, "2026-09-25T10:14:18Z"),
        ("Sol", 10477373803, "Stronghold", "Jerome Archer", "2026-09-25T12:50:14Z"),
        ("chi Fornacis", 151638754476, None, None, "2026-06-14T18:53:23Z"),
        ("chi Fornacis", 207473329324, None, None, "2026-09-13T18:07:31Z"),
        ("Lumen Vale", 1, "Stronghold", ALD, "2026-09-25T11:00:00Z"),
        ("Lumen Vale", 1, None, None, ""),  # un site importé du même système : une seule ligne
    ]
    index = frame_view.SystemIndex(rows)
    assert len(index) == 5
    assert index.exact_hit("sol") == ("Sol", 10477373803) and index.exact("SOL") == "Sol"
    assert frame_view.search(index, "Sol") == {"name": "Sol", "address": 10477373803, "message": ""}
    # sans état connu, le dernier vu d'abord
    assert index.exact_hit("chi fornacis") == ("chi Fornacis", 207473329324)
    hits = index.hits("sol")
    assert hits == [("Sol", 10477373803), ("Sol", 12345)]
    assert frame_view.suggestion_labels(index, hits, ALD) == [
        "Sol · Défendu de Jerome Archer",
        "Sol · état Powerplay inconnu",
    ]
    # deux homonymes que leur état ne distingue pas : un rang ; un système seul de son nom : son nom seul
    assert frame_view.suggestion_labels(index, index.hits("chi"), ALD) == [
        "chi Fornacis · état Powerplay inconnu",
        "chi Fornacis · état Powerplay inconnu (2)",
    ]
    assert frame_view.suggestion_labels(index, index.hits("lume"), ALD) == ["Lumen Vale"]
    # le système où tu viens d'arriver, par son adresse : un homonyme de plus, pas un doublon
    index.add("Lumen Vale", 1, "Stronghold", ALD)
    assert len(index) == 5
    index.add("Lumen Vale", 99, "Exploited", "Li Yong-Rui")
    assert len(index) == 6 and len(index.hits("lumen vale")) == 2


def test_a_keystroke_costs_a_few_milliseconds_on_a_real_size_list() -> None:
    """Check the responsiveness of a large synthetic search index."""
    import time

    names = [
        f"Col {sector} Sector {a}{b}-{c} d{n}-{m}"
        for sector in (285, 359)
        for a in "ABCDEFGH"
        for b in "ABCDEFG"
        for c in "ABCDEF"
        for n in range(10)
        for m in range(27)
    ]
    index = frame_view.SystemIndex(names)
    assert len(index) > 170_000
    started = time.perf_counter()
    assert len(index.matches("col 999 sector qq")) == 0 and len(index.matches("col 359")) == frame_view.SEARCH_LIMIT
    assert len(index.matches("d9-26")) == frame_view.SEARCH_LIMIT and index.matches("zzzz") == []
    assert (time.perf_counter() - started) < 1.0  # quatre frappes, dont deux balayages complets


# --- la santé et la bannière, sans Qt ----------------------------------------------------------------------------------


def _job(
    name: str,
    *,
    hours: float | None = 6.0,
    ok: float | None = 2.0,
    due: float | None = 4.0,
    network: bool = True,
    status: str | None = "ok",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "name": name,
        "label": name,
        "network": network,
        "enabled": True,
        "running": False,
        "interval_seconds": int(hours * 3600) if hours is not None else None,
        "last_ok_at": (NOW - timedelta(hours=ok)).isoformat() if ok is not None else None,
        "last_status": status,
        "last_summary": "",
        "due_in_seconds": int(due * 3600) if due is not None else None,
        "requested": None,
        "boundary": name == "powerplay",
        **extra,
    }


def _health(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "collecting": True,
        "journal_enabled": True,
        "eddn_enabled": True,
        "offline": False,
        "jobs_enabled": True,
        "journal": {"reading": True, "why": None, "path": r"C:\Journaux"},
        "journal_missing": False,
        "journal_choice": None,
        "other_collector": None,
        "warnings": [],
        "last_journal_at": "2026-09-25T11:57:00Z",
        "retention_ok": True,
        "counters": {
            "journal": {"lines": 12345, "events": 678, "batches": 9},
            "eddn": {"received": 45678, "kept": 1234, "reconnects": 1, "dropped_backpressure": 0},
            "writer": {"applied": 5678, "failures": 0, "backlog": 0},
        },
        "jobs": [_job("markets"), _job("powerplay", hours=12.0, ok=5.0, due=7.0)],
        "tick_settle_hours": 1.0,
        "write_failure": None,
        "writer_stopped": False,
        "update": None,
    }
    return {**base, **over}


def test_the_health_is_green_when_everything_arrives_on_time() -> None:
    view = frame_view.health_view(_health(), NOW)
    assert view["level"] == "ok" and view["running"] == []
    assert view["text"] == "Collecte active · marchés il y a 2 h · Powerplay il y a 5 h"
    assert frame_view.banners(_health()) == []
    tip = view["tip"].splitlines()
    assert tip[0] == "Tout arrive à l'heure." and tip[-1] == "Clic : l'écran Collecte."
    assert "Collecte : journaux du jeu et EDDN" in tip
    assert "Journaux : 12\u202f345 lignes lues, 678 événements retenus · dernier événement il y a 3 min" in tip
    assert "EDDN : 45\u202f678 messages reçus, 1\u202f234 gardés, 1 reconnexions" in tip
    assert "Base : 5\u202f678 écritures appliquées, 0 rejetées, 0 en attente" in tip
    # c'est ici que se lit quand arrivera la prochaine donnée fraîche, puisqu'aucun bouton ne la demande (D168)
    assert "Dernière réussite et prochain passage de chaque tâche :" in tip
    assert "• marchés (Ardent) : il y a 2 h · prochaine collecte dans 4 h" in tip
    assert "• états Powerplay (Spansh) : il y a 5 h · prochaine collecte dans 7 h et 1 h après le tick du jeudi" in tip
    assert any(line.startswith("Aucun bouton ne demande une collecte") for line in tip)
    assert frame_view.next_collections(_health()) == {
        "markets": "prochaine collecte dans 4 h",
        "powerplay": "prochaine collecte dans 7 h",
    }


def test_the_freshness_threshold_is_the_interval_of_the_task_plus_one_retry() -> None:
    """Rien n'est inventé : une source est en retard passé l'intervalle de sa tâche et le délai de reprise après une
    erreur (`jobs.ERROR_RETRY`)."""
    assert frame_view.STALE_GRACE == ERROR_RETRY == timedelta(minutes=30)
    fresh = frame_view.source_state(_job("markets", ok=6.4), NOW)
    assert fresh["threshold_hours"] == 6.5 and not fresh["stale"]
    late = frame_view.source_state(_job("markets", ok=6.6), NOW)
    assert late["stale"] and late["age_hours"] == pytest.approx(6.6)
    assert not frame_view.source_state(_job("derive", hours=None, ok=None), NOW)[
        "stale"
    ]  # sans intervalle : à la demande
    # jamais reçue : en retard seulement si le moteur tourne depuis plus que le seuil (premier lancement, base de
    # départ installée : la première collecte arrive dans la minute)
    never = _job("markets", ok=None)
    started = {"started_at": (NOW - timedelta(minutes=1)).isoformat()}
    assert not frame_view.source_state(never, NOW, started)["stale"]
    assert not frame_view.source_state(never, NOW)["stale"]  # moteur pas encore démarré
    running = {"started_at": (NOW - timedelta(hours=6, minutes=40)).isoformat()}
    assert frame_view.source_state(never, NOW, running)["stale"]


def test_a_collection_made_before_the_tick_is_late_once_the_tick_has_settled() -> None:
    """La limite que la tâche connaît (`Job.boundary` : le tick du jeudi plus une heure) : l'ordonnanceur tient pour à
    refaire une collecte Powerplay finie avant elle ; la santé la dit en retard une fois le délai de reprise passé."""
    tick = datetime(2026, 10, 1, 7, 0, tzinfo=UTC)
    edge = (tick + timedelta(hours=1)).isoformat()
    job = {**_job("powerplay", hours=12.0), "boundary_at": edge}
    job["last_ok_at"] = (tick - timedelta(hours=2)).isoformat()  # collectée avant le tick
    # tick + 1 h 10 : la collecte d'après la limite est en route, pas de retard
    assert not frame_view.source_state(job, tick + timedelta(hours=1, minutes=10))["stale"]
    # tick + 2 h : toujours rien depuis la limite, les états d'avant le tick sont périmés
    after = frame_view.source_state(job, tick + timedelta(hours=2))
    assert after["stale"] and after["before_tick"] and after["age_hours"] == pytest.approx(4.0)
    health = _health(jobs=[_job("markets", ok=1.0), job])
    view = frame_view.health_view(health, tick + timedelta(hours=2))
    assert view["level"] == "warn" and view["text"].endswith("Powerplay il y a 4 h, en retard")
    assert "• états Powerplay (Spansh) : il y a 4 h · en retard (collectée avant le tick du jeudi) ·" in view["tip"]
    # collectée après la limite : à l'heure
    job["last_ok_at"] = (tick + timedelta(hours=1, minutes=5)).isoformat()
    assert not frame_view.source_state(job, tick + timedelta(hours=2))["stale"]


def test_the_health_turns_orange_when_a_source_is_late() -> None:
    late = _health(jobs=[_job("markets", ok=9.0, due=0.0), _job("powerplay", hours=12.0, ok=5.0, due=7.0)])
    view = frame_view.health_view(late, NOW)
    assert view["level"] == "warn"
    assert view["text"] == "Collecte active · marchés il y a 9 h, en retard · Powerplay il y a 5 h"
    tip = view["tip"].splitlines()
    assert tip[0] == "Attention : marchés il y a 9 h, en retard."
    assert "• marchés (Ardent) : il y a 9 h · en retard (seuil : 6 h 30) · prochaine collecte imminente" in tip
    assert frame_view.banners(late) == []  # une source en retard n'est pas un avertissement du moteur
    # jamais collectée : au premier lancement, « à venir » et vert ; passé le seuil sans rien, orange
    first = _health(jobs=[_job("markets", ok=None, due=0.01), _job("powerplay", hours=12.0, ok=None, due=0.01)])
    first["started_at"] = (NOW - timedelta(minutes=1)).isoformat()
    view = frame_view.health_view(first, NOW)
    assert view["level"] == "ok" and view["text"] == "Collecte active · marchés : à venir · Powerplay : à venir"
    assert "• marchés (Ardent) : pas encore · prochaine collecte dans 1 min" in view["tip"]
    assert "en retard" not in view["tip"]
    never = {**first, "started_at": (NOW - timedelta(hours=7)).isoformat()}
    never = frame_view.health_view(never, NOW)
    assert never["level"] == "warn" and never["text"].startswith("Collecte active · marchés : aucune collecte ·")
    # une source dont le dernier essai a échoué, encore dans son seuil : orange, et l'infobulle dit l'erreur
    failed = _health(jobs=[_job("markets", status="erreur", last_summary="URLError: timed out", due=0.4)])
    view = frame_view.health_view(failed, NOW)
    assert view["level"] == "warn" and view["text"] == "Collecte active · marchés il y a 2 h"
    assert "• marchés (Ardent) : il y a 2 h · dernier essai en erreur (URLError: timed out) ·" in view["tip"]
    assert frame_view.banners(failed) == []
    # hors ligne, une tâche désactivée, les tâches coupées : les sources vieillissent par ton choix, ce n'est pas une
    # panne ; le texte le dit, l'infobulle dit pourquoi rien ne viendra
    offline = frame_view.health_view(_health(offline=True, eddn_enabled=False, jobs=[_job("markets", ok=30.0)]), NOW)
    assert offline["level"] == "ok" and offline["text"] == "Hors ligne (journaux seuls) · marchés il y a 30 h, en pause"
    tip = offline["tip"].splitlines()
    assert tip[0] == "Collecte en pause par ton choix : marchés."
    assert "• marchés (Ardent) : il y a 30 h · aucune collecte : mode hors ligne" in tip
    disabled = frame_view.health_view(_health(jobs=[_job("markets", ok=30.0, enabled=False)]), NOW)
    assert disabled["level"] == "ok" and disabled["text"] == "Collecte active · marchés il y a 30 h, en pause"
    assert "• marchés (Ardent) : il y a 30 h · désactivée" in disabled["tip"]
    off = frame_view.health_view(_health(jobs_enabled=False, jobs=[_job("markets", ok=30.0)]), NOW)
    assert off["level"] == "ok" and "marchés il y a 30 h, en pause" in off["text"]
    # la limite du tick ne s'ajoute pas à ce qui ne passera pas
    powerplay = frame_view.health_view(_health(offline=True, jobs=[_job("powerplay", hours=12.0, ok=5.0)]), NOW)
    assert (
        "• états Powerplay (Spansh) : il y a 5 h · aucune collecte : mode hors ligne" in powerplay["tip"].splitlines()
    )
    # une fenêtre qui ne lit pas les journaux n'est pas saine, même sans avertissement
    cut = frame_view.health_view(_health(journal_enabled=False, eddn_enabled=False, collecting=False, jobs=[]), NOW)
    assert cut["level"] == "warn" and cut["text"] == "Collecte coupée"


def test_the_health_turns_red_on_an_engine_warning_and_the_banner_says_it() -> None:
    other = _health(
        journal_enabled=False,
        eddn_enabled=False,
        collecting=False,
        journal={"reading": False, "why": "other", "path": "J"},
        other_collector={"pid": 4242, "role": "collect"},
        warnings=["un autre collecteur tourne (PID 4242, collect) : cette fenêtre n'écoute ni les journaux ni EDDN"],
    )
    view = frame_view.health_view(other, NOW)
    assert view["level"] == "danger" and view["text"].startswith("Un autre Emerit collecte · marchés il y a 2 h")
    # après le deux-points, l'état perd sa majuscule (le texte court, lui, commence par elle)
    assert view["tip"].splitlines()[0] == "Erreur : un autre Emerit collecte."
    banners = frame_view.banners(other)
    assert [banner["key"] for banner in banners] == ["other_collector"] and banners[0]["action"] is None
    assert banners[0]["text"].startswith(
        "Un autre Emerit collecte déjà (processus 4242) : cette fenêtre n'écoute ni les journaux ni EDDN."
    )
    missing = _health(
        journal_enabled=False,
        journal={"reading": False, "why": "missing", "path": r"C:\Journaux"},
        journal_missing=True,
        warnings=[r"dossier des journaux introuvable : C:\Journaux"],
    )
    banners = frame_view.banners(missing)
    assert [banner["key"] for banner in banners] == ["journal_missing"]
    assert banners[0]["text"] == (
        r"Dossier des journaux introuvable (C:\Journaux) : Emerit ne lit ni ta position ni tes gains."
    )
    assert banners[0]["action"] == frame_view.ACTION_JOURNAL and banners[0]["action_label"] == "Choisir le dossier…"
    view = frame_view.health_view(missing, NOW)
    assert view["level"] == "danger" and view["text"].startswith("Journaux introuvables")
    # un dossier choisi : la bannière reste, et dit qu'il sera lu au prochain lancement
    chosen = frame_view.banners({**missing, "journal_choice": r"D:\Jeu\Journaux"})[0]
    assert chosen["key"] == "journal_missing" and r"D:\Jeu\Journaux, sera lu au prochain lancement" in chosen["text"]
    # le dossier revenu pendant la session : il reste à relancer
    back = {**missing, "journal": {"reading": False, "why": "off", "path": r"C:\Journaux"}}
    assert [(b["key"], b["tone"]) for b in frame_view.banners(back)] == [("journal_back", "warn")]
    back_view = frame_view.health_view(back, NOW)
    # la santé dit comme la bannière : il reste à relancer, pas « introuvables »
    assert back_view["level"] == "warn" and back_view["text"].startswith("Relance nécessaire · marchés il y a 2 h")
    # la lecture des journaux coupée exprès (--no-journal) sur un dossier absent : aucun avertissement du moteur,
    # donc ni bannière ni rouge ; la santé dit « Collecte coupée », en orange
    chosen_off = _health(
        journal_enabled=False,
        eddn_enabled=False,
        collecting=False,
        journal={"reading": False, "why": "missing", "path": r"C:\Journaux"},
    )
    assert frame_view.banners(chosen_off) == []
    off_view = frame_view.health_view(chosen_off, NOW)
    assert off_view["level"] == "warn" and off_view["text"].startswith("Collecte coupée ·")


def test_the_health_tooltip_speaks_english_typography_in_english() -> None:
    """Les séparateurs passent par la traduction : « • markets (Ardent): 2 h ago », pas l'espace française avant les
    deux-points."""
    from emerit import i18n

    i18n.install("en")
    try:
        failed = _health(
            jobs=[
                _job("markets", ok=9.0, due=0.0),
                _job("powerplay", hours=12.0, ok=5.0, due=7.0, status="erreur", last_summary="URLError: timed out"),
            ]
        )
        view = frame_view.health_view(failed, NOW)
        tip = view["tip"]
        assert "• markets (Ardent): 9 h ago" in tip and " : " not in tip.replace("URLError: timed out", "")
        assert view["reasons"][1] == "Powerplay: last attempt failed"
        assert tip.splitlines()[0] == "Warning: markets 9 h ago, overdue; Powerplay: last attempt failed."
        other = _health(
            journal_enabled=False,
            eddn_enabled=False,
            collecting=False,
            journal={"reading": False, "why": "other", "path": "J"},
            other_collector={"pid": 4242, "role": "collect"},
            warnings=["un autre collecteur tourne (PID 4242, collect)"],
        )
        view = frame_view.health_view(other, NOW)
        assert view["text"].startswith("Another Emerit is collecting ·")
        assert view["tip"].splitlines()[0] == "Error: another Emerit is collecting."
        assert frame_view._after_colon("EDDN only") == "EDDN only"  # un sigle garde sa majuscule
        # une bannière sans bouton n'a pas de libellé de bouton (gettext rendrait l'en-tête du catalogue pour "")
        assert [(b["key"], b["action_label"]) for b in frame_view.banners(other)] == [("other_collector", "")]
    finally:
        i18n.install("fr")


def test_write_failure_uses_health_while_other_lasting_errors_keep_their_banners() -> None:
    failure = {"label": "cible", "error": "attempt to write a readonly database", "at": "2026-09-25T11:00:00Z"}
    write = frame_view.banners(_health(write_failure=failure))
    assert write == []
    assert frame_view.health_view(_health(write_failure=failure), NOW)["text"].startswith("Écriture impossible")
    stopped = frame_view.banners(_health(writer_stopped=True))
    assert stopped[0]["key"] == "writer" and stopped[0]["action"] == frame_view.ACTION_COLLECT
    # un calcul local en erreur : la bannière, jusqu'à sa prochaine réussite ; elle dit quand il repassera
    broken = _job("candidates", network=False, hours=0.5, status="erreur", last_summary="KeyError: 'x'.", due=0.5)
    job = frame_view.banners(_health(jobs=[_job("markets"), broken]))
    assert [banner["key"] for banner in job] == ["job:candidates"]
    assert job[0]["text"] == (
        "Calcul en erreur, « classement des destinations » : KeyError: 'x'. Nouvel essai dans 30 min."
    )
    assert job[0]["action"] == frame_view.ACTION_COLLECT and job[0]["action_label"] == "Voir la collecte"
    view = frame_view.health_view(_health(jobs=[_job("markets"), broken]), NOW)
    assert view["level"] == "danger" and view["text"] == "Calcul en erreur · marchés il y a 2 h"
    on_demand = frame_view.banners(_health(jobs=[{**broken, "name": "derive", "due_in_seconds": None}]))
    assert on_demand[0]["text"].endswith("Il reprendra à la prochaine demande.")
    again = frame_view.banners(_health(jobs=[{**broken, "running": True}]))
    assert again[0]["text"].endswith("Nouvel essai en cours.")
    solved = frame_view.banners(_health(jobs=[_job("markets"), {**broken, "last_status": "ok"}]))
    assert solved == []
    # un avertissement que le moteur ajouterait un jour sans bannière à lui : dit tel quel
    raw = frame_view.banners(_health(warnings=["disque presque plein"]))
    assert raw[0]["text"] == "Avertissement du moteur : disque presque plein" and raw[0]["tone"] == "danger"


def test_an_update_is_announced_without_alarm() -> None:
    update = _health(update={"version": "9.9.9", "notes": "https://example.invalid/notes"})
    banners = frame_view.banners(update)
    assert [(banner["key"], banner["tone"]) for banner in banners] == [("update", "info")]
    assert banners[0]["text"] == f"Emerit 9.9.9 est disponible (tu as la {__version__})."
    assert banners[0]["action"] == frame_view.ACTION_UPDATE and banners[0]["action_label"] == "Voir la mise à jour"
    assert frame_view.health_view(update, NOW)["level"] == "ok"  # une annonce, pas une alerte
    # les plus graves d'abord
    both = frame_view.banners({**update, "writer_stopped": True})
    assert [banner["key"] for banner in both] == ["writer", "update"]


def test_a_running_task_is_named_in_the_tooltip() -> None:
    running = _health(jobs=[{**_job("markets"), "running": True}, _job("derive", hours=None, network=False, ok=0.1)])
    view = frame_view.health_view(running, NOW)
    assert view["running"] == ["marchés (Ardent)"] and view["level"] == "ok"
    assert "En cours : marchés (Ardent)" in view["tip"].splitlines()
    assert "• marchés (Ardent) : il y a 2 h · en cours" in view["tip"]
    assert "tables dérivées" not in view["tip"]  # une tâche à la demande, au repos, n'a pas de prochain passage


# --- les tâches datent leur dernière réussite --------------------------------------------------------------------------


def test_a_job_keeps_the_date_of_its_last_success() -> None:
    clock = {"now": NOW}
    calls = {"fail": False}

    def work() -> str:
        if calls["fail"]:
            raise RuntimeError("panne")
        return "ok"

    scheduler = Scheduler(clock=lambda: clock["now"])
    stored = NOW - timedelta(hours=3)
    job = scheduler.add(Job("markets", "marchés", work, interval=timedelta(hours=6)), last_finished_at=stored)
    assert job.last_ok_at == stored and job.describe(NOW)["last_ok_at"] == stored.isoformat()
    calls["fail"] = True
    clock["now"] = NOW + timedelta(hours=1)
    assert scheduler.run_job(job) == "erreur"
    assert job.last_finished_at == clock["now"] and job.last_ok_at == stored  # l'échec ne rajeunit pas la source
    calls["fail"] = False
    clock["now"] = NOW + timedelta(hours=2)
    assert scheduler.run_job(job) == "ok" and job.last_ok_at == clock["now"]
    assert job.describe(clock["now"])["boundary"] is False


# --- le dossier des journaux choisi dans la fenêtre --------------------------------------------------------------------


def test_the_chosen_journal_folder_replaces_the_configured_one(settings: Settings, tmp_path: Path) -> None:
    chosen = tmp_path / "ailleurs"
    chosen.mkdir()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    from emerit.storage import schema

    schema.initialize(conn)
    try:
        assert profile.with_journal_dir(settings, conn) is settings  # aucun choix
        repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, str(chosen))
        assert profile.with_journal_dir(settings, conn).journal_dir == chosen
        # un choix devenu invalide ne remplace jamais la configuration
        repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, str(tmp_path / "disparu"))
        assert profile.with_journal_dir(settings, conn) is settings
        repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, str(settings.data_dir.parent))
        assert profile.with_journal_dir(settings, conn) is settings  # il contiendrait le dossier des données
    finally:
        conn.close()
    assert profile.journal_dir_refusal(chosen, settings.data_dir) is None
    assert profile.journal_dir_refusal(tmp_path / "disparu", settings.data_dir) == profile.NOT_A_FOLDER
    assert profile.journal_dir_refusal(settings.data_dir, settings.data_dir) == profile.HOLDS_DATA
    assert profile.journal_dir_refusal(tmp_path, settings.data_dir) == profile.HOLDS_DATA


# --- le moteur : la santé se lit en mémoire, le contexte en base -------------------------------------------------------


@pytest.fixture
def engine(settings: Settings) -> Any:
    """Un moteur démarré sur les journaux de deux jours (`tests.test_contribution`), sans collecte ni tâche lancée :
    l'horloge est fixée au vendredi midi, la position est celle du dernier journal (Cible LYR)."""
    from emerit.app.engine import AppEngine

    _prepare(settings).close()
    quiet = dataclasses.replace(settings, jobs_enabled=False, update_check=False)
    app_engine = AppEngine(quiet, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    app_engine.start()
    yield app_engine
    app_engine.stop()


def test_the_engine_context_reads_the_position_and_the_cycle_merits(engine: Any, settings: Settings) -> None:
    context = engine.context()
    assert context["cycle"] == 2960 and context["focus_day"] == "2026-09-25" and context["power"] == ALD
    assert context["merits"] == 2322 == engine.activity("tick")["totals"]["total_merits"]  # le chiffre du Bilan
    assert context["system"] == {
        "address": CIBLE,
        "name": "Cible LYR",
        "state": "Exploited",
        "owner": "Li Yong-Rui",
        "target": None,
        "focused": False,
    }
    # une cible posée et la cible Powerplay de ta puissance relevée aujourd'hui : les marques du bandeau
    engine.target_system("Cible LYR", "squad", CIBLE)
    engine.set_system_focus(CIBLE, "Cible LYR", True)
    marked = engine.context()["system"]
    assert marked["target"] == "squad" and marked["focused"]
    # chez toi : le nom du journal (« A. Lavigny-Duval ») devient celui de ta puissance
    engine.live.feed_events(
        [{"timestamp": "2026-09-25T11:59:00Z", "event": "Location", "StarSystem": "Maison", "SystemAddress": MAISON}]
    )
    home = engine.context()["system"]
    assert (home["name"], home["state"], home["owner"]) == ("Maison", "Fortified", ALD)
    # la liste de la recherche : chaque système avec son adresse, son état et sa puissance (les homonymes)
    rows = {row[0]: row for row in engine.system_names()}
    assert rows["Cible LYR"][:4] == ("Cible LYR", CIBLE, "Exploited", "Li Yong-Rui")
    assert rows["Maison"][:2] == ("Maison", MAISON)


def test_the_engine_health_never_reads_the_database(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> sqlite3.Connection:
        raise AssertionError("la santé ne lit pas la base")

    monkeypatch.setattr(engine, "_read", forbidden)
    monkeypatch.setattr(engine, "_connection", forbidden)
    health = engine.health()
    assert health["started"] and not health["collecting"] and not health["journal_enabled"]
    assert health["journal"]["why"] == "off" and not health["journal_missing"] and health["warnings"] == []
    names = [job["name"] for job in health["jobs"]]
    assert {"markets", "powerplay", "candidates", "derive"} <= set(names)
    assert health["tick_settle_hours"] == 1.0 and health["write_failure"] is None and not health["writer_stopped"]
    powerplay = next(job for job in health["jobs"] if job["name"] == "powerplay")
    assert powerplay["boundary"] and powerplay["last_ok_at"] is None
    view = frame_view.health_view(health, NOW)
    assert view["level"] == "warn" and view["text"].startswith("Collecte coupée · marchés : aucune collecte")
    assert "aucun passage : tâches automatiques coupées" in view["tip"]


def test_a_failed_window_write_is_kept_until_the_next_success(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))

    def refuse(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("attempt to write a readonly database")

    with pytest.raises(sqlite3.OperationalError):
        engine._write("cible", refuse)
    failure = engine.health()["write_failure"]
    assert failure["label"] == "cible" and "readonly" in failure["error"]
    assert frame_view.banners(engine.health()) == []
    assert frame_view.health_view(engine.health(), NOW)["text"].startswith("Écriture impossible")
    engine.set_ui_state("essai", "1")  # une écriture qui passe : l'erreur est résolue, et le moteur le dit
    assert engine.health()["write_failure"] is None
    assert ("health", {"write": "ok"}) in events and frame_view.banners(engine.health()) == []
    assert not frame_view.health_view(engine.health(), NOW)["text"].startswith("Écriture impossible")


def test_the_engine_remembers_the_chosen_journal_folder(engine: Any, settings: Settings, tmp_path: Path) -> None:
    chosen = tmp_path / "ailleurs"
    chosen.mkdir()
    with pytest.raises(ValueError, match=profile.NOT_A_FOLDER):
        engine.set_journal_dir(tmp_path / "disparu")
    with pytest.raises(ValueError, match=profile.HOLDS_DATA):
        engine.set_journal_dir(settings.data_dir)
    assert engine.journal_choice is None
    assert engine.set_journal_dir(chosen) == chosen and engine.journal_choice == str(chosen)
    conn = db.connect_readonly(settings.db_path)
    try:
        assert profile.stored_journal_dir(conn) == chosen
    finally:
        conn.close()
    # le dossier déjà lu : rien en attente
    engine.set_journal_dir(settings.journal_dir)
    assert engine.journal_choice is None


def test_a_missing_journal_folder_is_a_warning_with_its_remedy(settings: Settings, tmp_path: Path) -> None:
    from emerit.app.engine import AppEngine

    chosen = tmp_path / "ailleurs"
    chosen.mkdir()
    gone = dataclasses.replace(settings, journal_dir=tmp_path / "pas-la", jobs_enabled=False, update_check=False)
    app_engine = AppEngine(gone, enable_journal=True, enable_eddn=False, clock=lambda: NOW)
    app_engine.start()
    try:
        health = app_engine.health()
        assert health["journal_missing"] and health["journal"]["why"] == "missing"
        assert [banner["key"] for banner in frame_view.banners(health)] == ["journal_missing"]
        app_engine.set_journal_dir(chosen)
        assert str(chosen) in frame_view.banners(app_engine.health())[0]["text"]
    finally:
        app_engine.stop()
    # au lancement suivant de la fenêtre (`run_ui`), le dossier choisi est lu, sauf dossier donné sur la ligne de
    # commande (`chosen_journal_dir=False`)
    from emerit.app import qt

    assert qt._with_chosen_journal_dir(gone).journal_dir == chosen
    again = AppEngine(qt._with_chosen_journal_dir(gone), enable_journal=True, enable_eddn=False, clock=lambda: NOW)
    again.start()
    try:
        assert again.enable_journal and again.journal_choice is None and frame_view.banners(again.health()) == []
    finally:
        again.stop()


# --- la fenêtre, hors écran --------------------------------------------------------------------------------------------

pytest.importorskip("PySide6")
NUI = 777


@pytest.fixture
def window(engine: Any, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Any:
    """La fenêtre sur le moteur des deux jours de journaux ; tu es à Cible LYR (Exploité de Li Yong-Rui)."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QMessageBox

    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    conn = db.connect(engine.settings.db_path)
    repo.upsert_system(conn, NUI, "Núi Hǎi", 1.0, 2.0, 3.0, "2026-09-25T10:00:00Z")
    conn.close()

    def modal(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("aucune boîte modale")

    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, modal)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    main = MainWindow(engine, engine.settings, journal_choice_allowed=getattr(request, "param", None))
    main.refresh_context(names=True)
    yield main
    main.timer.stop()
    main.stop_views()
    engine.unsubscribe(main.listener)
    main.quitting = True
    main.close()
    # Closing preserves the window for tray use; fixture ownership ends here.
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("window", [False], indirect=True)
def test_fixed_journal_folder_explains_how_to_change_it_without_opening_a_picker(window, monkeypatch):
    _shown(window)
    engine = window.engine
    missing = {"reading": False, "why": "missing", "path": str(engine.settings.journal_dir)}
    monkeypatch.setattr(engine, "journal_status", lambda: dict(missing))
    engine.journal_missing = True
    engine.journal_choice = "Synthetic saved folder"
    window.refresh_frame()
    entry = window.banner.button("journal_missing")
    assert entry.text() == i18n.tr("Réglages des journaux")
    entry.click()
    assert not window.journal_button.isVisible() and window.journal_label.hasFocus()
    assert "--journal-dir" in window.journal_label.text() and engine.journal_choice not in window.journal_label.text()
    monkeypatch.setattr(window, "_pick_directory", lambda *_args: pytest.fail("The launch option is authoritative"))
    window.choose_journal_dir()
    assert engine.journal_choice == "Synthetic saved folder"


def _shown(window: Any, width: int = 1520, height: int = 793) -> None:
    from PySide6.QtWidgets import QApplication

    window.resize(width, height)
    window.show()
    window.activateWindow()
    QApplication.processEvents()


def _settle(window: Any) -> None:
    """Les événements du moteur arrivent par le pont Qt, puis sont regroupés : on les laisse passer."""
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()
    window.flush_pending()


def _go_to(window: Any, address: int, name: str) -> None:
    """Tu arrives dans un autre système : le suivi en direct le sait, le bandeau le relit."""
    event = {"timestamp": "2026-09-25T11:59:30Z", "event": "Location", "StarSystem": name, "SystemAddress": address}
    window.engine.live.feed_events([event])
    window.refresh_context()


def test_the_frame_sits_around_the_tabs(window: Any) -> None:
    """Cinq étages : le bandeau de contexte, la barre de navigation (lot B, tranche 1), la bannière (masquée sans
    objet), les écrans (la barre d'onglets cachée), et la barre d'état dont les messages passagers gardent la gauche et
    la santé la droite."""
    from PySide6.QtCore import QPoint

    _shown(window)
    bar, nav, tabs = window.context_bar, window.nav, window.tabs
    assert bar.mapTo(window, QPoint(0, 0)).y() == 0
    assert nav.mapTo(window, QPoint(0, 0)).y() == bar.height()
    assert tabs.tabBar().isHidden()  # la barre de navigation la remplace
    # la bannière, sans objet, ne prend aucune place
    assert tabs.mapTo(window, QPoint(0, 0)).y() == bar.height() + nav.height()
    assert window.banner.isHidden() and window.banner.texts() == []
    assert window.health.parentWidget() is window.statusBar() and not window.health.isHidden()
    window.statusBar().showMessage("journaux : lot de 3 événement(s)", 5000)
    assert window.statusBar().currentMessage() == "journaux : lot de 3 événement(s)"
    # à droite de la barre, contre la poignée de redimensionnement (la largeur du texte dépend de la police)
    assert window.health.geometry().right() > window.statusBar().width() - 60


def test_each_element_of_the_context_bar_opens_its_screen(window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window)
    bar = window.context_bar
    assert bar.system_text() == "Cible LYR · Exploité de Li Yong-Rui"
    assert bar.tick.text() == "Tick PP dans 5 j 19 h" and "jeudi 01/10 à 07:00 UTC" in bar.tick.toolTip()
    assert bar.merits.text() == "2\u202f322 mérites ce cycle"
    # les mérites : l'écran Bilan, qui dit le même chiffre sur « depuis le tick »
    bar.merits.click()
    assert window.tabs.currentWidget() is window.squad_page
    window.squad_page.refresh(force=True)
    assert window.squad_page.period() == "tick"
    assert bar.merits.text() == window.squad_page.card_merits.value_text() + " mérites ce cycle"
    # le Bilan sur une autre période : le clic ne la change pas, l'infobulle dit où lire le chiffre
    window.squad_page.set_period("today")
    window.refresh_frame()
    assert "Il garde sa période (aujourd'hui)" in bar.merits.toolTip()
    bar.merits.click()
    assert window.squad_page.period() == "today"
    # le tick : la page « Au tick » de l'écran Stratégie
    bar.tick.click()
    page = window.strategy_page
    assert window.tabs.currentWidget() is page and page.current_key() == "tick" and page.table_kind == "tick"
    # le système : l'écran Ici, qui suit ta position, d'un vrai clic (même après une fiche consultée)
    window.open_system(MAISON, "Maison")
    window.tabs.setCurrentWidget(window.settings_page)
    QTest.mouseClick(bar.system, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.guide_page and window.here.follow_current
    assert window.here.guide_address == CIBLE and window.here.here_name.text() == "Cible LYR"
    # au clavier aussi
    window.tabs.setCurrentWidget(window.settings_page)
    QTest.keyClick(bar.system, Qt.Key.Key_Return)
    assert window.tabs.currentWidget() is window.guide_page


def test_opening_a_system_from_the_search_computes_its_sheet_once(window: Any, monkeypatch) -> None:
    """Opening a selected system should calculate its sheet once."""
    _shown(window)
    asked: list[Any] = []
    refresh = window.consulted.refresh_guide
    monkeypatch.setattr(
        window.consulted,
        "refresh_guide",
        lambda *args, **kwargs: (asked.append(window.consulted.followed), refresh())[1],
    )
    window.open_searched_system("Maison")
    assert asked == [(MAISON, "Maison")]
    assert window.consulted.followed == (MAISON, "Maison") and window.here.follow_current


def test_the_marks_of_the_current_system_follow_the_targets_and_the_power_target(window: Any) -> None:
    bar = window.context_bar
    assert bar.system_marks.isHidden() and bar.focus_mark.isHidden()
    window.engine.target_system("Cible LYR", "squad", CIBLE)  # l'événement du moteur fait relire le bandeau
    _settle(window)
    assert bar.system_marks.text() == "★" and not bar.system_marks.isHidden()
    assert "★ Cible d'escadron" in bar.system.toolTip()
    window.engine.target_system("Cible LYR", "perso", CIBLE)
    _settle(window)
    assert bar.system_marks.text() == "☆"
    window.engine.set_system_focus(CIBLE, "Cible LYR", True)
    _settle(window)
    assert not bar.focus_mark.isHidden()
    assert "⌖ cible Powerplay d'Arissa Lavigny-Duval aujourd'hui" in bar.system.toolTip()
    # le lendemain (jour du jeu), la cible d'hier ne vaut plus, avant même la relecture
    tomorrow = NOW + timedelta(days=1)
    window.engine.clock = lambda: tomorrow
    window._show_context()
    assert bar.focus_mark.isHidden()


def test_the_bar_keeps_its_height_whatever_the_system_name(window: Any) -> None:
    """Contradiction 20 du contrôle : à largeur égale, le bandeau ne change pas de hauteur d'un saut à l'autre ; un
    nom long se coupe, entier dans l'infobulle. Sans système : « En attente de ta position », même hauteur."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

    from emerit.app import frame_qt

    bar = window.context_bar
    long = "Col 999 Sector QQ-Q a0-01 Prolongé Jusqu'au Bout De La Largeur Disponible Et Bien Au-Delà Encore"
    system = {"address": 5, "state": "Exploited", "owner": "Li Yong-Rui", "target": "squad", "focused": True}
    heights: dict[int, set[int]] = {}
    tops: dict[int, set[int]] = {}
    lines: dict[int, set[int]] = {}
    for width in (1920, 1520):  # la police des essais ne laisse pas la fenêtre descendre à 944 : vu plus bas, seul
        _shown(window, width)
        assert window.width() == width
        for name in ("Sol", "Lumen Vale", long, None):
            context = dict(window._context)
            context["system"] = {**system, "name": name} if name else None
            window._context = context
            window._show_context()
            QApplication.processEvents()
            heights.setdefault(width, set()).add(bar.height())
            tops.setdefault(width, set()).add(window.tabs.mapTo(window, QPoint(0, 0)).y())
            lines.setdefault(width, set()).add(1 if bar.search.y() < bar.left.geometry().bottom() else 2)
            assert bar.search.geometry().right() <= bar.width() and bar.left.geometry().right() <= bar.width()
            if name is None:
                assert bar.system_text() == "En attente de ta position" and bar.position_mark.isHidden()
                assert bar.system.toolTip().endswith("Clic : l'écran Ici, sur ta position.")
            elif name == long:
                # entier ou coupé selon la police (celle des essais n'est pas celle de l'application) : le texte
                # reste entier et l'infobulle le dit ; la coupure se vérifie plus bas, aux largeurs étroites
                assert bar.system_name.text() == long
                assert bar.system.toolTip().startswith(long + " · Exploité de Li Yong-Rui")
            else:
                assert bar.system_name.text() == name and not bar.position_mark.isHidden()
    assert all(len(found) == 1 for found in heights.values()), heights
    assert all(len(found) == 1 for found in tops.values()), tops
    assert lines == {1920: {1}, 1520: {1}} and heights[1920] == heights[1520]
    # le bandeau seul : une ligne dès 908 px (une moitié d'écran de 1920 en fait 944) ; le seuil ne dépend que de
    # constantes (la largeur nominale du bloc de gauche, celle du champ), pas du nom du système ni de ce que disent le
    # tick et les mérites. Plus étroit, la recherche passe dessous : deux lignes au plus, la même hauteur pour tous
    assert frame_qt.CONTEXT_LEFT_WIDTH + frame_qt.SEARCH_WIDTH + 28 <= 944
    holder = QWidget()
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    alone = frame_qt.ContextBar()
    column.addWidget(alone)
    column.addStretch(1)
    found: dict[int, set[tuple[int, int]]] = {}
    for width in (944, 908, 907, 900, 700):
        holder.resize(width, 200)
        holder.show()
        for name in ("Sol", long, None):
            context = {**window._context, "system": {**system, "name": name} if name else None}
            alone.show_context(frame_view.context_view(context, NOW, power=ALD))
            QApplication.processEvents()
            rows = 1 if alone.search.y() < alone.left.geometry().bottom() else 2
            found.setdefault(width, set()).add((rows, alone.height()))
            if name == long and width in (944, 700):
                # un nom long se coupe par « … », quelle que soit la police : le texte entier reste dans l'infobulle
                assert alone.system_name.is_elided() and alone.system_name.text() == long
                assert alone.system.toolTip().startswith(long)
    holder.close()
    assert all(len(states) == 1 for states in found.values()), found
    shape = {width: next(iter(states)) for width, states in found.items()}
    assert [shape[width][0] for width in (944, 908, 907, 900, 700)] == [1, 1, 2, 2, 2]
    assert shape[944][1] == shape[908][1] == min(heights[1520])  # la hauteur du bandeau de la fenêtre
    assert shape[907][1] == shape[900][1] == shape[700][1] < 2 * shape[944][1] + 4  # deux lignes, pas trois


def test_the_search_completes_and_opens_the_consulted_system(window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window)
    _go_to(window, MAISON, "Maison")
    bar = window.context_bar
    assert len(bar.index) >= 6 and bar.search.placeholderText() == "Chercher un système…  Ctrl+K"
    window.tabs.setCurrentWidget(window.candidates_page)
    bar.focus_search()
    # la complétion, sans égard à la casse ni aux accents : ce qui commence ainsi, puis ce qui le contient
    QTest.keyClicks(bar.search, "NUI")
    assert bar.suggestions() == ["Núi Hǎi"]
    bar.search.clear()
    QTest.keyClicks(bar.search, "l")
    popup = bar.completer.popup()
    assert bar.suggestions() == ["Lyre Ailleurs", "Cible LYR", "Oubliée"]
    # la première ligne est surlignée : c'est elle qu'Entrée ouvrira
    assert popup.isVisible() and popup.currentIndex().row() == 0
    assert [index.row() for index in popup.selectionModel().selectedIndexes()] == [0]
    # un nom en minuscules, Entrée : la ligne surlignée s'ouvre dans l'écran Ici, en système consulté
    bar.search.clear()
    QTest.keyClicks(bar.search, "cible lyr")
    assert bar.suggestions() == ["Cible LYR"]
    QTest.keyClick(popup, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.consulted and window.consulted.guide_address == CIBLE
    assert window.consulted.followed == (CIBLE, "Cible LYR") and window.here.follow_current
    assert bar.search.text() == "" and bar.message() == ""
    # le moyen de revenir à ta position : l'en-tête le dit, le bouton y ramène
    assert (
        not window.consulted.here_consulted.isHidden()
        and window.consulted.here_consulted.text() == "Tu consultes Cible LYR · tu es à Maison"
    )
    assert not window.consulted.here_back.isHidden() and window.consulted.here_back.text() == "Revenir à ma position"
    window.consulted.here_back.click()
    # Ici, qui suit toujours ta position : ni bande ni retour
    assert window.tabs.currentWidget() is window.here and window.here.guide_address == MAISON
    assert window.here.here_consulted.isHidden() and window.here.here_back.isHidden()
    # sans accents, depuis un autre écran : le système accentué s'ouvre
    window.tabs.setCurrentWidget(window.rules_page)
    QTest.keyClicks(bar.search, "nui hai")
    QTest.keyClick(popup, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.consulted and window.consulted.guide_address == NUI
    # une autre ligne de la liste, aux flèches
    window.show_here_followed()
    QTest.keyClicks(bar.search, "ly")
    assert popup.isVisible() and bar.suggestions() == ["Lyre Ailleurs", "Cible LYR"]
    QTest.keyClick(popup, Qt.Key.Key_Down)
    assert popup.currentIndex().row() == 1
    QTest.keyClick(popup, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert window.consulted.followed == (CIBLE, "Cible LYR") and bar.search.text() == "" and not popup.isVisible()
    # la liste fermée (Échap) : Entrée ouvre ce qui est saisi, le nom exact ou le seul qui corresponde
    window.show_here_followed()
    QTest.keyClicks(bar.search, "lyre ail")
    QTest.keyClick(popup, Qt.Key.Key_Escape)
    assert not popup.isVisible() and bar.search.text() == "lyre ail"
    QTest.keyClick(bar.search, Qt.Key.Key_Return)
    assert window.consulted.followed is not None and window.consulted.followed[1] == "Lyre Ailleurs"


def test_an_unknown_name_is_said_inline_without_a_dialog(window: Any) -> None:
    """G-E-13, DBX-I-01 : plus de boîte « Système inconnu » ni de renvoi à une commande ; un message sous le champ, en
    couleur d'avertissement, qui ne change pas la hauteur du bandeau et s'efface à la frappe suivante."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from emerit.app import theme

    _shown(window)
    bar = window.context_bar
    height, screen = bar.height(), window.tabs.currentWidget()
    bar.focus_search()
    QTest.keyClicks(bar.search, "Nulle Part")
    QTest.keyClick(bar.search, Qt.Key.Key_Return)  # la fixture refuse toute boîte modale
    assert bar.message().startswith("« Nulle Part » n'est pas un système connu d'Emerit.")
    assert "`" not in bar.message() and "emerit " not in bar.message()
    note = bar.note
    assert note is not None and not note.isHidden() and theme.color("warn") in note.styleSheet()
    assert bar.height() == height and window.tabs.currentWidget() is screen and bar.search.text() == "Nulle Part"
    assert note.geometry().top() >= bar.geometry().bottom() - 2  # sous le champ, pas dans le bandeau
    QTest.keyClicks(bar.search, "x")
    assert bar.message() == "" and note.isHidden()
    # la liste fermée et plusieurs systèmes : rien ne s'ouvre au hasard, la liste revient pour y choisir
    bar.search.clear()
    QTest.keyClicks(bar.search, "l")
    popup = bar.completer.popup()
    QTest.keyClick(popup, Qt.Key.Key_Escape)
    assert not popup.isVisible()
    QTest.keyClick(bar.search, Qt.Key.Key_Return)
    assert popup.isVisible() and popup.currentIndex().row() == 0 and bar.message() == ""
    assert window.tabs.currentWidget() is screen and bar.search.text() == "l"
    QTest.keyClick(popup, Qt.Key.Key_Escape)
    QTest.keyClick(bar.search, Qt.Key.Key_Down)  # flèche bas, liste fermée : elle revient aussi
    assert popup.isVisible() and bar.suggestions() == ["Lyre Ailleurs", "Cible LYR", "Oubliée"]
    QTest.keyClick(popup, Qt.Key.Key_Escape)
    # un nom inconnu suivi d'Échap : le message s'efface
    bar.search.clear()
    QTest.keyClicks(bar.search, "zzz")
    QTest.keyClick(bar.search, Qt.Key.Key_Return)
    assert bar.message().startswith("« zzz » n'est pas un système connu")
    QTest.keyClick(bar.search, Qt.Key.Key_Escape)
    assert bar.message() == ""
    # un système arrivé en base depuis la dernière lecture de la liste se résout quand même
    conn = db.connect(window.engine.settings.db_path)
    repo.upsert_system(conn, 888, "Tout Neuf", 1.0, 2.0, 3.0, "2026-09-25T11:00:00Z")
    conn.close()
    assert bar.index.exact("tout neuf") is None
    window.open_searched_system("tout neuf")
    assert window.consulted.guide_address == 888 and bar.message() == ""
    # vide : rien
    window.open_searched_system("   ")
    assert window.consulted.guide_address == 888 and bar.message() == ""


def test_ctrl_k_reaches_the_search_from_any_screen_and_ctrl_f_stays_the_table_search(window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _shown(window)
    bar = window.context_bar
    find, jump = QKeySequence(QKeySequence.StandardKey.Find), QKeySequence("Ctrl+K")
    assert window.global_search_shortcut.key() == jump and window.search_shortcut.key() == find and find != jump
    keys = [shortcut.key() for shortcut in window.findChildren(QShortcut)]
    assert keys.count(jump) == 1 and keys.count(find) == 1  # chacun son raccourci, aucun conflit
    for page in (window.guide_page, window.strategy_page, window.squad_page, window.settings_page):
        window.tabs.setCurrentWidget(page)
        window.setFocus()
        assert window.global_search_shortcut.isEnabled() and not window.search_shortcut.isEnabled()
        QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        assert QApplication.focusWidget() is bar.search
        assert window.tabs.currentWidget() is page  # le raccourci ne change pas d'écran
    # sur l'écran Destinations : Ctrl+F reste la recherche de la table, Ctrl+K celle du bandeau
    window.tabs.setCurrentWidget(window.candidates_page)
    assert window.search_shortcut.isEnabled()
    QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    assert QApplication.focusWidget() is window.search_filter
    QTest.keyClick(window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    assert QApplication.focusWidget() is bar.search
    # la recherche de la table filtre sans ouvrir de fiche ; celle du bandeau n'y touche pas
    QTest.keyClicks(bar.search, "maison")
    assert window.search_filter.text() == ""


def test_the_here_screen_has_no_search_of_its_own(window: Any) -> None:
    """System search belongs to the context bar, not the Here screen.

    Ground inputs, the market filter, the BGS state filter and influence bounds
    remain local inputs; none adds another system-search control.
    """
    from PySide6.QtGui import QValidator
    from PySide6.QtWidgets import QAbstractButton, QApplication, QLineEdit

    _shown(window)
    assert not hasattr(window, "guide_search") and not hasattr(window, "guide_open_button")
    ground = window.here.ground_panel
    fields = window.guide_page.findChildren(QLineEdit)
    markets_filter = window.here.markets_panel.tools.filter_edit
    goals = window.here.powerplay_panel.bgs_goal_panel
    goal_fields = {goals.search, goals.lower, goals.upper}
    assert set(goals.findChildren(QLineEdit)) == goal_fields
    assert goals.catalogue_box.isAncestorOf(goals.search)
    assert all(goals.editor.isAncestorOf(field) for field in (goals.lower, goals.upper))
    assert goal_fields <= set(fields)
    radius = window.here.rare_sellers.radius
    radius_edit = radius.findChild(QLineEdit)
    assert radius_edit is not None and radius_edit.parentWidget() is radius
    assert radius.findChildren(QLineEdit) == [radius_edit] and radius_edit in fields
    assert (radius.minimum(), radius.maximum()) == (1, 100_000)
    validator = radius_edit.validator()
    assert validator is not None
    assert validator.validate("50", 0)[0] == QValidator.State.Acceptable
    assert validator.validate("system name", 0)[0] == QValidator.State.Invalid
    assert fields and all(
        ground.isAncestorOf(field) or field is markets_filter or field in goal_fields or field is radius_edit
        for field in fields
    )
    texts = [child.text() for child in window.guide_page.findChildren(QAbstractButton) if child.text()]
    assert "Ouvrir la fiche" not in texts and "Suivre le système courant" not in texts  # Ici suit toujours
    assert "Épingler" in texts and "Garder cette fiche" not in texts  # D221 : « Épingler » sur toute fiche
    # « Chercher un système » de l'écran vide : la recherche du bandeau
    window.here.here_empty.search_button.click()
    QApplication.processEvents()
    assert QApplication.focusWidget() is window.context_bar.search


def test_each_warning_has_its_banner_and_its_button(
    window: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from PySide6.QtWidgets import QAbstractButton, QApplication

    from emerit import update
    from emerit.app import frame_qt, theme

    _shown(window)
    engine, banner = window.engine, window.banner
    assert banner.isHidden()
    # 1. dossier des journaux introuvable : « Choisir le dossier… » ouvre le réglage correspondant
    journal_path = str(engine.settings.journal_dir)
    missing = {"reading": False, "why": "missing", "path": journal_path}
    monkeypatch.setattr(engine, "journal_status", lambda: dict(missing))
    engine.warnings, engine.journal_missing = [f"dossier des journaux introuvable : {journal_path}"], True
    window.refresh_frame()
    assert not banner.isHidden() and len(banner.rows) == 1
    assert banner.texts() == [
        f"Dossier des journaux introuvable ({journal_path}) : Emerit ne lit ni ta position ni tes gains."
    ]
    assert banner.rows[0].property("tone") == "danger" and theme.color("danger") in banner.rows[0].styleSheet()
    assert frame_qt.tint("danger") in banner.rows[0].styleSheet()
    # persistante jusqu'à résolution : aucune croix, le seul bouton est celui du remède
    assert [button.text() for button in banner.findChildren(QAbstractButton)] == ["Choisir le dossier…"]
    banner.button("journal_missing").click()
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.settings_page
    assert QApplication.focusWidget() is window.journal_button
    assert window.journal_label.text() == f"Dossier actuel des journaux : {journal_path}"
    assert window.journal_status_text.text() == "Dossier des journaux introuvable"
    # le choix : refusé s'il contient les données d'Emerit, sinon mémorisé et lu au prochain lancement
    picked = [str(engine.settings.data_dir), ""]
    monkeypatch.setattr(window, "_pick_directory", lambda _start: picked[0])
    window.journal_button.click()
    assert "contient le dossier des données d'Emerit" in window.journal_label.text() and engine.journal_choice is None
    chosen = tmp_path / "ailleurs"
    chosen.mkdir()
    picked[0] = str(chosen)
    window.journal_button.click()
    assert engine.journal_choice == str(chosen)
    assert f"Dossier choisi : {chosen}. Il sera lu au prochain lancement d'Emerit." in window.journal_label.text()
    assert banner.texts()[0].endswith(f"Le dossier que tu as choisi, {chosen}, sera lu au prochain lancement d'Emerit.")
    picked[0] = ""  # dialogue annulé : rien ne change
    window.journal_button.click()
    assert engine.journal_choice == str(chosen)
    # 2. un autre Emerit collecte déjà : pas de bouton, la phrase dit quoi faire
    monkeypatch.setattr(engine, "journal_status", lambda: {"reading": False, "why": "other", "path": journal_path})
    engine.journal_missing, engine.journal_choice = False, None
    engine.other_collector = {"pid": 4242, "role": "collect"}
    engine.warnings = [
        "un autre collecteur tourne (PID 4242, collect) : cette fenêtre n'écoute ni les journaux ni EDDN"
    ]
    window.refresh_frame()
    assert len(banner.rows) == 1 and banner.texts()[0].startswith("Un autre Emerit collecte déjà (processus 4242)")
    assert "cette fenêtre n'écoute ni les journaux ni EDDN" in banner.texts()[0]
    assert banner.findChildren(QAbstractButton) == []
    # 3. une erreur durable de calcul : « Voir la collecte »
    engine.other_collector, engine.warnings = None, []
    monkeypatch.setattr(engine, "journal_status", lambda: {"reading": True, "why": None, "path": journal_path})
    job = engine.scheduler.get("candidates")
    job.last_status, job.last_summary = "erreur", "KeyError: 'x'"
    window.refresh_frame()
    assert banner.texts()[0].startswith("Calcul en erreur, « classement des destinations » : KeyError: 'x'.")
    window.tabs.setCurrentWidget(window.guide_page)
    banner.button("job:candidates").click()
    assert window.tabs.currentWidget() is window.activity_page
    job.last_status = "ok"  # résolue : la bannière s'efface seule
    window.refresh_frame()
    assert banner.isHidden()
    # 4. une écriture refusée : tenue jusqu'à la prochaine écriture réussie
    engine.write_failure = {"label": "cible", "error": "readonly", "at": "2026-09-25T11:00:00Z"}
    window.on_engine_event("write_error", {"label": "cible", "error": "readonly"})
    assert banner.isHidden() and window.health.text.text().startswith("Écriture impossible")
    assert "readonly" not in window.statusBar().currentMessage()
    engine.set_ui_state("essai", "2")  # Success clears the persistent health failure without waiting for a tick.
    QApplication.processEvents()
    assert banner.isHidden()
    assert not window.health.text.text().startswith("Écriture impossible")
    # 5. une mise à jour annoncée : un ton d'information, et le bouton mène au réglage
    engine.available_update = update.Release(
        "9.9.9", "https://example.invalid/Emerit-Setup.exe", "0" * 64, None, "", ""
    )
    window.on_engine_event("update", {"version": "9.9.9", "notes": ""})
    assert banner.texts() == [f"Emerit 9.9.9 est disponible (tu as la {__version__})."]
    assert banner.rows[0].property("tone") == "info"
    window.tabs.setCurrentWidget(window.guide_page)
    banner.button("update").click()
    assert window.tabs.currentWidget() is window.settings_page


def test_the_health_is_green_orange_or_red_and_opens_the_collection_screen(window: Any) -> None:
    from types import SimpleNamespace

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app import theme

    _shown(window)
    engine, health = window.engine, window.health
    # à l'état de la fixture (rien ne collecte, aucune tâche passée) : orange, et le texte dit pourquoi
    assert health.level == "warn" and health.text.text().startswith("Collecte coupée · marchés : aucune collecte")
    assert theme.color("warn") in health.dot.styleSheet() and health.progress.isHidden()
    # tout arrive à l'heure : vert
    engine.collecting = engine.enable_journal = engine.enable_eddn = True
    engine.tailer = SimpleNamespace(lines_total=12345, events_total=678)
    engine.listener = SimpleNamespace(received=45678, kept=1234, reconnects=0, dropped_backpressure=0)
    engine.settings = dataclasses.replace(engine.settings, jobs_enabled=True)
    ages = {"markets": 2.0, "powerplay": 5.0, "sites": 30.0, "enrich": 0.3, "history": 4.0}
    for name, hours in ages.items():
        job = engine.scheduler.get(name)
        job.last_ok_at = job.last_finished_at = NOW - timedelta(hours=hours)
        job.last_status = "ok"
        job.due_at = job.last_ok_at + job.interval
    try:
        window.refresh_frame()
        assert health.level == "ok" and theme.color("ok") in health.dot.styleSheet()
        assert health.text.text() == "Collecte active · marchés il y a 2 h · Powerplay il y a 5 h"
        tip = health.toolTip()
        assert tip.startswith("Tout arrive à l'heure.\nCollecte : journaux du jeu et EDDN")
        assert "Journaux : 12\u202f345 lignes lues, 678 événements retenus" in tip and "EDDN : 45\u202f678" in tip
        # la prochaine collecte prévue de chaque tâche : celles des intervalles de `app/jobs.py`
        assert "• marchés (Ardent) : il y a 2 h · prochaine collecte dans 4 h" in tip
        assert "• états Powerplay (Spansh) : il y a 5 h · prochaine collecte dans 7 h et 1 h après le tick" in tip
        assert tip.endswith("Clic : l'écran Collecte.")
        # une source passé son seuil (l'intervalle de sa tâche, six heures, et une reprise) : orange
        markets = engine.scheduler.get("markets")
        markets.last_ok_at = NOW - timedelta(hours=6, minutes=40)
        window.refresh_frame()
        assert health.level == "warn" and theme.color("warn") in health.dot.styleSheet()
        assert health.text.text() == "Collecte active · marchés il y a 7 h, en retard · Powerplay il y a 5 h"
        assert "en retard (seuil : 6 h 30)" in health.toolTip()
        markets.last_ok_at = NOW - timedelta(hours=2)
        # une tâche en cours : la petite barre de progression, indéterminée
        markets.running = True
        window.on_engine_event("job", {"name": "markets", "label": "marchés Ardent", "running": True})
        assert not health.progress.isHidden() and health.progress.maximum() == 0 and health.progress.width() == 80
        assert "En cours : marchés (Ardent)" in health.toolTip() and health.level == "ok"
        markets.running = False
        window.on_engine_event("job", {"name": "markets", "label": "marchés Ardent", "running": False, "status": "ok"})
        assert health.progress.isHidden()
        # un avertissement du moteur : rouge, et la bannière le tient
        engine.warnings = ["disque presque plein"]
        window.refresh_frame()
        assert health.level == "danger" and theme.color("danger") in health.dot.styleSheet()
        assert health.text.text().startswith("Avertissement du moteur · marchés il y a 2 h")
        assert window.banner.texts() == ["Avertissement du moteur : disque presque plein"]
        engine.warnings = []
        # le clic : l'écran Collecte
        window.tabs.setCurrentWidget(window.guide_page)
        QTest.mouseClick(health, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert window.tabs.currentWidget() is window.activity_page
    finally:
        engine.tailer = engine.listener = None
        engine.collecting = engine.enable_journal = engine.enable_eddn = False


def test_the_clock_never_reads_the_database_for_the_frame(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Risque 3 du contrôle : à l'horloge, le bandeau et la santé redisent ce qui est en mémoire ; la base n'est relue
    que par un lot de journaux, une tâche, une cible, ou quand l'horloge passe le tick ou le jour du jeu, une fois."""
    engine = window.engine
    window.tabs.setCurrentWidget(window.settings_page)  # un écran qui ne calcule rien à l'horloge
    reads: list[str] = []
    contexts: list[str] = []
    original_read, original_context = engine._read, engine.context

    def read() -> sqlite3.Connection:
        reads.append("read")
        return original_read()

    def context() -> dict[str, Any]:
        contexts.append("context")
        return original_context()

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_read", read)
        patch.setattr(engine, "context", context)
        patch.setattr(contribution, "merits_between", lambda *_a, **_k: pytest.fail("mérites relus à l'horloge"))
        for minutes in range(1, 40):
            moment = NOW + timedelta(minutes=minutes)
            engine.clock = lambda moment=moment: moment
            window.refresh_periodic()
        assert reads == [] and contexts == []
        assert window.context_bar.tick.text() == "Tick PP dans 5 j 18 h"  # le tick, lui, suit l'horloge
        assert window.frame_refresh_ms < 50.0
    # l'horloge passe le jour du jeu, puis le tick : une relecture par limite, pas une par passage
    monkeypatch.setattr(engine, "context", context)
    for moment in (datetime(2026, 9, 26, 0, 0, 5, tzinfo=UTC), datetime(2026, 9, 26, 0, 0, 10, tzinfo=UTC)):
        engine.clock = lambda moment=moment: moment
        window.refresh_periodic()
    assert contexts == ["context"]
    after_tick = datetime(2026, 10, 1, 7, 0, 5, tzinfo=UTC)
    engine.clock = lambda: after_tick
    window.refresh_periodic()
    window.refresh_periodic()
    assert contexts == ["context", "context"]
    assert window.context_bar.merits.text() == "0 mérite ce cycle"  # le nouveau cycle repart de zéro
    # un lot de journaux, lui, fait relire le bandeau (regroupé avec le reste)
    contexts.clear()
    window.on_engine_event("journal", {"rows": 3})
    window.flush_pending()
    assert contexts == ["context"]


def test_the_window_reads_the_chosen_journal_folder_unless_one_is_given_on_the_command_line(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le dossier choisi dans Réglages est lu au lancement suivant de la fenêtre (`run_ui`) ; un dossier donné sur
    la ligne de commande (`chosen_journal_dir=False`) l'emporte."""
    from emerit.app import qt
    from tests.conftest import sample_events

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    chosen = tmp_path / "ailleurs"
    chosen.mkdir()
    write_journal(chosen, "Journal.2026-09-14T175900.01.log", sample_events())
    gone = dataclasses.replace(settings, journal_dir=tmp_path / "pas-la", update_check=False)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    from emerit.storage import schema

    schema.initialize(conn)
    repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, str(chosen))
    conn.close()

    def events() -> int:
        conn = db.connect_readonly(settings.db_path)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0])
        finally:
            conn.close()

    assert qt.run_ui(gone, enable_eddn=False, smoke=1.5, chosen_journal_dir=False) == 0
    assert events() == 0  # le dossier de la ligne de commande, introuvable : rien n'est lu
    assert qt.run_ui(gone, enable_eddn=False, smoke=2.5) == 0
    assert events() > 0  # le dossier choisi dans la fenêtre


def test_the_opening_screen_and_the_geometry_still_work_under_the_frame(window: Any) -> None:
    """Décision 14 et D181 : le cadre commun ne change ni l'écran d'ouverture, ni la géométrie mémorisée."""
    window.start_opening()
    try:
        assert window.tabs.currentWidget() is window.strategy_page  # aucune session en cours : Stratégie
    finally:
        window._close_opening()
    window.start_opening(first_launch=True)
    assert window.tabs.currentWidget() is window.guide_page
    assert window.centralWidget() is not window.tabs and window.tabs.parentWidget() is window.centralWidget()
    _shown(window, 1500, 800)
    window.save_window_state()
    assert window.engine.ui_state("window_geometry")
    window.resize(1000, 700)
    window.restore_window_state()  # bornée à l'écran des essais, plus petit que la fenêtre mémorisée
    assert 700 < window.width() <= 1500 and window.context_bar.width() == window.width()


# --- relecture : ce que la réparation de la tranche garantit -------------------------------------------------------------


def test_no_label_shows_as_a_window_of_its_own(window: Any) -> None:
    """Un libellé sans parent rendu visible avant d'être rangé devient une fenêtre à part : sur la plateforme windows,
    une fenêtre native qui prend l'activation le temps d'un éclair (la fenêtre perdait Ctrl+K après chaque fiche
    ouverte par la recherche). Aucun widget ne devient fenêtre en remplissant « Ce qui manque », les jours ciblés, ni
    en ouvrant une fiche et en passant d'un écran à l'autre."""
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QApplication, QWidget

    from emerit.app import focus_qt, here_qt

    class Shows(QObject):
        def __init__(self) -> None:
            super().__init__()
            self.seen: list[str] = []

        def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
            if event.type() == QEvent.Type.Show and isinstance(watched, QWidget) and watched.isWindow():
                if watched is not window and watched.windowType() not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip):
                    text = watched.text() if hasattr(watched, "text") else ""
                    self.seen.append(f"{type(watched).__name__} {text!r}")
            return False

    shows = Shows()
    app = QApplication.instance()
    app.installEventFilter(shows)
    try:
        todo = here_qt.TaskList()
        gap = {"phrase": "Prix du platine inconnu ici", "gesture": "ouvre le marché de la station", "tip": ""}
        todo.show_todo({"groups": [], "empty": "", "gaps": [gap, {**gap, "gesture": ""}]})
        day = {"day": "2026-09-24", "gains": 2, "merits": 300, "focused": False}
        focus_qt.DayRow(day, lambda *_args: None, power=ALD)
        _shown(window)
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            QApplication.processEvents()
        window.context_bar.search.setText("maison")
        window.open_searched_system()
        window.here.refresh_guide()
        QApplication.processEvents()
    finally:
        app.removeEventFilter(shows)
    assert shows.seen == []


def test_a_banner_countdown_updates_its_text_in_place(window: Any) -> None:
    """Le compte à rebours d'un calcul en erreur (« Nouvel essai dans 30 min », puis 29) change le texte de la
    bannière, pas son cadre : le curseur sur « Voir la collecte » reste où il est."""
    from PySide6.QtWidgets import QApplication

    _shown(window)
    broken = _job("candidates", network=False, hours=0.5, status="erreur", last_summary="KeyError: 'x'.", due=0.5)
    stack = window.banner
    stack.show_banners(frame_view.banners(_health(jobs=[broken])))
    frame, button = stack.rows[0], stack.button("job:candidates")
    assert button is not None and stack.texts()[0].endswith("Nouvel essai dans 30 min.")
    button.setFocus()
    QApplication.processEvents()
    later = {**broken, "due_in_seconds": 29 * 60}
    stack.show_banners(frame_view.banners(_health(jobs=[later])))
    assert stack.rows[0] is frame and stack.button("job:candidates") is button and button.hasFocus()
    assert stack.texts()[0].endswith("Nouvel essai dans 29 min.")
    # un autre avertissement : les cadres se refont
    stack.show_banners(frame_view.banners(_health(jobs=[later], writer_stopped=True)))
    assert len(stack.rows) == 2 and frame not in stack.rows
    stack.show_banners([])
    assert stack.isHidden()


def test_the_unknown_name_message_lets_clicks_through_and_leaves_with_them(window: Any) -> None:
    """Le message « nom inconnu » recouvre le haut de l'en-tête d'Ici : il laisse passer les clics vers ce qu'il
    recouvre, s'efface au premier clic dans la fenêtre et au changement d'écran ; son texte est dans la couleur du
    texte, lisible sur le fond teinté, la couleur d'avertissement sur le signe et la bordure."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app import theme

    _shown(window)
    bar = window.context_bar
    bar.focus_search()
    QTest.keyClicks(bar.search, "Nulle Part")
    QTest.keyClick(bar.search, Qt.Key.Key_Return)
    QApplication.processEvents()
    note = bar.note
    assert bar.message().startswith("« Nulle Part » n'est pas un système connu d'Emerit.")
    assert note is not None and note.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert f"color: {theme.color('text')}" in note.styleSheet() and "⚠" in note.text()
    # un changement d'écran l'efface
    window.tabs.setCurrentWidget(window.candidates_page)
    assert bar.message() == "" and note.isHidden()
    # un clic dans la fenêtre aussi, et le clic fait ce qu'il devait faire
    window.tabs.setCurrentWidget(window.guide_page)
    bar.show_message("« Nulle Part » n'est pas un système connu d'Emerit.")
    assert bar.message()
    QTest.mouseClick(window.health, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert bar.message() == "" and window.tabs.currentWidget() is window.activity_page
    # les marques ★ et ☆ du bandeau : la couleur des titres, pas l'orange des séries suivies
    assert theme.color("heading") in bar.system_marks.styleSheet()


def test_the_health_keeps_to_its_share_of_the_status_bar(window: Any) -> None:
    """La santé ne prend pas la place des messages passagers : au plus 35 % de la barre d'état (240 px au moins) ; son
    texte se coupe au-delà, l'infobulle dit tout."""
    from PySide6.QtWidgets import QApplication

    from emerit.app import frame_qt

    health = window.health
    long = _health(
        jobs=[_job("markets", ok=9.0, due=0.0), _job("powerplay", hours=12.0, ok=15.0, due=0.0)],
        write_failure={"label": "cible", "error": "disk I/O error", "at": "2026-09-25T11:00:00Z"},
    )
    view = frame_view.health_view(long, NOW)
    view["running"] = ["marchés (Ardent)"]
    elided = {}
    for width in (944, 1520, 1920):
        _shown(window, width)
        health.show_health(view)
        QApplication.processEvents()
        # la police des essais ne laisse pas la fenêtre descendre à 944 : la part se prend sur sa largeur réelle
        room = max(frame_qt.HEALTH_MIN_WIDTH, round(window.width() * frame_qt.HEALTH_SHARE))
        assert health.width() <= room + 2, (width, window.width(), health.width(), room)
        assert health.text.text() == view["text"]  # le texte entier, même coupé à l'écran
        elided[width] = health.text.is_elided()
    assert elided[944]
    # le texte de tous les jours : entier quand il tient dans sa part (la police des essais est plus large que Segoe
    # UI 9, où il tient dès 944 px : 309 px mesurés), coupé sinon ; jamais plus large que sa part
    health.show_health(frame_view.health_view(_health(), NOW))
    QApplication.processEvents()
    label = health.text
    assert label.text() == "Collecte active · marchés il y a 2 h · Powerplay il y a 5 h"
    assert label.is_elided() == (label.fontMetrics().horizontalAdvance(label.text()) > label.maximumWidth())
    assert health.width() <= max(frame_qt.HEALTH_MIN_WIDTH, round(window.width() * frame_qt.HEALTH_SHARE)) + 2


def test_a_homonym_chosen_in_the_list_opens_by_its_address(window: Any) -> None:
    """Deux systèmes du même nom : la liste les distingue par leur état, la ligne choisie s'ouvre par son adresse ;
    le nom tapé seul ouvre celui dont l'état Powerplay est connu, comme la base (`repo.system_by_name`)."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    conn = db.connect(window.engine.settings.db_path)
    repo.upsert_system(conn, 901, "Jumeau", 1.0, 2.0, 3.0, "2026-09-25T10:00:00Z")
    repo.upsert_system(conn, 902, "Jumeau", 4.0, 5.0, 6.0, "2026-09-20T10:00:00Z")
    conn.execute(
        "UPDATE systems SET powerplay_state = 'Fortified', controlling_power = ? WHERE system_address = 902", (ALD,)
    )
    conn.commit()
    conn.close()
    window.refresh_context(names=True)
    _shown(window)
    bar = window.context_bar
    bar.focus_search()
    QTest.keyClicks(bar.search, "jumeau")
    QApplication.processEvents()
    assert bar.suggestions() == ["Jumeau · Consolidé, ta puissance", "Jumeau · état Powerplay inconnu"]
    popup = bar.completer.popup()
    QTest.keyClick(popup, Qt.Key.Key_Down)
    QTest.keyClick(popup, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert window.tabs.currentWidget() is window.consulted and window.consulted.followed == (901, "Jumeau")
    # la liste fermée, le nom tapé seul : le préféré, celui dont l'état est connu
    window.open_searched_system("JUMEAU")
    assert window.consulted.followed == (902, "Jumeau")
    assert window.engine.resolve("jumeau") == (902, "Jumeau")


def test_the_context_does_not_wait_long_for_a_busy_writer(engine: Any) -> None:
    """Risque 3 : le bandeau est relu dans le fil des vues, qui sert aussi la fiche d'Ici. Un écrivain qui attend le
    verrou d'une tâche (l'import Powerplay le tient jusqu'à deux minutes) ne le retient qu'un quart de seconde."""
    import time
    from types import SimpleNamespace

    from emerit.app.engine import CONTEXT_SETTLE_SECONDS

    waits: list[float] = []

    def barrier(timeout: float | None = None) -> bool:
        waits.append(float(timeout or 0))
        time.sleep(float(timeout or 0))
        return False

    engine.writer = SimpleNamespace(is_alive=lambda: True, barrier=barrier)
    try:
        started = time.perf_counter()
        context = engine.context()
        elapsed = time.perf_counter() - started
    finally:
        engine.writer = None
    assert waits == [CONTEXT_SETTLE_SECONDS] and CONTEXT_SETTLE_SECONDS <= 0.25 and elapsed < 1.0
    assert context["settled"] is False and context["merits"] == 2322


def _admit_synthetic_guide_origin(window: Any) -> None:
    import time

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    engine = window.engine
    with engine._job_lock:
        engine._connection()
    assert engine.prepare_ranking_origin()
    window.here.refresh_guide()
    app = QApplication.instance()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        app.processEvents()
        if (
            engine.ranking_origin_ready()
            and window._market_selection_stamp is not None
            and not window._market_strict_verification_required
            and window.here._guide_origin_pending is None
        ):
            return
        QTest.qWait(20)
    raise AssertionError("Synthetic guide origin and market reception did not finish")


def test_the_sheet_is_asked_before_the_bar_and_enrichment_keeps_the_names(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La fiche d'Ici passe devant le bandeau dans le fil des vues ; l'enrichissement Spansh, qui n'apporte aucun
    nom, ne fait pas relire les 180 000 noms de la recherche."""
    _admit_synthetic_guide_origin(window)
    asked: list[str] = []
    monkeypatch.setattr(window, "_request_view", lambda name, _compute, _apply: asked.append(name))
    window.pending = {"guide", "context", "names"}
    window.flush_pending()
    assert asked.index("guide") < asked.index("context") < asked.index("system_names")
    window.pending = set()
    window.on_engine_event("job", {"name": "enrich", "label": "enrichissement", "running": False, "status": "ok"})
    assert "context" in window.pending and "names" not in window.pending
    window.on_engine_event("job", {"name": "powerplay", "label": "états", "running": False, "status": "ok"})
    assert "names" in window.pending


def test_guide_waits_for_origin_then_dispatches_before_paint(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _admit_synthetic_guide_origin(window)
    requests = []
    monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    with monkeypatch.context() as delayed:
        delayed.setattr(window.engine, "ranking_origin_ready", lambda: False)
        window.pending = {"guide", "context", "names"}
        window.flush_pending()
    asked = [name for name, _, _ in requests]
    assert asked.index("guide_origin") < asked.index("context") < asked.index("system_names")
    origin = next(item for item in requests if item[0] == "guide_origin")
    result = origin[1]()
    assert result[1] is True
    origin[2](result)
    assert window.here._guide_origin_pending is None
    assert any(name == "guide" for name, _, _ in requests)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("other", ["none", "collector", "journal", "writer", "job"])
def test_write_failure_is_prioritised_without_copying_technical_details(language: str, other: str) -> None:
    """A failed write stays visible even when another alert is earlier in the banner stack."""
    from emerit import i18n

    health = _health()
    if other == "collector":
        health["other_collector"] = {"pid": 4242}
    elif other == "journal":
        health.update(journal_missing=True, journal={"reading": False, "why": "missing", "path": "synthetic"})
    elif other == "writer":
        health["writer_stopped"] = True
    elif other == "job":
        health["jobs"].append(_job("candidates", network=False, status="erreur", last_summary="synthetic job"))
    before = frame_view.banners(health)
    health["write_failure"] = {"label": "internal synthetic label", "error": "synthetic SQL <details>"}
    i18n.install(language)
    try:
        view = frame_view.health_view(health, NOW)
        state = "Écriture impossible" if language == "fr" else "Cannot write"
        assert view["level"] == "danger" and view["text"].startswith(state + " · ")
        assert view["reasons"][0] == frame_view._after_colon(state)
        assert view["reasons"].count(frame_view._after_colon(state)) == 1
        assert i18n.tr(frame_view.TIP_WRITE_FAILURE) in view["tip"]
        assert [banner["key"] for banner in frame_view.banners(health)] == [banner["key"] for banner in before]
        for text in (view["text"], view["tip"], *(banner["text"] for banner in frame_view.banners(health))):
            assert "internal synthetic label" not in text and "synthetic SQL" not in text
    finally:
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_failed_write_has_one_persistent_health_owner_and_keeps_keyboard_access(
    window: Any, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """The reserved indicator owns errors outside Ground too, without losing focus-box restoration."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit import i18n

    _shown(window, 944, 800)
    window.timer.stop()
    restored: list[Any] = []
    boxes = [box for sheet in window.sheets for box in (sheet.here_focus_box, sheet.powerplay_panel.focus_box)]
    for box in boxes:
        monkeypatch.setattr(box, "restore", lambda box=box: restored.append(box))
    i18n.install(language)
    try:
        window.engine.write_failure = {"label": "unrelated setting", "error": "synthetic SQL <details>"}
        window.statusBar().showMessage("Existing synthetic message")
        window.on_engine_event("write_error", dict(window.engine.write_failure))
        QApplication.processEvents()
        state = "Écriture impossible" if language == "fr" else "Cannot write"
        assert window.health.level == "danger" and window.health.text.text().startswith(state)
        assert window.banner.isHidden() and window.banner.texts() == []
        assert window.statusBar().currentMessage() == "Existing synthetic message"
        assert restored == boxes
        assert "synthetic SQL" not in window.health.toolTip() and "unrelated setting" not in window.health.toolTip()
        # The essential prefix fits in the existing status-bar allocation, even while a job is running.
        view = dict(window.health.view, running=["synthetic task"])
        window.health.show_health(view)
        window.health.fit_room(window.statusBar().width())
        assert window.health.text.fontMetrics().horizontalAdvance(state) < window.health.text.maximumWidth()
        window.tabs.setCurrentWidget(window.guide_page)
        window.health.setFocus()
        assert window.health.hasFocus()
        QTest.keyClick(window.health, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert window.tabs.currentWidget() is window.activity_page
        window.engine.set_ui_state("synthetic-success", "1")
        QApplication.processEvents()
        assert window.engine.write_failure is None
        assert not window.health.text.text().startswith(state)
        assert window.banner.isHidden()
    finally:
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_health_owner_is_reachable_by_tab_from_global_search(window: Any, language: str) -> None:
    """The hidden native tab bar must not trap focus before the persistent error owner."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit import i18n

    _shown(window, 944, 800)
    window.timer.stop()
    i18n.install(language)
    try:
        window.engine.write_failure = {"label": "synthetic operation", "error": "private detail"}
        window._show_health()
        window.context_bar.search.setFocus()
        assert window.context_bar.search.hasFocus()
        for _ in range(80):
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
            QApplication.processEvents()
            if window.health.hasFocus():
                break
        assert window.health.hasFocus()
        QTest.keyClick(window.health, Qt.Key.Key_Space)
        QApplication.processEvents()
        assert window.tabs.currentWidget() is window.activity_page
    finally:
        i18n.install("fr")
