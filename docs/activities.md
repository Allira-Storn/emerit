# Powerplay 2.0 activities: what pays merits, where, and what Emerit measured

The full catalogue, with conditions, ethos, vulnerabilities, bonuses and penalties, lives in the
`[powerplay.activities]` section of `game_rules.toml` and in the **Rules** screen of the application, which also shows
what your own journals measured for each activity. Each activity's name, with its short form, is a game term
(`src/emerit/data/game_terms.toml`, family `activity`): the English one from Ian Doncaster's reference card and the
“Powerplay 2.0 Activities” thread. The French client labels were checked on 5 October 2026 against 21 of the 22
entries on the local-activities panel. The hostile-agent label remains provisional. The screens use the game terms
selected in Settings › Game profile › Game terms.
Discord messages use the terms for each channel's chosen language. This page summarises it.

The Rules screen lists the initial three-day cooldown for changing powers and the seven-day
cooldown for subsequent changes. Both durations come from
[Frontier's Law & Disorder Update 1, 15 December 2026](https://steamcommunity.com/games/elitedangerous/announcements/detail/672888073616361997).
Check the timer in game. Emerit does not infer a personal deadline from journals or apply
the rule to leaving a power without joining another. Older custom rule files that omit
`powerplay.pledge_cooldown_days` show no estimate.

## Mining sessions language and recorded facts

The Mining sessions screen keeps its four summaries, tables, column help and
notes in the interface and game-term settings captured for the request. Session
endings and loop explanations use that context too. Changing the displayed
words does not change quantities, payments, estimates, time accounting or row
order. Dates remain local, with UTC in cell help; the command-line text retains
its canonical presentation. Full-hold projections remain separate from measured
loops, and missing values remain unknown.

## Two scales

Merits are what you earn; control points are what a system's counter gains: one point per 4.6 merits, event by
event (measured, exact to the unit). Reinforcing your own systems pays fewer merits (−35 %) but the same points per
merit ratio does not apply: Emerit converts with the measured `merits_per_cp` of each activity kind.

## Three kinds of target

- **Acquisition** — in an unoccupied system where your power is present (listed in the arrival's `Powers` or
  `PowerplayConflictProgress`; an unoccupied system where only other powers figure is no acquisition for yours):
  activities earn merits and acquisition points. The measured ratio was 3.998 to 4.03 merits per point. The power
  with the most points at the tick takes the system once it exceeds 120 000 points. The system is **in conflict**
  once at least two powers, including yours, have reached 36 000 points (Ian Doncaster's reference card, read on 2
  October 2026). Ship scans, support missions and market flooding pay in acquisition during conflict. Sales of ore
  mined in a Fortified support have earned merits in the acquisition target. Emerit evaluates the round trip from an
  eligible support, using the guide ranges of 20 LY for Fortified and 30 LY for Stronghold and the measured law
  ⌊0.752 × tonnes × price ÷ 1000⌋ before the squadron advantage. The range limits and payment for ore mined in the
  target itself still need verification. See [merit-rules.md](merit-rules.md).
- **Reinforcement** — in a system of your power: activities add to its reinforcement counter and pay merits with a
  −35 % malus; a system below its floor pays an emergency-defence bonus (+35 %, cumulative, assumed).
- **Undermining** — in another power's system: activities add to its undermining counter and pay merits with a
  +15 % bonus, +25 % more when the system is your power's Powerplay target that day (the crosshair of the game's
  Powerplay map, "⌖" in Emerit).

For acquisition mining, an eligible planetary support can supply the prospecting task
even when the sale target has no known landable bodies. The task keeps the
retained support's address and selected body. Noting or refining the selected
mineral on that body removes the task; it does not erase the known site or
change the target's body count.

## The catalogue, briefly

The Rules screen displays the general conditions of all 22 bundled activities in the interface language. Activity names
follow the game-terms setting. Custom rule descriptions and location notes retain the wording from the loaded file.

