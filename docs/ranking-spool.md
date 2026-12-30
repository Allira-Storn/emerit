# Destination ranking transport

The window's native evaluator prepares or revalidates every candidate under the same captured
context, before sorting compact keys and file
offsets with Python's stable ordering. Stored window, local and command-line
rankings use a versioned evidence projection for their lists, complete row
details, filters and Strategy consumers. Full system sheets and command-line
JSON retain the complete evaluated candidate; the public list encoder defaults
to full evidence for existing callers. Two private temporary files in Emerit's data directory
carry provisional and final length-prefixed frames; neither is exported or
logged. Their contents can include personal observations; they never live in the
game journal directory. On Windows the standard library requests delete-on-close;
failure of cleanup or an unusual crash must not be treated as proof of deletion.

## Recalculating changed destinations

Every global job rediscovers the eligible systems in its SQLite read snapshot. The first job after
upgrading from a version without dependency tracking calculates each row. Subsequent jobs compare
their settings, rules, fleet calibrations, shared observations and local source changes with the previous
calculation. A different ship profile, for example, can change the best ship throughout the ranking.

Schema 80 records a committed revision for each changed system or port and for shared inputs. Repeated
changes to an owner replace its revision. Moving a station records its former system as well. A destination
can depend on a nearby mining support system, a measured trade origin or other eligible suppliers.
The comparison includes possible competitors to the previous winning offer. A change to a galactic commodity
mean invalidates estimates that used that mean. Collection bookkeeping and moving a column do not affect scores.

Each calculated row records when the passage of time could change a decision or its explanation. Examples
include a quote crossing its freshness threshold, the end of a daily focus bonus and the expiry of a carrier
observation. A sale with actively refilling demand is recalculated. Otherwise, when the inputs still match,
Emerit checks the stored row against its original SHA-256 digest and updates elapsed-time fields from
their observation dates. New, changed and unverifiable rows go through the full evaluator. All rows
enter the same sort, validation and atomic publication. The local diagnostic log reports the numbers
evaluated and reused.

On Windows, a completed job also writes a bounded private dependency index, `ranking-inputs.cache`, beside
the database. A Windows user-profile receipt protects its digest. On restart, the reader verifies the
receipt, database file identity, ranking head, context, payload and checklist signature before using
the index. An interrupted write leaves the previous complete file available. The next write replaces the
single staging file. The seed contains neither the index nor the profile's revision history.
An unavailable index triggers a fresh evaluation. The existing historical display remains available while it runs.

When modifying the evaluator, bump `_POLICY_VERSION` in `app/ranking_checkpoint.py` for changes to scoring
semantics, dependency coverage, time boundaries or the checkpoint format that are outside the existing
rules, derivation, checklist and projection versions. Interface-only releases can reuse compatible scores.

## Preparing the ranking files

Each frame is bounded, decoded and verified against its exact canonical bytes.
While sealing a native file, Emerit uses that verification to obtain the row,
its digest input and the evidence for its filters and activity medians.
Preparation before publication reads the file again and checks its evidence
against the captured ship and market selection.
All rows and their order are retained. The captured count, context, selection,
roles and digest still control atomic publication: mutation or corruption
refuses the new ranking. A confirmed commit remains committed even if temporary
cleanup cannot be confirmed, while an ambiguous commit is not reported as a
confirmed success or silently retried. The previous ranking remains available
only when it exists and is admissible.

For native files of at least 8 MiB, sealing also records a SHA-256 digest for each
canonical frame in rank order. Preparation uses the digest for that rank to read
the already verified evidence and check the current ship and market selection.
An unrecognised frame undergoes full canonical validation. The complete payload
digest and count must still match. Hashes belong to the outstanding receipt and
occupy 32 bytes per row, up to 3.2 MB for 100,000 rows. Small files and row
sequences keep the full validation path. During insertion, one worker reads and decodes
the next bounded batch while the SQLite writer inserts the current one. The
writer binds values decoded from the verified bytes, checks the number of rows
changed, and advances the complete payload digest after each successful batch.
Publication and retention share one transaction. An interrupted transfer joins
the worker before closing its file and rolling back the new head.

