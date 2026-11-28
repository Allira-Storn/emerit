# English coverage guardrails

`python tools/messages.py lint` scans every Python module under `src/emerit`, including newly created modules.
The checked-in `message_lint_registry.json` records each remaining French literal and its number of occurrences in
each file. Empty files are recorded too. A new literal, an extra occurrence or an unregistered file fails the check.
Removing an old literal cannot compensate for a new one, and line-number changes do not invalidate the record.

After translating a layer, run `python tools/messages.py lint --accept-decreases`. This explicit command only records
reductions and new files that already have no debt. It refuses any new French literal and never raises a limit.
Deleted files remain recorded with no debt, so recreating one cannot restore its old allowance. Never regenerate or
raise the baseline to make a failing check pass. Moving existing debt to another module requires translating it first.
`--details` lists the remaining findings with source locations. A successful lint means no regression, not complete
English coverage. The initial E0 registry includes debt previously hidden in shared Strategy document builders.

The detector is deliberately heuristic: accents, French function words and punctuation identify candidates. It omits
docstrings, translation markers, dictionary keys, comparisons, subscripts, logging calls and SQL. The registry can
therefore contain false positives and cannot prove that every unmarked French word was detected. Strict rendering
tests and expert review complement it. Exact game-key exceptions in `share.py` and `strategy.py` are explicit in the
tool; they are not display labels.

Two exact bound-SQL fragments in `seed_preservation.py` and the `utf-16-le`
codec name in `storage/usage.py` are also explicit technical exceptions.
The heuristic otherwise mistakes their spaced placeholders or final codec
component for French. These exceptions do not exempt either module or any
additional display text; the debt registry is not raised.

The exact bounded `CASE WHEN` expression reading `prospect_event_summary` in
`trials.py` is also a technical exception. Its spaced bound placeholder is SQL,
not French punctuation; neither other SQL fragments nor display prose are
exempted by this entry.

## French terminal exceptions

Decision 35 keeps the command line French. The following terminal-exclusive surfaces are read and parsed but exempt:

- `src/emerit/cli.py`: argument help and command-line output; it is not shipped as a screen in `Emerit.exe`.
- `src/emerit/strategy.py:text_report`: the terminal report only.

Shared functions such as `detail_document`, `metrics_sections` and `_cycles_ago` are **not** exempt: their text appears
in the window and remains registered debt until translated. `Refusal` templates already marked `N_` remain checked
through the catalogue and display in the interface language, while their terminal representation stays French.

## Review packets

`python tools/messages.py review --output review.html --path src/emerit/app/frame.py` exports French and
English side by side, including plurals, exact gettext contexts and every source reference. Repeat `--path` for a
layer; omit it for the whole catalogue. Repeat `--screen path/to/synthetic.png` to embed reference screenshots in the
same portable HTML file. Only local PNGs from synthetic fixtures should be supplied. The tool performs no networking.
`--shared-short` selects strings of at most 40 characters shared between files, plus all existing gettext contexts,
to inventory possible homonyms for an expert to inspect. Sharing a string alone is not evidence of ambiguous meaning.

The export shows the existing translations and their source references for manual review. Unmarked text remains in the
separate lint inventory. Generating the report uses the development tools already included with the project.
