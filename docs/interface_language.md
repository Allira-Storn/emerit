# Interface language choices

The window labels Powerplay control points as `PC` in French and `CP` in English; BGS influence differences use
`pt infl.` and `inf. pts`. The display renders shared Strategy messages with these units without changing their Discord
or command-line wording. Column preferences retain their original keys when a displayed heading changes.

Short homonyms use a translation context when their meanings differ: an ongoing BGS conflict is “under way”, while a
running task remains “running”; a mining comparison is a “Ratio”, not a personal report.

The Language control in the Settings screen, under Game profile, keeps the active catalogue
until the next application launch. The current language is always shown beside
the control. Its initial value is not evidence of a stored preference, and the
window does not reread that preference to render the confirmation.

An explicit mouse or keyboard activation submits one choice through the existing
window writer. The control is unavailable while that choice is pending. The
inline result confirms a saved choice only after the owned handle has finished
with a successful COMMIT and its exact language receipt. A later notification
failure does not undo a confirmed COMMIT.

A choice different from the active catalogue applies at the next launch. After
its confirmation, explicitly choosing the active language again saves a separate
choice; its own confirmation removes the need to restart for this setting.
Changing the combo index programmatically does not save a choice.

A refusal proved before submission is shown as not saved. Other insufficient
results remain unconfirmed: the application does not infer a rollback, retry the
write or claim an older choice is still stored. After the existing 120-second
write threshold, the same pending handle can still supply its eventual terminal
result without a second submission. A terminal that cannot confirm the write
leaves the control unavailable for that window. Closing the consumer stops its
RAM-only observation without claiming to cancel an admitted write.

The confirmation adds no preference read, file or network access, new writer,
process restart or live catalogue switch. Other interface settings, game terms,
Discord channel languages and welcome choices retain their existing owners.

Each intention captures the current Engine settings, which can differ from the
settings used to construct the window after a stored profile has been applied.
When no choice is pending or uncertain, a new profile settings object for the
same Engine, database and writer can be admitted in RAM for the next explicit
activation. This does not write or transfer a previous confirmation. A context
change during a pending or uncertain choice keeps that choice unconfirmed and
unavailable, without resubmitting it or accepting a terminal from the old context.
