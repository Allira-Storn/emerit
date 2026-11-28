# How mining pays merits in Powerplay 2.0 — what Emerit measured


The mining laws were checked against paired `MarketSell` and `PowerplayMerits` events, refinery and cargo records,
and prospect readings. The first checks ran from 15 to 30 September 2026. Later checks and community assumptions are
dated below. The reference values are in `[score]`, `[powerplay.mining]`, `[powerplay]` and `[verification]` in
`game_rules.toml`. Eligible local sales can recalibrate the estimate.

## The law is linear in credits

Six undermining sales checked on 15 September 2026 fitted a linear law in eligible sale value. The community
square-root model substantially underpredicted one sale. With Standard SSP, Very High BFP and a mining
vulnerability, the coefficient before the undermining bonus was 0.5076 merits per 1,000 cr. The 15% bonus gives
about one merit per 1,713 cr before rounding. Without the vulnerability the coefficient at those penalties is
0.3384.

The Standard/Standard coefficient for a non-vulnerable power is 0.6768 merits per 1,000 cr before bonuses. On 30
September 2026, 27 Standard/Standard sales gave 0.676793–0.676812 after removing bonuses. Two Standard/Very High
samples of 13 and three sales agreed after correction for the 0.50 penalty. All three intervals overlapped on
[0.676799, 0.676803). Donations supplied an independent check. All 99 paid mineral sales reviewed on 2 October were
undermining sales. The same baseline remains an assumption in reinforcement. Acquisition has its own measured law.
The rules store this baseline as `merits_coefficient`.

## The acquisition law is measured

Acquisition merits are ⌊(1 + squadron advantage) × ⌊0.752 × eligible whole tonnes × sale price per tonne ÷ 1,000⌋⌋.
The fitted law has no SSP/BFP or effect modifier. Four asteroid-mineral sales checked on 2–4 October 2026 bounded
the coefficient to [0.751972, 0.752025). A fifth sale of Rhino-mined ore narrowed it to [0.751984, 0.752002). The
eligible quantity excludes refinery output released from a full hold. The coefficient equals 0.6768 × 10/9.
Destinations, the system sheet, expected sale and hold sale plan use it. Acquisition control points use the
pre-squadron award at approximately four merits per point. The acquisition coefficients are in
`[score.acquisition]`.

Emerit refits the baseline after three sales at recorded Standard/Standard penalties. Other local sales can estimate
each system’s yield relative to the shipped baseline. A check on 29 September 2026 showed that pooling penalty
levels or retaining squadron bonuses made the learned coefficient depend on which penalty reading arrived first.

## The squadron advantage is added to the whole number of merits

The 10% squadron advantage applies to the whole-number base award n. Awarded merits equal ⌊1.10 × n⌋. For example, a
**synthetic** acquisition sale of 7 eligible tonnes at 46,111 cr/t gives 242.728304 before rounding, 242 base merits
and 266 awarded merits. Applying both factors before rounding would give 267. On 30 September 2026 none of 493
eligible awards had remainder 10 modulo 11. Two-stage rounding fitted all 58 sales across three comparison groups,
against 49 with one floor. Recover n as ⌈awarded merits ÷ 1.10⌉ before calibration. Daily focus and power
vulnerability belong inside the first floor.

## Each period keeps its squadron advantages

The game records squadron membership and its start date. Players supply advantages and their effective dates in
Settings. Since 2 October 2026, `squadron:history` stores the principal advantage, faction advantage and faction for
each UTC period. A change cannot start before joining. Leaving closes the period. If a dated sale matches the
previous advantage exactly, Settings flags the conflict. Re-entering the same choices with an explicitly corrected
date changes the start of the period. Saving unchanged settings preserves the date. UTC date handling was corrected
on 4 October. Schema 40 initialised the first declared period from the recorded membership date.

The principal advantage applies everywhere. The faction advantage applies where its effect occurs in a system
controlled by the squadron’s faction. Check the extraction system for fragments and the sale system for merits. In
acquisition these can be different systems. Calibration removes the advantage that applied at each observation and
applies the relevant advantage to the estimate. Checks on 2 October 2026 covered 25 mining sessions. The community
reports a 20% fragment advantage for laser mining. Its application to the Type-11 Mining Volley Repeater remains
unverified.

## Merits are paid per whole tonne

