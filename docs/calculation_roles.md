# Ships used for calculations

The game profile has five calculation roles covering ring mining, planetary mining,
large cargo, medium cargo and long-range cargo. Each ship has its own equipment,
landing pad and cargo hold. These settings apply to forecasts.

Open the same profile editor from the Settings screen or the Destinations screen. Its general profile
and ship roles share one Apply action. The saved choices become effective only
after the database transaction commits. A failed save keeps the draft and the
previous effective choices. Cancel does not write. Ship roles remain editable
when mining is not among the selected activities.

The editor is non-modal and stays open when another window takes focus. Cancel,
Escape or the window close control discards the draft; an in-progress save must
finish before the editor can be closed. On opening, the general fields use the
already available profile and departure values; the ship-role choices are read
asynchronously. A late result from an earlier opening cannot replace the current
draft. Completing a save returns focus to its opening control only while the
editor is active, so a delayed receipt does not interrupt another window.

If the role read fails, the editor keeps the general profile editable and
offers a local retry; applying those fields does not replace an unreceived
role document. A newer role receipt can trigger one fresh read without
overwriting a draft. An unavailable fleet is distinct from a received empty
fleet: the editor keeps the saved references and disables ship selection until
the fleet is received. Individual role values remain editable.

The compact profile summary names only the roles used by the selected
activities. All five roles remain available in the editor.

A role context read outside a caller-owned snapshot compares up to three complete observations when other connections commit during the read. A changed role context is refused; a source still changing after the bounded observations remains pending and requests a retry when the scheduler is available. Two unrelated commits can be accepted when the final observation is stable. An earlier unresolved job error remains visible until a successful attempt. The previous ranking can remain available as history while the new receipt is pending. An external writer that commits after the final check and does not notify Emerit can still leave a receipt temporarily out of date.

A role context read can be refused if the source changes during observation.
Emerit keeps that refusal and schedules a local retry; consecutive failed reads
wait at least 5, 15, 60, then 300 seconds, with later failures capped at 300
seconds. Requests share the same pending role read. Early dispatches do not
read the source or count as successful work. A Destinations calculation that
is waiting for the receipt is requested again after a coherent read, even when
the admitted role values are unchanged. This does not admit a stale receipt or
publish a ranking assembled from mixed inputs. The retry delay is checked with
a monotonic clock, while the existing scheduler uses wall time: a backward
system-clock jump can postpone its automatic wake until a later request.

Ranking admission owns its reader until it transfers the reader to a caller.
For an unexpected exception outside the existing handled-refusal branch before
that transfer, it attempts to close the reader before propagating the original
exception. If cleanup itself fails, the original exception takes precedence; a
failed cleanup cannot guarantee resource closure. The handled-refusal branch
keeps its existing cleanup and error behavior.

The score tooltip and row detail in the Destinations screen share the same
explanation in the interface language. Activity and effect names follow the
separate Game terms setting. The explanation retains the calculation's
configuration, factors, sources, historical measurements, exclusions and
market restrictions. Historical or custom prose keeps its original wording.
Confidence C can also mean that the exact configuration's mining rate has not
been measured; the existing rules-based and uncounted-penalty alternatives
remain possible. The score and its grade keep their original values.

The other destination explanations use the same interface and game-term
settings in tooltips and row detail. Hotspot and RES evidence still distinguishes
measured, noted and listed observations. The maximum rate reference names its
received target powers and its two independent penalty levels. Missing reference
facts do not imply an empty target list or Standard penalties. Reading these
explanations uses the admitted rows in memory. If a replacement fails, the detail
and proof labels retain the displayed rows' context.

In the profile editor, select an activity to see its current choice. For mining,
**Compare my fleet** lets Destinations evaluate each eligible ship with its own
landing pad, hold and equipment. Expand **Ships compared** to see the observed
loadouts and any refits the estimate assumes. The ranking has one row per
system. Its **Ship** column identifies the ship for the leading activity.
Open the system sheet to compare each mining ship's sale, extraction rate,
confidence and estimated merits per hour.

For Powerplay transport and market flooding, **Compare my fleet** checks each
documented ship with a positive cargo hold against the landing pads at its stops.
Each activity can have a different best ship. A combined delivery uses one
ship, loadout and round trip for the reports and the goods. The **What to do**
facet on the system sheet lists the ships, their hourly estimates and the
purchase cost for the load used in each forecast. Known stock at the origin
limits the amount the ship can buy. A positive ask with unknown stock gives
a conditional estimate at confidence C. Goods use the bid at the arrival
station. Buying the goods costs credits and earns no merits.
When two routes tie on yield, timing and evidence quality, the forecast
favours the lower purchase cost. A combined rotation can start at a
different port from the one chosen for reports alone.

A declared laden and unladen range can be used for a cargo rotation. When
neither range has been declared, the estimate uses measured jump and docking
times and a loaded range from the same model when available. A range
borrowed from another model is identified in the trip detail. The observed
outfit's maximum range bounds that estimate.

For ring mining, an observed rate on the same hull and tools takes precedence.
Estimates for other hulls identify the ship that supplied the measurements.
The number of lasers describes the fit. The rate comes from mining sessions.
For a local sale the cycle includes filling the ship's usable hold, flying to the
buyer, selling and returning to the ring. If a return leg has no measurement,
the estimate uses the outward journey and the sheet flags the assumption.
For acquisition, the ship mines in a support system and sells in the target
system. A measured trip has to match the extraction site, outfit, cargo and
sale markets. Where a comparison or a route estimate is possible, the sheet
identifies its basis and the rate carries confidence C.

