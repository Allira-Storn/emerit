# Native fleet observations

Emerit derives the player's fleet from locally collected journals. A ship's
native identifier belongs to one private commander scope within one local
dataset. Two ships of the same model remain distinct. A new save or acquisition
breaks the previous equipment reference, including when a ship number is reused.
Raw commander names and Frontier identifiers are removed before journal storage;
the private scope is never included in public seeds or shared messages.

Inventory, equipment and location have separate observation dates. A missing
ship in an incomplete stored-ship list does not prove a sale. An explicit sale
removes ownership but does not rewrite historical equipment. A transfer event
does not prove that the ship has arrived. Operation equipment does not replace
the ship's last galactic configuration. A startup equipment observation waits
for native confirmation of the game mode in that same session.

The historical fleet lookup reads names, loadouts and the last Powerplay delivery
from the same SQLite snapshot. It follows the flight history back to the delivery
and uses the latest known hold of the ship flown then. Once it has found the last
mining loadout, it only needs full equipment details for previously unseen ships
or older records that require SQLite's original item decoding.

By default, estimates use the current ship without writing a setting on first
display. Selecting another ship changes the estimates, not the ship being
piloted. Cargo contents observed for the current ship do not
describe another ship. Native maximum jump range is not a guaranteed loaded
range. Recorded nominal weapon DPS is kept separate from unknown sustained
or applied DPS; it is never converted into kills or merits by a fixed ratio.

Fleet notifications are sent only after the corresponding journal batch commits.
The existing live activity feed remains separate. A successful flush does not
certify a failed batch. A retention replay is complete only after all its own
batches and its retention signature commit. With the default journal settings, a
new profile imports the available journals in order. It resumes an interrupted
import at each file's saved position. Once all complete lines have been stored,
the app confirms coverage. An unfinished line is picked up when the game completes it.
Existing databases replay their journals when an update retains additional event
types. The explicit equivalent is `emerit backfill --rescan`.
Only raw journals are replayed; derived observations are not a substitute.

Reads are bounded. The current configuration remains available when numerous
older equipment snapshots exist. Comparable references for the selected ship
are limited to a 31-day reading window and 256 loadouts, with partial historical
coverage stated explicitly. Unread older event identifiers cannot qualify a
personal estimate. Payload, ship, module and byte budgets are software limits,
not game rules or an exact process-memory guarantee.

The rare-goods/combat selection remains local to the current application session.
The [automatic rare-goods loop](rare-loops.md) uses this selection by default.
Its optional future-configuration source uses a saved cargo role and its
conditional purchase budget instead; combat still follows the session ship.
The load of each leg remains separate from any unknown physical cargo.
The [five calculation roles](calculation_roles.md) are saved separately for
mining, transport and that optional future rare-goods source. Their named local settings are preserved during
[safe reference-database replacement](seed_replacement.md). No personal fleet
tables or configuration caches are copied into a public seed.

The optional future rare-goods configuration can also provide declared jump
ranges for separate outbound and return geometric models. These models use the
configuration and evidence belonging to the displayed result, with cargo bounds
conditional on preparation; they do not observe the ship's actual load. A
previous result retains its own declarations and dates while a new selection
is being assessed.

The session ship selection and combat estimates remain independent. The
reported maximum jump range continues to support its existing optimistic
geometric minimum; it is not substituted for a missing declared range or added
to the new model's estimates. Neither calculation establishes a loaded route,
travel time or merit rate.

The ship selector is shared by Here and the consulted system sheets, including in the side-by-side layout.
While advice following a new selection is
being calculated, retained results remain historical: they cannot supply a
current rate, sale plan or actionable admission for the newly selected ship.
Manual scenarios are optional and do not supply the automatic estimates.

The selector receives its own bounded native fleet snapshot, independently of
the guide and rare-goods calculation source. An unreadable role profile does not
prevent choosing a combat ship. Inventory or selection changes update that
snapshot under its own admission checks; unchanged tab returns reuse it. Previous
fleet observations keep their dates while an update is pending or unavailable.
This local read adds no community-service job or refresh control.

If a database commit invalidates a fleet read, the ship selector makes one
further read for the same request. Each attempt retains its own source and
context checks. A second failure keeps the last received fleet and the existing
unavailable notice. Context changes and other errors retain their existing
handling.

System sheets check the fleet against a committed SQLite revision. A new market
price can arrive while a sheet checks its ships. A change to cargo capacity,
activity assignments, equipment or the journal identities used by the fleet
causes the sheet to check the ships again before displaying its calculation.

Opening Merits and mining reads the mining roles, cargo, markets and mining
measurements. What to do and Rules here also load personal combat and
rare-goods references when opened. A completed guide can be reopened from
memory with its original evaluation time.

Rare-goods plans use local, dated market observations and explicitly recorded
rarity. Purchase stock does not guarantee the player's allocation or future
availability. Calculated profit assumes unchanged quoted prices at arrival;
distance between systems and an optimistic standard-jump minimum are separate
from an unknown laden route or duration. The existing demand-limit rule controls
whether demand limits a sale. Personal hourly estimates require comparable
complete loops; this release does not invent a universal rare-goods merit rate.

Conflict-zone estimates retain matching equipment and combat conditions. Local
rewards for individual power agents can provide a conditional reward by rank,
but do not establish the selected ship's kill rate or a conflict-zone payout.
Unknown cadences remain unknown, and teamwork is never treated as a reward bonus.