Projection version 1 retains all selected rows and the existing SQL scalar
columns, scores, activities, alternatives, market and role provenance, mining
receipt and explanation guards. It omits branches used only by fresh system
sheets, such as the full station, body and ring-option inventories. These are
not unknown observations: the ranking has a different explicit storage scope.
The exact same evaluator still computes the result, and a selected destination's
complete row detail is rendered from its retained row without another query.
Discarded branches are filtered before display materialization and deep copying;
their original evaluation cost is not removed by this change.

The row's `ranking_projection: 1` marker must agree with the run parameters and
the captured `projection_version` in its sealed provenance. Absence denotes the
historical full format; null, booleans, unknown versions and mismatches are
refused. Empty projected runs still carry their explicit version. The existing
canonical twenty-value digest authenticates the stored projection, not an
imagined reconstruction of the former full JSON. Old full runs remain readable.
Older executables that require the former exact proof shape refuse the new proof
instead of treating a projected row as a complete historical candidate. No
database schema or already applied migration changes.

The global ranking accepts up to 100,000 rows of at most 4 MiB each. The
disk-backed transport accepts up to 4 GiB of canonical frames and verifies
them one row at a time. The in-memory encoder accepts up to 1 GiB in total.
The incremental sort index also has a 128 MiB accounting
limit, and rejects unsupported or non-comparable keys rather than changing
their order. This additional limit can refuse an input previously accepted.
Deterministic capacity and invalid-candidate refusals wait for a change of input;
storage failures follow the ordinary retry policy. If several errors occur,
their precedence can differ from the list path without admitting a partial
ranking. Before writing, Emerit checks that 512 MiB remain free;
while spooling it rechecks that floor periodically, and before publication it
checks free space for twice the spool size plus 512 MiB. This is an observation,
not a reservation: SQLite, WAL, checkpoints or other processes can consume
more, and a disk error can still occur. The old head is retained on rollback;
an uncertain commit is treated as uncertain.

The incremental path does not retain every rich candidate, but its index charge
is not a hard limit on process memory. The universe, calculation memos, current
candidate and UI still consume memory, and a single row is materialised before
its size check. Both temporary files, the database and WAL need disk space.
These limits and synthetic tests do not prove the size, cause of a failure,
memory use or latency for any personal data.

Frame limits apply to the actual versioned rows being sealed and published.
If the complete selection exceeds its storage budget, Emerit refuses the
calculation before publication.

The long global calculation tracks changes to the actual departure rather than
the total live-event count. An unrelated event no longer discards an otherwise
coherent result. Departure changes, including a return to the original system,
still revoke it, as do changes to its configuration, selected markets or other
captured owners. Source data advancing during the calculation can leave the
complete snapshot marked as dated; the existing stricter checks for automatic
use, fresh reads and job continuity remain unchanged.

## Receiving a dated Destinations page

The Destinations screen can display a compatible dated snapshot while unrelated
database writes continue. After reading its rows or filter choices, the worker
opens a separate final read snapshot and reconstructs the effective roles,
fleet, settings, markets, rules and display context there. That snapshot must
contain the same ranking head and complete proof as the first read, and its
context must match the stored calculation. This establishes compatibility at
the final snapshot's first database read, not continued freshness at display
time. It never promotes a dated result to current use.

The response also retains its original in-memory owners. Relevant changes to
configuration, departure, roles, origin or language revoke a delayed response,
including a change followed by a return to the original value. A global store
attempt revokes older responses before storage starts, even if that attempt
later fails. A newer admitted response cannot be replaced by an older one just
because an unrelated update changed the broad ranking generation. Rejected
responses do not advance that ordering.

Automatic consumers, current comparisons, personal predictions and local
rankings retain their stricter admission. The dated presentation keeps the
stored calculation date and omits distances recomputed from the current
departure. The preliminary historical display remains a separate path that
does not wait for the global calculation lock. No retry loop is added.

While a recalculation runs, a fully displayed, nonempty page from the previous context can remain on screen
for 30 seconds between periodic reads. A new publication, a change in departure, roles, language or filters,
or a user request prompts a new read. An incomplete or failed historical read stays eligible for the next tick.
Periodic table reads pause while the window is hidden or minimised and resume when the table is shown again.

Default logging records closed refusal-stage and reason keys once per failure
episode, followed by a received recovery. It contains no context values, paths,
names, exception text or candidate data. This correction does not establish the
cause of any particular personal failure or reduce the global calculation time.

## An explicitly local ranking

