# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ta contribution à l'escadron (décision D159) : mérites Powerplay, déstabilisation, actions pour la faction suivie,
sur une période, système par système, rangée en cibles de l'escadron, systèmes de ta puissance, systèmes de la faction
et ailleurs.

Personal journals supply the awards. A reviewed settlement hand-in can override the delivery location.
Par défaut, un `PowerplayMerits` est rattaché au système où tu étais : son état
Powerplay, lu au saut ou à l'arrivée en jeu, dit renforcement (un système de ta puissance), déstabilisation (celui d'une
autre) ou acquisition (inoccupé) ; en mode Opération, les mérites ne viennent d'aucun système. Pour la faction suivie :
les effets d'influence des missions (`MissionCompleted.FactionEffects`, un « + » par cran, dans le système qu'ils
touchent), les primes et obligations remises pour elle, le bénéfice du commerce, les données d'exploration et
biologiques vendues à ses stations ; et ce qui lui nuit, les missions qu'elle donnait, ratées ou abandonnées. Les
meurtres commis dans sa juridiction (le jeu nomme la faction qui enregistre le crime, pas celle de la victime) sont
rangés par victime, d'après son dernier scan complet (décision 6) : un agent de puissance n'appartient à aucune faction
mineure et ne lui coûte aucune influence connue, sa police et ses vaisseaux lui nuisent. Les points de contrôle
sont estimés à partir des mérites, gain par gain (`GameRules.merits_per_cp`, `control_points`) : ce qui majore tes
mérites sans majorer les points en est retiré (mesuré le 29 septembre 2026), l'avantage d'escadron depuis ton entrée
dans l'escadron relevée dans tes journaux (`GameRules.squadron_bonus`), et en déstabilisation la cible du jour de ta
puissance (Focused Undermining) dans un système que tu as relevé ciblé ce jour-là (`system_focus`, par jour du jeu) ;
les journaux ne disent pas la cible du jour, que tu ne l'aies pas relevée surestime tes points d'autant, et les
compteurs la proposent quand ils la montrent (`emerit.focus`). Ta part du compteur de chaque
système (`share`, suivi Powerplay du 29 septembre 2026) se lit sur ses relevés (`emerit.tracking`) : tes points
d'avant le dernier relevé, rapportés à ce que le compteur a gagné sur la période. Les mérites d'une remise de sauvetage
(`SearchAndRescue`) tombent là où tu rends, pas là où tu as ramassé, et ne montent pas le compteur du système de remise
(mesuré le 30 septembre 2026, `Activity.handin_counter`) : ils sont rangés à part, « sauvetage rendu », sans points.
Une affectation Powerplay (assignment : un gain rond qu'aucune source écrite juste avant ne peut payer, le jugement de
la dérivation, `trials.AssignmentWatch`) est rangée à part elle aussi, « affectation », sans points ni part des
compteurs (D195). Un système inoccupé n'est une acquisition que si ta puissance y figure (`powerplay.can_acquire`).
Rien n'est écrit en base.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from emerit import focus, influence, justice, market_law, merit_origins, pledge, terms, tracking
from emerit.bgs import faction_key, same_faction
from emerit.catalog import PLAYER_CARRIER_STATION_TYPES
from emerit.i18n import N_, Lang
from emerit.journal.cargo import construction_delivery
from emerit.powerplay import (
    can_acquire,
    canonical_power,
    cycle_id,
    cycle_start,
    iso_utc,
    parse_timestamp,
    present_powers,
)
from emerit.rules import GameRules
from emerit.storage import repo

# libellés des périodes : traduits par qui les affiche (la fenêtre, le rapport dans la langue de son salon), en
# français dans le terminal
PERIODS: dict[str, str] = {
    "today": N_("aujourd'hui"),
    # passé minuit, « aujourd'hui » repart de zéro : la veille entière, et une fenêtre glissante qui l'enjambe
    "yesterday": N_("hier"),
    "24h": N_("dernières 24 h"),
    "tick": N_("depuis le tick"),
    "previous": N_("cycle précédent"),
    "7d": N_("7 derniers jours"),
    "30d": N_("30 derniers jours"),
}
PP_KINDS = ("reinforcement", "undermining", "acquisition", "salvage", "assignment", "operation", "other")
# les catégories d'Emerit, dans la langue du message ou de l'écran qui les montre (`present.merits_text`) ;
# les trois effets (renfort, sape, acquisition) sont des termes du jeu (`kind_word`)
PP_LABELS = {
    "salvage": N_("sauvetage rendu"),
    # A weekly assignment award does not identify which activity or system contributed to it.
    "assignment": N_("quête hebdomadaire"),
    "operation": N_("opérations"),
    "other": N_("effet indéterminé"),
}


def kind_word(kind: str, lang: str | None, translate: Callable[[str], str] | None = None) -> str:
    """Le mot d'une sorte de mérites : un effet Powerplay par la forme courte de son terme (« déstabilisation »,
    « renforcement »), dans les termes de `lang` (une couche de message passe toujours la sienne) ; une catégorie
    d'Emerit par sa chaîne, traduite par `translate` (sans elle, le français des messages)."""
    if kind in PP_LABELS:
        return translate(PP_LABELS[kind]) if translate is not None else PP_LABELS[kind]
    return terms.term("effect", kind, lang, short=True)


CP_KINDS = ("reinforcement", "undermining", "acquisition")  # celles dont on estime les points de contrôle
# Hand-in event, activity and merit category for deliveries that do not advance the local system counter.
# The activity catalogue records the observed counter behavior.
HANDIN_EVENTS = {"SearchAndRescue": ("collect_salvage", "salvage")}
# les périodes finies : aucun relevé ne comptera plus tes points d'après leur dernier (`tracking.system_share`)
CLOSED_PERIODS = ("yesterday", "previous")
GROUPS = ("squad", "power", "faction", "other")
CONTEXT_EVENTS = ("Location", "FSDJump", "CarrierJump")
PLEDGE_EVENTS = pledge.EVENTS
EVENTS = (
    *CONTEXT_EVENTS,
    *PLEDGE_EVENTS,
    "Docked",
    "Undocked",
    "GameModeChange",
    "MissionCompleted",
    "MissionFailed",
    "MissionAbandoned",
    "RedeemVoucher",
    "MarketSell",
    "SellExplorationData",
    "MultiSellExplorationData",
    "SellOrganicData",
    "CommitCrime",
    "ShipTargeted",
    *HANDIN_EVENTS,
)
MISSION_MEMORY_DAYS = 40  # une mission ratée se rattache à sa faction par son acceptation, jusqu'à tant de jours avant
SCAN_MEMORY = timedelta(hours=1)  # un scan d'avant la période peut nommer la victime d'un meurtre du début de période
SOURCE_LEAD = timedelta(minutes=1)  # une source de mérites d'avant la période peut encore payer à son début


@dataclass(slots=True)
class FactionWork:
    """Ce que tu as fait pour (et contre) la faction suivie dans un système."""

    missions: int = 0  # missions terminées qui l'ont touchée
    influence_up: int = 0  # crans d'influence favorables (« + »)
    influence_down: int = 0  # crans défavorables
    bounties: int = 0  # crédits de primes et d'obligations remis pour elle
    trade: int = 0  # bénéfice du commerce à ses stations
    exploration: int = 0  # données d'exploration vendues à ses stations
    organic: int = 0  # données biologiques vendues à ses stations
    failed: int = 0  # missions qu'elle donnait, ratées ou abandonnées
    # meurtres commis dans sa juridiction, rangés par victime (décision 6) : le jeu nomme la faction qui enregistre le
    # crime, pas celle de la victime, que dit son dernier scan complet (`ShipTargeted`, comme `trials`)
    power_kills: int = 0  # agents de puissance : sans perte d'influence connue pour elle
    faction_kills: int = 0  # tout autre victime, sa police et ses vaisseaux d'abord : ils lui nuisent

    def empty(self) -> bool:
        return not any(getattr(self, item.name) for item in fields(self))

    def add(self, other: FactionWork) -> None:
        for item in fields(self):
            setattr(self, item.name, getattr(self, item.name) + getattr(other, item.name))


@dataclass(slots=True)
class SystemWork:
    """Ton activité dans un système sur la période."""

    address: int | None
    name: str
    unknown_location: bool = field(default=False, kw_only=True)
    possible_origins: tuple[str, ...] = field(default=(), kw_only=True)
    power: str | None = None  # la puissance qui le tenait quand tu y étais
    state: str | None = None
    merits: dict[str, int] = field(default_factory=dict)
    # tes points de contrôle estimés, gain par gain (`tracking.gain_points`), Emergency Defence comprise au besoin
    cp: dict[str, float] = field(default_factory=dict)
    faction: FactionWork = field(default_factory=FactionWork)
    first_at: str | None = None
    last_at: str | None = None
    target: bool = False  # cible d'escadron
    faction_present: bool = False
    influence: float | None = None  # la faction suivie, au dernier relevé
    influence_delta: float | None = None  # sa variation sur la période (historique des factions)
    group: str = "other"
    # ta part du compteur du système, sorte par sorte (`tracking.Share.as_dict`) : sape, renfort, acquisition
    share: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def total_merits(self) -> int:
        return sum(self.merits.values())

    def seen(self, moment: str) -> None:
        self.first_at = self.first_at or moment
        self.last_at = moment


def _local_midnight(day: date, local: tzinfo | None) -> datetime:
    """Minuit du jour donné à ton heure, en UTC ; sans fuseau donné, celui du système, changement d'heure compris."""
    naive = datetime.combine(day, time())
    return (naive.replace(tzinfo=local) if local is not None else naive.astimezone()).astimezone(UTC)


