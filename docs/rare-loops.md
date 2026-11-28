# Automatic rare-goods loops

The **What to do** facet proposes loops with one or two purchase ports from the local market evidence
Emerit has received. By default it uses the shared fleet selection; the current
ship is selected initially. A proposal does not require entering a quantity, reward or
duration in a scenario dialog.

## Selection and freshness

The automatic plan uses the sheet's system as its sale base. When the bounded
discovery contains more commodities than it can evaluate, received quotations
at that sale system help choose which commodities to examine. This does not
make the discovery exhaustive: the capture window, candidate origins, buyers,
proof budget and displayed proposals remain bounded. If the preselection cannot
be completed, the earlier bounded choice is kept and coverage remains partial.
An observed historical sale is separate evidence and does not guarantee a
current offer, stock, price or complete route.

## Nearby sellers on a system sheet

The **What to do** facet also shows recorded rare-goods sellers and leads near
the system on that sheet, even when the automatic loop has no proposal. The
initial search radius is 50 light-years. Change the radius and select **Apply
radius** to search locally again, or select **Search again** after a failure
or when you want another reading. Editing the radius alone does not start a
search. The applied radius and date of the displayed reading stay visible;
an earlier result can remain on screen while a new reading is in progress or
after it fails.

Each system sheet keeps a small, bounded in-memory history of its seller
readings and search states. Returning to a retained system restores its dated
reading without starting another search. The applied radius and a separate
unapplied radius edit are retained when that system's state is available.
After an interrupted search, an unretained result or an uncertain return
following eviction, use the offered search action to request a new reading.
An empty result is shown only when one was actually received.

An older retained reading is marked for checking; a change of local source
keeps any retained reading dated and disables its entry actions until their
identity and source can be admitted again. The bounded history can evict old
entries. Neither a return to the sheet nor the absence of an update notice
establishes that a quote or stock is current.

The compact list shows up to five received entries, with recorded offers
first and leads to check in the remaining places. Separate counts identify
received offers or leads omitted from the list. Each entry identifies the
commodity, station, system and distance from the sheet's system. Its price
and stock use their own quote date; the rarity observation has a separate
date. A zero stock, unknown value, conflicting quote and unknown or closed
station remain distinct. Coverage is partial and the observations may have
changed since they were recorded; they do not guarantee availability, access,
price or a complete set of sellers. Copying a known system name or opening its
sheet uses the corresponding entry's identity. A local rare-goods search is
also available through **Find rare goods** on the Destinations screen.

The seller search uses stored local data and does not itself contact a
community service. Its reader has a cooperative five-second budget after the
database is opened; native opening or filesystem operations can take longer.
A timeout or other inability to search is shown separately from an empty
result. The automatic loop above still evaluates a sale in the sheet's system
as its base. The nearby-seller list does not search for a sale in another
system, establish a C → A → B journey, or guarantee that a loop can be made.

## Automatic-loop updates

The application tracks the received systems and markets used by cached rare
plans. A committed market or Powerplay update that can change those inputs
invalidates the affected generation; a proven unrelated update does not. A
local market capture is fenced before it enters the writer and triggers a
recheck after a material commit. Updates whose scope or effect cannot be
established are handled conservatively.
The displayed calculation and observations retain their own dates. Continuous
concurrent writes can still delay a new calculation; a bounded snapshot
guarantees neither current stock nor an exhaustive search for routes.

## Choose the calculation source

The panel also offers an optional future rare-goods configuration. It uses the
saved rare-goods assignment to long-range, large or medium cargo in the shared
profile editor. Configure opens that editor; its Apply action saves the same
draft and does not switch the panel's source. The source choice applies to the
window's rare-goods sheets for this session and starts with the fleet selection
again at the next launch. Combat continues to use the shared fleet selection.

For a future configuration, total capacity C and reserved cargo space S provide
a purchase budget U = C − S when both are known and 0 ≤ S ≤ C. The proposed lot
is conditional on carrying **no more than S tonnes of other cargo before buying**.
The condition is shown beside the lot. A reserve is a capacity allocation; it is
not an observed cargo mass or evidence of current free space.

