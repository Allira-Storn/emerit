# System sheet layout

On the Destinations screen, page navigation and page size occupy a separate
row above the count, page status and table help. When an admitted result exists,
it remains visible during page loading and on failure. Page controls stay in
place while status text fits the reserved space.
The ranking-status badge reserves space for common updates and can grow for
longer messages; its complete status and existing help remain available. At
narrower widths the control groups wrap as space requires. These layout choices
do not change the ranking, its filters or the age of its data.

At startup the ranking can receive the initial fleet reading from another task. Once that ranking is stored,
the same fleet reading is complete, including when newer market observations have made the table dated.
A later ship or market change keeps its own scheduled update.

Selecting a destination shows the activity behind its hourly rate and the ship
used for the estimate. A mining estimate can show the number of rigs, the mining
rate, the value per tonne and the share of the trip spent mining. A cargo
estimate shows the planned route, load and duration, including any stock or
landing-pad checks still needed. The detail names activities ruled out in this
system. Opening the sheet takes you to *Merits and mining* for mining or *What
to do* for another ranked activity.

Within the system sheet, *Why this estimate?* opens the activity in *Rules here*.
Use the activity selector to compare estimates. Each cargo activity shows its own route,
load and duration. The two parts of a combined trip show their respective payment conditions.
Back returns to the original activity row. A dated sheet can show the activities from its saved evaluation.

First launch uses one dialog with five pages before the engine starts:
Welcome, Your game, Your squadron, Your activities, then starter data. Welcome
explains what Emerit does and offers a French or English interface preview.
Continuing from this page does not read journals, offer starter data or save
settings. Back and permitted retries keep the current entries. Start saves the
final choices once, after starter-data work has ended; the engine starts only
after the save and connection cleanup are confirmed. The power hint describes
the received preselection, without asserting journal provenance or confirmed
allegiance.

After a confirmed save and completed save work, a separate “You're all set”
view states that the choices have been saved. It follows the five input pages
and offers three actions: Open the Here screen, Explore where to earn merits
(the Destinations screen), and Set up Discord (the Discord section of the
Settings screen). The screen choice applies to this launch only and takes
effect after the existing startup handover succeeds. The help asks the player
to start the game using their usual launcher, then view the Here screen.
Opening Discord settings does not connect a channel or send a message.

Here is the initial default action. Tab and Shift+Tab move between
the actions; Space or Enter activates the focused action. Closing this view
or pressing Escape chooses Here and keeps the saved choices. There is no Back,
Later or second save after the confirmed commit. A warning after saving is
shown first: Start acknowledges it and opens the completion view, while
closing the warning or pressing Escape keeps the saved result and continues
directly to Here. Failed or unconfirmed saves do not show the completion view.
This view neither launches the game nor establishes active collection or
current squadron membership.

Your game shows an optional local journals-folder observation and a recognised
commander name, the retained journals-folder path and its choice action,
followed by the existing power choice and Emerit data-folder value. A folder
found by the local validator does not establish that journal
collection is active or that files are present or readable. A recognised name
does not establish who is currently in game; the name is shown as plain text
and is not saved. An unavailable name remains not recognised. Missing, rejected
and unknown folder observations are distinct.

Initial observations are acquired once by the existing initial worker after
the strict startup check. The name reader runs only after the folder is accepted.
A stop or changed context rejects the old result, including after a slow or
failed read; an optional observation failure keeps a compatible baseline.
Back, language changes and rendering do not acquire the observations again.
The reader's file and line limits do not bound the initial folder scan or
guarantee an immediate response to cancellation.

Choose the folder… opens the existing folder selector. Cancelling it keeps the
current choice, observations and any refusal message. An explicit selection,
including the same folder, starts a check outside the UI thread. The proposed
folder is validated before any journal-based power fallback or name read.
A refused or unavailable proposal keeps the previous folder and observations;
the message identifies the proposal as the refused choice. A folder containing
Emerit's active data folder, including that folder itself, is rejected.
The check does not save the choice or start collection. Navigation, language
changes and saving remain unavailable until the operation and its completion
have been received. A folder set explicitly on the command line keeps its
priority; the selector is unavailable and explains why.

