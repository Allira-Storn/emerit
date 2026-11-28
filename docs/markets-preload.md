# Markets preview

After a system sheet is painted, Emerit may prepare a local Markets preview on a separate worker. This work is optional: a normal Markets read still starts when the player opens the facet, and an unavailable or late preview never replaces it.

A ready preview is admitted only while its captured system, navigation context, market selection, source and cargo information remain eligible. Emerit checks the short database read and its source identity, and limits how long the preview may be held. These checks describe an observation at a point in time; a later database or cargo change can still occur.

The preview is descriptive. Sale actions and nearby comparisons remain disabled until the normal visible read confirms the data. If that read fails, the player can retry it locally; there is no automatic retry loop or new network request. Generic text copying remains available.

Within the same system sheet, an eligible ready preview can survive a change of facet; its original age still applies. When a previously cached guide is restored, Emerit does not start a new preview and revokes any pending or ready preview from an earlier navigation. An eligible confirmed Markets result remains reusable. Otherwise the first Markets click after that return waits for the normal read and can be slower. Preparing a safe preview for such returns remains future work.

Changes to or closure of a sheet revoke its pending preview. The main window requests a cooperative stop of the separate worker when its views stop; a system call already blocked may finish later. A preview is not guaranteed to be ready at the click, and the feature does not promise a particular loading time.

The Markets facet can explain which commodities are hidden solely because a known station pad is too small. It uses the already received observations, preserves the accessible offers and recommendations, and lists all matching stations. Ages are approximate and refreshed on the next render after the displayed minute changes. An anticipated preview remains descriptive until the visible read confirms it.
