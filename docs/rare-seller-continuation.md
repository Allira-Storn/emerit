# Bounded continuation of rare-market comparisons

The first visible estimate captures the ordered set of locally observed offers.
The player can explicitly ask to estimate at most sixteen additional offers
from that cohort at a time. The ordering remains the captured ordering when
the table is sorted. Changing a filter cancels that comparison; starting a new
one is explicit. Duplicate offer identities or a request above the existing
512-offer limit are refused rather than silently truncated.

Each successful batch has its own captured time, market evidence and buyer
coverage. They are separate snapshots, not a current or exhaustive account of
the market. Unavailable and changed quotes are examined but do not acquire an
invented rate. The existing rarity and request budgets apply to each batch.
Progress is recorded only from the validated attempted prefix of the response.

Earlier rates remain visible while their comparison is valid, but their sale
actions are not silently reinstated by a later batch. The player can estimate
an individual offer again to receive a new action through its normal checks.
The continuation does not start a network request or automatically repeat.

The worker verifies the market-selection metadata strictly in the same read
snapshot as the estimate. Two absent metadata entries can establish a valid
initial empty selection. A missing, malformed, oversized or contradictory
proof never becomes an empty verified selection. An initial estimate without
that proof can remain descriptive and explicitly warns that exclusions are
not guaranteed; otherwise it is refused. It cannot admit sale actions or a
subsequent batch. A later unverified receipt revokes an earlier comparison and
its actions. A valid initial proof
can be received by the existing ordered Main owner, with the original context
and identity rechecked after notification. A later change still requires its
normal revalidation; this is a dated admission, not a guarantee of real-time
market freshness.
