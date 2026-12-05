# Session configuration in Advanced Settings

## Editing preferences

Expand a section to edit its values directly. **Save changes** stores all edited preferences together in the local
database. **Discard changes** restores the last saved choices. After saving, the player can restart immediately or
continue with the current settings. The installed app and CLI read the saved values on the next launch.
The **Application** section also offers the automatic update check. Both controls edit the same preference.

The editable settings cover offline mode, EDDN reception, automatic tasks and update checks, journal history
import, carrier markets, logging, the commodity list, market and observation radii, freshness thresholds,
collection intervals and history retention. Time and distance fields show their units. The editor enforces the
network service intervals and the market radius limit. Reducing retention affects the next scheduled cleanup.
Increasing the archive window increases the amount of history to collect for each tracked power.

Launch options, explicit environment variables and the optional configuration file take priority over saved
preferences. A value fixed this way shows its effective value and the reason it is read-only. File paths and
service addresses remain available for troubleshooting. The profile and journals folder have their own controls.
**Copy configuration** always copies the values in use for the current session, even with edits pending.

## Current session values

The Advanced section of the Settings screen reads the current engine's session
configuration when that section is exposed. Opening it through navigation, a
direct Settings link, a tab return, or showing the retained window uses the same
consumer. Repeated callbacks for the same exposure and Settings object share one
observation. Hiding the view ends that exposure. There is no polling or additional
background task.

The canonical `Engine.settings_view` projection still supplies every key and
value, in its original order. Its optional `expected_settings` argument admits a
captured current Settings object; the zero-argument API is unchanged. The
projection reads memory only, without loading configuration files, opening the
database, or contacting a service. Existing navigation preference writes and
other Settings consumers retain their own behavior.

The view separates a newly received observation from an unavailable read. If a
read fails, previously received values remain selectable only for the same
window owner, engine, and database, with an explicit notice. They are not
presented as a new observation. A foreign owner or database cannot inherit that
content. A stopped consumer cannot resume on a later window show.

Unchanged displayed values keep their existing selectable widgets and text
selection. Changed displayed text uses the same widget; its selection can reset
normally. Copying an individual field uses its displayed plain-text selection
without a new acquisition. The complete canonical mapping is copied
once into immutable pairs and validated before presentation. Its completeness is
owned by the canonical projection, not by a second formatter or a duplicated UI
schema; empty string values remain valid.

This is the session configuration already exposed by the existing projection.
It does not enumerate every preference stored separately in the database or
promise continuous freshness while the section stays open. The limited
saved-window source annotation below does not identify all configuration layers.

## Received sources of saved window choices

The label can have a third line, Chosen in the window, for power, required pad
size or the current journals folder. This line appears only when an existing
owner actually applied a saved choice to the exact session Settings shown.
One explanation beside the observation notice says that other sources are not
identified. No repeated unknown badges or source table is added.

A present preference, an equal value without an application, a detected power
from journals or a different startup value does not establish that cause. Mining
methods and the departure selected elsewhere have separate owners and do not
qualify the similarly named configuration rows. A folder selected for the next
launch does not qualify the folder currently used in this session.

The folder selector passes an optional immutable receipt to the engine through
the existing startup handoff. First launch can pass that receipt only after its
existing attempt, explicit folder choice, confirmed commit, cleanup and effective
settings have been received. No extra database or folder read is needed. Missing
optional proof does not change a legitimate startup result or its settings.

The engine receives power and pad causes at the existing saved-choice branches
and post-commit projections. A power change applied to memory before its write
is not qualified until its successful callback still owns that exact Settings
object. A late callback cannot attach proof to a replacement object, even with
the same displayed text. Controlled replacements explicitly carry untouched
causes; an unrecognised replacement has no inferred provenance.

Advanced captures the small owner-, Settings- and generation-bound receipt with
its ordinary configuration observation. Optional missing, malformed or failed
source acquisition leaves the canonical values intact and their source unknown;
the existing checks still reject an incompatible configuration observation.
Rendering, changing language, folding groups and copying do not acquire sources.
Previous compatible content retains only its own received source observation
under the previous-content notice. It never borrows the engine's current proof.

The qualifier is separate from the value, units and canonical game-term tooltip.
Both flat widget dictionaries, forty raw pairs, complete copy order, selectable
fields, selections and group counts remain unchanged. The explanation and row
qualifiers hide with unavailable or foreign content. They do not certify all
sources, a fresh save, a live service or continuous freshness.

## Counted display groups

The received rows are arranged under six independent, counted groups: Journals
and folders, Network and EDDN, Markets, Tasks, History and retention, and Game
profile. Their counts describe received pairs, including empty or nonconforming
values; they do not count enabled settings or successful services. Unknown keys
appear once in Other settings. Empty groups have no header. The placement table
contains keys and titles only, without reconstructing Settings or its values.

Groups start collapsed for a new form owner. Their buttons support a click or
Space, and several groups may remain open. Choices stay in memory for that form,
including across compatible observations or a temporarily absent group. They are
not saved preferences. Opening or closing a group changes only its arrow, local
state and row visibility. It does not acquire settings, start another exposure,
render values, write configuration or request a service.

