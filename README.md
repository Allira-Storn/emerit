# Emerit

A local companion for **Elite Dangerous Powerplay 2.0** on Windows: it reads your game journals (never writing
them) and public galaxy data, and tells you where to earn merits, what to defend before the tick, where your
squadron's faction is threatened, and what you did for the squadron this cycle.

Emerit runs on your machine and keeps your journals and database local. It requests public galaxy data and
checks for application updates. You can preview and send reports to Discord, and enable automatic public
alerts or weekly reports in Settings. Automatic sharing starts switched off.

> [Download the latest stable release](https://github.com/Allira-Storn/emerit/releases/latest) for Windows 10 or 11.
> Emerit supports Elite Dangerous 4.x with game journals enabled (the default).

## What it does

| Screen | What it shows |
|--------|---------------|
| **Here** | The system you are in: mining verdict (SELL / SWITCH RING / KEEP MINING / AVOID), where to sell what is in your hold and for how many merits, what is verified by your journals (honk, Stronghold Carrier, RES drop, prospecting, sales), and your recap here over a chosen period (merits by kind, work for the followed faction, its influence). The system sheet has seven tabs: *What to do* (your activities by merits per hour, where to sell your hold, what to ignore, your landmarks), *Merits and mining* (where to mine and sell, the system's targets, the score and its factors, the rules retained here), *Powerplay and BGS* (where the system stands, the game's gauge, your power's target day by day, the 14-day charts, its factions and conflicts; computed when shown), *Rules here* (the rules and evidence behind this system’s estimates), *My measurements* (your sessions and sales here), *On the ground* (the planetary mining locations of its bodies: their numbers, ores, deposits and coordinates, your Rhino harvests placed by the game's `Status.json`, the distance and heading from you) and *Markets* (what sells and buys in the system at the best price and where, your hold marked, carriers apart; the best price elsewhere within 25, 50 or 100 ly, at the stations where your ship lands). Here always follows your position; a system opened from elsewhere opens in its own sheet, which stays on it when you jump. |
| **Destinations** | Where to go and earn merits around you, with one row per system and its highest estimated merits per hour. The Ship column shows which ship the estimate is based on. The system sheet compares your other eligible ships. Each row includes ring class and hotspots, RES, best buyer, price, demand, Powerplay penalties, verification letters. Filters and sorts run in the database. The 30 columns sit in five groups (Essentials, Powerplay, Mining, Sale, Checks) that "Columns ▾" shows or hides, with four presets; a new database starts on 12 columns, which fit at 1,536 px. A click on a row shows all of it under the table, every cell with what its tooltip says; *views* keep filters, a sort and columns under a name (five provided: Mining near me, Best multiplier, Fresh prices, To check near me, Bounty hunting, and yours). |
| **Strategy** | A Powerplay and BGS dashboard for your power and your squadron's faction, in six sub-tabs: *Now* (a status line, reduced tiles, an index, your targets, then systems to defend before the tick, to verify on site, to bring down this cycle, acquisitions in play, BGS emergencies), *Plan* (what to consolidate, the attacks to prepare, the faction's medium term), *Targets*, *At the tick*, *Power* and *Faction*, each page with its own sortable table; "See all" opens every card of a section as a table; every card opens the system's sheet on its *Powerplay and BGS* facet, with 14-day charts. Estimated BGS tick windows per system. |
| **Recap** | Three tabs. *Merits and factions*: what you did over a period (today, yesterday, last 24 hours, since the tick, previous cycle, 7 or 30 days), in three tiles (merits by kind with the control points they are worth and your shares, work for the followed faction, squadron targets) and a table by system, with both personal report parts beside it, each identified by destination and language; a click on the faction tile keeps the rows where you worked for it. Send one part after a preview, where you pick its period, data filter and displayed part. *Mining sessions*: your sessions, mineral sales and paired merits, checked against the measured merit law; your measured loops (limpets bought, synthesised and launched, reconnections, where the time went, the loop redone with a hold full of limpets); predictions versus reality: four sortable tables in your time, each header with its help, filtered by a period of their own (the whole history by default), a system and a commodity. *Factions (BGS)* shows recorded work for each faction over the selected Recap period and lets you filter the rows locally. |
| **Rules** | The catalogue of Powerplay activities with what they pay, where, and what Emerit measured from your journals. |
| **Collection** | The state of the collection (journals, Market.json, EDDN), the automatic tasks and their last run, the technical log. |
| **Settings** | Six sections: Game profile (language and game terms), Squadron (membership, faction and advantages), Discord (Powerplay, BGS and Recap channels, each with its own language; separate scopes for Powerplay and BGS), Data (journal and data folders), Application (updates, guidance window and About), and Advanced (editable startup preferences and a copy of the current session configuration). The last section opened is remembered; links from other screens open the relevant control directly. Strategy filters never change what is sent to Discord. |