This future budget can support a planned quantity and conditional trade profit
while the actual retained load R remains unknown. It does not establish the
outbound or return mass, loaded range, route, duration or merits per hour.
Declared or legacy values keep their own provenance; they do not create native
fleet observations. An unknown reserve remains unknown, a known zero stays zero,
and reserves exceeding capacity are refused rather than reduced automatically.
Inadmissible capacity or reserve evidence produces an explicit refusal. Its
original values, units and sources remain in the details; no conversion or
usable cargo capacity is inferred from them. A refused rare configuration does
not prevent the shared fleet selector from receiving native observations.

Station details distinguish an unknown status date from a dated status. A missing
date does not establish whether the station is open, accessible or legal; those
separate received facts remain unchanged.

## Read the loop from its base

With one purchase port, the sale port **B** is the loop base. The plan leaves B, visits the purchase port
**A**, then returns to B to sell the proposed lot. Reaching B from another place
is outside this loop. The base does not describe the player's current location.

The two legs retain their own cargo loads. With retained cargo R and a planned
purchase q, B to A carries R, A to B carries R + q, and selling q closes the loop
with R. The return leg is empty only when its received or explicitly assumed
load is zero.

With the session source, a qualified cargo observation for the current ship provides the retained load
and free space. If that observation is unavailable, those values remain
unknown. Selecting another ship creates an explicitly named future empty-hold
assumption; it does not establish that ship's actual cargo. The selection changes
advice and leaves the physical ship and its cargo unchanged. See [Fleet](fleet.md).

## Quantities, effort and profit

For two distinct purchase ports with one admitted rare good each, an oversized
complete tour may also yield an automatically adjusted tour. It is offered
only when both purchases are needed to maximize the gross trading profit of
those two dated received offers under the known shared hold budget. A single
purchase reaching the same profit does not gain an extra stop. Both possible
orders and their actual planned load prefixes are recalculated. This compares
only the two received offers at their observed prices; availability, other
costs, travel time, merits and the best route remain unknown. When a single
purchase is sufficient or the allocation evidence is not admitted, the tour
keeps its existing capacity refusal; that refusal does not claim that a
particular single alternative is present in the five displayed results.

When three distinct admitted offers are received at two ports in a two-plus-one
grouping, an oversized complete tour can similarly produce a cargo-adjusted
tour. The displayed allocation maximizes gross trading profit for those three
offers at their received prices and independent limits, within the common hold
budget. It is offered only if all three purchases receive a positive quantity
and the result exceeds the best allocation at either port alone. A tied
allocation may choose different quantities; no individual commodity is claimed
to be indispensable. This comparison does not establish the availability of a
single-port proposal in the five displayed results, nor does it cover offers
outside the received group. Other costs, funding constraints, travel time,
merits, freshness and availability are not established by this calculation.

The proposed purchase respects its qualified space limit (received free space or
the future purchase budget), observed stock and the
received demand limit when that rule applies. Each limit remains separate.
Unknown stock is not zero. Observed stock does not guarantee personal allocation,
availability on arrival or replenishment for another pass.

### Several rare commodities from one port

When at least two distinct rare commodities share the same purchase port A
and sale port B, Emerit can offer a **planned basket**. Each included purchase
quantity keeps its own admitted limits, dated purchase and sale quotes, and
rarity evidence. Their total Q must fit the same qualified cargo budget U.
If the total exceeds that budget, the complete basket is refused. For exactly
two eligible lots with known positive quantities, dated prices and positive
unit margins, Emerit may also offer a separate cargo-adjusted basket. It gives
the higher unit margin priority, retaining both commodities only when they
both occur in the best allocation. This maximizes gross sale-minus-purchase
profit for these two received offers, assuming constant prices and independent
stock and applicable demand limits. It does not estimate merits or other costs,
guarantee later prices or cover other origins. Original individual proposals,
their evidence and the activity's Powerplay eligibility rules remain unchanged.
The summary names both commodities and their allocated quantities. The
displayed individual maximum and the quantity allocated to the basket remain
distinct; unknown inputs never become zero.

