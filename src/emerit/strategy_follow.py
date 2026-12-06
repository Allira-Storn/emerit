# SPDX-License-Identifier: GPL-3.0-or-later
"""A commander's private instruction and the journal and system observations made during it."""

import json
from datetime import timedelta

from emerit import contribution, outings, share, strategy, terms, tracking
from emerit.i18n import N_
from emerit.powerplay import canonical_power, cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.storage import repo

PREFIX = "ui:strategy_instruction:"


def deadline(card, start):
    if card["kind"] != "bgs":
        return iso_utc(cycle_start(cycle_id(start) + 1))
    clock = card.get("bgs_tick")
    if not clock:
        return None
    hour, minute = map(int, clock.split(":"))
    end = start.replace(hour=hour, minute=minute, second=0, microsecond=0)
    margin = timedelta(hours=card.get("bgs_tick_margin") or 0)
    if end + margin <= start:
        end += timedelta(days=1)
    elif end - timedelta(days=1) + margin > start:
        end -= timedelta(days=1)
    return iso_utc(end + margin)


def observation(conn, plan, stamp):
    if plan["kind"] == "bgs":
        row = conn.execute(
            "SELECT influence, CASE WHEN last_seen_at<=? THEN last_seen_at ELSE first_seen_at END AS at"
            " FROM faction_history"
            " WHERE system_address=? AND faction=? AND first_seen_at<=? AND influence IS NOT NULL"
            " ORDER BY first_seen_at DESC LIMIT 1",
            (stamp, plan["address"], plan["faction"], stamp),
        ).fetchone()
    elif plan["kind"] == "acquisition":
        row = conn.execute(
            "SELECT conflict_progress,observed_at FROM pp_observations WHERE system_address=? AND cycle_id=?"
            " AND observed_at<=? AND conflict_progress IS NOT NULL ORDER BY observed_at DESC,obs_id DESC LIMIT 1",
            (plan["address"], plan["cycle"], stamp),
        ).fetchone()
        entries = strategy._loads(row[0]) if row else None
        for entry in entries if isinstance(entries, list) else ():
            if (
                isinstance(entry, dict)
                and canonical_power(entry.get("Power")) == plan["power"]
                and type(entry.get("ConflictProgress"))
                in (
                    float,
                    int,
                )
            ):
                return {"progress": entry["ConflictProgress"], "at": row["observed_at"]}
        return None
    else:
        row = conn.execute(
            "SELECT reinforcement,undermining,observed_at AS at FROM pp_observations"
            " WHERE system_address=? AND controlling_power=? AND cycle_id=? AND observed_at<=?"
            " ORDER BY observed_at DESC,obs_id DESC LIMIT 1",
            (plan["address"], plan["owner_power"], plan["cycle"], stamp),
        ).fetchone()
    return dict(row) if row else None


def save(conn, plan, identity):
    key = PREFIX + identity
    if plan is None:
        repo.delete_meta(conn, key)
        return
    repo.set_meta(conn, key, json.dumps({**plan, "baseline": observation(conn, plan, plan["at"])}))
    repo.set_meta(conn, PREFIX + "exists", "1")


