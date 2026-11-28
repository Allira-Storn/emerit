# Local mineral extraction search

On the Destinations screen, **Find where to mine** opens a separate local search.
Choose a known centre system, radius, exact mineral and mining method. The initial
radius is 50 light years. The centre is local to this form: it does not change the
player's position, global origin, ranking profile or saved ranking filters.
Return to ranking restores the existing controls. Opening a result's system sheet
does not request community enrichment.

The search includes the centre and systems exactly on the radius. It reads known
positions and mining evidence without requiring markets, prices, population,
Powerplay eligibility, landing pads or an existing merit ranking. Systems without
usable local coordinates are outside the spatial comparison. Results describe
the known local coverage rather than a complete survey of the galaxy.

Prospecting records are readings per event, not a count of distinct physical
asteroids: rescanning an asteroid is possible. Repeated mentions of the same
mineral in one event are reconciled only when their known values agree; an
invalid or conflicting value remains unknown. Known proportions are aggregated
without rounding each intermediate session. A true zero is separate from a
missing value. No reading is assigned to an individual hotspot from its ring
alone. Automatic thresholds and calibrations requiring distinct asteroids,
core frequencies and mixed-hold advice requiring an event-to-session link
remain unavailable until those relationships can be established. Independent
priors, ring observations and historical mentions retain their own provenance.

## Extraction and evidence

The two recommendation groups are **Comparable rates** and **Leads to check**.
A separate **Excluded** tab exposes rejected sites. Each table shows one leading
site per system; its detail retains every known site, including exclusions.
Comparable rates sort by tonnes per hour of the requested mineral. Leads sort
by recorded mineral presence, possible presence, then unknown presence. Within
each group, a hotspot of the requested mineral on the exact ring and a located
ground deposit not marked exhausted are equally targeted evidence. Other exact
compatible classes follow, then unknown classes; distance breaks equal evidence.
These are presence and compatibility categories, not estimated extraction speed
or a speed priority between methods. Reserve level remains a displayed fact,
without a speed multiplier or ordering rule. Prices and merit rewards never
determine this order. A ring-specific scan with no hotspot and an unknown scan
remain separate evidence states; body-level signals never prove a ring hotspot.

A historical rate is `3600 * sum(requested mineral tonnes) / sum(on-site seconds)`
over complete, comparable sessions. Its date label identifies the last session
in that aggregate, not a single session's rate. Each session retains its own
dated interval and numerator in the evidence. Incidental minerals are not part of the
numerator. An open projected session is not complete merely because the derived
row has an ending timestamp. Asteroid session time includes recorded prospecting
and pauses from the first mining event to the session's last mining event. Travel
and the approach preceding the first mining event are excluded. Ground sessions
use launch through return to the ship, including setup, transfers and return.
Historical ground rates apply to a body, never to an individual numbered deposit.

Asteroid references match the recorded cutting families and sizes, with their
full method coverage preserved. A mixed-method reference cannot prove the rate
of a single selected method. These signatures do not establish module counts,
engineering or a complete build. Ground references match the last observed
vehicle and keep the latest inferred active drill count separate from carried
capacity; measurements using a different count are not pooled. None of these
historical measurements promises the present extraction speed.

The mineral menu is the union of configured asteroid and planetary minerals,
including uranium and lithium. Method choice intersects the methods already
enabled in mining settings. It never enables a global method automatically.
An explicit mining hold setting takes priority over the last observed hold.
Unknown hold, cutting tools and vehicle observations remain unknown. Hold size
does not multiply a historical rate or establish loaded jump range.

No universal numerical extraction model is enabled in this tranche. The current
`[score.tons_per_hour]` table is empty. Mineral frequency, surface abundance and
hotspot priors establish possible presence, not a defensible mineral rate.
Compatible sites therefore remain useful leads even without a personal rate.
No cross-site historical rate is silently transferred to another site.

Unknown rates are absent values, never zero. The pure comparison contract accepts
zero only with an explicit target-intention evidence identity and complete time
coverage. Existing derived sessions do not prove that intention for an absent
mineral, so the reader does not manufacture such zero observations.

Ground availability comes from the existing ground owner's pure body projection.
Each deposit retains its identity, position, state, source and dates. One depleted
iridium deposit at number 17 does not exhaust a second deposit at number 17 or
the entire planet. An unresolved or matched screenshot is an observation, not
an additional physical deposit. Legacy ore lists without located children are
unlocated evidence. If all noted deposits are exhausted, further deposits remain
possible but no available stock is asserted. A body-level hotspot observation
never proves which individual ring contains it; a ring scan with no hotspot is
different from an unscanned ring.

A session with a known system and site also contributes a historical lead when
the site's scan is absent. Its exact site and session identities are retained;
current class and stock remain explicitly unknown. It cannot provide a comparable
rate through another site's class, hotspot or stock evidence.

## Read boundaries and retained state

One read-only SQLite snapshot covers the complete request. Tables are read in
chunks of at most 256 system identities, then the ground owner works from those
in-memory facts. There are no per-body SQL queries, personal journal replay,
sales reads or writes to derived tables. Current equipment uses the latest indexed
Loadout timestamp and bounded latest LaunchSRV vehicle field. Asteroid timing uses
only typed retained mining events from `trials.MINING_EVENTS` and arrival anchors,
bounded by the selected owner's system and interval in batches. Event identities
and native fractional timestamps are retained, while the owner's interval and
mineral totals remain the attribution source. No payload is replayed to recompute
mineral totals. A missing action interval, a mismatched total or adjacent owner
intervals sharing the same rounded second leaves the duration unknown rather
than assigning one action to two sessions. Ground timing remains launch through
return. A valid recorded zero duration is distinct from missing temporal evidence.

The query refuses an incomplete comparison beyond 5,000 spatial systems,
100,000 evidence rows, 32 MiB of encoded facts, or 1,000 ground facts on one body.
Sentinel limits detect overflow. Reduce the radius after refusal; the query never
advertises a best system from a truncated subset. Cancellation is checked during
SQLite execution and between fact projections.

Request, settings and data fingerprints identify every result. Changing parameters,
mining settings or relevant local data invalidates an outstanding response. The
previous result can remain visible with its old request and a clear stale state.
Hidden panels do not launch periodic searches. The existing ranking, sharing,
scenarios, migrations, retained events, network jobs and dependencies are unchanged.
