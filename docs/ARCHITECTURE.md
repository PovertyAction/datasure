# DataSure Architecture

Technical reference for the DataSure codebase: package layout, data flow,
storage locations, and the runtime conventions that views and checks rely on.
For contribution workflow, code quality rules, and the release process, see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Project facts

- Python 3.11+, `src/` layout, package name `DataSure`, CLI command `datasure`
- Build backend: `uv_build`; package manager: uv (`uv.lock` is committed)
- Version: a single static value in `pyproject.toml`, edited only via
  `uv version --bump` (`src/datasure/__init__.py` is intentionally empty)
- Distribution: PyPI only — there is no PyInstaller/NSIS/winget packaging

## Package layout

```text
src/datasure/
├── app.py                  # Streamlit entry point: session state + st.navigation
├── cli.py                  # argparse CLI; launches Streamlit (localhost:8501)
├── assets/                 # Logos and demo CSV data bundled with the package
├── checks/                 # Data quality check modules (one per check type)
│   ├── catalogue.py        #   Every check on a check page: slug, label,
│                           #   icon, group, status, render and headline
│   ├── check_configs.py    #   The page config dict each check starts from
│   ├── context.py          #   PageConfig, CheckData, CheckContext
│   ├── page_loading.py     #   Load a page's config and data (no Streamlit)
│   ├── health.py           #   Summary's check health rows, cached headlines
│   ├── health_deltas.py    #   Each check's change over the comparison period
│   ├── health_period.py    #   Comparison period and as-of helpers (no Streamlit)
│   ├── enumerator_flags.py #   Other checks' outstanding issues by enumerator
│   ├── summary.py          #   Data, submission and progress summary
│   ├── missing.py          #   Missing data analysis
│   ├── duplicates.py       #   Duplicate detection
│   ├── id_duplicates.py    #   ID duplicate/unmatched cards logic (no Streamlit)
│   ├── id_duplicates_ui.py #   ID duplicate cards UI, with correction controls
│   ├── id_corrections.py   #   Card decisions -> log entries (no Streamlit)
│   ├── gpschecks/          #   GPS validation and outlier mapping; review.py
│                           #   turns outlier corrections and acceptances
│                           #   into log entries (no Streamlit)
│   ├── outliers/           #   Statistical outlier detection
│   ├── enumerator/         #   Enumerator performance; response_patterns/
│                           #   compares each enumerator's answers with the
│                           #   rest of the team; attention.py turns every
│                           #   check's numbers into "Needs attention" reasons
│                           #   (compute.py and attention.py have no Streamlit)
│   ├── progress.py         #   Survey progress tracking
│   ├── descriptive.py      #   Descriptive statistics
│   └── backchecks/         #   Back-check comparison workflows; scope.py
│                           #   applies the Duplicates check's Records to
│                           #   Include filters to the comparison
├── connectors/
│   ├── scto.py             # SurveyCTO download/UI (uses utils/scto_api.py)
│   └── local.py            # Local file import (csv/xlsx/json/dta/parquet)
├── processing/
│   ├── prep.py             # Data preparation operations (Polars)
│   ├── corrections.py      # Corrections and accept entries (CorrectionProcessor)
│   ├── correction_log.py   # Correction log schema/backfill, Action enum (no Streamlit)
│   ├── column_names.py     # Stata name rules and mapping for replication (no Streamlit)
│   ├── rename_plan.py      # Rename specs -> old/new pairs, collisions (no Streamlit)
│   ├── row_index.py        # Row-index parsing shared by prep and replication (no Streamlit)
│   ├── form_dictionary.py  # SurveyCTO data dictionary: labels, relevance, PII
│                           # rules and skip-logic stats (no Streamlit)
│   └── data_dictionary.py  # A dataset's dictionary: modes, template checks,
│                           # overlays, workbooks (no Streamlit)
├── replication/            # Stata/Python replication package export
├── surveycto/              # SurveyCTO form contract (xml_contract, xpath) and typed
│                           # cast, dictionary, skip-logic stats, workbook writer and
│                           # PII rules, adapted from surveycto_python_dict; maintained here.
│                           # xlsform rebuilds the design JSON from the XML (HTTP 430)
├── overview/               # Project Overview (no Streamlit): settings.py holds
│                           # the Summary Report settings, builder.py the
│                           # cross-page summary, activity.py the review effort
│                           # and daily counts, fieldwork.py the daily heatmap
│                           # grid, details.py one page's details,
│                           # projection.py its schedule and pace, layout.py
│                           # the card rows, breakdowns.py its suppressed
│                           # breakdowns
├── models/
│   ├── schemas.py          # Pydantic models
│   └── enums.py            # Prep action/method enums
├── utils/                  # Shared utilities (DuckDB, cache, config, charts,
│                           # credentials, SurveyCTO API, UI helpers, ...)
│   ├── column_references.py #  Where check settings/corrections use columns (no Streamlit)
│   ├── correction_form.py  #   Shared correction form used across pages
│   ├── dataset_list.py     #   Import page dataset list view model (no Streamlit)
│   ├── dictionary_ui.py    #   Import page Dictionary controls, dialog and
│                           #   preview tab
│   ├── import_log.py       #   Import log and load records: add, edit, switches,
│                           #   remove, last load (no Streamlit)
│   ├── import_ui.py        #   Import page Connections, dataset rows, and the
│                           #   add/edit/remove dialogs
│   ├── navigation.py       #   Navigation resolver and status types (no Streamlit)
│   ├── nav_ui.py           #   Shared navigation controls and render wrapper
│   └── update_check.py     #   Newer-release check against PyPI (no Streamlit)
└── views/                  # Streamlit pages (top-level page scripts)
    ├── start_view.py       # Project selection/creation
    ├── import_view.py      # Dataset list, Load data and preview
    ├── prep_view.py        # Data preparation
    ├── config_view.py      # Check configuration
    ├── correction_view.py  # Data corrections
    ├── replication_view.py # Replication package export
    ├── project_overview_view.py # Project Overview (aggregates across pages)
    ├── output_view_template.py  # Template for generated report pages
    └── output_view_N.py    # GENERATED per report page; gitignored
```

The `archived/` directory holds legacy code and is gitignored.

## Data flow

1. **Import** (`views/import_view.py` + `connectors/`): SurveyCTO API or local
   files. A SurveyCTO form is typed from its compiled XML: `connectors/scto.py`
   downloads it, parses it with `surveycto.xml_contract.parse_contract`, casts the wide
   JSON with `cast_wide` and keeps the XML and the cast's Arrow schema per form
   version in `logs.duckdb` (`form_definitions`), after the raw save. The schema
   holds the field metadata Polars drops; `processing/form_dictionary.py` casts
   raw back to it to build the data dictionary. An ID whose form XML cannot be
   downloaded or parsed, and that is on the server's dataset list, imports as
   a server dataset CSV instead; any other error fails the import.
   The page lists one row per dataset in `import_log` (`logs.duckdb`), built by
   `utils/dataset_list.build_dataset_list`. Adding a dataset (the
   Source → Connection → Dictionary → Review dialog in `utils/import_ui.py`;
   editing skips Dictionary) only writes its row through
   `utils/import_log.py`; **Load data** imports the rows marked
   Load, downloading those marked Refresh, and records each refreshed
   dataset's load time in `dataset_loads`. The preview reads a dataset
   through `import_ui.preview_table`, cached with `st.cache_resource` on
   `raw.duckdb`'s modification time and size, so a rerun doesn't read the
   table again until something writes raw data
2. **Storage**: per-project DuckDB databases via `utils/duckdb_utils.py`
3. **Preparation** (`views/prep_view.py` + `processing/prep.py`): Polars
   operations recorded in a prep log for reproducibility
