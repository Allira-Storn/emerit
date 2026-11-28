# Recorded BGS missions by faction

The Recap screen's default BGS view covers recorded work for all named factions,
including factions outside the squadron. **Merits and factions** shows its global
summary; **Factions (BGS)** provides an optional local faction filter. No followed
faction is required to read this personal work. The followed faction in Strategy
still has its own independent purpose.

In **Factions (BGS)**, choose **Missions by faction (N)** to inspect the dedicated
mission hand-ins and their effects. This consultation does not change the
followed faction, squadron targets or Discord alerts. The period remains shared
between the two Recap tabs; Mining sessions keeps its own period.

Select a named faction, then open its hand-ins. Each hand-in counts once for
that faction even when several effects or systems are recorded. One hand-in
can affect several factions, so the faction counts must not be added together
to obtain the total number of hand-ins. The issuing faction is shown separately
and is not assumed to be affected.

Recorded influence steps describe mission effects, not a measured change in a
faction's influence. Their amount, direction and affected system can be unknown
independently. A known amount with an unknown system is retained; an absent or
invalid amount does not become zero. The separate unattributed-effects view
also includes hand-ins with both named and unnamed effects. Coverage describes
only the available journals, not everything that happened in the game.

**Share these missions…** opens a separate personal mission report for the
selected faction through **BGS recap**, the personal BGS destination, never
through **BGS bot**. Its faction, period,
calculation time, signature and message language are captured with the displayed
results. Copying or sending that preview uses its displayed message even if the
Recap selection changes afterwards. An obsolete destination or language refuses
the action rather than silently retargeting that message. Nothing is posted
before clicking Send. This destination starts unlinked and does not inherit or
fall back to the previous combined Recap webhook. Its signature is shared with
Powerplay recap and configured only once.

The separate [full BGS recap](bgs_faction_recap.md) covers the other action types
already attributable to named factions. This mission-only view does not replace
that recap or estimate influence outcomes. A malformed retained event that prevents the
existing full calculation still produces an unavailable recap with an error;
it is not presented as zero missions or a successful partial calculation.