Thirteen consecutive sales matched an integer number of eligible tonnes. Splitting a load into smaller lots left the
underlying per-tonne law unchanged. Refinery output released while docked was excluded.

When a sale empties the hold, cap eligible tonnes at the cargo it contained, after excluding dockside output and
output released from a full hold. The 4 October 2026 check covered 103 paired mineral sales. The number predicted
within 0.1% rose from 36 to 58. The number with a predicted award but no observed payment fell from 34 to six.

## The displayed demand does not limit a sale

A positive bid from a fixed station can apply to the entire hold, even at zero displayed demand. Check the price
offered for your cargo at the dock. In a check begun on 27 September 2026, ten of 119 sales with freshly observed
demand exceeded the listed quantity. All ten received the listed price. With `[market] demand_limits_sale = false`,
demand is informational. Since 5 October 2026 the system sheet orders eligible buyers by the return on the whole
hold.

## Prices: the last reading, old readings, sibling stations

A mineral quote is dated by its most recent direct confirmation. A price first seen five days ago and confirmed
again two hours ago is two hours old. Updating a station record alone does not refresh its platinum price.
The system sheet reports the merits from past local trips at the prices and cargo mix at the time. Its estimate
identifies the selected market price and the outfit used for the mining rate. That rate can come from sessions
elsewhere with the same tools.
An accessible market with an old positive bid remains a mining destination. When a mining estimate uses a quote
older than `market_max_age_hours` (30 days by default), or one with an unknown date, its confidence is C.
A newer observation withdrawing the bid removes that sale.
An explicit list of active faction states, including an explicitly empty list, can establish the price regime.
For older records where the state may have been omitted, Emerit can check the corresponding local journal event.
If the latest reading leaves the effect on the mineral's price unknown, Emerit uses the last confirmed bid.
Its age informs confidence and the reminder to check the price at the station.

A direct confirmation within the last 24 hours normally takes precedence. A recent bid can be estimated
when observations place its latest confirmation under the previous complete states of the station’s currently known faction.
A recorded handover excludes that attribution. Ownership before the first station report can remain uncertain.
The new complete regime must be witnessed more than an hour later. Both regimes must have measured prices
for the mineral, and the expected change must exceed the configured margin in the direction of the estimate.
A new market confirmation supersedes the earlier estimate. For a supported ordinary fall in price,
Emerit checks how high the mineral traded under each active state.
It takes the highest measured 90th percentile among the active states and the regime used for the estimate,
converts that ratio to a price using the galactic mean and allows the configured margin (15% by default).
A bid within that range stays at its recorded value. Missing upper-price measurements also preserve the bid.
The single-state price table is grouped by the state displayed at the station. When two or more active
states individually raise this mineral above the configured boost threshold, a downward adjustment requires
a measurement for the exact combination. Emerit keeps a bid within that combination’s upper range. Above
the 90th percentile plus the configured margin, it uses the combined median to estimate the price. When
the combination is unmeasured, the direct bid remains the reference. A price collapse documented for the
mineral takes precedence. The Markets tab identifies the states behind a combined estimate.
When the same complete set of states recurs, the station's own bid can explain a price above that range.
Emerit checks observations and confirmations of the same local bid against a documented occurrence of those
states for the station's current faction. A change to what the station charges can leave its bid intact. A change
in the bid, demand or demand bracket ends the comparison, even if that observation arrived later. Conflicting
states, a recorded departure or a station handover can also rule it out. Emerit records the date of new handovers.
A qualifying bid keeps its value and its last confirmation date. A newer comparable bid from another station
still takes precedence.
For a state known to collapse the price of that mineral, the existing threshold uses the new regime’s median
plus the margin. When a reduction is justified, the estimated amount is the median for the new regime.
The Markets tab shows that estimate beside the direct price. The default sort uses the recorded local sale price.
A fuller reading at the same game time can corroborate the selected faction's states. Jump evidence applies
to that faction in that system. Docking evidence also requires the same market. A confirmed additional state
participates in pricing even when the selected report mentions only the primary state. Conflicting observations
disable both the adjustment for faction state and corroboration between sister stations for that market.
The sheet still shows the direct bid and its confirmation date. Historical price increases require a quote
confirmed within the observed bounds of the preceding regime. A complete reading inside an otherwise
incomplete interval establishes the states at its own date, including an explicit observation that
no state is active. If two reports disagree at a boundary, that boundary remains uncertain. Changes in
state precision alone leave the observed influence and its tick window unchanged.