The same allocation can also consider three to sixteen distinct received
commodities for one pair of ports, subject to the reader's software bound. It
orders known positive margins by decreasing unit value, then by commodity key.
Known zero stock or limiting demand, non-positive margins and positive lots not
allocated because of cargo are kept distinct in the allocation proof. If any
required evidence is unknown or the cohort is over the bound, this alternative
is refused without silently truncating it. A single-lot optimum remains an
individual proposal; the five-proposal selection and any `commodity_limit`
coverage still apply. These are conditional calculations for received offers,
not an exhaustive market or route search.

Each displayed configuration-evidence line preserves its value, origin,
timestamp, source and optional reference. Missing or invalid dates and absent
or neutralized sources are explicitly unknown; internal neutralization markers
are not presented as a source for the neutralized value.

Unknown or zero purchase quantities can be named as omissions only when their
evidence has been admitted for this same pair of ports. Such omissions make
the planned basket partial. This does not establish a complete list of rare
commodities at either port. Conflicting entries for one commodity refuse the
basket before any entry can be omitted. Individual proposals retain their
existing calculations and evidence.

The basket has one B to A journey and one A to B journey. Its cargo loads are
R and R + Q, closing at R after sale, when those loads are qualified.
A future configuration instead retains its conditional bounds of zero to S
outbound and Q to S + Q returning. Distances, approaches and jump estimates
belong to that shared physical pair; they are not added across commodities.
Total purchase cost and sale proceeds each require all their included values
to be known. Trade profit requires both totals; a missing value stays unknown,
and a known zero price or loss keeps its meaning.

Individual candidates and admitted baskets enter the same ordering before
the selection of at most five proposals. Coverage distinguishes individual
candidates, attempted local port pairs, admitted baskets and the combined
selection. A basket that could not be formed has its own reason; an admitted
basket outside the selection has a separate count. Where an adjustment was
formed, coverage distinguishes adjusted candidates and those in the final
selection. These are counts within
the received local evidence, with no claim of galaxy-wide completeness.

Both ports retain their identities, pad information and dated evidence. Closed
or excluded markets are refused. Unknown access, legality or pad compatibility
remains a condition to verify. For automatic circuits, a catalogue entry or an unambiguous positive market
observation identifies the commodity across ports. A sale price in B and an
earlier purchase price in A can therefore form a circuit when the first positive
report came from C. The details give each quote its own date and show the source
of the identification. A contrary report received within the local search
window is identified by port and time. Personal merit payments keep their
original sale, amount and measurement period.

The search checks fixed sellers with a positive asking price and either positive
or unreported stock. Unreported stock leaves the purchase quantity and profit
unknown. Carrier offers are filtered before applying the fixed-port limit.
The native observation search retains its limits on markets, snapshots and bytes.

Distances are straight-line distances between systems. A jump count derived
from the reported maximum jump range is an optimistic geometric minimum. It
does not establish the loaded range, a navigable route, fuel use or travel time.
Local approaches to A and B are shown separately. Missing travel, approach,
purchase, sale, waiting or fuel time leaves the complete duration unknown.
Declared jump ranges with and without cargo retain their own qualifications and reference
loads; a planned purchase alone does not establish either leg's actual mass.

With a future configuration, the panel can show separate estimated jump counts
for the outbound and return legs. Each count belongs to a straight-line model
that assumes a constant declared jump range. It is neither a plotted route nor
a guaranteed minimum number of actual jumps. The optimistic minimum derived
from reported maximum jump range remains separate in the details.

The possible cargo loads depend on the preparation condition: before buying,
other cargo must fit within the reserved space S. The outbound load can then
range from zero to S. With a known planned purchase q, the return load can range
from q to S + q. These bounds do not measure either leg's actual cargo. If q is
unknown but capacity C and reserves S are valid and constrain the purchase, the
return model can use the broader range from zero to C; the purchase must still
stay within its budget. This does not establish q or trade profit.