In the Collection screen, **Copy for a bug report…** previews the received technical-log excerpt with the
selected filter, line counts and receipt date. Recognised absolute paths are masked in full, but other personal
information may remain: check the preview before copying. **Copy** puts exactly the preview text on the clipboard;
nothing is sent.

The Rules screen calculates its document locally when opened, keeping the previous compatible document and its
original UTC calculation date while recalculating. It also shows how long ago that calculation finished when
a compatible clock sample is available. After reopening the screen, the age stays hidden until the next normal
update. Age updates preserve the reading position and search. Neither the date nor the age indicates the
freshness or completeness of combat observations or measurements.

The document title and its three introductory facts also use the captured interface language. Your power
name is shown as received. The explanation distinguishes personal merits from system control points:
the conversion depends on the activity, target and bonuses, and some merit gains add no control points.
The two general references remain named without claiming to cover every measurement and rule in the document.

The system sheet and Here identify Powerplay counters as control points (CP; PC in French); personal-share text
continues to use its existing points wording.

The activity-yield comparison in the Rules screen uses the captured interface language for its entire
section, including numbers and plurals, while keeping your separate game-terms language. Its figures are
estimates from the latest Destinations table, excluding systems marked as excluded. The system count says
how many locations could be evaluated, not how many are worth visiting. Other Rules sections may still
contain French text.

The activity catalogue also uses the captured interface language throughout its six columns and notes.
It distinguishes estimates in the latest Destinations table from measurements or values in the rules file.
A missing reference means that no measurement is shown in that cell; other activity views may have more.
Highlighted rows are the activities currently included in the score, rather than recommendations.
Activity order, numeric precision and the separately selected game terms stay the same.

The hand-in comparison uses the captured interface language throughout its four columns and note.
For each type, it shows the overall measured credit value per merit and up to three measured systems,
from the lowest rate to the highest. A lower rate means less value handed in per merit in those
measurements. The table does not establish which power controls those systems now or guarantee the
merits from your next hand-in.

The thirteen rows of the modifiers table use the interface language selected when it opens. Game terms follow their
own language setting. The table identifies factors Emerit applies and documented effects it does not model
separately. A local measurement may already include several effects. Multiplying every row together can count the
same effect twice.

The restore/reactivate mission detail in the Rules screen uses the captured interface language
for its paragraph and complete table. Its title and game terms keep their separately selected
language. The rules-file paragraph retains “Soutien” as an explicitly French category label.
The final row says only that no numerical yield is shown here; it does not mean zero merits
or that no measurements exist elsewhere. Other activity details may still contain French text.

In the Rules screen, **Contents** lists the sections of the displayed document. Click a section or press Enter
to move to it locally, without loading data or recalculating. Section titles match the document, including any
titles still in French when the interface is English.

Use **Find in displayed text** (Ctrl+F in the Rules screen) to find passages regardless of case and accents.
Move between matches with **Previous match** and **Next match**, or use **Clear** to remove the search.
The search reads only the displayed text, including any retained previous document; it does not load data or
translate passages that remain in French. The contents list stays complete.

