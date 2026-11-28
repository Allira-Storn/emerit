# Bounded Destinations worker diagnostics

## Decision and scope

The regular Destinations page has a dedicated reader. A long personal Recap or a request for filter choices can
run alongside it. When the ranking writer owns publication, the page can read the last complete, verified
publication through a SQLite snapshot and show its calculation date. The usual refresh checks the current context
again. Both reads keep the page number, sort, filters and request that produced their result.

Use the existing WARNING logger to distinguish waiting for the view worker from time spent inside its callable. This applies only to `table` and `table_first_paint`. It adds no query, snapshot, recalculation, retry, outbound request or persistent diagnostic store. The returned object and the existing business-exception policy remain unchanged.

The diagnostic follows the exact queued callable, including replacement of pending work. A replaced callable produces no summary. When WARNING is disabled at submission, no timing wrapper is created. A raised business exception keeps the existing error path and produces no new summary; a returned error dictionary is still a return, not proof of a successful read.

## Meaning of the warning

The fixed message is `Slow Destinations worker: queue_ms=%d compute_ms=%d suppressed=%d`. Its only arguments are three nonnegative integers:

- `queue_ms`: submission to the start of the callable, including submission lock contention.
- `compute_ms`: time inside the callable, not SQL time.
- `suppressed`: slow summaries suppressed since the last reservation, capped at 65535.

The threshold is 500 ms from submission to callable completion, compared on the unrounded monotonic duration. Millisecond conversion happens afterwards. SQL page/count, decoding, live-lock attribution, result admission, Qt delivery and painting are not separately measured. A task that has not returned has no summary yet.

The new message contains no task ID, system name, address, path, query, filter, sort, row content, payload or exception text. The standard logging prefix still contains its timestamp, level and static logger name. This closed vocabulary applies only to the new warning; existing error logs retain their previous behavior.

## Ordering, resources and frequency

Deliver the unchanged result before attempting the warning, on the worker thread and outside its queue lock. Delivery of a signal does not prove that Qt has processed or admitted it. No temporary read resource is deliberately transferred by these callables; its closure is attempted before return. Ordinary paths must close their resources, but a failing cleanup cannot guarantee physical closure. Durable owner objects are not closed by this diagnostic, and no new cleanup behavior is introduced.

A short process-wide lock reserves at most one warning every five seconds across workers and windows. Read the monotonic clock while reserving, then release this lock before logging. A failed handler still consumes its reservation. The limit applies to reservations, not physical writes: a paused worker may write after a later reservation has already written. There is no cross-process limit and existing warnings are outside this budget.

Diagnostic failures, including those from its clock, logger-enabled check or handler, are suppressed without replacing the business result. The business callable itself is outside those guards.

## Limits and validation

Logging remains synchronous. Disk access, rotation or the logging lock may delay the worker and its next task, and may affect other logger users or the GIL. This cost is excluded from the current task's two durations and can increase the next task's wait. No zero-overhead, maximum-latency or successful-write guarantee is made.

Synthetic tests cover closed message content, raw threshold boundaries, coalescing, process-shared reservation limits and interleaving, delivery order, diagnostic failures and preservation of business exceptions. They do not establish personal performance or the cause of a reported delay. Further SQL instrumentation would be a separate change if the callable duration warrants it.
