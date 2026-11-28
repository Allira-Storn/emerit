# Retained system sheets

The window retains received system-sheet values in RAM. Returning to a compatible
sheet restores its content and reading position before requesting any due local
update. No extra refresh control or network job is introduced.
A compatible guide that is still fresh is reused on return without repeating
its calculation.

Evaluations and rankings are dated photographs, with their own capture times;
individual prices and observations retain their dates. A retained guide whose
source is uncertain is explicitly marked as such while a local update is
attempted, and dependent commands stay disabled. Reusing a RAM epoch rejects
known superseded responses but does not prove that another process has not
changed the database. Ranking-dependent automatic decisions require their own
source admission; this does not promise continuous atomic freshness.

Potential here, Landmarks and the Cycle and Time facts are composed with the
guide's received interface and game-term context. The effect in the cycle's
control-point provenance retains its term metadata through the facts and
Landmarks paragraphs: HTML can show its tooltip, while plain text keeps only
the visible word. This uses the existing retained values and does not change
reference selection, score calculations, observation dates or cache limits.

Powerplay details retain their complete Strategy cards, including typed messages,
metrics and reasons. Each restored value is independent of the active view and
of other reads from the cache. The original interface and game-term context,
observation dates and calculation dates stay with the received detail. This does
not extend its local freshness interval or retain unsupported message classes.

Outer reading restoration follows the current layout transaction, so a temporary
shorter scroll range does not discard the saved position. The temporary request
ends after that transaction, including when the new page remains shorter. User
input, navigation and window changes cancel it before it can move the page again.

One cache holds up to twelve target and context ensembles. Its global logical
limits, shared by all retained targets, are 1,000,000 typed nodes and 16,000,000
string characters; byte values count against the character allowance too. The
cache evicts the least recently used ensembles as needed to keep within these
bounds. The limits do not guarantee retention of twelve large sheets. These are
storage limits, not a measurement of total process memory. Unsupported or
oversized values remain available in the active native view but are not retained.

After guide calculations have finished, the window can retain a private
projection of a recognised combat activity that omits individual passages and,
when its shape is recognised, historical equipment profiles. Its current profile,
summary, coverage, groups and selected references remain in the retained guide;
the active received data is not mutated. A marker identifies this partial detail,
and combat calculations and full reports reject it rather than treating omitted
history as empty. The
separately acquired combat report still uses its own complete snapshot and may
exceed its own cache budget. Unsupported, cyclic, oversized or ambiguously
shared structures fall back to the existing conservative retention path.
This projection does not change the cache budgets, invalidate fresh data less
strictly, or guarantee a cache hit or a particular return time.

Source changes are tracked separately for each system and projection. Powerplay
updates leave unrelated guide calculations valid, while changes to a shared
source still invalidate all affected projections. This metadata retains up to
32 system addresses and ten fixed projection domains. Forgetting an address
marks its retained values as dated and prevents earlier replies or commands from
becoming current again.

Data admission and current presentation are separate. A warm return keeps the
original worker receipt and its deadline, and binds the presentation to the
current navigation. Old workers, links and menus do not become current responses.
Profile, language, source and write changes invalidate affected values while
keeping dated facts readable. Drafts, write handles, pins and history remain with
their existing owners.

The system-name copy beside a sheet title can be used while its calculation is
pending or after a correlated failure when the name is known. The presented
name and its captured navigation are kept separately from the guide result;
the click checks that navigation against the current in-memory target. A warm
return binds the restored title to its original admitted request. A changed
target or unknown name cannot fall back to the previous sheet. Copying starts
no guide calculation or database read and grants no other sheet action.
An older pin that stores exactly its numeric address as its name is ambiguous:
its label is retained in the pins list, but its reopened name is unknown until
independently established. A known numeric system name from a separately
attested source is not rejected merely for being numeric.

The activity banner reads the current in-memory snapshot. Powerplay keeps its
visible local check every sixty seconds, including corrections with an unchanged
observation timestamp. A return does not change observation or calculation dates.
BGS commands require the controller's current confirmed facts and retain its
generation, error and revision checks. Retained data never confirms a write.

The cache is private to the window and is cleared when it closes. It does not
alter journal retention, database schema, automatic alerts or sharing scope.

The native tab-return path restores a compatible guide before scheduling a new
calculation. Journal notifications and successful derived jobs identify their
affected projections. Mining-site scans invalidate local Markets coverage;
merit receipts do not reload unchanged market or ground observations.
Ground derivation and local mining presence are qualified by bounded records of
actually committed source events. Missing provenance or a real shared source
change still invalidates conservatively. BGS advice changes affect the guide
and Powerplay assessment, not independent market or deposit observations.

The selected estimate ship belongs to guidance and combat advice. Its change
does not replace the physical ship, cargo or landing-pad context used by other
panels. Physical context changes revoke old panel actions immediately, and a
retained view never authorises a stale command.

