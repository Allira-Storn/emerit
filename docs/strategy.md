# The Strategy and Recap screens

## Rankings after interface changes

When the engine is not stopping, automatic jobs are enabled and a changed
interface preference is saved, Emerit attempts to request a local destination
ranking recalculation. Pending requests retain the earliest due time; further
requests do not postpone it, and a
continuing stream of changes can still result in more than one calculation.
Reopening the selected Strategy tab does not save the same selection again.
Until a new ranking is admitted, ranking-dependent advice can be unavailable;
independently received BGS information remains available. When automatic jobs
are disabled, this write does not request a recovery. If only the candidate job
is disabled, its request remains pending without running. Other database changes
are not assumed harmless and can still invalidate an automatic ranking.
This is a local calculation and does not request community data.

## How Powerplay readings are refreshed

When you open Powerplay and BGS, the local counters and charts can appear while Emerit prepares
the system guide. Both reads use the fleet and market choices for that visit. Personal guidance and
targeting controls become available when their context has been checked. Returning to the system
can display its previous charts immediately while newer readings are checked.

While a system sheet is visible, Emerit checks its locally stored Powerplay readings at 60-second intervals.
Press F5 to reread the local data. These local checks do not request community data, and work already in progress
can delay the result. The previous detail and its charts remain visible during a new calculation.

With automatic collection enabled and the app online, Emerit can check Spansh for your current system during a
recent game session and the system sheet you are viewing: at most two different systems. These checks share the
existing limit of at least 30 minutes between Powerplay collection attempts, including failed attempts.
Recent local readings can make a request unnecessary. General Powerplay collection keeps its configured interval,
every 12 hours by default, and its existing weekly tick schedule. Active checks do not expand each half-hour pass
to the general collection's 100-system limit.

Each reading keeps the observation time supplied by its source. A recent download can contain an older reading,
so the displayed points may differ from the game's current panel. The hourly history sample does not delay updates
to the latest locally stored counters.

Emerit reads the Powerplay observations from a day's archive files in game-time order for each system.
The history keeps changes of controlling power, power list, state and cycle within the usual sampling interval.
Reading the same files again preserves those samples. A later complete faction roster determines which factions
appear on the system sheet. The upgrade preserves all fields of older archived presences when a later dated
roster establishes that the faction has left. Ambiguous dates or sources keep their existing entries.

When complete lists disagree at the same observation time, the sheet uses one observed list. The player's journal
takes priority, followed by live EDDN, its archive and the Spansh catalogue. An incomplete list can confirm an
individual faction's presence. A later complete list can establish its departure. Emerit keeps conflicting state
readings when it evaluates a station's price.

The application and command line share `job:powerplay:finished_at` for the collection floor. General passes have
separate attempt, status and successful-pass markers: `job:powerplay:general_finished_at`,
`job:powerplay:general_status` and `job:powerplay:general_ok_at`. This preserves the general deadline while active
checks run more frequently; a failed general pass retries behind the same floor.

## Archive coverage after a tracked area changes

When a system enters a tracked area, Emerit records which earlier archive days it still needs to check for that
power. The history job on the Collection screen and `emerit history catch-up` resume the same work. Both use the
configured archive period, up to the last 14 complete UTC days for local checks. A day already collected for that
power is checked from the files on disk. If another tracked power needs an ordinary download for that day, its
files also become available to the local check.

The Collection screen reports the local files checked and how many days still need checking. When Emerit reads a
recent archive it indexes the system addresses found in the complete file. A change of area can then skip
decompression if the compressed file still matches its recorded digest and the index rules out every requested
system. Missing, unusable or oversized indexes fall back to reading the file. Available files can
already supply observations when a sibling file is missing or unreadable. When the other files arrive, Emerit
reads them together and orders the Powerplay readings by game time. An hourly sample from an earlier partial reading keeps
its original timestamp. Closing Emerit leaves unfinished checks available at the next scheduled pass. Turning off
tracking for a power ends its pending checks and retains its recorded history.

Earlier versions recorded completed days without the systems covered at the time. On upgrade, Emerit checks
retained local files for the currently tracked areas. Coverage before the local retention window cannot be
reconstructed from those receipts.

## Two clocks

- **The Powerplay tick**: Thursday 07:00 UTC. Control counters (reinforcement, undermining, acquisition) are settled
  then; a system whose undermining exceeds its reinforcement by more than its margin drops a state. The margin is
  progress × band: 350 000 points for Exploited, 650 000 for Fortified, 1 000 000 for Stronghold.
- **The BGS tick**: once a day per system, at an hour that drifts. Emerit estimates each system's tick window from the
  successive EDDN readings of its factions over thirty days (`[strategy.bgs] tick_history_days`): the change intervals
  are swept for the hour most of them agree on; the window is shown as "between A and B", in game UTC in tables and
  in each reader's time zone in Discord messages. Precision plateaus around ±30 minutes; traffic is the limit.

## Weekly erosion is not undermining

At the tick the game writes the weekly erosion (the "decay" of the 3.4 notes) into each system's undermining counter,
in one block: (post-tick progress, capped at 1, minus 25 %) × rate × band, with a rate of 1/12 for Exploited, 41/240
for Fortified and 5/24 for Stronghold, and nothing below 25 % of the band. The progress the game shows is already net
of it, and the counter does not move from it during the week. Emerit measured these rates on 27 September 2026 over
cycles 2958 to 2960 (first EDDN reading of every system, all powers); they live in `[powerplay.control]
tick_erosion` of the rules file with their source. The 3.4 notes call the decay "non-linear" without a formula, so
the rates stay a measurement.

Synthetic example. A Stronghold starting at 49% of its band incurs (0.49 − 0.25) × 5/24 × 1,000,000 = 50,000 erosion
points. If the counter stays there, real undermining is zero.

Emerit therefore reads the post-tick progress from a complete reading of the cycle (progress + (undermining −
reinforcement) ÷ band), removes the erosion from the counter of every reading, and computes the window, the pace,
the projection and the previous cycles on **real undermining** only. The erosion is shown apart ("tick erosion") and
is never called undermining nor an attack. Erosion stays constant throughout the cycle. Emerit estimates it
from the latest complete pair with readable progress (read, decoded or recomputed, see below). Treating
erosion as undermining across 54 system-cycles in cycles 2957–2959 added 56,966
points. Erosion is capped at the observed undermining total.

The window ends at the system's **last reading**, not at the present: the 6, 24 or 72 hours before that reading,
from the tick at most. Undermining, reinforcement and pace therefore only change with a new reading; only the time
remaining before the margin runs out and the age of the observation advance with the clock. In a 29 September 2026
check, the rates in all 1,669 systems stayed stable two, four and eight hours later without a new reading. The
previous calculation changed 132–173 rates. A window reaching back to the tick uses the
cycle's average and says so ("au rythme du cycle"). A reading older than `stale_hours` (24 h) no longer measures
recent undermining: its window says so ("jusqu'au relevé d'il y a 2 j"), and the power tile counts fresh readings
only ("aucun relevé de moins de 24 h").

When reinforcement is missing, a complete pair with readable progress from the same cycle can still
establish erosion. Without one, the sheet shows the dated raw undermining counter separately. A positive
raw value cannot establish how much came from other players. The net value stays unknown in totals,
charts, past cycles and personal comparisons. A measured zero still gives zero real undermining.

A defence window uses only observations that report both counters together. A measured zero counts.
If either counter is missing at the start of the window, Emerit uses the surrounding complete pairs
within that cycle under the usual interpolation rule. For example, two readings at 100,000 undermining
points with a missing counter between them give zero recent undermining. The estimate marker applies
if either counter required interpolation.

If the latest reading lacks either counter, the Strategy screen marks it as incomplete. The sheet still
shows the known position and each measured counter at its own time. The gauge omits the breakdown
when the cycle start cannot be reconstructed. There is no measured window,
pace or projection for that reading. A position already below the floor remains critical. A complete
reading too close to the tick has a separate explanation. Personal comparisons use the last measurement
of their own counter. A past cycle ending with an incomplete pair is left out of the deficit calculation.
At exactly 0% an opposing system is still on its floor. With no measured pace the card shows the net
point still needed to cross it.

The counter at the start of a window (6, 24 or 72 h) or of a Recap period is the last reading before it when that
reading is less than `sample_gap_minutes` older (60, `[powerplay.control]`: the history keeps one sample an hour)
or nothing moved until the next one;
otherwise it is interpolated between the two readings around it, and the window is marked estimated ("*", "(début
estimé)"). An older reading alone can include activity before the window began.

## Progress below the floor

When a system falls under its floor, the game sometimes writes its progress "wrapped": the negative number of points
as an unsigned 32-bit integer divided by a divisor of its state, so the value starts again from the top — about
12 271 for an Exploited system, 6 607 for Fortified and 4 294 for Stronghold. Validation used 838 793 readings from
EDDN, archives, Spansh and journals. Subtracting 2³² ÷ divisor from the written value matched progress reconstructed
from the nearest readable observation and the change in the reinforcement and undermining counters. Across 912
decoded observations, the median absolute difference was 0.0003 band and the maximum 0.0012, consistent with 32-bit
float precision. Signed median differences in points were −6 for Exploited, +7 for Fortified and −20 for Stronghold.
The divisors in `[powerplay.control] wrap_divisors` are 349 999, 650 000 and 1 000 000 respectively. The older
rounded offsets introduced biases of +61 and +276 points and put 22 below-floor Exploited readings above their
floor.

Every progress Emerit reads goes through one function, `ControlRules.progress_status` (`decode_progress` gives only
the value): up to `outlier_progress` (1 000 bands) a value is read as written — heavily reinforced systems reach 3 to
15 bands; beyond, it is decoded when the result falls within `wrapped_bounds` (−1.01 to 0.001: a wrapped value is
negative by construction, and a decoded value is kept strictly under 0), otherwise it stays **unreadable**: ignored,
and counted. All 965 readings above 1 000 bands in the validation set decoded within those bounds.

Below its floor the game never writes lower than a bound, `lowest_written`: −25 % of the band of the state below
(−16.25 % of its band for a Stronghold, −13.46 % for a Fortified), a whole band for an Exploited system. It bounds the
reported value. Actual progress can continue below it as the reinforcement and undermining counters change. A
reading within `clamp_tolerance` of this bound
is **clamped**: `ControlRules.settle`, which reads the readings of a cycle together, recomputes it from the counters,
from the nearest readable reading of the same cycle and state (the last before, else the first after), as
**recomputed**. Without a suitable reading, the value is an upper bound, labelled “au plus”. Validation yielded 27
recomputed readings and 11 upper bounds in three other systems. The dashboard, charts, previous cycles and personal
share use the same interpretation. Gauges continue below the bound. Saturation of the recorded value can also occur
far above the floor.