A leg whose possible loads include both zero and a positive load needs both
declared jump ranges, with the reference cargo load covering its upper bound.
The model uses the smaller declaration; it does not assume that the jump range
without cargo is greater. When admitted total capacity is known, a reference
cargo load exceeding it cannot qualify a model that needs the loaded range.
A leg that needs only the range without cargo remains independent of that
reference. One leg can have an estimate while the other remains unestimated,
with its reason and original evidence in the details. An unknown value is never
replaced with zero. A model for a zero purchase does not make that purchase
useful, and a model count of zero does not establish a route requiring no jumps.

Purchase cost, sale proceeds and **trade profit** are separate. Profit assumes
the dated purchase and sale prices remain available; it can be negative. Fuel,
repairs and other costs for which no data is available are excluded; this is
not net profit.
The loop does not invent merits or merits per hour. A compatible personal
sale-to-sale reference remains a separate historical observation, labelled with
its own historical ship model and measurement period when received; it is not
scaled by cargo capacity or relabelled as a prediction for this new loop.
Missing historical identity or dates remain unknown and are not filled from the
currently selected equipment or the future configuration.

### Two purchase ports, one sale base

A basket can combine purchases from two distinct ports A1 and A2, followed by
one sale at the common base B. Each origin needs at least one known purchase
quantity above zero. All purchase quantities above zero from the pair must
fit the shared budget U; no subset or reduced allocation is chosen to make
them fit. If the same commodity is planned for purchase at both origins, the
basket is refused. Unknown and zero purchase quantities remain omissions
local to their own origin only when their evidence has been admitted.

The details offer B to A1 to A2 to B and B to A2 to A1 to B as two purchase
sequences for one basket. A1 and A2 keep their identities when the sequence
changes. The planned purchases, budget, trade profit and place in the
five-proposal selection are shared. The initial sequence follows stable port
identities; no faster sequence is established. Each of the three ports keeps
its full name, system, dated evidence and system actions. Two ports in the
same system remain separate purchases.

With retained cargo R, the three loads are R, R plus the first purchase, and
R + Q, closing at R after sale. A future configuration instead keeps physical
loads unknown: its possible loads are zero to S, the first purchase to S plus
that purchase, and Q to S + Q. Each leg retains its own evidence and qualified
jump estimate, when available. The same geometric total distance does not
establish equal loaded effort, travel time or merits. The model continues to
use a constant declared jump range, without a mass-dependent interpolation.

The local search examines at most 32 received pairs of purchase ports in
total across all sale bases. Coverage reports unexamined pairs separately
from a basket that could not be formed or a calculated basket outside the
common selection. One basket occupies one place even though its two purchase
sequences can be inspected. Changing the sequence uses the received result
and adds no market read or network request. The choice is held in memory
with that result for this session.

## Observed purchases and split sales

Personal history in What to do can show one observed basket at a time, with
its own purchases, split sales and supporting evidence. A basket needs purchases
of at least two distinct commodities, a received sale at a known port B, and
a known purchase port A distinct from B. Single-commodity trades, purchases
with no received sale, and trades confined to one port remain outside this
additional basket view. Their existing observations and effects on continuity
are preserved.

Tracking covers one purchase per commodity at one origin, or two distinct
commodities bought once each at two origins, followed by sales at B. Both
purchase ports must differ from B. Each line retains its numeric origin and
the names, date and journal reference of its own admitted docking observation;
missing names or docking evidence remain unknown. Repeated purchases, more
origins or commodities in the two-origin case, and new purchases after sales
have begun retain their facts with an explicit scope limitation.
Split sales subtract only quantities whose provenance and order are supported.
A positive remainder can simply mean that the received sales have not covered
all purchases. Missing evidence, contradictory inventories and quantities sold
beyond the tracked remainder have separate explanations. These are historical
quantities after the received sales, not the player's current cargo.