The Journals folder value is complete, read-only, copyable plain text, separate
from Data, which remains Emerit's data folder. The observed state stays visible
beside the retained path so that two accepted folders can be distinguished.
Long values wrap; the form can scroll while its navigation remains accessible.
The saved folder preference is shown only when changed settings require a new
confirmation. An absent preference, empty text and a stored path are distinct;
displaying a stored value does not check that folder. A value of an unexpected
database type remains an unknown startup result rather than a fabricated path.

A manually activated power choice is retained, even if its value did not change.
Otherwise, an accepted folder may update the preselection using the existing
priorities, provided the confirmed settings have not changed. Faction and
language entries remain intact. Back and language changes reuse the accepted
folder and observations without checking them again.

An explicit folder choice is checked again before the final save and saved
with the other initial choices after starter-data work. If this check fails,
the choice remains available for correction or another save attempt; the form
does not claim to have restored an earlier folder. Only a confirmed save with
confirmed cleanup supplies the chosen folder to the engine and window for this
same launch. A warning after saving keeps that result until acknowledgement,
without another write. Folder availability can change after validation; it
does not undo a confirmed save or completed starter-data work.

Without a new folder choice, the stored preference is preserved exactly and
this launch keeps its original effective folder. This also applies when a
changed stored preference has been explicitly reconfirmed: it is retained for
a future launch, while the current launch keeps its original folder. Later
discards an unsaved folder choice and preserves that original folder. These
local choices add no network request, automatic sharing or new collector;
folder paths and observed commander names remain private.

Power is required to continue from Your game. Your squadron shows an optional
historical observation: a squadron name, a recorded end of membership or a name
not recognised. None of these establishes current membership. A recorded end
can come from leaving, exclusion or disbandment; it is not a declaration that
the player currently has no squadron. The name is complete plain text, including
any characters that could otherwise be interpreted as markup.

The date belongs to the last relevant event, not to the file or the time of
reading. A valid event timestamp is shown with the interface's date format,
including the year, followed by the time in UTC. A missing or invalid timestamp
leaves the event date unknown without discarding an otherwise valid name or
end of membership. An unknown observation never inherits an earlier date.
Date formatting uses the active interface language without reading a catalogue,
so an already active English preview keeps English dates if its catalogue
later becomes unavailable. No age or guarantee of freshness is inferred.

The squadron reader runs in the existing initial or folder-selection worker,
after the folder and commander name have been accepted. It examines only the
newest matching direct journal entry, selected before checking its type. If
that entry is unreadable, incomplete, a link or otherwise unsuitable, the
result is unknown; an older positive is not substituted. One complete, stable
file must establish a single consistent commander identity. Relevant events
are applied in file order, including later departures. Malformed content,
ambiguous identity or a changed file produces an unknown observation.

This conservative reader has finite limits: two enumerations of at most 4,096
physical directory entries, one opened file, 32 MiB in total, 12,000 lines,
1 MiB per line and 1,024 characters for the squadron name. A limit exceeded
produces an unknown result, never a truncated name. A session continuation
without its own identity evidence can therefore remain unknown. The limits do
not guarantee response time or immediate cancellation of an operating-system
call. The final stop and context checks include this reader; an accepted new
folder receives its own observations, while a refused proposal keeps those of
the retained folder. Back, translation and rendering do not read again.

The existing optional faction field remains the player's declaration. The
observation does not identify that faction or the squadron's advantages.
Players can enter the exact faction name and complete the choice on the
Settings screen after the starter-data step; this page does not resolve the
faction or require a download. The observed name and date are not saved or
shared, and the existing collector remains responsible for stored squadron
identity and membership periods. No checkbox changes that history.

Your activities offers the nine merit activities and five mining methods
already available through Edit on the Destinations screen. Both hosts use
the same controls and rule-based explanations. The welcome explains its own
commitment: Next confirms the visible selection for this draft; only the final
Start saves it, after starter-data work. A valid preselection can be confirmed
without changing a checkbox. At least one activity is required, and mining
requires at least one method. Disabling mining keeps the checked methods in
the draft but preserves the stored methods preference on save. The existing
Destinations profile keeps its own application boundary and cargo controls.

The initial worker projects the two preferences with the other captured
startup facts. Missing activities use the existing default activities; a
stored empty activities preference means no activity selected. Missing or
empty methods use the configured methods. Unrecognised preferences remain
unknown rather than silently selecting recognised fragments or new defaults.
Back, language preview and rendering do not read preferences again. Returning
to the form preserves its controls and selections; changing a checkbox requires
a new Next confirmation.