def period_bounds(period: str, now: datetime, local: tzinfo | None = None) -> tuple[datetime, datetime]:
    """Début et fin (UTC) d'une période : « today » depuis minuit à ton heure, « yesterday » la veille de minuit à
    minuit (25 h au passage à l'heure d'hiver), « 24h » les dernières 24 heures, « tick » depuis le tick du jeudi,
    « previous » le cycle d'avant, « 7d » et « 30d » les derniers jours glissants."""
    moment = now.astimezone(UTC)
    if period in ("today", "yesterday"):
        day = (now.astimezone(local) if local is not None else now.astimezone()).date()
        midnight = _local_midnight(day, local)
        if period == "today":
            return midnight, moment
        return _local_midnight(day - timedelta(days=1), local), midnight
    if period == "24h":
        return moment - timedelta(hours=24), moment
    cycle = cycle_id(moment)
    if period == "tick":
        return cycle_start(cycle), moment
    if period == "previous":
        return cycle_start(cycle - 1), cycle_start(cycle)
    if period in ("7d", "30d"):
        return moment - timedelta(days=7 if period == "7d" else 30), moment
    raise ValueError(f"période inconnue : {period}")


def fixed_period_start(period: str, now: datetime) -> datetime | None:
    """Identify a calendar day or Powerplay cycle. Rolling windows follow their normal refresh interval."""
    if period in ("today", "yesterday", "tick", "previous"):
        return period_bounds(period, now)[0]
    return None