The Rules screen shows dated market observations alongside commercial sales and their recorded merits. It
distinguishes unknown gains from measured zero and labels incomplete sums as partial subtotals. A sale can appear
in several activity sections without being counted twice. An observation made after a sale does not establish
whether the commodity was rare when it was sold.

In Destinations, **SH Carrier** is the compact heading for Stronghold Carrier; its detail and help keep the full name.
Markets keeps applicable previous data after a failed local read or Elsewhere calculation and explains the local retry.

Around every screen, a **context bar** above the tabs keeps in sight the system you are in (its Powerplay state and
whose it is, ★ or ☆ when you target it, ⌖ when it is your power's Powerplay target today), the time to the Powerplay
tick and your merits this cycle — each opens its screen — and a search that finds any system Emerit knows, regardless
of case and accents, two systems of the same name told apart by their Powerplay state (Ctrl+K from anywhere; Ctrl+F
searches the Destinations table there and the displayed text in the Rules screen). A **banner** under it keeps
the warnings until they are solved: journal folder not found (with the button that opens its setting), another
Emerit already collecting, a lasting write or computation error, an available update. The right end of the status
bar shows the **health** of the collection, green, orange or red, and in its tooltip the counters and when each
source will be collected next: no button asks for fresh data, every task runs on its own schedule. A source you hold
back yourself (offline mode, a disabled task) reads "paused", not late.

Under it, a **navigation bar** in two groups: the game screens on the left (Here, Destinations, Strategy, Recap),
the tools on the right (Rules, Collection, Settings); Ctrl+1 to Ctrl+7 open them in that order, and
the Strategy button carries the number of systems to defend before the tick ("Strategy •3"). A system opens the same
way from every list: a click on a Strategy card or on a row of a Strategy page or of the Recap, a double-click or Enter
in Destinations. Its sheet's back button names where you came from ("← Recap", "← Strategy › Power", "← Strategy ›
Plan", "← Destinations") and returns to the row you left, found again by its system even when the list has reloaded since;
Alt+Left, Esc in a sheet and the mouse's back button do the same. A right click on a system gives the same menu in
every list: open its sheet, copy its name (Ctrl+C), target it ★ or ☆, share its Strategy cards. F5 rereads the screen
shown; it never reruns the Destinations ranking, which stays on "Recompute".

Between the two groups sit your **pinned sheets**: "Pin" in the header of any system sheet (Here included, which
keeps following your position) keeps that system in the bar, up to eight, in your order (drag a chip, or Move left /
Move right in its menu), and they come back at the next launch; a click opens its sheet in the facet you left it in,
and its back button returns to where you were. The last sheet you viewed keeps an italic chip with the system name
until the next one replaces it. The chip of the sheet shown is underlined like a screen button; ◉ in the accent
colour marks the system you are in, and ✕ on hover unpins. Enter opens the focused chip's sheet, Ctrl+C copies its full
system name, and Shift+F10 opens the common system menu. Del unpins a pinned chip. The menu keeps targeting
commands and offers previewed sharing when Strategy cards are already known. With eight sheets pinned, Pin is
disabled and explains how to free a space; Unpin stays available. When the window is narrow, the names shorten
and what does not fit goes into "+n ▾", whose menu keeps the full names.

In French the screens are Ici, Destinations, Stratégie, Bilan (its tabs Mérites et factions, Sessions de minage and Factions (BGS)), Règles, Collecte and Réglages;
hovering a navigation button says what its screen shows, and its shortcut. "Activity" only ever means a way of earning merits (mining, bounty
hunting, donations…).

The context bar, tracking counters and chart labels follow the interface language: thin spaces and decimal
commas in French, grouping commas and decimal points in English, with dates such as 8 Oct. Chart ticks keep
hour precision; their hover details show the actual minutes. Existing UTC and local-time choices are preserved.

The names the game shows in the tables, lists and sheets (Powerplay and BGS states, allegiances, governments,
economies, security, penalty levels, commodities, ring and body classes, reserves, RES levels, mining tools, effects,
activities, squadron advantages, combat ranks) are those of the French or of the English game client, as chosen in
Settings › Game profile › "Game terms" (by default the interface language's); the other client's word is in the tooltip, which also
says when a word is Emerit's own label still to be confirmed in game. Narrow columns keep Emerit's short forms
("LTD", "[Danger]"), the full name in the tooltip. The Destinations search finds a commodity, a hotspot, a ring or
landable body class by either client's name, and a ring or body by its name, accents folded, whatever the setting.
They come from one sourced and dated file, `src/emerit/data/game_terms.toml`. Newly calculated ranking explanations
follow the interface language and the selected game terms. Names, notes and custom rule text keep their original
wording. Local calculations record both language choices. If changing game terms makes the existing ranking
incompatible, Emerit requests a matching local calculation when that task is available. The previous ranking
stays readable until a matching result replaces it. Its status identifies requested or running calculations and
reports calculation failures and local read failures separately.
Discord messages and the
Strategy screen keep the French terms for now (the French client's words, Emerit's labels where they are not read
yet); the Recap's sentences on your shares and totals, which its messages share, keep Emerit's words in the
interface language.

Strategy digests, system cards, alerts and weekly reports can be posted to Discord webhooks. Shares always go
through a preview; alerts and reports are off by default and never carry your position, distances, merit rate or
personal targets. Settings distinguishes four destinations: **Powerplay bot** and **BGS bot** for public messages,
and **Powerplay recap** and **BGS recap** for your personal reports. These are Discord webhooks, not bot accounts
to invite. Personal reports carry your recorded Powerplay merits or BGS work with one shared commander signature.
Their preview shows the destination and lets you choose the period, data filter and displayed part; only that
part is sent or copied. Nothing personal is sent automatically.

In **Settings → Discord**, each bot has its own territory checkbox. New bots watch systems controlled by
the faction named on the BGS card, which defaults to your squadron's faction. The Powerplay bot also watches
★ squadron targets beyond its radius. Existing bots keep their previous coverage. Clear either checkbox to
restore the wider scope for that bot. These choices leave your personal Recap and the Strategy screen unchanged.

Link the two personal destinations separately. A previously saved Recap link and its language remain available
only to the explicit legacy API/CLI, including `emerit share activity`; neither new destination inherits or falls
back to them. The window shows a read-only notice when that old setting exists. It does not expose the address
or offer to reuse it. The Recap screen can still show both personal documents together, each with its own
destination and language; sending remains an explicit action after preview. After a link is saved successfully,
the address field is cleared; the connected status confirms that the saved link is available.

In the personal report preview, **Publish** creates today’s message. **Update** replaces it with the
entire preview, even if you changed the period, filter or language. Each commander has a separate daily
message for each recap destination, including its Discord thread. A new day starts at local midnight.
For a one-off message, tick **Create a separate message** and choose **Send separately**. This leaves
today’s report unchanged. Each new preview opens with the box unticked. If Emerit cannot identify your
commander, you can still copy the preview or send it separately.
See [Sharing on Discord](docs/strategy.md#sharing-on-discord) for confirmations and recovery.

## Install

The [Emerit project page](https://allira.space/emerit) links to the Windows installer and portable ZIP on [GitHub Releases](https://github.com/Allira-Storn/emerit/releases/latest).

- **`Emerit-X.Y.Z-setup.exe`** installs Emerit for your Windows account (no administrator rights), creates the Start
  menu shortcut and upgrades in place. The installer speaks English and French; its language becomes the
  application's default.
- **`Emerit-X.Y.Z-win64.zip`** is the portable folder: unzip anywhere and run `Emerit.exe`.
- The [source repository](https://github.com/Allira-Storn/emerit) contains the code for each release under its `vX.Y.Z` tag.

Windows SmartScreen shows "unknown publisher" because the executable is not code-signed. `SHA256SUMS`, published
with every release, lists a SHA-256 digest for each download. Run
`Get-FileHash -Algorithm SHA256 .\Emerit-X.Y.Z-setup.exe` in the download folder, using the actual filename.
Compare the digest with the line for that file in `SHA256SUMS`. For the portable version, check the ZIP before
extracting it. Some antivirus products flag PyInstaller executables. You can build the application from the
matching source tag with `build_exe.ps1`. Each new build receives its own identifier.

**Build identity.** Actions › About shows the release version and, for packaged builds, a UTC build time and unique
identifier embedded with the code. They distinguish separate builds of the same version and remain fixed for a running
process. Source runs and builds without a readable identity say so. Each build receives a new identifier, so rebuilt
packages are not byte-for-byte identical.

**Updates.** Emerit reads `latest.json` from its latest GitHub release once a day, starting at least five minutes after launch.
If a check fails, the next automatic check waits at least six hours. Restarting Emerit or running the ordinary
command-line check respects the same interval. The request carries Emerit's version in its User-Agent. A newer version shows up in
Settings › Application and in the notification area. **Install updates automatically** is on by default for
installed Windows copies. When automatic checks and background jobs are enabled, Emerit downloads the matching
GitHub installer in the background. Your session continues. On the next normal launch Emerit checks the file
again against the saved SHA-256, installs it once and restarts. A failed installation leaves the manual option
available. Clear the checkbox and save your changes to prevent installation even if the download is ready.
Portable copies only show a notice. Custom manifest addresses and launches with command-line options require
manual installation. Offline mode prevents automatic installation. **Check for updates** reads the manifest immediately,
even after a recent check or when automatic checks are disabled. If a check is already in progress, the button
shows its result. Settings records the last successful check and the last failed attempt across restarts.
`EMERIT_UPDATE_CHECK=false` disables automatic checks.

If an older Windows installation closes during an update and still shows the previous version when reopened,
close Emerit and run the installer from the [latest stable release](https://github.com/Allira-Storn/emerit/releases/latest)
in your existing installation folder.

**First launch.** Emerit reads the power you are pledged to from your journals and confirms it; you can type your
squadron's minor faction (the game does not write it). When the local database is empty, it offers to download a
starter database covering systems, stations, markets and rings around Sol. If you have received a starter package,
choose **Open a local file…** and select `seed.json` with its compressed archive in the same folder. This also works
offline. Each commodity at a fixed port keeps its latest
public quote. Powerplay, faction rosters and ring surveys keep their observation dates. A fresh installation can also
collect its own data from EDDN, Spansh and Ardent.

Choose **Explore where to earn merits** on the last setup screen. Destinations offers to open the first
scored system in the current view. With no pledged power it opens profile setup, and while the first
ranking is being prepared it links to the Collection screen.

The snapshot prepared on 28 November 2026 covers 131,930 systems within 800 ly of Sol. It contains 75,193 markets,
2,782,268 latest quotes, including 2,776,675 from EDDN, and 2,207 complete EDDN ring surveys. Public observations
supplement the 15 September Spansh map through 28 November for prices, Powerplay and rings, and through 27 November
for faction rosters. The package is 348 MB compressed and occupies 1.58 GB after decompression.
In **Settings → Advanced**, expand a section to change collection intervals, market coverage or history retention.
Save your changes and restart Emerit to apply them. Shortening retention removes older records during the next cleanup.

On the **Your game** step, check the journals folder and commander, then confirm your power. This example uses a fictional commander.

![First launch showing the journals folder, Commander Mira Vale and the selected power Aisling Duval](docs/images/first-launch-game-en.png)

[View the same step in French](docs/images/first-launch-game-fr.png).

Emerit keeps collecting while it is open, including when its window is minimised. Closing the main window or choosing
"Quit" stops the collection and closes the application.

## Privacy

- The journal folder is read-only; the data folder (`%LOCALAPPDATA%\Emerit`) refuses to live inside it.
- `LoadGame` is stripped of the commander name, ID and finances before storage. The personal report reads the name
  from the journals at send time and never stores it.
- EDDN is received, never sent. Outbound requests go over HTTPS to Ardent Insight, Spansh, EDGalaxyData (EDDN
  archives), GitHub (the EliteMining and EDPM community site lists, the daily update check and the release installer),
  and the project page (the seed database), carrying only public system and
  commodity names; every request is
  logged in the `source_requests` table. Personal reports are sent on your click after a preview.
  If enabled in Settings, automatic alerts and weekly reports use the public Discord destinations. Emerit uses
  POST to send a message and PATCH to update a weekly report or, on your click, today’s personal report.
  Local daily receipts contain no message text, commander name, webhook address or token.
- Community services are queried on a schedule only, never on demand: Ardent markets every 6 h (and when a game
  session starts), Spansh Powerplay states every 12 h and one hour after the Thursday tick, Spansh system dumps
  five per hour, community lists weekly, EDDN archives twice a day. The window and command line share a minimum
  interval for each collection. For markets, mining-site lists, Powerplay states, detailed Spansh records and EDDN archives, a profile can
  run one pass per collection at a time. If the process stops during a transfer, the first return starts the usual
  waiting period and preserves the last successful reading. Before requesting a Powerplay state, Emerit checks whether
  the system still needs an observation. A system updated during the wait leaves its place available to the next one.
  A command looking up named or ranked systems requests
  at most 20 system dumps per pass and reuses local dumps for 30 days. Faction history replays complete days already
  on disk while a missing day waits. Its next transfer resumes any partial file within your history window.
  [Community sources](DATA_SOURCES.md).
- Webhook addresses are encrypted for your Windows session (DPAPI) and never displayed again.
- No listening socket, no remote content, no analytics.

## How the numbers are made

- **Game rules** live in `src/emerit/data/game_rules.toml`, each with its source and date: control bands, merits per
  control point (4.6, measured), activity bonuses, penalties, squadron advantages, ethos, vulnerabilities.
- **Measured laws** come from journals: the mining merit law is linear in credits, merits are paid per whole tonne,
  minerals moved through a fleet carrier or refined while docked pay nothing, a system's rate is the targeted power's
  vulnerability times its penalties. Details in [docs/merit-rules.md](docs/merit-rules.md).
- **Measured tables** shipped with Emerit: state-dependent prices (`state_prices.toml`), hotspot ring classes
  (`hotspot_rings.toml`), price decay (`price_decay.toml`) and laser mineral occurrence (`measured_priors.toml`, the share of prospect readings reporting each mineral in
  a ring class). Your own eligible sessions provide measured extraction rates.
- **Data sources** and their conditions: [DATA_SOURCES.md](DATA_SOURCES.md).

More: [docs/strategy.md](docs/strategy.md) (the Strategy and Recap screens, Discord sharing, alerts, tick estimates),
[docs/activities.md](docs/activities.md) (the Powerplay activity catalogue and what was measured).

## Command line

The application is `Emerit.exe` (or `emerit ui` from a Python environment). Everything it does is also available
from the terminal (`emerit --help`): `collect`, `status`, `backfill --rescan`, `candidates`, `sheet SYSTEM`,
`trials`, `strategy` (`show SYSTEM`, `squad|perso|drop SYSTEM`, `target|untarget POWER`), `share powerplay|bgs|system|activity`
(`--dry-run`, confirmation before sending), `history`, `import-dump`, `seed build|fetch|install`, `update [--download]`, `prune --vacuum`, `config`. `seed install` takes a seed received
as a file (for example shared within a squadron before a public release).

## Configuration (optional)

The installed app and the CLI use startup preferences saved in the local database. Explicit launch options,
`EMERIT_*` environment variables and values in the optional `.env` file take precedence, in that order.
The window identifies settings controlled at launch. See `.env.example` for the template. Common variables include

| Variable | Role | Default |
|---|---|---|
| `EMERIT_JOURNAL_DIR` | game journal folder, never written; in the window, the folder chosen in Settings replaces it (`--journal-dir` wins over both) | `%USERPROFILE%\Saved Games\Frontier Developments\Elite Dangerous` |
| `EMERIT_DATA_DIR` | Emerit's database and logs | `%LOCALAPPDATA%\Emerit` |
| `EMERIT_POWER` | your power, unless one is chosen in the window (the window's choice wins, in the window as on the command line), otherwise read from your journals | detected |
| `EMERIT_REFERENCE_SYSTEM` | starting point of distances (otherwise your position, otherwise the power's headquarters) | detected |
| `EMERIT_EDDN_ENABLED` | listen to the EDDN relay | `true` |
| `EMERIT_ARCHIVE_DAYS` | days of EDDN archives replayed for faction history | `30` |
| `EMERIT_MINING_METHODS` | mining methods evaluated: `laser`, `abrasion`, `subsurface`, `core`, `planetary` | `laser` |
| `EMERIT_SEED_URL` | manifest of the seed database offered on an empty database; `none` disables the offer | published seed |
| `EMERIT_UPDATE_CHECK` | read the latest GitHub release manifest once a day to check for updates | `true` |
| `EMERIT_UPDATE_INSTALL` | prepare an official update and install it at the next normal Windows launch | `true` |
| `EMERIT_UPDATE_URL` | address of that manifest | [GitHub release manifest](https://github.com/Allira-Storn/emerit/releases/latest/download/latest.json) |

`emerit config` prints the effective configuration.

## Development

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e .[dev,ui]
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ruff check src tests tools
.venv\Scripts\emerit --no-env-file --data-dir D:\emerit-dev ui
```

`.\build_exe.ps1` builds `dist\Emerit\Emerit.exe` (PyInstaller, one folder); `iscc installer\emerit.iss` builds the
installer. Releases are cut with `tools/release.py` and built on standard GitHub-hosted Windows runners from the matching public tag with `tools/package_windows.py`. Interface strings
are French in the code and translated through `src/emerit/locale` (`tools/messages.py`: `extract`, `compile`, `check`,
and `lint`, which lists the French literals left outside the markers in the layers that compose messages); a message
composed for someone else takes its language explicitly (`i18n.Lang`). See
[CONTRIBUTING.md](CONTRIBUTING.md) for build and test instructions.

Tests use synthetic journals and temporary folders only. The core (journals, EDDN, sources, rules, scoring,
strategy) has no Qt dependency and is tested without a window.

## Known limits

- Windows only (DPAPI for webhook secrets, the game's journal folder).
- The "verified" status attests verifications, not yield: yield only exists after your own sessions.
- The merit law varies between systems beyond what the displayed penalties explain (about a third); rankings are
  more robust than absolute scores.
- Undermining penalties (SSP, BFP) are not in the journals: unrecorded, they are estimated from your other readings,
  in undermining only (they weigh nowhere else).
- Planetary (Rhino) mining is measured from your sorties only; the journal does not write the rigs, read from the
  pace of the collections, and the rate for more rigs is extrapolated from yours. A Rhino loop is counted at the size
  of your mining hold (installation, work, return aboard and trip), which you may have to set by hand when you change
  ship.
- Core mining is measured only by your sessions that crack a core: until then a core target has no throughput and no
  score, and passes after the targets that can be scored.
- EDDN has no history: collection starts when Emerit runs; the EDDN archives fill the gaps for faction history only.

## Licence and credits

Emerit is free software under the GNU General Public License v3 or later ([LICENSE](LICENSE)). Bundled components
and their licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (Qt via PySide6 under the LGPL v3, dynamically
linked; licence texts in `licenses/`). Data sources and credits: [DATA_SOURCES.md](DATA_SOURCES.md) — EDDN and the
players who feed it, Spansh, Ardent Insight, EDGalaxyData and the contributors to the Elite Dangerous Wiki. The adapted mining availability table is distributed under CC BY-SA 3.0.

The [GitHub repository](https://github.com/Allira-Storn/emerit) provides the complete source of each published build.
Select the tag matching the version in About. Additional terms under GPL-3 section 7, stated at the end
of [LICENSE](LICENSE): the names Emerit and Allira are not licensed, and a modified version must be distributed under
another name.

Elite Dangerous is a trademark of Frontier Developments plc. Emerit is an independent tool, not affiliated with or
endorsed by Frontier Developments.