The initial starter-data check runs only after continuing from Your activities.
The same power, faction, full read-only Data value and starter-data
owner survive all five pages and permitted returns. The seven captured
preferences are compared again before saving. A concurrent change is shown
with human-readable activity and method labels or explicit empty, absent or
unknown states, and requires a new Start confirmation. Raw activity and method
preferences are never displayed. Long text can scroll within the forms while
navigation remains outside them. Later discards the unsaved activity draft.
The no-squadron declaration, complete squadron setup, final orientation and
reopening the welcome remain outside this part of the flow.

The language choices are labelled **Français** and **English**. An explicit
selection previews the language immediately, including when the selected
language is already displayed. Merely opening the page does not create a
language preference. If a preview cannot be loaded, the current language and
last accepted choice are kept. An already active English catalogue remains
usable without loading it again. Language changes are unavailable while work
or its completion is still pending, after a fatal error, or while acknowledging
a completed save.

Changing language preserves the entries, current page and starter-data state.
It does not restart a download or repeat a database check. The preview leaves
game-term preferences and Discord channel languages unchanged; game terms set
to follow the interface can follow the preview. Only an explicit language
choice is saved with the other initial settings. Without one, an absent, empty
or unrecognised stored preference is preserved exactly, without introducing an
Automatic option.

If the saved language changes elsewhere during setup, confirmation is required
again. The dialog distinguishes the saved preference from the language used in
this setup. Without a new explicit language choice, it preserves the newly
confirmed preference and continues in the displayed language for this run.
The usual language selection rules still apply at the next launch.

Welcome explains that journals are read without being modified. Merits and
faction work remain private unless the player sends a signed personal report
after previewing it. Automatic public alerts and reports are off by default.
The other pages do not repeat the former absolute privacy claim.
The legacy welcome uses this same privacy text; its other behaviour is unchanged.

Later, or closing the idle welcome, deliberately discards entries that have not
been saved. It keeps any completed starter-data installation or recorded refusal
and opens the Here screen without showing a second welcome. This flow does not
promise that discarded entries can be recovered or that the welcome can be
reopened from Settings. Changes to the recorded choices require another explicit
confirmation; the draft stays intact while the new facts are displayed.

Abandoning setup restores the interface language that was active on entry.
During an exceptional exit, restoration waits until the existing owners have
received their workers' completion and cleanup; no engine starts while that
remains unresolved. Restoring the display does not undo installed starter data
or claim to reverse a confirmed or uncertain database commit. After a fully received
save, the previewed language stays active, including for any save warning.

An inconclusive optional startup check skips this new flow. It does not block
normal engine startup, but it permits no new starter-data offer, preselection
reader or initial-choice write through this flow. Existing startup and error
handling retain responsibility. A recognised completed welcome keeps the
existing startup path and its starter-data conditions.

A save can be retried only before a commit has been attempted and after rollback,
where needed, and connection cleanup are confirmed. An uncertain commit or
unconfirmed cleanup ends this launch with Close Emerit as the only exit. A
confirmed save remains acknowledged even when cleanup fails. These states do
not undo completed starter-data work or imply that the whole database is
unchanged. A fully received save with a squadron-date warning keeps that warning
visible until Start or closing the form opens Emerit, without repeating the save.

The existing post-engine welcome, still used by its normal callers, shows the journal reading mode acquired for that
construction: enabled, disabled, folder missing, another collector, or unknown.
It reuses the existing status formatter after checking the engine, settings,
actual journal path and shutdown state before and after acquisition. A refused
or incomplete result remains unknown. This field does not scan or count journal
files and does not infer a recent successful read. The existing engine status
method can still check whether the folder exists.

The power hint describes the value initially selected in the actual combo box.
That value may come from configuration or a remembered choice; it does not claim
to have been read from the game or to confirm current allegiance. A value that
is absent from the available choices leaves the selection empty. Start and
Later retain their existing validation and persistence behaviour in that legacy
dialog. The new pre-engine flow remains a partial implementation of the planned
onboarding wizard; it does not add the other planned pages or change starter-data
installation rules.

Long data-folder paths wrap within the welcome form while preserving their complete plain-text value.