A 5 October 2026 comparison covered 5,325 pairs of stations in the same system with the same controlling faction,
mineral and recorded state. Quotes were observed within 24 hours of one another after the last known state change.
Where both stations had demand bracket 3, 82% of 2,359 pairs had identical bids and 90% were within 5%. At bracket
2, 81% of 349 pairs were within 5%. At bracket 0, only 44% of 2,595 pairs met that tolerance. This last comparison
concerns prediction at another station. A station with a positive bid may still buy the whole cargo.

When the local quote is more than a day old, a sister-station quote under the current states at least a day later
can supply an estimate. Both markets must meet `[market] sibling_min_bracket` (2 by default). For an eligible
sister-station estimate, retain the original local bid alongside the estimate. Emerit first looks for a direct
observation within the age limit from a station with the same confirmed active states. It uses that station’s actual
bid and shows both bids and dates. A smaller-pad station may supply evidence for an accessible buyer. If no
comparable quote qualifies, a later, price-relevant change of faction state may support a separate estimate. The
sheet identifies the original bid and the dated state observation.
In a November 2026 check on platinum markets with a 30–90 day old bid, the price at a comparable station was
within 5% of a direct reading at the target market in 354 of 382 cases. The old bid itself was within 5% in 300.
Only 14 comparisons involved a bid of at least 250,000 cr/t.

## Which sales are mined

Trace `MiningRefined` output to the hold of the selling ship. A parked ship retains its tracked ore while another
ship is in use. A zero purchase price alone cannot establish mining provenance because salvaged cargo can also cost
nothing. `sales.mined_system_address` retains the extraction system beyond the 24-hour session-attribution window.
In a 28 September 2026 check, this rule removed seven misclassified sales, none with a matched award.

## What cancels the payment of a tonne

- **Extraction system.** The configured undermining and reinforcement rules require extraction and sale in the same
  system. The mineral-sale calibration covers undermining.
- **Fleet-carrier storage.** Checks on 17 September 2026 found no award for ore returned from fleet-carrier storage,
  whether the original or another ship retrieved it.
- **Dockside refinery output.** Output released at the dock is ineligible. Checks on 27 September showed that
  eligible tonnes leave the hold first. Dockside output can remain until the last lot is sold.
- **Full-hold refinery output.** The refinery can queue fragments and release them as space opens. Emerit tracks
  this output using `Cargo`, `LaunchDrone`, `EjectCargo`, `CollectCargo` and `Loadout` capacity. The Here screen
  warns before the hold fills.

The "Last sale" line of the Here screen sums up the whole docking where you last sold in the displayed system (same
market, since that docking: a hold sold in several goes is one line), with its date, and never a sale made in another
system: "paid" gives the tonnes, the average price and the merits received, with the unpaid tonnes in brackets;
"leftover only" says no merits are expected and why; "pending" gives the merits the rule expects and the game has not
written yet, counted with the whole law below (the live tracker receives it from the engine after each derivation).

## What a sale is expected to pay, and what its check says

The expected merits of a sale are those of the law the score uses, taken at the moment of the sale:

    ⌊(1 + squadron advantage) × ⌊coefficient × system penalties × vulnerability × (1.15 + 0.25 on a recorded target
    day) × tonnes paid × price ÷ 1 000⌋⌋

- For system penalties, use paired sales in the Powerplay state at the time of sale. If unavailable, use local
  credit donations, then the learned SSP/BFP pair for that state, the indicative table and finally the fallback in
  the rules file, in that order.
- the **squadron advantage** is the one that applied that day (from the moment you joined), added to the whole number;
- the **power's target** counts on the days you recorded it; on a day with no record at all, Emerit also keeps what the
  sale would have paid on a targeted day (`sales.expected_focused`, schema 37).

The check of a sale (sheet, Mining sessions tab of the Recap) compares the merits received with that number: "+0% vs
attendu" within ±15 %; "⌖ cible Powerplay de ta puissance non relevée ce jour-là ?" when the sale sits nearer to the
targeted figure (1.40 ÷ 1.15 of the expected) than to the expected one; otherwise "plus qu'attendu" or "moins
qu'attendu", with its leads — the system's penalties are only questioned for what no known factor explains. Pairing
a sale with its merits never uses any of this: it is judged against the rules-file law alone
(`merits_pairing_ratio_low/high`), then the expected merits are computed from what the paired sales taught.

