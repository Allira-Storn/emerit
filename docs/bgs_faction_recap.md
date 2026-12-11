# Personal BGS work across factions

The Recap screen includes recorded BGS work for every identifiable faction in
the available journals. A followed faction is not required. The screen presents
the Powerplay and BGS personal documents separately, including periods with no
Powerplay merits. The BGS part uses the same received facts and period, with its
own personal destination and language.

Leaving a pending Recap, opening Mining sessions or selecting another period cancels the superseded fact read.
SQLite checks for cancellation as it scans the journals. Opening the Recap again requests the selected period.
The cancellation applies only to the screen's read. Personal report previews and sends own their requests.

Mission effects identify affected factions independently of the issuing faction.
Completed missions retain their recorded favourable, unfavourable and unknown
influence steps. A single hand-in can affect several factions or systems: it
counts once in the total action count, once for each affected faction,
and once for each affected system. These counts must not be added together.
The detail associates each effect with its faction and system, so opposite
directions in different systems stay distinguishable.

The recap also includes the action types that can already be attributed to factions: failed or
abandoned missions whose issuing faction is known, redeemed bounty and combat
bond amounts, station purchases, positive trade profit, exploration and biological-data sales,
and murders recorded in a faction's jurisdiction. Jurisdiction does not prove
the victim's faction. Previously identified power agents remain separate.

**Station purchases** total the credits spent in each faction and system during the selected period. A purchase
uses the recorded total, or the unit price times quantity when the total is absent. The detail shows the supplier
port when the docking and purchase identify the same market. The faction filter includes only purchases attributed
to that faction. Recorded spending carries no influence estimate.

**Construction site deliveries** in the all-factions view group the tonnes of each commodity by depot.
The supplier and the construction site may be in different systems. Deliveries do not add to a faction's spending,
mission or influence figures. The personal BGS preview includes the same deliveries for the selected period.

Station-based attribution requires a received owner consistent with the current
location and docking history. An old docking before a later jump is not proof
of the new station's owner. A valid docked Location observation remains useful
even when an older docking was also recorded. Unknown ownership, location and
amounts remain independent. No current community ownership is substituted for
a missing historical journal fact.

The action count describes distinct recorded events, not effective BGS effort.
A known zero and an unknown amount remain distinct; a recorded sale with no
positive profit does not become a negative influence effect. The recap does
not infer allies, enemies, strategic intentions or the player's actual effect
on a faction's influence percentage. Collective influence observations remain
separate context, available through their existing system view.

Changing the faction displayed in Recap is a local reading filter. It does not
change Strategy's followed faction, targets, public alerts or the all-data personal
report. **Share this faction's report…** explicitly previews that faction's
work over the received period. The preview captures its faction, signature,
message language and calculation time; later changes in the page do not alter
the message already displayed. Nothing is sent before the player's Send click.

The default view and the BGS part with **All data** cover all factions with
recorded actions. Actions with an unknown faction remain visible as a separate
count and detail in the BGS report; they are not treated as absent work.
A mixed action can have both named and unknown parts, so these counts are not
added together. The existing squadron-targets report retains its separate, explicitly restricted scope.
Messages reserve space for the BGS summary before optional detail. When Discord
limits shorten the detail, the report states how many rows remain in Emerit.

These previews use **BGS recap**, never **BGS bot** or its automatic public
digest. Only the displayed BGS document is copied or sent after an explicit click.
Its captured configuration state does not expose an address, token or encrypted
value. The shared personal signature is configured once. A context change
invalidates new page actions until a current recap is received; an opened preview
keeps its displayed message and date, while an obsolete destination or language
cannot be silently substituted for the received route.

The legacy single-faction contribution API and default report function remain
available to existing consumers, including the explicit legacy combined `activity`
report and its isolated old destination. The new BGS destination starts unlinked
and never inherits or falls back to that old link or its language. The enriched Recap path acquires the extra
facts during its existing journal pass and projects them in memory. Filtering,
opening received action detail and constructing a faction preview acquire no
additional journal, database or network data.
