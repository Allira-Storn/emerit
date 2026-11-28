# Rare goods: prospective estimates

Seller ranking compares the eligible buyers actually admitted within the
existing local prefix, rather than discarding all but the five nearest before
computing rates. Each offer reports its buyer coverage separately from the
coverage of the batch's personal history. The buyer prefix, shared rarity
budget, system limit and deadline remain bounded: an unexamined buyer or
personal history is not proof of absence, and results are not exhaustive.
Automatic circuit advice retains its existing buyer selection.

The grouped seller comparison checks commodity identity once for the batch.
It first reads the relevant purchase evidence, then interleaves the buyer
lists for different goods within the available budget. Offers for the same
good can share a native report from any market. Each quoted price and
quantity retains its own market and observation date. A contrary report is
shown with its date and market. The result records any buyers or reports
left unexamined. Personal merit estimates still require compatible evidence
of a historical payment.

A new local capture can identify a commodity even at a market outside the
itinerary. On the system sheet the dated remote estimate stays readable while
the application checks that capture. A changed purchase or sale quote continues
to invalidate the corresponding estimate.

The Destinations rare-market list can compare dated seller offers by a
conditional repeat-loop merit rate for the selected ship and origin. A
calculation examines at most 16 offers per request; a selected offer can be
estimated separately. The 80 t stock guide is adjustable and does not exclude
a smaller offer from evaluation. The result compares only buyers actually
examined, not all possible markets. A measured compatible reward takes
precedence; otherwise the existing community model is shown as an estimate.
Observed stock is not a guarantee of the quantity the player can buy, and
first-trip timing is distinct from the rate of a potentially repeatable loop.
Seller identity and geography are rechecked before projecting a rate. When a
relevant source changes, the dated result must be refreshed explicitly.

The selected offer's purchase and estimated sale systems have separate open
and copy actions. The latter identify only the place named by the dated
estimate: they do not certify current market selection, eligibility, stock,
price or access. If the window has not received the market selection, it
shows that limitation. Observed context changes revoke the sale actions until
a new estimate; copying a name does not start a new read or network job.

When the window receives a change in market-verification state, the seller
estimate controls reflect it without starting a new search. Entering the
unavailable state cancels any pending estimate, including before its first
result, so a late answer cannot be accepted after verification recovers.

The What to do facet can estimate a single-origin rare-goods loop without
requiring several completed historical loops. Its activity row shows the
estimated quantity, commodity, loop duration and conditional merit rate.
Historical references and the full assumptions remain available in the detail.
The detailed circuit and seller search share a section that starts collapsed;
its count of two refers to these sections, not to offers. Opening it preserves
their existing controls and does not admit an otherwise unavailable result.
Where useful local estimates are shown, the ranking advice is labelled as
excluding them. The ranking itself is unchanged.

The estimate's inputs remain separate:

- A bundled EDCD/EDDI catalogue identifies 139 rare commodity symbols. It is
  positive reference information, not evidence of a player's purchase or of
  current stock. Its source, date and licence accompany the data file.
- Locally received market observations provide dated purchase stock and price.
  The selected ship's nominal hold limits a future empty-hold plan. The current
  cargo is not presumed empty. An absent sale quote leaves its price unknown;
  no trading profit is inferred from the purchase price.
- `travel_estimates` contains shared geometric jump and duration arithmetic,
  also used by the existing transport loops. `rare_forecast` combines this with
  compatible observed jump and purchase times, or explicit planning assumptions
  of 60 seconds per jump and 300 seconds per stop. Maximum native jump range is
  an optimistic assumption when a laden range is unavailable. This is not a
  plotted route and excludes the initial journey to the loop's sale base.
  Observed purchase times must match an admitted ship configuration, the
  purchase port and the commodity. The measured docking-to-departure time is
  added to the planned stop allowance; it does not measure the arrival approach.
- Matched sales at the same destination can supply a conditional reward per
  tonne. The sales and their assigned payments must belong to the same
  commander as the selected ship. They need not establish a complete cycle
  or have used that ship. Payments after the calculation's time anchor are
  excluded. A known purchase origin must match the proposed purchase port. A
  missing historical origin is permitted only as an explicit catalogue-based
  assumption with the same fully known Powerplay context. Known conflicts,
  shared payments and incompatible origins remain excluded. Mining reward
  formulas are never applied to rare goods.

An explicitly observed Unoccupied acquisition has no controlling Power. When
both historical and proposed contexts independently establish that state and
activity, this absence is known; it is not a missing context field. Unknown
pledged Power, activity or state still prevents the unknown-origin calibration.

If neither a compatible reward nor the price model below is admitted, a separate historical what-if may accompany
the already selected route. It uses the most recent admissible single sale at
that same sale port, for exactly the proposed quantity and the same commander
and pledged Power, when the historical and current Powerplay states differ.
The payment, commodity, origin and scope guards still apply. This is not an
assumption that reward conditions are invariant across Powerplay states.