What it changes in the Strategy screen: a system under its floor is judged on its readings instead of being dropped as
a blind spot. One of your power goes to "To defend before the tick", critical, "below its floor", with the Emergency
Defence reinforcement and the Discord alert; one of a targeted power goes to "To bring down this cycle" ("already
below its floor"); the "At the tick" page lists it ("descend en Exploité", "redevient inoccupé"), your power's page
gives it a row instead of a blind spot; the tick erosion, the window, the pace and the projection read its judged
progress, and the power-wide totals (below the floor, real undermining, erosion) count it. The power summary carries
how many of your systems were judged on a decoded or recomputed reading (`decoded`) and how many remain unreadable
(`unreadable`, still counted in the blind spots); the sheet says it too ("Décodage", over the 14 days it shows).
Since cycle 2940, 31 system-cycles spent 1,093 hours with a wrapped latest reading. Ten crossed the tick below their
floor.

## Settings of the screen

The bar has three groups. **The scope** chip shows the followed faction and rival selection, then opens their panel.
The faction defaults to your squadron's. Emerit matches it regardless of punctuation and shows its exact name. The
panel includes the followed rivals (the attack
lists stick to them; none ticked: all) and "Also track the history of their area" for a rival newly followed; nothing
applies before "Apply", Esc or a click beside the panel forgets, and the panel reads the dashboard again each time it
opens. **What you look at**: the radius around the starting point and "Pace measured over" (6, 24 or 72 h, the window
of recent undermining and reinforcement). **The actions**: how old the dashboard is ("computed 3 min ago"), "Refresh"
(F5), "+ Target…", "Share ▾" and "?" (the screen's help and the legend of the signs). The system targets are
**squadron targets** (★), Powerplay objectives shared in Discord messages, and **personal targets** (☆), never shared.
Targets are always shown, refreshed first from Spansh and tracked by the faction history wherever they are. "+
Target…" opens a dialog completed like the search, with the squadron kind ticked when a squadron is known (its name
read in the journals or typed in Settings), and the personal kind otherwise. Enter accepts the selected kind.
If your squadron is unknown and you accept the personal default, the confirmation explains where to set your squadron.
Choosing ☆ explicitly or declaring that you have no squadron gives a simple confirmation. Existing ★ targets remain
available in the target menus. These filters only govern the screen: Discord alerts and
reports have their own scope (see "The scope of what is sent").

## Sections

Mining plans derived from your local Destinations ranking remain visible on Strategy cards. They are personal
actions and never appear in shared cards, alerts or reports, including when you have not excluded any markets.
Public actions retain their own order and scope.

The screen has six sub-tabs, remembered from one launch to the next (the opening screen "Stratégie › Maintenant"
picks *Now*): **Now** (what is pressing before the tick), **Plan** (what is being prepared), **Targets n**
(your targets), **At the tick n** (what would change on Thursday at the current pace; its count once its page has
been computed this cycle), **Power** and **Faction**. Each page in a table has its own table, the same for every page: its sort, the widths you set by hand, its columns, its filter, its scroll and the chosen row
survive a recomputation, whose rows replace the old ones in place; its subtitle is a legend line under the sub-tabs,
cut with "…" and whole in its tooltip, followed by "Filter" and "Columns ▾". Every header has its help, in the
window's language and game terms. A column entirely empty ("-", "?" or nothing in every row) hides by itself — a column still
being computed ("…") keeps its place;
"Columns ▾" — or a right click on a header — shows it again or hides any other, the system's excepted, and the page
keeps your choice (the meta `ui:table_columns:{kind}`, only where it differs from what the column would do by itself;
"Default columns" forgets it). "Filter" keeps the rows whose system name contains what you type, ignoring accents and
case ("3 of 25" beside it; Enter or the down arrow chooses the first row kept, Escape clears it). Enter opens the
chosen row's sheet, Ctrl+C copies its name, a click on a header sorts it (a number before a "-", both ways). When
everything fits, the spare width goes first to the columns cut with "…", up to their whole text, in proportion to
what they lack, then to the last text column; a column of numbers keeps the width of its content; at 944 px
the table scrolls. The Faction table labels the influence gap in `inf. pts` (`pt infl.` in French); its saved column
choice keeps the same internal key as earlier versions.

- **Now** opens on a status line: the cycle, its tick in UTC and in your time and how long until it, the data (your
  power's systems observed this cycle and in the last 24 hours, in the warning colour when none is that recent), where
  distances start from; its tooltip keeps the Discord scope when it differs from the screen's. Then reduced tiles,
  each with its key figure and an action label: your power ("N to defend · M to verify on site", each number being
  the length of the section of the same name below, same radius and targets, capital excluded, and leading to it on a
  click), the followed faction ("n emergencies" or "nothing urgent"), your recap over the Recap screen's period (the
  Recap screen). Then the legend of the signs, an index (a chip per section, its count and the colour of its most
  severe card; a click scrolls to it), **Your targets ★ ☆** and the sections of horizon "urgent" and "before the
  tick". **Plan** holds the medium-term sections the same way. Only the sub-tab shown builds its cards.
  Section shortcuts have a visible outline; horizon labels have a tinted background without an outline.
  The existing compact priority badges remain informational, and section shortcuts keep their keyboard scrolling action.
- **Your targets ★ ☆**: one row of compact cards, ★ then ☆, the most severe first, as many as the grid has columns:
  the first two lines of the system's most severe card (its priority chip, ★ or ☆ and the name, ⧉ and "★ ▾", the
  distance; its finding and the age of the reading), the effort line of that card ("Effort: 1,250 pts ≈ 2,600 merits
  · …"), your share over the recap's period ("you, since the tick: undermining 8,373", read from the same
  computation as the Recap tile), the first instruction. "All (n) ›" opens the *Targets* sub-tab; without a target,
  the row says how to set one. A target card also stays in its section: they are two lists, each counted.
- **Targets** lists your system targets, squadron first: the system, its kind (★ squadron, ☆ personal), its priority
  (the word of its most severe card, in that card's colour, sorted by severity), its Powerplay state and power, the
  controlling faction, the finding of each of its cards, what is left to do on its most severe card that counts it
  ("1,800 pts ≈ 4,680 merits"), you over the recap's period (your merits there by kind, the computation of the Recap
  tile), the followed faction's influence and BGS tick from its BGS card, the distance, the age of its Powerplay
  reading and the day you targeted it, in your time. Click a row to select it for management.
  "Open the sheet", a double-click or Enter opens the selected system's sheet.
  Above the table, "+ Target…" opens the bar's dialog; "Remove" and "Switch to ★ / ☆"
  act on the selected target and write at once, and the context bar follows.
  Open, Remove and Switch are disabled without a visible selection, including when
  the filter hides it. Actions follow the selected system's identity after sorting.
  The Priority column is calculated from the most severe card; it is not a manual setting.
  Its subtitle says "followed rivals: all" when none is ticked.
- Cards sit in a grid of one column below 900 px of width, two up to 1 500 px, three beyond, 560 px wide at most; a
  section shows two rows, and "See all (n) ›" opens its page: all its cards in a table (no cap), with the columns of
  its kind (Powerplay: system, priority, power, state, finding, margin, at the tick, left in CP, ≈ merits, effort,
  first instruction, warnings, LY, reading; acquisition: finding, race, useful, effort; BGS: influence, second or
  controller, last tick, 7 days, states), sorted on the bare values of the card's figures (`Card.raw`, which Discord
  never reads), its priority in the card's colour, its back button leading to *Now* or *Plan*. An empty section holds on its title line: "nothing to
  report ✓".
- **Power** and **Faction** open on the other lines of their tile. Power: systems by state, readings this cycle and
  blind spots, the systems undermined over the window (real undermining, counted over the whole power beyond the
  radius and labelled "whole power", on readings at most 24 hours old; "not measured" when no fresh reading measures
  one, never "0"), the cycle's reinforcement, real undermining and tick erosion, acquisitions in play; then the
  power-wide totals (below the floor, projected to fall at the tick). Faction: presence, control, conflicts and days
  won, retreat risks, expansion sources, mean influence, history. Both the power and the tick pages show real
  undermining and tick erosion in separate columns. On the tick page, the *Change* column is coloured from each row's
  codes, never from its text: your losses and drops in the danger colour; your rises, your acquisitions and the other
  side's falls in the success colour; the other side's rises and another power's acquisitions in the warning colour
  (the Powerplay report reads the same codes and does not change). On the faction page, *Gap (pts)* holds the
  influence gap alone and *Rival* the faction facing it — the second when the followed faction controls, the
  controller otherwise — with its allegiance and government. On the Power, Faction, At the tick and section
  pages, clicking a row opens the system sheet.
- **To defend before the tick** (urgent): measured threats only — a system below its floor, or real undermining of
  at least 1 000 points measured in the window, on a reading at most 24 hours old, that exhausts the margin, or
  leaves it thin, within 48 hours. A 72-hour window never brings an older reading here. It is the only source of
  Discord alerts.
- **To verify on site** (before the tick): systems really undermined this cycle (at least 1 000 points) whose fall at
  the tick is only projected, because their reading is older than 24 hours or none falls in the window. Go there, or
  wait for an EDDN reading; the thinnest remaining margin comes first.
- **To consolidate** (medium term): the rest of what weakens a system of your power — a fall projected beyond 48
  hours on a fresh reading, a thin margin at the tick, no known support, a fresh acquisition, cycles lost in a row.
  Each card gives the margin in points, real undermining and reinforcement over the window, the cycle's counters,
  the projection at the tick, and the effort in points, merits and hours at your measured pace. A margin that is an
  upper bound (progress written at the game's lowest, no reading of the cycle to recompute it) says "au plus", and
  so does its projection, on cards, pages, Discord and the command line; the effort drawn from it says "au moins"
  (HR 2204: "Marge : au plus −350 000 pts (au plus −100,0 % de la bande)"). The effort in merits is at your rate
  today in that system: the squadron's merit advantage and your power's recorded Powerplay target raise the merits a point
  costs you (`_Context.merit_rate`), as the sheet converts them back.
- **To bring down this cycle** (urgent) and **Attacks to prepare** (medium term): systems of the targeted powers
  whose margin the pace exhausts, with the net undermining still needed, the power's vulnerabilities (activities
  paying +50 %), and whether your power could acquire the system afterwards.
