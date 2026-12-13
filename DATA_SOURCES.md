# Data sources

Emerit reads the player's own game journals (read-only, never modified) and public data about the galaxy. Every
outbound request goes to one of the hosts below, over HTTPS, and is recorded locally in the `source_requests` table.
Nothing from the journals is ever sent anywhere, except the personal report (Recap screen) the player chooses to
post to their own Discord webhook.

| Source | What Emerit uses | How |
|--------|------------------|-----|
| [EDDN](https://github.com/EDCD/EDDN) (Elite Dangerous Data Network) | Live station markets, Powerplay states, minor faction states and conflicts, ring hotspots, volcanic activity and planetary mining signals, relayed from players running EDDN-enabled tools. | Subscriber only (`tcp://eddn.edcd.io:9500`). Emerit never uploads to EDDN. Ring hotspots from a Spansh dump are stored ring by ring under each ring's body number (the top nine bits of its `id64`), like a surface scan; only a ring without an id is summed at its body, read as a hypothesis. |
| [EDGalaxyData](https://edgalaxydata.space) | Daily archives of the EDDN feed, used for recent faction history and the latest dated faction rosters, Powerplay states and fixed-port identities in a starter database. | HTTPS GET of the archives for the days the player follows. |
| [Spansh](https://spansh.co.uk) | The populated galaxy dump (systems, stations, bodies, rings, markets) that seeds the local database; Powerplay states and system details, including volcanic activity and planetary mining signals, for the systems Emerit tracks. | HTTPS GET, with a User-Agent that identifies Emerit. The dump is downloaded only on the player's explicit command. |
| [Ardent Insight](https://ardent-insight.com) | Nearby market prices around the player's reference system. | HTTPS GET. |
| [EliteMining](https://github.com/Viper-Dude/EliteMining) and [EDPM](https://github.com/dj3520/EDPM) community lists | Player-gathered lists of RES sites, hotspot overlaps and high-yield platinum hotspots, used to place candidate mining sites; stored with their source, URL and reading date, never redistributed. | HTTPS GET of five files from `raw.githubusercontent.com`, weekly; system names still unknown locally are then resolved through Ardent Insight. |
| [Project page](https://allira.space/emerit) | The seed database (systems, stations, markets, rings of the Bubble, built from the Spansh dump with `emerit seed build`, optionally supplemented by dated EDDN prices, Powerplay readings, faction rosters and ring surveys), offered on an empty database. | Resumable HTTPS GET when the player chooses the seed. |
| [Emerit releases on GitHub](https://github.com/Allira-Storn/emerit/releases/latest) | The latest release manifest and the matching tagged Windows installer. | HTTPS GET for `latest.json` once a day (`EMERIT_UPDATE_CHECK=false` stops it). Installed Windows copies download the installer in the background by default. You can turn this off in Settings. Emerit verifies its SHA-256 before installation. Portable copies only show a notice. |
| [Elite Dangerous Wiki contributors, *Miner*, revision 167592](https://elite-dangerous.fandom.com/wiki/Miner?oldid=167592) | The hotspot, core and combined surface/sub-surface columns by mineral and ring class. | Adapted into a separate TOML table under CC BY-SA 3.0. |
| [Elite Dangerous Wiki](https://elite-dangerous.fandom.com) and the Frontier forums | Game rules cited in `src/emerit/data/game_rules.toml` (Powerplay control bands, states, squadron advantages), each with its source and reading date. | Facts only, quoted with their source. |

## Mining availability and measurements

Elite Dangerous Wiki contributors created the availability table in *Miner*. Emerit converts its nine availability flags for each mineral to game identifiers in `data/asteroid_mining.toml`. The adapted file is licensed under CC BY-SA 3.0. Source attribution and terms are available in the [article history](https://elite-dangerous.fandom.com/wiki/Miner?action=history), [Fandom licensing policy](https://www.fandom.com/licensing) and [licence text](https://creativecommons.org/licenses/by-sa/3.0/legalcode).

To reproduce the table, save the [MediaWiki revision response](https://elite-dangerous.fandom.com/api.php?action=parse&oldid=167592&prop=wikitext&format=json) and run `python tools/import_mining_sheet.py --wiki-json Miner.json`. The generator verifies the revision and table contents. Emerit reads the generated file locally.

The wiki groups laser, abrasion and sub-surface deposits. Independent reports for individual tools are cited in `data/game_rules.toml`. Conflicting or incomplete evidence is shown in the system sheet. Emerit's grouped prospect readings describe surface material in a ring class, including whether a hotspot for that mineral is documented on the ring. Several prospecting readings can refer to the same asteroid. Measured core throughput requires a session with a cracked asteroid. Market prices come from dated market observations.

## Pacing

The bundled rare-commodity catalogue contains 139 native identifiers explicitly
marked rare by [EDCD/EDDI](https://github.com/EDCD/EDDI/blob/develop/DataDefinitions/CommodityDefinition.cs),
retrieved on 2026-11-06. It contains no prices or stock figures and triggers no
runtime request. Source metadata accompanies `data/rare_goods.toml`; its
Apache-2.0 licence is included in `licenses/EDDI-LICENSE.md`.

Network jobs run on their own schedule, behind a floor that no trigger can bypass (`emerit.app.jobs.NETWORK_FLOORS`,
applied by the scheduler to interval, tick, event and command-line requests alike; an interval configured below the
floor is raised to it, and a failed pass counts for the floor too). The window has no manual refresh of a community
service; `emerit markets`, `powerplay-refresh`, `sites` and `history catch-up` refuse to run again before the floor,
and `emerit enrich` (like `emerit candidates --enrich N`) does not ask again for a system enriched in the last 30
days and takes at most 20 systems per call.

| Job | Source | When | Floor | Requests per pass |
|-----|--------|------|-------|-------------------|
| Markets | Ardent Insight | every 6 h, when a game session starts, when the reference system changes | 30 min | one per commodity (22; 41 with planetary mining) |
| Powerplay states | Spansh | every 12 h, one hour after the Thursday tick, when the player targets a system | 30 min | at most 100 system records, the player's targets first |
| Enrichment | Spansh | every hour, the sheets opened in the window first (once per system and session, within the same limit) | 5 min | five system dumps (`enrich_per_run`, capped at 20); a dump is not asked again for 30 days |
| Community lists | GitHub (EliteMining, EDPM), Ardent | every 7 days, or when Emerit's list of sources changes | 24 h | five files, then at most 200 name lookups for systems still unknown locally |
| Faction history | EDGalaxyData | every 12 h, one hour after the Thursday tick, when the followed faction, a target or a tracked power changes | 30 min | three archive files per missing day (`archive_days`, 30 by default), cached for 14 days |
| Update check | GitHub Releases | five minutes after launch, then once a day, or when the player checks in Settings | 6 h between automatic checks, measured from the last check | one GET of `latest.json` (a few hundred bytes). Installed copies download the matching installer automatically when enabled or on request. |

During scheduled enrichment, opening a system sheet puts it at the front of the queue. The job checks this queue
before choosing each destination. It searches for promising markets on its own read-only SQLite snapshot. Before
requesting a system dump for an automatic choice, it rechecks the system against the current ranking or market
criteria and the date of its last dump. Open sheets and automatic choices share the limit in the table above.

The local application log gives each enrichment pass a trace identifier. `enrichment_discovery` times the market
search, `enrichment_lock` records how long the worker waited for and held the shared writer, and
`enrichment_fetch_store` times the request together with the local update. The stage identifies an opened sheet,
a ranked destination or a market prospect.

Every request carries a User-Agent naming Emerit and its version, and requests are spaced at least 250 ms apart.

## Measured tables shipped with Emerit

`state_prices.toml`, `hotspot_rings.toml` and `price_decay.toml` in `src/emerit/data/` are measurements made with
Emerit's own tools on data relayed by EDDN and Spansh (millions of market readings, thousands of DSS ring scans).
Each file names the tool that produced it and the date of the measurement. `game_rules.toml` also carries values
measured in play (merits per control point, mining merit law, bonus factors), each with its date and the number of
observations behind it. `game_terms.toml` gives the words each game client shows for the keys the game writes
(states, governments, economies, security, penalty levels, combat ranks, conflict types): the French client's
read from the game's `*_Localised` journal fields, the English client's from the Spansh dump (a raw
journal value is a symbol, not the word shown: `Guardian` stays to be confirmed), each with its status (proven,
read on a game panel, or Emerit's own label still to be confirmed) and its date.

The combined-state bids in `game_rules.toml` use EDDN mineral prices and complete lists of active states
from public EDDN jumps, including previously downloaded EDDN archives. A fixed station's bid and its
owner's state reading must be within one hour of each other. Each system contributes its latest eligible
bid per mineral. The sample uses newly recorded market entries. Reconfirmations of an unchanged order
have no separate source in the database. The retrospective sample uses the recorded current owner and
excludes known subsequent handovers and conflicting states. Historical ownership can be incomplete.

To reproduce the measurements on a database containing the observations, run the following from the
repository root. Dates are UTC and the end date is exclusive.

```console
python -m tools.measure_combined_bids --db PATH --states Boom Expansion --commodities iridium lowtemperaturediamond monazite --start 2026-11-01 --end 2026-11-24
```

The median and 90th percentile use one bid per system. The figures cover 64 systems for iridium,
68 for low temperature diamonds and 63 for monazite. An independent check used later readings in
different systems, from 24 November to the morning of 27 November UTC. Each contributed its latest
eligible bid and had been excluded from training for that mineral. Of 34 systems for diamonds, 30 for
iridium and 27 for monazite, eleven previous positive bids had been confirmed more than 24 hours earlier
and exceeded the original upper price. Four comparisons concerned diamonds, four iridium and three monazite. The combined rule was within 5% of ten of those bids. Eight previous local
bids were within 5%. More recent local and sister-station evidence still enters the sale calculation.

## Trademarks

Elite Dangerous is a trademark of Frontier Developments plc. Emerit is not affiliated with Frontier Developments.