A ship can carry purchased rare goods and Powerplay supplies together. When the journal identifies the type and
quantity of a collection or delivery, Emerit updates the hold for that commodity. A cargo notification with only a
total can confirm that a known inventory still balances. The purchase origin of other goods remains traceable
across that movement. A ship change starts a new inventory history. A delivery close to a merit payment remains
a competing explanation for that payment. Its amount remains visible in the history. Only cycles with an attributable payment contribute to the measured rare-goods rate. A known cargo capacity also bounds the reconstructed inventory. [Frontier journal manual, sections 3.1 and 9](https://hosting.zaonce.net/community/journal/v38/Journal_Manual_v38.pdf).

The separate stock summary checks conservation for each commodity across
received purchases, sales and directed transfers. Its initial quantity belongs
to the dated Ship inventory named in the evidence. Movements before the first
purchase form a separate prefix; the displayed transfer totals start at that
purchase and do not count the prefix twice. An inventory seeded before the
captured window does not prove the intervening prefix. Missing effects, an
ambiguous event order or a later movement without an inventory check keep the
balance unknown; a contradictory inventory is identified explicitly.
The status describes the latest inventory check at the same point as the
expected stock. Earlier contradictions retain their own dated journal references.

Repeated purchases remain distinct purchase lots. A balanced stock of zero
does not identify which purchase supplied each sale. Equal outgoing and
incoming transfer amounts do not establish that the same cargo returned, or
identify the source compartment of an incoming transfer. Existing per-lot
remainders and their limitations remain separate from the stock balance.

A qualified Ship inventory where all tracked commodities are zero ends that
stock observation, even if unrelated cargo remains. That boundary also breaks
historical continuity when no sale has occurred, before display quotas are applied. This
boundary creates no new cycle, duration or merit rate. Unchanged purchase and
sale groups keep their identities; an older merged group is not reassigned to
any new group when received stock boundaries separate its purchases.

Payments keep the amounts already corrected and paired with sales. The basket
can show a complete total from payment references paired to its retained sales
when their identities, corrected amounts, notification windows and bounded
coverage are all established. A repeated internal reference is counted once;
its amount is never divided among purchases or sales. This total does not
establish that the merits came exclusively from rare-goods sales, that the
entire trip is known, or that an hourly merit rate can be calculated.

Missing references, unknown or conflicting corrected amounts, competing actions
and incomplete capture leave the total unknown. Any admitted known subtotal is
shown separately. An exact reference to a sale outside the basket excludes that
payment from the subtotal; a nearby competing action does not establish such a
reference. A raw notification amount never replaces the corrected amount
paired with a sale, and a missing amount does not become zero.

The additional competitor checks share the existing read snapshot and consume
only the event, payload and evidence capacity remaining after all inherited
projections. A limit refuses completeness without displacing older evidence.
The old per-line allocations, stock observations, cycle durations and merit
rates remain separate. No new pairing, purchase-lot allocation or rate is
inferred from the payment total.

Port names and dates come from the corresponding admitted docking observation;
missing facts stay unknown. A payment date belongs to its own received merit
notification, not to a sale or calculation. Where supported, a basket interval
runs between successive final sales. It is separate from the existing cycles
for individual commodities and their durations are not added together.

The two-origin view tracks quantities and provenance only. It establishes no
new cycle duration or hourly merit rate, and an intermediate two-origin basket
cannot be skipped to join two older cycles. The same received purchases and
sales keep their historical basket identity when their tracking is admitted.

The local selector and counted evidence button use the received history in
memory. A compatible return restores the basket choice and evidence display
before restoring reading positions. No reader, market lookup or network request
is started by either control. The history remains private and adds no
basket data to sharing, alerts or the personal report.

## Preparing a route from history

For an admitted basket with one purchase port A and one sale port B,
**Prepare this route** creates a fixed local draft in that order and evaluates
those exact ports and commodities. The selected **Session selection** or
**Future configuration** source stays in effect. Preparing another basket
replaces the draft; changing the historical selection alone does not.
**Return to automatic proposals** discards the draft. The original basket
and its evidence remain available independently.

Only port identities, commodity keys, order and historical references are
reused. The source date is the last recorded sale; an absent date stays unknown.
Historical quantities, cargo, prices, payments and ship configuration are not
copied into the evaluation. The draft describes A→B, without adding an initial
B→A leg, an empty hold, an allocation to purchase lots or a loop duration.
Planned quantities, total profit, merits and hourly yield are not calculated.
There is no general route editor or quantity editor in this view.

A local worker checks the selected ports against received market and station
observations and the selected ship configuration. It checks the commodity against
the local catalogue and native market reports available at the time of evaluation.
A report from a third port can identify a good whose quoted purchase price
was recorded earlier. The draft names and dates the identifying market and any
contrary report. Each price and quantity still comes from its specified port.
Quotes, stock, demand and
compatibility retain their dates and limits. Observations reviewed still means
that conditions need confirmation; it does not guarantee prices or availability.
Missing data stays unknown, observed zero stock or demand stays zero, and a
refused or unavailable route keeps its reason. Distinct ports in the same
system remain separate A→B stops without implying a merit reward. There is no
substitution of another port, configuration or historical price to fill a gap.
The action adds no network request or community-service refresh control.

### Two recorded purchase ports

The same action can prepare a factual route from exactly two distinct
commodities bought once each at two distinct ports and sold at a third port.
Each member needs at least one recorded sale fraction at that common sale
port. A remaining quantity or an unknown payment does not imply that the
recorded sale fraction is missing. A second member with no recorded sale
fraction keeps its readable basket but cannot create this three-stop draft.

The two native purchase times must establish a strict order before the first
recorded sale. Missing or invalid times and equal instants refuse creation;
event IDs, commodity order, file order and distances never break a tie.
The view labels the stops **First purchase**, **Second purchase** and **Sale**.
It does not reconstruct intermediate visits or establish a complete journey.
The existing one-origin draft and automatic loop proposals keep their own
labels and behaviour.

The draft reads at most four quotes for its two goods at the recorded
purchase ports and the common sale port. Both goods use the same bounded
window of local market evidence to check their identities. It retains
the selected session or future configuration and their existing limits.
Historical quantities and prices are not transferred, and no purchase
allocation, loading feasibility, profit, merits, duration or yield is calculated.
Known zero or unknown cargo space does not turn these observations into a
loading plan. Each stop's open and copy actions use its received native
identity and remain unavailable when their result loses admission.

## Details and freshness

The native detail control exposes the legs of the active purchase sequence, alternatives and supporting
evidence. System actions open the purchase or sale system's markets locally;
they do not select a particular station or create a route. Copy actions use the
structured system identity belonging to the displayed result.

A previous result can remain available during calculation or a read failure.
It keeps its own ship, base, prices and dates. It is not relabelled with a newly
selected ship. A different base does not inherit the previous base's plan.
Returning to an unchanged received result reuses its local cache.

The reader uses a coherent database snapshot and admission checks for the ship,
request and source changes notified to the application. The market readings
remain dated. An
isolated EDDN, snapshot or external database write without a subsequent native
notification does not promise an immediate update of an already displayed plan.
The next relevant notification can request a new local calculation. No extra
community-service request or refresh control is added by the loop panel.

For a bounded Powerplay batch, the existing writer compares the affected
rare-loop inputs in the same transaction. A confirmed batch that leaves those
inputs unchanged does not invalidate the result; changes and unclassifiable
batches remain conservative. During verification the last result and its
original dates remain visible, but its actions are unavailable until all
source and context guards admit it again. Confirmation alone never changes
the result's calculation date or renews its evidence. A continuously changing
source can still delay a first evaluation.

Coverage is bounded to received local offers, with at most five proposals. It
does not claim an exhaustive galaxy search. See [calculation roles](calculation_roles.md)
for the saved configuration and its field-level evidence.