def _payload(row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(row["payload"])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _int(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _pluses(text: Any) -> int:
    return text.count("+") if isinstance(text, str) else 0


@dataclass(slots=True)
class _Context:
    address: int | None = None
    name: str | None = None
    power: str | None = None
    state: str | None = None
    faction: str | None = None  # la faction qui contrôle le système (l'avantage de faction de l'escadron y vaut)
    station_faction: str | None = None
    station_fact: str | None = None  # independently proved owner for the enriched recap only
    station_market_id: int | None = None
    station_government: str | None = None
    operation: bool = False
    pledged_power: str = ""
    possible_origins: tuple[str, ...] = ()
    # les puissances présentes (`present_powers`), None si l'arrivée ne les dit pas
    powers: frozenset[str] | None = None

    def arrive(self, ev: Mapping[str, Any]) -> None:
        address = ev.get("SystemAddress")
        self.address = int(address) if isinstance(address, int) and not isinstance(address, bool) else None
        self.name = str(ev.get("StarSystem") or "") or None
        self.power = (
            canonical_power(ev.get("ControllingPower")) if isinstance(ev.get("ControllingPower"), str) else None
        )
        state = ev.get("PowerplayState")
        self.state = str(state) if isinstance(state, str) and state else None
        owner = ev.get("SystemFaction")
        owner = owner.get("Name") if isinstance(owner, Mapping) else owner
        self.faction = str(owner) if isinstance(owner, str) and owner else None
        self.powers = present_powers(dict(ev))
        if ev.get("event") == "Location" and ev.get("Docked"):
            self.dock(ev)
        else:
            self.station_faction = None
            self.station_fact = None

    def dock(self, ev: Mapping[str, Any]) -> None:
        owner = ev.get("StationFaction")
        name = owner.get("Name") if isinstance(owner, Mapping) else owner
        self.station_faction = str(name) if isinstance(name, str) and name else None
        address = ev.get("SystemAddress")
        system_name = ev.get("StarSystem")
        compatible = (
            (self.address is not None or self.name is not None)
            and (address is None or type(address) is int and address == self.address)
            and (
                system_name is None
                or isinstance(system_name, str)
                and bool(system_name.strip())
                and (self.name is None or system_name.strip().casefold() == self.name.strip().casefold())
            )
            and (ev.get("event") != "Location" or ev.get("Docked") is True)
        )
        self.station_fact = self.station_faction if compatible else None
        self.station_market_id = ev.get("MarketID") if compatible and type(ev.get("MarketID")) is int else None
        self.station_government = ev.get("StationGovernment") if compatible else None


def _pilot(ev: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = ev.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _scanned(pilots: dict[str, bool], ev: Mapping[str, Any]) -> None:
    """Retient, du scan complet d'un pilote, s'il vole pour une puissance : sa mort le demandera."""
    name = _pilot(ev, "PilotName_Localised", "PilotName")
    if name:
        pilots[name] = bool(_pilot(ev, "Power"))


def _power_agent(pilots: Mapping[str, bool], ev: Mapping[str, Any]) -> bool:
    """La victime d'un meurtre était-elle un agent de puissance, d'après son dernier scan complet ? Sans scan, rien ne
    le dit : le meurtre compte avec ceux qui nuisent à la faction."""
    return bool(pilots.get(_pilot(ev, "Victim_Localised", "Victim") or ""))


@dataclass(slots=True)
class _Handin:
    """La dernière remise rendue (`HANDIN_EVENTS`) : son événement, son instant, ce qu'elle peut payer au plus
    (`trials.handin_ceiling`, la borne de la dérivation) et ce qu'elle a déjà pris."""

    event: str
    moment: str
    ceiling: float
    paid: int = 0


def _handin_of(rules: GameRules, event: str, ev: Mapping[str, Any], moment: str) -> _Handin:
    from emerit import trials  # import local : le module de dérivation est lourd

    return _Handin(event, moment, trials.handin_ceiling(rules, event, ev))


def _handin_kind(rules: GameRules, handin: _Handin | None, moment: str, gained: int = 0) -> str | None:
    """Classify merits following a hand-in that does not advance a system counter. The award must fall inside the
    configured follow window and fit the remaining payout ceiling for the delivered items. Return None when the
    award cannot be attributed.
    """
    if handin is None or handin.event not in HANDIN_EVENTS:
        return None
    activity, kind = HANDIN_EVENTS[handin.event]
    rule = rules.activities.get(activity)
    if rule is None or rule.handin_counter != "none":
        return None
    try:
        elapsed = (parse_timestamp(moment) - parse_timestamp(handin.moment)).total_seconds()
    except ValueError:
        return None
    if not 0 <= elapsed <= rules.verification.handin_follow_seconds:
        return None
    if handin.paid + gained > handin.ceiling:
        return None
    handin.paid += gained
    return kind


def _previous_handin(
    conn: sqlite3.Connection, rules: GameRules, start: datetime, admitted: dict[int, int]
) -> _Handin | None:
    """A hand-in can straddle the report boundary. Carry only the unpaid part of its ceiling."""
    owner_sql, owners = _personal_scope(conn)
    prior: _Handin | None = None
    for row in conn.execute(
        "SELECT event_id, event, timestamp, payload FROM journal_events WHERE timestamp>=? AND timestamp<?"
        " AND event IN ('SearchAndRescue','PowerplayMerits','LoadGame','Shutdown')"
        f"{owner_sql} ORDER BY timestamp,file_id,line_no,event_id",
        (iso_utc(start - timedelta(seconds=rules.verification.handin_follow_seconds)), iso_utc(start), *owners),
    ):
        if row["event"] in HANDIN_EVENTS:
            prior = _handin_of(rules, row["event"], _payload(row), row["timestamp"])
        elif row["event"] == "PowerplayMerits":
            amount = admitted.get(row["event_id"], _int(_payload(row).get("MeritsGained")))
            if amount > 0:
                _handin_kind(rules, prior, row["timestamp"], amount)
        else:
            prior = None
    return prior


def _kind(ctx: _Context, power: str, rules: GameRules, handin: str | None = None) -> str:
    """Classify local merits by Powerplay effect and the commander's power. An unoccupied system can count for
    acquisition unless its reported power list excludes the commander. Unclassified effects use the fallback
    category. Operations and hand-ins without a local counter keep separate categories, including assignment
    payments.
    """
    if handin:
        return handin
    if ctx.operation:
        return "operation"
    if not power:
        return "other"
    if ctx.power and ctx.state in rules.hostile_states:
        return "reinforcement" if ctx.power == power else "undermining"
    if ctx.state == "Unoccupied" and can_acquire(ctx.powers, power):
        return "acquisition"
    return "other"


def _credit(
    conn: sqlite3.Connection,
    rules: GameRules,
    ctx: _Context,
    kind: str,
    gained: int,
    candidate: merit_origins.Candidate | None,
    choices: list[merit_origins.Choice] | None = None,
) -> tuple[_Context, str]:
    """Resolve one payment without changing the physical context of later events."""
    if candidate is None or kind in ("operation", "assignment"):
        return ctx, kind
    if candidate.linked is None:
        if kind != "reinforcement" or candidate.depot != ctx.address:
            return ctx, kind
        if not candidate.visits:
            # A contact receipt survived but the pickup did not. No candidate
            # system to propose, and no counter to credit.
            return _Context(pledged_power=ctx.pledged_power), "other"
    elif (kind == "salvage") != (candidate.linked.kind == "salvage"):
        return ctx, kind
    choice = candidate.choice(conn, ctx.name or str(ctx.address), gained)
    if choices is not None:
        choices.append(choice)
    if choice.selected is not None and choice.selected == ctx.address:
        return ctx, kind
    origin = _Context(pledged_power=ctx.pledged_power)
    if choice.selected is not None:
        origin.arrive(candidate.visits[choice.selected])
    else:
        origin.possible_origins = tuple(
            sorted({name for address, name in choice.options if address != choice.local}, key=str.casefold)
        )
    return origin, "salvage" if kind == "salvage" else _kind(origin, ctx.pledged_power, rules)


def _sources(events: Iterable[str]) -> tuple[str, ...]:
    """Les événements à lire pour juger les gains de mérites : ceux de l'appelant, puis les sources qui peuvent payer
    dans les secondes qui suivent (`trials.ASSIGNMENT_SOURCES`), sans doublon."""
    from emerit import trials  # import local : le module de dérivation est lourd

    return tuple(dict.fromkeys((*events, *trials.ASSIGNMENT_SOURCES)))


def _gain_kind(
    ctx: _Context,
    power: str,
    rules: GameRules,
    handin: _Handin | None,
    watch: Any,
    squadron: Mapping[str, str],
    gained: int,
    moment: str,
    token: Any = None,
) -> str:
    """La sorte d'un gain réel à cet instant : une affectation quand la dérivation la jugerait telle (`watch`, un
    `trials.AssignmentWatch` qui a vu les mêmes événements, l'avantage d'escadron de l'instant retiré), sinon `_kind`.
    Le mode Opération passe devant : ses mérites restent des opérations. `token` : le repère que le juge rendra si une
    vente de données reprend ce gain (`trials.AssignmentWatch.reclaim`)."""
    try:
        at = parse_timestamp(moment)
    except ValueError:
        at = None
    if not ctx.operation and at is not None:
        advantage = rules.merit_advantage(squadron, at, system_faction=ctx.faction)
        if watch.is_assignment(gained, at, advantage, token):
            return "assignment"
    return _kind(ctx, power, rules, _handin_kind(rules, handin, moment, gained))


def _personal_scope(conn: sqlite3.Connection) -> tuple[str, tuple]:
    """Legacy databases can use anonymous records only while no other owner is known."""
    owner = repo.active_journal_scope(conn)
    if (
        owner is None
        and conn.execute("SELECT 1 FROM journal_events WHERE commander_scope IS NOT NULL LIMIT 1").fetchone()
    ):
        return " AND 0", ()
    return " AND commander_scope IS ?", (owner,)


def _seed_context(
    conn: sqlite3.Connection, begin: str, admitted: dict[int, int], scope: tuple[str, tuple] = ("", ())
) -> _Context:
    """L'état au début d'une période : dernier saut ou arrivée, dernier amarrage, dernier changement de mode."""
    ctx = _Context(pledged_power=pledge.before(conn, begin, admitted) or "")
    owner_sql, owners = scope
    seed = conn.execute(
        "SELECT event, payload, timestamp, event_id FROM journal_events WHERE timestamp < ? AND event IN (?, ?, ?)"
        f"{owner_sql} ORDER BY timestamp DESC, event_id DESC LIMIT 1",
        (begin, *CONTEXT_EVENTS, *owners),
    ).fetchone()
    if seed is not None:
        ctx.arrive({**_payload(seed), "event": seed["event"]})
        docking = conn.execute(
            "SELECT event, payload, timestamp, event_id FROM journal_events WHERE timestamp < ?"
            " AND event IN ('Docked', 'Undocked')"
            f"{owner_sql} ORDER BY timestamp DESC, event_id DESC LIMIT 1",
            (begin, *owners),
        ).fetchone()
        proof = ctx.station_fact, ctx.station_market_id, ctx.station_government
        if docking is not None:
            newer = (docking["timestamp"], docking["event_id"]) > (seed["timestamp"], seed["event_id"])
            if docking["event"] == "Docked":
                ctx.dock(_payload(docking))  # legacy values deliberately retain their historical contract
                if not newer:
                    ctx.station_fact, ctx.station_market_id, ctx.station_government = proof
            elif newer:
                ctx.station_fact = None
    mode = conn.execute(
        "SELECT payload FROM journal_events WHERE timestamp < ? AND event = 'GameModeChange'"
        f"{owner_sql} ORDER BY timestamp DESC, event_id DESC LIMIT 1",
        (begin, *owners),
    ).fetchone()
    if mode is not None:
        ctx.operation = str(_payload(mode).get("GameMode") or "") == "Operation"
    return ctx


@dataclass(frozen=True, slots=True)
class Boosts:
    """Ce qui majore tes mérites sans majorer les points (`GameRules.merits_per_cp`) : ton escadron, depuis ton entrée
    relevée dans tes journaux, et en déstabilisation la cible du jour que tu as relevée (`system_focus`, par système et
    par jour du jeu, `FocusRules.day`). Le Bilan, la fiche d'un système, l'écran Ici et la fiche d'une destination le
    retirent de la même façon ; une proposition des compteurs n'y entre qu'une fois confirmée."""

    squadron: Mapping[str, str]
    focus: Mapping[tuple[int, str], tuple[bool, str | None]]

    @classmethod
    def load(cls, conn: sqlite3.Connection, rules: GameRules | None = None) -> Boosts:
        return cls(squadron=repo.squadron_state(conn), focus=repo.focus_decisions(conn, rules.focus if rules else None))

    def of(
        self,
        rules: GameRules,
        *,
        power: str | None,
        kind: str,
        moment: str,
        address: int | None,
        faction: str | None,
    ) -> tuple[float, float]:
        """(avantage d'escadron, bonus de la cible du jour) d'un gain de cette sorte, à cet instant, dans ce système
        (`faction` : celle qui le contrôle, où vaut l'avantage de faction de l'escadron) : le ciblage relevé pour le
        jour du jeu de l'instant."""
        squadron = rules.squadron_bonus(self.squadron, moment, system_faction=faction)
        if kind != "undermining" or address is None:
            return squadron, 0.0
        try:
            day = rules.focus.day(moment)
        except ValueError:
            return squadron, 0.0
        return squadron, rules.focus_bonus(
            power, bool(repo.focus_for_power(self.focus.get((int(address), day)), power))
        )

    def at(self, rules: GameRules, ctx: _Context, power: str, kind: str, moment: str) -> tuple[float, float]:
        """`of`, là où tu es au fil des journaux."""
        return self.of(rules, power=power, kind=kind, moment=moment, address=ctx.address, faction=ctx.faction)


def undermining_gains(
    conn: sqlite3.Connection, rules: GameRules, *, power: str, start: datetime, end: datetime
) -> list[tuple[int, float, float]]:
    """Gains réels de chaque `PowerplayMerits` de déstabilisation entre `start` et `end`, dans l'ordre, doublons
    écartés : le même rattachement au système que `summarize`, avec l'avantage d'escadron et la cible du jour relevée
    qui les majoraient sans majorer les points : (mérites, escadron, cible du jour). C'est sur eux seuls que se comptent
    des points de déstabilisation, un événement à la fois (`GameRules.control_points(mérites, squadron=…, focus=…)`)."""
    begin, finish = iso_utc(start), iso_utc(end)
    real, parts = pledge.merit_lines(conn, begin, finish)
    ctx = _seed_context(conn, begin, real)
    origins = merit_origins.candidates(conn, rules, start, end)
    boosts = Boosts.load(conn, rules)
    watch = _watch(conn, rules, start)  # une affectation n'est pas une sape (D195)
    gains: list[tuple[int, float, float]] = []
    events = _sources((*CONTEXT_EVENTS, "GameModeChange", *PLEDGE_EVENTS, *HANDIN_EVENTS))
    marks = ", ".join("?" for _ in events)
    handin = _previous_handin(conn, rules, start, real)
    for row in conn.execute(
        "SELECT event_id, event, timestamp, payload FROM journal_events WHERE timestamp >= ? AND timestamp < ?"
        f" AND event IN ({marks}) ORDER BY timestamp, event_id",
        (begin, finish, *events),
    ):
        event, ev, moment = str(row["event"]), _payload(row), str(row["timestamp"])
        if event in PLEDGE_EVENTS and (event != "PowerplayMerits" or real.get(int(row["event_id"]), 0) > 0):
            reported = pledge.affiliation(event, ev)
            if reported is not None:
                ctx.pledged_power = reported
        _saw(watch, event, ev, moment)
        for _when, back, token in watch.reclaim():
            # une vente de données reprend une ligne de sa rafale prise pour une affectation : sa sape lui revient
            if isinstance(token, dict) and token.get("kind") == "undermining":
                gains.append((back, *token["boosts"]))
        if event in CONTEXT_EVENTS:
            ctx.arrive({**ev, "event": event})
        elif event in HANDIN_EVENTS:
            handin = _handin_of(rules, event, ev, moment)
        elif event == "GameModeChange":
            ctx.operation = str(ev.get("GameMode") or "") == "Operation"
        elif event == "PowerplayMerits":
            earned_power = ctx.pledged_power
            gained = real.get(int(row["event_id"]), _int(ev.get("MeritsGained")))
            if gained <= 0:
                continue
            quest: dict[str, Any] = {}
            lines = parts.get(int(row["event_id"]))
            split = _quest_part(ctx, rules, watch, boosts.squadron, lines, gained, moment, quest)
            if split:
                # une quête hebdomadaire détaillée dans la ligne : à part, le reste suit son cours
                other = _kind(ctx, earned_power, rules)
                quest.update(kind=other, boosts=boosts.at(rules, ctx, earned_power, other, moment))
                gained -= split
            token: dict[str, Any] = {}
            kind = _gain_kind(ctx, earned_power, rules, handin, watch, boosts.squadron, gained, moment, token)
            credit, kind = _credit(conn, rules, ctx, kind, gained, origins.get(row["event_id"]))
            if kind == "undermining":
                gains.append((gained, *boosts.at(rules, credit, earned_power, "undermining", moment)))
            elif kind == "assignment":
                other = _kind(ctx, earned_power, rules)
                token.update(kind=other, boosts=boosts.at(rules, ctx, earned_power, other, moment))
    return gains


def _saw(watch: Any, event: str, ev: Mapping[str, Any], moment: str) -> None:
    """Montre un événement au juge des affectations (`trials.AssignmentWatch.saw`), à son instant."""
    try:
        watch.saw(event, ev, parse_timestamp(moment))
    except ValueError:
        return


def _watch(conn: sqlite3.Connection, rules: GameRules, start: datetime) -> Any:
    """Un juge des affectations (`trials.AssignmentWatch`) qui a déjà vu les sources de la minute d'avant la
    période : un gain du début de période se juge comme la dérivation, qui les a vues."""
    from emerit import trials  # import local : le module de dérivation est lourd

    watch = trials.AssignmentWatch(rules)
    marks = ", ".join("?" for _ in trials.ASSIGNMENT_SOURCES)
    for row in conn.execute(
        f"SELECT event, timestamp, payload FROM journal_events WHERE timestamp >= ? AND timestamp < ?"
        f" AND event IN ({marks}) ORDER BY timestamp, event_id",
        (iso_utc(start - SOURCE_LEAD), iso_utc(start), *trials.ASSIGNMENT_SOURCES),
    ):
        _saw(watch, str(row["event"]), _payload(row), str(row["timestamp"]))
    return watch


def summarize(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str,
    faction: str | None,
    squad: Iterable[int],
    start: datetime,
    end: datetime,
    closed: bool = False,
) -> dict[str, Any]:
    """Ta contribution entre `start` et `end` : totaux, totaux des cibles d'escadron, et systèmes rangés par groupe ;
    chaque système et chaque total portent ta part des compteurs (`share`). `closed` : la période est finie."""
    return _summarize(conn, rules, power=power, faction=faction, squad=squad, start=start, end=end, closed=closed)[0]


Trail = dict[int, dict[str, list[dict[str, Any]]]]  # adresse -> {"merits": [...], "faction": [...]}, datés


def _mission_effects(event: Mapping[str, Any]) -> Any:
    """Keep the legacy iterable, including its original failure behaviour."""
    return event.get("FactionEffects") or []


class _MissionFacts:
    """Collect named mission effects alongside the existing event iteration."""

    def __init__(self) -> None:
        self.missions: list[dict[str, Any]] = []
        self.coverage = dict.fromkeys(
            (
                "completed_events",
                "named_effect_events",
                "events_without_named_effect",
                "absent_effect_lists",
                "invalid_effect_lists",
                "invalid_effect_items",
                "unnamed_effect_items",
                "absent_influence_lists",
                "invalid_influence_lists",
                "invalid_influence_items",
                "unknown_direction_entries",
                "unknown_amount_entries",
                "unlocated_entries",
                "unresolved_system_names",
                "unknown_date_events",
            ),
            0,
        )

    @staticmethod
    def _list_state(value: Mapping[str, Any], key: str) -> str:
        if key not in value:
            return "absent"
        if not isinstance(value[key], list):
            return "invalid"
        return "present" if value[key] else "empty"

    def add(self, key: int, moment: str, event: Mapping[str, Any], legacy_effects: Any) -> None:
        self.coverage["completed_events"] += 1
        reasons: list[str] = []
        try:
            parse_timestamp(moment)
            at: str | None = moment
        except (ValueError, TypeError, OverflowError):
            at = None
            reasons.append("invalid_date")
            self.coverage["unknown_date_events"] += 1
        state = self._list_state(event, "FactionEffects")
        effects: list[dict[str, Any]] = []
        if state in ("absent", "invalid"):
            self.coverage[f"{state}_effect_lists"] += 1
            reasons.append("missing_effects" if state == "absent" else "invalid_effects")
        if state in ("empty", "present"):
            for index, raw in enumerate(legacy_effects):
                effect = {
                    "index": index,
                    "faction_key": None,
                    "faction_name": None,
                    "influence_state": "invalid",
                    "influence": [],
                    "reasons": [],
                }
                effects.append(effect)
                if not isinstance(raw, Mapping):
                    effect["reasons"].append("invalid_effect_item")
                    self.coverage["invalid_effect_items"] += 1
                    continue
                name = raw.get("Faction")
                name = name.strip() if isinstance(name, str) else ""
                normalized = faction_key(name)
                if normalized:
                    effect.update(faction_key=normalized, faction_name=name)
                else:
                    effect["reasons"].append("unknown_faction")
                    self.coverage["unnamed_effect_items"] += 1
                influence_state = self._list_state(raw, "Influence")
                effect["influence_state"] = influence_state
                if influence_state in ("absent", "invalid"):
                    self.coverage[f"{influence_state}_influence_lists"] += 1
                    effect["reasons"].append(
                        "missing_influence" if influence_state == "absent" else "invalid_influence"
                    )
                else:
                    effect["influence"] = [self._influence(i, entry) for i, entry in enumerate(raw["Influence"])]
        named = any(effect["faction_key"] for effect in effects)
        self.coverage["named_effect_events" if named else "events_without_named_effect"] += 1
        giver = event.get("Faction")
        self.missions.append(
            {
                "key": key,
                "at": at,
                "giver": giver.strip() or None if isinstance(giver, str) else None,
                "effects_state": state,
                "effects": effects,
                "reasons": reasons,
            }
        )

    def _influence(self, index: int, raw: Any) -> dict[str, Any]:
        reasons: list[str] = []
        if not isinstance(raw, Mapping):
            self.coverage["invalid_influence_items"] += 1
            reasons.append("invalid_influence_item")
            raw = {}
        address = raw.get("SystemAddress")
        address = address if type(address) is int and address > 0 else None
        trend = raw.get("Trend")
        direction = (
            "up"
            if isinstance(trend, str) and trend.startswith("Up")
            else "down"
            if isinstance(trend, str) and trend.startswith("Down")
            else None
        )
        text = raw.get("Influence")
        amount = _pluses(text) if isinstance(text, str) and not text.replace("+", "") else None
        for unknown, reason in (
            (direction is None, "unknown_direction"),
            (amount is None, "unknown_amount"),
            (address is None, "unknown_system"),
        ):
            if unknown:
                reasons.append(reason)
                self.coverage[
                    {
                        "unknown_direction": "unknown_direction_entries",
                        "unknown_amount": "unknown_amount_entries",
                        "unknown_system": "unlocated_entries",
                    }[reason]
                ] += 1
        return {
            "index": index,
            "system_address": address,
            "system_name": None,
            "direction": direction,
            "amount": amount,
            "reasons": reasons,
        }

    def finish(self, conn: sqlite3.Connection, period: str, start: datetime, end: datetime) -> dict[str, Any]:
        addresses = sorted(
            {
                entry["system_address"]
                for mission in self.missions
                for effect in mission["effects"]
                for entry in effect["influence"]
                if entry["system_address"] is not None
            }
        )
        eligible = [address for address in addresses if address <= 2**63 - 1]
        names: dict[int, str] = {}
        for offset in range(0, len(eligible), 500):
            chunk = eligible[offset : offset + 500]
            marks = ", ".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT system_address, name FROM systems WHERE system_address IN ({marks})", chunk
            ):
                if isinstance(row[1], str) and row[1].strip():
                    names[int(row[0])] = row[1].strip()
        factions: dict[str, dict[str, Any]] = {}
        candidates: dict[str, set[str]] = {}
        for mission in self.missions:
            for effect in mission["effects"]:
                key = effect["faction_key"]
                target = None
                if key:
                    candidates.setdefault(key, set()).add(effect["faction_name"])
                    target = factions.setdefault(
                        key,
                        {
                            "key": key,
                            "name": "",
                            "mission_keys": [],
                            "completed_count": 0,
                            "up": {"known": 0, "unknown_entries": 0},
                            "down": {"known": 0, "unknown_entries": 0},
                            "undirected": {"known": 0, "unknown_entries": 0},
                            "incomplete_effects": 0,
                            "unlocated_entries": 0,
                            "system_addresses": set(),
                        },
                    )
                    if mission["key"] not in target["mission_keys"]:
                        target["mission_keys"].append(mission["key"])
                    if effect["influence_state"] in ("absent", "invalid") or any(
                        "invalid_influence_item" in entry["reasons"] for entry in effect["influence"]
                    ):
                        target["incomplete_effects"] += 1
                for entry in effect["influence"]:
                    address = entry["system_address"]
                    if address is not None:
                        entry["system_name"] = names.get(address)
                        if entry["system_name"] is None:
                            self.coverage["unresolved_system_names"] += 1
                            entry["reasons"].append(
                                "unqueryable_system_address" if address > 2**63 - 1 else "unknown_system_name"
                            )
                    if target is None:
                        continue
                    subtotal = target[entry["direction"] or "undirected"]
                    if entry["amount"] is None:
                        subtotal["unknown_entries"] += 1
                    else:
                        subtotal["known"] += entry["amount"]
                    if address is None:
                        target["unlocated_entries"] += 1
                    else:
                        target["system_addresses"].add(address)
        for key, target in factions.items():
            target["name"] = min(candidates[key], key=lambda text: (text.casefold(), text))
            target["completed_count"] = len(target["mission_keys"])
            target["system_addresses"] = sorted(target["system_addresses"])
        return {
            "schema_version": 1,
            "period": period,
            "start": iso_utc(start),
            "end": iso_utc(end),
            "factions": sorted(factions.values(), key=lambda row: (row["name"].casefold(), row["name"], row["key"])),
            "missions": self.missions,
            "coverage": self.coverage,
        }


def _recorded_amount(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _assignment(
    index: int,
    name: Any,
    address: Any,
    system: Any,
    amount: int | None,
    *,
    reasons: Iterable[str] = (),
    quantity_state: str | None = None,
    direction: str | None = None,
    effect_index: int | None = None,
    entry_index: int | None = None,
) -> dict[str, Any]:
    name = name.strip() if isinstance(name, str) else ""
    key = faction_key(name)
    address = address if type(address) is int and address > 0 else None
    why = list(reasons)
    if not key and "unknown_faction" not in why:
        why.append("unknown_faction")
    if address is None and "unknown_system" not in why:
        why.append("unknown_system")
    state = quantity_state or ("known" if amount is not None else "unknown")
    if state == "unknown" and "unknown_amount" not in why:
        why.append("unknown_amount")
    return {
        "index": index,
        "faction_key": key or None,
        "faction_name": name if key else None,
        "system_address": address,
        "system_name": system if isinstance(system, str) and system.strip() else None,
        "quantity_state": state,
        "amount": amount,
        "direction": direction,
        "effect_index": effect_index,
        "entry_index": entry_index,
        "reasons": list(dict.fromkeys(why)),
    }


def _other_bgs(
    event: str,
    ev: Mapping[str, Any],
    ctx: _Context,
    givers: Mapping[int, str],
    pilots: Mapping[str, bool],
    legacy_faction: str | None,
) -> dict[str, Any] | None:
    """Decode attribution once; preserve lazy legacy quantities beside typed observations."""
    items: list[dict[str, Any]] = []
    kind, giver = "", None

    def add(
        owner: Any, amount: int | None, legacy_owner: Any, old: Callable[[], int], reasons: Iterable[str] = ()
    ) -> None:
        a = _assignment(len(items), owner, ctx.address, ctx.name, amount, reasons=reasons)
        a["legacy_owner"] = legacy_owner
        a["legacy_amount"] = old() if legacy_faction and same_faction(legacy_owner, legacy_faction) else 0
        items.append(a)

    if event in ("MissionFailed", "MissionAbandoned"):
        kind = "failed"
        mission = ev.get("MissionID")
        legacy_giver = givers.get(mission) if isinstance(mission, int) else None
        giver = givers.get(mission) if type(mission) is int else None
        add(giver, 1, legacy_giver, lambda: 1, () if giver else ("unknown_giver",))
    elif event == "RedeemVoucher":
        if str(ev.get("Type") or "") not in ("bounty", "CombatBond"):
            return None
        kind = "bounties"
        raw = ev.get("Factions")
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, Mapping):
                    add(
                        item.get("Faction"),
                        _recorded_amount(item.get("Amount")),
                        item.get("Faction"),
                        lambda item=item: _int(item.get("Amount")),
                    )
            if not items:
                add(None, None, None, lambda: 0)
        else:
            add(
                ev.get("Faction"), _recorded_amount(ev.get("Amount")), ev.get("Faction"), lambda: _int(ev.get("Amount"))
            )
    elif event in ("MarketSell", "SellExplorationData", "MultiSellExplorationData", "SellOrganicData"):
        owner = ctx.station_fact
        reserve = () if owner else ("unknown_station_faction",)
        if event == "MarketSell":
            kind = "trade"
            values = [_recorded_amount(ev.get(k)) for k in ("TotalSale", "AvgPricePaid", "Count")]
            amount = max(0, values[0] - values[1] * values[2]) if all(v is not None for v in values) else None
            add(
                owner,
                amount,
                ctx.station_faction,
                lambda: max(0, _int(ev.get("TotalSale")) - _int(ev.get("AvgPricePaid")) * _int(ev.get("Count"))),
                reserve,
            )
        elif event in ("SellExplorationData", "MultiSellExplorationData"):
            kind = "exploration"
            total = _recorded_amount(ev.get("TotalEarnings"))
            base, bonus = (_recorded_amount(ev.get(k)) for k in ("BaseValue", "Bonus"))
            amount = total if total else base + bonus if base is not None and bonus is not None else total
            add(
                owner,
                amount,
                ctx.station_faction,
                lambda: _int(ev.get("TotalEarnings")) or _int(ev.get("BaseValue")) + _int(ev.get("Bonus")),
                reserve,
            )
        else:
            kind = "organic"
            raw = ev.get("BioData")
            values = (
                [
                    (_recorded_amount(x.get("Value")), _recorded_amount(x.get("Bonus")))
                    for x in raw
                    if isinstance(x, Mapping)
                ]
                if isinstance(raw, list)
                else []
            )
            amount = (
                sum(a + b for a, b in values)
                if isinstance(raw, list)
                and len(values) == len(raw)
                and all(a is not None and b is not None for a, b in values)
                else None
            )
            add(
                owner,
                amount,
                ctx.station_faction,
                lambda: sum(
                    _int(x.get("Value")) + _int(x.get("Bonus"))
                    for x in ev.get("BioData") or []
                    if isinstance(x, Mapping)
                ),
                reserve,
            )
    elif event == "CommitCrime" and str(ev.get("CrimeType") or "") == "murder":
        kind = "power_kills" if _power_agent(pilots, ev) else "faction_kills"
        for owner in justice.faction_issuers(ev) or [None]:
            add(owner, 1, owner, lambda: 1, () if faction_key(owner) else ("unknown_jurisdiction",))
    else:
        return None
    return {"kind": kind, "giver": giver, "assignments": items}


class _BgsFacts:
    """Collect new faction facts alongside the unchanged legacy projection."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.depots: dict[tuple[int | None, str | None, int | None, str | None], dict[str, int]] = {}

    def purchased(self, row: sqlite3.Row, ev: Mapping[str, Any], dock: Mapping[str, Any], ctx: _Context) -> None:
        market = ev.get("MarketID")
        matched = type(market) is int and market > 0 and dock.get("MarketID") == market
        if matched and isinstance(dock.get("StationType"), str) and dock["StationType"] in PLAYER_CARRIER_STATION_TYPES:
            return
        owner = ctx.station_fact if matched and ctx.station_market_id == market else None
        station = dock.get("StationName") if matched else None
        amount = _recorded_amount(ev.get("TotalCost"))
        if "TotalCost" not in ev:
            price, count = _recorded_amount(ev.get("BuyPrice")), _recorded_amount(ev.get("Count"))
            if price is not None and count:
                amount = price * count
        address = dock.get("SystemAddress", ctx.address) if matched else ev.get("SystemAddress")
        system = dock.get("StarSystem", ctx.name) if matched else ev.get("StarSystem")
        assignment = _assignment(
            0, owner, address, system, amount, reasons=() if owner else ("unknown_station_faction",)
        )
        self.add(
            row["event_id"],
            row["timestamp"],
            {
                "kind": "purchase",
                "giver": None,
                "assignments": [assignment],
                **({"port": station} if isinstance(station, str) and station.strip() else {}),
            },
        )

    def delivered(self, ev: dict[str, Any], dock: Mapping[str, Any]) -> None:
        cargo = construction_delivery(ev)
        if not cargo:
            return
        market = ev.get("MarketID")
        market = market if type(market) is int and market > 0 else None
        place = dock if market is not None and market == dock.get("MarketID") else {}
        address = place.get("SystemAddress")
        system, station = place.get("StarSystem"), place.get("StationName")
        key = (
            address if type(address) is int and address > 0 else None,
            system if isinstance(system, str) and system.strip() else None,
            market,
            station if isinstance(station, str) and station.strip() else None,
        )
        totals = self.depots.setdefault(key, {})
        for commodity, amount in cargo.items():
            totals[commodity] = totals.get(commodity, 0) + amount

    def depot_totals(self) -> list[dict[str, Any]]:
        groups: dict[int | None, list] = {}
        for (address, system, market, station), cargo in self.depots.items():
            groups.setdefault(market, []).append((address, system, station, cargo))
        records = []
        for market, entries in groups.items():
            addresses = {address for address, _, _, _ in entries if address is not None}
            systems = {system for _, system, _, _ in entries if system is not None}
            stations = {station for _, _, station, _ in entries if station is not None}
            totals: dict[str, int] = {}
            for _, _, _, cargo in entries:
                for commodity, amount in cargo.items():
                    totals[commodity] = totals.get(commodity, 0) + amount
            records.append(
                {
                    "address": next(iter(addresses)) if len(addresses) == 1 and len(systems) <= 1 else None,
                    "system": next(iter(systems)) if len(systems) == 1 and len(addresses) <= 1 else None,
                    "market": market,
                    "station": next(iter(stations)) if len(stations) == 1 else None,
                    "cargo": dict(sorted(totals.items())),
                }
            )
        return records

    def add(self, key: int, moment: str, found: Mapping[str, Any]) -> None:
        try:
            parse_timestamp(moment)
            at, reasons = moment, []
        except (ValueError, TypeError, OverflowError):
            at, reasons = None, ["invalid_date"]
        assignments = [
            {k: v for k, v in a.items() if k not in ("legacy_owner", "legacy_amount")} for a in found["assignments"]
        ]
        giver = found["giver"]
        giver = giver.strip() or None if isinstance(giver, str) else None
        self.events.append(
            {
                "key": key,
                "kind": found["kind"],
                **{k: found[k] for k in ("market", "port", "opponent") if k in found},
                "at": at,
                "giver": giver,
                "assignments": assignments,
                "reasons": reasons,
            }
        )

    def finish(
        self, conn: sqlite3.Connection, missions: Mapping[str, Any], period: str, start: datetime, end: datetime
    ) -> dict[str, Any]:
        from emerit import bgs_factions

        for mission in missions["missions"]:
            items = []
            for effect in mission["effects"]:
                entries = effect["influence"]
                for entry in entries:
                    items.append(
                        _assignment(
                            len(items),
                            effect["faction_name"],
                            entry["system_address"],
                            entry["system_name"],
                            entry["amount"],
                            reasons=[*effect["reasons"], *entry["reasons"]],
                            direction=entry["direction"],
                            effect_index=effect["index"],
                            entry_index=entry["index"],
                        )
                    )
                if not entries:
                    items.append(
                        _assignment(
                            len(items),
                            effect["faction_name"],
                            None,
                            None,
                            None,
                            reasons=[*effect["reasons"], "no_influence_entry"],
                            quantity_state="none",
                            effect_index=effect["index"],
                        )
                    )
            if not items:
                items = [_assignment(0, None, None, None, None, reasons=mission["reasons"], quantity_state="none")]
            self.events.append(
                {
                    "key": mission["key"],
                    "kind": "mission",
                    "at": mission["at"],
                    "giver": mission["giver"],
                    "assignments": items,
                    "reasons": list(mission["reasons"]),
                }
            )
        addresses = sorted(
            {
                a["system_address"]
                for e in self.events
                for a in e["assignments"]
                if a["system_address"] is not None and a["system_name"] is None and a["system_address"] <= 2**63 - 1
            }
        )
        names = {}
        for offset in range(0, len(addresses), 500):
            chunk = addresses[offset : offset + 500]
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT system_address,name FROM systems WHERE system_address IN ({marks})", chunk
            ):
                if isinstance(row[1], str) and row[1].strip():
                    names[int(row[0])] = row[1].strip()
        factions: dict[str, set[str]] = {}
        for event in self.events:
            for a in event["assignments"]:
                if a["system_name"] is None:
                    a["system_name"] = names.get(a["system_address"])
                if a["faction_key"]:
                    factions.setdefault(a["faction_key"], set()).add(a["faction_name"])
        records = [
            {"key": key, "name": min(values, key=lambda s: (s.casefold(), s))} for key, values in factions.items()
        ]
        records.sort(key=lambda f: (f["name"].casefold(), f["name"], f["key"]))
        self.events.sort(key=lambda e: (e["at"] is None, e["at"] or "", e["key"]))
        return {
            "schema_version": 1,
            "period": period,
            "start": iso_utc(start),
            "end": iso_utc(end),
            "events": self.events,
            "factions": records,
            "coverage": bgs_factions.coverage(self.events),
            **({"deliveries": self.depot_totals()} if self.depots else {}),
        }


def _summarize(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str,
    faction: str | None,
    squad: Iterable[int],
    start: datetime,
    end: datetime,
    shares: bool = True,
    closed: bool = False,
    mission_facts: _MissionFacts | None = None,
    bgs_facts: _BgsFacts | None = None,
    choices: list[merit_origins.Choice] | None = None,
) -> tuple[dict[str, Any], Trail]:
    """`summarize`, et la piste datée de ce qu'il a compté, système par système : chaque gain de mérites (instant,
    sorte, mérites) et chaque action pour la faction suivie (instant, champ de `FactionWork`, quantité). La même
    passe sur les journaux : la piste ne recompte rien. `shares` : calculer ta part des compteurs."""
    power = canonical_power(power) or power  # « A. Lavigny-Duval » des journaux comme le nom complet des réglages
    squad_set = {int(address) for address in squad}
    begin, finish = iso_utc(start), iso_utc(end)
    real, parts = pledge.merit_lines(conn, begin, finish)
    owner_sql, owners = _personal_scope(conn) if bgs_facts is not None else ("", ())
    ctx = _seed_context(conn, begin, real, (owner_sql, owners))
    origins = merit_origins.candidates(conn, rules, start, end)
    givers: dict[int, str] = {}
    for row in conn.execute(
        "SELECT payload FROM journal_events WHERE event = 'MissionAccepted' AND timestamp >= ? AND timestamp < ?"
        f"{owner_sql}",
        (iso_utc(start - timedelta(days=MISSION_MEMORY_DAYS)), finish, *owners),
    ):
        ev = _payload(row)
        if isinstance(ev.get("MissionID"), int) and isinstance(ev.get("Faction"), str):
            givers[int(ev["MissionID"])] = str(ev["Faction"])
    boosts = Boosts.load(
        conn, rules
    )  # escadron et cible du jour relevée : ils majorent tes mérites sans majorer les points
    watch = _watch(conn, rules, start)  # le juge des affectations de la dérivation, sur les mêmes événements
    systems: dict[int | None, SystemWork] = {}
    uncertain: dict[tuple[str, ...], SystemWork] = {}
    trail: Trail = {}
    operation = 0
    # pilotes scannés jusqu'au bout dans le système où tu es : qui vole pour une puissance (victimes des meurtres)
    pilots: dict[str, bool] = {}
    handin = _previous_handin(conn, rules, start, real)
    for row in conn.execute(
        "SELECT payload FROM journal_events WHERE event = 'ShipTargeted' AND timestamp >= ? AND timestamp < ?"
        " AND timestamp >= COALESCE((SELECT MAX(timestamp) FROM journal_events WHERE timestamp < ?"
        f" AND event IN (?, ?, ?){owner_sql}), ''){owner_sql} ORDER BY timestamp, event_id",
        (iso_utc(start - SCAN_MEMORY), begin, begin, *CONTEXT_EVENTS, *owners, *owners),
    ):
        _scanned(pilots, _payload(row))

    def work(address: int | None, name: str | None = None) -> SystemWork:
        entry = systems.get(address)
        if entry is None:
            unlocated = address is None and name is None
            label = N_("système inconnu") if unlocated else name or (str(address) if address else "?")
            entry = systems[address] = SystemWork(address=address, name=label, unknown_location=unlocated)
        elif name and entry.name in ("?", str(address)):
            entry.name = name
        return entry

    def mark(entry: SystemWork, moment: str, name: str, amount: int) -> None:
        """Une action pour la faction suivie : comptée dans le système, et datée dans sa piste."""
        setattr(entry.faction, name, getattr(entry.faction, name) + amount)
        if entry.address is not None and amount:
            trail.setdefault(entry.address, {"merits": [], "faction": []})["faction"].append(
                {"at": moment, "field": name, "amount": amount}
            )

    def book(
        place: SystemWork, here: SystemWork | None, kind: str, gained: int, moment: str, credit: _Context
    ) -> dict[str, Any] | None:
        """Compte un gain de cette sorte dans le système (mérites, points) et le date dans sa piste ; rend l'entrée."""
        place.merits[kind] = place.merits.get(kind, 0) + gained
        squadron, focus = boosts.at(rules, credit, credit.pledged_power, kind, moment)
        if kind in CP_KINDS:
            # gain par gain : en sape, la partie entière de chaque gain ÷ 4,6 (mesuré), ÷ 5,06 avec l'avantage
            # d'escadron, ÷ 6,16 avec lui dans la cible du jour relevée, comme la synthèse du cycle ; le renfort
            # d'un système sous son plancher se corrige avec ses relevés (`_shares`)
            place.cp[kind] = place.cp.get(kind, 0.0) + tracking.gain_points(
                rules, kind, gained, squadron=squadron, focus=focus
            )
        if here is None or here.address is None:
            return None
        here.power, here.state = credit.power, credit.state
        entry = {
            "at": moment,
            "kind": kind,
            "merits": gained,
            "squadron": squadron,
            "focus": focus,
            "power": credit.pledged_power,
        }
        trail.setdefault(here.address, {"merits": [], "faction": []})["merits"].append(entry)
        return entry

    def give_back(token: Mapping[str, Any], gained: int) -> None:
        """Une vente de données reprend une ligne de sa rafale que le juge avait prise pour une affectation (elle paie
        avant d'être écrite, `trials.AssignmentWatch.reclaim`) : le gain passe dans la sorte qu'il aurait eue."""
        place, kind = token["place"], str(token["kind"])
        left = place.merits.get("assignment", 0) - gained
        if left > 0:
            place.merits["assignment"] = left
        else:
            place.merits.pop("assignment", None)
        place.merits[kind] = place.merits.get(kind, 0) + gained
        squadron, focus = token["boosts"]
        if kind in CP_KINDS:
            place.cp[kind] = place.cp.get(kind, 0.0) + tracking.gain_points(
                rules, kind, gained, squadron=squadron, focus=focus
            )
        if token.get("entry") is not None:
            token["entry"].update(kind=kind, squadron=squadron, focus=focus)

    events = _sources((*EVENTS, *market_law.RECEIPTS, "LoadGame", "Shutdown") if bgs_facts is not None else EVENTS)
    source_lot = market_law.SourceLot()
    lot_owner = None
    dock, dock_scope = {}, None
    if bgs_facts is not None:
        prior = conn.execute(
            "SELECT event,payload,commander_scope FROM journal_events WHERE timestamp<? "
            "AND event IN ('Docked','Undocked','FSDJump','CarrierJump','Location','LoadGame','Shutdown') "
            f"{owner_sql} ORDER BY timestamp DESC,file_id DESC,line_no DESC LIMIT 1",
            (begin, *owners),
        ).fetchone()
        if prior is not None:
            data = _payload(prior)
            if prior["event"] == "Docked" or prior["event"] == "Location" and data.get("Docked") is True:
                dock, dock_scope = data, prior["commander_scope"]
    marks = ", ".join("?" for _ in events)
    for row in conn.execute(
        "SELECT event_id, event, timestamp, payload, commander_scope FROM journal_events WHERE"
        " timestamp >= ? AND timestamp < ?"
        f" AND event IN ({marks}){owner_sql} ORDER BY timestamp, file_id, line_no, event_id",
        (begin, finish, *events, *owners),
    ):
        event, moment = str(row["event"]), str(row["timestamp"])
        ev = _payload(row)
        if bgs_facts is not None:
            if event in (*CONTEXT_EVENTS, "Docked", "Undocked", "LoadGame", "Shutdown"):
                dock = ev if event == "Docked" or event == "Location" and ev.get("Docked") is True else {}
                dock_scope = row["commander_scope"]
            elif event == "FactionKillBond" and not ctx.operation:
                # The award belongs to the issuing faction at the combat site.
                # Redemption can happen elsewhere, or outside this period.
                opponent = ev.get("VictimFaction")
                bgs_facts.add(
                    int(row["event_id"]),
                    moment,
                    {
                        "kind": "bond",
                        "giver": None,
                        "opponent": opponent.strip() if isinstance(opponent, str) and opponent.strip() else None,
                        "assignments": [
                            _assignment(
                                0, ev.get("AwardingFaction"), ctx.address, ctx.name, _recorded_amount(ev.get("Reward"))
                            )
                        ],
                    },
                )
            elif event in ("MarketBuy", "ColonisationContribution"):
                port_record = dock if row["commander_scope"] == dock_scope else {}
                if event == "MarketBuy":
                    bgs_facts.purchased(row, ev, port_record, ctx)
                else:
                    bgs_facts.delivered(ev, port_record)
        trade_facts = None
        if bgs_facts is not None and (event in market_law.RECEIPTS or event == "MarketSell"):
            if row["commander_scope"] != lot_owner:
                source_lot.forget()
                lot_owner = row["commander_scope"]
            market = ev.get("MarketID")
            proved = (
                ctx.station_fact
                and type(market) is int
                and market > 0
                and market == ctx.station_market_id
                and market == dock.get("MarketID")
                and row["commander_scope"] == dock_scope
            )
            port = market_law.port_type(ctx.station_government, rules) if proved else None
            origin = source_lot.observe(event, ev, ctx.station_fact if port == "criminal" and lot_owner else None)
            if event == "MarketSell" and not rules.power_kills.legacy_reward(moment):
                trade_facts = market_law.sale(ev, port, origin)
        if event in PLEDGE_EVENTS and (event != "PowerplayMerits" or real.get(int(row["event_id"]), 0) > 0):
            reported = pledge.affiliation(event, ev)
            if reported is not None:
                ctx.pledged_power = reported
        _saw(watch, event, ev, moment)
        for _when, back, token in watch.reclaim():
            if isinstance(token, dict) and token.get("place") is not None:
                give_back(token, back)
        if event in CONTEXT_EVENTS:
            ctx.arrive({**ev, "event": event})
            pilots.clear()  # les pilotes scannés ailleurs ne croiseront pas ici
            continue
        if event == "ShipTargeted":
            _scanned(pilots, ev)
            continue
        if event == "Docked":
            ctx.dock(ev)
            continue
        if event == "Undocked":
            ctx.station_faction = None
            ctx.station_fact = None
            continue
        if event == "GameModeChange":
            ctx.operation = str(ev.get("GameMode") or "") == "Operation"
            continue
        if event in HANDIN_EVENTS:
            handin = _handin_of(rules, event, ev, moment)
            continue
        here = work(ctx.address, ctx.name) if ctx.address is not None else None
        if event == "PowerplayMerits":
            earned_power = ctx.pledged_power
            # ce que la ligne ajoute vraiment au compteur du jeu : ses doublons ne comptent pas (D175)
            gained = real.get(int(row["event_id"]), _int(ev.get("MeritsGained")))
            if gained <= 0:
                continue
            quest: dict[str, Any] = {}
            lines = parts.get(int(row["event_id"]))
            split = _quest_part(ctx, rules, watch, boosts.squadron, lines, gained, moment, quest)
            if split:
                # une quête hebdomadaire détaillée dans la ligne : à part, le reste suit son cours (comme la dérivation,
                # `trials.Deriver._merits`) ; jamais en mode Opération
                place = here or work(None)
                other = _kind(ctx, earned_power, rules)
                entry = book(place, here, "assignment", split, moment, ctx)
                quest.update(
                    place=place, entry=entry, kind=other, boosts=boosts.at(rules, ctx, earned_power, other, moment)
                )
                gained -= split
            # les mérites d'une remise de sauvetage ne montent pas le compteur d'ici, ni ceux d'une affectation : à part
            # (`_handin_kind`, `_gain_kind`)
            token: dict[str, Any] = {}
            kind = _gain_kind(ctx, earned_power, rules, handin, watch, boosts.squadron, gained, moment, token)
            if kind == "operation":
                operation += gained
                continue
            credit, kind = _credit(conn, rules, ctx, kind, gained, origins.get(row["event_id"]), choices)
            if credit is not ctx:
                here = work(credit.address, credit.name) if credit.address is not None else None
            if credit.possible_origins:
                names = credit.possible_origins
                place = uncertain.setdefault(names, SystemWork(address=None, name=names[0], possible_origins=names))
            else:
                place = here or work(None)
            entry = book(place, here, kind, gained, moment, credit)
            if kind == "assignment":
                # de quoi le rendre à sa sorte si une vente de données le reprend (`give_back`)
                other = _kind(ctx, earned_power, rules)
                token.update(
                    place=place, entry=entry, kind=other, boosts=boosts.at(rules, ctx, earned_power, other, moment)
                )
            place.seen(moment)
            continue
        effects = _mission_effects(ev) if event == "MissionCompleted" else None
        if event == "MissionCompleted" and mission_facts is not None:
            mission_facts.add(int(row["event_id"]), moment, ev, effects)
        other = (
            _other_bgs(event, ev, ctx, givers, pilots, faction if here is not None else None)
            if (bgs_facts is not None or faction and here is not None)
            else None
        )
        if other is not None and bgs_facts is not None:
            if trade_facts:
                other["market"] = trade_facts
            bgs_facts.add(int(row["event_id"]), moment, other)
        if not faction:
            continue
        if event == "MissionCompleted":
            for effect in effects:
                if not isinstance(effect, Mapping) or not same_faction(effect.get("Faction"), faction):
                    continue
                touched = False
                for entry in effect.get("Influence") or []:
                    if not isinstance(entry, Mapping):
                        continue
                    address = entry.get("SystemAddress")
                    target = work(int(address)) if isinstance(address, int) and not isinstance(address, bool) else here
                    if target is None:
                        continue
                    trend = str(entry.get("Trend") or "")
                    if trend.startswith("Up"):
                        mark(target, moment, "influence_up", _pluses(entry.get("Influence")))
                    elif trend.startswith("Down"):
                        mark(target, moment, "influence_down", _pluses(entry.get("Influence")))
                    target.seen(moment)
                    if not touched:
                        mark(target, moment, "missions", 1)
                        touched = True
                if not touched and here is not None:
                    mark(here, moment, "missions", 1)
                    here.seen(moment)
        elif other is not None and here is not None:
            amount = sum(a["legacy_amount"] for a in other["assignments"] if same_faction(a["legacy_owner"], faction))
            matching = any(same_faction(a["legacy_owner"], faction) for a in other["assignments"])
            if matching and (other["kind"] != "bounties" or amount):
                mark(here, moment, other["kind"], amount)
                here.seen(moment)
    kept = [entry for entry in systems.values() if entry.total_merits or not entry.faction.empty()]
    kept.extend(uncertain.values())
    _enrich(conn, kept, faction, start, power, squad_set)
    if shares:
        _shares(conn, rules, kept, trail, power, start, end, closed)
    return _assemble(kept, rules, power, faction, operation, start, end, squad_set, conn), trail


def _shares(
    conn: sqlite3.Connection,
    rules: GameRules,
    kept: Iterable[SystemWork],
    trail: Trail,
    power: str,
    start: datetime,
    end: datetime,
    closed: bool = False,
) -> None:
    """Ta part du compteur de chaque système où tu as gagné des mérites qui le touchent (déstabilisation, renforcement,
    acquisition), lue sur ses relevés de la période (`tracking.system_share`) ; tes points de renforcement y prennent le
    taux de l'Emergency Defence quand le système était sous son plancher au dernier relevé d'avant le gain, comme la
    fiche : la colonne « ≈ PC » dit les mêmes points que ta part."""
    for entry in kept:
        kinds = [kind for kind in tracking.KINDS if entry.merits.get(kind)]
        if entry.address is None or not kinds:
            continue
        cycles = tracking.load_cycles(conn, rules, entry.address, start, end)
        merits = tracking.merits_from(trail.get(entry.address, {}).get("merits", []), rules, cycles)
        for kind in kinds:
            share = tracking.system_share(rules, cycles, merits, kind, start, end, power=power, closed=closed)
            if kind == "undermining":
                # les jours où les compteurs proposent la cible du jour que tu n'as pas relevée : ta part les nomme,
                # et dit ceux dont la preuve n'est que probable
                entries = focus.days(
                    rules,
                    power,
                    cycles,
                    merits,
                    repo.system_focus_days(conn, entry.address, rules=rules.focus),
                    since=start,
                    now=end,
                )
                focus.attach_proposals(share, entries, rules, merits, start, end)
            entry.share[kind] = share.as_dict()
            entry.cp[kind] = share.cp


def _real_merits(conn: sqlite3.Connection, begin: str, finish: str) -> dict[int, int]:
    """Gain réel de chaque `PowerplayMerits` de la période, doublons du jeu écartés (`trials.real_merits`) : lu
    depuis le dernier relevé `Powerplay` d'avant la période, qui donne le total dont repart le compte."""
    return pledge.merit_lines(conn, begin, finish)[0]


def _quest_part(
    ctx: _Context,
    rules: GameRules,
    watch: Any,
    squadron: Mapping[str, str],
    parts: Sequence[int] | None,
    gained: int,
    moment: str,
    token: Any = None,
) -> int:
    """Return the weekly assignment amount itemized immediately after a mixed merit award. The remaining merits can
    still be paired with the activity. A full assignment payment, operation mode or missing itemization
    contributes zero here.
    """
    from emerit import trials  # import local : le module de dérivation est lourd

    if ctx.operation or not parts:
        return 0
    try:
        at = parse_timestamp(moment)
    except ValueError:
        return 0
    advantage = rules.merit_advantage(squadron, at, system_faction=ctx.faction)
    return int(trials.assignment_part(watch, parts, gained, at, advantage, token))


def merits_between(conn: sqlite3.Connection, start: datetime, end: datetime) -> int:
    """Tes mérites gagnés entre `start` et `end`, doublons du jeu écartés (D175) : le total que `summarize` range par
    système et par sorte (`totals.total_merits`), sans le reste du bilan. Le bandeau de contexte y lit les mérites du
    cycle : le chiffre de l'écran Bilan sur « depuis le tick », par la même règle (`_real_merits`, un gain nul ou
    démenti ne compte pas), en deux lectures indexées des journaux."""
    begin, finish = iso_utc(start), iso_utc(end)
    real = _real_merits(conn, begin, finish)
    total = 0
    for row in conn.execute(
        "SELECT event_id, payload FROM journal_events WHERE event = 'PowerplayMerits' AND timestamp >= ?"
        " AND timestamp < ? ORDER BY timestamp, event_id",
        (begin, finish),
    ):
        gained = real.get(int(row["event_id"]), _int(_payload(row).get("MeritsGained")))
        if gained > 0:
            total += gained
    return total


def cycle_merits(conn: sqlite3.Connection, now: datetime) -> int:
    """Tes mérites du cycle Powerplay en cours : `merits_between` sur la période « tick » de `period_bounds`."""
    start, end = period_bounds("tick", now)
    return merits_between(conn, start, end)


def _enrich(
    conn: sqlite3.Connection,
    kept: list[SystemWork],
    faction: str | None,
    start: datetime,
    power: str,
    squad: set[int],
) -> None:
    """Noms des systèmes cités par une mission, présence et influence de la faction, groupe de chaque système."""
    addresses = [entry.address for entry in kept if entry.address is not None]
    names: dict[int, tuple[str, str | None, str | None]] = {}
    present: dict[int, float | None] = {}
    for index in range(0, len(addresses), 500):
        chunk = addresses[index : index + 500]
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT system_address, name, controlling_power, powerplay_state FROM systems"
            f" WHERE system_address IN ({marks})",
            chunk,
        ):
            names[int(row[0])] = (str(row[1] or row[0]), canonical_power(row[2]), row[3])
        if faction:
            for row in conn.execute(
                f"SELECT system_address, faction, influence FROM system_factions WHERE system_address IN ({marks})",
                chunk,
            ):
                if same_faction(row[1], faction):
                    present[int(row[0])] = float(row[2]) if row[2] is not None else None
    for entry in kept:
        if entry.address is None:
            continue
        known = names.get(entry.address)
        if known is not None:
            if entry.name in ("?", str(entry.address)):
                entry.name = known[0]
            if entry.power is None and entry.state is None:  # un système touché par une mission, jamais visité
                entry.power, entry.state = known[1], known[2]
        entry.target = entry.address in squad
        entry.faction_present = entry.address in present
        entry.influence = present.get(entry.address)
        if entry.faction_present and faction:
            entry.influence_delta = _influence_delta(conn, entry.address, faction, start)
        if entry.target:
            entry.group = "squad"
        elif power and entry.power == power:
            entry.group = "power"
        elif entry.faction_present or not entry.faction.empty():
            entry.group = "faction"
        else:
            entry.group = "other"