Only the visual order is grouped. The snapshot, complete copied document and
both flat widget dictionaries retain the received canonical order. Surviving
fields, labels and buddies remain the same objects when keys are reconciled.
Hidden rows continue to receive their accepted values and labels; opening them
reveals that observation rather than making it fresh. Current and previous
content keep their existing notices. Incompatible or unavailable content hides
the group headers with its fields.

Collapsing a group preserves text selections. If it would hide the field that
actually has focus, focus moves to its header before the field is hidden. A field
in another group is not moved, and opening a group does not select or focus its
first value. Each visibility pass checks its owner, current button, snapshot,
status and local token before acting. A newer pass of the same group retires the
old one; independent groups do not cancel each other. Reconciliation temporarily
withdraws active buttons until the form and accepted snapshot agree.

The complete copy button and its explanation appear below these groups and copy
every raw pair, including collapsed rows. Individual fields keep their normal
displayed-selection copy when open. Grouping makes the detail easier to navigate;
it does not certify performance, complete provenance or a service's current state.

## Duration labels and units

Fifteen known duration settings have a human-readable title and an explicit unit
in their label. For editable values the label's tooltip gives the technical key.
Read-only rows keep it on a second line. Titles wrap naturally; the canonical value keeps its exact text and unit
metadata does not change it. Unknown keys keep their original raw label without
inferring a unit from a suffix.

These labels distinguish historical sample spacing, price-age eligibility,
confirmation thresholds and retention. A configured interval does not promise an
effective schedule or a guaranteed refresh delay. Label rendering uses the
language captured by the current render, without acquiring settings,
replacing value widgets or modifying the copied document. Unchanged displayed
values retain their selections.

## Other setting labels and the recognised-carrier term

The other twenty-five known settings also have a human-readable title.
The complete diagnostic copy includes their exact keys. The two radius labels carry AL in French or LY in English;
their canonical values are neither converted nor reformatted. The observation
radius is explicitly around Sol. The market-reading radius and demand threshold
remain configured inputs, whose consumers can apply caps or conditional rules.
An enabled flag describes configuration, without promising a live connection or
successful task. Profile origin, manifest addresses and file paths retain their
individual meanings without implying a current location, completed download or
available file.

For the recognised names, the title includes the exact canonical game-client
term. Its language can differ from the interface language. The current engine
receives that word and its canonical tooltip when it installs game terms at the
existing startup or terms-change boundary. This small immutable receipt belongs
to that engine and generation, with its explicitly installed terms code and the
captured interface catalogue. It describes active terms in memory, without
confirming that a preference write has committed.

The row renderer only reads this received annotation from memory and checks
its current identity again before applying it. It never loads the lexicon,
reads preferences or repairs a missing annotation. An absent or incompatible
receipt leaves the exact technical key visible and clears its old tooltip;
the other twenty-four titles remain available. All forty canonical pairs,
their order, widget identities and copied document remain unchanged. Unknown
keys retain their exact raw labels.

## Configured yes/no values

Six settings show yes/no in English or oui/non in French: offline mode, EDDN
reception, retention of player or squadron ship markets, journal history import,
automatic update checks and automatic tasks. Only their exact known keys and
canonical True/False strings receive this presentation. Other keys or malformed
strings retain their exact text. The other thirty-four values stay raw.

These answers describe configuration, without confirming a live connection,
running task, successful update check or acquired history. Presentation uses
the accepted snapshot and current interface language, without another settings
read. New fields receive their presented text directly; existing fields change
only when necessary. A newer synchronous render retires the older projection,
including when it uses the same snapshot in another language.

Copying a selected field copies the text the player sees. The Copy configuration
button continues to copy every raw pair from the snapshot, including True/False.
A short visible explanation below that button makes this distinction explicit;
it is hidden when no compatible content is presented. Changing a boolean's
displayed language or value can reset that field's selection normally. Unchanged
displayed text and all unchanged raw fields retain their selections; neither
copy operation changes the canonical snapshot.

## Copy the displayed configuration

The Copy configuration button copies the accepted snapshot, including rows
outside the viewport. It uses the title and observation notice already composed
for the view, followed by a blank line and every `key = value` pair in received
order. Each line ends in LF, including the last; empty values, Unicode and
embedded multiline values keep their exact text. This is a readable copy, not an
importable environment file.

Previously received compatible content can be copied with its previous-content
notice. Copying does not refresh the configuration or replace that notice with
a success message. It rechecks the window owner, engine, database, snapshot,
status and prose before writing, and refuses hidden, stopped, busy or unavailable
contexts without repairing them through another acquisition.

The action writes to the ordinary Qt clipboard and immediately compares the
plain text read back with this exact newly written document. Only equality is
confirmed in the existing status bar. An absent clipboard, exception or mismatch
leaves the copy unconfirmed; divergent contents are never logged or displayed.
This check does not promise that another application cannot replace the clipboard
later, and does not restore any previous clipboard content. Field widgets, text
selections and the accepted snapshot are not changed by the copy action.