A 30 September 2026 check covered 93 paid undermining sales. Adding dated penalties and the squadron advantage
increased the number within ±15% from 28 to 79, including 19 exact predictions. The other 14 warranted a daily-focus
check. Event attribution remained consistent across 224 sales, 391 donations, 874 bounties and 4,114 hand-ins.
Remaining differences can reflect refinery output or a median yield. The sheet shows the local yield under applied
rules and the received and expected merits in the session summary.

## A system's rate: vulnerability × penalties

The merits a system pays relative to the base law:

- **Vulnerability of the targeted power** to mineral sales: ×1.5 for Zemina Torval (the only power listed as
  vulnerable to mining; community list, measured exactly on sales).
- **Penalties displayed by the Powerplay panel** (not in the journals; you record them): SSP (system strength,
  grows with population) and BFP (depth beyond your front line, grows with the distance to your nearest Fortified or
  Stronghold system). Measured per pair of labels, as a fraction of the no-penalty law: Standard / Very High 0.5000
  (16 sales in two systems), Moderate / Very High 4/9 (42 sales), High / Very High 0.330–0.334 (one sale), Moderate /
  Moderate 0.7285 (two sales), Very High / High 0.389–0.405, Very High / Moderate 0.446–0.460 (donations); hence BFP
  Very High = 0.50 and SSP High = 2/3. The single axes of the indicative table are interpolated (SSP Moderate 0.84,
  SSP Very High 0.62, BFP Moderate 0.88, BFP High 0.65) and contradict two later measures (Moderate / Very High 0.42
  against 0.444, Very High / Moderate 0.546 against 0.45): they wait for a donation in a system with a single
  penalised axis before being re-fitted; your own measures per pair come first. Bands measured on fourteen readings:
  Standard up to 46 LY from the front line, Moderate 64–90, High 103–131, Very High beyond 157. A reading is dated: a
  system promoted at the tick changes SSP, so a sale only takes the label of a reading made in its own Powerplay
  state, a system's yield is measured on the sales made in its current state, and readings are kept per cycle
  (schema 36). The same holds for the system itself: a current reading made in a state the system has left is no
  longer its label. The sheet and Here screen flag a reading taken in a previous state. Until renewed, the ranking
  uses a confidence-C estimate. Historical sales retain their dated state. A 30 September 2026 check found seven of
  22 readings belonged to a former state. If only one penalty axis is supported, use its indicative multiplier. If
  both are unknown, use `[score.penalties] unknown`. The estimate also applies to cargo brought into the system.
  These penalties apply only in undermining. Bounty rates were within 1% across four friendly systems and donations
  supported keeping penalties out of reinforcement. The table retains the Standard/Standard reference elsewhere. The
  Here screen offers the penalty form in systems controlled by another power. The effects to which penalties apply
  are listed under `[score.penalties] effects`.
- **Credit donations probe a system without mining it**: "Donate N CR to the cause" missions pay ⌊rate × amount⌋
  merits at the system's penalty rate, without the vulnerability; one million donated announces a new system's rate
  within 2 %.
- The highest fitted mining rate for the listed penalty bands is 1.50 times the ordinary unfocused undermining
  reference for a vulnerable power at Standard/Standard. Daily focus raises the relative rate to about 1.83 (1.50 ×
  1.40 ÷ 1.15). Other conditions may produce different yields. The former half-rate baseline displayed 3.00 for the
  same unfocused yield.
- Remove the daily focus bonus from calibration on recorded target days. Confirming or rejecting a proposed target
  day reruns the derivation and updates expected merits. Daily attribution replaced cycle-wide attribution. The
  figures published on 29 September 2026 used the earlier baseline.

After accounting for vulnerability and unpaid tonnes, two measured systems at Standard/Very High gave 0.5000 of the
reference law. Two fully paid sales checked on 20 September 2026 in another system with that label gave 5/9, about
11% higher. There was no donation cross-check. The observations do not identify the additional factor.

## Merits and control points are two scales