def _influence_delta(conn: sqlite3.Connection, address: int, faction: str, start: datetime) -> float | None:
    """Variation d'influence de la faction dans le système depuis le début de la période (historique des factions)."""
    runs = []
    for name, value, first, last in conn.execute(
        "SELECT faction, influence, first_seen_at, last_seen_at FROM faction_history"
        " WHERE system_address=? AND influence IS NOT NULL",
        (address,),
    ):
        if same_faction(name, faction):
            try:
                runs.append(influence.Period(parse_timestamp(first), parse_timestamp(last), float(value)))
            except (TypeError, ValueError):
                continue
    if not runs:
        return None
    reference = influence.at(runs, max(start, min(run.first for run in runs)))
    latest = influence.at(runs, max(run.last for run in runs))
    return latest - reference if latest is not None and reference is not None else None


def _cp(entries: Iterable[SystemWork]) -> dict[str, float]:
    """Tes points de contrôle estimés de plusieurs systèmes, sorte par sorte : la somme de leurs gains
    (`SystemWork.cp`), jamais le total des mérites divisé d'un bloc."""
    out: dict[str, float] = {}
    for entry in entries:
        for kind, value in entry.cp.items():
            out[kind] = out.get(kind, 0.0) + value
    return {kind: value for kind, value in out.items() if value}


