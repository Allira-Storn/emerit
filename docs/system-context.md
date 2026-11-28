# Reading a system's state and mining advice

## Header and followed-faction warning

While Emerit saves the Destinations ranking, the Here screen and pinned system sheets can still show
local mining advice. The sheet reads the fleet and checks it again before displaying an estimate.
A committed change to the ship or its configuration triggers a new reading. Comparisons with other
destinations can appear later, when the ranking becomes available.

The system sheet's header uses the interface and game-term settings captured
for its reading. This includes the status chip and its point count, the summary
line, the pending-check or verification help, and the full Powerplay context
help. Interface wording follows the interface language, while game words
follow the captured game-term setting. Term help identifies the other client's
wording in the interface language.

The Followed faction warning uses the same captured context for its label and
complete jurisdiction message. The existing faction and activity rules decide
whether it appears; it remains hidden when the system is excluded. System,
faction and power names remain unchanged, as do custom notices and legacy
free text.

These language projections preserve the existing values, checks and BGS
calculations. They do not change cache admission, reading order or collection
schedules. Calls without an explicit interface context retain their previous
behaviour, including the canonical French command-line text.

## Powerplay state and cycle progress

The date of a penalty reading follows the interface language, including when a system changes
Powerplay state and the old reading is shown for reference. On 14 September, for example,
the French interface shows “14/09” and the English interface shows “14 Sep”.
The game-term preference controls the names of states, effects and penalty levels independently.

The system sheet also compares the multiplier inferred from paid donations with the one measured
from local sales. A reported multiplier of 1.45 and a sales multiplier of 1.47 appear with a signed
percentage calculated from the original values. When the reported multiplier is zero, both figures
remain visible and the relative difference is shown as unavailable.

With no power selected in your profile, the system sheet still shows observed control, acquisition races,
squadron targets and faction work. Choosing a power in Strategy enables recommendations for that allegiance.
A journal payment can establish who earned a historical gain, including after the commander has left the power.

The Powerplay and BGS facet names the system's last recorded Powerplay state
before showing its progress. The four categories follow the game's order:
Unoccupied, Exploited, Fortified and Stronghold. The selected category comes
from the reading; a forecast does not change it.

The category strip and the detailed progress gauge answer different questions.
The strip identifies the recorded state. The gauge shows progress within that
state's band, with its floor and neighbouring state. For example, 25.8% in the
Stronghold band still means Stronghold, even when Fortified is shown below its
floor. The strip is categorical; its segment widths do not represent control
point thresholds.

The last reading, an estimate from your actions since that reading, the forecast
at the weekly tick and the reconstructed cycle start are labelled separately.
The observation date belongs to the source reading, not to the time Emerit
opens the sheet. A known state remains available when current-cycle progress
is missing. Missing values remain unknown. Reinforcement, real undermining and
weekly erosion keep their existing calculations and separate meanings.

Local rereading and community collection retain the schedules described in
[the Strategy documentation](strategy.md#how-powerplay-readings-are-refreshed).

The margin, weekly tick forecast, recent pace and acquisition race name their
control-point unit explicitly: CP in English, PC in French, and CP/h or PC/h
for a pace. Control points measure Powerplay system progress. Commander merits
and faction influence retain their separate units and calculations.

While the Strategy detail is pending or has no Powerplay fact, an admitted
system sheet can supply its recorded power, state, observation age and current
cycle. This fallback follows the interface and game-term settings captured for
that reading. The Strategy fact takes priority when available. A failed
replacement keeps any previously admitted detail in its original language and
with its original date. Missing dates remain unknown, and opening the sheet
does not make an old observation newer.

## Personal reference details

The Personal reference details section uses the interface and game-term
settings captured for the system sheet. Its title and group count, rare-goods
group, sale and loop tables, notes and compact combat summary use the same
context. Commodity and activity names follow the captured game-term setting;
the surrounding text, numbers, dates and durations follow the interface
language. Station and power names remain as received.

When the sheet reconstructs this section from historical references after its
context becomes stale, it uses the admitted sheet's language settings. The
section's navigation link takes its wording from that section title.
Reconstruction preserves the received observations and their dates: it does
not make an old reference current or calculate new payments or rates.
Unknown values remain unknown, including incomplete payments and missing
dates or durations.

This change is limited to the personal reference section. The historical
basket, activity rows and evaluations, and the My measurements facet retain
their existing presentation and calculations. Cache admission, navigation,
collection schedules and reference selection are unchanged. Calls without an
explicit interface context keep their previous behaviour, including the
canonical command-line text.

## Your recap here

The complete Your recap here summary and its detailed help use the interface
and game-term settings captured for the local request. Totals, faction work,
influence, the last action and empty-state text follow that interface language;
Powerplay terms follow the captured game-term setting. Names remain as received,
and dates keep their existing local-time meaning.

A reply belongs to the request that produced it. If a newer request supersedes
it, the older reply cannot replace the summary or its cached result, even when
the system and period are the same. This also applies to an older request's
error. Existing cache checks and restoration rules remain in place.

The summary keeps its existing counts, estimates, influence thresholds and
unknown values. This local request guard changes neither the shared cache
policy nor collection schedules, the Powerplay gauge, the Recap screen or
personal reports. Calls without an explicit language context retain their
previous behaviour, including command-line use.

## Personal cycle merits

The context bar updates your cycle merits after the journal write commits,
without waiting for a system sheet or the mining-table rebuild. It uses the
same calculation as the Recap screen's “since the tick” period, including
duplicate and correction handling. A correction can lower the displayed count.

Each local read uses a consistent database snapshot. Replies are ordered by
the committed revision and the calculation's time boundary, so an older sheet
context cannot restore an older count. Gains in the current second trigger
one additional read at the next second boundary, when the existing calculation
can include them. New commits can request a later boundary; the retry does not
turn into continuous polling or advance the clock to include future events.
The weekly tick and closing the window cancel the old retry.

This removes waiting behind sheet calculations. It does not remove the time
before the game writes a journal event, the local journal polling interval or
database write contention. The visible Recap screen is also asked to recalculate
after a relevant commit; its detailed tables retain their full calculation.
System control points, rank readings, community collection schedules and
sharing rules are unchanged.

## Mining in another system

When the selected acquisition advice recommends mining elsewhere and selling
in the system you are viewing, it names the chosen mining system beside the
advice. Its distance is measured from the named system you are viewing. This
is a direct separation in light-years, not a route, a travel-time estimate or
the distance from the global Destinations origin.

The visible Copy the name button copies the mining system's exact name. It does
not open a sheet or change the current system, facet, navigation history,
position or ranking. A known name remains copyable when its distance is
unknown. Copying is unavailable while a replacement sheet is loading or when
the advice's context is no longer current. The date shown for out-of-date advice
is its calculation time, not the mining system's observation time.

Replaced task and waiting text stays hidden inside its owning sheet until
deferred deletion. It cannot appear as a separate window while updated
market advice is being displayed.

The advice uses the mining system already selected by the existing evaluation.
It does not choose the nearest system again, infer an extraction rate or run a
new community request. Stop, sell and exclusion decisions keep their priority.

The standalone summary retains the complete mining-and-sale instruction.
The sheet keeps the acquisition rule before a missing-source diagnostic:
ore extracted in the acquisition target earns no merits there. A missing or
unusable support name does not establish why the evaluation has no usable
mining support.
