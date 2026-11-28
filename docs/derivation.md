# Derived journal data and concurrent writes

Emerit rebuilds visits, mining sessions, sales and related records from retained
journal events. The derived records and their freshness markers are replaced
in one write transaction; the journal remains the source of truth.

On an SRV login, the vehicle and the ship that carried it have separate holds. A position in the SRV on the
same system and body can connect two mining segments to one observed launch. The first segment can supply
the setup time and the segment ending in a return aboard can supply the return time. Only observed work
contributes to the rate per rig. A sale following an interrupted sortie retains its recorded merit award.
Its hourly rate stays unknown when the complete elapsed playing time cannot be established. A login without
an observed launch leaves the launch time and the initial vehicle cargo unknown.

The ground survey records confirmed resumptions of a numbered sortie as separate intervals.
Positioned harvests and screenshots retain the interval observed in native journal order. The
upgrade recovers intervals from previously numbered launches and can match surviving observations
to them. It preserves the player's edits, merged deposits and deletions. Recovering an interval
does not generate GPS readings or recreate missing screenshots.

A credit donation can finish just before or after its merit notification. When a nearby mineral sale
was expected to earn zero, its sale window and the donation window can admit the same award. Emerit
groups the net counter increments and completed donations at that docking. Equal credit amounts and
separate awards can establish the donation rate. When the time or amount identifies a separate sale
payment, the sale keeps it. When one increment could still pay either action, its attribution stays
unknown. The personal recap uses the game counters. The live sale details can resolve a payment as
the windows expire while the commander remains docked.

The rebuild first captures its selected events, their native ordering fields,
focus, squadron and penalty readings under a SQLite write reservation. It then
releases that reservation while it calculates from the captured data. Before
replacement, a second reservation compares the complete captured inputs and
settings. An unrelated database commit alone does not invalidate the capture;
a relevant change refuses it and retries within the existing attempt limit.
The final sale law reads pledge and system state from the final transaction,
alongside the freshly replaced sales and donations. No publication success is
reported if a commit fails with an uncertain outcome.

The unchanged-data check takes its own write reservation to read a coherent
marker and fingerprint. Its existing journal fingerprint uses the maximum
event ID and the number of events: an in-place edit of an older event committed
before the check, without changing either value, may go undetected. This is
distinct from an edit concurrent with a rebuild, which is compared exactly.
Transactions can still wait for writers, and continual changes to relevant
inputs can exhaust the bounded retries; no particular latency is guaranteed.