Estimate undermining control points for each award separately, rounding down after dividing eligible merits by 4.6.
Target vulnerability affects both merits and points. Sixteen observation windows checked on 29 September 2026
supported removing the squadron merit advantage and daily focus from personal merits before conversion. Focus
applies to recorded game days. The default boundary is midnight UTC. Its exact hour is unconfirmed. Emerit shows
supporting counter evidence and waits for the player’s decision ([Strategy](strategy.md)). Acquisition bounty
observations checked in September 2026 gave approximately four merits per point (3.998–4.03) using the 120,000-point
`PowerplayConflictProgress` scale. Reinforcement has its own effect modifier. The Here screen’s undermining line
converts only undermining awards. Weekly assignments are reported separately with no attributed control points
([Activities](activities.md)). Strategy uses the player’s measured pace to estimate time. See the [Strategy
screen](strategy.md) for the daily Powerplay target evidence.

## Methods and tools

The [mineral availability table](../DATA_SOURCES.md) distinguishes core deposits from a group covering laser,
abrasion and sub-surface extraction. Emerit records the individual tools confirmed for each mineral and ring
class. For example, icy tritium has evidence for all three methods. The Mining Volley Repeater counts as a
surface mining laser. The system sheet labels a possible tool when its individual use still needs confirmation.

With automatic mining ship selection, Destinations compares each eligible ship's pad, hold, tools and trip time.
Each tonne in the planned sale counts at the estimated station price, even at zero displayed demand
(`[market] demand_limits_sale = false`). Hold size can affect the merits per trip and the time needed to fill it.
The winning ship appears on the system's row. The sheet gives the estimates for the other ships.

## Hotspots

A ring survey can establish the presence or absence of a hotspot. A signal reported for a body with several
rings can leave its location uncertain. The sheet identifies the ring to scan and Destinations weights the
estimate by the observed distribution across compatible ring classes.

The bundled surface priors count prospect readings, which can revisit an asteroid. In the current reference,
651 of 996 readings reported platinum on metallic rings with a documented platinum hotspot. Six of 37 readings
reported it on other metallic rings. These samples describe the rings, including uncertainty about the drop point.

An eligible laser session gives throughput for its mineral, tool and ring context. For an unfamiliar hotspot
target, the estimate uses the player's throughput and the relative observed presence of the target mineral,
capped at the measured throughput. A mineral with insufficient hotspot observations can use its ordinary laser
presence. Without an outside-hotspot session, the default outside rate is half the hotspot rate. A target rarer
than the reference scales that rate down. When the reference trips lack a known mineral or ring, the default
reference is ordinary platinum in metallic rings, 6/37 in the current aggregate. Surface prospect readings do
not measure core, abrasion or sub-surface throughput. A separate rate for those tools requires measured sessions.

### The options table

The sheet evaluates each eligible target using its own mineral, ring, tool and sale price. A comparison
with another laser mineral can reduce the estimated throughput when the target is rarer. The estimate never
increases throughput because an alternative mineral is more common. The retained sale uses the same inputs
as the system score. The details retain the buyer and its price when a rate is unavailable.

### Core and deposit mining

The calibration keeps separate throughput estimates for core, abrasion and sub-surface extraction. A session
must identify one extraction method. Core sessions also require a recorded cracked asteroid. A session using
several extraction methods cannot attribute all its refined cargo to any one of them. Three eligible sessions
establish a median for a method. The extracted tonnes per hour can be known while the time to sell and return
is still unknown. The sheet distinguishes the extraction estimate from the merits of a complete trip.

## What the RES adds

A Resource Extraction Site (RES) is a fixed location in a ring. It affects pirate activity and offers a fragment
bonus. Emerit prioritises a compatible hotspot when selecting a mineral. The configured RES bonuses are Low +20%,
standard +50%, High +75% and Hazardous +100% (`[res_yield]`). Measured throughput already includes the local bonus.

## Stronghold carriers

A stronghold carrier stays in its system and only disappears or moves at the weekly tick when the strategic
situation changes. Not every Stronghold carries one (about 25–38 %), and a carrier is normally not placed within
30 LY of another one of the same power. Emerit asks you to verify on site (a honk, five minutes of presence, no
carrier signal) before calling a candidate "verified".

Another power's carrier cancels undermining activity by activity, not the whole system: power kills, holoscreen
hacking and bounty hunting against Archon Delaine still pay (`stronghold_carrier = "works"` in the catalogue), the
other activities, mining included, pay nothing there and are shown as cancelled. The carrier of your own power, in
one of your Strongholds, does not touch your reinforcement.