After a ground observation is saved, its survey reload uses a separate worker
so that it does not wait behind unrelated system-sheet calculations.
Commands still require an applicable survey, and saving is acknowledged only
after the write commits. This does not remove database contention or the cost
of processing a large harvest history.

The local mining guide resolves the followed faction using an indexed Unicode
key. An exact spelling wins. Other spellings are ranked by the number of current
presences, with descending binary spelling breaking a tie. The lookup includes
older rows and rows inserted by SQL writers that omit the key.

The guide reads optional destination comparisons only when this process has
published a ranking eligible to supply them. A positive check still requires
the usual snapshot and freshness checks for each comparison. The Destinations
screen can independently show its last dated publication.

## Reading a sheet during updates

Each guide reads the activity assignments and checks them again before showing the result. Successive guides can reuse the three historical ship selections while their journal revision and source database match. They can also reuse up to 8 MiB of validated equipment and other fleet observations. Each use counts against the new read’s limits and returns a separate copy. A later vehicle launch or an observation leaving the 31-day reference window is evaluated at the time of the new visit.

Opening What to do on a cold sheet loads the local guide and displays the estimates, mining advice and local
instructions it has received. The measurements section indicates when combat and rare-goods history is loading.
The complete guide replaces the first result after checking the system, language, fleet and data revisions again.
Opening Powerplay and BGS directly uses the same local guide. An independently observed detail and its strategy
dashboard share one set of observations inside the same SQLite read transaction.

When revisiting the same system and display preferences, the Powerplay tab can show a previously displayed detail
while it obtains fresh observations. Its notice identifies the previous result. Targeting controls wait for a
fresh result and the fleet-specific estimate requires its own current ranking. Reconfirming the same local BGS
instructions updates their panel while preserving an in-progress sheet read.

## Local navigation timeline

The rotating application log records navigation at the default INFO level under
`emerit.navigation`. Each visit identifies the screen, facet and system address.
Returning to the same system after a detour starts a new visit. A process session,
event sequence, monotonic timestamp and wall-clock timestamp locate each event.
The system address can be matched to its name in the local system catalogue.

A reader keeps the request and visit that queued it, including after navigation.
Queue, start, finish, UI delivery and callback completion have separate records.
A queued request replaced before execution has a cancellation record. An engine
event includes its kind and the current visit so source changes during a read can
be located. Receipt of a callback alone does not prove that its result was admitted.

A guide or Powerplay detail records its admission when accepted. A superseded
request or a rejected source revision records the reason on the original read.
On What to do, Merits and mining and Powerplay and BGS, `ready` marks when the
selected document has been populated. A separate `paint` marks its first visible
paint, including a Powerplay chart. Scrolling may place the entire strategy
detail below the BGS header. In that case it can be ready before it is painted.
Both records identify fresh, cached or previous content. A `partial` record on What to do identifies the local
guide before activity history arrives. The complete guide records its own ready and paint times. A jump on the
Here screen starts a visit for the new system. A native BGS goal read records its queue and duration with the
owning sheet. Repeated paints of the
same state in a visit are coalesced. The calculation records stages for local
estimates, rare and combat history, BGS goals and destination comparisons.
The local log on the Collection screen can be read in session and sequence order.
`visit_ms` measures elapsed time from selection. On `start`, `duration_ms` is
the queue delay. On `finish` it is the calculation time, and on `receive` it
is the handoff to the UI thread.

On Powerplay and BGS, `surface_ready` and `surface_paint` name the text, the tracking box or a particular
chart (counters, Powerplay progress or faction influence). Each visible paint carries the request that
prepared that surface, including when the player scrolls to it later. A local update with no associated
reader carries request zero. A matching detail read records `verified` with its own request number.
If a guide changes only the text, the tracking box can repaint while the text is still below the fold.
The text records its paint when its own viewport comes into view. The `qualification` event records
whether the displayed detail is admitted or retained from an earlier reading.

On Strategy, the personal recap uses the same reader as the Here recap. If its inputs change during a read, the visible Strategy screen requests a fresh recap. Returning to the screen also resumes a missing recap. The `strategy_activity` read records its queue and calculation times. The recap value records separate `surface_ready` and `surface_paint` events, without logging the player's totals.

On What to do, `todo_verdict` records when the admitted verdict word is ready and when its label receives a visible paint. The document retains its own ready and paint events, including a later paint after scrolling. A cached verdict uses the original system's guide admission. A valid guide completed for an earlier visit to the same system is identified as retained when shown on the current visit.

When What to do or Rules here first opens with an incomplete activity history, the ranking can yield for up to two seconds between batches while the visible sheet reads the detail. A partial document, including one retained from an earlier visit, remains readable during that time. Leaving the visit or receiving the complete detail ends the priority. If Rules here needs you to select an activity, the ranking resumes as soon as the choices are ready. Hiding the window suspends the wait.

