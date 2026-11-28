# Destinations distance filter

The Destinations page computes a distance expression itself and uses it in both
the page and its filtered count. When a maximum distance is set, this owner
admits an internal SQL predicate that can avoid evaluating a known distance
twice. The stored distance and the live deterministic distance with its stored
fallback are the only admitted expressions. Other callers of the shared filter
retain the previous predicate, including when they supply identical SQL text.

The two forms select the same rows for a deterministic distance and bound
limit, including unknown distances. Their scalar SQL values and evaluation
order can differ, so the equivalence is limited to row selection. Invalid
coordinates and other SQL errors are not converted into missing data. The
sort, candidate run, filters, and reference ownership remain unchanged.

One earlier bounded synthetic observation found fewer distance-function calls
and a lower combined duration for one sort, with no improvement for another;
it is not a measurement of a player's database or of total interface latency.
