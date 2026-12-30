# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Schéma SQLite du collecteur, versionné par PRAGMA user_version et migré par étapes.

Principes : les événements de journal retenus sont conservés en JSON brut (rejouables) ; les tables
normalisées portent la source et la date de chaque observation ; les états et prix ne produisent une
ligne d'historique que lorsqu'ils changent, la dernière confirmation étant tenue à jour sinon.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from functools import lru_cache

from emerit.bgs import faction_key
from emerit.catalog import (
    CARRIER_MARKET_IDS,
    PLAYER_CARRIER_SIGNAL_TYPES,
    is_player_carrier_name,
    is_squadron_carrier_market,
    is_stronghold_carrier_name,
)

SCHEMA_VERSION = 82
FACTION_LOOKUP_VERSION = 64
CANDIDATE_SORT_INDEX_VERSION = 54
SHIP_SORT_INDEX_VERSION = 56

DDL_V1 = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_runs (
    run_id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    stopped_at TEXT,
    version TEXT NOT NULL,
    settings TEXT NOT NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS journal_files (
    file_id INTEGER PRIMARY KEY,
    file_name TEXT NOT NULL UNIQUE,
    first_seen_at TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    offset_bytes INTEGER NOT NULL DEFAULT 0,
    line_count INTEGER NOT NULL DEFAULT 0,
    game_version TEXT,
    game_build TEXT,
    part INTEGER,
    language TEXT,
    last_read_at TEXT
);

CREATE TABLE IF NOT EXISTS journal_events (
    event_id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES journal_files(file_id),
    line_no INTEGER NOT NULL,
    byte_offset INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    event TEXT NOT NULL,
    system_address INTEGER,
    star_system TEXT,
    market_id INTEGER,
    body_id INTEGER,
    payload TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    UNIQUE (file_id, line_no)
);
CREATE INDEX IF NOT EXISTS ix_journal_events_timestamp ON journal_events (timestamp);
CREATE INDEX IF NOT EXISTS ix_journal_events_event ON journal_events (event, timestamp);
CREATE INDEX IF NOT EXISTS ix_journal_events_market ON journal_events (market_id);
CREATE INDEX IF NOT EXISTS ix_journal_events_system ON journal_events (system_address);

CREATE TABLE IF NOT EXISTS market_snapshots (
    snapshot_id INTEGER PRIMARY KEY,
    market_id INTEGER NOT NULL,
    station_name TEXT,
    star_system TEXT,
    station_type TEXT,
    captured_at TEXT NOT NULL,
    file_mtime TEXT,
    sha256 TEXT NOT NULL UNIQUE,
    item_count INTEGER NOT NULL,
    payload_zlib BLOB NOT NULL,
    trigger TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_market_snapshots_market ON market_snapshots (market_id, captured_at);

CREATE TABLE IF NOT EXISTS systems (
    system_address INTEGER PRIMARY KEY,
    name TEXT,
    x REAL,
    y REAL,
    z REAL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    controlling_power TEXT,
    powerplay_state TEXT,
    powers TEXT,
    control_progress REAL,
    reinforcement INTEGER,
    undermining INTEGER,
    conflict_progress TEXT,
    pp_state_since TEXT,
    pp_observed_at TEXT,
    pp_source TEXT,
    pp_last_sample_at TEXT,
    cycle_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_systems_name ON systems (name);
CREATE INDEX IF NOT EXISTS ix_systems_power ON systems (controlling_power, powerplay_state);

CREATE TABLE IF NOT EXISTS pp_observations (
    obs_id INTEGER PRIMARY KEY,
    system_address INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    gateway_at TEXT,
    source TEXT NOT NULL,
    event TEXT NOT NULL,
    controlling_power TEXT,
    powerplay_state TEXT,
    powers TEXT,
    control_progress REAL,
    reinforcement INTEGER,
    undermining INTEGER,
    conflict_progress TEXT,
    cycle_id INTEGER NOT NULL,
    change_kind TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_pp_observations_system ON pp_observations (system_address, observed_at);
CREATE INDEX IF NOT EXISTS ix_pp_observations_cycle ON pp_observations (cycle_id, powerplay_state);

CREATE TABLE IF NOT EXISTS stations (
    market_id INTEGER PRIMARY KEY,
    system_address INTEGER,
    star_system TEXT,
    station_name TEXT,
    station_type TEXT,
    landing_pads TEXT,
    dist_from_star_ls REAL,
    station_economy TEXT,
    services TEXT,
    is_carrier INTEGER NOT NULL DEFAULT 0,
    is_stronghold_carrier INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_stations_system ON stations (system_address);

CREATE TABLE IF NOT EXISTS signal_sightings (
    system_address INTEGER NOT NULL,
    signal_name TEXT NOT NULL,
    signal_type TEXT NOT NULL DEFAULT '',
    star_system TEXT,
    is_station INTEGER,
    signal_class TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    sightings INTEGER NOT NULL DEFAULT 1,
    last_source TEXT NOT NULL,
    threat_level INTEGER,
    spawning_power TEXT,
    opposing_power TEXT,
    PRIMARY KEY (system_address, signal_name, signal_type)
);
CREATE INDEX IF NOT EXISTS ix_signal_sightings_class ON signal_sightings (signal_class, last_seen_at);

CREATE TABLE IF NOT EXISTS ring_signals (
    system_address INTEGER NOT NULL,
    body_id INTEGER NOT NULL,
    star_system TEXT,
    body_name TEXT,
    signals TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (system_address, body_id)
);

CREATE TABLE IF NOT EXISTS body_rings (
    system_address INTEGER NOT NULL,
    body_id INTEGER NOT NULL,
    star_system TEXT,
    body_name TEXT,
    reserve_level TEXT,
    rings TEXT NOT NULL,
    distance_ls REAL,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (system_address, body_id)
);

CREATE TABLE IF NOT EXISTS markets (
    market_id INTEGER PRIMARY KEY,
    system_name TEXT,
    station_name TEXT,
    is_carrier INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_markets_system_name ON markets (system_name);

CREATE TABLE IF NOT EXISTS market_observations (
    obs_id INTEGER PRIMARY KEY,
    market_id INTEGER NOT NULL,
    commodity TEXT NOT NULL,
    sell_price INTEGER,
    buy_price INTEGER,
    demand INTEGER,
    supply INTEGER,
    demand_bracket INTEGER,
    supply_bracket INTEGER,
    mean_price INTEGER,
    observed_at TEXT NOT NULL,
    last_confirmed_at TEXT NOT NULL,
    gateway_at TEXT,
    source TEXT NOT NULL,
    is_latest INTEGER NOT NULL DEFAULT 1,
    change_kind TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_market_observations_latest ON market_observations (market_id, commodity, is_latest);
CREATE INDEX IF NOT EXISTS ix_market_observations_commodity ON market_observations (commodity, observed_at);

CREATE TABLE IF NOT EXISTS eddn_stats (
    hour TEXT NOT NULL,
    schema_ref TEXT NOT NULL,
    received INTEGER NOT NULL DEFAULT 0,
    kept INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    dropped_legacy INTEGER NOT NULL DEFAULT 0,
    dropped_time INTEGER NOT NULL DEFAULT 0,
    dropped_duplicate INTEGER NOT NULL DEFAULT 0,
    dropped_scope INTEGER NOT NULL DEFAULT 0,
    dropped_carrier INTEGER NOT NULL DEFAULT 0,
    dropped_unhandled INTEGER NOT NULL DEFAULT 0,
    dropped_malformed INTEGER NOT NULL DEFAULT 0,
    dropped_backpressure INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (hour, schema_ref)
);
"""

# Phase B : pad maximal des stations, journal des requêtes sortantes, sites communautaires, candidats.
DDL_V2 = """
ALTER TABLE stations ADD COLUMN max_pad TEXT;
UPDATE stations SET max_pad = CASE
    WHEN json_extract(landing_pads, '$.Large') > 0 THEN 'L'
    WHEN json_extract(landing_pads, '$.Medium') > 0 THEN 'M'
    WHEN json_extract(landing_pads, '$.Small') > 0 THEN 'S'
    ELSE NULL END
WHERE landing_pads IS NOT NULL AND json_valid(landing_pads);
CREATE INDEX IF NOT EXISTS ix_stations_pad ON stations (system_address, max_pad);

CREATE TABLE IF NOT EXISTS source_requests (
    request_id INTEGER PRIMARY KEY,
    requested_at TEXT NOT NULL,
    method TEXT NOT NULL,
    host TEXT NOT NULL,
    path TEXT NOT NULL,
    status INTEGER,
    bytes INTEGER,
    duration_ms INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS site_catalog (
    site_id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    system_name TEXT NOT NULL,
    ring_name TEXT NOT NULL DEFAULT '',
    material TEXT NOT NULL DEFAULT '',
    res_level TEXT NOT NULL DEFAULT '',
    overlap TEXT NOT NULL DEFAULT '',
    note TEXT,
    source_url TEXT,
    fetched_at TEXT NOT NULL,
    system_address INTEGER,
    UNIQUE (source, system_name, ring_name, material, res_level, overlap)
);
CREATE INDEX IF NOT EXISTS ix_site_catalog_system ON site_catalog (system_name);
CREATE INDEX IF NOT EXISTS ix_site_catalog_address ON site_catalog (system_address);

CREATE TABLE IF NOT EXISTS candidate_runs (
    run_id INTEGER PRIMARY KEY,
    generated_at TEXT NOT NULL,
    power TEXT NOT NULL,
    mode TEXT NOT NULL,
    reference_system TEXT,
    parameters TEXT NOT NULL,
    candidate_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS candidates (
    candidate_id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES candidate_runs(run_id),
    rank INTEGER,
    system_address INTEGER,
    system_name TEXT NOT NULL,
    status TEXT NOT NULL,
    score REAL,
    controlling_power TEXT,
    powerplay_state TEXT,
    pp_observed_at TEXT,
    best_commodity TEXT,
    best_sell_price INTEGER,
    best_demand INTEGER,
    best_station TEXT,
    best_station_pad TEXT,
    best_price_observed_at TEXT,
    res_level TEXT,
    carrier_status TEXT,
    distance_ly REAL,
    reasons TEXT NOT NULL,
    checklist TEXT NOT NULL,
    evidence TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_candidates_run ON candidates (run_id, rank);
"""

# Phase C : tables dérivées des journaux (visites, sessions de minage, ventes), reconstruites par `trials`.
DDL_V3 = """
CREATE TABLE IF NOT EXISTS system_visits (
    visit_id INTEGER PRIMARY KEY,
    system_address INTEGER,
    star_system TEXT,
    arrived_at TEXT NOT NULL,
    left_at TEXT,
    last_event_at TEXT NOT NULL,
    arrival_event TEXT NOT NULL,
    controlling_power TEXT,
    powerplay_state TEXT,
    cycle_id INTEGER,
    honk_at TEXT,
    honk_progress REAL,
    non_body_count INTEGER,
    all_bodies_at TEXT,
    carrier_seen_at TEXT,
    carrier_name TEXT,
    res_classes TEXT NOT NULL,
    res_drops INTEGER NOT NULL DEFAULT 0,
    last_res_drop TEXT,
    res_drop_list TEXT NOT NULL DEFAULT '[]',
    docked TEXT NOT NULL,
    first_event_id INTEGER NOT NULL,
    last_event_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_system_visits_system ON system_visits (system_address, arrived_at);

CREATE TABLE IF NOT EXISTS mining_sessions (
    session_id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES system_visits(visit_id),
    system_address INTEGER,
    star_system TEXT,
    body_id INTEGER,
    body_name TEXT,
    res_class TEXT,
    threat INTEGER,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    end_reason TEXT NOT NULL,
    duration_s INTEGER NOT NULL,
    tons INTEGER NOT NULL,
    refined TEXT NOT NULL,
    prospected INTEGER NOT NULL DEFAULT 0,
    prospect_summary TEXT NOT NULL,
    prospectors INTEGER NOT NULL DEFAULT 0,
    collectors INTEGER NOT NULL DEFAULT 0,
    tons_per_hour REAL
);
CREATE INDEX IF NOT EXISTS ix_mining_sessions_system ON mining_sessions (system_address, started_at);

CREATE TABLE IF NOT EXISTS sales (
    sale_id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL,
    session_id INTEGER REFERENCES mining_sessions(session_id),
    visit_id INTEGER REFERENCES system_visits(visit_id),
    sold_at TEXT NOT NULL,
    market_id INTEGER,
    station_name TEXT,
    station_type TEXT,
    system_address INTEGER,
    star_system TEXT,
    controlling_power TEXT,
    powerplay_state TEXT,
    pp_activity TEXT,
    commodity TEXT NOT NULL,
    tons INTEGER NOT NULL,
    sell_price INTEGER,
    total_sale INTEGER,
    avg_price_paid INTEGER,
    mined INTEGER NOT NULL DEFAULT 0,
    merits INTEGER,
    merits_event_id INTEGER,
    merits_per_ton REAL,
    loop_s INTEGER,
    merits_per_hour REAL
);
CREATE INDEX IF NOT EXISTS ix_sales_system ON sales (system_address, sold_at);
CREATE INDEX IF NOT EXISTS ix_sales_commodity ON sales (commodity, sold_at);
"""

DDL_COMMUNITY_GOALS = """
CREATE TABLE IF NOT EXISTS community_goals (
    cgid INTEGER PRIMARY KEY,
    title TEXT,
    system_name TEXT,
    market_name TEXT,
    expiry TEXT,
    is_complete INTEGER NOT NULL DEFAULT 0,
    tier_reached TEXT,
    observed_at TEXT NOT NULL
);
"""
DDL_V3 = DDL_V3 + DDL_COMMUNITY_GOALS

# Phase D : exécutions des tâches automatiques de l'application.
DDL_V4 = """
CREATE TABLE IF NOT EXISTS job_runs (
    run_id INTEGER PRIMARY KEY,
    job TEXT NOT NULL,
    trigger TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT
);
CREATE INDEX IF NOT EXISTS ix_job_runs_job ON job_runs (job, started_at);
"""


def migrate_v5(conn: sqlite3.Connection) -> None:
    """Répare les bases dont le schéma 3 a été créé par sa première version, sans `res_drop_list` ni
    `community_goals` : cette version avait été complétée sur place au lieu d'une migration, ce qui ne
    doit plus se reproduire. Idempotent : ne fait rien sur une base créée avec le schéma complet."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(system_visits)").fetchall()}
    if "res_drop_list" not in columns:
        conn.execute("ALTER TABLE system_visits ADD COLUMN res_drop_list TEXT NOT NULL DEFAULT '[]'")
    conn.executescript(DDL_COMMUNITY_GOALS)
    conn.execute("DELETE FROM meta WHERE key = 'trials_state'")


# Phase E : corps planétaires posables (minage au Rhino) et emplacements d'extraction planétaire.
DDL_V6 = """
CREATE TABLE IF NOT EXISTS bodies (
    system_address INTEGER NOT NULL,
    body_id INTEGER NOT NULL,
    star_system TEXT,
    body_name TEXT,
    planet_class TEXT,
    body_class TEXT,
    landable INTEGER,
    distance_ls REAL,
    gravity REAL,
    mining_locations INTEGER,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (system_address, body_id)
);
CREATE INDEX IF NOT EXISTS ix_bodies_system ON bodies (system_address, landable);
"""

# Phase G : population des systèmes (résistance propre) et pénalités affichées par le jeu, saisies par toi.
DDL_V7 = """
ALTER TABLE systems ADD COLUMN population INTEGER;
CREATE TABLE IF NOT EXISTS system_penalties (
    system_address INTEGER PRIMARY KEY,
    star_system TEXT,
    ssp TEXT,
    bfp TEXT,
    cycle_id INTEGER,
    observed_at TEXT NOT NULL,
    note TEXT
);
"""

# Phase H : date du dernier enrichissement Spansh d'un système (fiche `/dump` ou dump galactique).
DDL_V8 = """
ALTER TABLE systems ADD COLUMN enriched_at TEXT;
"""

# Phase H : index pour une base à l'échelle de la Bulle (15 millions d'ordres après l'import du dump) :
# date la plus récente et élagage des ordres, univers des sites planétaires sans balayer tous les corps.
DDL_V9 = """
CREATE INDEX IF NOT EXISTS ix_market_observations_observed ON market_observations (observed_at);
CREATE INDEX IF NOT EXISTS ix_bodies_mining ON bodies (system_address, star_system) WHERE mining_locations > 0;
"""

# Phase I : état BGS de la faction contrôlante (Boom…) et économie, par système et par station.
DDL_V10 = """
ALTER TABLE systems ADD COLUMN controlling_faction TEXT;
ALTER TABLE systems ADD COLUMN faction_state TEXT;
ALTER TABLE systems ADD COLUMN faction_states TEXT;
ALTER TABLE systems ADD COLUMN economy TEXT;
ALTER TABLE systems ADD COLUMN faction_state_at TEXT;
ALTER TABLE stations ADD COLUMN faction_state TEXT;
ALTER TABLE stations ADD COLUMN economy TEXT;
ALTER TABLE stations ADD COLUMN faction_state_at TEXT;
"""

# Phase J : sécurité, allégeance, gouvernement, économie secondaire, nombre de corps, états BGS en attente ;
# état opérationnel des stations (Construction, DamagedHuman, UnderRepairs, UnderAttack).
DDL_V11 = """
ALTER TABLE systems ADD COLUMN security TEXT;
ALTER TABLE systems ADD COLUMN allegiance TEXT;
ALTER TABLE systems ADD COLUMN government TEXT;
ALTER TABLE systems ADD COLUMN secondary_economy TEXT;
ALTER TABLE systems ADD COLUMN body_count INTEGER;
ALTER TABLE systems ADD COLUMN faction_pending_states TEXT;
ALTER TABLE stations ADD COLUMN status TEXT;
ALTER TABLE stations ADD COLUMN status_at TEXT;
"""

# Phase P : vaisseau par session de minage ; origine du minerai vendu et règle Powerplay attendue par vente.
DDL_V12 = """
ALTER TABLE mining_sessions ADD COLUMN ship TEXT;
ALTER TABLE sales ADD COLUMN mined_here INTEGER;
ALTER TABLE sales ADD COLUMN mined_system_address INTEGER;
ALTER TABLE sales ADD COLUMN expected_merits REAL;
ALTER TABLE sales ADD COLUMN rule_expects INTEGER;
"""

# Phase R : notes de RES saisies dans le guide (RES vu dans la carte du système, ou aucun RES, par anneau).
DDL_V13 = """
CREATE TABLE IF NOT EXISTS res_notes (
    system_address INTEGER NOT NULL,
    star_system TEXT,
    body_name TEXT NOT NULL,
    res_class TEXT NOT NULL,
    noted_at TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (system_address, body_name, res_class)
);
"""

# Phase T : une note de RES peut nommer le hotspot qui le porte (recoupement certain) ; la matière entre dans
# la clé pour qu'un anneau puisse porter plusieurs recoupements notés.
DDL_V14 = """
CREATE TABLE res_notes_v14 (
    system_address INTEGER NOT NULL,
    star_system TEXT,
    body_name TEXT NOT NULL,
    res_class TEXT NOT NULL,
    material TEXT NOT NULL DEFAULT '',
    noted_at TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (system_address, body_name, res_class, material)
);
INSERT INTO res_notes_v14 (system_address, star_system, body_name, res_class, material, noted_at, note)
    SELECT system_address, star_system, body_name, res_class, '', noted_at, note FROM res_notes;
DROP TABLE res_notes;
ALTER TABLE res_notes_v14 RENAME TO res_notes;
"""

# Phase U : outillage de coupe d'une session de minage (la salve du Type-11 ne se compare pas à un laser).
DDL_V15 = """
ALTER TABLE mining_sessions ADD COLUMN tools TEXT;
"""

# Phase AB : ciblage d'un système par ta puissance, relevé par toi dans le panneau Powerplay. Le
# ciblage change de cycle en cycle (la puissance désigne ses cibles), d'où la clé (système, cycle) :
# une vente passée garde le ciblage de son cycle, ce qui compte pour apprendre la loi des mérites. Il change en
# fait chaque jour : la clé devient (système, jour du jeu) au schéma 35 (`migrate_v35`).
DDL_V16 = """
CREATE TABLE IF NOT EXISTS system_focus (
    system_address INTEGER NOT NULL,
    cycle_id INTEGER NOT NULL,
    star_system TEXT,
    focused INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (system_address, cycle_id)
);
"""

# Phase AH : minerai repris dans la cale d'un porte-vaisseaux avant la vente (mesuré le 17 septembre
# 2026 : aucun mérite dans ce cas, même système d'extraction et de vente).
DDL_V17 = """
ALTER TABLE sales ADD COLUMN from_carrier INTEGER;
"""

# Phase AI : minutes écoulées depuis la vente payée précédente de la même marchandise dans le même système,
# quand elles tombent dans le délai de revente (aucun mérite mesuré en deçà de 44 min).
DDL_V18 = """
ALTER TABLE sales ADD COLUMN cooldown_min REAL;
"""

# Phase AJ : tonnes de la vente sorties de la raffinerie une fois amarré, qui ne paient aucun mérite
# (mesuré). Elle prend la relève de `cooldown_min` (v18), qui n'est plus renseignée : le délai de revente
# qu'elle mesurait n'était que l'ombre de cette règle.
DDL_V19 = """
ALTER TABLE sales ADD COLUMN quay_tons INTEGER;
"""

# Phase AK : tonnes de la vente que la raffinerie a rendues juste après une place libérée soute pleine (drone
# lancé ou largué) : traitées pendant que la soute était pleine, elles ne paient pas plus que le reliquat à quai.
DDL_V20 = """
ALTER TABLE sales ADD COLUMN backlog_tons INTEGER;
"""

# Phase AL : deux index qui manquaient, mesurés sur une base réelle de 8,8 Go (16 millions d'observations de
# marché, 730 000 stations, 195 000 lignes de candidats). Sans eux, les positions des carriers forteresses
# prenaient 1,9 s et le registre des prédictions 3,2 s, à chaque fiche du guide et à chaque onglet Essais.
DDL_V21 = """
CREATE INDEX IF NOT EXISTS ix_candidates_system ON candidates (system_address, run_id);
CREATE INDEX IF NOT EXISTS ix_stations_stronghold_carrier ON stations (system_address) WHERE is_stronghold_carrier = 1;
"""

# Phase AM : dons de crédits (missions « Donner N CR à la cause ») et les mérites qui les ont payés, dérivés des
# journaux comme les ventes. Un don porte le taux de pénalités du système sans la vulnérabilité de la puissance
# visée à la vente de minerai : un million donné sonde le taux d'un système sans y miner.
DDL_V22 = """
CREATE TABLE IF NOT EXISTS donations (
    donation_id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL,
    visit_id INTEGER,
    completed_at TEXT NOT NULL,
    system_address INTEGER,
    star_system TEXT,
    controlling_power TEXT,
    powerplay_state TEXT,
    pp_activity TEXT,
    faction TEXT,
    amount INTEGER NOT NULL,
    merits INTEGER,
    merits_event_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_donations_system ON donations (system_address);
"""

# Surface stations retain their parent body from a Spansh dump, ApproachSettlement or a surface Location.
# The system sheet uses it to locate the station.
DDL_V23 = """
ALTER TABLE stations ADD COLUMN body_name TEXT;
"""

# Record each station's controlling faction and each system's complete faction-state observation. Galactic
# mean commodity prices provide a baseline for estimating the local price under a known state.
DDL_V27 = """
-- Ce que tu rends à une station et ce que ça paie : données cartographiques, échantillons
-- biologiques, sauvetage. Le jeu écrit les mérites JUSTE AVANT l'événement de vente (un par système
-- vendu), d'où l'appariement par rafale. Table dérivée, reconstruite depuis les journaux.
CREATE TABLE IF NOT EXISTS handins (
    handin_id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL,
    visit_id INTEGER REFERENCES system_visits(visit_id),
    handed_at TEXT NOT NULL,
    system_address INTEGER,
    star_system TEXT,
    controlling_power TEXT,
    powerplay_state TEXT,
    pp_activity TEXT,
    kind TEXT NOT NULL,
    detail TEXT,
    items INTEGER,
    credits INTEGER NOT NULL,
    merits INTEGER
);
CREATE INDEX IF NOT EXISTS ix_handins_system ON handins (system_address, handed_at);
"""

DDL_V26 = """
-- Terrain du kill primé, lu au dernier drop : un RES de sa classe, une balise, ou rien (interdiction,
-- signal, zone de conflit). Le débit d'une chasse en dépend beaucoup (mesuré le 22 septembre 2026).
ALTER TABLE bounties ADD COLUMN site TEXT;
"""

DDL_V25 = """
-- Primes encaissées à la destruction : le jeu paie les mérites au kill, pas à l'encaissement (fil
-- « Powerplay 2.0 Activities », 17/12/2025). Table dérivée, reconstruite depuis les journaux.
CREATE TABLE IF NOT EXISTS bounties (
    bounty_id INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL,
    visit_id INTEGER REFERENCES system_visits(visit_id),
    killed_at TEXT NOT NULL,
    system_address INTEGER,
    star_system TEXT,
    controlling_power TEXT,
    powerplay_state TEXT,
    pp_activity TEXT,
    victim_faction TEXT,
    target TEXT,
    amount INTEGER NOT NULL,
    merits INTEGER,
    merits_event_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_bounties_system ON bounties (system_address, killed_at);
"""

DDL_V24 = """
ALTER TABLE stations ADD COLUMN controlling_faction TEXT;
CREATE TABLE IF NOT EXISTS system_factions (
    system_address INTEGER NOT NULL,
    faction TEXT NOT NULL,
    influence REAL,
    state TEXT,
    active_states TEXT,
    pending_states TEXT,
    recovering_states TEXT,
    observed_at TEXT NOT NULL,
    source TEXT,
    PRIMARY KEY (system_address, faction)
);
CREATE TABLE IF NOT EXISTS commodity_means (
    commodity TEXT PRIMARY KEY,
    mean_price INTEGER NOT NULL,
    observed_at TEXT NOT NULL
);
"""

DDL_V28 = """
-- Rang de combat de la victime, lu à son dernier scan complet : la prime d'un agent de puissance vaut l'unité du
-- système × (rang + 1), pas ses crédits (mesuré le 25 septembre 2026, 48 kills).
ALTER TABLE bounties ADD COLUMN victim_rank TEXT;
"""

DDL_V29 = """
-- Historique des factions d'un système, relevé par relevé mais compacté : une ligne par suite de relevés
-- identiques. Le tick BGS du système tombe entre `last_seen_at` d'une ligne et `first_seen_at` de la suivante.
CREATE TABLE IF NOT EXISTS faction_history (
    history_id INTEGER PRIMARY KEY,
    system_address INTEGER NOT NULL,
    faction TEXT NOT NULL,
    influence REAL,
    state TEXT,
    active_states TEXT NOT NULL DEFAULT '[]',
    pending_states TEXT NOT NULL DEFAULT '[]',
    recovering_states TEXT NOT NULL DEFAULT '[]',
    controlling INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_faction_history_system ON faction_history (system_address, faction, first_seen_at);
CREATE INDEX IF NOT EXISTS ix_faction_history_faction ON faction_history (faction, first_seen_at);
-- Conflits entre factions d'un système (guerre, guerre civile, élection), même compactage : une ligne par état
-- du conflit (jours gagnés, enjeux, statut).
CREATE TABLE IF NOT EXISTS conflict_history (
    history_id INTEGER PRIMARY KEY,
    system_address INTEGER NOT NULL,
    war_type TEXT,
    status TEXT,
    faction1 TEXT NOT NULL,
    stake1 TEXT,
    won_days1 INTEGER,
    faction2 TEXT NOT NULL,
    stake2 TEXT,
    won_days2 INTEGER,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conflict_history_system
    ON conflict_history (system_address, faction1, faction2, first_seen_at);
-- Puissances dont Emerit suit la zone : la tienne d'office, les autres sur ta confirmation. Ne plus en suivre
-- une n'efface rien de ce qui a été relevé.
CREATE TABLE IF NOT EXISTS tracked_powers (
    power TEXT PRIMARY KEY,
    origin TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    tracked_since TEXT NOT NULL,
    zone_computed_at TEXT,
    zone_systems INTEGER
);
-- Zone d'une puissance suivie : ses systèmes et leurs voisins à portée d'acquisition.
CREATE TABLE IF NOT EXISTS tracked_zone (
    power TEXT NOT NULL,
    system_address INTEGER NOT NULL,
    distance_ly REAL NOT NULL,
    PRIMARY KEY (power, system_address)
);
CREATE INDEX IF NOT EXISTS ix_tracked_zone_system ON tracked_zone (system_address);
-- Journées d'archive EDDN déjà rejouées, par puissance suivie.
CREATE TABLE IF NOT EXISTS archive_days (
    day TEXT NOT NULL,
    power TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    messages INTEGER NOT NULL,
    kept INTEGER NOT NULL,
    PRIMARY KEY (day, power)
);
"""

DDL_V30 = """
-- Cibles de l'onglet Stratégie, choisies dans la fenêtre : systèmes épinglés (toujours montrés, suivis en priorité) et
-- puissances ciblées (les listes d'attaque s'y tiennent). Une cible retirée disparaît ; rien de relevé n'est effacé.
CREATE TABLE IF NOT EXISTS strategy_targets (
    kind TEXT NOT NULL,
    target_key TEXT NOT NULL,
    label TEXT NOT NULL,
    system_address INTEGER,
    added_at TEXT NOT NULL,
    PRIMARY KEY (kind, target_key)
);
CREATE INDEX IF NOT EXISTS ix_strategy_targets_system ON strategy_targets (system_address);
"""

DDL_V31 = """
-- Allégeance et gouvernement de chaque faction, écrits par le jeu pour chaque faction d'un saut (EDDN les garde) et par
-- les dumps Spansh : l'onglet Stratégie les montre, et le gouvernement dit si un conflit serait une élection ou une
-- guerre. Une faction a les mêmes partout : une ligne par faction, le relevé le plus récent gagne. Les journées
-- d'archive déjà rejouées l'ont été sans eux : oubliées, elles sont rejouées depuis le cache local (D152).
CREATE TABLE IF NOT EXISTS factions (
    name TEXT PRIMARY KEY,
    allegiance TEXT,
    government TEXT,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL
);
DELETE FROM archive_days;
"""

DDL_V32 = """
-- Alertes Discord automatiques (D154) : une ligne par alerte suivie, pour ne l'envoyer qu'une fois. `kind` : defense
-- (système de ta puissance à défendre avant le tick), approach (faction qui se rapproche de la faction suivie) ;
-- `alert_key` : l'adresse du système, suivie de la rivale pour une approche. `level` et `cycle_id` sont ceux du dernier
-- envoi (NULL tant que rien n'est parti) ; `active` dit si l'alerte tenait au dernier passage.
CREATE TABLE IF NOT EXISTS share_alerts (
    kind TEXT NOT NULL,
    alert_key TEXT NOT NULL,
    system_address INTEGER,
    label TEXT NOT NULL,
    headline TEXT,
    level INTEGER NOT NULL DEFAULT 0,
    cycle_id INTEGER,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    notified_at TEXT,
    cleared_at TEXT,
    PRIMARY KEY (kind, alert_key)
);
"""

DDL_V33 = """
-- Deux sortes de cibles système (D157) : « squad », cible d'escadron, partagée dans les messages Discord Powerplay ;
-- « perso », cible perso, jamais partagée. Les systèmes épinglés jusqu'ici étaient les cibles de l'escadron.
UPDATE strategy_targets SET kind = 'squad' WHERE kind = 'system';
"""

# Types sous lesquels les sources rapportent un carrier forteresse : le jeu et EDDN « SurfaceStation », Spansh
# « Planetary Outpost », Ardent « StrongholdCarrier » ; sans type, une station vue seulement en approche.
_STRONGHOLD_STATION_TYPES = frozenset({"", "SurfaceStation", "Planetary Outpost", "StrongholdCarrier"})


def migrate_v34(conn: sqlite3.Connection) -> None:
    """Les porte-vaisseaux de joueurs (classe Drake) et d'escadron ne sont pas des carriers forteresse, ni les
    vraies stations nommées « Forteresse » (D179) : on retire ceux que l'ancienne reconnaissance, qui cherchait
    « forteresse » ou « stronghold carrier » dans le nom, avait pris pour tels. Un nom ajouté par configuration
    n'est pas connu ici : une station d'un type de carrier forteresse garde sa marque, seules les autres sont relues ;
    un vrai carrier est de toute façon remarqué au relevé suivant."""
    wrong = [
        (row[0],)
        for row in conn.execute(
            "SELECT market_id, station_name, COALESCE(station_type, ''), is_carrier FROM stations"
            " WHERE is_stronghold_carrier = 1"
        ).fetchall()
        if row[3]
        or is_player_carrier_name(row[1])
        or (row[2] not in _STRONGHOLD_STATION_TYPES and not is_stronghold_carrier_name(row[1]))
    ]
    conn.executemany("UPDATE stations SET is_stronghold_carrier = 0 WHERE market_id = ?", wrong)
    gone = [
        (row[0], row[1], row[2])
        for row in conn.execute(
            "SELECT system_address, signal_name, signal_type FROM signal_sightings"
            " WHERE signal_class = 'stronghold_carrier'"
        ).fetchall()
        if row[2] in PLAYER_CARRIER_SIGNAL_TYPES or is_player_carrier_name(row[1])
    ]
    conn.executemany(
        "DELETE FROM signal_sightings WHERE system_address = ? AND signal_name = ? AND signal_type = ?", gone
    )


def migrate_v35(conn: sqlite3.Connection) -> None:
    """La cible du jour se relève par jour, plus par cycle (29/09/2026) : ta puissance en désigne trois par jour, et un
    relevé « ciblé » d'un cycle retirait le bonus des gains de tous ses jours. La clé devient (système, jour du jeu) ;
    `origin` dit d'où vient la valeur (« noted » : ta case ; « confirmed » : une proposition d'après les compteurs,
    confirmée ; « refused » : une proposition refusée, gardée pour ne plus la faire) et `evidence`, la preuve montrée
    quand tu as décidé. Chaque relevé d'avant devient le relevé du jour de son `observed_at` (le jour du jeu que dit
    `[powerplay.focus] change_hour_utc` des règles embarquées, minuit UTC), noté par toi ; rien n'est inventé pour les
    autres jours du cycle."""
    from emerit.rules import load_rules  # import local : les règles ne dépendent pas du schéma

    days = load_rules().focus
    rows = conn.execute("SELECT system_address, star_system, focused, observed_at FROM system_focus").fetchall()
    kept: dict[tuple[int, str], tuple[str | None, int, str]] = {}
    for address, name, focused, observed_at in rows:
        try:
            day = days.day(str(observed_at))
        except ValueError:
            continue  # un relevé sans instant lisible ne dit aucun jour
        key = (int(address), day)
        if key not in kept or str(observed_at) > kept[key][2]:
            kept[key] = (name, int(focused), str(observed_at))  # deux cycles le même jour : le plus récent
    # d'un bloc : interrompue, la migration repart de l'ancienne table au lancement suivant
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "CREATE TABLE system_focus_v35 (system_address INTEGER NOT NULL, focus_day TEXT NOT NULL,"
            " star_system TEXT, focused INTEGER NOT NULL, observed_at TEXT NOT NULL,"
            " origin TEXT NOT NULL DEFAULT 'noted', evidence TEXT, PRIMARY KEY (system_address, focus_day))"
        )
        conn.executemany(
            "INSERT INTO system_focus_v35 (system_address, focus_day, star_system, focused, observed_at, origin)"
            " VALUES (?, ?, ?, ?, ?, 'noted')",
            [(a, day, name, focused, at) for (a, day), (name, focused, at) in kept.items()],
        )
        conn.execute("DROP TABLE system_focus")
        conn.execute("ALTER TABLE system_focus_v35 RENAME TO system_focus")
        conn.execute("PRAGMA user_version = 35")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v36(conn: sqlite3.Connection) -> None:
    """Backfill one penalty reading per system and cycle from retained current readings. Prefer the Powerplay state
    at the reading time and fall back to the known system state. Preserve the current-reading table and allow
    interrupted migrations to resume without duplicating entries.
    """
    from emerit.powerplay import cycle_id, parse_timestamp  # import local : le schéma ne dépend pas du reste

    conn.execute(
        "CREATE TABLE IF NOT EXISTS penalty_readings (system_address INTEGER NOT NULL, cycle_id INTEGER NOT NULL,"
        " star_system TEXT, ssp TEXT, bfp TEXT, powerplay_state TEXT, observed_at TEXT NOT NULL, note TEXT,"
        " PRIMARY KEY (system_address, cycle_id))"
    )
    rows = conn.execute(
        "SELECT system_address, star_system, ssp, bfp, cycle_id, observed_at, note FROM system_penalties"
    ).fetchall()
    for address, name, ssp, bfp, cycle, observed_at, note in rows:
        if cycle is None:
            try:
                cycle = cycle_id(parse_timestamp(str(observed_at)))
            except ValueError:
                cycle = 0
        seen = conn.execute(
            "SELECT powerplay_state FROM pp_observations WHERE system_address = ? AND observed_at <= ?"
            " AND powerplay_state IS NOT NULL ORDER BY observed_at DESC LIMIT 1",
            (address, observed_at),
        ).fetchone()
        if seen is None:
            seen = conn.execute("SELECT powerplay_state FROM systems WHERE system_address = ?", (address,)).fetchone()
        conn.execute(
            "INSERT OR IGNORE INTO penalty_readings (system_address, cycle_id, star_system, ssp, bfp, powerplay_state,"
            " observed_at, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (address, int(cycle), name, ssp, bfp, seen[0] if seen is not None else None, observed_at, note),
        )


# Mérites attendus d'une vente si le système avait été la cible du jour (30/09/2026). Les mérites attendus portent
# désormais toute la loi (pénalités du système, cible du jour relevée, avantage d'escadron) : ce second nombre, écrit
# pour les seules ventes de sape dont le jour n'a aucun relevé de ciblage, permet au contrôle d'une vente de dire
# « cible non relevée ? » quand le reçu tombe dessus, sans relire les règles. Table dérivée : la colonne se remplit à la
# reconstruction qui suit (`trials.DERIVE_VERSION`).
DDL_V37 = """
ALTER TABLE sales ADD COLUMN expected_focused REAL;
"""

_AUTO_KEY, _FILTERS_KEY, _FACTION_KEY = "share:auto", "ui:strategy_filters", "ui:strategy_faction"
# les rayons des envois Discord (`strategy.RADIUS_CHOICES`, recopiés : le schéma ne dépend pas du reste)
_RADIUS_CHOICES = (50.0, 100.0, 200.0, 500.0)


def _meta_value(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row is not None and row[0] is not None else None


def migrate_v38(conn: sqlite3.Connection) -> None:
    """Les envois Discord ont leur propre périmètre (décision 8 de la refonte, 01/10/2026) : jusqu'ici, le rayon (portée
    « radius »), la fenêtre de la déstabilisation récente et la faction de l'écran Stratégie changeaient ce qui part. La
    portée (`reach`) disparaît ; les valeurs qu'on avait passent aux réglages Discord (`share:auto`), pour que rien ne
    change au premier lancement :

    - `powerplay.radius_ly` : le rayon de l'écran (`ui:strategy_filters`, s'il est positif) quand la portée valait
      « radius » ou manquait (le défaut), aucun quand elle valait « all » ; un rayon que la fenêtre ne propose pas
      (aucune ne l'écrit) prend le plus petit des siens qui le contient, rien de ce qui partait ne cesse de partir ;
    - `powerplay.window_hours` : la fenêtre de l'écran, telle quelle (validée à l'usage contre les règles, comme
      l'écran la lit) ; `powerplay.center` : ton point de départ, le centre d'avant ; `reach` est retiré ;
    - `bgs.faction` : la faction choisie dans l'écran (`ui:strategy_faction`), sinon rien (celle de l'escadron, comme
      avant).

    Sans `share:auto`, seules ces valeurs s'écrivent (tout reste décoché : cochées plus tard, les alertes se comportent
    comme avant) ; sans aucune d'elles, rien. Un `share:auto` illisible, vide ou qui n'est pas un objet se traite comme
    absent : l'ancien code le lisait comme les réglages par défaut, portée « radius » comprise, et le rayon, la fenêtre
    et la faction de l'écran gouvernaient donc la synthèse partagée à la main ; il n'est remplacé que si l'une de ces
    valeurs existe (rien ne s'y perd : il se lisait déjà comme vide). Déjà migré (rayon ou centre présents), il ne bouge
    pas : idempotente. Ne lit que la table `meta`, n'importe pas les règles ; d'un bloc."""
    import json  # import local : seul ce pas lit du JSON

    conn.execute("BEGIN IMMEDIATE")
    try:
        raw = _meta_value(conn, _AUTO_KEY)
        try:
            filters = json.loads(_meta_value(conn, _FILTERS_KEY) or "{}")
        except ValueError:
            filters = {}
        filters = filters if isinstance(filters, dict) else {}
        radius_value, window_value = filters.get("radius_ly"), filters.get("window_hours")
        radius: float | None = None
        if isinstance(radius_value, int | float) and not isinstance(radius_value, bool) and radius_value > 0:
            radius = next((choice for choice in _RADIUS_CHOICES if choice >= float(radius_value)), None)
        window = (
            window_value
            if isinstance(window_value, int | float) and not isinstance(window_value, bool) and window_value > 0
            else None
        )
        faction = (_meta_value(conn, _FACTION_KEY) or "").strip()
        try:
            loaded = json.loads(raw) if raw else None
        except ValueError:
            loaded = None
        data: dict[str, object] | None = loaded if isinstance(loaded, dict) and loaded else None
        if data is None:  # absent, illisible, vide ou pas un objet : ce que lisait l'ancien code, les défauts
            data = {} if (radius is not None or window is not None or faction) else None
        powerplay = data.get("powerplay") if data is not None else None
        migrated = isinstance(powerplay, dict) and ("radius_ly" in powerplay or "center" in powerplay)
        if data is not None and not migrated:
            powerplay = dict(powerplay) if isinstance(powerplay, dict) else {}
            reach = powerplay.pop("reach", "radius")
            powerplay["radius_ly"] = None if reach == "all" else radius
            powerplay["center"] = "departure"
            if window is not None:
                powerplay["window_hours"] = int(window) if float(window).is_integer() else window
            data["powerplay"] = powerplay
            if faction:
                bgs = data.get("bgs")
                data["bgs"] = {**(bgs if isinstance(bgs, dict) else {}), "faction": faction}
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (_AUTO_KEY, json.dumps(data, ensure_ascii=False, sort_keys=True)),
            )
        conn.execute("PRAGMA user_version = 38")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v39(conn: sqlite3.Connection) -> None:
    """Mark squadron-tag markets in the carrier ID range as carriers, including legacy station rows.

    Some observations have neither docking access nor a callsign. Retain their quotes and exclude stronghold carriers.
    """
    low, high = CARRIER_MARKET_IDS
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table, extra in (("markets", ""), ("stations", ", is_stronghold_carrier = 0, controlling_faction = NULL")):
            rows = conn.execute(
                f"SELECT market_id, station_name FROM {table} WHERE is_carrier = 0"
                " AND market_id >= ? AND market_id < ?",
                (low, high),
            ).fetchall()
            found = [(row[0],) for row in rows if is_squadron_carrier_market(row[0], row[1])]
            conn.executemany(f"UPDATE {table} SET is_carrier = 1{extra} WHERE market_id = ?", found)
        conn.execute("PRAGMA user_version = 39")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


_SQUADRON_HISTORY_KEY = (
    "squadron:history"  # `repo.SQUADRON_HISTORY_META_KEY`, recopié : le schéma ne dépend pas du reste
)


def migrate_v40(conn: sqlite3.Connection) -> None:
    """L'historique des avantages d'escadron (2 octobre 2026) : jusqu'ici, la configuration du moment valait pour tout
    gain postérieur à ton entrée dans l'escadron, et un changement saisi réécrivait le passé. La configuration déclarée
    (`squadron:principal`, `squadron:faction_advantage`, `squadron:faction`) devient la première période de
    l'historique (`squadron:history`), depuis ton entrée relevée dans tes journaux (`squadron:joined_at`, sinon la date
    saisie `squadron:changed_at`) : c'est ce qu'appliquait le code d'avant, rien ne change au premier lancement. Sans
    avantage déclaré ou sans date, rien ne s'écrit ; un historique déjà présent ne bouge pas : idempotente. Ne lit que
    la table `meta` ; d'un bloc."""
    import json  # import local : seul ce pas écrit du JSON

    conn.execute("BEGIN IMMEDIATE")
    try:
        if _meta_value(conn, _SQUADRON_HISTORY_KEY) is None:
            principal = (_meta_value(conn, "squadron:principal") or "").strip()
            advantage = (_meta_value(conn, "squadron:faction_advantage") or "").strip()
            since = (_meta_value(conn, "squadron:joined_at") or _meta_value(conn, "squadron:changed_at") or "").strip()
            if since and (principal or advantage):
                period = {
                    "since": since,
                    "principal": principal,
                    "faction_advantage": advantage,
                    "faction": (_meta_value(conn, "squadron:faction") or "").strip(),
                }
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?)",
                    (_SQUADRON_HISTORY_KEY, json.dumps([period], ensure_ascii=False, sort_keys=True)),
                )
        conn.execute("PRAGMA user_version = 40")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


_V41_COLUMNS = (
    ("vehicle", "vehicle TEXT"),
    ("collections", "collections INTEGER NOT NULL DEFAULT 0"),
    ("rigs", "rigs INTEGER"),
)


def migrate_v41(conn: sqlite3.Connection) -> None:
    """Le minage au sol au Rhino (4 octobre 2026) : le véhicule d'une session (une sortie, de `LaunchSRV` à `DockSRV`),
    ses récoltes pleines (une par cycle de foreuse) et ses foreuses, lues au rythme des récoltes (`[mining.rhino]`).
    Table dérivée, refaite par la dérivation : rien à recopier. N'ajoute que les colonnes absentes : idempotente ; d'un
    bloc."""
    present = {str(row[1]) for row in conn.execute("PRAGMA table_info(mining_sessions)")}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for name, column in _V41_COLUMNS:
            if name not in present:
                conn.execute(f"ALTER TABLE mining_sessions ADD COLUMN {column}")
        conn.execute("PRAGMA user_version = 41")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


_WEBHOOK_KEYS = {
    "powerplay": "share:webhook:powerplay",
    "bgs": "share:webhook:bgs",
    "activity": "share:webhook:activity",
}
_LANGUAGE_KEYS = {kind: f"share:language:{kind}" for kind in _WEBHOOK_KEYS}


def migrate_v42(conn: sqlite3.Connection) -> None:
    """Une langue par salon Discord : un salon déjà relié et
    sans langue prend celle de tout ce qu'il a reçu, le français pour Powerplay et BGS, la langue de l'interface pour le
    Bilan (`ui:language`, celle que son rapport suit depuis C1). Au premier lancement, rien ne change de ce qui part ;
    un salon sans webhook n'en reçoit pas (sa langue se fixe quand on le relie). D'un bloc ; idempotente."""
    from emerit import i18n

    conn.execute("BEGIN IMMEDIATE")
    try:
        interface = i18n.choose(_meta_value(conn, "ui:language"))
        for kind, key in _WEBHOOK_KEYS.items():
            if not _meta_value(conn, key) or _meta_value(conn, _LANGUAGE_KEYS[kind]):
                continue
            language = interface if kind == "activity" else i18n.SOURCE_LANGUAGE
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (_LANGUAGE_KEYS[kind], language))
        conn.execute("PRAGMA user_version = 42")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# Emplacements d'extraction au sol (D215, 5 octobre 2026) : les positions notées sur un corps (la première tonne de
# chaque récolte du Rhino, lue dans `Status.json` ; un « Noter ici »), une ligne par récolte et non par tonne ; et les
# emplacements que tu numérotes, leurs minerais (minerai, nombre de gisements, taille), leur état et ta note.
DDL_V43 = """
CREATE TABLE IF NOT EXISTS ground_samples (
    at TEXT NOT NULL,
    reason TEXT NOT NULL,
    system_address INTEGER,
    body_name TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    altitude REAL,
    heading REAL,
    radius REAL,
    vehicle TEXT,
    commodity TEXT,
    tonnes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (at, reason)
);
CREATE INDEX IF NOT EXISTS idx_ground_samples_body ON ground_samples (system_address, body_name, at);
CREATE TABLE IF NOT EXISTS ground_spots (
    id INTEGER PRIMARY KEY,
    system_address INTEGER NOT NULL,
    body_name TEXT NOT NULL,
    number INTEGER,
    latitude REAL,
    longitude REAL,
    deposits TEXT NOT NULL DEFAULT '[]',
    state TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ground_spots_number
    ON ground_spots (system_address, body_name, number) WHERE number IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ground_spots_body ON ground_spots (system_address, body_name);
"""


_V44_COLUMNS = (
    ("ejected", "ejected TEXT NOT NULL DEFAULT '{}'"),
    ("hold_full_at", "hold_full_at TEXT"),
)


def migrate_v44(conn: sqlite3.Connection) -> None:
    """Le Rhino et la soute du vaisseau (D216, 5 octobre 2026) : le minerai qu'une session a raffiné puis largué, par
    marchandise, et l'instant où le vaisseau et le Rhino portaient ensemble ce que la soute du vaisseau peut prendre
    (le Rhino ne s'amarre qu'avec ce qui y tient). Table dérivée, refaite par la dérivation : rien à recopier. N'ajoute
    que les colonnes absentes : idempotente ; d'un bloc."""
    present = {str(row[1]) for row in conn.execute("PRAGMA table_info(mining_sessions)")}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for name, column in _V44_COLUMNS:
            if name not in present:
                conn.execute(f"ALTER TABLE mining_sessions ADD COLUMN {column}")
        conn.execute("PRAGMA user_version = 44")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


_V45_COLUMNS = (
    ("first_tonne_at", "first_tonne_at TEXT"),
    ("last_tonne_at", "last_tonne_at TEXT"),
)


def migrate_v45(conn: sqlite3.Connection) -> None:
    """La boucle au Rhino à la soute du vaisseau (D217, 6 octobre 2026) : l'instant de la première et de la dernière
    tonne d'une session, de quoi lire une sortie du Rhino en trois temps (installation, travail, retour à bord). Table
    dérivée, refaite par la dérivation : rien à recopier. N'ajoute que les colonnes absentes : idempotente ; d'un
    bloc."""
    present = {str(row[1]) for row in conn.execute("PRAGMA table_info(mining_sessions)")}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for name, column in _V45_COLUMNS:
            if name not in present:
                conn.execute(f"ALTER TABLE mining_sessions ADD COLUMN {column}")
        conn.execute("PRAGMA user_version = 45")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v46(conn: sqlite3.Connection) -> None:
    """La langue d'un salon Discord suit celle de ton client de jeu (D226, 6 octobre 2026 : « Tu peux matcher la langue
    discord avec la langue choisie en jeu ») : celles que la liaison (C3) ou la migration 42 avaient fixées s'effacent,
    et chaque salon parle désormais la langue de ton jeu tant que tu ne lui en choisis pas une. Idempotente ; d'un
    bloc."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for key in _LANGUAGE_KEYS.values():
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        conn.execute("PRAGMA user_version = 46")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# Le relevé au sol, du corps au gisement : les gisements que tu
# notes (au scanner du Rhino, « + Gisement » ou « Noter ici »), et les captures d'écran (F10) prises pendant une sortie,
# le point GPS d'un gisement à qualifier (minerai vide) ; les sorties du Rhino lancées sur le corps du dernier
# emplacement ciblé depuis le vaisseau, dans l'heure, qui portent son numéro (leurs récoltes lui reviennent à toute
# distance ; `spot_id`, l'emplacement trouvé ou créé à leur première récolte). Les gisements de tes récoltes ne s'y
# recopient pas : ils se déduisent des positions de `ground_samples`.
DDL_V47 = """
CREATE TABLE IF NOT EXISTS ground_deposits (
    id INTEGER PRIMARY KEY,
    system_address INTEGER NOT NULL,
    body_name TEXT NOT NULL,
    spot_id INTEGER,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    radius REAL,
    commodity TEXT,
    size TEXT,
    count INTEGER,
    source TEXT NOT NULL DEFAULT 'scanner',
    state TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ground_deposits_body ON ground_deposits (system_address, body_name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ground_deposits_capture
    ON ground_deposits (system_address, created_at) WHERE source = 'screenshot';
CREATE TABLE IF NOT EXISTS ground_sorties (
    launched_at TEXT PRIMARY KEY,
    system_address INTEGER NOT NULL,
    body_name TEXT NOT NULL,
    number INTEGER NOT NULL,
    ended_at TEXT,
    spot_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ground_sorties_body ON ground_sorties (system_address, body_name, launched_at);
"""


def migrate_v47(conn: sqlite3.Connection) -> None:
    """Le relevé au sol (D229) : les tables `ground_deposits` et `ground_sorties`, vides (rien à recopier : les
    gisements de tes récoltes se déduisent de `ground_samples`). Idempotente (`IF NOT EXISTS`) ; d'un bloc."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in DDL_V47.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 47")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# Deposit letters persist after removal. The anchor identifies a recorded deposit, qualified screenshot or first
# harvest within its home location. Preserve letters assigned before this migration on the first ground write.
DDL_V48 = """
CREATE TABLE IF NOT EXISTS ground_letters (
    system_address INTEGER NOT NULL,
    body_name TEXT NOT NULL,
    home TEXT NOT NULL,
    letter TEXT NOT NULL,
    anchor TEXT NOT NULL,
    given_at TEXT NOT NULL,
    PRIMARY KEY (system_address, body_name, home, letter)
);
CREATE INDEX IF NOT EXISTS idx_ground_letters_anchor ON ground_letters (system_address, body_name, anchor);
"""


def migrate_v48(conn: sqlite3.Connection) -> None:
    """Les lettres des gisements au sol (D232) : la table `ground_letters`, vide (les lettres d'aujourd'hui s'y gardent
    à la première écriture du sol, dans l'ordre où l'affichage les donnait : rien ne change à l'écran). Aucune autre
    table touchée. Idempotente (`IF NOT EXISTS`) ; d'un bloc."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in DDL_V48.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 48")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


DDL_V49 = """
ALTER TABLE ground_deposits ADD COLUMN capture_separate INTEGER NOT NULL DEFAULT 0;
"""


def migrate_v49(conn: sqlite3.Connection) -> None:
    """Keep an explicitly separate screenshot separate after refresh, restart and qualification."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ground_deposits)")}
        if "capture_separate" not in columns:
            conn.execute(DDL_V49)
        conn.execute("PRAGMA user_version = 49")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v50(conn: sqlite3.Connection) -> None:
    """Index private native fleet ownership without copying equipment payloads."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table, name, kind in (
            ("journal_events", "commander_scope", "TEXT"),
            ("journal_events", "fleet_ship_id", "INTEGER"),
            ("journal_files", "commander_scope", "TEXT"),
        ):
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if name not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS journal_fleet_context ON journal_events"
            " (commander_scope, event, timestamp DESC, file_id DESC, line_no DESC, event_id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS journal_fleet_loadout ON journal_events"
            " (commander_scope, fleet_ship_id, timestamp DESC, file_id DESC, line_no DESC, event_id DESC)"
            " WHERE event='Loadout'"
        )
        conn.execute("PRAGMA user_version = 50")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v51(conn: sqlite3.Connection) -> None:
    """Add nullable event-level prospect evidence without rewriting old sessions."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version not in (50, 51):
            raise RuntimeError(f"Unexpected schema version for migration 51: {version}")
        columns = {row[1] for row in conn.execute("PRAGMA table_xinfo(mining_sessions)")}
        existing = next((name for name in columns if name.casefold() == "prospect_event_summary"), None)
        if existing is None:
            conn.execute("ALTER TABLE mining_sessions ADD COLUMN prospect_event_summary TEXT")
        else:
            # Partial repairs are admitted only when their complete table DDL is
            # identical to the version produced by the canonical migrations.
            # PRAGMA column metadata alone cannot detect CHECK or COLLATE.
            expected = _canonical_session_sql(include_vehicle_launch="vehicle_launched_at" in columns)
            actual = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'mining_sessions'"
            ).fetchone()
            if existing != "prospect_event_summary" or actual is None or actual[0] != expected:
                raise RuntimeError("Noncanonical prospect evidence column in migration 51")
        conn.execute("PRAGMA user_version = 51")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _canonical_session_sql(*, include_vehicle_launch: bool = False) -> str:
    """Construct the expected migration result without reading user data."""
    fresh = sqlite3.connect(":memory:", isolation_level=None)
    try:
        fresh.execute("PRAGMA foreign_keys=ON")
        for version in range(1, 51):
            migration = MIGRATIONS[version]
            if callable(migration):
                migration(fresh)
            else:
                fresh.executescript(migration)
            fresh.execute(f"PRAGMA user_version = {version}")
        fresh.execute("ALTER TABLE mining_sessions ADD COLUMN prospect_event_summary TEXT")
        if include_vehicle_launch:
            fresh.execute("ALTER TABLE mining_sessions ADD COLUMN vehicle_launched_at TEXT")
        row = fresh.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'mining_sessions'"
        ).fetchone()
        if row is None:
            raise RuntimeError("Canonical mining sessions schema unavailable")
        return str(row[0])
    finally:
        fresh.close()


DDL_V52 = """
CREATE INDEX IF NOT EXISTS ix_market_latest_commodity_date
ON market_observations (commodity, observed_at DESC, market_id)
WHERE is_latest = 1 AND buy_price > 0 AND supply > 0;
"""


BUYER_INDEX = "ix_market_latest_buyer_commodity_date"
BUYER_INDEX_SQL = (
    "CREATE INDEX ix_market_latest_buyer_commodity_date "
    "ON market_observations (commodity, observed_at DESC, market_id ASC, obs_id DESC) "
    "WHERE is_latest = 1 AND sell_price > 0"
)


def _assert_buyer_index(conn: sqlite3.Connection) -> None:
    """Refuse a missing or noncanonical buyer index rather than silently repairing it."""
    obj = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name = ? COLLATE NOCASE", (BUYER_INDEX,)
    ).fetchone()
    if obj is None or tuple(obj) != ("index", BUYER_INDEX, "market_observations", BUYER_INDEX_SQL):
        raise RuntimeError("Missing or noncanonical rare buyer index")
    indexes = [tuple(row) for row in conn.execute("PRAGMA index_list(market_observations)") if row[1] == BUYER_INDEX]
    if len(indexes) != 1 or indexes[0][2:] != (0, "c", 1):
        raise RuntimeError("Missing or noncanonical rare buyer index")
    columns = [tuple(row)[2:] for row in conn.execute("PRAGMA index_xinfo(ix_market_latest_buyer_commodity_date)")]
    if columns != [
        ("commodity", 0, "BINARY", 1),
        ("observed_at", 1, "BINARY", 1),
        ("market_id", 0, "BINARY", 1),
        ("obs_id", 1, "BINARY", 1),
        (None, 0, "BINARY", 0),
    ]:
        raise RuntimeError("Missing or noncanonical rare buyer index")


def migrate_v53(conn: sqlite3.Connection) -> None:
    """Create the buyer index and advance the version in one write transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version not in (52, 53):
            raise RuntimeError(f"Unexpected schema version for migration 53: {version}")
        existing = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ? COLLATE NOCASE", (BUYER_INDEX,)).fetchone()
        if existing is None and version == 52:
            conn.execute(BUYER_INDEX_SQL)
        _assert_buyer_index(conn)
        conn.execute("PRAGMA user_version = 53")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# Only valid JSON participates in the fast indexes. An invalid row remains
# writable and makes the page reader use the original, unfiltered query.
CANDIDATE_SORT_INDEX_SQL = {
    "ix_candidates_invalid_json": (
        "CREATE INDEX ix_candidates_invalid_json ON candidates (run_id) WHERE json_valid(evidence) IS NOT 1"
    ),
    **{
        f"ix_candidates_{key}_{suffix}": (
            f"CREATE INDEX ix_candidates_{key}_{suffix} ON candidates (run_id, "
            f"(json_extract(evidence, '$.{field}')) IS NULL, "
            f"json_extract(evidence, '$.{field}') {direction}, rank, candidate_id) WHERE json_valid(evidence)"
        )
        for key, field in (("rate", "system_factor"), ("score", "merits_per_hour_est"))
        for suffix, direction in (("asc", "ASC"), ("desc", "DESC"))
    },
}


SHIP_SORT_INDEX_SQL = {
    f"ix_candidates_ship_{suffix}": (
        f"CREATE INDEX ix_candidates_ship_{suffix} ON candidates (run_id, "
        "(json_extract(evidence, '$.best_ship_sort')) IS NULL, "
        f"json_extract(evidence, '$.best_ship_sort') {direction}, rank, candidate_id) WHERE json_valid(evidence)"
    )
    for suffix, direction in (("asc", "ASC"), ("desc", "DESC"))
}


def _assert_candidate_sort_indexes(
    conn: sqlite3.Connection, indexes: dict[str, str] = CANDIDATE_SORT_INDEX_SQL
) -> None:
    """Refuse noncanonical or missing indexes when the schema claims to have them."""
    for name, expected in indexes.items():
        found = conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        if found is None or tuple(found) != ("index", name, "candidates", expected):
            raise RuntimeError("Missing or noncanonical candidate sort index")


def migrate_v54(conn: sqlite3.Connection) -> None:
    """Add safe partial sort indexes atomically, including a malformed-JSON sentinel."""
    _install_sort_indexes(conn, 54, CANDIDATE_SORT_INDEX_SQL)


def migrate_v56(conn: sqlite3.Connection) -> None:
    """Index the recorded winning ship, keeping older and malformed rows readable."""
    _install_sort_indexes(conn, SHIP_SORT_INDEX_VERSION, SHIP_SORT_INDEX_SQL)


def _install_sort_indexes(conn: sqlite3.Connection, target: int, indexes: dict[str, str]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version not in (target - 1, target):
            raise RuntimeError(f"Unexpected schema version for migration {target}: {version}")
        for name, statement in indexes.items():
            existing = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
            if existing is None and version == target - 1:
                conn.execute(statement)
        _assert_candidate_sort_indexes(conn, indexes)
        conn.execute(f"PRAGMA user_version = {target}")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


DDL_V55 = """
CREATE TABLE IF NOT EXISTS discord_alert_intents (
    attempt_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    webhook_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    alert_key TEXT NOT NULL,
    system_address INTEGER,
    label TEXT NOT NULL,
    headline TEXT,
    level INTEGER NOT NULL,
    cycle_id INTEGER,
    reason TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    PRIMARY KEY (kind, alert_key)
);
CREATE INDEX IF NOT EXISTS ix_discord_alert_intents_attempt ON discord_alert_intents(attempt_id);
"""


def migrate_v57(conn: sqlite3.Connection) -> None:
    """Keep future faction-state witnesses distinct from ambiguous historical defaults."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (56, 57):
            raise RuntimeError(f"Unexpected schema version for migration 57: {version}")
        for table, column in (
            ("system_factions", "active_states_observed"),
            ("faction_history", "active_states_observed"),
            ("stations", "faction_state_observed"),
        ):
            if column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")
        conn.execute("PRAGMA user_version = 57")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v58(conn: sqlite3.Connection) -> None:
    """Recover coverage only from a retained, matching native observation."""
    from emerit import ring_hotspots
    from emerit.powerplay import iso_utc, parse_timestamp

    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (57, 58):
            raise RuntimeError(f"Unexpected schema version for migration 58: {version}")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ring_signals)")}
        if "coverage" not in columns:
            conn.execute("ALTER TABLE ring_signals ADD COLUMN coverage TEXT")
        if "later_positives" not in columns:
            conn.execute("ALTER TABLE ring_signals ADD COLUMN later_positives TEXT")
        candidates = {
            (address, body_id, name.casefold()): (stamp, json.loads(signals))
            for address, body_id, name, stamp, signals in conn.execute(
                "SELECT system_address,body_id,body_name,observed_at,signals FROM ring_signals"
                " WHERE source='journal' AND coverage IS NULL AND json_valid(signals)"
            )
            if ring_hotspots.exact_identity(address, body_id, name)
        }
        scans, lists, matches, conflicts = set(), set(), set(), set()
        events = (
            conn.execute("SELECT payload FROM journal_events WHERE event IN ('SAAScanComplete','SAASignalsFound')")
            if candidates
            else ()
        )
        for (payload,) in events:
            try:
                ev = json.loads(payload)
                if not isinstance(ev, dict) or not ring_hotspots.exact_identity(
                    ev.get("SystemAddress"), ev.get("BodyID"), ev.get("BodyName")
                ):
                    continue
                key = ev["SystemAddress"], ev["BodyID"], ev["BodyName"].casefold()
                if key not in candidates or not isinstance(ev.get("timestamp"), str):
                    continue
                stamp = iso_utc(parse_timestamp(ev["timestamp"]))
            except (TypeError, ValueError, OverflowError):
                continue
            row_stamp, stored = candidates[key]
            if ev.get("event") == "SAAScanComplete":
                if row_stamp == stamp and stored == {}:
                    scans.add(key)
            elif ev.get("event") == "SAASignalsFound":
                lists.add(key)
                signals, complete = ring_hotspots.native_signals(ev.get("Signals"))
                if row_stamp == stamp and complete and signals == stored:
                    matches.add(key)
                elif (
                    stamp >= row_stamp
                    and isinstance(stored, dict)
                    and (complete and signals != stored or signals.keys() - stored.keys())
                ):
                    conflicts.add(key)
        # ScanComplete alone produced the historical empty marker. A malformed
        # native list for the same identity prevents us treating silence as empty.
        updates = {key: "local_scan" for key in scans - lists}
        updates.update(dict.fromkeys(matches, "complete"))
        updates.update(dict.fromkeys(conflicts, "conflicting"))
        for (address, body_id, _), state in updates.items():
            conn.execute(
                "UPDATE ring_signals SET coverage=? WHERE system_address=? AND body_id=?",
                (state, address, body_id),
            )
        conn.execute("PRAGMA user_version = 58")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v59(conn: sqlite3.Connection) -> None:
    """Keep the observed SRV launch shared by the mining segments of a physical sortie."""
    addition = "ALTER TABLE mining_sessions ADD COLUMN vehicle_launched_at TEXT"
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (58, 59):
            raise RuntimeError(f"Unexpected schema version for migration 59: {version}")
        columns = {r[1].casefold() for r in conn.execute("PRAGMA table_xinfo(mining_sessions)")}
        if "vehicle_launched_at" not in columns:
            conn.execute(addition)
        else:
            sql = "SELECT sql FROM sqlite_master WHERE type='table' AND name='mining_sessions'"
            if conn.execute(sql).fetchone()[0] != _canonical_session_sql(include_vehicle_launch=True):
                raise RuntimeError("Noncanonical vehicle launch column in migration 59")
        conn.execute("PRAGMA user_version = 59")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v60(conn: sqlite3.Connection) -> None:
    """Remember why an observed merit award could not be uniquely assigned to a mineral sale."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (59, 60):
            raise RuntimeError(f"Unexpected schema version for migration 60: {version}")
        column = next(
            (r for r in conn.execute("PRAGMA table_xinfo(sales)") if r[1].casefold() == "donation_overlap"), None
        )
        if column is None:
            conn.execute("ALTER TABLE sales ADD COLUMN donation_overlap INTEGER")
        elif tuple(column)[1:] != ("donation_overlap", "INTEGER", 0, None, 0, 0) or not conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='sales'"
        ).fetchone()[0].endswith(", donation_overlap INTEGER)"):
            raise RuntimeError("Incompatible donation overlap column in migration 60")
        conn.execute("PRAGMA user_version = 60")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


DDL_GROUND_RESUMPTIONS = (
    "CREATE TABLE ground_sortie_resumptions ("
    "launched_at TEXT NOT NULL REFERENCES ground_sorties(launched_at) ON DELETE CASCADE,"
    "resumed_at TEXT NOT NULL,ended_at TEXT,PRIMARY KEY (launched_at,resumed_at))"
)


def migrate_v61(conn: sqlite3.Connection) -> None:
    """Keep a numbered sortie's confirmed resumptions separate from time spent away."""
    from emerit.storage import ground_resumptions

    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (60, 61):
            raise RuntimeError(f"Unexpected schema version for migration 61: {version}")
        existing = conn.execute("SELECT sql FROM sqlite_master WHERE name='ground_sortie_resumptions'").fetchone()
        if existing is None:
            conn.execute(DDL_GROUND_RESUMPTIONS)
        elif existing[0] != DDL_GROUND_RESUMPTIONS:
            raise RuntimeError("Incompatible surface sortie intervals in migration 61")
        for table in ("ground_samples", "ground_deposits"):
            columns = {r[1]: r for r in conn.execute(f"PRAGMA table_xinfo({table})")}
            if "sortie_interval" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN sortie_interval TEXT")
                continue
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
            canonical = sql.casefold().count("sortie_interval") == 1 and re.search(
                r",\s*sortie_interval\s+TEXT\s*[,)]", sql, re.IGNORECASE
            )
            if not canonical or tuple(columns["sortie_interval"])[1:] != ("sortie_interval", "TEXT", 0, None, 0, 0):
                raise RuntimeError("Incompatible surface observation interval in migration 61")
        if version == 60:
            ground_resumptions.recover_numbered_intervals(conn)
        conn.execute("PRAGMA user_version = 61")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v62(conn: sqlite3.Connection) -> None:
    """Remember which power the player marked for a focus day. Older notes retain their original evidence."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (61, 62):
            raise RuntimeError(f"Unexpected schema version for migration 62: {version}")
        columns = {row[1]: row for row in conn.execute("PRAGMA table_xinfo(system_focus)")}
        if "power" not in columns:
            conn.execute("ALTER TABLE system_focus ADD COLUMN power TEXT")
        elif str(columns["power"][2]).upper() != "TEXT" or any(columns["power"][i] for i in (3, 4, 5, 6)):
            raise RuntimeError("Incompatible focus owner column in migration 62")
        conn.execute("PRAGMA user_version = 62")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _fleet_triggers_v63() -> Iterator[tuple[str, str]]:
    """Yield the original migration DDL, shared with the ranking display writer."""
    events = (
        "('LoadGame','ClearSavedGame','NewCommander','StoredShips','ShipyardBuy','ShipyardSell',"
        "'ShipyardTransfer','SetUserShipName','SellShipOnRebuy','ShipyardSwap','ShipyardNew','Died',"
        "'Resurrect','GameModeChange','Loadout','LaunchSRV','SRVDestroyed','PowerplayDeliver')"
    )
    keys = (
        "('fleet:dataset_id','ui:ship_roles','ui:mining_methods','ui:required_pad',"
        "'ui:mining_capacity','ship:cargo_capacity')"
    )
    triggers = (
        ("journal_events", "event", events),
        ("meta", "key", keys),
        ("journal_files", None, None),
    )
    for table, column, values in triggers:
        for action, qualifiers in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
            condition = ""
            if column is not None:
                matches = " OR ".join(f"{qualifier}.{column} IN {values}" for qualifier in qualifiers)
                condition = f" WHEN ({matches})"
                if table == "meta" and action == "UPDATE":
                    condition += " AND (OLD.key IS NOT NEW.key OR OLD.value IS NOT NEW.value)"
                elif table == "journal_events" and action == "UPDATE":
                    fleet_fields = (
                        "event_id",
                        "file_id",
                        "line_no",
                        "timestamp",
                        "event",
                        "commander_scope",
                        "fleet_ship_id",
                        "payload",
                    )
                    condition += " AND (" + " OR ".join(f"OLD.{name} IS NOT NEW.{name}" for name in fleet_fields) + ")"
            elif action == "UPDATE":
                # Advancing a journal's read offset or timestamp leaves the ship references intact.
                condition = " WHEN OLD.file_id IS NOT NEW.file_id OR OLD.file_name IS NOT NEW.file_name"
            yield (
                table,
                (
                    f"CREATE TRIGGER IF NOT EXISTS fleet_revision_{table}_{action.lower()} AFTER {action} ON {table}"
                    f"{condition} BEGIN UPDATE fleet_input_revision SET revision=revision+1 WHERE id=1; END"
                ),
            )
    # REPLACE can remove another row silently when the writer has recursive_triggers off.
    # Inspect just the two unique journal keys and the implicit meta rowid before they change.
    for table, identities, relevant in (
        (
            "journal_events",
            "(event_id=NEW.event_id OR (file_id=NEW.file_id AND line_no=NEW.line_no))",
            f"event IN {events}",
        ),
        ("meta", "rowid=NEW.rowid", f"key IN {keys}"),
    ):
        for action in ("INSERT", "UPDATE"):
            changed_key = ""
            if action == "UPDATE" and table == "journal_events":
                changed_key = (
                    "(OLD.event_id!=NEW.event_id OR OLD.file_id!=NEW.file_id OR OLD.line_no!=NEW.line_no) AND "
                )
            elif action == "UPDATE":
                changed_key = "OLD.rowid!=NEW.rowid AND "
            yield (
                table,
                (
                    f"CREATE TRIGGER IF NOT EXISTS fleet_revision_{table}_replace_{action.lower()} "
                    f"BEFORE {action} ON {table}"
                    f" WHEN {changed_key}(NEW.{relevant}) IS NOT TRUE"
                    f" AND EXISTS (SELECT 1 FROM {table} WHERE {identities} AND {relevant})"
                    " BEGIN UPDATE fleet_input_revision SET revision=revision+1 WHERE id=1; END"
                ),
            )


FLEET_META_TRIGGERS_V63 = frozenset(
    sql.replace("CREATE TRIGGER IF NOT EXISTS", "CREATE TRIGGER", 1)
    for table, sql in _fleet_triggers_v63()
    if table == "meta"
)


def migrate_v63(conn: sqlite3.Connection) -> None:
    """Track committed fleet inputs independently of unrelated market writes."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (62, 63):
            raise RuntimeError("Unexpected schema version for migration 63")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS fleet_input_revision "
            "(id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL "
            "CHECK(typeof(revision)='integer' AND revision>=0))"
        )
        conn.execute("INSERT OR IGNORE INTO fleet_input_revision(id,revision) VALUES(1,0)")
        for _table, sql in _fleet_triggers_v63():
            conn.execute(sql)
        conn.execute("PRAGMA user_version = 63")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v64(conn: sqlite3.Connection) -> None:
    """Index the existing Unicode faction spelling without depending on a writer-side SQL function."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (63, 64):
            raise RuntimeError(f"Unexpected schema version for migration 64: {version}")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(system_factions)")}
        if "faction_key" not in columns:
            conn.execute("ALTER TABLE system_factions ADD COLUMN faction_key TEXT")
        conn.create_function("emerit_migrate_faction_key", 1, faction_key, deterministic=True)
        try:
            conn.execute(
                "UPDATE system_factions SET faction_key = emerit_migrate_faction_key(faction) WHERE faction_key IS NULL"
            )
        finally:
            conn.create_function("emerit_migrate_faction_key", 1, None)
        conn.execute("CREATE INDEX IF NOT EXISTS ix_system_factions_key ON system_factions(faction_key, faction)")
        # Plain SQL writers can omit the key. A renamed row uses the same lookup fallback.
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS system_factions_rename_key AFTER UPDATE OF faction ON system_factions"
            " WHEN NEW.faction IS NOT OLD.faction AND NEW.faction_key IS NOT NULL"
            " BEGIN UPDATE system_factions SET faction_key=NULL"
            " WHERE system_address=NEW.system_address AND faction=NEW.faction; END"
        )
        conn.execute("PRAGMA user_version = 64")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v65(conn: sqlite3.Connection) -> None:
    """Give each journal snapshot a token shared by its readers, including after restoring a database copy."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (64, 65):
            raise RuntimeError(f"Unexpected schema version for migration 65: {version}")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS journal_event_revision ("
            "id INTEGER PRIMARY KEY CHECK(id=1), token BLOB NOT NULL CHECK(typeof(token)='blob' AND length(token)=16))"
        )
        conn.execute("INSERT OR IGNORE INTO journal_event_revision VALUES(1, randomblob(16))")
        # REPLACE can evict a mining event and insert an entirely different kind in its place.
        for operation in ("INSERT", "UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS journal_event_revision_{operation.lower()}"
                f" AFTER {operation} ON journal_events"
                " BEGIN UPDATE journal_event_revision SET token=randomblob(16) WHERE id=1; END"
            )
        conn.execute("PRAGMA user_version = 65")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


UNKNOWN_STOCK_INDEX = "ix_market_latest_unknown_stock"


def migrate_v66(conn: sqlite3.Connection) -> None:
    """Index current offers with unreported stock alongside the stocked-offer index."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (65, 66):
            raise RuntimeError(f"Unexpected schema version for migration 66: {version}")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS {UNKNOWN_STOCK_INDEX} ON market_observations "
            "(commodity, observed_at DESC, market_id) WHERE is_latest=1 AND buy_price>0 AND supply IS NULL"
        )
        conn.execute("PRAGMA user_version = 66")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v67(conn: sqlite3.Connection) -> None:
    """Retain complete legacy archive rows that predate the system's current faction roster."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (66, 67):
            raise RuntimeError(f"Unexpected schema version for migration 67: {version}")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS superseded_faction_presences ("
            "system_address INTEGER NOT NULL, faction TEXT NOT NULL, influence REAL, state TEXT,"
            " active_states TEXT, pending_states TEXT, recovering_states TEXT, observed_at TEXT NOT NULL,"
            " source TEXT, active_states_observed INTEGER, faction_key TEXT,"
            " PRIMARY KEY (system_address, faction, observed_at))"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_faction_history_system_last"
            " ON faction_history (system_address, faction, last_seen_at, first_seen_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_conflict_history_system_last"
            " ON conflict_history (system_address, faction1, faction2, last_seen_at, first_seen_at)"
        )
        if version == 66:
            columns = (
                "system_address, faction, influence, state, active_states, pending_states, recovering_states,"
                " observed_at, source, active_states_observed, faction_key"
            )
            # These writers date every member of a complete roster. Equal stamps,
            # unknown origins and noncanonical legacy dates cannot prove a departure.
            superseded = (
                "old.source = 'archive'"
                " AND old.observed_at = strftime('%Y-%m-%dT%H:%M:%SZ', old.observed_at)"
                " AND EXISTS (SELECT 1 FROM system_factions AS newer WHERE newer.system_address = old.system_address"
                " AND newer.observed_at > old.observed_at AND newer.source IN ('archive','eddn','journal','spansh')"
                " AND newer.observed_at = strftime('%Y-%m-%dT%H:%M:%SZ', newer.observed_at))"
            )
            conn.execute(
                f"INSERT INTO superseded_faction_presences ({columns})"
                f" SELECT {columns} FROM system_factions AS old WHERE {superseded}"
            )
            conn.execute(f"DELETE FROM system_factions AS old WHERE {superseded}")
        conn.execute("PRAGMA user_version = 67")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v68(conn: sqlite3.Connection) -> None:
    """Schedule a bounded local check of legacy archive coverage for each active zone."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (67, 68):
            raise RuntimeError(f"Unexpected schema version for migration 68: {version}")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS archive_zone_replays (power TEXT NOT NULL, day TEXT NOT NULL,"
            " addresses TEXT, read_mask INTEGER NOT NULL DEFAULT 0, generation BLOB NOT NULL DEFAULT (randomblob(16)),"
            " PRIMARY KEY (power, day)) WITHOUT ROWID"
        )
        if "zone_revision" not in {row[1] for row in conn.execute("PRAGMA table_info(tracked_powers)")}:
            conn.execute("ALTER TABLE tracked_powers ADD COLUMN zone_revision INTEGER NOT NULL DEFAULT 0")
        if version == 67:
            # The old receipts contain no membership snapshot. The next scheduled
            # pass checks the current zones against the available local files.
            conn.execute(
                "INSERT INTO archive_zone_replays(power, day)"
                " SELECT power, day FROM (SELECT a.power, a.day,"
                " row_number() OVER (PARTITION BY a.power ORDER BY a.day DESC) AS ordinal"
                " FROM archive_days a JOIN tracked_powers p ON p.power=a.power"
                " WHERE p.active=1 AND p.zone_computed_at IS NOT NULL"
                " AND a.day=strftime('%Y-%m-%d', a.day)) WHERE ordinal<=14"
                " ON CONFLICT(power,day) DO NOTHING"
            )
        conn.execute("PRAGMA user_version = 68")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v69(conn: sqlite3.Connection) -> None:
    """Recheck retained local files for dated state evidence previously skipped inside a partial run."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (68, 69):
            raise RuntimeError(f"Unexpected schema version for migration 69: {version}")
        if version == 68:
            conn.execute(
                "WITH affected AS MATERIALIZED (SELECT p.power FROM tracked_powers p"
                " WHERE p.active=1 AND p.zone_computed_at IS NOT NULL AND EXISTS"
                " (SELECT 1 FROM tracked_zone z JOIN faction_history h ON h.system_address=z.system_address"
                " WHERE z.power=p.power)),"
                " days AS (SELECT a.power,a.day,row_number() OVER (PARTITION BY a.power ORDER BY a.day DESC) AS n"
                " FROM archive_days a JOIN affected USING(power) WHERE a.day=strftime('%Y-%m-%d', a.day))"
                " INSERT INTO archive_zone_replays(power,day) SELECT power,day FROM days WHERE n<=14"
                " ON CONFLICT(power,day) DO UPDATE SET addresses=NULL,read_mask=0,generation=randomblob(16)"
            )
        conn.execute("PRAGMA user_version = 69")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


DDL_V70 = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS current_faction_state_evidence (
    system_address INTEGER NOT NULL,
    faction TEXT NOT NULL,
    market_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    states TEXT NOT NULL,
    complete INTEGER NOT NULL,
    contested INTEGER NOT NULL,
    PRIMARY KEY(system_address, faction, market_id)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS clear_departed_faction_evidence AFTER DELETE ON system_factions BEGIN
    DELETE FROM current_faction_state_evidence
    WHERE system_address=OLD.system_address AND faction=OLD.faction AND market_id=0;
END;
CREATE TRIGGER IF NOT EXISTS expire_jump_state_evidence AFTER UPDATE OF observed_at ON system_factions
WHEN NEW.observed_at IS NOT OLD.observed_at BEGIN
    DELETE FROM current_faction_state_evidence
    WHERE system_address=OLD.system_address AND faction=OLD.faction AND market_id=0;
END;
CREATE TRIGGER IF NOT EXISTS expire_port_state_evidence AFTER UPDATE OF faction_state_at ON stations
WHEN NEW.faction_state_at IS NOT OLD.faction_state_at BEGIN
    DELETE FROM current_faction_state_evidence
    WHERE system_address=OLD.system_address AND faction=OLD.controlling_faction AND market_id=OLD.market_id;
END;
CREATE TRIGGER IF NOT EXISTS clear_changed_port_faction AFTER UPDATE OF controlling_faction,system_address ON stations
WHEN OLD.controlling_faction IS NOT NULL AND (NEW.controlling_faction IS NOT OLD.controlling_faction
    OR NEW.system_address IS NOT OLD.system_address) BEGIN
    DELETE FROM current_faction_state_evidence
    WHERE system_address=OLD.system_address AND faction=OLD.controlling_faction AND market_id=OLD.market_id;
    UPDATE stations SET faction_state=NULL,faction_state_at=NULL,faction_state_observed=NULL
    WHERE market_id=NEW.market_id;
END;
CREATE TRIGGER IF NOT EXISTS clear_removed_port_evidence AFTER DELETE ON stations BEGIN
    DELETE FROM current_faction_state_evidence
    WHERE system_address=OLD.system_address AND faction=OLD.controlling_faction AND market_id=OLD.market_id;
END;
PRAGMA user_version = 70;
COMMIT;
"""


def migrate_v71(conn: sqlite3.Connection) -> None:
    """Remember exact archive content for local membership checks and unfinished zone requests."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (70, 71):
            raise RuntimeError("Unexpected schema version for migration 71")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS archive_file_indexes (day TEXT NOT NULL, name TEXT NOT NULL,"
            " source BLOB NOT NULL, payload BLOB NOT NULL, seal BLOB NOT NULL, PRIMARY KEY(day,name)) WITHOUT ROWID"
        )
        if "file_digests" not in {r[1] for r in conn.execute("PRAGMA table_info(archive_zone_replays)")}:
            conn.execute("ALTER TABLE archive_zone_replays ADD COLUMN file_digests TEXT NOT NULL DEFAULT '{}'")
        conn.execute("PRAGMA user_version=71")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def initialize_pp_cycle_revisions(conn: sqlite3.Connection) -> None:
    """Give each existing cycle its own local revision inside the caller's transaction."""
    conn.execute(
        "INSERT OR IGNORE INTO pp_cycle_revisions(cycle_id,token)"
        " SELECT cycle_id,randomblob(16) FROM pp_observations GROUP BY cycle_id"
    )


def migrate_v72(conn: sqlite3.Connection) -> None:
    """Track edits to the historical observations used by the Strategy dashboard."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (71, 72):
            raise RuntimeError("Unexpected schema version for migration 72")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS pp_cycle_revisions (cycle_id INTEGER PRIMARY KEY,"
            " token BLOB NOT NULL CHECK(typeof(token)='blob' AND length(token)=16)) WITHOUT ROWID"
        )
        initialize_pp_cycle_revisions(conn)
        changed = " OR ".join(
            f"OLD.{column} IS NOT NEW.{column}"
            for column in (
                "obs_id",
                "cycle_id",
                "system_address",
                "observed_at",
                "controlling_power",
                "reinforcement",
                "undermining",
                "powerplay_state",
                "control_progress",
            )
        )
        for name, action, condition, cycle in (
            ("insert", "AFTER INSERT", "", "NEW.cycle_id"),
            ("delete", "AFTER DELETE", "", "OLD.cycle_id"),
            ("update", "AFTER UPDATE", f"WHEN {changed}", "NEW.cycle_id"),
            ("move", "AFTER UPDATE", "WHEN OLD.cycle_id IS NOT NEW.cycle_id", "OLD.cycle_id"),
        ):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS pp_cycle_{name} {action} ON pp_observations {condition} BEGIN"
                f" INSERT INTO pp_cycle_revisions VALUES({cycle},randomblob(16))"
                " ON CONFLICT(cycle_id) DO UPDATE SET token=excluded.token; END"
            )
        # REPLACE may evict a row from another cycle without firing its DELETE trigger.
        for action in ("INSERT", "UPDATE"):
            condition = "WHEN NEW.obs_id IS NOT OLD.obs_id" if action == "UPDATE" else ""
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS pp_cycle_replace_{action.lower()}"
                f" BEFORE {action} ON pp_observations {condition} BEGIN"
                " UPDATE pp_cycle_revisions SET token=randomblob(16) WHERE cycle_id=("
                " SELECT cycle_id FROM pp_observations WHERE obs_id=NEW.obs_id AND cycle_id!=NEW.cycle_id); END"
            )
        conn.execute("PRAGMA user_version=72")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _queue_archive_state_repairs(conn: sqlite3.Connection) -> None:
    from emerit import archive_zones
    from emerit.storage.faction_states import StateReading

    days = archive_zones.retained_receipts(conn)
    if not days:
        return
    # Either an incomplete state could have hidden a full list, or a run
    # could have stretched across competing evidence, including at an endpoint.
    affected = {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT h.system_address FROM faction_history h WHERE h.first_seen_at<h.last_seen_at"
            " AND EXISTS (SELECT 1 FROM faction_history k WHERE k.system_address=h.system_address"
            " AND k.faction=h.faction"
            " AND k.first_seen_at BETWEEN h.first_seen_at AND h.last_seen_at AND k.history_id!=h.history_id)"
        )
    }
    reading = lru_cache(maxsize=256)(StateReading.stored)
    for address, display, active, marker in conn.execute(
        "SELECT system_address,state,active_states,active_states_observed FROM faction_history"
        " WHERE first_seen_at<last_seen_at AND (state!='None' OR active_states!='[]')"
    ):
        if address not in affected:
            state = reading(display, active, marker)
            if state.states and not state.complete:
                affected.add(address)
    archive_zones.schedule_retained(conn, days, affected)


def migrate_v73(conn: sqlite3.Connection) -> None:
    """Recover dated faction readings in the retained local files at the ordinary collection interval."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (72, 73):
            raise RuntimeError(f"Unexpected schema version for migration 73: {version}")
        conn.execute("CREATE TABLE IF NOT EXISTS archive_faction_rechecks (system_address INTEGER PRIMARY KEY)")
        if version == 72:
            _queue_archive_state_repairs(conn)
            conn.execute("PRAGMA user_version=73")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate_v74(conn: sqlite3.Connection) -> None:
    """Track subsequent nearby market changes without a scan of existing observations."""
    from emerit.storage import market_regions

    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (73, 74):
            raise RuntimeError(f"Unexpected schema version for migration 74: {version}")
        market_regions.create_v74_triggers(conn)
        conn.execute("PRAGMA user_version=74")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# This only bounds the physical index. Each prospect still uses its own measured price threshold.
HIGH_BID_INDEX_FLOOR = 60_000
HIGH_BID_INDEX = "ix_market_latest_commodity_price"


def migrate_v75(conn: sqlite3.Connection) -> None:
    """Index the highest current market bids once on an existing profile."""
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (74, 75):
            raise RuntimeError("Unexpected schema version for migration 75")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS {HIGH_BID_INDEX} ON market_observations(commodity, sell_price)"
            f" WHERE is_latest = 1 AND sell_price >= {HIGH_BID_INDEX_FLOOR}"
        )
        conn.execute("PRAGMA user_version=75")


DDL_V76 = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS station_owner_changes (
    market_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY(market_id, observed_at)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS remember_station_handover AFTER UPDATE OF controlling_faction,system_address ON stations
WHEN OLD.controlling_faction IS NOT NULL AND NEW.controlling_faction IS NOT OLD.controlling_faction
    OR OLD.system_address IS NOT NULL AND NEW.system_address IS NOT OLD.system_address
BEGIN
    INSERT INTO station_owner_changes(market_id, observed_at) VALUES (NEW.market_id, NEW.last_seen_at)
        ON CONFLICT(market_id, observed_at) DO NOTHING;
END;
PRAGMA user_version = 76;
COMMIT;
"""


def migrate_v77(conn: sqlite3.Connection) -> None:
    """Restore chronology after an archive packet with an impossible game time."""
    from datetime import UTC, datetime

    from emerit.storage import archive_repair
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (76, 77):
            raise RuntimeError("Unexpected schema version for migration 77")
        archive_repair.repair(conn, datetime.now(UTC))
        conn.execute("PRAGMA user_version=77")


def migrate_v78(conn: sqlite3.Connection) -> None:
    """Keep the last complete source packet apart from individual presence reports."""
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (77, 78):
            raise RuntimeError("Unexpected schema version for migration 78")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS system_faction_rosters (system_address INTEGER PRIMARY KEY,"
            " observed_at TEXT NOT NULL, source TEXT NOT NULL, members TEXT NOT NULL, controller TEXT, economy TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS partial_faction_reports (system_address INTEGER NOT NULL,"
            " faction TEXT NOT NULL,"
            " observed_at TEXT NOT NULL, source TEXT NOT NULL, reading TEXT NOT NULL,"
            " PRIMARY KEY(system_address,faction)) WITHOUT ROWID"
        )
        conn.execute("PRAGMA user_version=78")


def migrate_v79(conn: sqlite3.Connection) -> None:
    """Date security and service observations independently of other system and port fields."""
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        for table, field in (("systems", "security_at"), ("systems", "government_at"), ("stations", "services_at")):
            if field not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {field} TEXT")
        conn.execute("PRAGMA user_version=79")


def migrate_v80(conn: sqlite3.Connection) -> None:
    """Track local market changes and changes to shared ranking inputs."""
    from emerit.storage import ranking_revisions
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        ranking_revisions.install(conn)
        conn.execute("PRAGMA user_version=80")


def migrate_v81(conn: sqlite3.Connection) -> None:
    """Keep signal and geology dates independent. Existing body dates may describe unrelated facts."""
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        names = {row[1] for row in conn.execute("PRAGMA table_info(bodies)")}
        for column in ("mining_locations_at", "mining_locations_source", "body_description_at"):
            if column not in names:
                conn.execute(f"ALTER TABLE bodies ADD COLUMN {column} TEXT")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS body_volcanism ("
            "system_address INTEGER NOT NULL, body_id INTEGER NOT NULL,"
            "kind TEXT NOT NULL, intensity TEXT, observed_at TEXT, source TEXT NOT NULL,"
            "PRIMARY KEY(system_address, body_id)) WITHOUT ROWID"
        )
        conn.execute("PRAGMA user_version=81")


def migrate_v82(conn: sqlite3.Connection) -> None:
    """Preserve native timestamps and old letters. Ordinal zero is the historical sample."""
    from emerit.storage import ranking_revisions
    from emerit.storage.db import write_transaction

    with write_transaction(conn):
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (81, 82):
            raise RuntimeError(f"Unexpected schema version for migration 82: {version}")
        columns = {r[1]: r[5] for r in conn.execute("PRAGMA table_info(ground_samples)")}
        if "ordinal" not in columns:
            conn.execute(
                "CREATE TABLE ground_samples_v82 ("
                "at TEXT NOT NULL, reason TEXT NOT NULL, system_address INTEGER, body_name TEXT NOT NULL,"
                "latitude REAL NOT NULL, longitude REAL NOT NULL, altitude REAL, heading REAL, radius REAL,"
                "vehicle TEXT, commodity TEXT, tonnes INTEGER NOT NULL DEFAULT 0, sortie_interval TEXT,"
                "ordinal INTEGER NOT NULL DEFAULT 0 CHECK(ordinal>=0), commander_scope TEXT, body_id INTEGER,"
                "mineral_tonnes TEXT, PRIMARY KEY(at,reason,ordinal))"
            )
            fields = (
                "at,reason,system_address,body_name,latitude,longitude,altitude,heading,radius,vehicle,"
                "commodity,tonnes,sortie_interval"
            )
            conn.execute(f"INSERT INTO ground_samples_v82({fields}) SELECT {fields} FROM ground_samples")
            conn.execute("DROP TABLE ground_samples")
            conn.execute("ALTER TABLE ground_samples_v82 RENAME TO ground_samples")
        elif {name: key for name, key in columns.items() if key} != {"at": 1, "reason": 2, "ordinal": 3} or not {
            "commander_scope",
            "body_id",
            "mineral_tonnes",
        } <= columns.keys():
            raise RuntimeError("Incompatible surface samples in migration 82")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ground_samples_body ON ground_samples(system_address,body_name,at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ground_samples_identity ON ground_samples("
            "system_address,body_name COLLATE NOCASE,commander_scope,body_id)"
            " WHERE body_id IS NOT NULL AND reason='harvest'"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ground_sessions_identity ON mining_sessions("
            "system_address,body_name COLLATE NOCASE,body_id)"
            " WHERE body_id IS NOT NULL AND vehicle IS NOT NULL AND tons>0"
        )
        # Dropping the old table also removes the three shared input triggers.
        ranking_revisions.install(conn)
        if "ground_line" not in {r[1] for r in conn.execute("PRAGMA table_info(journal_files)")}:
            conn.execute("ALTER TABLE journal_files ADD COLUMN ground_line INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE journal_files SET ground_line=line_count")
        conn.execute("PRAGMA user_version=82")


Migration = str | Callable[[sqlite3.Connection], None]

MIGRATIONS: dict[int, Migration] = {
    1: DDL_V1,
    2: DDL_V2,
    3: DDL_V3,
    4: DDL_V4,
    5: migrate_v5,
    6: DDL_V6,
    7: DDL_V7,
    8: DDL_V8,
    9: DDL_V9,
    10: DDL_V10,
    11: DDL_V11,
    12: DDL_V12,
    13: DDL_V13,
    14: DDL_V14,
    15: DDL_V15,
    16: DDL_V16,
    17: DDL_V17,
    18: DDL_V18,
    19: DDL_V19,
    20: DDL_V20,
    21: DDL_V21,
    22: DDL_V22,
    23: DDL_V23,
    24: DDL_V24,
    25: DDL_V25,
    26: DDL_V26,
    27: DDL_V27,
    28: DDL_V28,
    29: DDL_V29,
    30: DDL_V30,
    31: DDL_V31,
    32: DDL_V32,
    33: DDL_V33,
    34: migrate_v34,
    35: migrate_v35,
    36: migrate_v36,
    37: DDL_V37,
    38: migrate_v38,
    39: migrate_v39,
    40: migrate_v40,
    41: migrate_v41,
    42: migrate_v42,
    43: DDL_V43,
    44: migrate_v44,
    45: migrate_v45,
    46: migrate_v46,
    47: migrate_v47,
    48: migrate_v48,
    49: migrate_v49,
    50: migrate_v50,
    51: migrate_v51,
    52: DDL_V52,
    53: migrate_v53,
    54: migrate_v54,
    55: DDL_V55,
    56: migrate_v56,
    57: migrate_v57,
    58: migrate_v58,
    59: migrate_v59,
    60: migrate_v60,
    61: migrate_v61,
    62: migrate_v62,
    63: migrate_v63,
    64: migrate_v64,
    65: migrate_v65,
    66: migrate_v66,
    67: migrate_v67,
    68: migrate_v68,
    69: migrate_v69,
    70: DDL_V70,
    71: migrate_v71,
    72: migrate_v72,
    73: migrate_v73,
    74: migrate_v74,
    75: migrate_v75,
    76: DDL_V76,
    77: migrate_v77,
    78: migrate_v78,
    79: migrate_v79,
    80: migrate_v80,
    81: migrate_v81,
    82: migrate_v82,
}

STATS_COLUMNS: tuple[str, ...] = (
    "received",
    "kept",
    "bytes",
    "dropped_legacy",
    "dropped_time",
    "dropped_duplicate",
    "dropped_scope",
    "dropped_carrier",
    "dropped_unhandled",
    "dropped_malformed",
    "dropped_backpressure",
)


def apply_migration(conn: sqlite3.Connection, target: int) -> None:
    """Apply a migration, allowing transaction-owned versions to mark themselves."""
    step = MIGRATIONS[target]
    if callable(step):
        step(conn)
    else:
        conn.executescript(step)
    if target not in (
        53,
        54,
        56,
        57,
        58,
        59,
        60,
        61,
        62,
        63,
        64,
        65,
        66,
        67,
        68,
        69,
        70,
        71,
        72,
        73,
        74,
        75,
        76,
        77,
        82,
    ):
        conn.execute(f"PRAGMA user_version = {target}")


def initialize(conn: sqlite3.Connection) -> None:
    """Crée ou migre le schéma jusqu'à SCHEMA_VERSION. Idempotent, à appeler hors transaction."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"base créée par une version plus récente (schéma {version})")
    if version >= 53:
        _assert_buyer_index(conn)
    for target in range(version + 1, SCHEMA_VERSION + 1):
        apply_migration(conn, target)
    if SCHEMA_VERSION >= 53:
        _assert_buyer_index(conn)
    if SCHEMA_VERSION >= CANDIDATE_SORT_INDEX_VERSION:
        _assert_candidate_sort_indexes(conn)
    if SCHEMA_VERSION >= SHIP_SORT_INDEX_VERSION:
        _assert_candidate_sort_indexes(conn, SHIP_SORT_INDEX_SQL)