The Destinations screen can calculate a separate, complete result for the
known candidate destinations within a selected radius of a known origin.
Evaluation still receives the full captured supporting context: the radius
limits destination selection, not nearby supports or observations used by the
calculation. Known candidates without usable coordinates are excluded and
counted; their location relative to the radius is unknown. The window states
the scope and snapshot time, keeps filters and sorting within this result, and
offers the global ranking separately. A completed local calculation does not
become a global ranking, alter its head or feed Strategy or automatic alerts.

The local calculation uses an isolated temporary SQLite database and reads it
only after all selected rows are prepared. It permits at most 8,000 selected
rows, 4 MiB per frame, 256 MiB of frames, and a 512 MiB private database,
with separate page and filter-choice limits and a 512 MiB free-space floor.
Its free-space check is not a reservation; other writers, SQLite temporary
sorts and memory used by the evaluator can exceed these amounts. A larger
radius can still exceed a limit, and a smaller one is not guaranteed to fit.
The temporary store is retired after use with bounded cleanup retries. A
process that exits before its worker finishes, or an engine without a local
view worker that owns a retired result, can leave temporary files behind even
after normal shutdown. Cleanup time is not bounded if filesystem operations
block.

The private result pins its origin and configuration. A newer request or a
change in those inputs revokes older work, while a coherent source snapshot can
remain visible as dated when the source data changes. A snapshot
time does not certify the freshness of the individual observations. The age
filter is reevaluated as time passes; without that filter, the visible age and
time-dependent explanations update from the retained rows without rerunning
the ranking. These guarantees and resource limits do not establish the runtime
or completeness of any player's data.


## Global status alongside the local result

The window retains the last admitted global status separately from the local result. Current scheduler facts do not establish the freshness of that status. A previous status and a current calculation can be shown together.


Context encoding checks printable ASCII strings with bounded string operations
instead of one Python accounting step per character. The fast path starts only
when the raw length fits the remaining byte budget, and charges one extra byte
for each quote or backslash. Other strings retain the previous bounded walk.
Canonical JSON bytes, context digests, type distinctions and all size, structure
and refusal guards remain unchanged. There is no cache between context reads;
settings, rules, roles and other mutable inputs are traversed on every call.

This reduces a measured cost of constructing one complete synthetic context.
It does not establish the duration of a global ranking, remove candidate
calculation or transport work, or change which stored results are admissible.


## A previous result while current verification is unavailable

The Destinations screen can display a persisted calculation as `historical`.
This state is separate from `current` and `dated`: current settings and
observations have not been verified against this result. It is available
without a previous in-memory table, including after reopening the window.
The ordinary current/dated admission and all strict consumers remain unchanged.

The historical reader receives the head, provenance and rows from one native
read snapshot. It checks supported proof and projection versions, head identity,
revision, count and snapshot date. An unproved legacy head is not admitted.
Following the change to merit attribution in derivation 42, the historical reader
also recognises the recorded combination of proof version 1, semantics 1,
derivation 41 and projection 1. It displays the scores and ships stored in that
run. Current comparisons and predictions still require the current derivation.
It uses the existing production limits, page limit and native decoder; this
is not a certificate against arbitrary database corruption, a byte cap on
each transferred cell, or a recomputation of the whole stored payload digest.

The visible context identifies the stored calculation date, power, origin and
pad. Complete ship and cargo configurations were not recorded and are stated
as unknown. Scores and explanations are saved facts, not a recalculation with
current rules or roles. Notes retain their original language. Distances and
radius filtering use the recorded origin, never the current position; systems
with an unknown distance remain included. If that origin was not recorded,
distance filtering or sorting is visibly refused rather than silently changed.
Without those filters, distances of unknown provenance are hidden.

Name copying and opening a current system sheet remain available. Historical
rows do not feed score-dependent contextual actions, automatic recommendations,
comparisons, activity predictions or the ledger. The normal detail is replaced
by a historical-context explanation. Existing request, language, filter, origin
and source-ownership fences still prevent a late response replacing a newer one.

A failed filter-choice read can request history directly. A table request makes
at most one historical attempt after an exception or an unavailable current
page, without an additional current-head/context reconstruction. This adds no
network request, timer, retry loop or shared cache. A historical read avoids
current-origin lookups and current-rule tooltip or score projection.
A native observation that no ranking exists keeps the original empty-base
explanation and Settings action instead of attempting history. Present, unknown
or invalid heads do not gain that exemption.