4. **Checks** (`views/config_view.py` + `checks/`): configurable per-page checks
5. **Reports** (generated output views): charts and tables per check. Pages
   are read through `checks/page_loading.py` (`load_page_config`,
   `load_check_data`), which Project Overview also uses. Each
   dataset is read from the first of its `corrected`, `prep` and `raw` tables
   that exists (`load_data_with_fallback`). A table with no rows still counts,
   so a prep step or correction that removed every record shows an empty
   dataset rather than older data. `load_check_data` loads the survey data
   and, when the page config names them, the backcheck and tracking datasets
   this way into `CheckData`. The tracking dataset (a tracking file or a
   master list) is used only by Progress: `CheckData.tracking_data_with_rows`
   reaches `progress_report`, `progress_headline` and `resolve_progress`,
   and an empty or unimported one leaves the fixed target in use.
   `checks/progress_tracking.py` checks and keys it (`read_tracking`), gives
   each submission its unit (`assign_units`) and computes the By unit
   levels and the respondent statuses; `resolve_progress(ctx)` is the
   contract other pages read the target, the achieved count and the unit
   targets through
6. **Corrections / replication**: apply corrections; export a replication
   package that reproduces the pipeline outside DataSure. Once an alias has a
   corrected table, any change to its prep data (a re-import, a prep step
   added or removed, or a project bundle re-seeding its prep steps) rebuilds it
   by replaying the correction log against the new prep output
   (`CorrectionProcessor.refresh_existing_corrected_data`). An alias with no
   prep table, such as unprepared backcheck data, is corrected from its raw
   table (`CorrectionProcessor.get_uncorrected_data`)

## Data dictionaries

`processing/data_dictionary.py` is the only way the app reads a dataset's
dictionary (no Streamlit). The import page (`utils/dictionary_ui.py`), the
preview's Dictionary tab and the replication package all go through it.

- **Mode.** Stored per alias in the import log's `dictionary` column and
  resolved by `dataset_mode(source, stored, filename)`: SurveyCTO datasets
  and local `.dta` files (`has_auto`) use `auto` (the default) or
  `auto_template`, other files `none` (the default) or `template`. A null
  or invalid value is the dataset's default, so older import logs need no
  migration. `import_log.save_dictionary_settings`
  writes the mode and keeps or drops the overlay.
- **Overlay.** A template's rows live in `dictionary_overlays` in
  `logs.duckdb`, keyed by alias (`save_overlay`, `load_overlay`,
  `delete_overlay`), with the sheet and row each came from. Never a file
  path: the uploaded workbook isn't kept. `remove_dataset` deletes them.
- **Working it out.** `dataset_dictionary(project_id, alias)` returns a
  `DataDictionary` (variables with `label`, `type`, `choices`, `relevance`,
  `pii` and the fields `from_template`; choice lists; the form's build) or
  `None`. Auto converts `form_dictionary.build_form_dictionary`, which reads
  the latest stored form version, so an overlay is reapplied by variable
  name after a new version; for a `.dta` file, Auto is `stata_dictionary`:
  its columns and inferred types with the labels kept at import. `apply_overlay` merges per cell: a filled cell
  replaces the auto value and is marked unless it equals it, a template
  list replaces the auto list of that name, variables not in the form are
  dropped. A `type`, `choices` or `relevance` that differs from the auto
  value on one column of a form question applies to all its columns (repeat
  instances, select_multiple binaries), since the stats count the question.
  A row naming a question whose columns have other names (`tools` for
  `tools_1`, `plot_size` for `plot_size_1`) applies to each column without
  a row of its own, so a template filled before the data loads still fits.
  Template mode is the template itself, with the project's missing codes as
  `sentinels`. `issues` holds the stored template's warnings (such as
  variables gone after a new form version).
- **Checks.** `check_template(bytes, columns, auto)` returns a
  `CheckReport` of `Issue`s (level, sheet, row, message), errors first.
  Errors block saving; warnings don't. Without `columns` and `auto` (the add
  dialog, before a load) only the template itself is checked;
  `form_unknown` (a SurveyCTO dataset not loaded yet, for an upload or a
  stored template) stops form lists counting as undefined. With a form,
  relevance is checked against question names and repeat scope, as
  `surveycto.stats` reads it; without one, against column names.
- **Workbooks.** `template_workbook` writes the Variables, Choices and
  Instructions template; `prefilled_template` fills it from the current
  dictionary, or for an upload without one from its columns, inferred types
  and a `.dta` file's labels. Before a dataset's data loads (the add
  dialog, or a registered dataset not loaded yet), `dictionary_ui` fills it
  once from the source: a local file's first 10,000 rows
  (`connectors/local.read_data_sample`) and `.dta` labels, or a SurveyCTO
  form's compiled XML (`connectors/scto.download_saved_form_xml`, with the
  server's saved password) through `form_template_dictionary`, one row per
  question. A file or form it can't read gives a blank template and a note
  why. `dictionary_workbook` writes the shared
  dictionary with `surveycto.codebook.save_codebook`: for Auto + template it
  applies the marked values to the form's build and recounts
  `stats_rows` with the template's relevance and lists (a column's
  relevance applies to its question, so it can't vary within a repeat), and
  for Template it builds the same structures, counting each column only
  where its relevance holds on that row and setting missing codes apart from
  the answers. A template `pii` gives
  `contains_pii` (yes) or `cleared_by_template` (no); an upload's column
  with no `pii` is `not_checked`.
