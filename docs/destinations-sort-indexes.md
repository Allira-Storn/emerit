# Destinations sort indexes

Schema migration 54 adds partial indexes for the rate and merits-per-hour sort expressions, in both directions, and an index identifying rows whose evidence is not canonical JSON. The first launch after the update builds these indexes for existing rankings; its duration and disk use depend on their size.

The indexed path is used only when the schema version and both required indexes are present. It checks the selected run for noncanonical JSON and reads the page and count in the same SQLite snapshot. A run containing such a row uses the previous query, preserving its filtering and error behavior, including for JSON5. The local ranking store and older or incomplete schemas retain the previous path.

On a temporary copy of one 28,491-row ranking, the migration took 12.4 seconds and added 2.91 MiB. Eight full pages for the two sorts, both directions and offsets 0 and 100, were identical and fell from 2.4–2.7 seconds to 0.27–0.31 seconds. With an offscreen window and simulated ranking admission, two header clicks fell from 4.1–4.2 seconds to about 1.0 second. In a separate 5,000-row insertion experiment, index maintenance added about 0.55 seconds before commit. These observations do not guarantee the user's end-to-end timing or predict the cost for other ranking histories and filters.