Settings → Data separates the journal reading mode, the latest known journal
event, the current journal folder and a folder chosen for the next launch.
The absolute event date includes its year and UTC time. It may come from the
current session or historical records, and does not prove a recent read from
the folder shown. Unknown dates and reading states remain explicit.
The local data folder is shown as an exactly copyable, read-only path beside
its existing opening action. Folder rejections remain visible through health
updates and cancellation; a valid new choice clears them.

These fields receive the complete health snapshot already acquired by the
frame. Their projection does not query the engine, filesystem, database or
clock, and introduces no worker or timer. The existing health acquisition can
inspect whether the journal folder exists. Current ownership and paths guard
receipt; a foreign journal subobject becomes unknown without reusing earlier
facts. Unchanged path documents retain their text selection and keyboard focus.

Settings → Data shows the main local database file's exact size in bytes;
other data files and archives are excluded. A reading is requested once per
visible exposure and runs on the existing view worker. Missing and unavailable
readings remain distinct from a measured zero. Only results belonging to the
current exposure, engine and actual path can update the field. Formatting uses
the interface language at receipt, and does not move keyboard focus. The folder
action keeps its existing owner and target. This local metadata view adds no
database connection, journal read, network request or background polling.

The journal group also shows a physical file count from a separate metadata-only
reading on the existing view worker, once per admitted exposure of Data. It counts
direct regular files matching the native `Journal.*.log` pattern, excluding links,
reparse points and subfolders. It does not read contents or count processed files.
A complete reading is not an atomic filesystem snapshot or a promise of continued
presence. Missing, unavailable and interrupted readings remain distinct from zero;
entry errors or the 100,000-entry budget never expose a partial count. Cancellation
is cooperative and does not bound a blocked operating-system call.

Owner, worker identity, exposure and actual folder guard receipt and projection.
An observed change invalidates the earlier record even if the path returns; the
projection never schedules a replacement. The new static field has an accessible
metric name and value but adds no Tab stop. Journal documents, their selection,
historical event dates, pending folder choices and existing actions retain their
owners. No count makes starter-data installation eligible or proves that personal
data is absent.

Settings → Application explains update checks from the existing in-memory
settings: checks disabled, no check address, automatic tasks disabled, or offline
mode, in that order when several causes apply. An installed copy shows release
notes and an install button for an announced update. A portable copy links to
the matching GitHub release, or to the project page for older manifests. The update link
reveals the status and focuses section navigation when installation is absent.
Removing a focused installation action returns focus to that navigation; an
update callback otherwise leaves focus and the current screen alone. Opening
the section adds no update request or presentation I/O. **Check for updates**
reads the release manifest immediately or joins a check already in progress.
The next automatic check uses the recorded result. The section displays the local date and time of the
most recent successful check and the most recent failure, including after a restart.

In the Destinations screen, select a scored row and choose **Track this trip** to save the displayed estimate.
Destinations and Here both show the tracked system and its estimate as soon as the choice is saved, even
before departure. Here recalls the plan on arrival. Tracking is a private bookmark for comparing the forecast
with your flight. Plot the route in the game as usual. To switch destinations, select another row and choose
**Replace tracked trip**. Choose **Stop tracking** on either screen to stop following the trip. For a mining trip,
the **Mining sessions** screen compares the forecast with your first subsequent session in the planned mining
system when the journals identify a complete, paid sale of that session’s ore.
A change of ship, site, method or buyer is shown alongside the plan. A ratio requires matching conditions.
The plan belongs to the commander who chose it.

To read two tabs in the same window, open the first one and drag the second from the navigation bar onto
the left or right half of the content area. Release when the outline shows where you want it. The gesture works
with screens such as Recap and Destinations, pinned systems and the last consulted system. You can also choose
**Side by side** in the top bar and select a screen or system to show on the right, including a hidden pin.
Each pane keeps its own page, selection and reading position. For example, you can read markets in one system
while inspecting mining in another. Drag the divider to adjust the widths. Choose **Show only this tab** in
the pane you want to keep to restore the single-tab layout.

An exact system-name search with an empty result in Destinations offers an explanation for the selected global or
local ranking. It can identify a hiding filter or show the documented pads, buyers, compatible rings and
hotspot coverage. These observations do not add a system to the ranking.

