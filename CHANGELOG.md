# Changelog

All notable changes to Emerit are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [semantic versioning](https://semver.org/).

## [Unreleased]

## [1.7.1] - 2026-12-30

- **Before updating**, close other copies of Emerit and stop any data collection
  still running. Emerit 1.7.1 opens version 82 databases and upgrades older
  profiles on first launch. If another copy is using an older profile, close it
  and try again. Emerit 1.7.0 cannot reopen an upgraded profile.
- If startup is interrupted, Emerit stops unfinished background tasks and
  releases their database connections so you can try again.
- Surface harvests now count each mineral separately, including when several tonnes
  arrive in the same second. Switching commanders keeps new harvests separate.
  Earlier records keep their original totals.
- The Rules screen shows the initial three-day cooldown for changing powers
  and the seven-day cooldown for subsequent changes.
- On the Strategy screen, missing Powerplay counters no longer look like
  measured zeroes or create false attack alerts. If the weekly tick's
  erosion cannot be estimated, the system sheet shows the raw counter
  and marks actual undermining as unknown. Systems below their floor
  still take priority.
- Faction cards now show the influence gap even when the controlling faction
  has less influence than its rival. A positive gap in the Strategy table and
  weekly report means the faction you follow is ahead.
- Strategy cards and BGS alerts now use government groups to estimate
  the likely type of conflict for each rival. Reported conflicts take
  precedence. Conflicting observations prompt a check in game.
- Faction advice checks the phase and both sides before recommending
  combat or election activities. It distinguishes retreat warnings
  from reported retreats and identifies possible expansion sources.
  Missing influence readings no longer increase the retreat risk count.
- The Rules screen now lists surface deposits alongside rings for mining.
  For acquisition, it distinguishes the mining site in a support system
  from the market in the target system.

## [1.7.0] - 2026-12-20

- In the personal Recap preview, **Publish** starts today’s Discord report. Until local midnight,
  **Update** replaces that message with the preview, even after restarting Emerit or changing the
  period. Powerplay and BGS have separate reports for each commander and destination. For a one-off
  post, tick **Create a separate message** and choose **Send separately**. This leaves the daily
  report intact.

## [1.6.0] - 2026-12-18

- Recap now traces Powerplay data and goods back to the system where you collected them,
  even across sessions. It also checks the origin of salvage, settlement reactivations and delayed
  payments. Uncertain awards count once in your total and show possible systems. You can enable
  manual confirmation from the Recap help menu. On the first launch after this update, Emerit
  rereads available journals to apply these corrections.
- Turning in settlement resources no longer changes the suggested transport ship, cargo tracking
  or rare commodity routes. The Powerplay summary now reflects promotions during play.
- Starting a new commander session invalidates open personal reports. Reopen the preview before sending.

## [1.5.0] - 2026-12-13

- The “On the ground” tab now shows a monazite prospecting hint for landable rocky bodies
  with metallic magma and mining signals. The hint does not count as a discovery or change the estimated yield.
  Emerit also reads EDDN body signals and keeps separate dates for site counts and volcanism.
- Installed Windows copies now download official updates in the background and install them at the next
  normal launch. You can turn this off under Settings → Application. Portable copies still show a notice.
  If you use 1.4.1 or earlier, install this update manually once to enable automatic installation for future releases.

## [1.4.1] - 2026-12-13

- When new journal entries arrive just as a destination ranking starts, Emerit keeps the previous results
  and schedules a retry in 30 seconds. Collection no longer counts this as a failed calculation.

## [1.4.0] - 2026-12-12

- You can now limit each Discord bot to systems controlled by your faction. The Powerplay bot also monitors
  squadron targets even outside the selected radius. New bots start with these limits. Existing bots keep
  their previous coverage until you change it in Settings → Discord.

## [1.3.0] - 2026-12-12

- Destinations now finds Powerplay targets even in systems with no known mining sites. When mining and cargo runs are off, ship updates no longer interrupt the ranking. Emerit can keep collecting new journal entries while it reads previous sessions.
- The My measurements tab shows time on site and rewards for your latest visit to each type of local Conflict Zone and your latest visit to a Compromised Nav Beacon. It flags merit gains likely linked to a crime. The BGS recap and its personal report list combat bonds earned separately from bonds redeemed.
- When you change activities in Destinations, the previous ranking immediately narrows to systems where a selected activity ranked first. The dated preview shows distances from the new origin when its coordinates are known. Emerit stops an obsolete calculation and checks every system again, including those where a different activity may now rank first.

## [1.2.0] - 2026-12-11

- Destinations keeps valid scores between global calculations, including after restarting Emerit on Windows. A changed buyer, mining site or route updates the destinations that depend on it. The ranking still checks for newly eligible systems and for estimates that have expired.
- While the first global ranking runs, Destinations shows an automatic preview within 25 ly of a known departure. The global ranking replaces it when ready. A manually selected local ranking stays open.
- Destinations stops searching for additional buyers for laser-mined commodities once a system qualifies. The ranking still compares all eligible sales and ships. Upgrades that need to replay journals now decode each complete line once, including when a file was only partly imported.

- Destinations shows when the global ranking will update automatically and hides the recalculation button while the job is queued or running. After upgrading, the previous ranking remains readable with its date. The profile controls stay in place as the fleet loads.

- The personal BGS recap now reports station purchases by faction and construction deliveries by depot and commodity. Ship cargo reflects partial deliveries after a restart.
- System sheets identify criminal security levels and reported Record Cleaner services. The private recap shows recorded sanctions, payments and smuggling statistics. Enemy Power agent forecasts distinguish rewards measured before and after Law & Disorder.
- Fleet estimates recognise the Copperhead’s medium pad and distinguish its combat equipment from propulsion.

## [1.1.0] - 2026-12-06

### Added

- Follow a destination from its ranking row. Destinations and Here show the saved estimate before departure and let you stop tracking. Selecting another destination offers to replace the tracked trip. Mining sessions can compare the estimate with a later sale when the journals identify the trip, ship, site, method and buyer.
- Drag a screen or system tab to either side of the main window to read two full pages together. The **Side by side** menu also works with the keyboard. Each system sheet keeps its own facet.
- Searching for an absent system in Destinations can show active filters, documented pads and what is known about platinum hotspots and buyers.
- Follow a Strategy instruction until the Powerplay or BGS tick. The private follow-up shows personal work and the observed change in the system separately.
- First launch now offers a direct route to a ranked destination, profile setup or collection status. Settings shows the dates of the last successful and failed update checks.

### Changed

- Opening a system's mining advice now looks up historical prices by market and commodity, speeding up the first actionable recommendation.
- The Windows release workflow checks an in-place upgrade from the previous stable installer, including relaunch and preference retention, before publishing.

## [1.0.5] - 2026-12-05

### Fixed

- **Check for updates** in Settings now checks immediately, even when an automatic check ran just before a release.

## [1.0.4] - 2026-12-05

### Changed

- Edit startup preferences directly in Settings, including collection intervals, market coverage, history retention
  and automatic update checks. Save changes together and restart when ready.
- Settings shows when the launch command fixes the journals folder or the game supplies the squadron name.
  Players can record or withdraw a no-squadron declaration directly in the Squadron section.
  Discord message language becomes available when its channel is linked.

## [1.0.3] - 2026-12-05

### Added

- Check for updates from Settings › Application, including when automatic checks are disabled.

### Fixed

- Windows can now start the verified installer after Emerit exits during an in-app update.

## [1.0.2] - 2026-12-02

### Changed

- Emerit checks the latest GitHub release directly for updates. Installed copies still verify the installer
  before upgrading when the player clicks Install.

## [1.0.1] - 2026-12-02

### Changed

- The first launch imports each journal once and resumes an interrupted import from its saved position.
  The reader handles complete lines larger than 32 MiB and waits for an unfinished line to be completed.

## [1.0.0] - 2026-11-29

### Added

- First launch can install a local starter catalogue from its manifest, including offline. A cancelled file picker keeps the current setup choices.

- The Windows companion reads Elite Dangerous journals and receives public galaxy observations. A local SQLite database
  keeps the player's visits, fleet, mining sessions, sales and merits. The app can also start offline.
- The Here screen follows the current system. Pinned system sheets show available activities, mining estimates,
  Powerplay and BGS conditions, session measurements, ground sites and markets.
- Destinations compares ways to earn merits. Each system has one row showing the best eligible ship. The sheet gives
  the figures for the other eligible ships, including hold size, landing-pad requirements and extraction methods.
- Mining estimates account for extraction, travel, sales, cargo composition and measured returns. For a ground deposit
  with an unknown placement limit, the sheet displays a range. A saved placement measurement supersedes the estimate.
- Strategy tracks systems, factions, conflicts and squadron targets. Recap reports the player's Powerplay and faction
  work over the selected period. Mining sessions relate extraction and eligible cargo to recorded sales.
- The Rules screen documents payment laws, measured yields, their sources and their limits. Collection shows which
  public data and local observations contributed to the advice.
- Interface language and game terms can be selected separately. The Windows installer, portable build and command-line
  tools are supported by the same data model. [Installation and usage](README.md).
- Discord previews let the player send a public report or one part of their signed personal recap to the selected
  destination. Automatic public alerts and weekly reports can be enabled separately in Settings.

### Changed

- Emerit checks the project website for its latest version and downloads the verified installer from the matching GitHub release. Portable users get the release page. About links to the source repository.

- Destinations compares mining buyers without formatting the discarded equipment and Rhino cycle descriptions. The selected sale keeps its complete evidence and the same merit estimate.

- A destination ranking reuses identical penalty calculations within that run. A new ranking or a different calibration computes its own factors.


- The companion follows the system text size in open system sheets, Strategy cards, charts and the search bar.
  Chart labels and controls reserve space for the larger text when the window is used on half a screen.
- Destinations reuses matching mining and travel estimates while comparing the ships and sites for one system.
  Local mining measurements still contribute separately for each site and loadout.

- The Rules screen explains which journal observations support the specialist activity rules. The source notes give
  sample sizes and comparison conditions in the interface language. Measured rows use the current profile’s own
  systems and rewards.

- The Rules screen shows each activity’s description, location requirements and payment conditions in the selected
  interface language. The exobiology entry explains how the Vista Genomics First Logged bonus contributes to merits.
- Opening another system sheet reuses completed combat history when the same journal events still fall within
  the period. Each sheet shows its own encounters, rewards and coverage as of the time it was opened.
- The bundled rules describe the samples behind merit rates, market sales and mining estimates. They distinguish
  journal measurements from community reports and show which conditions still need verification.
- The starter database can combine the public galaxy catalogue with recent publicly corroborated observations of
  markets, powers, factions and rings. It keeps one current quote per port and commodity. First launch shows progress
  and explains how to continue if the download fails.
  A complete public faction list keeps its date, controller and economy after installation. Older reports cannot
  assign control to a faction excluded by that list or replace its recorded economy.
- The asteroid mining table credits its redistributable sources. Prospect counts and observations by tool help distinguish
  deposits that a loadout can work. [Data sources and licences](DATA_SOURCES.md).
- Laser mining uses output from confirmed laser equipment. Sales of identifiable laser cargo can inform the cargo
  mix. Timing a laser loop requires a mining interval attributable to the laser. [Mining evidence](docs/merit-rules.md).
- The Markets tab starts with the last direct bid. A later observed faction-state change, or a comparable fresher
  market in the same system, can support a conditional estimate. The tab shows the buyer, measured bid, expected bid
  and observation dates. Sell here opens in descending order.
- Surface laser mining requires a compatible ring. An incomplete hotspot survey leaves a check in the sheet.
  A complete survey ruling out the relevant hotspot removes that option from the mining choices.
- System sheets reuse previously loaded advice when the player returns. The background ranking gives an open sheet
  time to complete and keeps the last admitted Destinations table available during a recalculation.

### Fixed

- Discord settings keep the time and outcome of the last manual share to each connected channel during the session, including sends whose preview was closed. A queued share stops if the player profile changes before dispatch.

- Returning to My measurements can reuse the dated combat summary when the passage history alone exceeds the sheet cache capacity. The full combat report remains available in Rules.

- Empty departure, power and ship selectors use a clearer hint in both Windows themes.

- Settings sends a channel test only to the link and language shown when you clicked. Two channels can be tested independently, and a second click on a pending test cannot send it again.

- The acquisition formula date, ring-switch threshold and Powerplay percentages follow the interface language in system sheets and Rules.

- Collection results show market orders, journal events and systems in the interface language, including grouped counts.

- Ring and hotspot choices for RES notes distinguish surveyed, unexamined and partially surveyed rings in the interface language. A sheet error shows its translated reason in both the banner and the detail. Settings identify built-in rules in the interface language. Unknown-system and update errors keep their specific reasons in both languages.

- The Rules screen shows credit donations and cartography in the interface language, with the measured donation per million credits, the per-system rounding rule and the sources of the reference observations.
- The Rules screen uses the configured collection window for Powerplay hauling and shows the hourly quota limit. Observed hand-ins, access restrictions and their sources follow the selected interface language.

- The Rules screen recognizes the same rare commodity across ports and includes its sales at any markup. Each sale retains its own price, merits and dated market evidence.
- The Rules screen explains high-profit sales using the markup on the average purchase price and shows how cargo, stock, sale price and travel time determine the best market-flooding route in both interface languages.

- The mining activity details show the extraction and cargo rules loaded for each origin. Formulas, support ranges, limpet requirements and matched sales follow the interface language.
- The Rules screen now explains bounty payouts, Power ship kills, crimes and holoscreens in the selected interface language. Site and activity names retain the selected game terminology. The overview and detail retain fractional credits per merit.

- The local diagnostic timeline records when a waiting collector requested and acquired its database write lock.

- Mining sheets distinguish the observed sale from a support system from the estimated range and the unverified payout for locally mined ore. The carrier sale advice follows the loaded rules.

- Destinations keeps its published ranking when Spansh returns no data. A background lookup that finds no system dump moves on to the next ranked system. An opened sheet keeps its priority.
- Closing a Recap window cancels the pending resize of its personal report, including when the report has just arrived.

- Rare-goods history keeps a purchase linked to its sale when the same ship collects or delivers other, identified
  Powerplay cargo and the recorded hold totals agree. A nearby Powerplay delivery remains a separate possible
  source of merits. The measured hourly rate uses cycles with an attributable payment.

- A system sheet selects one complete faction roster when sources disagree at the same time. Partial observations
  can still confirm individual factions, and conflicting faction states remain available to the market estimate.

- Updated BGS instructions reach the What to do tab when returning to a pinned system. The local navigation log records
  the start of each visit, the first data shown and the completion of each requested view.
- The personal recap in a system sheet rolls over at local midnight and the weekly Powerplay tick. A gain recorded
  before the first known location has a translated location label in the recap and its personal-report preview.
- Powerplay evidence on the Here and Recap screens uses the selected language for counters, rates and dates, including
  intervals that cross midnight. Recording a resource extraction site confirms a hotspot overlap when one was entered.
