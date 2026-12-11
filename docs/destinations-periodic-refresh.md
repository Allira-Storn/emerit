# Destinations periodic reads

The Destinations ranking has a five-second window timer. When a nonempty current
page has been admitted with a known reference and the same visible query remains
active, the timer can defer the next ordinary local page and count read until the
30-second fallback. An in-flight read may carry one follow-up for a detected
departure change. The normal admission and error paths remain responsible for
every new result.

Filters, sort, pagination, explicit refresh and existing notifications retain
their own request paths. A live system name is an invalidation hint, not a proof
that a page is current. Explicit reference changes and an acknowledged reference
setting invalidate the shortcut. Returning to the ranking requests a read.
Pages with an active age filter, local results, historical or dated pages,
unavailable results and errors keep the ordinary periodic behavior.

An external database change without a notification may be observed later than
under five-second polling. The fallback is requested at the first serviced timer
tick after its deadline; queueing, locks, the read and admission take additional
time. This is not a guarantee that the displayed page is current or that an
update appears within a fixed time. The ranking's displayed date describes its
calculation, not the last page read. The benefit depends on how often a current
page remains eligible; no production performance improvement is asserted.

When a ranking is published while another screen or a local search is open, the window remembers that
the filter choices are due. Multiple updates are combined when the player returns to the ranking or restores
the window. A local ranking continues to use its own immutable choices. The job indicator follows the engine
during navigation. The independent historical page can appear while current choices are being checked.

The choices and normal page share the Destinations reader. A filter read already running when the player leaves
can finish. If its reply arrives during the absence, the next visit checks the choices before requesting the page.
Periodic polling waits for the outstanding choices or normal page. Explicit changes to the departure, profile
and publication still revoke or refresh their results through the ordinary handlers.

On a new database, opening Destinations before its first ranking shows the default display without saving a filter
or a column selection. A filter chosen by the player can still be saved before the first result. Receiving a normal
ranking page preserves the existing first-use column selection and filter migration.

While the first global calculation is running, a visible Destinations screen can show systems within 25 ly of
the departure. This requires known departure coordinates and a confirmed absence of a saved ranking. The preview
uses the local ranking calculation with the player's ship configurations and filters. The global ranking replaces
it automatically when published. Choosing a local ranking or returning to the global view takes precedence for
the rest of the session. A hidden or minimized screen reads the new table when the player returns.

## Ranking after restart

Each new session recalculates the global ranking. A compatible saved ranking can be viewed with its date during
the calculation. The session checks the selected fleet, calculation settings, sources and publication before
using a result for current personal estimates. Matching fleet assignments alone do not establish freshness.

With a previous ranking in the database, the first fleet read keeps the scheduler's ordinary startup deadline
of 15 seconds. Without a previous run, the initial receipt can request a calculation after two seconds. A manual
request or a change already queued keeps its reason. A ranking already in progress can use the initial receipt
when its stored inputs cover that exact fleet generation. A later fleet change or database replacement can still
request a separate calculation. The local log records the first fleet receipt and the trigger of the actual pass.

The final fleet check reads the committed roles, effective settings and market selection together in a WAL
snapshot. After releasing that snapshot, the publication transaction reads the inputs again and verifies the
ranking head and its owners. A concurrent collector update can therefore produce a dated ranking. A contradictory
fleet or market selection keeps the previous publication. The local timeline distinguishes waiting for the engine
writer, reading the fleet and acquiring the SQLite write transaction. A refused fleet read records a closed reason.

### Filter reads during a visit

The global filter worker checks the selected publication, reads the values and medians, then validates the result again.
Each wait for the ranking writer is bounded at 200 ms. A busy writer leaves the displayed page and its actions under
their existing admission. The next visible refresh retries the menus. A filter, page or sort gesture can request a page
on its own worker. Leaving the ranking interrupts the private filter reader and retires that request, including replies
that arrive after returning to the same screen. Local rankings keep their own completed filter statistics.

The local navigation log records `choices_acquire`, `ranking_lock_wait`, `choices_values` or `choices_cache`, and
`choices_validation` with the request and visit. A deferred menu records `writer_busy` and a retired one records
`screen_left`. Table `ready` records when admitted content is available. Table `paint` records its first visible
paint in the viewport or empty-state widget. The saved first page has its own request and keeps its historical status.

Within `choices_values`, `choices_summary` checks the values recorded with a published ranking.
`choices_rows` measures the full read used for earlier runs or an unavailable summary. Both paths
return their values through the same final publication check.