The menu of a Strategy card lets the player follow its instruction until the tick. The private follow-up
shows the system, the instruction, any relevant faction and the deadline. The player's recorded work and
the system's measured change appear separately. A BGS tick can have an estimated time window and can
also be identified from successive influence readings.

About presents three translated blocks: presentation and privacy, licence and
independence, then data sources and components. An announced release adds its
own paragraph. The licence block links to the source repository and project website.
The release announcement links to its notes. Close receives initial
focus; native keyboard navigation reaches the links and returns to Close.
Closing this dialog leaves its parent window open and adds no service request.

Each system sheet keeps its context, recap, readings, tasks and facets in one native scroll area.
When mining is disabled in the activity profile, Merits and mining, On the ground and Markets offer the shared
activity editor. The sheet still displays recorded sites, sessions and market prices. A market filtered to
ores offers “All commodities”. Selecting it updates the saved market filter. My measurements can show
a session as soon as the journals record refined ore, before the player sells it.
The Score section retains those interface and game-term settings for its
estimate, confidence, factor table, sources and measured-history notes. A missing
rate remains unknown; a supplied zero remains zero. If another activity supplies
the system score, the mining-factor warning remains explicit. The canonical
document keeps its activity table and first-row explanation; the Merits and
mining facet omits them under its existing projection. What to do retains its
own activity presentation. A failed context
change preserves the received content and a cached return renders that context.
The Rules used here section keeps the same captured settings for its three-column
table, selected activity, modifiers, provenance, warnings and Rules screen note.
Its factors describe the selected activity. Measured evidence stays distinct from
community rules; raw source text is preserved. Unknown and zero penalties remain
distinct, and a missing acquisition source does not imply local ore or a sale law.
Canonical command-line documents and all calculations retain their existing owners.
Where to mine keeps the sheet's captured interface and game-term settings for
all eight ring columns, site and RES evidence, acquisition support, landable
bodies and the conditional mixed-hold note. A body-wide observation does not
identify its ring; an unrecorded ring differs from a recorded absence of hotspots.
The Observation column gives the received date and source rather than a new age.
Figures, evidence selection, conditions and canonical command-line documents
remain under their existing owners.
The sale assessment uses the sheet's captured interface and game-term settings
for its retained option, presence, methods, explanations and summary link.
Its canonical document retains six columns; the compact mining facet shows
the first four and links to Markets. The received station detail keeps those
settings when opened or reopened, including after a failed context change or
a cached return. The market quotes keep their separate owner and freshness.
Unknown demand differs from zero demand. A partially supplied price card with
no quote age says that the age is unknown; it does not imply a fresh quote.
Buyer selection, penalty factors and price calculations remain unchanged.
The live banner displays [received actions](live-activity-banner.md) with their
dates and limits; system assessment remains in the summary, with advice and
private goals under their existing owners.
Ore choices in the ground entry form follow the alphabetical order of displayed
names within the existing groups. Prices remain visible; the body summary keeps
its separate order by value. Changing game terms preserves the draft and selected ore.
An ordinary ground-row click opens its existing entry form. Unknown location
coordinates leave the input empty; the table keeps its dash for display.
Drag the divider above the form to change its height, or focus the divider and
use Up/Down. Home restores the initial split. The open panel retains the chosen
height when the form is folded and reopened, within the available space.
Fields and ore choices share one scroll area; the note and save actions stay
outside it. The system sheet's outer scroll still exposes other sheet content.
What to do omits the equipment inventory and technical weapon tables. The same
observations still inform combat estimates. My measurements and combat Operations
in Rules show only the current combat summary and its dated conditions. They
do not build the historical loadout, group, interval, provenance, payment,
trip or counter tables, nor a link to their removed interval section. The
underlying profiles, calculations and complete internal technical presenter
retain their existing contracts.
The full recap receives the height it needs; scrolling exposes lower controls in compact windows
or at larger font sizes. The layout keeps the native minimum sizes of all facets, so scrolling
may also be needed at ordinary font sizes.