Selecting a ship directly follows its latest observed equipment. The advanced
settings let you keep a dated loadout or enter a configuration. Two ships of
the same model keep separate identities. Individual fields can use a declared
value or remain explicitly unknown. Switching modes preserves unsubmitted
edits. Apply saves the selected configuration.

Every field retains its own source and date when known. Total hold capacity,
cargo reserves and usable capacity are separate. Reserves refer to cargo space;
installed modules have already been accounted for in total capacity. A declared
zero is a known zero, while a blank unknown remains unknown. Fleet estimates
use the ship's observed hold and deduct any declared reserves. For a proposed
refit, the displayed hold comes from before that refit. An explicitly unknown
reserve leaves usable capacity unknown. Where fleet evidence is unavailable,
the editor identifies the reference profile used for the estimate.
Planetary vehicle equipment is recorded separately from the carrying ship's loadout.

When a field uses its automatic source or is explicitly unknown, its manual
input is hidden and the displayed source describes the applicable value, if
known. Switching back to a declared field restores its unsubmitted draft. The
automatic field of a pinned or followed role uses only that role's admitted
reference; an automatic role can instead use the legacy global setting.
Neither a draft choice nor a pending write changes the saved calculation.

Loaded jump range applies only to loads up to its declared reference load. Larger
loads have no estimated range. Native maximum jump range is not substituted for
loaded jump range or jump range without cargo. Conditional transport estimates use the selected role's
range and capacity with observed generic jump and stop durations; their straight
line geometry is not an actual plotted route.

The shared profile form reads its configuration, automatic values and bounded
fleet choices together in one database snapshot. An unrelated database commit
does not discard that form when a second complete snapshot confirms the same
inputs. A relevant change refuses the whole response; it never mixes choices
from one snapshot with settings from another. A delayed response from an older
received generation is also refused, even if the four ranking assignments are
unchanged. Existing drafts, explicit Retry and the atomic Apply operation retain
their own guards. The form does not guarantee visibility of an external commit
that occurs after its final read boundary.

For a future rare-goods loop, the declared jump ranges can support a separate
constant-range model for each leg. A possible cargo load of exactly zero uses
the declaration without cargo. A strictly positive interval uses the loaded
declaration only if its reference cargo load covers the interval's upper bound.
An interval that includes both zero and positive loads requires both declarations
and uses the smaller range, with the reference cargo load covering the upper
bound. No ordering between the two declared ranges is assumed. When admitted
total capacity is known, a reference load exceeding it cannot qualify a model
that needs the loaded range; this check belongs to the rare-goods model and
does not change the shared profile's fields or other activities' calculations.

The model keeps the original values, units, origins, dates and references.
The necessary declarations must have an admitted user, legacy or observed
origin; a numeric value with unknown origin remains unqualified. A unit omitted
by the profile editor is interpreted according to that field's contract and
remains unspecified in the evidence; displaying LY for the model does not add
a unit to the original declaration. An unsupported explicit unit is retained
and its use refused, without conversion. Rejected capacity or reserve evidence
prevents estimates for both legs. The source description remains provenance
text and does not itself trigger a refusal. An optional empty reference is
omitted, while a real zero or a non-empty reference is retained.

Ring and planetary mining, Powerplay transport and flooding use their assigned
configurations independently. Station offers remain physical observations;
each calculation applies its own landing-pad and usable-hold constraints. A
combined transport loop requires the same admitted configuration. An unknown
constraint or unavailable reference cannot supply an actionable hourly rate.

The Destinations screen compares mining sales by their hourly rates. The
carrying ship must be able to land at each stop in its sale plan, including
stations that buy other minerals from the same load. In acquisition, the
comparison also accounts for the trip from the supporting system and any
detour to restock limpets. The selected sale appears first on the system sheet.

If a saved role profile cannot be read, its calculations remain unavailable
and the saved content is retained. You can still consult the selected system's
markets, ground records and Powerplay facts. Mining rig warnings continue to
use the current physical position. The shared ship selector receives native
fleet observations independently and remains available for combat advice.

The local mineral search uses the two mining configurations separately. It
compares complete historical extraction references with compatible methods and
mining tools or planetary vehicles. Capacity does not scale a measured extraction
rate. Unknown equipment can retain a geological lead without claiming a
comparable rate. Changing a cargo assignment does not invalidate a mineral
search; changing its relevant mining configuration does.

The cargo assignments also select long-range, large or medium cargo for the
optional future rare-goods configuration. Choose that source on the rare-goods
panel to use its saved capacity and reserves as a conditional purchase budget;
it does not describe the current ship's cargo. The default source still uses the
shared session ship selector, which continues to control combat estimates.
Saving the profile does not change the panel's source choice.
See [automatic rare-goods loops](rare-loops.md) for the preparation condition
and the separate historical reference. Fleet
location and transfer presentation, and a counted equipment-source browser,
remain separate work. See [native fleet observations](fleet.md).

Job role readers materialise the role document, fleet observations and legacy
profile in one database snapshot, at one evaluation time. They preserve a
transaction already owned by the caller. On an idle connection, an unrelated
commit may trigger one fresh complete read; differing role inputs are refused.
This does not replace the ranking's later publication and freshness checks.

Technical logs aggregate time spent inside selected GUI callbacks in fixed
categories, including ranking results, other view results, engine events, frame
updates, sorting clicks and deferred refreshes. Nested callbacks count only
under their outer callback. Diagnostics are emitted at least five seconds
apart, when an individual callback takes at least 250 ms or cumulative work
reaches one second. No payload, system name or SQL text is included. These
measurements do not cover time waiting in the event queue and do not establish
the cause of the reported interface delay.
