# SPDX-License-Identifier: GPL-3.0-or-later
"""Read selected systems from a single admitted ranking for comparison and search feedback."""

from dataclasses import replace
from math import dist

from emerit import candidates, sheet, terms
from emerit.app import present, views
from emerit.i18n import N_
from emerit.storage import repo


def laser_evidence(conn, address, name, rules):
    """Describe documented platinum geology independently of eligibility for other activities."""
    _, rings = candidates._rings(conn, address, name)
    classes = rules.rings_for("laser").get("platinum", ())
    compatible = [r for r in rings if r["kind"] == "ring" and r["class"] in classes]
    if not compatible:
        return N_("{0} au laser · aucun anneau compatible documenté.")
    surveys = candidates._hotspots(conn, address, name)[1]
    notes = [dict(row) for row in repo.res_notes(conn, address)]
    catalog = [r for r in candidates._res_evidence(conn, address, rules)[3] if r["kind"] == "catalog"]
    sites = candidates._sites([], catalog, rings, rules, name, notes)
    states = {candidates.laser_hotspot_status("platinum", r["key"], surveys, sites) for r in compatible}
    if "confirmed" in states:
        return N_("{0} au laser · hotspot confirmé sur un anneau compatible.")
    if states == {"absent"}:
        return N_("{0} au laser · les relevés excluent un hotspot sur les anneaux compatibles documentés.")
    return N_("{0} au laser · anneau compatible documenté, hotspot à vérifier.")


def absence_evidence(conn, address, name, rules, lang, terms_code):
    evidence = lang.tr(laser_evidence(conn, address, name, rules)).format(
        terms.term("commodity", "platinum", terms_code)
    )
    pads = conn.execute(
        f"SELECT DISTINCT {candidates._STATION_PAD_SQL} FROM stations st"
        f" WHERE st.system_address=? AND {candidates._FIXED_STATION_SQL}",
        (address,),
    ).fetchall()
    sizes = {r[0] for r in pads}
    known = [pad for pad in ("S", "M", "L") if pad in sizes]
    if known:
        evidence += " " + lang.tr(N_("Pads des stations fixes documentées · {0}.")).format(", ".join(known))
    if None in sizes:
        evidence += " " + lang.tr(N_("La taille du pad reste inconnue pour certaines stations."))
    position = conn.execute("SELECT x,y,z FROM systems WHERE system_address=?", (address,)).fetchone()
    if not position or any(v is None for v in position):
        evidence += " " + lang.tr(N_("Coordonnées du système inconnues."))
    buyer = conn.execute(
        "SELECT 1 FROM stations st JOIN market_observations m ON m.market_id=st.market_id"
        f" WHERE st.system_address=? AND {candidates._FIXED_STATION_SQL}"
        " AND m.is_latest=1 AND m.commodity='platinum' AND m.sell_price>0 LIMIT 1",
        (address,),
    ).fetchone()
    if not buyer:
        evidence += " " + lang.tr(N_("Aucun prix d’achat de {0} relevé dans les stations fixes du système.")).format(
            terms.term("commodity", "platinum", terms_code)
        )
    return evidence


def inspect(conn, run_id, systems, filters, now, rules, lang, terms_code, reference=None, *, local=False):
    run = repo.latest_candidate_run(conn)
    if not run or run["run_id"] != run_id:
        return None
    parameters = views._loads(run["parameters"], {})
    version = repo.candidate_projection_version(parameters)
    ships = candidates.received_ship_catalogue(parameters.get(candidates.FLEET_CATALOGUE_PARAMETER))
    result = []
    for address, name in systems:
        raw = conn.execute("SELECT * FROM candidates WHERE run_id=? AND system_address=?", (run_id, address)).fetchone()
        if raw is None:
            # A local ranking has only positions and rows. Its caller reads geology from the game database.
            evidence = "" if local else absence_evidence(conn, address, name, rules, lang, terms_code)
            result.append({"name": name, "address": address, "absent": evidence})
            continue
        row = views._decode_candidate(raw, projection_version=version, ship_catalogue=ships)
        if reference is not None:
            position = conn.execute("SELECT x,y,z FROM systems WHERE system_address=?", (address,)).fetchone()
            if position and all(v is not None for v in position):
                row["distance_ly"] = round(dist(reference, position), 1)
        cells = present.candidate_row(row, now, lang=lang, terms_code=terms_code)
        data = {
            field: cells[present.COLUMN_INDEX[field]]
            for field in ("score", "ship", "pad", "distance", "station", "price")
        }
        if row.get("best_sell_price") is not None:
            quote = present._sale_quote(row)
            if sheet.quote_mark(quote):
                data["price"] += " · " + lang.tr(N_("estimé"))
            elif row.get("best_price_observed_at") or quote.get("observed_at"):
                data["price"] += " · " + lang.tr(N_("relevé"))
        base = present.CandidateFilter(hide_excluded=False)
        reasons = []
        for field in filters.as_dict():
            value = getattr(filters, field)
            if value != getattr(base, field) and not present.filter_candidates(
                [row], spec=replace(base, **{field: value}), now=now
            ):
                label = lang.tr(present.FILTER_LABELS.get(field, N_("Systèmes écartés")))
                if field == "hide_excluded" and row.get("reasons"):
                    label = " · ".join([label, *row["reasons"]])
                reasons.append(label)
        checks = row.get("checklist") or []
        result.append(
            {**data, "name": name, "address": address, "checks": str(checks[0]) if checks else "—", "filters": reasons}
        )
    return result
