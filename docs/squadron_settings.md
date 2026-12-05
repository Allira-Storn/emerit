# Squadron advantages in Settings

Open the Settings screen and select Squadron. Enter a squadron name or faction
to see the advantage selectors and their effective date. Earlier saved choices
and incomplete information keep these controls accessible, even when the name
and faction fields are empty. Showing or hiding them never clears a choice or
saves anything.

The explanation below the date describes its UTC time and how it affects the
recorded periods. Select **Save the squadron** to save your choices. The existing
joining-date limit, duplicate-advantage refusal and warnings still apply.

A squadron name observed in journals remains separate from the faction you
enter. Neither the observed name nor a local faction match confirms current
squadron membership or affiliation.

In the Squadron section, select **Report that I’m not in a squadron** to record
your status. **Withdraw my declaration** lets you enter the squadron
again. Both actions work before you choose a power or activities in Emerit.
The same declaration is available on the welcome screen. Saving starts a period without
squadron advantages. Existing gains retain the advantages of their own
period. A subsequent `JoinedSquadron` event in your game journals reactivates
membership at the recorded time. Rejoining the same squadron restores its
known advantages. Enter the advantages for a new squadron in Settings.

## Local faction preview

With Squadron visible, finish entering a faction name to look it up in local
data. The preview shows the recognised name without replacing what you entered.
It uses the entered faction, independently of the faction followed on the
Strategy screen. It does not save or change any choices.

The count opens the complete received list of locally known systems where that
faction is present. Presence does not mean system control, and the available
local data may not cover the faction's entire presence. A missing system name
keeps its row and exact system identifier. No local match or an unavailable
lookup leaves the count unknown; a received empty list is a known zero.

Each row shows the date of its own presence observation and its age at the
displayed data-reading time. Missing, invalid, naive or future dates remain
unknown. The reading time does not claim that every presence was observed then,
and these dates are separate from the advantages' effective date.

Returning to the same settings or changing display language reuses the compatible
dated result. Changing the faction text immediately revokes its old preview and
any open detail; finish editing to request the new lookup. The list opens from
the received result without another database read or implicit system navigation.

The bounded local reader uses the existing faction resolver and one read-only
connection, with a separate owned view worker. It rejects concurrent database
changes and incomplete results. Its cooperative safeguards are 10,000 rows and
three seconds after opening; existing filesystem, lease and busy waits remain
outside that time budget. These are conservative limits, not measured speed or
coverage guarantees. The preview adds no network requests or writes and keeps
the existing squadron save, advantage and history rules.