- **data-dict.yaml.** With **Include data-dict.yaml** ticked on the
  Replication page (off by default), `replication/data_dict.generate_data_dict`
  writes `1_docs/2_codebooks/data-dict.yaml`
  ([data-dict spec](https://data-dict.tidyverse.org/spec.html)) from the
  same `DataDictionary` as the workbook, describing the corrected Parquet
  file by its column names. It is never a second dictionary builder. A
  variable's label is `label`; a `select_one` on a text column is an
  `enum` whose `values` map each code of the choice list to its label; a
  `pii: yes` column gets `display: restricted`; the key column keeps
  `primary_key`. The only values taken from the data are the `range` of
  numeric (`number(quantity)`) and date columns the dictionary describes
  and doesn't mark `pii: yes`. The spec requires sample `examples` for
  `string`, `number` and `number(id)`, which DataSure never writes, so those
  columns (and numeric codes, select_multiple, PII numbers and dates) carry
  no `type` and give theirs in `description` (`Type: text.`, plus the
  choices). Without a dictionary (mode None) each column has its type only.
- **PII decisions.** `processing/pii.py` (no Streamlit) decides what leaves
  DataSure. `pii_decisions(project_id, alias, frames)` is the one reader,
  in this order: the key column is kept; an action saved in the PII review
  (`pii_review` in `logs.duckdb`, one row per alias and column, written by
  `utils/pii_ui.py` from Prepare Data); the template's `pii_action`
  (`Variable.pii_action`, stored with the overlay); a column the dictionary
  flags (`contains_pii`, template `pii: yes`) is masked and one it clears is
  kept; a column `detect` flags by name (`name_rule`) or value pattern
  (`find_patterns`: email, phone, card with Luhn, IBAN, SSN, IP, URL) is
  masked; a form's `may_contain_pii` column is masked until a saved model
  scan has read it. Actions are `keep`, `drop`, `mask`, `hash` (HMAC-SHA256
  with the project's `pii_salt`, which never leaves `logs.duckdb`), `code`
  (`pii_code_map_{alias}`) and `text` (spans replaced by `[LABEL]`; the
  model reads long values in overlapping windows). The
  optional `pii` extra (GLiNER2, loaded from the local Hugging Face cache
  only) adds names and places to the scan and to `text`. UI choices are not
  kept in the overlay because a template upload replaces it.
  `build_replication_package(include_pii=False)` applies a `Redactor` to the
  raw, prepped and corrected frames, the correction log and the prep log
  before any artifact is generated; with `include_pii=True` it writes
  `4_output/3_logs/pii_decisions.csv` instead. Review rows and code maps
  don't travel in project bundles and are deleted with the dataset
  (`import_log.remove_dataset`).
- **Indirect identifiers.** `processing/disclosure.py` (no Streamlit)
  measures k-anonymity over a dataset's quasi-identifiers: `risk(df, qis,
  k)` returns counts only (records below k, uniques, each column's
  contribution). `generalize` recodes (bins, top- and bottom-coding, date
  to month or year) and `suppress` blanks cells greedily, a blank being a
  value of its own. One `Settings` per dataset (quasi-identifiers, k, rules,
  suppression, who accepted remaining risk and when) is a JSON row in
  `disclosure_settings` (`logs.duckdb`), edited on the PII review's second
  tab, deleted with the dataset and not in project bundles.
  `package_builder._limit_disclosure` applies it after the `Redactor` to
  the raw, prepped and corrected frames (`Settings.for_columns` follows
  renames back to the raw names). `apply_together` works suppression out
  once, on the final data, and blanks the same cells in the other frames by
  the key column, so a join on the key can't undo it. It raises
  `DisclosureRiskError` when any frame still has records below k and nobody
  accepted that (`Settings.accepted` ties an acceptance to the settings it
  was given for), and leaves out correction-log entries on changed columns. In text, `model_spans(...,
  indirect=True)` also returns `INDIRECT_LABELS` spans, which the `text`
  action replaces with their label.
- **GPS displacement.** `processing/spatial.py` (no Streamlit, numpy only)
  moves a dataset's GPS point for de-identified exports. `displace` follows
  the DHS method (urban up to 2 km, rural up to 5 km, 1% of rural up to
  10 km; uniform distance and bearing on a sphere); `aggregate` snaps to
  the centre of a grid cell. Each record's draw comes from
  HMAC(`pii_salt`, key), so a record moves the same way in every table and
  on every export, whatever rows come with it. With the optional `spatial`
  extra (shapely) and a GeoJSON of administrative units, a draw is repeated
  until the point stays in its unit; one that can't is blanked and counted.
  One `SpatialSettings` JSON row per dataset lives in `spatial_settings`
  (`logs.duckdb`), edited on the PII review's GPS tab. `pii_decisions`
  keeps the two coordinate columns when settings are active (they are
  masked by the name rule otherwise), and `package_builder._move_gps`
  applies the settings to the raw, prepped and corrected frames (resolving
  the key and the coordinates to each frame's own names) and leaves out
  correction-log entries on the coordinates. Coordinates with GPS settings
  are taken out of the disclosure settings; a frame with only one of the
  two columns has it blanked. `_redact_prep_log` follows rename steps
  (`_aliases`), so a step on an earlier name of a changed column is
  redacted too.
- **Study IDs.** A de-identified package replaces identifier values with
  study IDs (`S` and eight random digits from the system generator). The
  crosswalk is one `study_ids` table per project in `logs.duckdb`, keyed by
  (ID group, original value), so a value gets the same study ID in every
  dataset and on every export, and links between datasets survive. A
  column's group is `pii.id_group`: the group saved with its `study id`
  action, else `KEY` for `PARENT_KEY`, else its imported name.
  `pii.id_columns` lists the `survey_key` and `survey_id` of every check
  page of the project (not only of the alias); `pii_decisions` forces the
  `study id` action on those and on `PARENT_KEY`, and defaults to it for
  columns detected as IDs. `id_text` normalises a value before lookup
  (`101`, `"101.0"`, `" 101"`). The builder extends and saves the crosswalk
  (`build_study_ids`, `save_study_ids`) before `Redactor` runs;
  `Redactor` maps with `replace_strict` and raises `StudyIdError`, which
  stops the build, when a value has no study ID. The correction log's
  `KEY`, `ID` and corrections of an identifier are mapped by
  `Redactor.log_ids`, which looks `ID` up in the dataset's survey ID
  columns only (`survey_id_columns`) and replaces `status_reason`; a
  correction's `reason` on a study-ID column is replaced like any other.
  `study_id_crosswalk` and `import_study_ids` back the
  Replication page's download and restore; no package contains the
  crosswalk. A de-identified package also blanks the log's `user` column.
- **Stata labels.** `connectors/local.import_local_file` keeps a `.dta`
  file's variable and value labels, read with `polars_readstat.ScanReadstat`,
  in `stata_labels` (`logs.duckdb`, one JSON row per alias); importing
  another file type clears them.
- **Not in project bundles.** Dictionary modes and templates don't travel
  in a configuration bundle yet; a dataset applied from one starts at its
  source's default.

## Correction log

Every correction and acceptance, from the Correct Data page or a check page,
goes through `CorrectionProcessor` (`processing/corrections.py`) and is
recorded in `corr_log_{alias}` in `logs.duckdb`. Logs are scoped to the
dataset alias, not the report page, so all pages that use a dataset share its
log; backcheck data has its own log under the backcheck alias. The schema,
the `Action` enum and the backfill rules for older logs live in the
Streamlit-free `processing/correction_log.py`, which the replication package
also reads.

- **Actions**: `modify value`, `remove value` and `remove row` change the
  data. They are applied to the corrected table in `corrected.duckdb` and
  replayed, in log order, when the prep data changes. `accept` never changes
  the data and is skipped on replay and in the replication script.
- **`source`**: the page that made the entry: `corrections_page`, `outliers`,
  `constraints`, `duplicates` or `gps`. Entries logged before the column
  existed are backfilled as `corrections_page`.
- **`user`**: who made the entry: the Reviewer name from
  `utils/reviewer.py`, else the OS login. Null for older entries.
- **`accept`**: identified by (`check_type`, `KEY`, `column`), where
  `check_type` is one of `ACCEPT_CHECK_TYPES` (`outliers`, `constraints`,
  `gps`). A GPS acceptance has no column; its `current_value` records the
  latitude and longitude. `CorrectionProcessor.get_active_acceptances` returns
  only acceptances whose recorded value still matches the corrected data, so
  an acceptance lapses when the value changes. `severity` is `hard` on an
  acceptance of a hard constraint violation.
- **Atomic apply**: `CorrectionProcessor.apply_corrections` applies a list of
  entries all or nothing. GPS coordinate changes (one entry per coordinate
  column) and duplicate card saves (one entry per changed record) use it.
- **`status` / `status_reason`**: the outcome of the last replay of each entry.
  An accept row is `Inactive` when `get_active_acceptances` would drop it;
  its status is judged against the final corrected data on replay and on
  every log append. Replay finds each entry's record by the KEY column the
  check config sets for the dataset, or, if none is set, by the first column
  holding the entry's KEY.

The shared correction form lives in `utils/correction_form.py`
(`render_correction_form`, `render_correction_inputs`,
`apply_correction_entries`), with widget keys namespaced per caller. The
Correct Data page renders it in full, and the Outliers page renders its
inputs prefilled with the KEY, column and current value. GPS renders its own
two-coordinate form in `checks/gpschecks/report_ui.py` and reuses only
`get_current_value` and `apply_correction_entries`; duplicates use card
controls that save through `CorrectionProcessor.apply_corrections`.
Check-specific logic that turns a
selection into log entries is kept free of Streamlit: `checks/outliers/review.py`,
`checks/gpschecks/review.py` and `checks/id_corrections.py`.

Backcheck mismatches are never corrected or accepted. Their attributions are
written to the append-only `bc_attribution_{page_name_id}` tables in
`logs.duckdb` by `checks/backchecks/attribution.py`, one table per report
page. The latest entry per survey KEY, backcheck KEY and column applies while
the survey and backcheck values are unchanged, and only feeds the adjusted
error rate.

## Project Overview

An opt-in page for PIs and donors, registered first under "DQA Reports"
(`app.py`) only when `SummaryReportSettings.shows_overview` holds: enabled,
with at least one existing page included. It shows aggregates only, never
rows, identifiers, GPS points, free text, column names or reviewer names;
any field added to it must keep to that. The one exception is a breakdown:
the column a field data manager chose (never an identifier or GPS column)
and its values as group labels, with small groups suppressed.

- **Settings.** `overview/settings.py`: `SummaryReportSettings` (enable
  toggle, title, description, `included_pages`) saved as
  `settings/summary_report_settings.json` and edited in the Summary Report
  section of Configure Checks: `config_view._render_summary_report` shows
  the status (`_summary_report_status`) and a Set up / Edit button opening
  `summary_report_dialog`, whose body (`_summary_report_dialog_body`) starts
  from the saved settings, so it both sets them up and edits them. Pages
  are included by `page_name_id`, the ID their settings files and check
  tables use, so removing a page never moves an include onto another; an
  include for a page that no longer exists is kept but ignored. The dialog
  also sets up to `MAX_BREAKDOWNS` (3) breakdown columns per included page
  (`breakdowns`, keyed the same way; `_breakdown_picker` offers
  `breakdowns.breakdown_choices` and warns above `MANY_VALUES`, 50, distinct
  values) and the `suppression_threshold` (default 5, 2 to 100).
- **Builder.** `overview/builder.py`. `build_overview(project_id, settings,
  comparison)` returns a `ProjectOverview`: one `PageSummary` per included
  page and the `Totals`. It computes no check itself: each page is loaded
  with `page_loading`, its figures are Summary's rows
  (`catalogue.check_health_rows`, which `summary_check_health` also uses, so
  they share the headline cache and agree by construction) and its progress
  is `resolve_progress`. Issues are the rows whose headline counts issues it
  can resolve (not informational, with an outstanding and a resolved count:
  Duplicates, Outliers & Constraints, GPS Checks, Backchecks); the backcheck
  error rate is the Backchecks headline's `rate`. Rows that aren't ready are
  left out, a row that errors is named in `PageSummary.unavailable`, and a
  page without survey rows comes back with `has_data` False. A change
  (`Comparison`: Summary's saved period, read by
  `health.saved_comparison_period`) is the sum of the rows' deltas, and a
  total is None whenever one of its parts is, so a part is never shown as
  the whole. The combined target and percentage are set only when every
  included page has data, a target and the same progress basis. A page whose
  loading raises becomes a summary holding `PAGE_ERROR`
  (`safe_page_summary`); the reason is only logged.
- **Effort and fieldwork activity.** `overview/activity.py` reads each included
  page's correction log (`corr_log_{alias}`, read once per survey when pages
  share one) and backcheck attribution log. `Effort` counts correction-log
  entries of any action, attribution-log entries, distinct reviewers (the
  `user` of either log; null users are not counted) and distinct
  correction-log days, each with its change since `Comparison.start`
  (entries logged after it; for reviewers and days, the count now less the
  count then). Reviewer names never leave the overview package.
  `daily_counts` counts dates per day: corrections by log date
  (`daily_corrections`, once per survey) and interviews by the date each ID
  was first completed, from `progress.resolve_progress_series` (the
  Progress check's date column), which also gives the page's first and last
  submission and field end date (`PageSummary.fieldwork`, a
  `fieldwork.PageFieldwork`). `builder.project_activity` lays them out with
  `fieldwork.fieldwork_grid` into `Activity.fieldwork`: weeks from
  `Comparison.week_start`, from the week of the first submission to the
  week of the last or of a later field end date, a `CellState` per cell,
  one `EndLine` per distinct end date, and the side figures. A page whose
  logs can't be read is named in `Activity.unavailable`. The view draws
  the cards in rows from `layout.card_rows`, their figures with
  `ui_utils.stat_list`.
- **Survey details.** `overview/details.py`: `page_details(project_id, page,
  comparison)` computes one page, the one picked on the view. It reuses
  `builder.load_page` (the page's context, window and Summary rows) and
  returns progress with its basis (`counts_submissions` when no completion
  condition is set), the cumulative series and field end date
  (`resolve_progress_series`, with `PageDetails.projection` from
  `overview/projection.py`: the schedule, the pace over `PACE_DAYS` and the
  projection or estimated finish), the checks table (ready checks whose headline
  counts issues, or whose row errors; values as Summary shows them, with
  the change only when it computed, and no reasons), backcheck figures when
  Backchecks is ready (the row's `rate` and attributions, with
  `backchecks_rate_change` and `backchecks_coverage` from
  `backchecks/report_ui.py`) and `ActionCounts` by action, and the page's
  saved breakdown columns still allowed (`breakdown_columns`).
  `safe_page_details` turns a raise into `PAGE_ERROR`.
- **Breakdowns.** `overview/breakdowns.py`: `page_breakdown(project_id,
  page, column, threshold)` returns a `Breakdown` of one page by one column
  (survey rows, as text, blanks as "(no value)"), with suppression already
  applied; `builder.load_context` reads the page. Columns are limited to
  `breakdown_choices`: every survey column but the identifiers mapped in the
  page config (`survey_key`, `survey_id`, `enumerator`, `team`,
  `backchecker`, `backchecker_team`), the page's GPS columns
  (`gpschecks.compute.gps_setting_columns`, including a geopoint's
  SurveyCTO parts, plus any column `find_gps_columns` detects), and the
  columns that may be free text (`_offerable`: more than 50 distinct
  non-blank values, or a text column where more than half the distinct
  answers occur once). A suppressed group still shows its label, so this
  filter is what keeps free text off the page. `allowed_columns`
  re-applies it at display time to the saved columns only (nothing when
  none are saved), so a column mapped as an identifier, or one whose values
  came to look like free text, after it was chosen is never shown. The
  dialog keeps such a saved column chosen, marked "(not shown now)", so
  a category column withheld on a small dataset is not lost. Blanks
  (null or empty strings) group as "(no value)". `group_table` keeps the 15
  largest groups (ties by label) and folds the rest into "Other" ("Other
  (all remaining)" when a shown group is called "Other"), then suppresses: a group below the threshold is
  `Hidden.PRIMARY` ("<N"), and when exactly one is, the smallest shown group
  is `Hidden.SECONDARY` ("hidden"). A hidden group's numbers are dropped, so
  they never reach the view; `Breakdown.suppressed` drives the privacy
  notice, and the page totals are never suppressed. Open issues by group
  come from `catalogue.enumerator_other_checks` with the breakdown column as
  the scope's enumerator and `slugs=ISSUE_CHECKS` (Duplicates, Outliers &
  Constraints, GPS Checks): the same counters the Enumerator page uses, so
  a record holding a duplicated ID counts once. Missing Values has no such
  counter, and the Backchecks counter leaves out mismatches attributed to
  the backchecker or respondent, so both are left out. Issues the counters
  can't place go to "(no value)" when the data has that group; otherwise
  they are `Breakdown.unplaced`, counted in the page total and named in the
  caption. Group targets come
  from `progress.resolve_group_targets(ctx, column)`, which reads the
  page's `TrackingReference` through `_load_progress`, as
  `resolve_progress` does: it gives `GroupTargets` (each survey value's
  unit or parent, matched as `assign_units` and By unit match them, the
  targets of units above 0, and completed IDs per unit or parent, placed
  by the unit `assign_units` gives each row, so % of target matches By
  unit) when the column is a unit column (a tracking file's `survey_unit`
  or `tracking_unit`, a master list's unit column) or a parent column, and
  otherwise a `NoGroupTargets` reason, kept on `Breakdown.no_targets`.
  `group_table` first merges values naming one unit or parent into one row
  ("01 / 1", or "01 / 1 (same unit)" when a value already has that label,
  so no value's row is replaced), folds targets into "Other" counting each unit once, and
  drops them with the rest of a hidden row. When the one primary group has
  a target, the secondary is the smallest shown group with a target (any
  shown group if none has one), since the page's achieved count is shown on
  its card and would otherwise give the primary's completed IDs; the page's
  target and achieved count stay unsuppressed.
- **View.** `views/project_overview_view.py` draws each page's card in its
  own `st.fragment` (calling `safe_page_summary`), then fills the totals row,
  placed above the cards, from `project_totals`. Below them it draws the
  effort row and the weekly charts stacked by page, from
  `project_activity`, and the Survey details fragment: an
  `st.segmented_control` of the included pages, computing only the chosen
  one with `safe_page_details`. When the page has breakdown columns, a
  nested `_breakdown_section` fragment draws a "Break down by" selectbox,
  the table (with an "All submissions" total), the privacy notice when `suppressed`, a caption naming the
  checks counted, and a caption on where group targets come from or why
  there are none; Target and % of target columns appear when
  `Breakdown.has_targets`. Page-level AppTest tests live in
  `tests/overview/test_overview_page.py`, which runs the view file with the
  real Streamlit, since `tests/views` imports views against a mock.

## Generated output views

Report pages are created at runtime: `ConfigurationService`
(`utils/config_utils.py`) copies `views/output_view_template.py` to
`views/output_view_{N}.py` for each configured report page, and `app.py`
registers them in `st.navigation`. The numbered files match the gitignore
pattern `output_view_?.py` — never commit them and never edit them directly;
edit the template instead.

### Page menu position

The page menu is in the sidebar unless the `DATASURE_NAV_POSITION` environment
variable is `top` (`app.NAV_POSITION_ENV_VAR`), which a host sets when it shows
DataSure inside a page that has its own side menu. `app.py` passes the position
to every `st.navigation` call. The same pages are registered either way; only
the last group changes its label, from the sidebar's `---` divider to
"Corrections and export", because a top bar shows each group as a drop-down
that needs a name. The sidebar keeps its other content (reviewer setting, demo
help, version and links). On a narrow window Streamlit moves a top menu back
into the sidebar by itself. Text that tells users where to click should say
"the menu", not "the sidebar".

### Check navigation

A check page draws its checks from the catalogue in `checks/catalogue.py`.
Each `CheckEntry` has a slug, short label, icon, group, a `render` function
and a `status` function, plus optional `setup`, `settings`, `setup_hint`
and `headline` fields. Adding an entry is the only change needed for a check
to appear.

- **Status.** Each check module exposes a cheap `<check>_status(...)` that
  returns a `StatusResult` (`CheckStatus` ready, not set up, not applicable or
  error, plus a reason) from page configuration and data shape only. It never
  computes results. `catalogue.nav_items` turns the statuses into `NavItem`s;
  a status function that raises gives that check the error status.
- **Selection.** `utils/navigation.py` is the pure resolver (no Streamlit):
  `resolve_nav` picks a valid URL value, then the saved selection, then the
  default (Summary); an invalid URL value goes straight to the default. And
  `group_selection` picks the remembered or first check when the group
  changes. `utils/nav_ui.py` wraps it for Streamlit and
  is meant to be shared by every page that picks one item from many.
- **Lazy rendering.** `render_checks` in the template runs only the selected
  check. A check that is not ready shows a standard empty state with its
  reason; a not-set-up check then shows its settings (`setup`, or its report,
  which starts with its settings), and a not-applicable check shows its
  settings section alone (`settings`; Outliers, GPS and Backchecks expose
  `<check>_settings_section`, which their reports also start with). The
  not-set-up message ends with the entry's `setup_hint`, "Set it up below."
  by default; Backchecks points to the page linked below instead. Summary computes the outlier and backcheck
  rates inside its own render, so they only run when Summary is shown.
- **Health rows.** Summary ends with one row per other check, each in its
  own bordered container, grouped by navigation group under a shared column
  header (`checks/health.py`:
  `health_rows` builds them, `render_health_rows` draws them). A catalogue
  entry's optional `headline` function returns a `CheckHeadline`
  (`checks/headline.py`): the outstanding value and its detail line, the
  outstanding number, the resolved count, an informational flag and, for
  Backchecks, the error rate as a number (`rate`), each
  computed the way the check computes it but without rendering it. A row's
  state (`RowState`) is derived, not stored: grey not set up or not
  applicable and red error come from the config-only `CheckStatus`; a ready
  row is red if its headline raised (a headline raises, through
  `settings_no_longer_fit`, rather than returning None when the saved
  settings no longer fit the data), amber (flagged) if it has more than 0
  outstanding and is not informational, blue (ready) if it has no headline
  numbers, so nothing is claimed about its issues, else green. Descriptive
  Stats is informational through `status_only_headline`. Headlines run only for
  ready checks and are cached in a small in-process LRU keyed on the page's
  data (row hashes), settings files (content hash, leaving out
  [view state](#view-state)), the logs and intermediate databases
  (modification time and size) and today's date. A headline that depends
  on view state adds it through the entry's `headline_view` (GPS Checks:
  its saved configuration, detection method, clustering column and LOF
  sliders), which `health_rows` puts in that row's key. A headline that raises
  is logged, shown on its row and not cached; the other rows still render.
  The row buttons call `select_nav_item`, so they select the check exactly
  as the navigation does. The navigation itself never shows counts.
- **Health deltas.** A catalogue entry's optional `delta` function, one per
  check in `checks/health_deltas.py` (the catalogue only names them), returns
  a `CheckDelta` (`checks/headline.py`): the change in the outstanding number
  (`DeltaKind` says how it reads: new issues, percentage points, new
  submissions or active enumerators) and the resolutions logged in the period.
  It takes the context, the headline now and a `DeltaWindow`
  (`checks/health_period.py`) holding the period start (`period_start`:
  the date whose end the period starts from, computed from an explicit
  `today` and a `Weekday` week start) and the date columns
  (`health_deltas.comparison_window`: Summary's saved date, else the page
  survey date; the backcheck date for Backchecks; a column not in the data
  counts as unset). The check-level delta functions (`duplicates_delta`,
  `outliers_delta`, `gpschecks_delta`, `backchecks_delta`) take the
  `DeltaWindow` itself. The page config dicts both modules pass the checks
  come from `checks/check_configs.py`. There is no snapshot store: Progress,
  Missing Values and Enumerator Stats recompute the check on the submissions
  dated on or before the period start (`on_or_before`, which keeps undated
  rows so they never count as new) and subtract; a recomputed headline of
  None gives no change. Duplicates, Outliers and GPS Checks instead count
  the current unresolved issues on submissions dated in the period: a
  duplicate ID held by such a submission (even one duplicated before the
  period), a flag on one, because recomputing the IQR or SD bounds, or each
  point's LOF neighbourhood, on fewer rows would move them. Their headlines
  put what they computed (`DuplicatesBasis`, `OutliersBasis`,
  `GPSOutlierSummary`) in `CheckHeadline.basis`,
  which their deltas take as `basis=` instead of computing it again.
  `health_rows` keeps the latest basis of each check outside the LRU,
  matched to the headline's key, so a cached headline still passes it on
  and no basis outlives the data it was computed on. Resolved deltas count
  log entries made after the period start that are still in effect:
  duplicate IDs resolved now that two or more records still held at the
  period start and that a recent `corr_log_{alias}` entry resolved (a removed
  record, or a changed or removed ID; undo deletes the entry), matched to the
  ID through the KEYs its records had before corrections
  (`DuplicatesBasis.resolved_keys`), so the log's own `ID` is not used, flags marked with only the recent active acceptances and
  corrections (`ReviewContext.entries_after`), less the cells a check's
  flag was already accepted or corrected on by the period start
  (`ReviewContext.resolved_by_period_start`), mismatches attributed now
  that `bc_attribution` left unattributed at the period start
  (`_attributed_since`), and for GPS the resolved points whose first GPS
  acceptance or correction, active or not (`GPSReviewLog.history`), is
  recent (`GPSOutlierSummary.resolutions`). Every check counts an item only
  when it was unresolved at the period start, so a later entry on an item
  resolved earlier does not count it again. Deltas share the headline LRU under
  the key `("delta", headline_key, window)`, where `headline_key` is the
  row's headline key `(slug, fingerprint, view_key)`, so the period start
  and the row's own view values are part of it. A delta that raises is
  logged and not cached; its row keeps its numbers and stores the error
  (`HealthRow.delta_error`), which `render_health_rows` shows in the Change
  column with an error marker (deferred display). The Comparison period box
  (`render_comparison_period`) binds the period and week start to the
  `check_health` scope of the project-level view file; without any date
  column it is replaced by a caption and `render_health_rows` drops the
  Change column. Every delta is computed on load: `just bench-health`
  (`scripts/benchmark_check_health.py`) times each check's headline and its
  delta for every comparison period, and Summary's rows end to end with each
  period's deltas, on the demo data and a generated 50,000-row form; it
  flags any delta, and any period's end-to-end delta overhead, over the 1 s
  budget of issue #399. None is over it on the generated form: the slowest
  delta, Outliers, is about 0.3 s in every period, and the deltas add about
  0.7 to 0.9 s to the rows end to end. A check over the budget should compute
  its delta on request.
- **Issues by enumerator.** A catalogue entry's optional `by_enumerator`
  function, one per check in `checks/enumerator_flags.py` (Duplicates,
  Outliers & Constraints, GPS Checks, Backchecks), returns the check's
  outstanding issues by enumerator as `IssueCounts`
  (`checks/enumerator/attention.py`), for an `EnumeratorScope`
  (`checks/headline.py`: the enumerator column and the team chosen on the
  page). The Enumerator report's "Needs attention" list adds them to its
  own reasons through `catalogue.enumerator_other_checks`, which asks only
  ready checks, caches each result on the page fingerprint
  (`health.cached_on_page`, keyed with the scope and the check's
  `headline_view`) and returns a check whose numbers or status raise as an
  `attention.LeftOut` the list shows (deferred display). Each function
  starts from the check's headline through Summary's cache
  (`health.cached_headline`, same key as `health_rows`), so the counts use
  the headline's basis and agree with the check, and the page computes
  nothing Summary already did. Each check module keeps the counting itself
  (`duplicate_records_by_enumerator`, `outliers_by_enumerator`,
  `GPSOutlierSummary.unreviewed_by`, `backcheck_mismatches_by_enumerator`),
  returning a `headline.ByEnumerator`: the counts plus the issues with no
  enumerator, which add up to the check's own total. A check finds its
  issues on all its records and counts only those in the scope's team. The
  rules that turn counts and the report's own numbers into Flagged or Watch
  reasons, against the rest of the team, are in `attention.py` and listed
  in the user guide; `attention_rows` runs each rule on its own and returns
  one that raises in `AttentionList.left_out`.
- **Render wrapper.** Every check renders through `nav_ui.run_guarded`. An
  exception becomes an error state with the traceback in an expander, is
  logged, and is remembered so the navigation marks the check until it
  renders cleanly. `st.stop()` and `st.rerun()` raise `BaseException`
  subclasses, so they pass through. The navigation is drawn after the check,
  into a container placed above it, so the mark appears on the same run.
- **Widget state.** Streamlit drops the state of widgets that are not drawn,
  so a check's widgets are rebuilt from its saved settings each time it is
  opened. Settings loaders must therefore read the settings file directly,
  not through `st.cache_data`. Filter, selection and sort widgets that are
  not check settings are kept as [view state](#view-state).

### View state

`utils/view_state.py` keeps personal view settings in a `view_state` section
of a settings JSON file, so they survive switching checks and new sessions.
On a check page this is the page settings file
(`page_{page_name_id}_settings.json`):

```json
{
  "duplicates": {"survey_id": "hhid"},
  "view_state": {
    "selected": "duplicates",
    "scopes": {"duplicates": {"iddup_survey_sort": "Latest date"}}
  }
}
```

- **Selection.** `saved_selection` / `save_selection` hold the last selected
  item. `render_checks` passes it to `nav_ui.resolve_selection` as `saved`,
  so precedence is a valid `?check=` URL value, then the selection made
  earlier in this session, then the saved selection, then Summary. An
  invalid `?check=` value opens Summary. A saved slug that is no longer in
  the catalogue is ignored.
- **Widget values.** `ViewState(settings_file, scope).bind(key, options=...,
  multi=..., on_change=..., **initial)` returns the widget's `key` and
  `on_change` keyword arguments. Before the widget is drawn, it copies a
  saved value into `st.session_state` when this session has none, and it
  saves the value when the user changes it. A saved value that is not in
  `options` is removed and the widget shows its default; a multiselect keeps
  only the values that still exist. The widget's own default (`index`,
  `default`, `value`) goes through `initial`, so it is left out once session
  state holds a value. `bind_widget(view, key, ...)` does the same for
  helpers that may have no view.
- **Displayed value.** Switching to another check and straight back can
  interrupt the run that would clear a widget's value, so the value survives
  in session state and still filters the output, but the redrawn widget
  shows its default: Streamlit only sends a value to the browser when code
  sets it. `show_session_value(key)` sets it again before the widget is
  drawn. `bind` and `keep` call it.
- **Kept for the session.** `ViewState.keep(key, ...)` keeps a search box's
  value when the user switches to another check and back, without saving
  it: a new session starts with an empty box. The value is kept per settings
  file and scope, so another check page does not inherit it. Used by the
  duplicates "Search by ID or KEY" box.
- **Scopes.** A check's scope is its catalogue slug (`VIEW_SCOPE` in each
  check module). "Reset filters" (`reset_filters_button`) calls
  `ViewState.reset_widgets`, which clears only that scope's saved values and
  their session state. It does not touch the check's own settings. Each
  check draws it beside its settings expander by wrapping the settings call
  in `reset_filters_beside(check_view(setting_file))`; Missing Values and
  Descriptive Stats, which have no settings section, wrap their title.
  Corrections (scope: the check page) draws the action above the selected
  page, and Prepare Data (scope: the dataset) beside the "Preview Prepared
  Data" header.
- **Not saved.** Pagination, search boxes and inputs inside dialogs or
  popovers are never bound, so they start fresh in a new session. Bound
  today: Summary's "Progress by" column and time period; the Progress
  chart view, time period and follow-up queue filters (last outcome and
  minimum attempts); the
  Missing Values
  threshold, date column, group-by and compare columns, all-columns toggle
  and correlation columns;
  the duplicates dataset switcher, card sort, column selector and extra
  report columns; the outliers table toggles, inspected column and extra
  constraint violation columns; the GPS map colour, filter and category
  values, configuration choices, detection method, clustering column,
  distance threshold and Show reviewed toggle; the enumerator page's
  period, week start and team, summary information pills, and statistics
  columns, statistics, column and statistic (the period and week start
  Productivity and Statistics Over Time once saved separately move to the
  page's on first load, Productivity's first); the backcheck comparison
  filters, productivity period and week start, and staff statistics view;
  the Descriptive Stats histogram and value counts choices; and the Prepare
  Data preview's "Columns to show". Descriptive
  Stats saves its column selection to DuckDB, and the GPS outlier detection
  sliders (neighbours, expected proportion) are analysis parameters with
  data-dependent bounds, so neither is view state.
- **Legacy values.** Older versions saved the Summary, Progress, Missing
  Values, Descriptive Stats, enumerator, backcheck and outliers view values
  above, and the duplicates extra report columns, with the check's settings. Their
  `check_view` (`view_factory(..., legacy=(section, keys))`) runs
  `ViewState.adopt_legacy` when opened: a legacy value moves into the
  check's scope (unless one is already there) and leaves the settings
  section, so old files still load and the value then behaves as view
  state. Configuration (Progress and Summary columns and targets, the
  Progress field end date and completion condition) stays with the check's
  settings. Progress targets
  saved under the old `target` and `target_per_period` keys are read as
  `survey_target` and `target_submissions_per_period`
  (`progress.LEGACY_TARGET_KEYS`), but only when the page config has no
  value for that field.
- **Not shared.** View state is personal. `without_view_state` drops it from
  project configuration exports, together with legacy values not yet moved
  (`LEGACY_VIEW_KEYS`, which `view_factory` checks each check's legacy keys
  against), and applying a configuration (a project
  template) keeps the local `view_state` and ignores any in the bundle
  (`utils/project_config.py`). The replication package never reads settings
  files.
- **Other pages.** `ViewState` and the selection functions take any settings
  file. Prepare Data keeps the selected dataset in
  `settings/prep_view_settings.json`. Corrections keeps the selected check
  page in `settings/correction_view_settings.json`, with one scope per check
  page (its `page_name_id`) holding the Survey data / Backcheck data choice
  and the Correction Log filters.
- **Check health comparison period.** Summary saves its Comparison period
  and week start in the `check_health` scope of the project-level
  `settings/project_view_settings.json` (`health.PERIOD_SCOPE`), keyed by
  project, so one choice applies to Summary on every check page. Export never
  reads this file.
- **Last viewed check page.** `render_checks` records the `page_name_id` of
  the check page being viewed as `view_state.last_check_page` in the
  project-level `settings/project_view_settings.json`
  (`nav_ui.PROJECT_VIEW_FILE`, `nav_ui.LAST_CHECK_PAGE`), writing only when
  it changes (`view_state.remember`). With no `page` URL value, Corrections
  reads the record, forgets it (`forget_remembered`) and selects that check
  page, so it opens on the page the user was reviewing, also in a new
  session; forgetting it keeps a page chosen on Corrections until another
  check page is viewed. With a `page` URL value the URL wins and the record
  is kept for the next visit without one.

### Prepare Data and Corrections navigation

Both pages draw one wrapping row of pills with `nav_ui.draw_nav` (items with
no group) and render only the selected item through `nav_ui.run_guarded`.

- **Prepare Data** (`views/prep_view.py`). Before anything is drawn,
  `seed_prep_from_raw` runs for **every** dataset: with no prep steps logged,
  raw data is copied into the prep table. This must not move into the
  selected dataset's render, because Configure Checks and the replication
  package read columns only from prep. `dataset_status` dims a dataset with
  no imported rows (missing, or zero rows and no steps); a dataset whose
  steps removed every row stays ready so the step can be removed. The
  dataset's position in the sorted list (`step_index`) still namespaces its
  widget keys and is passed to `prep_add_step` / `prep_remove_step`.
- **Corrections** (`views/correction_view.py`). Item slugs are page
  `page_name_id`s; the selected page's position in `check_config` is the
  index `render_correction_tab` and `load_tab_config` use. `check_page_status`
  dims a page with no survey KEY column or no survey data in the corrected,
  prep or raw database (it only checks the table exists). Precedence: a valid
  `?page=` value, then the check page last viewed (see
  [View state](#view-state)), then the selection made earlier in this
  session or saved, then the first page.

## Cache and data locations

Resolved by `utils/cache_utils.py`:

- **Development** (a `pyproject.toml` exists in the working directory):
  `./cache/`
- **Installed, Windows**: `%APPDATA%/datasure/cache/`
- **Installed, Linux/macOS**: `$XDG_DATA_HOME/datasure/cache/` or
  `~/.local/share/datasure/cache/`

Per project (UUID-keyed):

- `cache/{project_id}/data/` — the DuckDB databases `raw.duckdb`,
  `prep.duckdb`, `corrected.duckdb`
- `cache/{project_id}/settings/` — `logs.duckdb` (import/prep logs, the
  correction logs `corr_log_{alias}`, the backcheck attribution logs
  `bc_attribution_{page_name_id}`, see [Correction log](#correction-log),
  each check page's check tables, such as the Descriptive Stats column
  selection `descriptive_columns_{page_name_id}`, the project's missing
  codes `missing_codes_{project_id}`, the Stata names chosen on the
  Replication page `stata_names_{alias}`, and the SurveyCTO form XML
  `form_definitions`: XML and cast Arrow schema, one row per alias and form
  version, `dataset_loads`: each dataset's last load time, shown on the
  import page, `dictionary_overlays`: each dataset's dictionary template
  rows, and `stata_labels`: a `.dta` file's variable and value labels, see
  [Data dictionaries](#data-dictionaries)), JSON settings
  (including
  each check page's, Prepare Data's and Corrections'
  [view state](#view-state), and `summary_report_settings.json`, see
  [Project Overview](#project-overview)), and credential metadata
- `cache/projects.json` — the project registry: `name`, `created_at`, and
  `last_used`. All reads and writes go through `utils/project_registry.py`:
  updates hold an OS lock on `projects.json.lock` so sessions sharing one
  cache can't overwrite each other's changes, and each write replaces the
  file in one step so a failed write leaves the previous registry intact. A
  corrupt registry reads as empty, and the next write keeps it as
  `projects.json.corrupt`. `last_used` is stamped whenever a project is
  opened from the home page or by `?project=` (see [URL state](#url-state)).
  It changes when a project is opened, not while
  it is in use, so its age says nothing about whether the project is still
  open: DataSure has no "close project" action (the home page keeps the
  project in the session) and Streamlit has no session-end event. A host
  that locks projects per user should treat a change in `last_used` as that
  project being opened, and judge whether a project is still in use from
  its own signals, such as session shutdown or recent file changes.
- `cache/user_settings.json` — per-user preferences, currently the
  "Reviewer name" recorded as `user` in correction logs
  (`utils/reviewer.py`). Display names only, never credentials.

Check settings are per page: a page's JSON settings file and its
`{prefix}_{page_name_id}` tables in `logs.duckdb`. Data a check derives from
its settings is computed when the report runs, cached on the data and the
settings, and not stored; the Enumerator report's consent and completion
flags work this way. Older versions kept the Descriptive Stats selection
project-wide in `selected_columns_df` in `data/intermediate.duckdb`; a page
with no selection of its own is seeded from it once, filtered to the page's
columns, and the old table is left in place. Exporting a page that has no
selection table yet exports the old selection's selected rows as the page's
own. Importing a page bundled without a selection writes an empty one, so the
page is not seeded from the destination's old selection.

A host that opens a project read-only (for example a multi-user deployment
where another user holds the project's write lock) can drop a
`cache/{project_id}/settings/.readonly` marker. `app.py` then shows the
marker's text as a warning above every page (`cache_utils.read_only_reason`).
DataSure only reads the marker; it never creates or deletes it, and does not
enforce read-only itself.

The `cache/` directory is gitignored.

## Project configuration bundle

`utils/project_config.py` exports a project's setup to one JSON file
(`ProjectConfigBundle` in `models/schemas.py`) and applies it to a new or
existing project. The bundle holds import sources, prep steps, one
`ProjectPageBundle` per check page, the missing codes, the corrections and
the Summary Report settings (`summary_report`).
Credentials, file paths, survey data and [view state](#view-state) never
travel.

- **Check tables.** `CHECK_TABLE_PREFIXES` lists the per-page tables that
  travel: `duplicates`, `outliers`, `gps_columns`, `backchecks`,
  `descriptive_columns` and `bc_attribution`. Export reads
  `{prefix}_{page_name_id}` from `logs.duckdb` into
  `ProjectPageBundle.check_tables` (rows keyed by prefix) and
  `check_table_schemas` (each column's dtype encoded as JSON), skipping empty
  tables, so list and date columns are restored exactly. The prefixes, the
  registry and the `check_table_name()` / `missing_codes_table_name()`
  helpers live in `utils/duckdb_utils.py`; checks name their tables through
  them so a rename can't drop a table from exports. A check whose settings
  live in a new per-page table adds its prefix to the registry.
  `RECORD_LEVEL_TABLE_PREFIXES` names the ones holding decisions about
  individual records.
- **Record-level decisions.** `export_project_config(...,
  include_record_level=False)` leaves out the corrections and the
  `RECORD_LEVEL_TABLE_PREFIXES` tables. The project card's **Export
  configuration** dialog (`views/start_view.py`) exposes this as a checkbox,
  ticked by default, and builds the bundle only once the dialog opens. Apply
  writes whatever the bundle holds; attribution rows for records that don't
  exist are kept but match nothing.
- **Import sources.** `ImportSourceEntry.source` is `"SurveyCTO"`,
  `"local storage"` or `"Demo Data"`; any other value fails
  `parse_project_config`, so a bundle that can't import is rejected before
  apply. Apply asks for a sign-in per SurveyCTO server and a path per local
  file. A `"Demo Data"` dataset needs neither: `_import_demo_dataset` rebuilds
  it with `onboarding_utils.build_demo_datasets`, the same builder the demo
  uses, because the demo's raw tables carry generated fields the packaged
  CSVs don't. The apply result shows as an error, not a success, when no
  dataset was imported and no page created.
- **Encrypted forms.** `ImportSourceEntry.encrypted` is set on export when
  the dataset's import row has a private-key path; the key and the path
  never travel. Setup (`_render_surveycto_inputs`) shows, for each dataset
  `datasets_to_add` returns whose server is signed in, a required key input
  for a flagged form, an optional one with a warning for an unflagged form
  the server lists as encrypted (`connectors/scto.list_saved_server_forms`,
  which calls the API client directly and so draws no banners), and an
  optional save-to path, checked by `import_ui.save_to_problem` as in the
  Add and Edit dataset dialogs. The sign-in form is
  drawn per server with `render_login_form(expected_server=...)`, which
  keys its widgets by server. Apply passes the entries as `DatasetSetup`s
  and tests every key first with `connectors/scto_key_check.check_private_key`.
  SurveyCTO answers a wrong key with 200 and no rows, so the check widens a
  window (7, 30, 90, 365 days, then all from `SurveyCTOConfig.default_date`)
  until it can decide: keyed rows with a non-publishable value pass, and no
  keyed rows while the unkeyed download has some fail. Keyed rows with every
  encrypted field blank prove nothing, so the window widens. A key no window
  decides is `UNTESTED`, reported in `key_notes`. Setup asks only for the
  servers of the datasets it adds (`servers_to_sign_in`). Any failure
  fills `key_failures` and apply returns before writing anything; the dialog
  shows the reasons above the inputs. Otherwise the key and save-to paths go
  on the import row and into the `FormConfig` that downloads the form.
- **Pages.** Apply creates a page only when no page has its name and its
  survey dataset was imported. Only then are its settings file and check
  tables written, so an existing page keeps its own.
- **Missing codes.** Export reads `missing_codes_{project_id}`. Apply merges
  them into the target project's table by `label`: a bundled label replaces
  the local one, other local labels are kept.
- **Summary Report.** Export includes the settings file only when the
  project has one. Apply (`merge_summary_report`) keeps the project's own
  enable toggle, title and description when it has a settings file, even
  one saved off with no title, else takes the bundle's, adds the bundle's
  included pages to its own, takes the bundle's breakdown columns for pages
  it has none for, and keeps the higher suppression threshold, so an import
  never loosens it.
- **Versions.** Export sets `bundle_version` (`BUNDLE_VERSION`). A bundle
  without it predates check tables and missing codes; it still applies, and
  the import dialog warns that those aren't included
  (`bundle_version_warning`). New fields default to empty, so older bundles
  parse. The retired per-page `missing_settings` is accepted when parsing
  but is neither exported nor written on apply.

## Session state

`app.py` initializes all cross-page session state. Key variables:
`st_project_id` (current project), `st_raw_dataset_list`,
`st_prep_dataset_list`, and page handles (`st_prep_data_page`,
`st_output_pages`, ...). View modules are page scripts: they run top to bottom
on every rerun and guard on `st_project_id`, calling `st.stop()` when no
project is selected. If cross-page state looks corrupted, check `app.py` first.

`st_import_running` is True while the Import page's **Load data** runs. Any
click starts a new script run, which would stop the load partway through a
dataset, so the button only sets the flag (in its `on_click` callback). While
it is set (and a project is open), `app.py` registers only the Import page,
with `position="hidden"`: no other page can be opened, and the sidebar logo,
which Streamlit makes a link to the home page only when the app has several
pages, is a plain image. As the only page it is also the default, so the
browser URL shows `/` until the load ends. The sidebar's reviewer widget is
skipped, and the Import page renders only the load progress. The load clears the flag in a `finally` block, keeps its outcome in
session state, and calls `st.rerun()` to bring the full page back.

Hiding widgets is not enough on its own: Streamlit keeps the previous run's
elements on screen, still clickable, until the new run ends. So the full
Import page is one `st.container()`, and the demo help is one sidebar
container right after the `app.py` footer. The locked run writes a plain
element where each block was (the page title; an `st.sidebar.empty()`), and
an element replaces a block together with all its children. It must not open
a block there instead: a block that replaces a block of the same type keeps
the old children, and Streamlit's message queue merges an `st.empty()` with a
block sent to the same position after it, so `st.empty().container()` doesn't
reliably clear them either. During a load the footer puts an `st.empty()` in
place of the reviewer widget, which replaces it and keeps the footer the same
length, so the demo help stays in its slot.

The demo project (`demoproject`) is started, restarted and exited through
`utils/demo_lifecycle.py`. `reset_demo_project()` deletes everything under
`cache/demoproject/` and reloads the bundled demo data; both Restart actions
use it. If the folder cannot be deleted or the data cannot be loaded, it
removes the demo from `projects.json` and leaves it, so a partly deleted demo
is never offered for Resume; both Restart actions then show the error on the
Start page's demo row (`DEMO_NOTICE_SCOPE`). Both `reset_demo_project()` and `exit_demo()` clear every session
key except the app-wide ones (the page handles `app.py` builds each run, the
reviewer name and queued messages) and other projects' navigation keys, then
restore the defaults in `utils/session_defaults.py` that `app.py` also sets.
A new view's session state is therefore cleared without being listed, and
the next project opens without demo datasets, pages or a stale replication
package. A new app-wide key must be added to `_APP_WIDE_KEYS` in
`demo_lifecycle.py` to survive Exit Demo.

The check page last viewed is not session state: see
[View state](#view-state) ("Last viewed check page").

### URL state

The check page's selected check is the `check` URL query parameter, for
example `?check=duplicates`. Each generated check page is its own page, so the
parameter is per page. `nav_ui.resolve_selection` reads it on every run; a
valid value wins over the remembered and saved selections (see
[View state](#view-state)), and an invalid one opens the default
(Summary).
Changing the selection writes the parameter, so links and bookmarks open the
same check. To select a check from code (for example a button), call
`nav_ui.select_nav_item(key, "check", slug)`, ideally in an `on_click`
callback.

Navigation state lives under keys prefixed with the page's navigation key
(`check_nav_{page_name_id}__{project_id}` on check pages): `__selected`,
`__group`, `__item`, `__last_by_group` and `__errors`. Opening another project
keeps session state, so every navigation key includes the project ID
(`nav_ui.project_nav_key`). A remembered selection the items no longer offer
gives way to the saved one.

Prepare Data uses `?dataset=<alias>` (navigation key `prep_nav__{project_id}`)
and Corrections uses `?page=<page_name_id>` (navigation key
`corrections_nav__{project_id}`) in the same way. No other page uses query parameters.

`app.py` reads one more parameter, `?project=<project_id>`, so that a host
that embeds DataSure can link straight to a project: every page load starts
a new session, which otherwise opens the home page with no project and
answers a page URL with "Page not found". A registered ID is opened and
its `last_used` stamped, as if opened from the home page, and an unknown ID
is ignored. If the project can't be opened (the registry can't be read or
its output views fail to sync), the error is logged and shown, and the page
loads with no project. The parameter is applied once per session
(`st_url_project_applied`), so choosing another project in the app is not
undone by a URL that still names the first. It combines with a page path and
the parameters above, for example `/prep_view?project=abc12345&dataset=main`.
Streamlit's own `?embed=true` hides the toolbar but not the sidebar or the
navigation menu.

## Credentials

SurveyCTO passwords are stored in the OS keyring
(`utils/secure_credentials.py`); only non-sensitive metadata (server, username)
is written to JSON. The Mapbox token saved from the GPS Checks settings is also
kept in the keyring, as one entry shared by every project on the machine; a
token set by hand in `secrets.toml` is still read as a fallback. Credentials
are never written to disk, logs, or session state.

`keyring_backend_problem()` flags a backend that can't hold credentials safely:
keyring's "fail" backend (a headless Linux machine with no Secret Service) and
plaintext file backends. Keyring errors and **Keyring diagnostics** append its
explanation, which points to the README's "Running on a server" section for
selecting an encrypted backend with `PYTHON_KEYRING_BACKEND`.

## Update check

The start page asks PyPI whether a newer DataSure is available
(`utils/update_check.py`, rendered by `_render_update_banner` in
`views/start_view.py`). This makes an outbound request from the server: a
`GET https://pypi.org/pypi/datasure/json`. The page waits at most 2 seconds
in total: the request runs on a worker thread, because `requests`' own timeout
bounds each socket wait but not DNS lookup or a slow response. The thread is
a daemon, so an abandoned request never holds up shutdown. The result is
cached in the server process for 6 hours, failures included, so start page
loads in that window make no request. Failures are logged at debug level and
show nothing.

`select_update` is the pure rule for which version to announce: the newest
release newer than the installed one that has a non-yanked file whose
`requires_python` admits the running Python. Pre-releases are announced only to
users already on a pre-release. No request is made for editable installs
(`direct_url.json` marks them) or when `DATASURE_NO_UPDATE_CHECK` is `1`,
`true` or `yes`. The test suite sets that variable in `tests/conftest.py`.

Dismissing the banner sets `UPDATE_BANNER_DISMISSED_KEY` in session state. It
is in `_APP_WIDE_KEYS`, so exiting the demo keeps it; the banner returns on the
next launch.

## DataFrames and SQL

Polars is the primary DataFrame library; pandas appears only at interop
boundaries (some checks, DuckDB `fetchdf`, matplotlib/seaborn charts). The
`surveycto` modules work on pyarrow tables; `pl.from_arrow` converts
at the boundary. DuckDB
table names pass through `_validate_table_name()`; user-supplied values in SQL
must be parameterized, never f-string interpolated.

## Conventions

- Imports are always absolute: `from datasure.utils import ...`
- Assets resolve relative to the package, not the CWD:
  `Path(__file__).parent.parent / "assets"`