- **Acquisitions in play**: unoccupied systems where powers compete, with the leader's advance and the score to add.
  A card says a conflict is open only once two powers or more, yours among them, have reached the conflict threshold
  (`[powerplay.control] conflict_min_powers`, Ian Doncaster's reference card); another power alone past it "a passé le
  seuil de conflit".
- **The followed faction**: BGS emergencies (control lost or threatened, wars being lost, retreat), what to
  consolidate (thin controls) and where it is close to taking control. Expand the reasons on a card to
  see the influence gap and the possible conflict type.

The forecast uses the government groups in the [strategy rules](../src/emerit/data/game_rules.toml).
An election is possible within the social group (Communism, Confederacy, Cooperative, Democracy),
within the autocratic group (Dictatorship, Feudal, Patronage, Prison Colony), or between two
Corporate factions. When both governments are unambiguous, different groups suggest war,
as does any pairing with Anarchy, including two Anarchy factions.
Theocracy can belong to either the social or the autocratic group. Emerit shows both possibilities
for ambiguous, missing or unclassified governments and when older custom rules lack the groups.

This estimate follows Andrew van der Stock’s BGS guide, draft 4.0 of 29 December 2026, printed
page 69, tables 13 and 14, and the [Nova Force BGS guide](https://novaforce.com/guides/bgs/).
The groups cannot establish eligibility, distinguish war from civil war or predict a start date.
Emerit withholds the forecast when either influence is missing or at or below the local
conflict floor. It also withholds it during a reported conflict involving either faction.
A reading at the floor does not settle whether a conflict can occur.
The card keeps the gap and reports the observed phase for the followed faction. A forecast alone
never prompts election or combat instructions.

A pending conflict calls for preparation. Before suggesting a combat
or election activity, the card checks the conflict type, both active
factions and the age of all three readings. If any of these checks
fails, it asks you to verify the conflict. If a simultaneous or newer
recovery report contradicts a faction state, the card and the faction
summary ask you to check the phase. Other states and the historical
observations are preserved. Reported scores remain
visible even when the outcome is uncertain. [Frontier's explanation
of conflict scoring](https://store.steampowered.com/news/posts/?appids=359320&enddate=1568319342&feed=steam_community_announcements)
describes early finishes and a daily score separate from influence.

The retreat counter requires a known low influence value and an
identified controller other than the followed faction. The card distinguishes risk from a reported
pending or active retreat. Several systems can be possible expansion
sources at once. A rise in another faction's influence or a burst of
Powerplay undermining cannot explain a fall in influence on its own.
See the [sources and limits of BGS goals](bgs-goals.md).

A card reads in seven lines: its priority as a chip in the severity's colour, ★ or ☆ and
the name, ⧉ (copy the name) and "★ ▾" (the system's menu: open the sheet, copy, target, share the card), the
distance; what happens, in semi-bold, and the age of the reading, in the warning colour beyond 24 hours; the effort,
always — for a defence or an attack what is left to do and the time at your measured pace, for an acquisition the
race first (your power, then the rivals that have points; those without a point are grouped on the context line), for
a BGS card the influence and the second or the controller; the first instruction; its warnings, never cut — the
followed faction's jurisdiction, then the reasons that warn (an old reading, a Stronghold Carrier, an activity set
aside here), marked ⚠; the context in grey (the chips, then the other figures); "+ n reasons", the other reasons,
unfolded in place. Every figure of the card is on its effort line or its context line. A click outside the buttons
opens the system's sheet; the buttons take their own clicks. The reasons keep their text and their place: Discord,
which reads them by their text, does not change.

Where the followed faction controls a system and killing is a crime there (undermining, acquisition), the card
follows the victim (see [activities.md](activities.md)): "Commit crimes", and holoscreen hacking when the faction owns
the orbital ports, leave the advice, the vulnerabilities to exploit and the effort, with a line saying why; power
kills stay, always with the warning "⚠ {faction} holds jurisdiction here: shoot {power}'s agents only, never the
police or its ships.", on a line never cut, explained in its tooltip and in the sheet. The effort is never computed
on an excluded activity; when it is a crime the faction records, it says so and gives the best activity without crime
next to it. In your own power's systems the defence card says killing enemy agents is legal there.

## The system sheet

The Strategy screen has no sheet of its own: a card, a page row or a Recap row opens the
system's sheet (the consulted sheet of the window) on its *Powerplay and BGS* facet: the box, the focus days, the three
charts and the text, computed when the facet is shown and kept per system until the next data (end of a Powerplay or
history task, a focus day, a target). There, the text keeps the Powerplay facts, the "Chiffres" of each card (all its
key figures) and the sections; the card consignes are the first thing of the *What to do* facet, read from the last
dashboard (no sheet computation), in the interface language, with the dashboard's age. `emerit strategy show` prints
the whole sheet, "Chiffres" included. Its back button leads back to the card's section or the page row.

Progress within the Powerplay band and faction influence over 14 days (all factions of the system with their
allegiance, the followed faction in bold), the reasons and actions of every card of the system, the cycle's
reinforcement, real undermining and tick erosion, real undermining and reinforcement over 6, 24 and 72 h with
projections, previous cycles (real undermining and erosion apart), supports, the acquisition race, factions
(allegiance, government, influence, last tick, seven days, states) and conflicts, the local BGS tick window. The
sheet's header: copy the name, target (squadron ★ or personal ☆), share.

In the previous-cycle table, counter values use the interface language's number
format. Cycle identifiers, power names and the choice of each cycle's last
reading stay unchanged.

The same interface number formats apply to margins, cycle counters, decoding
counts, population, recent activity, acquisition progress and faction influence.
Game terms follow the selected client language. Values, signs, rounding,
upper bounds and unknowns retain their existing meaning; influence changes
remain influence points, separate from Powerplay control points.

## Powerplay tracking of a system

Where the system stands this cycle and what your part in it is, from its readings and your journals, nothing written
(`emerit.tracking`, 29 September 2026).

- **Counters by cycle**: every reading of the 14 days (the history keeps one sample an hour; the system's latest
  state joins its cycle when newer, as in the Strategy reading), grouped by cycle and reset at each tick —
  reinforcement, real undermining (the counter minus the cycle's tick erosion, read on the cycle's last readable
  reading as for previous cycles; for the current cycle, the erosion of the Strategy reading) and the erosion apart,
  the progress as `ControlRules.settle` judges it, the acquisition race by power in an unoccupied system. The track
  starts at the tick before the 14 days (to place a period's start within a cycle); its counts and the charts' time
  axis keep to the 14 days.
- **Your part** uses dated merit gains in the system (`contribution.timeline`, shared with the Recap).
  `tracking.gain_points` takes the whole number of points per gain. Undermining divides by 4.6, reinforcement by 2.6
  and acquisition by 4. A reinforcement gain below the floor uses 4.0 under the Emergency Defence rule. A comparison
  of 16 quiet observation intervals supports removing the squadron merit advantage and the Powerplay target bonus
  from personal undermining points. A 10% squadron advantage gives a divisor of 5.06, or 6.16 with the recorded
  Powerplay target. Advantage history starts at the dated squadron membership. The same treatment of squadron
  advantages in reinforcement and acquisition is assumed. Vulnerability increases merits and points alike by ×1.5.
  The Recap shows these estimated control points in its “≈ CP” column. The share compares points earned through the
  last reading with the change in the system's corresponding counter through that time. Points earned after the last
  reading appear separately as “not counted yet” (or never counted for a closed period),
  and so are those earned just before it that the game has not written yet (`Share.late_cp`, `tracking._uncounted`:
  the game writes your points with a delay, `[powerplay.control] counter_lag_minutes`, 60, measured on 30 September
  2026 — the counter gained less than your points since a reading before them, and they are younger than the lag).
  Beyond 100 % plus a margin (the larger of `share_tolerance_cp`, 1 point, and `share_tolerance`, 0.5 % of the
  counter), the EDDN reading is older than your actions (the counter a commander sees on arrival lags the server),
  or a daily Powerplay target in undermining may be missing. The sheet and Recap name the affected day and power
  when the counters support that explanation and label probable evidence as a suggestion. Reinforcement and
  acquisition use assumed rates. Where rounding would hide an overrun, the share reads “> 100 %”.
  Within the margin a share
  reads 100 % at most: alone undermining a system, your points equal its counter. A cycle with no reading in the period
  measures nothing: your points there are "unmeasured", counted in the totals but outside the share, and said. A
  period starting after the tick reads the counter at its start by `tracking.counter_at`, interpolated between two
  readings when needed, and says its start is estimated.
- **Gauge and projection**: the start of the cycle (before the tick erosion), the erosion, real undermining and
  reinforcement as segments of the band, the current position and the position projected at the tick — the
  Strategy reading's margin and projection divided by the band, never recomputed.
- **Live estimate** (30 September 2026): the game only writes a system's counters when a commander arrives
  (`FSDJump`, `CarrierJump`, `Location`, the last one also when a game is loaded) and EDDN relays those same events;
  while you stay in a system no new reading comes in, although the game's panel keeps moving. Where you have acted
  since the last reading of the cycle, the counter is therefore also given as an estimate
  (`tracking.live_estimate`, `track.live` in the sheet and in `strategy.system_gauge`): **the last reading plus your
  own points earned since** (`Share.pending_cp`, the same gain-by-gain conversion as your share), said "at least"
  because the contributions of other players since the reading are unknown. The detail gives the reading’s local
  time and counter, subsequent personal points and the resulting lower bound. The observed margin is adjusted for
  personal reinforcement and undermining as a fraction of the band. The system summary labels the estimate. The
  gauge marks it separately and each cycle curve extends with a dotted line from the
  last reading) and, in the Here screen, under the Powerplay line and under your share in "Your recap here". The age
  of the reading is given to the minute under ten hours, in the box as in the sheet's document. **The counter
  lag**: the game writes your points to a system's counter with a delay, so a reading taken after a gain does not
  always include it. In a 30 September 2026 check, the longest observed omission was 54 minutes, supporting a
  60-minute `counter_lag_minutes` window. Emerit takes the largest total supported by a cycle reading (including the
  tick at zero) and personal gains since it that are still within the lag at the last reading. The detail names the
  base reading, its counter and any subsequent reading that still omits those points. Points older than the
  lag that the counter still lacks are not a delay but overstated points (your power's Powerplay target left
  unrecorded, a rate not measured): the estimate leaves them out and your share goes beyond 100 %. In undermining,
  "to the point" only holds on the days that target is recorded; the estimate's tooltip says so and names the day
  the counters propose. Once your last gain is older than the lag (`gain_age_minutes` against `lag_minutes`), the
  screen advises to reload the game on the spot (main menu, then Continue), which makes the game write a fresh
  reading — or, when you are not in the system, says the next reading will come from an arrival there; before,
  it only says your points are not written yet and how long the game takes. With no reading this cycle, the counter is at least your points since the
  tick and no position is estimated. A share whose last reading is not the system's is not estimated, and a new
  reading ends the estimate. **It is a display only**: `strategy.reading`, the cards, the Discord alerts and reports
  and the projection at the tick read the readings alone (a test forbids `live_estimate` while they are computed).
- **From the Here screen**: its *Powerplay and BGS* facet shows this box for the system you are in; for a system
  that has no sheet (`strategy.has_detail`: the system is not in the `systems` table), the facet keeps the Powerplay
  facts of the system sheet, without box nor charts.
- **Elsewhere**: every system of the Recap carries its share (`share`, by kind) for the chosen period, and every
  total the share of the counters where you undermined, reinforced or acquired (`totals.share`); "Your recap here"
  reads the same line; the personal Discord report gives the totals under "Your shares, estimated from your merits"
  and each system's share after its merits.

### Your power's Powerplay target, day by day

A power targets three systems a day ("Focused Undermining", +25 % added to the +15 % of undermining): the bonus raises
your merits, not the control points, and a system targeted one day is not necessarily targeted the next. The journals
do not say it; you record it **per game day** (`system_focus`, one row per system and day since schema 35;
`FocusRules.day`): a game day runs from `[powerplay.focus] change_hour_utc` to the same hour the next day. That hour
is **not known**: midnight UTC by default, flagged "to be confirmed" wherever it shows (`change_hour_confirmed =
false`). The observations are consistent with a change at midnight, before the weekly tick. The exact hour remains
unconfirmed. The configuration accepts fractional hours
(7.5 is 07:30 UTC); every place that shows it reads `FocusRules.change_clock`, the hour `day` applies. The migration to
schema 35 turned each per-cycle reading into the reading of the day of its `observed_at`, nothing invented for the
other days.

Emerit has three kinds of targets, and this one is the game's, not yours: ★ the squadron's and ☆ your own are chosen
in the Strategy screen; the system your power designates every day is named "cible Powerplay de {puissance}"
("Powerplay target of {power}", `powerplay.focus_name`) wherever it shows, and signed with a crosshair drawn by
Emerit (`theme.focus_mark`: a ring and four ticks crossing it, in the theme's accent colour, 12 to 16 px) — the
character "⌖" (`powerplay.FOCUS_MARK`) in texts without images (Discord, terminal, tooltips, table cells), never ★
nor ☆. The legend of the signs (Strategy dashboard, Recap) shows the three.

- **Where you record it**: the "⌖ Cible Powerplay de {puissance}, jour par jour" box, in the system sheet (Strategy, under "Où en est ce
  système") and in the Here screen's "Relevés" line: each whole day you undermined the system over the 14 days, or
  recorded it, most recent first, with its merits (the whole day's), its box and what the counters say. Where your
  merits undermine, today is always listed, gains or not, and its box reads "⌖ ciblé par {puissance} aujourd'hui" (the
  others "ciblé par {puissance} ce jour-là"): one box per day, and every box applies on the click — the Here screen's "Enregistrer" only saves the
  penalties, and "Supprimer le relevé" leaves the power's target alone. The three most recent days and those with
  something to decide or already decided stay open; the older ones fold behind "N autres jours, sans proposition".
- **What the counters say** (`emerit.focus.deduce`): each undermining gain adds floor(merits ÷ rate) points to the
  system's counter, and the targeted rate is higher (6.16 merits per point against 5.06 with the squadron, 5.6 against
  4.6 without). Between two readings of the same cycle that bracket your gains of a single day, the counter's gain is
  compared with your points expected with and without the target: **exact** within `exact_points` (3) or
  `exact_share` (0.1 %) of the expected points, the larger; an interval only counts when the two expectations differ
  by more than twice that margin. An arrival reading can still omit recent gains. While neither rate is exact and
  the counter remains below the normal expectation, extend the interval
  to the next reading (at most `merge_windows`, never over another day's gains). An interval exact at the targeted
  rate is checked the same way: a lagging reading that counts 23/28 of your points (1.15 ÷ 1.40) looks like it, and
  when the next reading reaches the normal expectation the joined interval counts as exact at the normal rate. Other
  players only add points: a counter below the normal expectation that the next reading does not catch up **leans**
  towards the target. The expected points are counted gain by gain, each at its own rate: an interval spanning the
  moment you joined the squadron says both ("÷ 4,6 puis ÷ 5,06").
- **The proof**: at least `strong_windows` (2) exact intervals at one rate and none at the other, **strong**; a single
  exact interval, or a counter leaning towards the target, **probable**; exact intervals at both rates,
  **contradictory** (the target may have changed during the day; leaning intervals are counted apart from exact
  ones). Contradictory evidence yields no proposal. The daily summary gives the counts and strength. Its tooltip
  gives the dated counter change and expected points under each rate. When the evidence supports the recorded
  decision, the row names the direction and the strength. Probable
  proof is said weak wherever it shows: "(preuve probable)" after the day in the box's summary, the chip, the Recap's
  tile and cell, "peut-être … que les compteurs suggèrent" in your share (window and Discord report).
- **The proposal.** When strong or probable evidence disagrees with the recorded day, show the power, the date, the
  proposed change and its effect on points, cycle share and merit calibration. Confirming or refusing takes an
  explicit click. The sheet distinguishes adding a missing target from removing a recorded one. `focus.stake_text`
  computes the consequences for that day.
- **Your box against the counters**: ticking or unticking a day the counters judge is a decision too. Following
  the evidence confirms it. A manual override applies the chosen value, records the disagreement and explains its
  effect. Refusing the proposal keeps `origin='refused'`, so it does not recur. While the evidence still conflicts,
  the row explains what following it would change and offers **Revenir à la preuve**. Days without evidence keep the
  player’s entry.
- **The proof kept with a decision** (`system_focus.evidence`, `focus.evidence`): the proof's summary as JSON
  (verdict, strength, counts, rates) and its sentence in French, so the window says it again in its language
  (`focus.decided_text`) with the date of the decision in the day’s tooltip, and in the
  line when today's proof no longer says the same (readings are sampled hourly in the history).
- **Elsewhere.** The Recap screen names the system and date of the proposal in its merits tile and personal-share
  cell. Opening the system takes you to the decision. The Here screen includes its chip in the readings summary.
- **What uses it**: the conversion of merits into points (`contribution.Boosts`, the only conversion point), day by
  day, hence your share in the sheet, Here, the Recap and Discord; the calibration of the merit law and of donation
  rates (a sale or a donation made on a targeted day enters with the targeted bonus taken out, the other days of the
  cycle untouched); the expected merits of each sale (`trials`: the derivation's fingerprint carries the recorded
  days, the penalty readings and the squadron, so a decision rebuilds them without waiting for new journal lines; a
  day with no record keeps the figure a targeted day would have paid, which is what lets a sale say "cible non
  relevée ?"); the score of a system targeted **today**
  (`Candidate.focused`, the bonus added in undermining); the effort of a Strategy card, at today's rate.
A 29 September 2026 check distinguished one corroborated focus day from ordinary days with delayed readings.
Confirming the focus day reconciled the cycle share within tolerance.

### On screen

The system sheet of the Strategy screen, top to bottom (`emerit.app.track_view` builds the texts and the series
without Qt, `track_qt` and `charts_qt` draw them; every number is the Strategy reading's or `tracking`'s, never
recomputed):

- **"Où en est ce système"**: the cycle and its tick (in how long, the last reading's age); reinforcement, named
  with the side that defends ("Li Yong-Rui défend", "… : ta puissance"; a controlled state a relay gives without its
  power is said so, never "unoccupied"), real undermining ("les autres puissances") and the tick erosion apart, "not
  undermining"; the cycle's gap (which one leads, by how much) and the position in the band with the margin above or
  below the floor ("au plus" for an upper bound); what happens at the tick at the pace of the chosen window, or of
  the cycle when the window reaches back to the tick ("au plus" again for an upper bound), with the
  rule of the Strategy tables (below 0 the system drops to the state below, from 100 % it rises when there is a step
  above, the capital never changes), in red when your power falls, in green when another does; your points and your
  share, with the rate applied (`tracking.estimate_text`), beyond 100 % said; what you did for the followed faction
  there since the tick, in the interface's language. In an unoccupied system, the race by power (points and share of
  the threshold) and who wins at the tick if the lead holds; a race read before the tick is said to be from the
  previous cycle, or from N cycles ago.
- **"⌖ Cible Powerplay de {puissance}, jour par jour"**: your undermining days in the system and whether it was your
  power's Powerplay target (see above), with the sentence that says what it is;
  folded to the recent days and those to decide, it leaves the curves in view (about 250 px at 1520 × 793).
- **The game's gauge**: the state's band (floor 0 %, next step 100 %), the fall zone below the floor and the next
  state's zone above; the start of the cycle (dashed), the reinforcement going up from it and the undermining going
  down (the tick erosion first, in grey, its value in grey too), each with its value; the position (a bold line and a
  triangle), the position projected at the tick (dotted, in the colour of what happens then). The labels of the marks
  read in the order of the marks, from left to right, "maintenant" centred under its triangle; without room, the
  cycle marker moves up to the zones' line or yields its label. The tick projection stays visible. Outside −105% to
  300% an arrow at the edge gives its direction, the projected value and any upper-bound qualifier. At the edge the
  projection label follows the current position. The cycle start yields first when space runs short. The tooltip
  identifies the pace the projection
  uses ("au rythme des 24 h" or "du cycle"), says when the position or the projection reaches the lowest value the
  game writes and that the progress goes on below: recomputed from the counters, or, without a reading to do so, an
  upper bound ("au plus"), never both.
- **Three charts on one time axis** (the 14 days, never the tick before them, extended to the coming tick; the time
  after the sheet's moment shaded; shared margins so dates line up): "Renforcement et déstabilisation du cycle" in control points,
  each cycle from 0 at its tick — reinforcement in the colour of the side defending that cycle (your power's, or
  another's; one legend entry per defender), real undermining, the erosion as a grey dotted step, your share dashed in
  your colour; dotted from the tick to a first reading more than an hour later (the path is not read); a counter holds
  its last value to the end of its cycle; the value at the end of each curve; when the current cycle is under 30 % of
  the 14-day peak, the axis follows the current cycle. An arrow at the top gives the cycle and value of any earlier
  peak outside the frame. In an unoccupied system the chart shows the acquisition race and its thresholds, with
  elapsed cycles labelled. “Position dans la bande d'état” shows the percentage of each state band, one series per
  power and state over 14 days,
  the current one bold, an earlier one thin and grey in % of its own band ("Position en Consolidé (bande de 650 000),
  Arissa Lavigny-Duval"), a reading without progress or a cycle without readings breaking the line; the changes named
  with their direction ("monte en Défendu ↑", "descend en Consolidé ↓", "redevient inoccupé ↓", "passe à …"); floor
  and next step named with the rules' states, drawn from the start of the current state; the projection dotted,
  which does not stretch the axis beyond 60 % of the readings' height, its value at the edge with an arrow when it
  leaves the frame; a named line out of the frame is listed in the legend with an arrow; the tooltip counts the
  decoded, recomputed and left-out readings. Faction influence, the followed faction first with its value, and
  triangles at your actions for it (grouped by hour; hovering one says what it did). Hovering any chart gives each
  curve's value at that time within the segment under the pointer (a step curve its last value, another interpolated
  like its line), never across a tick; past "maintenant", the projection only. Curves are told apart by name, line
  style and end value, never by colour alone; the ticks are a neutral grey (CIEDE2000 at least 10 from your share's
  colour under deuteranopia and protanopia).
- **Labels**: values at the end of curves are placed first, only moved as far as needed, joined to their curve by a
  thin line when moved; then the lines' names (above the line, below it, further right, before a line that starts
  late; shortened with "…" rather than overlapping), the notes, the state changes, "maintenant" and the ticks; each on
  a background that keeps it readable over a curve, never above the frame.
- **Layout**: from a 1 300 px wide page, the box and charts sit left of the text, which keeps at least 700 px (so its
  tables never break words); narrower, they stack; each layout keeps its own split while the other is shown. A chart
  keeps at least 190 px and a plot area of at least 100 px under its legend; the column of charts scrolls instead.

The **Here screen** shows the Powerplay line and the gauge, small, at the foot of its banner, from
`strategy.system_gauge` (the reading of that one system: the same gauge, projection and reading as the sheet,
without the dashboard): the outcome at the tick first, the line in its tone; your share of the cycle is in "Your
recap here" ("ta part du cycle ici, estimée : …", "ta part ici sur la période, estimée : …" for another period). The
**Recap screen** has a "Ta part" column, a text aligned left ("23 % de la déstabilisation, ≈ 1 000
pts pas encore relevés", "> 100 % de la déstabilisation ⚠ au-delà du compteur relevé",
"déstabilisation non relevée"; each share in full with the
rate applied in the tooltip) and the total shares in its "Merits" tile, its tooltip saying they are estimates; every
header says in its tooltip what its column holds, and the headers of number
columns wider than their numbers give way before any text is cut.

### For the display

`strategy.detail(...)["track"]`:

| Key | Content |
|---|---|
| `side` | what your merits do here now: `reinforcement`, `undermining`, `acquisition` (unoccupied, only where your power figures among the system's powers) or None |
| `defender`, `state`, `upper_state`, `lower_state`, `band`, `bands` | the controlling power, its state, the next state up and the one it falls to (read from the rules' bands), the band in points, the band of every state |
| `cycle`, `cycle_start`, `tick_at`, `since` | the current cycle, its start, the coming tick and the start of the 14 days (ISO) |
| `cycles` | one entry per cycle from the tick before the 14 days: `cycle`, `start`, `tick`, `state`, `power` (the last one a reading names in that state), `band`, `erosion`, `decoded`, `recomputed`, `clamped`, `unreadable`, `points` (each: `at`, `reinforcement`, `undermining` real, `counter` as read, `progress` judged or None, `status` read / decoded / clamped / recomputed / unreadable / missing, `state`, `power`, `conflict` points by power), `mine` (by kind: `[at, points, merits]` cumulated from `[start, 0, 0]`, one step per gain) and `race` (by power: `[at, points]`) |
| `decoded`, `recomputed`, `clamped`, `unreadable` | readings of the 14 days decoded, recomputed from the counters, left as an upper bound, and left out |
| `mine` | your share of the current cycle for `side` (`tracking.Share.as_dict`), or None |
| `shares` | the same for every kind you earned this cycle |
| `gauge` | `start`, `after_erosion`, `erosion`, `undermining`, `reinforcement`, `current`, `projected` (None without a pace), `lowest_written` (the rules' bound of the written value), all in fractions of the band, and `bound` (the position is an upper bound); None without a current reading |
| `projection` | `from_at`, `from_progress`, `tick_at`, `progress`, `margin` (points), `pace`, `pace_source` — the Strategy reading's |
| `race_now`, `thresholds` | the current race (`power`, `progress`, `points`, highest first) and the conflict and acquisition thresholds |
| `rates` | merits per control point by kind, from the rules |
| `applied_rates` | by kind, the merits per point applied to your gains of the 14 days, each once in the order of first use (4.6, then 5.06 after joining the squadron): the legend of your curve |
| `sample_gap_minutes` | the rules' sampling gap: beyond it, the path from the tick to a first reading is drawn estimated |
| `faction`, `faction_actions`, `faction_work` | the followed faction, your actions for it here, dated (`at`, `field` of `contribution.FactionWork`, `amount`: BGS markers), and their sum since the tick |

The sheet also carries `generated_at` (its moment), `hq` (the power's capital) and `pp_series`, the position curve's
rows: the track's points of the 14 days (`at`, `progress`, `status`, `state`, `power`, `reinforcement`, `undermining`
as read, `cycle`), the system's latest state included. `reading.bound` says the margin is an upper bound.
`strategy.system_gauge(conn, rules, prefs, address, now)` gives the same keys for one system (`reading`, `cycle`,
`progress`, `reinforcement`, `observed_at`, and a `track` with `side`, `defender`, `state`, `upper_state`,
`lower_state`, `band`, `gauge`, `projection`, `race_now`, `thresholds`), from that system's readings of the cycle only.

A share (`tracking.Share.as_dict`, also under `share` of every Recap system): `kind`, `merits`, `cp`, `counted_cp`,
`pending_cp` (what the last reading does not count yet: after it, and `late_cp`, before it but not written yet, with
`base_at`, `base_cp`, `late_since`, `last_gain_at`, `lag_minutes`), `unmeasured_cp` (cycles without a reading), `system_cp` (None without a
reading), `share` (None when it cannot be read), `status` (`none`, `unmeasured`, `pending`, `over`, `ok`),
`observed_at`, `estimated` (period start interpolated), `closed` (a finished period), `rate`, `emergency_rate` and
`emergency_merits` (your reinforcement gained below the floor), `squadron` and `squadron_rate` (the squadron
advantage taken out and the rate it gives), `focus_rate` and `focus_all` (the recorded Powerplay target's rate, and
whether every gain had it), `focus_proposed` (in undermining, the days the counters propose a target you did not
record, `focus.pending` in the Recap, `focus.proposed_between` in the sheet) and `focus_probable` (those of them
whose proof is only probable). Recap totals (`totals.share[kind]`, `tracking.combine`): `cp`, `counted_cp`,
`pending_cp`, `unmeasured_cp`, `system_cp`, `share`, `systems`, `measured`, `over`, `closed`, `rate`,
`emergency_rate`, `squadron`, `squadron_rate`, `focus_rate`; `totals.cp` sums the same points. The texts, French source strings
translated through the `translate` argument (`tr` in the window, none in Discord): `tracking.mine_text` ("≈ 22 814
pts de déstabilisation (104 948 mérites)"), `share_text` ("23 % de la déstabilisation (≈ 22 814 / 101 016
pts)", with what to know about it), `part_text` ("ta part : …", or why there is none), `total_text` ("ta
déstabilisation : ≈ N pts, X % de la déstabilisation relevée dans les systèmes où tu as déstabilisé", then the points
where the counter is not read), `estimate_text` ("estimation : chaque gain ÷ 4,6 mérites par point, à l'entier
inférieur (mesuré)"), `share_pct`. `share.work_line` and `work_html` take the same `translate` argument.

The charts (`emerit.app.charts_qt`): a `Series` has `bounded` (a projection, which stretches the axis by 60 % of the
other curves' height at most), `future` (said when hovering past "maintenant") and `legend` (False for an estimated
stretch); an `HLine` has `start`; `LineChart.set_data` takes `y_range` and `notes` (the counter chart's `focus` and
`notes`, from `track_view.counter_chart`), and `track_view.progress_chart` gives the state changes as `v_lines`.

## Sharing on Discord

Settings has four destination tabs, with addresses stored encrypted for your Windows session:
**Powerplay bot** and **BGS bot** under public messages, and **Powerplay recap** and **BGS recap** under personal
reports. These are webhook destinations, not Discord bot accounts. The public destinations retain their existing
digests, cards, message usernames, alerts and weekly reports. "Share" in the Strategy screen's bar previews a
public digest; a card's menu or sheet uses its public topic. Personal reports use only their separate recap
destinations. Every manual send goes through a preview; "Copy for Discord" copies that same displayed document.
For an unlinked destination, you can copy the displayed message or choose “Link a channel” to open that
destination in the Settings screen. Sending becomes available in a fresh preview once a channel is linked.
If the public channel status cannot be read, the preview still offers copying. Pressing Enter in the period
selector leaves the preview open.

The two personal destinations start unlinked and must be linked separately. An existing old Recap address and
language remain opaque and unchanged for the explicit legacy `activity` API/CLI. A read-only notice says that
the old setting is saved; it does not claim a valid or reachable link. There is no fifth destination tab, automatic
migration, reuse button or fallback to the old address or language. Clearing a new link leaves it unlinked.
One shared personal signature appears outside the personal destination forms, rather than being entered twice.

Each send goes off the interface thread under a view name of its own (`share_send:<n>`): two sends are never merged,
and each result comes back to the preview that sent it. A preview closed while its message is on its way reports
the outcome in the status bar, identifying its received destination.

Each manual click makes at most one request. A new message uses POST with `wait=true`. Updating the daily
personal report uses PATCH on the recorded message in the same webhook and thread. Both paths reject redirects
and never retry automatically. Emerit makes no Discord read request. Confirmation requires an ASCII decimal
message ID of at most 20 characters in the range 1 to 2^64−1, including any leading zeroes. A PATCH must return
the same ID. Emerit reads up to 1 MiB plus one detection byte. Duplicate JSON keys, oversized replies and
missing or unexpected IDs leave the outcome unconfirmed. The same confirmed action cannot be repeated from
the same preview, even if displaying the confirmation fails.
Automatic alerts and weekly reports retain their separate existing behavior. A Settings test still resolves its route
in the worker and shares a result view with other tests; a changed route or overlapping tests do not gain a new
click-time route or callback guarantee from this change.

Personal-report entries in Strategy, the Recap screen and Settings open the same report dialog
(`strategy_qt.ReportPreview`). **Preview personal reports…** opens **All data**, initially showing the Powerplay
part; BGS remains available in **Displayed part**. The squadron-targets entry keeps its restricted data filter.
Direct Powerplay and BGS entries select their own part, and faction or mission previews use BGS. The menu retains
the all-data, squadron-targets and BGS entries in that order, followed by the direct Powerplay entry.

The dialog separates the period, the **All data** / **squadron targets only** filter, and the displayed
**Powerplay only** / **BGS only** part. The filter remains available in both parts: squadron targets are not a
synonym for Powerplay. The preview identifies **Destination: Powerplay recap** or **Destination: BGS recap**,
with the last digits of the linked webhook and thread. **Only the part shown is sent or copied.** This means the entire
selected document, including its scrollable content, not just the viewport. No second message or hidden part is
sent. Without a linked personal destination, preview and copying remain available but sending is unavailable.

The proposed period comes from the Recap screen. Choosing another period, filter or part changes only this
preview, not the screen's period or the Strategy tile. Recalculation runs off the interface thread; Send and Copy
wait for the matching received document. An earlier result cannot replace a newer choice. The document's part,
destination, language and recorded date stay together: a changed link or language refuses an obsolete action
rather than silently retargeting its payload. Changing settings after an HTTP request has already been admitted
cannot retract that request. Each personal part uses its own destination's language throughout, including its
game terms. The public digest and card previews retain their existing behaviour.

The inline report pane of the Recap screen shows both received personal documents together, each with its own
title, destination and language. It does not add a part selector or combine them into a mixed outgoing message.
Only the dialog selects a part for a particular copy or send.

**One personal report per local day.** Choose **Publish** to start a report. You can update that same Discord
message until midnight local time. On your next visit the preview shows the last confirmed time. **Update**
replaces the whole message with the preview. For example, publish a BGS report at 15:00, restart Emerit and
update it at 22:00.

To share a seven-day summary separately, tick **Create a separate message**. This changes the button to
**Send separately**. Only pressing the button sends the message. The box resets when you reopen the preview
or switch between Powerplay and BGS. The next **Update** still edits the original BGS message. Changing the period,
filter or language changes the contents of the preview. After local midnight, the next time you choose **Publish**,
Emerit creates a new message for that commander, Powerplay or BGS part, webhook and thread.
Specialised faction and mission previews remain one-off sends.

Emerit uses the private commander identity recorded with your journals. A shared signature never joins two
commanders’ reports. If identification fails, you can still copy the preview or send it separately. A change of
commander, signature, destination or day invalidates the preview. Reopen it before sending.

Daily receipts belong to this local database. A short SQLite transaction reserves the action before contact
with Discord. No transaction stays open during the request. The receipt records the local date, a digest
of the commander, part and destination, the message ID, the confirmation time and local coordination data.
It contains no report text, signature, URL or token. Starting a daily action clears receipts older than
yesterday. Separate sends leave these receipts alone. A different database has no record of earlier messages.

If a new publication remains unconfirmed, check Discord. Emerit blocks further daily publication for that
entry, even after a restart. An interrupted update can also leave a reservation. If the reply to an update
was lost but the original ID is still available for editing, a fresh preview offers another explicit update
of that message. Only a confirmed “Unknown Message” response allows you to reopen the preview and choose
**Publish** again. A failed edit never triggers a new POST.

For explicit compatibility callers, `emerit share activity` and the existing `activity` API keep their old mixed
report, address, language and defaults. The command takes the Recap period (`ui:squad_period`), since the tick
when none is stored; `--period` picks another. This compatibility path does not supply a fallback for either new
personal destination and is not an extra destination in the window.

Opening a public Powerplay or BGS digest or card selects its channel, thread and message language. If you replace
the link, remove it or change the channel’s effective language, the open preview keeps its text for copying.
Reopen the preview to send to the new destination. The same check runs when a queued send is about to start.

One language per Discord channel: each webhook card of Settings › Discord,
each personal destination included, has a "Message language" line [Your game's (Français) | Français | English], active once the
channel is linked. By default a channel speaks the language of your game client, as the header of your latest journal
states it (for example, `French/FR` or `English/UK`). Otherwise it uses the interface language. Selecting a language
overrides the default for that channel. “Your game's” restores the default.
Everything that goes to a channel is in its language, with the game terms of that language's client (an English
channel reads "Stronghold", a French one "Défendu"; the personal "Game terms" setting never applies to a channel):
shares, alerts, the pinned report, the test message. A chosen language is kept in clear (`share:language:<channel>`,
not a secret) and erased with the webhook; linking a channel no longer fixes one. Schema 46 clears the languages that
linking or schema 42 had fixed (French for Powerplay and BGS, the interface language for the legacy Recap
destination). That historical migration is unchanged; the two new personal destinations do not inherit the old
Recap language. Each current destination follows your game client until you choose otherwise. Public Discord
passes retain their existing scheduling; changing a personal link or language does not schedule that job.
One public Discord pass computes one snapshot and
renders each channel's messages in its language. The pinned report keeps the language of its last version
(`ReportState.language`, French for a state written before): a changed language rewrites the same message within
seconds (the pin stays, Discord does not notify an edit), the status bar says so ("Powerplay report: rewritten in
English within seconds"), and the final report of a week goes out in the language of that week. Alerts are not
resent for a language change. The previews say the language they show ("Preview in English, this channel's
language."), and "Copy for Discord" copies in the channel's language, or the interface's when the channel is not
linked: a language belongs to a channel, never to one message. On the command line, `emerit share … --lang fr|en`
picks the language; by default, the channel's, else your game's, else the interface's (`ui:language`). The status texts of a pass
("Powerplay report: rewritten") are in the window's language.

Language of a message: every message is composed in a language passed from end to end (`i18n.Lang`, `share.lang`
arguments), never by switching the window's: the Discord job runs on its own thread while the window draws. A `Lang`
translates its sentences (catalogue templates with numbered placeholders, whole sentences), writes its numbers
("1 234" or "1,234", "46,2 %" or "46.2%"), dates ("24/09" or "24 Sep"), lists ("A, B et C" or "A, B and C"), plurals
(the French singular for 0 and 1, the English for 1 only) and possessives ("d'Arissa Lavigny-Duval", "of Arissa
Lavigny-Duval"). `alerts.webhook_language(conn, kind)` says which one a channel gets, `share.channel_lang` gives its
`Lang`.

Cards rendered where they are shown: the Strategy cards, the summary pages and the
"Au tick" page are not text. Each sentence is a message (`msg.Msg`): a French template from the catalogue and typed
arguments (a number, a share, influence points, a duration, an age, a game term, a bound "au plus", the possessive of
a name...), computed once on the job thread and rendered by whoever shows it: the window in its language with its
display terms, a Discord message in its channel's language with that language's client terms, `str()` in French (the
terminal, `emerit strategy --json`, the system sheet's document, the alert memory). A card's key figures are
`Metric(key, label, value)` and its reasons `Reason(kind, text)`: the messages pick their figures by key ("margin",
"recent", "at_tick"…; "effort", your merit rate, never leaves) and silence a target reason by its kind
("squad_target", "perso_target", "pinned"), never by the displayed word, which would no longer match once rendered in
English. The "Au tick" rows carry their codes (`change_key`: lost, down, up, acquired; `to_state`, `leader`, `power`,
`state_key`), and the rival of a BGS approach its allegiance and government, with an optional forecast key
("election", "war" or "either"). The report and alerts use their own language. Strategy thus speaks English in the English
interface, and the "Game terms" setting finally applies to the cards: the French
interface with the English client's terms says "sous son plancher : descend en Exploited au tick". The sentences never
put an article before a game term ("conflit possible : guerre", was "un conflit serait une guerre"; "Aucun soutien
connu, ni Consolidé à 20 al ni Défendu à 30 al"), and the name of your power is elided ("éthos d'Arissa Lavigny-Duval",
"Progression d'Arissa"). The sentences of the rules file that
a card quotes (the followed faction's reasons and sources) go through the catalogue too. The system sheet's document
and the terminal stay French for now.

Game terms in messages: every message names states, allegiances, governments, effects and activities with the terms
of its language's client (the French client's words where they are read — on the Powerplay panel: the Powerplay
states, undermining and reinforcement, the penalty names and levels and 21 of the 22 activities, read on the game's
Powerplay panel —, Emerit's own labels where they are not yet: acquisition, the focused-undermining bonus, "Tuer des
agents hostiles"), whatever the "Game terms" setting:
the composing layers (`share`, `alerts`, `strategy`, `tracking`, `contribution`) pass their language explicitly, the
code of the message's `Lang` (a card's terms are rendered with it), so the personal setting never reaches a salon and
the Discord job, on its own thread, never reads the window's choice. The window renders the cards, tiles, pages,
charts and legends of the Strategy screen with its display terms (C2), and adds the other client's word in a tooltip
over the badges and the sheet's terms; the system sheet's document, composed in French, keeps the French client's
terms. Since the terms file (1 October 2026), the messages differ from before only by the
corrected words: the French client's governments ("Corporation", "Société clientéliste"…). BGS states keep the
game's English ("États : War"); the type of a conflict is a family of its own (`war_type`: "guerre contre Pirates :
1–3 (en cours)", "conflit possible : élection"), and a conflict known only from the faction state reads "guerre
civile (score inconnu)" (was "civil war"). The "Au tick" rows carry their keys: the report compares keys, never the
displayed word. A card names an activity from its key (`msg.Term("activity", key)`), never from the label the
Destinations ranking stored with its estimate, which is composed in the display terms: the effort line
and the stronghold-carrier reason ("seules « Piratage d'écrans holographiques » et « Élimination de vaisseaux de
puissance » y paient encore") stay French in a French salon whatever the setting. The same sentence in the window says "en Undermining,
seules « Holoscreen Hacking » et « Power Kills » y paient encore" for the English client (`candidates.carrier_msg`).

What leaves: Powerplay states and factions relayed by EDDN, rule-based estimates (points to undermine, useful
reinforcement in merits), the tick times, and your squadron targets (marked ★ where they appear, listed in their own
section otherwise). What never leaves: your position and distances, your merit rate, your personal targets, your
commander name — except in your personal report below.

Personal targets never affect the scope or order of a digest. The Powerplay bot can include squadron targets
outside the selected area. Marking a target does not give it priority in the normal sections.

### The scope of what is sent

Alerts, the weekly report and the digests shared by hand are computed on a **scope of their own** built only from the Discord settings and your profile (`alerts.Scope`, `alerts.discord_scope`): no filter
of the Strategy screen changes what is sent. A card shared from Strategy or Here stays the card on screen, and the
personal report keeps the Recap period and the followed faction.

In **Settings → Discord**, each bot has an independent territory checkbox. New bots start with it checked.
An upgrade keeps the wider scope for each bot that already has a linked channel or custom settings.
If you set up the other bot later, it starts with the restricted scope. Neither checkbox enables automatic sends.

- **BGS bot** watches systems controlled by the faction on the BGS card. Owning a station, being present or
  leading on influence alone is insufficient. A rival can overtake the faction while it still controls the system.
  Unknown control is excluded. The same selection applies to approaches, conflicts, report rows and totals.
  Clear the checkbox to cover the faction's wider presence again. The previous location setting then applies
  to approach alerts only, either where the faction controls the system or leads in influence, or where it meets
  the influence threshold.
- **Powerplay bot** watches systems controlled by that same minor faction within the chosen radius, plus
  ★ squadron targets anywhere, including systems another faction controls. If the faction is unknown, only
  squadron targets qualify. Hiding the separate target section leaves this rule in place. The normal Powerplay
  rules still decide which systems need defence. Clear the checkbox to restore the wider Powerplay coverage,
  including power-wide totals and the usual radius for cards and tick projections.
- **Radius** on the Powerplay card can be 50, 100, 200 or 500 LY around the **centre**. Choose "everywhere"
  to remove the distance limit while keeping your territory choice. The weekly report's tick projections follow
  the same rule as the cards.
- **Centre**: your starting point (`profile.departure`, one computation for the window and the command line: the
  system chosen in Destinations, otherwise your position, which follows your jumps, otherwise the profile's), or a
  fixed system, which must be known locally with its coordinates when typed and is kept under its known name. A
  centre that later loses its coordinates keeps every eligible card, and the sentence says so in the warning colour. Without
  a radius the centre is not used and is greyed, its value kept. A radius around your position gives your area away
  in what is sent: choose a starting point or a fixed system to avoid it. "Un système fixe" chosen without a name
  saves nothing but waits for the name; leaving the field empty brings the stored centre back.
- **Pace measured over** 6, 24 or 72 h (`[strategy] windows_hours`; by default `default_window_hours`): it decides
  "to defend before the tick" for the alerts and the "undermined over N h" count of the report, independently of
  the screen's "Recent undermining". The screen may say "0 to defend" over 6 h while an alert leaves over 24 h; the
  Cycle tile's tooltip shows the Discord scope when restricted or when its radius, centre or window differs. A window stored outside the
  rules is read as the default one, the one that applies.
- **Powers** aimed at and the "★ Squadron targets" section, when enabled.
- **Faction** on the BGS card sets the faction for both territory checkboxes, BGS messages and Powerplay
  jurisdiction warnings. Leave it empty to use your squadron's faction. The history task follows its systems too
  (`strategy.zone_extras` takes the Strategy faction and this one). The alerts use available observations, which may
  still be old or incomplete. Conflict alerts do not use the approach alert's influence gap, trend or leading-only
  filter, or the Powerplay radius.
  Without any faction, no BGS alert is sent and the card says so; a faction unknown locally is named as such in both
  sentences, and searched for again after ten minutes or when the history brings new factions.

Each channel uses one scope for alerts, the weekly report and the digest. Under the channel card, a sentence
identifies the radius and its centre, the undermining pace interval, selected powers and the faction used for BGS
warnings. With no radius, it reads “no distance limit”. Previews show the same scope. A centre set to the current
position follows jumps while Settings is open. Scope controls remain available when alerts are off because they also
govern the digest and report. Changing a list saves it immediately. A name saves when the field loses focus.

`emerit share alerts`, `emerit share report powerplay|bgs` and the digests `emerit share powerplay|bgs` build the
same scope, the starting point being the last system of your journals in the database when none is chosen (the
events the window replays when it opens), and the power the one the window applies (its stored choice before
`EMERIT_POWER`): the preview equals the window's. `emerit strategy` starts from the same point. `share system` and
`share activity` keep the Strategy preferences. `emerit history catch-up` keeps in the zone what the window's history
task puts there: the systems of the Strategy and Discord factions, and your targets.

Schema 38 (`migrate_v38`) carried the old "reach" over, so that nothing changed at the first launch: reach "radius"
(the default) became the Strategy radius (`ui:strategy_filters`), reach "all" no radius, the Strategy window and
faction (`ui:strategy_faction`) were copied, the centre is your starting point, and `reach` is gone. Without
`share:auto`, only those values were written (everything stays unticked). An unreadable, empty or non-object
`share:auto` was read as the defaults, reach "radius" included, so the Strategy radius, window and faction governed the
digest: it is treated as absent, and left as is only when there is nothing to carry over.
An earlier version refuses a schema-38 database.

## Alerts and the weekly report

Alerts and reports are off by default. Each alert family is enabled separately in Settings and needs its linked
channel. The "automatic Discord sharing" task is scheduled every quarter of an hour while Emerit is open and
online, with additional checks requested after Powerplay states or faction history are refreshed. Sending also
depends on the available observations and the family's notification rules; enabling an option does not guarantee
an immediate message.

- **Powerplay alert**: a measured threat to a system of your power enters "to defend before the tick", from the
  chosen severity, within the Powerplay bot's scope described above. "To verify on site", attacks and
  acquisitions do not trigger these defence alerts. One alert per system
  and cycle; again when it worsens, when it comes back six hours after clearing, or the next cycle; optional
  reminders every 6, 12 or 24 h. Changing the radius or the window never resends an alert already sent; an alert that
  leaves the scope clears as before.
- **BGS approach alert**: a faction closes in to less than N influence points of the messages faction (10 by default) while
  it was behind at the start of the period and the gap narrowed by at least one point over the chosen period (3
  days by default, measured over at least 20 h). Levels: under the threshold, under 5 points, overtaken. No new
  alert for the same rival before the chosen quiet period unless the level rises. These alerts and the observed
  influence change in the Recap screen use `inf. pts` (`pt infl.` in French): a change of 3.1 points means the
  influence percentages differ by 3.1. Mission influence steps and Powerplay control points are separate quantities.
  A small gap describes influence alone. An existing conflict or contradictory reports
  about either faction suppress the forecast without suppressing the measured gap.
  When the followed faction controls the system, the alert gives a shared forecast once if it applies
  to every rival. Otherwise each forecast appears alongside its rival. The forecast does not change
  which rivals qualify, their order or the time between alerts.
- **BGS conflict alert**: the separate **The faction's pending or ongoing conflicts** option covers a pending or
  ongoing war, civil war or election involving the BGS channel's faction. It requires an explicit conflict
  observation naming both factions; a faction state alone is not enough. It does not require a narrowing influence
  gap. The score is shown as days won by the channel's faction and its opponent, in that order. Missing scores stay
  unknown rather than becoming zeroes; 0–2 is not a final defeat. The observation time is not the conflict's start
  time, and old or unknown observation times remain visible.
  Only the latest report for a pair of factions in that system qualifies,
  even if its conflict type has changed. Contradictions at the same time
  need a newer report. The underlying observations remain in history.
  The conflict uses the same severity assessment as its Strategy card. An observed move from pending to under way,
  or an increase to critical severity, can trigger a further alert. A score change within the same phase and
  severity, such as 0–2 to 0–3, follows the selected BGS reminder interval rather than sending on every point.
- **Weekly report**: one message per webhook, posted once then rewritten in place every N hours and a last time
  within twenty minutes of the tick. Webhooks cannot pin: pin it once in Discord and it stays the same message. At
  the tick, the last version is posted again as the week's "final report" and the pinned message moves to the new
  week. Changing the territory checkbox updates the existing report on the next automatic pass. If the week ends
  before a restricted version replaces a wider one, the bot skips reposting the wider report.
  An unconfirmed final or newly created report is suspended after one attempt. After checking Discord, mark
  it seen or missing in the Settings screen. A new report seen without a received message ID stays unchanged until
  the next cycle; if an old report is marked missing after its cycle ended, the next attempt uses the current week.
  A BGS report says when Discord's size limits have shortened or omitted lines or sections.
- Every successfully sent alert is remembered in the database (`share_alerts`). Restarting, installing a new
  version or disabling and re-enabling a family does not erase that memory; observed escalation and due reminders
  still follow the family's rules. Approach and conflict memories remain separate.

The BGS card's **Conflicts reported** count and latest conflict alert describe messages already sent, not a current
count of ongoing conflicts. A conflict missing from later observations is not assumed to have ended, and no reminder
is generated for a conflict absent from the current snapshot. The stable notification key uses the system, the two
factions and the conflict type; changing a score or observation date does not create a new conflict identity. This
does not identify a new episode between the same factions and type after a gap with no observed ending.

**Preview** does not send a message or change notification memory. When conflict alerts are enabled and no alert is
due, it says **No alerts are pending for the available observations.** This does not assert that no conflict exists
or that all conflicts have already been reported. When pending alerts cannot fit together without losing identities
or fields, Emerit divides them into messages and the preview shows every message in order. It records each confirmed
message before attempting the next. An alert whose identity cannot fit is named in the preview and stays unnotified;
other representable alerts can still be sent. A network failure or lost response after Discord accepts a message, or a
local failure before its notification memory is committed, leaves delivery uncertain and may lead to a duplicate on
retry. Earlier notifications are not automatically replayed by this change. Public alerts omit your position,
distances, personal merit rate, personal targets and commander signature.

## The Recap screen: what you did

Your recorded Powerplay and faction work over a period — today (since midnight in your time zone), yesterday (midnight to
midnight, 25 hours on the night the clocks go back), the last 24 hours, since the tick, the previous cycle, 7 or 30
days — calculated from your journals and any local hand-in confirmations. Reading a Recap writes nothing.

- **Merits** usually count in the system where you received them. Its Powerplay state says reinforcement
  (a system of the power you served), undermining (another power's system, including minerals sold there) or
  acquisition (an unoccupied system where your power was present). The payment's named beneficiary takes
  precedence. When it is missing, the Recap looks back through the journals for the last reported allegiance.
  A duplicate payment cannot overwrite a defection. Gains with an unknown effect still count toward your
  total. Merits earned in Operation mode come from no system. Handed-in salvage and assignments (a round gain of 1 000 to 6 000 merits before
  the squadron advantage that no source written just before can pay, see [activities.md](activities.md)) are shown
  apart, "sauvetage rendu" and "quête hebdomadaire" (weekly quest), without points: the total stays the game's, only its attribution
  changes. Control points are estimated with the rules' merits per point (4.6 undermining, 2.6 reinforcement, 4
  acquisition), the squadron advantage and the recorded Powerplay target taken out.
  Each acquisition cycle uses its beneficiary's counter. When two powers earned points in the same cycle and
  their counters cannot be apportioned, the Recap shows those points as unmeasured. A target proposed for a
  past day names that day's beneficiary. Schema 62 stores that power with the decision in `system_focus.power`.
  Older target notes retain their original date and evidence. A note
  that could belong to either of two powers stays visible while its bonus remains unassigned.
- **Power data and goods from settlements** can count in the system where you collected them.
  The Recap uses backpack additions during a completed settlement visit and changes in the ship locker
  when you board. A locker reading during the walk can still describe the stock before boarding.
  In game version 4.5.0.2 a contact can write both `DeliverPowerMicroResources` and
  `PowerplayDeliver` for one hand-in. Matching resource keys and quantities count once. These
  deliveries leave the ship's cargo, transport ship selection and hauling measurements unchanged.
  A named receipt or a locker decrease close to a payment can identify one collection system even
  after several stops. If the journal omits that detail, Emerit estimates the origin of the first short burst
  of otherwise unexplained merits when there is a single recorded source. A visit alone cannot establish
  a pickup. Emerit can reconnect completed visits across sessions of the same identified commander.
  A visit alone expires at the weekly Powerplay tick. A documented lot can be followed across ticks
  while the journals still account for it. A complete inventory showing no remaining stock ends that history.
  The payment date determines the reporting period. The Powerplay effect uses the state recorded at
  the action, which can differ from the state at payment. A contact receipt with no identifiable
  pickup stays unassigned. Without evidence of a separate origin or a hand-in, the usual location
  rule still applies. A nearby sale only explains a payment within its configured merit ceiling.
  The next application start replays available journals read-only. Emerit indexes only relevant
  symbols, quantities and movement markers from the [Odyssey journal events](https://elite-journal.readthedocs.io/en/latest/New%20in%20Odyssey.html).
  It does not open separate backpack or locker files. The recognized settlement [data](https://github.com/Elite-Dangerous-Almanac/Almanac-Core/blob/main/data/materials/micro-resources-data.jsonc)
  and [item](https://github.com/Elite-Dangerous-Almanac/Almanac-Core/blob/main/data/materials/micro-resources-item.jsonc)
  symbols exclude malware, viruses, megaship data and ordinary power regulators.
- **Other delayed payments** use the recorded action within its award window. Trade, mined and rare
  goods, cartographic and biological data count at sale. Power cargo counts at delivery. Scans and
  combat use the action site even when the award comes just after a jump. Weekly assignments and
  Operations keep separate accounting. For salvage, the Recap tracks pickups and removals by
  commodity. For a settlement reboot, it follows the [mission ID and destination](https://elite-journal.readthedocs.io/en/latest/Station%20Services.html)
  through redirects and looks for a visit to that system. This rule excludes donations and ordinary
  deliveries. The game does not label every merit payment with a source. Missing records, transfers
  and multiple plausible actions can leave an origin uncertain.
- **Uncertain origins** appear together on the Recap screen and in the Powerplay personal report,
  for example “Survey or Outpost · 1,200 merits”. The payment counts once in the total, without
  estimated control points or an assumed contribution to either target. No prompt opens. To review
  these payments, open **?** on the Recap screen and enable **Offer to resolve uncertain merit
  origins**. The **Merit origins** menu lets you choose a system, correct a previous choice or leave
  a mixed hand-in unresolved. Automatic matches never request confirmation. Decisions stay on
  this computer. The report omits the inventory and the private review records.
- **Cycle rank** follows recorded promotions after the last Powerplay snapshot for the same
  commander and power. Merit gains alone do not establish a promotion.
- **BGS work for all factions**: named mission effects, bounties and combat bonds,
  positive trade profit and exploration or biological data sold to an established
  station owner; failed or abandoned missions with a known issuer; and murders
  recorded in a faction's jurisdiction. Factions outside your squadron are included.
  Positive and negative mission influence steps stay separate. These recorded
  actions do not establish an alliance, a player's intent, the victim's faction,
  or a measured change in faction influence. Missing information remains explicit.
- **Groups**: squadron targets first, then your power's systems, the faction's, elsewhere; squadron targets where
  you did nothing are named apart.
- **Report**: "Share" previews the Powerplay or BGS personal part for its own recap destination, with all data or
  squadron targets only, over the screen's period; the preview can use another period, filter or part for that message only
  (see "Sharing on Discord"). Its signature is captured with the calculation: your commander name,
  or the replacement name you type in Settings. It never carries your current position, distances
  or the time of each visit. The screen's tiles, its period line and the Strategy tile and page speak the interface
  language; the report keeps its own.

### BGS recap for all factions and personal reports

**Merits and factions** includes a global BGS card alongside merits and squadron
targets. It remains visible without a squadron or followed faction. Its count
opens **Factions (BGS)**, where **All BGS actions** is the default view.
Both tabs share one period and received calculation; Mining sessions keeps its
independent period. The historical followed-faction filter of the merits table
is still available through **Work for {faction}** and its removable filter chip.

The BGS faction filter changes only the local view. Five columns group faction,
system, missions and influence steps, recorded credits, and other actions.
One event may affect several factions and systems: it counts once globally and
once per faction, and its rows must not be added to obtain a unique action total.
Station purchases, bounties and combat bonds, positive trade profit, exploration and biological
receipts retain their separate units. Known zeroes, unknown amounts, unknown
directions and unknown locations remain distinct.

**View actions (N)** replaces the summary table with the distinct events in the
faction filter's scope; selecting a system row does not silently restrict it.
An explicitly counted detail also covers events with unattributed effects.
**Back to BGS recap** restores the local filter and compatible selection.
**Missions by faction (N)** preserves the separate hand-in detail and its
mission-only report, including issuing versus affected factions and incomplete
effects. Only one main table is displayed at a time.

A single click selects a faction/system row. **Open system**, Enter, the common
menu or a double-click opens its sheet; Ctrl+C copies its name. Returning keeps
the tab, row key and scroll, so two factions in one system remain distinguishable.
The followed faction's collective influence context, when already received, is
available on demand for the corresponding row. Its observation date can be
unknown; it is not a personal result or a guaranteed end-of-period measurement.
No percentage is invented for another faction.

The **BGS only** personal part with **All data** covers all factions with recorded,
attributable actions, even with zero Powerplay merits. The inline report pane
shows both personal parts separately; a dialog copies or sends only its selected
part. The BGS document contains its summary and details. Message limits may shorten details; the retained
message states its actual omissions. **Share this faction's report…** is a different,
explicit action for the displayed named faction. Its preview captures the
faction, period, signature, calculation time and language; later local choices
or invalidation cannot replace that already received message.

These reports use **BGS recap** and its own language, never **BGS bot** or its public
digest. Copying or sending uses the displayed message and its admitted destination; nothing is sent before
**Send** is explicitly clicked after preview. Changing a local filter never
changes Strategy, squadron targets, automatic alerts or a complete report.
The available journals and attributable action types bound coverage. Credits
and mission steps do not measure a player's actual effect on influence.
See [the faction recap](bgs_faction_recap.md) and
[recorded BGS mission effects](bgs_mission_recap.md).

The Strategy screen shows the same recap as its "Recap" tile, which opens the Recap screen; both read one
computation (the recap of a period, kept a minute per period and recomputed when journals arrive). The UI receives
the two personal documents through its explicit recap path; the default `AppEngine.recap` report remains a
compatibility API. A changed period updates the screen, its report pane and the tile. The
"Your recap" page of Strategy is gone: its table and report pane are the Recap screen's. The "Your recap here" box of the Here screen gives the same line for
the current system. The context bar above every screen shows "N mérites ce cycle": the Recap total over "since the
tick", computed by the same rule (`contribution.cycle_merits`, duplicate journal lines dropped), whatever period the
Recap screen shows; its click opens the Recap screen without changing that period. The "Cycle" line of the Here
screen shows the same sum of deduplicated gains. The game supplies the lifetime total and rank. Beside the cycle
figure, the countdown matches the Strategy screen’s tick tile and opens the tick page.

## Limits

System-sheet Powerplay and BGS documents and their Strategy guidance use the
interface language captured when their work is requested. Game terms keep the
independent client-language setting. Summaries, metric labels and term tooltips
use the same captured context. Reading a document or following its local links
does not ask for another Strategy calculation.

A retained document keeps its original language and generation date if a later
request fails. The failed request's notice and retry deadline remain separate;
the older document is not relabelled as a successful reply in the new context.
Canonical command-line documents, raw data and sharing keep their existing
language contracts. This does not translate the other mining, cargo or session
documents on the system sheet.

- The BGS tick estimate needs successive readings: little-visited systems keep a wide window or none.
  The window starts at the last observation of the previous influence and ends at the first observation of
  the new value. Repeated readings of the same value retain the latest time of confirmation. Different
  values at the same game time leave the influence uncertain until another observation establishes it.
  The Recap screen uses the same rule for the influence change over its selected period.
- Projections assume the recent pace holds; an undermining pace measured over a few hours rarely does.
- Acquisition and conflict rules are those documented by the community; readings may correct them.
- Your share is an estimate from your merits: the squadron advantage and your power's recorded Powerplay target are
  taken out, but a target left unrecorded overstates it until you confirm what the counters propose (a day without
  readings bracketing your gains proves nothing), the reinforcement and acquisition rates are not measured gain by
  gain, and a sparse or late EDDN reading makes it lag or pass 100 %.
- The configured lag is 60 minutes. Across a 21-day validation sample, the longest observed delay was 54 minutes.
  Longer delays can overstate the displayed share. Estimated tick erosion may also introduce a discrepancy, up to 17
  points in that sample.
- Rescue hand-ins stay outside the control point estimates. Even a known pickup location does not
  establish which system counter increased.
- The hour your power's Powerplay target changes is to be confirmed (midnight UTC by default); a day split at the wrong hour
  shows as a contradictory proof.
- An interval spanning gains from two game days proves neither day’s status. The deduction uses counters only.
  Comparing sale rates across days remains unimplemented and other players’ activity can obscure the counter
  evidence.