def _totals(entries: Iterable[SystemWork], rules: GameRules, operation: int = 0) -> dict[str, Any]:
    chosen = list(entries)
    merits: dict[str, int] = {}
    work = FactionWork()
    count = 0
    for entry in chosen:
        count += 1
        for kind, value in entry.merits.items():
            merits[kind] = merits.get(kind, 0) + value
        work.add(entry.faction)
    if operation:
        merits["operation"] = merits.get("operation", 0) + operation
    return {
        "merits": merits,
        "total_merits": sum(merits.values()),
        "cp": _cp(chosen),
        "faction": asdict(work),
        "systems": count,
        # ta part des compteurs des systèmes où tu as agi, sorte par sorte (`tracking.combine`)
        "share": {
            kind: tracking.combine((entry.share.get(kind) or {} for entry in chosen), kind)
            for kind in tracking.KINDS
            if merits.get(kind)
        },
    }


def _system_dict(entry: SystemWork, rules: GameRules) -> dict[str, Any]:
    data = asdict(entry)
    if not entry.unknown_location:
        del data["unknown_location"]
    if not entry.possible_origins:
        del data["possible_origins"]
    data["total_merits"] = entry.total_merits
    data["cp"] = _cp([entry])
    return data


def system_name(system: Mapping[str, Any], language: Lang) -> str:
    """Word an unlocated gain in the display language and preserve every reported system name."""
    if sites := system.get("possible_origins"):
        if len(sites) == 1:
            return language.tr(N_("Peut-être {0}")).format(sites[0])
        return language.tr(N_("{0} ou {1}")).format(", ".join(sites[:-1]), sites[-1])
    return language.tr(N_("Système inconnu")) if system.get("unknown_location") else str(system["name"])