def progress(conn, rules, now):
    if not repo.get_meta(conn, PREFIX + "exists") or not (identity := outings.owner(conn)):
        return None
    raw = repo.get_meta(conn, PREFIX + identity)
    if not raw:
        return None
    plan = json.loads(raw)
    start = parse_timestamp(plan["at"])
    finish = min(now, parse_timestamp(plan["until"])) if plan["until"] else now
    if finish < start:
        return None
    if plan["kind"] == "bgs":
        days = max((finish - start).days + 4, rules.strategy.bgs.tick_history_days)
        history = strategy._faction_systems(
            conn, None, finish, days, [plan["address"]], history_address=plan["address"]
        )
        if system := history.get(plan["address"]):
            ticks = [end for before, end in strategy.tick_intervals(system) if start <= before <= end <= finish]
            if ticks:
                finish = min(ticks)
                plan["tick_seen"] = iso_utc(finish)
    scope = identity.split(":", 1)[1]
    unknown_owner = conn.execute(
        "SELECT 1 FROM journal_events WHERE timestamp>=? AND timestamp<=? AND commander_scope IS NOT ? LIMIT 1",
        (plan["at"], iso_utc(finish), scope),
    ).fetchone()
    for kinds in (contribution.CONTEXT_EVENTS, ("Docked", "Undocked"), ("GameModeChange",)):
        names = ",".join("?" for _ in kinds)
        seed = conn.execute(
            f"SELECT commander_scope FROM journal_events WHERE event IN ({names}) AND timestamp<?"
            " ORDER BY timestamp DESC,event_id DESC LIMIT 1",
            (*kinds, plan["at"]),
        ).fetchone()
        if seed and seed[0] != scope:
            unknown_owner = True
    work = (
        None
        if unknown_owner
        else contribution.timeline(
            conn, rules, power=plan["power"], faction=plan["faction"], address=plan["address"], start=start, end=finish
        )
    )
    return {
        **plan,
        "owner": identity,
        "work": work,
        "latest": observation(conn, plan, iso_utc(finish)),
        "finished": finish < now,
    }


def describe(plan, lang):
    def date(stamp):
        return lang.date_time(parse_timestamp(stamp).astimezone(), year=True)

    lines = [f"{plan['name']} · {plan['action']}"]
    if plan.get("faction"):
        lines.append(plan["faction"])
    if plan.get("finished"):
        lines.append(lang.tr(N_("Suivi terminé.")))
    if plan.get("tick_seen"):
        lines.append(lang.tr(N_("Premier relevé après le tick BGS · {0}")).format(date(plan["tick_seen"])))
    elif deadline_at := plan.get("until"):
        if plan["kind"] == "bgs":
            begin = parse_timestamp(deadline_at) - timedelta(hours=2 * (plan.get("margin") or 0))
            lines.append(
                lang.tr(N_("Fenêtre estimée du tick BGS · {0} – {1}")).format(date(iso_utc(begin)), date(deadline_at))
            )
        else:
            lines.append(lang.tr(N_("Échéance du suivi le {0}")).format(date(deadline_at)))
    else:
        lines.append(lang.tr(N_("Horaire du tick BGS à vérifier.")))
    work = plan["work"]
    if work is not None:
        if plan["kind"] == "bgs":
            amounts = tracking.faction_work(work["faction"])
            lines.append(
                share.work_line(amounts, plan["faction"], lang)
                or lang.tr(N_("Aucune action de faction consignée depuis le début du suivi."))
            )
        else:
            lines.append(
                lang.tr(N_("Mérites consignés dans ce système depuis le début du suivi · {0}")).format(
                    lang.num(sum(r["merits"] for r in work["merits"]))
                )
            )
    else:
        lines.append(lang.tr(N_("Travail personnel indéterminé sur cette période.")))
    baseline, latest = plan.get("baseline"), plan.get("latest")
    if latest and baseline and latest["at"] > plan["at"] and latest["at"] > baseline["at"]:
        if plan["kind"] == "bgs":
            movement = lang.tr(N_("Influence observée · {0} → {1}")).format(
                lang.pct(baseline["influence"]), lang.pct(latest["influence"])
            )
        elif plan["kind"] == "acquisition":
            movement = lang.tr(N_("{0} · progression observée de {1} à {2}")).format(
                terms.term("effect", "acquisition"), lang.pct(baseline["progress"]), lang.pct(latest["progress"])
            )
        else:
            movement = lang.tr(N_("{0} · {1} → {2}. {3} · {4} → {5}.")).format(
                terms.term("effect", "reinforcement"),
                lang.num(baseline["reinforcement"]),
                lang.num(latest["reinforcement"]),
                terms.term("effect", "undermining"),
                lang.num(baseline["undermining"]),
                lang.num(latest["undermining"]),
            )
        lines.append(f"{movement} · {date(latest['at'])}")
    else:
        lines.append(lang.tr(N_("Évolution du système · deux relevés comparables sont nécessaires.")))
    return "\n".join(lines)