A stronghold carrier is a power's megaship: an FSS signal of type `StationMegaShip`, a station owned by the power,
under the exact name the game gives it ("Stronghold Carrier", "Porte-vaisseaux de forteresse", "Hochburg-Carrier",
"Носитель-база", "Portanaves bastión"). A player’s Drake-class carrier has a callsign of the form `XXX-XXX` and a
`FleetCarrier` signal. A squadron carrier can display `NAME | TAG` and a `SquadronCarrier` signal. A player-chosen
name alone cannot establish a stronghold carrier.

An EDDN squadron-carrier market can report just the squadron tag, without a callsign or `carrierDockingAccess`.
`catalog.is_squadron_carrier_market` uses both the four-character tag and the carrier market-ID band, since fixed
stations can also have short names. Schema 39 corrected stored classifications. Candidate evaluation uses identified
stations.

## Unoccupied systems

In acquisition, sell the ore in the target system. Community guides specify a friendly Fortified extraction system
within 20 LY or a friendly Stronghold within 30 LY (`[powerplay.mining]`). Sales checked on 2 October 2026 confirmed
payment for ore mined in a Fortified support. Neither range boundary nor payment for ore mined in the target was
tested. Destinations and Strategy look for the player’s power in `Powers` or `PowerplayConflictProgress`. Compare
each support’s compatible deposits and measured output with buyers in the target. Include extraction, sale and
return travel (`loops.mining_trip`). Show the highest merits per hour and the other supports. A measured throughput
earns confidence B and an estimated throughput C. An observed mining session can establish a ring despite low
average prospect content. Since 4 October, eligible Rhino-mined ground commodities use the acquisition law. Evaluate
the support’s ground and ring sales separately ([Activities](activities.md)).

Use sessions targeting the retained commodity to estimate a support’s throughput and cargo mix. Available limpets
and customary synthesis can limit the tonnage extracted. Include travel to the first buyer, further sale stops and
the return leg. Until the return is measured, use the outbound duration as its estimate. Exclude time spent
researching prices. Assign each commodity to its best buyer. Restock limpets at a sale stop with rearm when
available. Otherwise compare a detour with a rearm station offering a lower bid. An estimated support must exceed a
measured one by `[score.acquisition] estimate_margin` (25% by default) to displace it ([Activities](activities.md)).
Laser throughput uses sessions with confirmed laser equipment. A sale of known laser cargo can identify a basket
even when another mining method was used before docking. Only a laser-only mining interval contributes a measured
laser loop duration.


## Carried-cargo advice describes merits, not physical sale availability

The relative low-yield warning in the system sheet and refinery task reads the
same sale plan. Its retained tonnage counts tonnes eligible for merits, with
any configured demand limit; it does not describe all physically sellable cargo.
A zero merit estimate is therefore not a claim that the goods cannot be sold.
The warning distinguishes no estimated merit gain, no tonnage counted for
merits, and an unavailable merit estimate. Positive low yields keep the existing
rounded merits-per-tonne display, even when a small positive value rounds to zero.
The comparison threshold, reference, order and sale plan remain unchanged.

## Event chronology

The journal-derived records use exact UTC instants, including fractional
seconds and timezone offsets. Events at the same instant keep their native
file and line order. Invalid timestamps are excluded from all derivation
passes, including counter corrections; no substitute date is assigned.
Existing derived records are rebuilt once when the derivation version changes.
The retained journal events, pairing windows, reward rules and literal
timestamp matching of detailed payment parts are unchanged.

Derivation captures retained inputs and a copy of the settings and rules before
replacing the derived records. On its exclusively owned database connection, it
checks for intervening commits and its own writes under the write lock. A
changed capture is discarded before replacement and retried a bounded number
of times. A collision that cannot be resolved leaves the previous records in
place and the window can report that their update is unconfirmed; background
work can retry while jobs are enabled. The derivation version change rebuilds
from retained events, without rescanning game journals.

The existing no-op fingerprint is not a hash of every stored event: an
arbitrary prior in-place edit with matching fingerprint fields is not covered.
A failed writer barrier is a separate job error, outside the collision retry.
Cached views and reads already in flight after a successful notification are
not certified by this guard, and unrelated database commits can delay progress.