The what-if asks what the observed gain would yield if it were repeated over
the proposed loop duration: attributed merits multiplied by 3,600 and divided
by the unrounded duration in seconds. It neither scales the observed quantity
nor averages several ports or sales. Its dated sale, quantity, gain and changed
state remain visible in the detail. The current gain and rate remain unknown;
the separate `historical_projection` cannot change route selection or ranking.
If its evidence is unavailable or the quantities differ, no what-if rate is
shown. An admissible current estimate always takes priority.

The current estimate, when available, has confidence C: volume scaling, future prices, payment
conditions, personal allocation and repeat availability are assumptions. With
no compatible reward measurement, the separate indicative model below can use
received prices. Without its inputs, quantity and duration remain useful and
the missing price or context is named. Native eligibility checks still block activities
excluded by the received Powerplay conditions. Historical attribution remains
unchanged.

The activity row names both the proposed purchase and sale systems. Unavailable
merits are labelled as not estimated, without suggesting a manual calibration.
The historical what-if is explicitly conditional in the row itself.

The catalogue reader retains the original sixteen offers without reordering
or displacing a measured route, plus at most one distinct fully quoted
alternative from the same scan. It examines at most 16 origin
quotes per commodity and 32 destinations, and checks a cooperative time budget.
Coverage is explicitly partial; neither an empty result nor an exhausted budget
proves that no route exists. Migration 52 adds a partial index for current
positive supply, without altering historical observations.

Fleet inventory is retained in memory from its persisted journal evidence and
refreshed on relevant fleet changes. Its inventory read does not replay the
full historical calibration set. Unrelated database commits do not invalidate
this dated inventory, and transient reads have bounded retries. An inventory
snapshot alone does not authorise a stale activity estimate.

### Indicative price model and stable reading

The model is a community hypothesis, not a verified universal tariff. Its
coefficient and dated source live only in `[score.rare_trade]`. The received
May 2025 evidence does not establish purchase costs or whether merits were
based on profit or sale proceeds. The two displayed values
compare those assumptions; they are not guaranteed bounds on the actual gain.
The older 2024 rare-goods coefficient and the mining formulas are not used.

For admitted future quantity `Q`, dated unit purchase price `A` and sale price
`V`, the two bases are `Q × max(V − A, 0)` and `Q × V`. Each is divided by the
configured credits-per-merit assumption and receives the current effect,
rare-goods ethos and known squadron factors. Unknown squadron bonuses add
nothing and are identified as excluded. Variable system-defence modifiers
are not included in the reinforcement model and are explicitly qualified.
The hourly figures use the unrounded loop duration. No additional distance
multiplier is applied to an already quoted sale price.

The optional `rule_projection` keeps both values and their provenance separate
from scalar measured rewards, historical payments and destination ranking.
Compatible measured rewards, including zero, retain priority; the price model
is next and the exact-quantity historical what-if is last. Unoccupied
acquisition is allowed only with received positive eligibility and a known
pledged Power. Missing controller is expected there, not a refusal in itself.

A native personal sale can supply a dated price without a compatible payment
or historical Powerplay state. The native market, commodity, quantity, total,
unit price and timestamp must agree; explicit legal flags and a nonempty
station type classified as non-carrier are required. This retains the existing
station classifier's scope, not a guarantee for future unknown station types.
No price is reconstructed from merits. The latest admitted price wins, with
market quotes preferred at equal timestamps; conflicting simultaneous native
prices do not qualify. No stock or demand is inferred from a sale.

The local activity table has a permanent two-line note after the full ship
configuration and before the table: the displayed evaluations' date, followed
by Calculation received, Updating or Update failed. This is the evaluation
date, not the age of its prices or a claim that all inputs are current.

During an update or after a failed update, the preceding table can remain
visible for reading only. This requires the active ship, the same owner and
complete native configuration, unchanged relevant in-memory facts and no
manual scenario. Event timestamps and identifiers alone do not make an otherwise
identical configuration different. The retained table cannot supply a current
action, score or calculation. A new complete response replaces it as a whole.

A weapon, actual cargo or other relevant context change withdraws the retained
table. An independently compatible rare proposal may still remain under its
own owner and travel-configuration checks, labelled Rare proposal from rather
than Evaluations from. A stored ship does not provide the complete current
in-memory evidence needed to retain the whole table. These are bounded reading
continuity checks, not a general guarantee against external or unobserved
changes. BGS waiting and failure messages affect their own advice section,
leaving independently admitted activities visible.

Automatic rare-plan failures are remembered by their semantic context rather
than by every feed reservation. The status has stable layout space. A ranking
row may contain up to 4 MiB; the existing aggregate bound remains unchanged.
A deterministic capacity refusal preserves the preceding ranking and waits for
a relevant change instead of retrying continuously.