The system facts displayed during Powerplay loading and the live FSS task's
pending/completed details use the interface language captured for that sheet.
Game states, economy and security terms retain the separately selected client
language. Population thresholds and UTC timestamps stay unchanged. A failed
context change keeps the previously received document and task text in their
original context. The six on-site routine instructions and shared planetary
task use the same captured settings. Commodity terms retain their document
tooltips, while task rows show their plain words. Structured RES advice is
preserved across canonicalisation and rendered with the captured settings;
received prose and names remain opaque.
Manual RES notes and their availability text also retain the captured settings.
Ring names remain opaque; note order, dates, unknowns and the distinction between
an absent RES and an unknown level are preserved. The received primitive labels
are reused without translating them when applied. Summary and note labels retain
their native elision: a complete stored value or tooltip does not guarantee that
all of it is painted at a given width.
Penalty reading details and their summary prefix use the same captured settings.
For current recorded penalties, the French interface retains relative ages and
the English interface retains dates. Recorded, estimated, stale, unknown and out-of-scope readings keep
their existing meaning and priority. A failed context change retains the received
text and date. Form choices and their help retain their separate editor owner.
Other live details keep their existing presentation; this does not establish
a universal language or cache guarantee. Canonical command-line documents and
task destinations remain unchanged.

The hold line under What to do uses the sheet's captured interface language.
It distinguishes identified cargo from any remainder whose contents are not
itemised, without changing quantities, sale estimates or the existing table.
An unknown inventory stays unknown; a positive total without named contents
does not mean an empty hold. The live banner keeps its separate presentation.

The hold's destination table uses the same captured interface language and the
separately selected commodity terms, including their tooltips. Counted tonnes
and quantities outside the calculation refer to this mining plan, not to whether
the cargo can be sold for credits. Surface locations retain their received body;
an unknown station type only labels the body without inferring a surface site.
Unconfirmed price freshness remains distinct from a dated price. The calculation
source is shown as received and can retain its original language; the note about
assessment factors does not claim a measured penalty.

What to mine here in Merits and mining uses the sheet's captured interface and
commodity/RES term settings, including its summary link. The existing four-row
selection and each option's hourly estimate stay unchanged. The note distinguishes
a recorded penalty factor from an unknown separate factor; it does not promise
that every displayed estimate includes known penalties. A blocked mining activity
keeps its received reason, which can retain its original language. Canonical
documents keep their existing labels and the Targets page remains separate.

Changing to a different system resets the outer vertical scroll after the loading state has been
applied. Updates to the same system retain the scroll position, subject to the native range clamp.
Tab reveals the focused control; document scrolling and sheet scrolling retain their native behaviour.

The journal folder status on the Settings screen uses a read-only plain-text value. Long path segments wrap
without adding characters to copied text. Its height follows the complete document, including status notes;
Tab and Shift+Tab leave the value, and keyboard focus has a visible outline.


The context facts in Merits and mining follow the sheet's captured interface
and game-term languages. System multiplier is a relative factor, not tonnes
or merits per hour. Effect, distance, Stronghold Carrier evidence and notes keep
their existing order, conditions and dates. A missing multiplier or note stays
absent; an unknown carrier is not reported as absent. Received source prose
remains unchanged unless its owner explicitly carries a renderable message.
The canonical document and other facts retain their existing contracts.


### Recognised commander in Game profile

The Settings screen shows the commander name returned by the existing reader for the active
journal folder. It is read-only and separate from the personal report signature.
Reading starts when Game profile becomes visible, on the existing view worker.
Pending, no recognised commander and unavailable are distinct states. Leaving Game profile or closing the
window rejects an obsolete result; it does not cancel a read in flight.
The existing 60-second name cache remains unchanged, including an absent name.
A folder selected for the next launch does not replace the active folder yet.

### Quit from Application

The Application section of the Settings screen provides access to the existing Quit action.
It stops the application through the same shutdown path as the notification-menu action.

### Starter data in Data

The Settings screen shows acquired local starter-data records after the data-folder action.
A recorded installation carries the manifest's declared build date, not an installation date.
A decline is a separate record; both can be present. Missing or invalid dates stay unknown,
and no local record does not prove that starter data was never installed.
The exact installed source, installation time and coverage are not recorded.

The two marker keys are read on the engine's existing startup connection.
The frame passes its existing health snapshot to the read-only group; rendering and navigation
do not request another marker read. Unknown or foreign records do not reuse an older known value.
Local offline, configuration and recorded-choice conditions do not assess server availability
or complete installation eligibility. Download and replacement remain in their existing startup
and command-line flows. The Data page can scroll vertically; fields wrap without horizontal scrolling.