Vista Genomics awards the First Logged bonus to the first commander to register an organism with it. The organic
sale recorded in the journal supplies the base value and the bonus. [Frontier’s Odyssey release notes](https://store.steampowered.com/news/posts/?appids=359320&enddate=1621449791&feed=steam_community_announcements).

Mineral sales (measured law: [merit-rules.md](merit-rules.md)), bounty hunting (merits fall at the kill, never on
redemption, one line per faction that rewards the kill: ⌊(1 + squadron advantage) × ⌊reward ÷ R⌋⌋, R = 2 604.5 credits
per merit in acquisition (the law sets it between 2 604.14 and 2 604.60), about 5 008 in ordinary reinforcement, with
exceptions per system and effect that your bounties measured there replace; only in acquisition and reinforcement,
except against Archon Delaine who is vulnerable to it),
Powerplay commodity hauling (a transaction, not a mission), cartographic data sales (a simple law with an integer
rounding that bites on small pages), organic samples (gross proceeds including the Vista Genomics First Logged bonus), holo-screen hacking
(a fixed value per system and a per-minute cadence), Operation mode (a flat fee attached to no system), market
activities (a margin threshold, a 500 cr/t price ceiling under which any resale floods the market whatever the
margin), enemy Power agent kills (the victim's rank sets the estimated merit award), donations, missions, scans
and data links, and more.

Every power favours two activities (its ethos, +50 %) and is vulnerable to two undermining activities (+50 % for the
attacker); the lists are community ones, each measured where possible. The journal announces more merits than it
grants: duplicated `PowerplayMerits` events are recognised by their running total.

The Rules screen gives your median merits per million credits donated for each measured effect and the number
of paid donations behind it. Cartographic awards use the gross value of each system’s data, rounded down for
that system. The reference observations and rates from your own hand-ins appear in separate rows.

Rarity is a dated observation, not a conclusion drawn from profit margin, sale price or merits. Emerit reads
explicit `Rare` values from saved market observations with a matching commodity key, market and timestamp. The EDCD/EDDI catalogue identifies rare commodities across all ports. A positive market capture
already present among the sales reviewed can also identify that good for sales at another port, including
an earlier sale. The details keep each port's own observation and its date. Contrary reports and unreadable
captures stay visible. The quantity, prices and recorded merits still come from the individual sale.

A sale may meet more than one observed condition, so the commercial activity sections can overlap. The sale
reference identifies the same sale across those sections. Aggregates count each sale once and sum its allocated
merits without adding the corresponding payment again. A known allocation of zero is a measurement; a missing
allocation is unknown. If some allocations are missing, the sum of those known is labelled a partial subtotal.
These observations do not establish which condition produced the merits, and they introduce no new rarity formula.
Older observations remain available with their recorded gains, without reconstructing a sale identity, a full
timestamp or rarity evidence from their displayed text.

## Local activity evaluations

Destinations ranks estimates using the best available information. Uncertainty
is explained and reflected in confidence; it does not by itself remove an option.
Mining values a tonne using the available historical basket, otherwise the target
ore's value adjusted by the historical sales ratio, otherwise the target ore's
value alone. The estimate identifies the source and its assumptions. A sale,
plan and loop that contradict the rate cannot form a consistent recommendation.

The Merits and mining facet also shows a received mining estimate when mining
is unchecked, clearly outside the Destinations ranking. It uses the mining
activity's own rate and confidence, independently of another activity's higher
score. A known mining-only rate can remain visible when the complete loop rate
is unknown; it excludes travel and selling. Missing rates remain unknown, and
blocked activities are not presented as usable estimates. This presentation does
not change the selected activities or their calculations.

The What to do facet on the Here screen evaluates rare-goods sales, Powerplay conflict-zone combat and kills
of individual power agents. These are separate activities. Conditions are evaluated even when your journals
contain no personal reference. Missing evidence remains a check to make; a known contradiction prevents a
recommendation for the current context.

Personal references retain their dates, observation counts and limitations. Rare-goods hourly rates use
complete sale-to-sale loops, including travel and waiting. A ship cargo notification without an inventory
preserves the derived cargo and its origin only when its count matches the known contents of the hold.
An unknown or conflicting hold clears that origin. A change to the recorded Powerplay rank does not by
itself split a physical loop; recorded payment conditions and equipment still matter. The detailed tables
identify the rank recorded for the first lot and for each sale.

### Calculate a scenario

Choose the activity's Evaluate button to enter three assumptions. For rare goods, these are the quantity
in tonnes, the assumed reward for the whole lot and the complete loop duration in minutes. For combat,
these are the number of eligible kills, the assumed average reward per kill and the total duration in
minutes. Include the return journey, buying and selling for rare goods, and combat or searching, travel,
waiting, repairs and rearming where relevant.

The result is calculated from those assumptions. It is not a measured reward or a universal game reward
rate. No quantity, reward or duration is supplied by default. An explicit reward of zero is different from
an unknown reward. Leaving the reward blank still allows the calculation to show tonnes or kills per hour.

When the current conditions are incompatible, the detail can still show the hypothetical calculation.
That result is not offered as an hourly recommendation for the current system, and any retained personal
reference remains historical. This calculation does not use nominal weapon DPS or team size as a merit multiplier.

A scenario is held in memory for its system sheet and the current Emerit session. A change to the system,
power, ship, equipment, cargo or received conditions clears it; returning to a previous system does not
restore an earlier scenario. Closing the entry form does not clear an accepted scenario. Closing Emerit does.
Calculating a scenario makes no database write or network request, leaves the ranking unchanged and does not
share personal assumptions.

Stock at the origin, sale eligibility and loaded jump range still need their own evidence. The recorded
maximum jump range does not establish the range with the proposed cargo or guarantee a route. This evaluation
does not plan a multi-stop rare-goods circuit or combine mixed origins, repeated purchases or partial sales
into a new measured loop.

## Weekly quests (assignments)

Outside Operations, classify an unexplained award as a weekly assignment when its pre-squadron value is a multiple
of 100 from 1,000 to 6,000 and exceeds every plausible source ceiling. Ten candidate awards reviewed on 2 October
2026 were compatible with the community range of 1,800–5,600. An unknown capacity can account for the full award. A
later data sale can reclaim a preceding award. Recap lists assignments separately. Their counter effect is unknown.
The limits and source-specific ceilings are configured under `[verification]` in `assignment_*` and
`merit_ceilings`.

Where a total precedes same-second components, check the running total against the next award. Count an identifiable
assignment once and attribute the other components to their original source. Twelve detailed entries were reviewed
on 5 October. `trials.merit_parts` reconciles the total with its components.

## In the followed faction's jurisdiction: the rule follows the victim

No reputation loss appeared across 18 recorded power-agent kills. A separate influence effect is undocumented. Where
a killing is a crime, use the victim and jurisdiction to decide whether the followed faction is involved. For each
activity the `followed_faction` rule identifies the affected owner and gives its source.

- **Commit crimes** is left out of the advice, of the vulnerabilities to exploit and of the effort estimate; it stays
  readable, greyed, with its reason, in the sheet's activity table, and is never retained.
- **Holoscreen hacking** gets the same treatment when the followed faction owns the system's orbital ports (−3
  reputation per screen, measured).
- **Enemy Power agents.** Check the target's affiliation and distinguish agents from security ships. Forecasts prefer
  rewards recorded under the current rules. When a forecast uses older measurements, Emerit identifies the period.
  Historical murder payments remain in the player's records. An ambiguous merit award does not establish a new kill.

### Crime, trade and construction after Law & Disorder

The system sheet distinguishes Un-Policed space and the three criminal security levels. Station services show a
Record Cleaner when a service list records one. A minor faction's government alone does not establish system security.

In Recap, **Crime and smuggling** shows dated observations from the current commander's journals. A later
confirmation, surrender or payoff has its own entry. Statistics describe the interval between samples. A reset begins
a new series. Current ship notoriety and outstanding debts cannot be inferred from those totals. These observations
are local to Recap.

The personal BGS report lists **station purchases** as credits spent at the supplying station, attributed to its
recorded faction when available. **Construction site deliveries** list the tonnage of each commodity handed in at
each depot during the selected period. A receipt also reduces the ship's remaining cargo. A purchase, a subsequent
depot hand-in and a later market sale are three different journal events. None gives a numerical influence change.

For a market sale the action details distinguish stolen cargo, local prohibition and the sale channel. A criminal
faction can accept stolen goods on the open market. When the evidence identifies the owner and channel, the details
explain the expected direction of the BGS effect. A supplying criminal faction is named only for a traceable lot.

The Copperhead uses a medium pad. The Scanner Scrambler and FSD Destabiliser Mine Launcher are distinct from the
Copperhead-exclusive Manifest Scan Neutraliser and Emissions Sink Stabiliser. Loadouts keep earlier Kill Warrant
Scanners in history. The loadout recognises the mine launcher as a weapon. Travel estimates still use the ship's reported mass and range.
The [EDSY equipment catalogue](https://github.com/taleden/EDSY/blob/2e7608446bafd5bee5b96e1cb64f8d2feb91a3a1/eddb.js) records the technical module names.

See [Frontier's Law & Disorder release notes](https://steamcommunity.com/games/elitedangerous/announcements/detail/676265139769446349).

## Nine activities priced in merits per hour

The nine activities with estimates use measured rates or eligible loops. Bounty estimates depend on the effect,
site, credit rate and squadron advantage. A completed mining trip provides no transferable merit rate by itself.
Hauling and flooding estimates include travel.

Measurements of bounty rates, action yields and power-agent awards are stored by system and effect. A sample from
undermining cannot establish a confidence-A rate for acquisition after a system changes hands. Action yield includes
unpaid scans. If one action accounts for over half the group's merits, the estimate uses the median of the paid
actions multiplied by the share of actions that paid.

## Measured mining loops and drones

A mining loop is your sessions up to the sale of their ore (`emerit.mining_loops`, read from the journals once per
table, with the power loops). For each loop Emerit reads:

- **drones**: bought (`BuyDrones`), sold back, synthesised (`Synthesis`: a "Limpet Basic" gives 4 drones for the rules
  file's materials, 10 iron and 10 nickel, written with the game's terms), launched by type (the game's
  "Prospecteur", "Collecteur", others), jettisoned, moved to or from a carrier (a transfer the game writes twice, more
  than the hold holds, leaves no gap), the hold the game reads back (`Cargo` with its inventory), and the gap between
  the predicted and observed hold and the number of limpets consumed per refined tonne. On 2 October 2026, 14 of 17
  syntheses added four limpets immediately. Inventory sometimes updated after a reconnect or registered a larger
  change.
- **reconnections** in the middle of a session (a game load on the spot, within the mining idle window): the time
  lost, the collectors launched in the five minutes before (in flight: Emerit's choice, their lifetime being 5 to 12
  minutes depending on controller class, a community estimate). Compare the observed inventory with the expected
  stock before concluding that a limpet was lost. Resuming at the same site preserves the ring and RES.
- **the time**: back to the ring (or the start of a game session), the drone detour, mining, between sessions, the
  reconnection, the trip to the first docking after the mining, the sale, the price search. Each stop after the mining
  has a role: the main sale (the stop that sold the most); an extra sale stop when it sold what the main station paid
  less or did not buy (its buy order read during the loop), counted with the trip between them; price search
  otherwise, a market visited without selling or a sale the main station paid as much for. Stops before the mining
  (loading the game docked, a mission, buying drones) are not markets visited, and drones bought on the way to the
  ring outside the mining system count only their stop. Price search, reconnection, game-session start and pauses
  beyond the mining idle window are excluded from the estimate. Time on foot at the dock, from `Disembark` through
  `Embark`, is reported separately and excluded within the stop’s bounds. If the game ends during a stop, it ends
  two minutes after the last deal (`[verification] stop_after_deal_seconds`).

A limpet takes one tonne of hold. If consumption d exceeds one limpet per refined tonne, a hold of capacity H
initially full of limpets yields about H/d tonnes without synthesis. Filling H requires ceil((d−1)H/4) basic
syntheses. Across 84 loops through 2 October 2026, median consumption was 0.35 limpets per refined tonne.
`mining_loops.hold_plan` applies the capacity and yield settings from `[mining.drones]`.

These measures feed the estimate of an acquisition loop (below and [merit-rules.md](merit-rules.md)), read first on
the loops of the aimed commodity (the one a loop refined the most): the drones per tonne and your usual syntheses
there bound what a loop refines (else the support's sessions, else the median of your sessions); the trip is the one
measured from that support to that target (to the first docking, the sale with its stops, the return, counted as the
outbound trip until a loop makes it), else estimated from your power loops; the support's throughput and basket come
from sessions targeting the retained commodity. For a laser plan, only sessions with confirmed laser tools supply
the laser rate and cargo mix. A measured basket uses the best eligible buyer for each commodity. Rearm service at
any planned stop lets the player restock limpets while selling. A different buyer with rearm can replace the highest
bidder if the saving in travel outweighs the lost sale value. Otherwise the measured restock detour is added. The
Mining sessions tab on the Recap screen and `emerit trials` show the measured loop and the alternative with an
initial hold full of limpets.

## Historical sales in My measurements

Measurement summaries, mining-session rows, measured-loop comparisons, global
references and visit notes use the sheet's captured interface language. Tools,
commodities and effects use its captured game-term setting. These presentations
retain the recorded counts, rates, order and unknowns; donation numbers keep
their existing decimal commas. Command-line summaries retain their canonical
presentation; the Mining sessions screen has its own captured language context.

The My measurements facet uses the system sheet's captured interface language
for its historical sales table, sale checks and empty-state invitation.
Commodity and acquisition terms follow the captured game-client language.
The eight columns retain their order, dates, quantities, prices, payments and
merits per tonne. Checks use each historical sale's recorded expectations and
origin; this language change introduces no new payment rule or calculation.
For a sale expected to earn zero, the check also identifies a credit donation
completed at the same station when the sale's own payment is uncertain. The
Here screen shows the affected commodity and quantity beside the known earnings
of the other lots sold during that docking.
The other measurement blocks retain their separate owners and formatting
contracts.

## Refinery tasks and missing information

The task list uses the sheet's captured interface language for refinery
instructions, pending checks, verified tips and missing-information gestures.
The refinery task keeps the existing cargo quantities, relative merit threshold
and reference rate. Commodity names follow the captured game-client language;
internal document markers are removed from the task's plain text.

Pending checks keep their existing collection state and on-site gesture. Only
an already queued collection promises an automatic read. Source labels, details
and facts remain as provided by their owners, including legacy text. Missing
information is selected by its document key, with the existing filtering,
grouping and duplicate handling. The original documents remain unchanged.

## Live observations in the task list

The Here screen's existing tasks describe the current visit, prospecting and
mining session, and the last docking where goods were sold in the displayed
system. Their details use the sheet's captured interface language; commodity
and RES names use its captured game-client language. Names and advice already
rendered by their owners stay as received.

Observed facts retain their place even when an activity is unchecked. Unknown
signals, an absence verified during the visit, pending merits and a known zero
payment keep their existing meanings. The last-sale line still groups the
whole docking and distinguishes received merits, pending merits and a payment
that contradicts the retained rule. Ore origins are grouped before their words
are translated. No sale in a different system is presented as a local sale.

Task order, states, quantities, timing, calculations and On the ground links
are unchanged. Folding still keeps the existing task and places the other
detail in its tooltip, preserving its actions and notices. Source details and
local activity evaluations keep their existing presentation.

## Comparing destination activities

The destination activity table in the system sheet compares Activity, Merits/h,
Conf. and Where the figure comes from. Its headings, note, known activity names
and missing-choice suffixes use the sheet's captured interface and game-term
settings. Combined activities name the choices still needed on the
Destinations screen; the table does not change those choices itself.

Ticked activities come first, then known rates and their existing order by
value. A known zero remains distinct from an unknown rate shown as “-”. Details
retain the original calculation's ship context, and stored opaque text stays
as received. The neighbouring personal references and local evaluations keep
their existing cells and presentation. Rates, confidence and ranking rules do
not change.

## Verdict in What to do

For laser mining, the Destinations screen pairs a buyer the ship can reach with an identified, compatible ring.
For platinum, this means a metallic ring. A platinum hotspot recorded there confirms the site. A complete list
of signals from that ring can rule out a platinum hotspot. Emerit checks the other compatible rings before dropping the
route. An incomplete survey, a conflict between ring identities, or a signal located only on the parent body
leaves the hotspot to check on site. A completed mapping scan alone records that the ring was mapped.
With only platinum laser mining selected, a system drops out of Destinations when every compatible ring has a
complete survey ruling out platinum. Selecting another activity can bring the system back for that activity.
For a laser product with no hotspot of its own, such as gold, a recorded mineral hotspot on the compatible
ring suffices. The route uses the measured or estimated abundance of gold for that ring class.
For an acquisition sale, Emerit checks the rings in eligible support systems.
When two rings in the same support system are compatible, Emerit also evaluates a ring with a recorded trip to a
market in the target system. A trip measured from that ring can establish a complete hourly rate even if the other
ring has more hotspots. The measured trip belongs to that ring and buyer. Emerit checks the ship and its tools before using it.

The regular collection job checks promising markets for minerals with a hotspot of their own when the system
has no documented rings or the class of a possible ring is still unknown. A known ring class and a complete
survey can rule out a lead for that mineral. The job prioritises recent station bids by their price relative to
the galactic mean. It can check a promising bid even when the displayed demand is zero or unavailable.
Opened sheets have first call on the existing request allowance. You can open another sheet while Emerit checks
the ships and eligible bids. Before a lookup prompted by a market, including each retry, it checks that an accessible
buyer still has a current bid for a mineral whose ring needs checking. A newly documented ring can qualify its
system for the next ranking.

The system sheet's What to do facet shows the complete Verdict in its captured
interface and game-term settings. Its decision, ring comparison, prospecting
advice and activity details keep the existing priorities, calculations and
received evidence. A measured share, a hotspot and a prior estimate remain
distinct; missing knowledge does not establish that an activity is impossible.
Prospecting advice uses the appropriate singular or plural without changing
the threshold or the number still required.

Commodity and activity names follow the captured game-client language. Stored
reasons and names remain as received, and activity details retain the original
calculation's ship context. The separate live banner and canonical documents
keep their existing wording and behaviour.

## Refinery output still carried

The system sheet distinguishes Refinery remainder, produced while docked, from
Refinery output after a full hold, whose quantity remains approximate. Each
description is capped by the amount of that commodity still carried. Their
advice distinguishes cargo that earns no merits from cargo that can still be
sold for credits.

Ignore lists carried goods below the existing relative merit threshold and
names the retained reference commodity and rate. The inherited label “cannot
be sold here” also covers a non-positive merit rate; it does not independently
prove that no buyer exists. These three facts use the sheet's captured
interface and commodity-term settings, preserving quantities, order, unknown
hold handling and the existing sale plan. Canonical command-line documents
retain their existing defaults. The refinery task uses the same captured
settings in the task list.

## Potential and personal landmarks

In the system sheet, Potential here describes the consulted system's estimated
merits per hour, confidence and system multiplier. A missing score retains its
reason; an unknown value is distinct from a known zero.

Landmarks names the system of your measured reference separately from the
leading row of your Destinations table. The reference keeps the existing
selection by mining rate: showing its full-loop rate first does not select a
new record by full-loop rate. The full loop includes travel and sale; mining
alone measures the mining portion. The local comparison and recorded date keep
their existing meanings. The leading destination follows your table's filter
and order, and a dated disagreement with that table remains qualified.

Cycle and Time use the received cycle totals and durations. Control points
retain their Undermining provenance; they are not inferred from all merits
earned during the cycle. Game-open time includes breaks and is not a measure
of active mining. These facts and landmarks use the sheet's captured interface
and game-term settings without changing their calculations or the canonical
command-line documents.

## Advised mixed hold

On a ring where you prospected (at least 30 intact asteroids read in your sessions there), the system sheet says which
asteroids to keep for the loop that pays the most merits an hour, when a mix pays at least 5 % more than the best
single commodity (`[mining.mixed_hold]`, `emerit.mixed_hold`). It crosses the distribution of your prospected contents
on that ring, the merits a tonne of each commodity pays at its best buyer, the mining time law and the yield of a kept
asteroid for the ring's class, the hold and the loop's trip. An asteroid is kept when what it pays beats what its time
would earn at the rate R, the one that gives the loop the most merits an hour; hence a content threshold for each
commodity, for an asteroid that carries only it: content ≥ R × time of a kept asteroid ÷ (tonnes per point × (merits a
tonne − R × time of a tonne)); an asteroid that carries several is judged on their sum. The mix starts from the best
single commodity and takes the others, best paid first, while the loop gains.

The M3 time model allows 6.7 s per prospect, 106 s per retained asteroid and 2.6 s per tonne. Calibration covered 80
volley sessions with at least ten prospects each and estimated one retained asteroid per 7.5 collector limpets.
Measured time divided by predicted time was 1.01 in icy rings (28 sessions) and 0.80 in metallic rings (52
sessions). Each retained asteroid yielded 1.60 tonnes per point of refined content in icy rings (middle half
1.43–1.75) and 0.84 in metallic rings. Other ring classes lack a measured yield. Confidence is C because the
journals do not identify individual retained asteroids or their position within a hotspot.

## Surface mining with the Rhino

The live ship inventory is reconstructed from dated ship cargo readings and later cargo movements. An empty ship
reading clears the previous inventory; an SRV reading belongs to the vehicle only. Restarting Emerit does not add
old transfers to the current cargo, and a recent inventory is not counted again through older transfers. If no
reliable ship inventory is available, its contents remain unknown until a valid reading arrives.

In *On the ground*, a numbered location can contain several deposits of the same ore. Each deposit keeps its own
coordinates, letter, state and note. Entering an existing location number in a new record offers **Add deposit**;
it does not replace the location or a previous deposit.

Rig range warnings use positions inferred from harvests, so their text states that a rig may still be deployed.
**Rigs recovered** confirms that all rigs from the current sortie have been collected. This local confirmation
survives a restart and hides estimates from earlier harvests; it does not erase harvest history or deposits.
**Undo** restores those estimates until a new harvest starts the estimate again. A recorded position beyond the
maximum range no longer produces a return instruction.

The Rhino (update 4.4.1.0, `mev_rhino` in the journals) mines on the ground: its rigs are set on the deposits of a
planetary mining location, each extracts a lot of chunks and folds; driving over a folded rig collects it, and the
Rhino's refinery turns the chunks into tonnes (one `MiningRefined` each) in the vehicle's own 72 t hold. The journal
writes neither the setting nor the folding of a rig: it writes the vehicle's launch (`LaunchSRV`), every refined
tonne, the cargo transfers with the ship (`CargoTransfer`) and the return aboard (`DockSRV`). So Emerit reads
(`[mining.rhino]`):

- **a sortie** of the Rhino is a planetary mining session, from its launch to its return aboard, on the body the ship
  came down to (a supercruise exit on a planet, an approach, a position at load), the drive to the deposits and back
  included;
- **a harvest** is a burst of refined tonnes (less than 10 s apart); from 8 t it counts one rig cycle (11 and 12 t
  measured, 12 chunks at most a cycle since 4.4.1.1; 1 to 3 t are chunks picked up afterwards);
- **the rigs** are read from the pace of the full harvests: a rig relieved in time comes back every 5.9 minutes
  (measured), N rigs relieved in turn give a harvest every 5.9 ÷ N minutes on average, whether they are relieved
  one by one or in a burst; a gap longer than a rig cycle is a pause (a depleted deposit, a detour, rigs moved) and is
  set aside. Use the mean interval between full harvests after excluding pauses. The median can underestimate the
  spacing when several rigs are harvested in a burst.
- **a sortie in three times**: the installation, from the launch to the first tonne (driving to the deposits, setting
  the rigs, their first cycle), the work, from the first to the last tonne (the transfers to the ship included), and
  the return aboard;
- **A trial** with fewer than three full harvests contributes its tonnes and proceeds to the recap. It provides no
  working-rate estimate.

If you log back in on the same body in the Rhino, Emerit can reconnect your measured mining segments to the
original launch. An inventory of the ship can read zero while the ore is still in the Rhino. A later transfer
or return aboard moves that ore to the ship. If the journal starts in the vehicle, *Here* shows its load as
`?/72 t` until it receives the vehicle inventory.

In the Destinations screen, *Why this figure* explains which placement the rate uses. The same figures
appear under the mining activity in the system sheet’s local rules. A measured placement shows its rig
count. If the mineral is known but placement is unmeasured, both ends of the estimated range use the
same sale and ship. A throughput equivalent to 2.5 rigs sets the ranking. If only the geology suggests
the mineral, the ranking uses the low scenario. A measured throughput per rig appears alongside the
total when it accounts for the rate applied to this placement.

Rhino sorties have their own throughput. They use neither the asteroid fragments advantage nor a hotspot or limpets.
The sheet shows the observed rig count and the rate per rig. An extrapolation up to six rigs assumes timely
collection and deposits that last. With six rigs a harvest becomes available roughly every minute. A `toship`
transfer preserves merit eligibility for cargo already in the Rhino. When the transfer empties a full hold, ore
released by the refinery in that same second can be unpaid. For acquisition, the engine compares buyers in the
target with both ground deposits and compatible rings in each support. Ground and asteroid options are priced
separately. The Rules screen lists both options for mined resources. A support system can
provide a surface site even when it has no rings. The Rhino loop requires no limpet restock.

**A Rhino loop at the size of the ship's hold** (6 October 2026). The working rate of a Rhino loop is the rig count
for the selected mineral and body multiplied by the rate of one rig at work over your sorties (the theoretical ceiling of a rig relieved in
time is 12 t every 5.9 minutes, about 122 t/h). The loop then counts your mining hold at that rate, plus, once per
loop, the installation and the return aboard of a sortie and the trip to the sale, the sale and the way back to the
body, measured on your loops there (otherwise the median of your Rhino loops elsewhere). A large hold spreads the fixed
part of the loop across more tonnes. Use the configured mining hold when present and otherwise the last mining hold
according to the selected profile. The upper throughput assumes that every rig can be collected on time and the
deposit lasts. A depleted deposit requires repositioning.

**An ore seen or supposed on a body.** The type of a landable body says which ores it may hold (`[mining.planetary]`,
the list of surface hotspots by body type), not which ones a given body holds: its mining locations vary in commodity
weighting, and nothing in the journals, EDDN or Spansh says the minerals of a location (only their number). So an ore
is *seen* on a body when your Rhino sorties refined it there, or when you noted it in the *On the ground* facet (at one of
its locations, with the Rhino's scanner, or by qualifying a screenshot). Positioned harvests show how many rigs worked
on that mineral at the same time. The score uses the highest observed count at one available site on the selected body.
When only whole-sortie timing is available, the calculation uses tonnes and rig-hours from the same measured sorties.
For a mineral recorded on the body with no observed placement, Destinations ranks the trip at 2.5 times the rate of
one rig, with confidence C. The one-rig and three-rig scenarios keep the same ship, hold, mineral, buyer and travel
time. Each scenario recalculates how long the hold takes to fill. A route with no usable measurement per rig can
still show its placement assumptions. Where only the geology supports the mineral's presence, the ranking uses
one rig until you find the mineral. The other scenario is conditional on that discovery.

The endpoints are planning scenarios. A surveyed deposit can accommodate more rigs. On four locations of one moon,
CMDR Dunn Actual mapped 165 deposits. Grouping them by location and mineral, the best estimated placement was
three rigs or fewer in 16 of 21 groups. The author distinguishes modeled capacity, rigs deployed and capacity
tested on the ground. [Field guide, Appendix A](https://sites.google.com/view/elite-rhino-mining-guide/appendix-a-hip-39418-5-b-pml-maps)

**The ground survey, from the body to the deposit**. The game writes how many mining locations
a body has, together with the body and numbered location targeted from the ship. The synthetic token
`$SAA_Unknown_Signal:#type=$PlanetaryMiningLocation_Name;:#index={index};` illustrates the `Status.json` field. A
deposit targeted from the Rhino has no corresponding event. Each harvest and F10 screenshot records a position.
Emerit keeps the last location targeted from the ship (meta `ground:last_target`). A sortie launched on the same
body within the hour
(`[mining.rhino] sortie_target_minutes`) carries its number, its harvests go to that location within the range of the rigs from it (`rig_range_m`, 4.5 km: a
second deposit a few kilometres away included; beyond, the rule of 500 m, then a location to number), and its first harvest creates the location when it is missing
(“auto”, at the observed position). Group harvests within 150 m of a deposit centre (`deposit_radius_m`). Each
deposit keeps its first available letter. Rig positions more than 30 m apart are distinct. More than six positions
indicate a move, attributed to the rig idle longest.
After a reconnect, a journal login identifying the mining vehicle and a position in that vehicle on the same
body and system can continue a numbered sortie. The survey and mineral search use the same active intervals.
If a screenshot and a return aboard share a timestamp, their order in the journal determines the screenshot's
location. A confirmed login in the Rhino without an observed launch allows a new capture to be qualified
without a location number. A service interruption separates the samples used to infer how many rigs worked
simultaneously.

A screenshot taken on a body during a sortie is the GPS point of a deposit: far from any known deposit it adds a
deposit to qualify (choose its ore), under the location of your sortie, else the nearest noted location within 500 m,
else a location to number; within 150 m of a deposit, Emerit offers to update it (a noted deposit takes the
screenshot's position; a deposit of your harvests, already precise, is "the same"). The *On the ground* facet says,
for each body, its locations, the ores seen and those its type admits; a location's row unfolds on its deposits, the
screenshots to qualify stay on top in the warning colour; "+ Deposit" prepares an entry (the ore list offers the
ores seen on the body first, then those its type admits). An ore harvested, noted with the scanner or qualified from a
screenshot is seen on the body: the score counts your rigs. In the Rhino, during a sortie, the facet, the
guidance bar and the *Here* banner say the distance to your farthest rig (the ones your harvests of the sortie
located: the game writes nothing when you set one down, nor when you collect it). Each level has its own words, the
colour reinforces the instruction. Beyond 3.5 km the warning gives the distance to the rig and the 4.5 km limit.
Beyond 4.2 km the warning asks the player to head back. A rig self-destructs beyond 4.5 km from the Rhino. These
distances are defined by `rig_range_m`, `rig_warn_m` and `rig_alert_m`.

**Deposit letters, location and ore**. The letters of the deposits never change: your harvests get theirs
at their first harvest, a noted deposit when you save it, a screenshot when you qualify it; the database keeps every
letter given (`ground_letters`, schema 48) and never gives the letter of a removed deposit again; two deposits that
become one keep the oldest letter; the deposits to number of a body share one set of letters, so "Deposit B" names only
one; a deposit of your harvests joins a noted deposit only of the same ore. With no row selected, "+ Deposit" puts a deposit where a
screenshot taken at the same point would go (the location of your numbered sortie within the range of your rigs,
else the nearest noted location within 500 m, else a location to number), and its tooltip says why; a noted location
without a position takes the one of the first harvest of its sortie. The body header lists the ores seen and the
possible ones from the most to the least valuable at the galactic average price (the markets' `commodity_means`, else
the measured table of state prices), their prices in the tooltip; the ore list of the form stays alphabetical. The
mini compass, open with a guidance during a sortie, also says the distance to your farthest rig, in the colours of
the guidance bar, and never opens by itself. The tooltip of the rig range says since when the farthest rig was not
harvested: the game writes nothing when you collect a rig, so its age lets you judge whether the alert still holds.

**Opening a ground task**. The planetary prospecting task on the *Here* screen has an
*On the ground* link. It opens the body named by that task, even when the task is grouped under an ore-presence
check. For acquisition, the destination is the mining support system, whose full name is visible beside the link,
rather than the system where the ore will be sold. Missing addresses have an explanation instead of an active link.
The keyboard reveals the link before it can be followed, including in a short task pane.

The link opens the current sheet when its system matches, otherwise a consulted sheet with normal Back navigation.
That context and its recalculations read local data without requesting enrichment. A known system can show its
ground observations without an evaluated candidate; a requested body missing from those observations is explained
without creating a body or claiming a failed read. Opening the link saves no survey, adds no route point and starts
no guidance. Existing entry drafts, read errors and write acknowledgements retain their own contexts.

**Current cargo and mining sessions**. The Here screen's hold line owns the ship's
current inventory, the Rhino's current cargo and tonnes jettisoned during its active sortie. The mining session
keeps its production, duration, rate and refined ores. Once a session closes, its losses remain with that session;
they do not become the losses of a later sortie. A new sortie has no inferred rigs or full-hold time until its
own harvests provide evidence. Known Rhino cargo remains visible when the ship's inventory or system evaluation
is unavailable; an unknown cargo total never produces a gauge. The session's local ground access keeps
its historical body independently of the current vehicle.

**Opening session and rig observations**. A Rhino mining session also offers an
*On the ground* link to its observed body. A closed session retains its historical body even during a later
sortie elsewhere. The nearest-location link still starts guidance and shows its own full body beside it;
these are two separate actions within the same task, with unchanged tonnes and counts.

The rig-range line offers the same local consultation when the mining vehicle, sortie, current visit and
shown system agree, and the position body does not contradict a known sortie body. The in-game target supplies
no position identity. Missing or contradictory identities show an unavailable reason; no range is fabricated
to host a link. Existing warnings, position age, recovery and undo remain intact. The link retains native
keyboard focus across unchanged timer updates and follows the identity rendered before the click.

**Ground entry acknowledgements**. Coordinate errors appear once below the field;
locations may have no coordinates, while a physical deposit requires a point. Number and ore refusals stay
beside their controls and focus the field to correct. A save acknowledgement belongs to its original system,
body, object and draft. An unchanged draft clears only after its own write succeeds; edited or newly created
drafts remain intact, even when their values match the old entry. Pending writes and failures remain available
in memory for the application session. Other successes do not remove a failure. A folded entry shows a counted
result marker and opens its saved results only on explicit access. Row changes and deletions report above the
table without opening unrelated fields.
Survey loading has its own state. A failed read keeps any older survey from the same system and labels it
out of date; results from a previous system or request cannot replace the current one. **Retry loading** reads
the local database without sending a network request or repeating a write. A committed change remains saved
if its follow-up read fails. The affected Depleted checkbox waits for a successful read to confirm its display,
while a different entry remains available. The existing health indicator reports global write failure and
opens the technical log on the Collection screen; raw exception text is kept out of these local results and
the indicator. Results and survey details scroll in the existing bounded areas, preserving the entry footer.

**Ground observation provenance**. Body tabs distinguish numbered locations recorded
from locations reported by the body's signals. An unknown reported total is not shown as zero coverage;
recorded location numbers outside the reported range remain valid. **Other bodies** counts only the choices
currently offered. The summary shows three possible ores and counts the rest; its local link expands and
collapses the list with mouse or keyboard access, without changing an entry, observation, route or price.
The expanded detail scrolls locally when space is limited, keeping the entry buttons visible; keyboard focus
reveals the link even when a list of excluded markets follows it.
Manual deposit entries say entered. The position line identifies your in-game target and describes a surface
vehicle generically when the reading does not identify its model. An unread position does not imply a missing
file. Imported Spansh data are known observations, not a promise of a new request or complete coverage.
Presence details distinguish ores recorded on a body from tonnes refined there and from theoretical
possibilities. Both recorded and refined evidence remain visible even without a compatible body class;
an observation of a depleted deposit still proves historical presence, not current availability or measured yield.
These display changes do not alter scoring rules or create mining options. A body absent from the supplied
evidence remains an upstream limitation.

**Go to coordinates**. Open the dialog from **Actions** in the context bar, **Ctrl+G**,
or the route popup. It uses the visible *On the ground* body's system first, otherwise the known live system,
and keeps that context until closed. Choose a landable body from the editable list or enter its full name;
capitalisation and surrounding spaces do not prevent a unique known body from being recognised. Ambiguous names
require a choice from the list, and bodies explicitly recorded as non-landable are refused.
**Go there** is the only default button: Enter starts guidance once and closes the dialog. **Add to route** adds the
point without closing or clearing the form, and repeated additions do not duplicate it. Close and Esc make no
further changes to the route; points already added remain. **My position** only fills coordinates from a
compatible reading on the chosen body. Older readings show their age beside the coordinate field; that age
updates while the dialog is open without replacing the entered point or an addition's result.
Unknown bodies are allowed, with a visible explanation: the point keeps its full name and coordinates but no
inferred system or radius. Guidance can resume from a reading on that full body name. Known system contradictions,
positions from an earlier system visit, invalid coordinates and non-positive or non-finite radii cannot produce
distances or automatic arrivals. The age of an old reading remains visible.

**Ground survey columns**. The *On the ground* table uses the common column menu and sizing
while keeping locations and their deposits together when sorted. **Columns** is available above the table and
from a header's context menu; each of the eleven headers has help. Location number, ore/deposit identity and the
two guidance actions stay visible. Optional columns with no values on the selected body hide by default;
folded deposits still count as data, and an unticked Depleted checkbox is not empty. Old position readings
retain their muted distances and directions. A column explicitly shown stays visible when empty, and one
explicitly hidden stays hidden when values arrive. These choices use `ui:table_columns:ground`, shared across
bodies and systems, independent of route visibility, and keep the same keys in both interface languages.
**Default columns** restores visibility choices. Widths adjusted by dragging a header survive refreshes for
the lifetime of that table. Only ore text and notes shrink automatically; coordinates, numbers, ages and
multi-line range distances remain complete. Narrow tables can scroll horizontally; truncated text remains
available in its tooltip. Column choices do not change observations, routes, ore calculations or entry drafts.

**F10 screenshots recognised from harvests**. In the ground survey, a screenshot is linked
automatically when exactly one deposit lies within the configured deposit radius (currently 150 m) in the same
location group on the same body, and its harvests with known positions all identify a single known ore. The screenshot row
shows that ore and the linked deposit's letter instead of asking you to identify it. F10 can precede or follow
the harvests; existing observations are recognised when the survey next reads them.

The screenshot remains an observation with its own coordinates, timestamp, note and state. Its source record is
kept, and the link can disappear if the evidence becomes ambiguous. It adds no physical deposit, letter, rigs
or harvested tonnes. A noted deposit with matching harvests can also receive this link; its position, note and
Depleted state do not change. Moving that deposit to the screenshot's position still requires Update.

Several nearby deposits, mixed or unknown ores, missing usable positions or radius, and a noted deposit without
harvests retain the manual proposal or identification form. Opening an entry prefills the ore from an unambiguous match,
or from the location's sole known ore. Refreshes never replace edited fields, and prefilling never saves them.
Add separately disables automatic matching for that screenshot, including after restarting or saving it as a
separate deposit. Allow matching reverses that choice while the screenshot is still unidentified in storage.
Only these explicit choices write the matching preference; computing or showing the link never writes it.

**Contextual entry**. The ground entry section opens when you edit a row, choose a suggested
number, add a deposit, or use My position. In the Rhino on the selected body, it opens automatically unless you
have collapsed it. Edit, + Deposit and New remain available above the fields. + Deposit uses the selected row's
location first; with no selection, it uses the same position and assignment as a screenshot taken in the Rhino.
The entry title names that location or says it needs a number. My position fills in coordinates and, for a new
location without a number, its in-game target number or the first available number. Save records the entry.

Draft entries are kept separately for each system and body in memory while the application remains open.
Navigation restores the raw fields, selected ores, note and edit mode, without writing them to the database.
Replacing unsaved edits asks for confirmation; selecting another suggested number in a new location entry keeps
the other fields. Save them before closing the application: drafts do not survive a restart. A delayed write can
clear only the unchanged entry that requested it, including a suspended entry. Failures preserve its fields.
An object deleted elsewhere, or a parent that no longer exists, is rejected inside the write transaction.

The section's count shows its selected ores, and “unsaved” marks edited fields. Fields and embedded route controls
scroll within bounded areas; the note and Save stay outside those scroll areas. At medium widths, tasks sit above
the ground survey when its route is open, giving the two distance lines more room. The ore checkboxes, manual
numbers, individual Depleted states, screenshot proposals and harvest history retain their existing behaviour.

If a screenshot entry is already open when nearby harvests arrive, its matching proposal updates without
reloading edited fields. An explicit Add separately choice survives refreshes and navigation within the session.
Ambiguous proposals still require confirmation; a unique match is recognised as described above.

**Position freshness and range**. A position reading older than 60 seconds is labelled
“Position last read …” in the survey, guidance bar and mini compass. Distances and directions based on that reading
are muted; an unchanged file still ages on the next visible tick. Old readings never trigger automatic arrival or
an instruction to return to a rig. A fresh reading restores the usual guidance. The survey puts proximity before
coordinates and labels the player's direction “your heading”, separate from the heading to follow.

An out-of-range row shows two distances: from the player to the destination, then from that destination to the
farthest inferred rig position. Without rig positions inferred from harvests, its range estimate explicitly uses
the player's recorded position instead. Rig presence remains uncertain: the game does not report rig recovery.
The *Here* banner owns the full range message, including in an unevaluated system; the survey retains
*Rigs recovered* and *Undo*, and the guidance bar and mini compass retain their short range message.
These estimates use existing local readings and
make no additional network requests.

**Ore selection and numbered drafts**. When the body has a reported location count, the
survey offers numbered rows to fill in. These are suggestions, not discovered deposits: they have no invented
coordinates or ores and create no records until saved. Observed and possible ores are directly selectable with
checkboxes; other ores and custom names remain available. A location can list several ores, while each physical
deposit contains only one ore type. Its *Depleted* checkbox changes that deposit alone and preserves its position,
note, letter and harvests. Another deposit of the same ore can still share its location number. The form keeps its
draft until the save succeeds; a failed write leaves the entered details available to correct or retry.

**The form, filled in**. Every landable body of the system the
database knows can be chosen in the facet without waiting for its locations: the body you are on has its tab at once,
and "Other bodies ▾" opens any other one. The ore list of the form offers the ores seen on the body, then those its
type admits, then the others, each group led by its best potential: the best selling price in the system, the one the
*Markets* facet retains (a fresh bid at an open fixed station where your ship can land), shown with its price and station,
then the galactic average for the ores no station of the
system buys; the body header ranks its possible ores the same way, the first three with their price. A
location's folded row names the ores of all its deposits and how many deposits it has ("Iridium · 2 deposits"), and a
deposit you add or qualify unfolds its row and is chosen there. A probed or scanned body redoes the facet of its system
when its readings change. Each deposit is shown in its own row.

**Active rigs per deposit.** Emerit uses the highest number of rigs observed working simultaneously on that deposit
across the player’s sorties. A rig that was never harvested leaves no trace. The row gives the count beside the ore,
harvests and tonnes. Its tooltip dates the observation and says whether six rigs worked there or the count is a
lower bound. The folded location lists per-deposit counts when multiple deposits have observations.

**Docking the Rhino with a full ship.** The Rhino can dock with only the cargo the ship can still accept
(`[mining.rhino] dock_fits_ship_hold`). When the ship is full, jettisoning the excess lets the Rhino come aboard.
Emerit records when the combined cargo of ship and Rhino reaches what the ship's hold
can take, and counts apart the ore a session refined and then jettisoned (`EjectCargo`; during a sortie it leaves the
Rhino's hold, never the ship's, and a jettison from a full Rhino hold opens its refinery's wait like a transfer). The
loops table gives the tonnes jettisoned and redoes a Rhino loop stopped at that moment: the same sale and merits,
without the mining beyond. During a sortie the game writes only the Rhino's hold; *Here* keeps the ship's, filled by
the transfers, shows the Rhino's next to it, and its banner warns when the room left aboard is no more than what your
rigs set down will return (collect them without setting them again), when the Rhino's hold is full (transfer: what its
refinery returns afterwards pays nothing) and when the ship is full with what the Rhino carries (head back: what it
still harvests will be jettisoned). Each warning gives its instruction first, after a short finding ("2 rigs set
down: collect them without setting them again, then head back to sell; …"), on two lines at most, and leaves the
tonnes to the hold line beside it (the ship, "Rhino 60/72 t", the tonnes jettisoned): on half a screen, the end of a
single truncated line could hide the instruction. The comparison uses the time when the full hold could first have
left for market and counts the tonnes actually sold.

## Power loops: hauling Powerplay commodities and flooding the market

Both are priced on a loop: dock at a system of your power, load, fly to the target, deliver or sell, come back. Three
lines come out for a target, never ticked by default but always shown in the activity table:

- **Transport Powerplay commodities** — units per hour × the value of a unit. Units per hour are the smaller of two
  quotas an hour and your hold × loops per hour. The value of a unit is measured on your deliveries in that system for
  the target's current effect, else on your deliveries for the same effect, else on your deliveries of another effect
  normalised for the effect and the squadron advantage (confidence C). The final fallback is the community rate of
  six merits per unit after the November 2024 increase. Both fallbacks apply the target effect and your squadron
  advantage. Emerit adjusts each comparable delivery for the undermining penalties in its system, using the same
  evidence as the mining score, then applies the target's penalties. An unmeasured penalty at either end gives
  confidence C.
  Like the other activities counted per action, a measure needs three deliveries, whatever their size. Two deliveries at
  the same rate agree within one merit (the game floors merits): one that does not carries something else, an assignment
  reward paid in the same second, and is left out. The quota is the largest number of units you collected in a sliding
  half-hour at your rank or in the tier below, without the extra lot a rank-up gives back (it comes once, not every
  half-hour, and the line says so). Without a personal quota, Emerit uses the rule table, which starts at 15 units
  and gives 250 at rank 100. The high-rank observations support increases of 15 every six ranks. For undermining,
  the origin is a Stronghold of your power. For reinforcement it is another Stronghold. For acquisition it is a
  Fortified or Stronghold support within range. Emerit prefers a measured origin for that target, followed by the
  nearest eligible system.
  A custom collection window changes the hourly limit to the rank quota multiplied by 60 and divided by the
  window in minutes. The Rules screen shows that limit alongside your measured or configured quota.
- **Flood the market** — Emerit compares measured routes and nearby systems of your power. It ranks each
  available purchase and sale by the tonnes you can load, the destination's sale price and the time for the
  round trip. Known stock can limit the load. A more distant supplier can therefore give the best hourly rate.
  Merits per tonne follow the measured law 1.8635 × (1 − price ÷ 500) in undermining, refitted on your
  resales here (three at least), else on your resales for the same effect, taken without the vulnerability of the
  power they were made against and without the penalties of their system, and given the target's; the rules-file law,
  calibrated without a squadron advantage, also takes the target’s penalties. The measured baseline is adjusted to
  the target’s vulnerability, the pledged power’s ethos and the player’s current squadron advantage. The purchase
  cost is displayed separately. Market flooding earns acquisition merits in systems in conflict. A resale in
  undermining gets its expected merits like an ore sale
  (the law, the vulnerability and penalties of the system, your squadron advantage): the *Last sale* line of the Here
  screen says them while they are due, and the Rules screen compares each resale with them.
- **Reports + cheap goods** — the combined loop: the hold fills with Powerplay commodities up to the quota, the rest
  with cheap goods bought at the same origin. It counts when both activities are ticked.

Use the ship of the last Powerplay delivery and the hold of its last `Loadout`. Without a delivery, use the current
ship if it has cargo capacity, then the last known ship with a hold. The line explains which ship was selected and
why. The loop is measured on your dockings between that origin and that target; a one-way trip you never flew back
(loaded at the origin, delivered or sold in the target, then the game quit or another system) counts as the route
measured on one side, from your last collection or purchase at the origin to the docking in the target, the return
taken as equal (confidence B). Elsewhere, travel uses route distance and measured jump and stop times. The ship’s
laden range comes from the longest outbound jump actually flown after loading at the origin. With no such evidence,
the fallback is the shortest observed laden range among the other ships (confidence C). The Rules screen identifies
one-way measurements separately from complete loops. Confidence is A when the value and the loop are measured in the
target, B when the value is measured
elsewhere for the same effect or the loop on one side, C with a rules-file value, an estimated loop or a community quota
that binds. A hostile stronghold carrier cancels all three;
in acquisition, transport is cancelled when no Fortified or Stronghold of your power is within support range.
Every game value lives in `game_rules.toml` with its source and date: `[powerplay.loops]` for the loops, plus the
effect bonuses, the flooding law of `[verification]`, the support range and the conflict threshold.

Checks on 26–27 September 2026 distinguished an extra rank-up collection from the repeating half-hour allowance.
Only the repeating allowance belongs in sustained throughput.

## The markets of a system

The table's *Location* column names the body the selected buying or selling station is on or orbiting. *All* shows
separate buyer and seller locations, which may differ. The same information appears in market tooltips;
“Not recorded” means the local sources do not provide the body. This display uses the data already loaded and
does not request another collection.

Column headings and the Columns menu distinguish local facts from *Demand elsewhere*, *Stock elsewhere*
and *Age elsewhere*. In All, *Sale gap* and *Purchase gap* identify the two comparisons. The titles use the
existing column keys; saved choices, numerical values, sorting and calculations are unchanged.

The copy symbol beside an offer elsewhere copies its full system name. Enter or double-click outside the symbol
opens that system's Markets facet. In All, *Sell elsewhere* and *Sale gap* target the sale offer; *Buy elsewhere*
and *Purchase gap* target the purchase offer. From other cells, one offer opens directly and two offers give you
a Sell/Buy choice. A missing offer on an explicit side opens nothing. The row menu is also available through
the Menu key or Shift+F10. Ctrl+C keeps its existing priority: the sale offer, then the purchase offer in All,
or the commodity name if there is no offer. A column too narrow for the copy symbol keeps the keyboard and menu
actions; copying does not change your market selection or start guidance.

*Merits and mining* keeps the evaluated sale, merits per tonne and the reasons for that choice, including
limpet resupply when a station offering a lower price is retained. Its compact table keeps the commodity, merits,
presence and method. A link opens *Markets* in the same sheet and selling system; the evaluated price may
differ from the recorded quotes shown there. Command-line sheets keep their full buyer and station lists.

The *Stations…* command in the existing Markets summary opens a local, non-modal detail window. It preserves
the sheet's station facts, including economy, faction, dated BGS states and stations without quotes, with
the existing limit of eight stations and exclusion of carriers. The summary still counts recorded markets,
not stations. The detail is selectable, copyable and scrollable, keeps the contents received at opening,
and closes when the sheet's context changes. If station details have not been received, the historical
summary stays passive and the sale facet retains its station block. Unknown details never imply no stations.

The *Markets* facet of a system's sheet reads your database
alone: your dockings (`Market.json`), EDDN, the Ardent and Spansh collections; it never sends a request. On top, the
system's markets: the fresh ones first, from the star outwards (name, pad, distance to the star, age of the last
reading), the others folded ("▸ 11 others": an old reading, older than `market_max_age_hours`, 30 days by default, in
grey; a pad too small for the selected size, or a market closed by the station's state, damaged, under repairs or under
attack, in pale grey); carriers (players', squadrons', stronghold) apart and hidden until you tick *Fleet carriers*: they
move, and a sale there pays no merit. Below, the common table, one row per commodity: *Sell* (what the stations here
buy, and your hold), *Buy* (what they have in stock), *All*. A positive selling price at a fixed station lets you sell
your whole load there, including when reported demand is zero. Check the price offered for your cargo when you dock.
The Destinations score details and the mining activity in the system sheet show the extraction site
and the buyer of the target mineral. A quote estimated from a comparison station gives both observation
dates. A price adjusted for a faction state gives the date of that state. For an estimate based on a
historical cargo mix, the merits per tonne apply to the mix. When a historical sales ratio was used, the
rate shows that ratio. A missing link between the rate and a particular sale leaves the rate visible.

For an asteroid mining rate with a recorded loadout, the score details identify the number, type and
size of mining tools and the measured ship models. A proposed loadout can use a measurement from another
hull with the same tools. The system sheet shows the basis for each compared ship.

The local mining rules in the system sheet also show how the origin of the ore affects mining merits.
The figures cover your mineral sales to stations in the displayed system. Refinery output after a full
hold is approximate. For ore taken back from a fleet carrier, the figure is the combined size of flagged
lots. The recent sales below give each lot’s recorded award and the expectation at the time of sale.
When no award could be matched, the lot is marked accordingly, including donations at the same time.

For goods bought for resale, selling large quantities at zero demand can hurt the station owner's influence.
The community guide attributes influence from delivering mined ore for a mission to the mission itself and reports
no trade influence from a direct sale of ore you mined. [Trading](https://sinc.science/bgsguide.pdf#page=48)
and [mining](https://sinc.science/bgsguide.pdf#page=50) in the *Complete BGS Guide 2025*.
Purchases require available stock. The price retained here is the best among fresh readings at the
stations compatible with the selected pad (an unknown pad passes here for on-site verification): the highest
bidder for a sale, the cheapest for a purchase; with no fresh reading, the latest one, in grey and said "old", never
shown as current. **Sell here (observed price)** gives the price read at the selected buyer. **Estimated sale price**
shows a different estimate for that buyer when a later change in its owner's state supports it or a comparable
market has a newer quote. A docking can identify just one active state. When its effect on the price is uncertain,
the ranking uses the last confirmed bid. Its age remains visible. Hover over an estimate for its basis and dates. In *Merits and mining*
and the mining rate details in *Destinations*, a state-based estimate explains that the sale price and resulting
merits depend on that state continuing. The tooltip on the observed price lists the station bids. The table also
shows the cargo in your hold and the galactic average reported by the game (`commodity_means`).

The pad control follows the global setting by default, or selects S, M, L or all pads for this panel.
The global setting does not identify a ship; a local choice does not change that setting. A change of system
returns the panel to the global choice. Locally, an unknown station pad stays visible for on-site verification;
nearby comparisons exclude unknown pads. Nearby results and retained readings are associated with the chosen pad
and invalidated when their observed context changes.

Markets distinguishes reading local data from calculating Elsewhere.
Sell and All list commodities by **Sell here (observed price)**, highest local bid first. Commodities
without a local bid follow the priced rows. Buy opens with the newest purchase quote first.
Each local price has its observation age beside it. Click a header to change the order.
Each view keeps its chosen sort during the session. In All, the optional retained-age
column uses the sale date, or the purchase date when there is no sale quote. Undated
quotes come last when sorting by age in either direction.

The commodity scope offers All commodities, Ores and Potential ores here. The
last option keeps existing rows supported by the consulted system's observed
sites and mining rules, across all methods. It neither creates quotes nor
guarantees presence or yield. Coverage stays partial; unclassified ores remain
available through Ores. A depleted deposit does not imply an empty planet.
Local mining facts share the market read snapshot and existing cache fences.

A first quote from a fixed station can establish a bid for a tracked commodity with both demand and stock at
zero. Markets uses the station's selling price from normal local captures and community collections. It keeps an
undated price visible with its age marked unknown. A Spansh dump carrying a new station date can still contain
an undated price. A dated prohibition takes precedence over that price until a newer market reading establishes
that the station buys the commodity again.

A failed read says “Could not read market data”; a failed calculation says “Elsewhere calculation failed”.
Both can remain visible together, and changing filters, sorting or updating reading ages does not clear them.
Each successful operation clears only its own error. Previously received data remains available when it belongs
to the same system; switching systems clears the old system's data before reading the new one. Delayed results
from an older visit or calculation are ignored. When an Elsewhere calculation fails, its help gives the requested
radius and, if an older result remains displayed, that result's actual radius and calculation age. *Recompute*
retries the local Elsewhere calculation when available; returning to Markets reads local data again.
Technical details stay in the technical log on the Collection screen.

Showing fleet carriers changes the visible quotes, while *Sell here* selects eligible fixed stations only. The same fixed sale, price and reading age remain selected with the box
checked or unchecked. A fresh carrier quote never replaces an old station reading. An eligible fixed station's bid
remains available beside any visible carrier orders, including at zero demand. A visible carrier with stock can supply
the selected purchase in *Buy here*.
If only carriers buy a commodity, its row remains in Sell and All with “Carriers only”, without a selected sale,
buyer location, demand, sale age, comparison or cargo value. Its quotes remain available on the commodity even
when empty price columns hide automatically or the buyer column is hidden manually. A sale tooltip puts the
actual selected station first; a tooltip without a selected quote says so. Carrier names are marked in the market
list at the top and in quote details. The checkbox recomposes local data without requesting a collection or another search
elsewhere; the best price in the *On the ground* facet and offers elsewhere retain their existing carrier exclusions.

The market buttons select which local quotes the table uses. Each eligible market, including a displayed carrier,
has an outlined button with a tick when selected. The tick means its quotes are included,
not that it is the buyer selected for *Sell here*. A click excludes it, struck through with a dashed outline, and its quotes no longer
count here; a second click takes it back, and "Take back the n excluded markets" restores them all. The choice is kept
per system (the meta `ui:markets_excluded`). Once saved, it also applies to the ore prices on *On the ground*,
the Here screen's selling plan and verdict, and market-dependent scores in Destinations. A restriction count
appears beside local estimates, with the excluded markets' full names in their details. Until a new local ranking
uses the saved choice, its older figures are labelled as calculated before that choice, and Better elsewhere waits
for the matching ranking. Past sales and measured calibration remain unchanged. The Markets facet's best price
elsewhere remains independent. A failed save keeps the previously saved choice; a saved choice followed by a failed
read offers a local reread without saving again or requesting community data.
A market with a pad too small for the selected size or whose market is closed
never counts: it is a plain name, not a button, with its reason ("· pad too small", "· market closed"). When the table
is empty, its sentence says how many excluded markets do not count.

Status chips elsewhere on the sheet and in Destinations have a tinted background without an outline; they
remain information. Active filter and sort chips have an outline and a remove cross. Their existing words,
ages and keyboard actions remain unchanged.

Then the best price elsewhere, around the system, within 25, 50 or 100 ly (50 by default, kept in the meta
`ui:markets_radius`): for selling the highest bidders, for buying the cheapest, at stations compatible with the selected pad
(pad known), fresh readings only, carriers, closed markets and the system itself excluded; at an equal price, the
nearest. The best offer has its columns (system and station, distance from the sheet's system, demand or stock, age,
the gap with here, green when it pays more or costs less), the next two are in the tooltip with what your hold would
earn there; a right click or Ctrl+C copies its system for the galaxy map or opens its own markets. The search starts
with a bounding box on `systems` and keeps systems in the sphere. Scanning coordinates took 70–100 ms in a benchmark
of 185,000 systems. Stations are read through `ix_stations_system`, markets by key and their latest observations
through `ix_market_observations_latest` in batches of 500 markets. A stale `last_seen_at` skips a market. Benchmark
times were about 0.1 s at 25 LY, 0.2–0.3 s at 50 LY and 1.1–1.6 s at 100 LY. Local prices appear first. Nearby
offers are cached for ten minutes per system, radius, pad and maximum age, until market collection completes or
*Recompute* runs.

## What Emerit knows for each activity

The Rules screen builds its first document from the loaded rules and your available local measurements. If
the calculation fails, select *Recompute with your measurements*. Combat observations can appear independently.
A previously calculated document for the same selection stays readable during a retry.

For every activity the Rules screen says where it pays, what is needed on site, whether your power's ethos favours it,
what your journals measured (count, merits, rate) and which bonuses Emerit counts or leaves aside for lack of a
measurement. The *Rules here* tab of a system sheet shows the figures and conditions for the activity you select.
A preference can exclude an activity with a known rate. Its entry explains that choice and shows the rate.

In the Rules screen, open *By question* for the sale volume allowed by the loaded market rules and the
reported influence effects of selling purchased goods or freshly mined ore. Each answer has its own entry
in the contents. A third question explains when a more recent quote from another station can supply the
estimate. It shows the configured age and demand thresholds, the conditions for a faction-state adjustment,
and the measured share of the price retained over time. You can reach the articles with the arrow keys and
Enter, or search their text with Ctrl+F.

Open *By system situation* to compare activities in an unoccupied system, one held by your Power or one
held by a rival. The target requirement column distinguishes general eligibility, a Powerplay acquisition
conflict, a specific rival and an undocumented target. For mining in acquisition, verify the ring in a supporting
system held by your Power and the market in the system you want to acquire.
Follow the activity name for its full payment conditions, or find the same article directly under *By activity*.

If a sale shows a dash for merits, open *Why does my ore sale show no merits?* under *By question*.
The sales table records the tonnes sold and the credits the station paid. It shows a merit award when Emerit
can associate one with the sale in the journals. The check beside it uses the expectation saved with the sale.
The article explains where to mine for each Powerplay activity and how refinery output or a fleet-carrier
transfer can change which tonnes qualify. A sale can include ore from several sources.

On a system sheet, open *What to do* and follow *Target condition* beside a destination activity. The Rules
screen opens the catalogue entry used for that activity. It names the system, the Powerplay effect and the
target power when known, and shows whether this target meets the condition. Other requirements, such as an
accessible market or a clear route, are evaluated separately. A combined delivery and market flood has one
link for each component. Use Back to return to the system sheet.