At the default logging level, WARNING records contain only closed stage,
reason and fallback-outcome keys. Each distinct closed outcome is logged once
in a failure episode, which continues through errors, unavailable pages and
historical display. An actually received current/dated result ends the episode
and emits one INFO recovery record. No exception text, settings, system names,
paths, SQL or candidate data are included. These diagnostics and the synthetic
reproduction do not certify the cause or duration of a particular personal run.

## Publishing a global ranking

After closing the snapshot reader, the evaluator checks each row's ship catalogue,
market selection, projection and role fingerprint against the captured inputs. It
reconciles the number and digest of the checked frames with the sealed receipt.
Other jobs can use the application writer throughout this pass.

The automatic scheduler reserves one worker for the global ranking until its run
has been recorded and its completion callbacks have returned. Journal derivation
and due network jobs can proceed on the ordinary scheduler. Their observations
can date the pending snapshot. After publication, observation-triggered ranking
requests share a minimum delay of ten minutes or the configured ranking interval,
whichever is shorter. A change to a player's settings can request an earlier run.
Shutdown interrupts evaluation at SQLite and spool checkpoints. The collector
keeps its heartbeat until the writers it has admitted and all scheduled work finish.

At startup the collector waits up to 15 seconds for its SQLite writer. If that
wait expires or is interrupted, the collector cancels the writer before giving
it any work. A call already inside SQLite can still take time to return. The
writer checks for cancellation after taking the write lock and before committing
initialization. It closes its own connection even if it signalled readiness just
as the caller gave up.

If startup fails while the scheduler or heartbeat thread is starting, the
application skips the join only when it can confirm that the thread never
started. For a registered thread still waiting to run, the existing shutdown
worker waits for entry and completion outside the window thread. During shutdown
the heartbeat checks the recorded owner before renewing. This check and the
write are separate operations.

Publication still uses one immediate transaction. It checks the current inputs and the
previous head under the write lock, then decodes the native spool in batches of up to
128 rows and 4 MiB of frames (a single maximum-size row also carries its eight-byte
header). Each batch binds the ranked values to SQLite and contributes those bindings
to the final digest. The writer checks the pending manifest, head revision, row count
and digest before sealing. Retention runs in the same transaction. Other connections
can read the previous complete table up to the commit. A failed insertion or purge
rolls back the new table and releases the writer.

For an automatic publication of at least 32 MiB of canonical frames, the owned writer can
temporarily raise SQLite's default page cache from 2,000 KiB to 32 MiB. The writer first
validates the sealed receipt, and leaves a custom cache size alone. It verifies the
effective setting and restores the original value after commit or rollback. If restoration
is still unconfirmed after the receipt step, the scheduler retires that connection under
its job lock. A committed table remains readable from disk.

The local `publication_storage` event uses the calculation trace and a Unix start time
in nanoseconds. Each offset is in milliseconds from the same monotonic start. It records
the request for the write transaction, acquisition, header creation, insertion of all
rows, sealing of the payload, pruning, return from SQLite commit, end of writer cleanup
and receipt of the publication. An unavailable offset is -1. The outcome distinguishes
a published receipt, a committed transaction awaiting a receipt, a rollback, an unknown
commit outcome and other failures. Logging occurs after the scheduler releases its writer.

The collector records `collector_lock` when its request for a write transaction takes at least 100 ms
or SQLite reports a busy lock. It records the request, acquisition and terminal transaction times in Unix
nanoseconds. The elapsed wait uses a monotonic clock. The retry count and outcome distinguish a slow
acquisition from repeated timeouts. The collector emits the event after notifying the batch's receipts.
These timestamps can be compared with the ranking publication to measure the delay another writer actually
experienced. SQLite can release its write lock before its commit call returns.

During validation of projected ranking rows, the evaluator also collects the raw filter keys and the exact activity counts and medians shown by Destinations. It uses the evidence decoded for the digest check. The writer can include this optional metadata in the run header after confirming the row digest and count. Both the metadata checksum and the stored proof refer to that digest. The reader still checks the publication and display context before delivering the menu.

At most 1,048,576 numeric samples are retained for this calculation. Label, encoded summary and run header sizes are also bounded. Earlier runs, oversized results and unsupported or damaged summaries use the same row-based aggregation. Presentation terms and menu order are applied when the values are read.
