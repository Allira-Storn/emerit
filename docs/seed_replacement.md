# Replacing a reference database

Installing a reference database preserves a bounded, explicitly named set of
local choices, including interface settings, ship roles, private BGS goals and
encrypted webhook settings. The incoming database does not provide the player's
choices. Position, cargo, journal cursors and derived activity history are not
restored as settings. No private choices are exported to a public seed.

The installer first prepares an owned staging file. It admits the complete
SQLite schema against Emerit's canonical migrations before running integrity
checks or making writable changes. It checks the migrated schema again before
transferring local settings. Unexpected triggers, views, constraints or other
schema objects are refused. A logically equivalent schema rewritten by another
tool can also be refused; the installer does not normalise arbitrary SQL.

Local values are received with their original SQLite types and opaque contents.
Replacement is refused if local settings are unreadable, oversized or inconsistent;
no settings are silently dropped. The transfer allows at most 10,000 values, 1 MiB per
value and 32 MiB in total. These are software limits, not game rules.

Connections opened through Emerit's database factory hold a shared usage lease.
Replacement requires exclusive use. On Windows, native file guards also exclude
ordinary SQLite connections outside that factory through the final atomic
replacement. A busy database, unsafe file identity, incompatible journal state
or failed preparation leaves the existing database in place. Existing database
replacement on other platforms is conservatively refused until equivalent
native exclusion has been established.

The staged database is complete before the exchange. After a successful
exchange, late cancellation or cleanup cannot turn that installation into a
reported failure. No network refresh control or new automatic download is
introduced; the player's existing installation choices still control downloads.

## Opening an older local database

Emerit needs exclusive use of an older database while it upgrades the schema.
For example, a collector still using schema 81 must stop before Emerit can
upgrade that file to schema 82. If the database is busy, close other instances
of Emerit, stop any running collection and try again. The welcome screen keeps
your draft while you do this.

Emerit checks the file identity and schema version again when it resumes shared
access. If the file changed or disappeared during the handoff, opening stops.
Instances using the current format can still share the database. The upgrade
guard applies to connections that participate in Emerit's usage leases.
Windows also checks for other clients that already have the file open. Keep
external SQLite tools closed throughout the upgrade, as this initial check
cannot prevent an unrelated program from opening the file later.

## Preparing a public price snapshot

From a local copy of the Spansh populated-galaxy dump and an Emerit database, run
`emerit --no-env-file seed build --dump galaxy_populated.json.gz --community-db emerit.sqlite3 --out starter`.
The default area covers 800 light years around Sol. The builder creates a new database with the standard mining
commodity list. The map supplies the identities of fixed ports. The market snapshot covers port and commodity pairs
with attributable EDDN receipts. Each pair gets the newer of its original public receipt and the dated catalog quote.
A public withdrawal can remove a bid. Conflicting latest
receipts leave the dated catalog quote available. An old quote remains useful when it is the latest attributable one.

The export reads the public price, demand, supply and galactic mean at the receipt's original timestamp. A later
confirmation can come from the player's own market and has no bearing on that timestamp. The file contains one
observation per retained quote. The manifest records the map's modification date, the package build date, the
number of supplemental EDDN quotes and the newest such observation. Its `file` field names the matching compressed
database by its hash. Distribute that file and `seed.json` together. During first launch, choose **Open a local file…**
and select `seed.json`. Emerit verifies the archive and checks the local profile again immediately before installation.
The local choice works offline. The command-line equivalent is `emerit seed install starter/seed.json`.

A builder with cached EDGalaxyData daily archives can also pass `--public-archives eddn_archive`. Each system
receives its latest coherent Powerplay observation and faction roster. The installed roster keeps the date,
the membership, and any corroborated controller and economy. A later change of control supersedes that
observation. When the public reports disagree about the controller, the membership can still be used.
A docked location can identify a new fixed port. A new system inside the requested radius needs a population reading or a fixed port. Disagreements about a
port's identity prevent the builder from assigning community prices to it.

The local database can supply original EDDN Powerplay samples and complete surface scans of individual rings.
A complete scan can establish which hotspots are absent. A mineral listed only in a later personal confirmation
stays out of the public snapshot. Systems, ports and ring identities come from the independent map and public
archives. The manifest lists the number and latest dates of the included public observations. Reimporting a
catalog preserves the date of its coverage, so an old map leaves missing ring surveys eligible for collection.

## Local status in Settings

The read-only Starter data group describes only the two local marker keys acquired at startup.
seed:installed stores the manifest's declared build date, not the installation time.
An installation without a manifest can leave no such marker. seed:declined is independent;
neither date establishes which record should take precedence. Empty or malformed values retain
their marker's presence while its date remains unknown.

The configured URL and later Spansh imports do not establish the installed starter data's source
or coverage. This display adds no download, replacement or reproposal action and does not change
the existing preservation contract.

## Automatic first-run offer

The automatic offer requires a fresh, read-only check of the actual local database.
A small database is not enough to authorise replacement. Personal history, local
targets and collection choices, operational history, and any installation or
decline record prevent the offer. Unclassified content, unreadable values, schema
differences or a changing database also prevent it. Even public or default data
can conservatively prevent the automatic offer when its origin is not established.

Only an absent database or the current canonical schema containing nothing beyond
the complete set of preservable named choices can qualify. The same protection
runs again before a download client is created and under the existing exclusive
replacement guards before the final exchange. The automatic path cannot bypass
these checks through its internal force option. Explicit command-line replacement
and installation from a file retain their existing policies.

The offer explains a refusal without displaying local values. A failure or
cancellation does not record a decline; any later automatic offer requires a fresh
admission. Continuing without a download on an untouched offer still records the
existing decline choice. This change adds no reproposal or download action to
Settings and does not establish a general first-run assistant.

## Cancelling a download

The existing Skip button becomes Cancel while the download thread is working.
Requesting cancellation disables that action and keeps the cancelling status
visible until the thread has actually stopped. Cancellation is cooperative at
the existing progress callbacks; it does not interrupt a blocked network or
system call immediately. The engine still waits for the thread to finish.

After a failure, Download and Continue without remain available. A new attempt
clears the previous error and progress display and checks local-data protection
again. Repeated activation cannot start a second worker or clear a pending
cancellation. A completed installation receipt retains priority over a late
cancellation or close request; it is never discarded to start another attempt.

Progress text is translated as a complete phrase, including its decimal MB
units. Unknown totals keep an indeterminate bar; no time remaining is inferred.