def _assemble(
    kept: list[SystemWork],
    rules: GameRules,
    power: str,
    faction: str | None,
    operation: int,
    start: datetime,
    end: datetime,
    squad: set[int],
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    def weight(entry: SystemWork) -> tuple[float, str]:
        work = entry.faction
        effort = entry.total_merits + 100 * (work.influence_up + work.missions) + (work.trade + work.bounties) / 10_000
        return (-effort, entry.name)

    groups = []
    for key in GROUPS:
        chosen = sorted((entry for entry in kept if entry.group == key), key=weight)
        groups.append({"key": key, "systems": [_system_dict(entry, rules) for entry in chosen]})
    idle = sorted(squad - {entry.address for entry in kept if entry.address is not None})
    idle_names = []
    for address in idle:
        row = conn.execute("SELECT name FROM systems WHERE system_address = ?", (address,)).fetchone()
        idle_names.append({"address": address, "name": str(row[0]) if row is not None and row[0] else str(address)})
    return {
        "power": power,
        "faction": faction,
        "start": iso_utc(start),
        "end": iso_utc(end),
        "totals": _totals(kept, rules, operation),
        "targets": _totals((entry for entry in kept if entry.target), rules),
        "operation_merits": operation,
        "groups": groups,
        "idle_targets": idle_names,  # cibles d'escadron sans activité de ta part sur la période
    }


def load(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str,
    faction: str | None,
    squad: Iterable[int],
    period: str,
    now: datetime,
    local: tzinfo | None = None,
) -> dict[str, Any]:
    """`summarize` sur une période nommée (`PERIODS`) ; la période et son libellé accompagnent le résultat."""
    start, end = period_bounds(period, now, local)
    closed = period in CLOSED_PERIODS
    data = summarize(conn, rules, power=power, faction=faction, squad=squad, start=start, end=end, closed=closed)
    data["period"] = period
    data["period_label"] = PERIODS[period]
    return data


def load_recap(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str,
    faction: str | None,
    squad: Iterable[int],
    period: str,
    now: datetime,
    local: tzinfo | None = None,
) -> dict[str, Any]:
    """Acquire the unchanged activity and all mission-faction facts in one pass."""
    start, end = period_bounds(period, now, local)
    collector = _MissionFacts()
    all_factions = _BgsFacts()
    choices: list[merit_origins.Choice] = []
    activity, _trail = _summarize(
        conn,
        rules,
        power=power,
        faction=faction,
        squad=squad,
        start=start,
        end=end,
        closed=period in CLOSED_PERIODS,
        mission_facts=collector,
        bgs_facts=all_factions,
        choices=choices,
    )
    activity.update(period=period, period_label=PERIODS[period])
    missions = collector.finish(conn, period, start, end)
    return {
        "activity": activity,
        "mission_facts": missions,
        **({"origins": tuple(choices)} if choices else {}),
        "bgs_facts": all_factions.finish(conn, missions, period, start, end),
    }


def at_system(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str,
    faction: str | None,
    squad: Iterable[int],
    address: int,
    period: str,
    now: datetime,
    local: tzinfo | None = None,
) -> dict[str, Any]:
    """Ton activité dans un seul système sur la période (décision D171) : la ligne que ce système a dans le
    rapport d'activité (mérites par sorte, travail pour la faction suivie, son influence), ou `system` à None
    quand tu n'y as rien fait ; la période et ses bornes l'accompagnent."""
    data = load(conn, rules, power=power, faction=faction, squad=squad, period=period, now=now, local=local)
    found: dict[str, Any] | None = None
    for group in data["groups"]:
        for system in group["systems"]:
            if system.get("address") == address:
                found = {**system, "group": group["key"]}
                break
        if found is not None:
            break
    return {
        "period": data["period"],
        "period_label": data["period_label"],
        "start": data["start"],
        "end": data["end"],
        "power": data["power"],
        "faction": faction,
        "address": address,
        "system": found,
    }


def timeline(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str,
    faction: str | None,
    address: int,
    start: datetime,
    end: datetime,
) -> dict[str, list[dict[str, Any]]]:
    """Ce que tu as fait dans un système entre `start` et `end`, daté (suivi Powerplay, 29 septembre 2026) : tes gains
    de mérites (`merits` : instant, sorte, mérites) et tes actions pour la faction suivie (`faction` : instant, champ
    de `FactionWork`, quantité), tels que `summarize` les compte ; la fiche du système en tire ta part cumulée depuis
    le tick et les repères BGS de la courbe d'influence."""
    _data, trail = _summarize(conn, rules, power=power, faction=faction, squad=(), start=start, end=end, shares=False)
    found = trail.get(int(address)) or {}
    return {"merits": list(found.get("merits", [])), "faction": list(found.get("faction", []))}


def parse_period(value: str | None) -> str:
    return value if value in PERIODS else "tick"