When a second system needs mining estimates, the guide can reuse the previous sheet’s ordered journal
events. The engine keeps one sequence with an estimated size of up to 64 MiB. It checks the journal
revision in the same SQLite snapshot as the estimate. An insertion, correction or deletion changes
the revision in the writer’s transaction. Prices, sales, derived sessions and squadron information
are read for each estimate. Older databases and larger histories use the ordinary journal query.

Local prices and the system guide can be read in parallel when Markets opens. The board uses its own
confirmed station selection. The guide continues to update the surrounding advice and station details.
Switching to Rules here can use the complete guide already in progress for that system.
Leaving the system retires that guide's pending read. Its SQLite queries and personal history calculations
check for departure and record `system_left` against the original visit. Returning to the same system
starts a new visit and can display a previously received guide immediately.

On the Markets facet, `ready` dates the local board and `paint` dates its first
visible table or empty result. The read of nearby offers has its own admission.
A local read records separate durations for local facts and the nearby cache lookup.
A prepared board, a restored cache entry and a result already present in the widget
have distinct states. Rules here dates the selected guide document and its first
visible paint. Both facets keep the visit open while their content is below the
viewport. A departure can therefore have a ready time and no paint time.

On the Strategy screen, the dashboard, faction list and Recap tile report their
own request and acceptance times. The dashboard dates ranking admission, observation
reads and card calculations separately. If the engine has no current publication to
offer, the dashboard starts with an independent snapshot. The ranked and independent
cards share a snapshot when an eligible ranking is available. The Recap tile verifies
its request, period and generation before displaying the result or an error.

When the inputs for Now or Plan change, queued requests for the earlier inputs
stop before opening a ranking reader. An active request checks for replacement
while SQLite reads observations and between card calculations. The timeline
records an interrupted phase as `source_revision`. The last received cards stay
available until the new request completes.

Now, Plan and each section table have distinct visit IDs. The board logs when cards
become available and when Qt first paints them in view. Returning to a board uses
its existing calculation date. A periodic reply matching the displayed cards records
a verification. A new visual revision records a new ready time and a visible paint.
Reader, phase and callback durations also include CPU time on their executing thread.

While Now or Plan is visible, a ranking batch can yield for up to two seconds while the board reads its observations and builds its cards. The log identifies the board request that received this time. Hiding the window or leaving the board wakes the ranking. Its next batch can advance even during a long read. Ranking admission and publication keep their usual scheduling.

## Mining advice while reading a remote Powerplay detail

When the player's last known position is in another system, the Powerplay and BGS facet keeps the accepted
mining estimate and its original timestamp. Its periodic local detail read also checks the observations
behind mining advice. This includes the system, its factions, stations, ground and ring evidence, mineral
prices, price validity at the configured age limit, journal and fleet revisions, and market selection.
The local guide and its initial source check read the same SQLite snapshot. The later check runs on a
private read connection. The navigation timeline records the duration of each `mining_inputs` phase and
whether the periodic check found unchanged, changed or unavailable evidence.

A change notification, a different local reading, the focus-day boundary or the weekly tick makes the
guide due. Opening Merits and mining from the remote detail also requests a calculation. Its dated
document remains readable while the new one is loading. An incomplete source check, an unverified ship
or market selection, and a remote trade quote awaiting verification keep the regular guide checks.
Powerplay counters, the BGS objective and on-site session clocks retain their own update paths.

While Merits and mining is visible in another system, the sheet checks these inputs on the local guide worker.
The next check is due a minute after the previous reply. Closing the sheet or leaving the facet cancels it.
The accepted date, ship selection, scroll position and open quote detail are preserved between matching checks.
A changed or unavailable reading revokes the old quote action and requests a complete local estimate.

The check includes effective prices and provenance from the destination market calculation, direct freshness
bands, demand recovery, valid extraction-site observations, the player's calibration sites, the nearest front
line and all eligible acquisition origins in reach. An unselected origin can gain a hotspot or enter range.
Oversized source sets use the ordinary full calculation. Checks and complete guides both record their timings
in the local navigation log.

Every scheduled job delivered to the window has a timestamped start and finish in the local navigation log. The finish records elapsed time and CPU time on the window thread. The entries carry the registered job name and its running or finished state. The current screen and visit tie these times to the player’s navigation.

Completing a job updates collection status immediately. The window reads any outstanding squadron updates when you open Squadron or the Powerplay bot in Settings. Either public bot also receives the latest automatic alert and report status. Personal recap channels have their own controls. Repeated notifications while the relevant controls are hidden require a single read on return. A failed status read disables the previous attempt’s decision buttons until the latest attempt can be identified.

Hiding or minimizing the window suspends requests from the Strategy screen for its dashboard, Recap tile, faction list and current table. A dashboard read already in flight is retired. Its reply can no longer replace the retained cards. Source changes can still withdraw an outdated personal estimate. On return, the selected Strategy page shows the cards it already holds and requests any due updates. Restoring the window on a different screen leaves Strategy waiting until it is selected. Collection, publication and public reports use their own readers.
