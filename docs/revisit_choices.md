# Review saved profile choices

In the Settings screen, open Game profile and select **Revisit welcome**.
The **Review your choices** window contains the existing Your game,
Your squadron and Your activities pages. It does not repeat the welcome,
language, starting-data or final confirmation pages.

Review the power, optional squadron faction, activities and mining methods,
then select **Save**. Moving between pages keeps the draft without saving it.
The observed commander and squadron information remains separate from the
faction you enter. An old observation does not establish current membership.

A chosen journals folder is validated separately. Saving it stores a preference
for the next launch; the running session keeps its current folder. A folder
set on the command line cannot be replaced here. If Emerit cannot establish
whether folder selection is allowed, that control remains unavailable and
explains why.

**Cancel** discards this window's draft before submission. If an observation is
still running, the window waits for it to finish. After Save has submitted its
work, the window waits for the actual result before allowing it to close.
Confirmed storage and application in the current session are separate results:
if storage succeeded but application is incomplete or unconfirmed, the choices
are not submitted again. If storage itself cannot be confirmed, restart Emerit
and check the saved choices before making further changes.

If a concurrent change is detected before any choice is written, Emerit keeps
the draft and shows the current saved values. Review them before explicitly
confirming again. **Read saved choices again** reacquires those values without
replacing the draft or saving anything. It is available only after an unknown
read or a qualified refusal, never after saved choices or an uncertain write.

The existing engine, database, collector and write queue remain in use. The
seven captured choice fields are checked again in one existing writer
transaction, with the canonical squadron history plan. Language and the
first-launch completion flag are protected against concurrent changes but are
not written by this window. Optional observations are acquired outside the UI
thread; rendering and page navigation do not acquire them again. No community
request, starting-data installation or automatic Discord message is added.
