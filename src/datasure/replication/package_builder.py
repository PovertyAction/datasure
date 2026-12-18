"""Assemble the Stata replication package as an in-memory zip file."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import replace

import polars as pl
import pyarrow as pa

from datasure.processing import disclosure, spatial
from datasure.processing.correction_log import (
    CORRECTION_LOG_SCHEMA,
    Action,
    ensure_log_columns,
)
from datasure.processing.data_dictionary import (
    DataDictionary,
    dataset_dictionary,
    dictionary_workbook,
)
from datasure.processing.pii import (
    CODE,
    HASH,
    REDACTED,
    STUDY_ID,
    TEXT,
    Redactor,
    build_code_maps,
    build_study_ids,
    decisions_table,
    get_or_create_pii_salt,
    id_columns,
    load_code_maps,
    load_model,
    load_study_ids,
    model_downloaded,
    pii_decisions,
    save_code_maps,
    save_study_ids,
    survey_id_columns,
)
from datasure.replication.codebook import final_columns, generate_codebook
from datasure.replication.data_dict import generate_data_dict
from datasure.replication.prep_script_generator import (
    _ACT_RENAME,
    _cols,
    _names,
    _parse_prep_args,
    generate_prepare_data_script,
    prep_log_source_names,
)
from datasure.replication.py_prep_script_generator import (
    generate_prepare_data_script_py,
)
from datasure.replication.py_script_generators import (
    SCRIPT_EXT_PY,
    generate_corrections_script_py,
    generate_master_script_py,
)
from datasure.replication.readme import generate_readme
from datasure.replication.script_generators import (
    SCRIPT_EXT,
    generate_corrections_script,
    generate_import_script,
    generate_install_packages_script,
    generate_master_script,
)
from datasure.replication.scto_import_generator import (
    generate_scto_import_script,
)
from datasure.replication.stata_names import package_name_map
from datasure.utils.duckdb_utils import duckdb_get_table, load_missing_codes_from_db
from datasure.utils.names import name_id

logger = logging.getLogger(__name__)

# Shown when a SurveyCTO dataset's package has no data dictionary workbook.
NO_FORM_DICTIONARY = (
    "No data dictionary in this package: DataSure has no SurveyCTO form "
    "definition stored for this dataset. Datasets imported before version 1.3 "
    "need one refresh: on the Import page, turn Refresh on for this dataset, "
    "click Load data, then build the package again. Server datasets have no "
    "data dictionary."
)
# Shown when the stored form could not be turned into a data dictionary.
NO_FORM_DICTIONARY_BUILD = (
    "No data dictionary in this package: DataSure could not build one from this "
    "dataset's SurveyCTO form. The rest of the package is complete"
)


def _get_version() -> str:
    try:
        from importlib.metadata import version

        return version("DataSure")
    except Exception:
        return "unknown"


def _load_dataset(project_id: str, alias: str, db_name: str) -> pl.DataFrame:
    try:
        return duckdb_get_table(project_id, alias, db_name)
    except Exception:
        logger.warning(
            "Table %s/%s not found; returning empty DataFrame", db_name, alias
        )
        return pl.DataFrame()


def _load_corrected(project_id: str, alias: str) -> tuple[pl.DataFrame, bool]:
    """Load corrected data, falling back to prep if no corrections exist.

    A corrected table with no rows counts as found, as in the output views:
    corrections that removed every record must not ship the prepped data.
    Only a missing table loads with no columns (a DuckDB table always has
    one), so that alone falls back.

    Returns
    -------
    tuple[pl.DataFrame, bool]
        The dataset and a flag indicating whether corrections were applied.
    """
    corrected = _load_dataset(project_id, alias, "corrected")
    if corrected.columns:
        return corrected, True
    return _load_dataset(project_id, alias, "prep"), False


def _load_prep_log(project_id: str, alias: str) -> pl.DataFrame:
    try:
        return duckdb_get_table(project_id, f"prep_log_{alias}", "logs")
    except Exception:
        logger.warning("Prep log for %s not found; returning empty DataFrame", alias)
        return pl.DataFrame()


def _load_correction_log(project_id: str, alias: str) -> pl.DataFrame:
    try:
        return ensure_log_columns(
            duckdb_get_table(project_id, f"corr_log_{alias}", "logs")
        )
    except Exception:
        logger.warning(
            "Correction log for %s not found; returning empty DataFrame", alias
        )
        return pl.DataFrame()


def _applied_corrections(correction_log: pl.DataFrame) -> pl.DataFrame:
    """Return the log rows that change data.

    Drops "accept" review records and corrections that failed the last time
    DataSure reapplied them, which ``4_corrections.do`` skips too.
    """
    if "action" not in correction_log.columns:
        return correction_log
    applied = correction_log.filter(pl.col("action") != Action.ACCEPT)
    if "status" in applied.columns:
        applied = applied.filter(pl.col("status").fill_null("") != "Failed")
    return applied


def _blank_reviewer_names(correction_log: pl.DataFrame) -> pl.DataFrame:
    """Return a copy of *correction_log* with every ``user`` value set to null.

    The column is kept so the export still matches ``CORRECTION_LOG_SCHEMA``.
    """
    if "user" not in correction_log.columns:
        return correction_log
    return correction_log.with_columns(
        pl.lit(None, dtype=CORRECTION_LOG_SCHEMA["user"]).alias("user")
    )


def _action_summary(correction_log: pl.DataFrame) -> dict[str, int]:
    correction_log = _applied_corrections(correction_log)
    if correction_log.is_empty():
        return {}
    counts = (
        correction_log.group_by("action").agg(pl.len().alias("count")).sort("action")
    )
    return dict(
        zip(counts["action"].to_list(), counts["count"].to_list(), strict=False)
    )


def _select_import_script(
    form_def: dict | None,
    form_id: str,
    project_name: str,
    survey_name: str,
    datasure_version: str,
    columns: list[str] | None = None,
    name_map: Mapping[str, str] | None = None,
) -> str:
    if form_def is not None:
        return generate_scto_import_script(
            form_def=form_def,
            form_id=form_id,
            form_title=form_def.get("title", survey_name),
            survey_name=survey_name,
            datasure_version=datasure_version,
            columns=columns or [],
            name_map=name_map,
        )
    return generate_import_script(
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
        columns=columns or [],
        name_map=name_map,
    )


def _to_parquet_bytes(df: pl.DataFrame) -> bytes:
    """Serialize a DataFrame to Parquet bytes.

    A DataFrame with columns but zero rows still has a schema and is written
    as a valid (empty) Parquet file, so downstream `pl.read_parquet()` calls
    in the generated scripts succeed. Only a DataFrame with no columns at all
    (e.g. a table that failed to load) has no schema to serialize, so that
    case alone returns ``b""``.
    """
    if not df.columns:
        return b""
    buf = io.BytesIO()
    df.write_parquet(buf)
    return buf.getvalue()


def _with_stata_names(df: pl.DataFrame, name_map: Mapping[str, str]) -> pl.DataFrame:
    """``df`` with each mapped column renamed to its Stata name."""
    return df.rename({col: name_map[col] for col in df.columns if col in name_map})


def _codebook_files(
    dictionary: DataDictionary | None,
    corrected_df: pl.DataFrame,
    name_map: Mapping[str, str],
    safe_survey: str,
) -> dict[str, str | bytes]:
    """Return the package's one codebook, by file name in ``1_docs/2_codebooks``.

    With a data dictionary (any mode but None, template values applied), its
    workbook carries codebook.csv's final-data columns (Stata name, missing
    rate, distinct values; no sample values) and there is no CSV. Other
    datasets get the CSV.
    """
    if dictionary is not None:
        final = final_columns(corrected_df, name_map)
        return {
            f"{safe_survey}_dictionary.xlsx": dictionary_workbook(dictionary, final)
        }
    return {
        "codebook.csv": generate_codebook(_with_stata_names(corrected_df, name_map))
    }


def _dictionary(
    project_id: str,
    alias: str,
    raw_df: pl.DataFrame,
    form_id: str,
    on_warning: Callable[[str], None] | None,
) -> DataDictionary | None:
    """Return an alias's data dictionary in its mode, or ``None`` with a note why.

    The dictionary is optional: a form it cannot read leaves it out of the
    package instead of stopping the build. Datasets that are not SurveyCTO
    imports (no ``form_id``) get no note.
    """
    try:
        dictionary = dataset_dictionary(
            project_id, alias, raw_df, load_missing_codes_from_db(project_id)
        )
    except (ValueError, KeyError, pa.ArrowException) as e:
        logger.exception("Could not build the data dictionary for %s", alias)
        if on_warning is not None:
            on_warning(f"{NO_FORM_DICTIONARY_BUILD} ({e})")
        return None
    if dictionary is None and form_id and on_warning is not None:
        on_warning(NO_FORM_DICTIONARY)
    return dictionary


def _serialize_prep_args(x: object) -> str | None:
    if x is None:
        return None
    try:
        return json.dumps(x)
    except (TypeError, ValueError):
        return str(x)


def _redact_step(row: dict, args: dict) -> dict:
    """Return a prep-log row without its step's value and condition."""
    held = {name: REDACTED for name in ("value", "condition") if args.get(name)}
    if not held:
        return row
    row = {**row, "prep_args": json.dumps({**args, **held})}
    if "description" in row:
        row["description"] = f"{row.get('action')}: {REDACTED}"
    return row


def _aliases(prep_log: pl.DataFrame, columns: set[str]) -> set[str]:
    """Return ``columns`` with every name a rename step gave them or took
    from them, so a step on an earlier name of a column counts as on it.
    """
    pairs = []
    for row in prep_log.iter_rows(named=True):
        args = _parse_prep_args(row.get("prep_args") or "{}")
        old, new = _cols(args), _names(args.get("column_names"))
        if row.get("action") == _ACT_RENAME and len(old) == len(new):
            pairs += zip(old, new, strict=True)
    names = set(columns)
    while more := {n for pair in pairs if names & set(pair) for n in pair} - names:
        names |= more
    return names


def _redact_prep_log(
    prep_log: pl.DataFrame, redacted: set[str]
) -> tuple[pl.DataFrame, list[int]]:
    """Return the prep log without the values of steps on redacted columns.

    A step that reads or writes a redacted column loses its ``value`` and
    ``condition`` (a remove-rows condition can quote a name) and its
    description. Returns the log and the numbers of the steps on redacted
    columns, which the scripts may not reproduce.
    """
    if prep_log.is_empty() or "prep_args" not in prep_log.columns or not redacted:
        return prep_log, []
    redacted = _aliases(prep_log, redacted)
    rows, touched = [], []
    for number, row in enumerate(prep_log.iter_rows(named=True), start=1):
        args = _parse_prep_args(row.get("prep_args") or "{}")
        if redacted & {*_cols(args), *_names(args.get("column_names"))}:
            touched.append(number)
            row = _redact_step(row, args)
        elif not isinstance(row["prep_args"], str):
            row = {**row, "prep_args": _serialize_prep_args(row["prep_args"])}
        rows.append(row)
    schema = {**prep_log.schema, "prep_args": pl.String}
    return pl.DataFrame(rows, schema=schema), touched


def _limit_disclosure(
    settings: disclosure.Settings,
    frames: list[pl.DataFrame],
    correction_log: pl.DataFrame,
    sources: Mapping[str, str | None],
    warn: Callable[[str], None],
    key_col: str = "",
) -> tuple[list[pl.DataFrame], pl.DataFrame, dict[str, str]]:
    """Apply a dataset's indirect-identifier settings to its tables.

    Returns the tables (the last is the final data), the correction log
    without the entries on changed columns (a correction would write an
    exact value back) and what was done to each column, for the README.
    The same cells are blanked in every table (``apply_together``). Raises
    ``DisclosureRiskError`` when records of any table are still below ``k``
    and nobody has accepted that.
    """
    local = [settings.for_columns(frame.columns, sources) for frame in frames]
    changed = set().union(*(each.changed_columns for each in local))
    out = disclosure.apply_together(frames, local, key_col)
    reports = [
        disclosure.risk(frame, each.qis, settings.k)
        for frame, each in zip(out, local, strict=True)
    ]
    report = max(reports, key=lambda r: r.below_k)
    if report.below_k:
        message = (
            f"{report.below_k:,} of {report.rows:,} records share their "
            f"quasi-identifier values ({', '.join(settings.qis)}) with fewer than "
            f"{settings.k - 1} others, so they could be re-identified."
        )
        if not settings.accepted_by:
            raise disclosure.DisclosureRiskError(
                message + " Group or suppress values in Prepare Data > PII "
                "review > Indirect identifiers, or accept the risk there."
            )
        warn(f"{message} Accepted by {settings.accepted_by}, {settings.accepted_at}.")
    if "column" in correction_log.columns:
        on_changed = pl.col("column").is_in(list(changed)).fill_null(False)
        left_out = correction_log.filter(on_changed).height
        correction_log = correction_log.filter(~on_changed)
        if left_out:
            warn(
                f"{left_out:,} correction log entries on generalized or "
                "suppressed columns were left out of the package."
            )
    actions = {c: disclosure.describe_rule(rule) for c, rule in settings.rules.items()}
    if settings.suppress:
        for q in settings.qis:
            note = f"values blanked where fewer than {settings.k} records were alike"
            actions[q] = f"{actions[q]}; {note}" if q in actions else note
    return out, correction_log, actions


def _move_gps(
    settings: spatial.SpatialSettings,
    frames: list[pl.DataFrame],
    correction_log: pl.DataFrame,
    sources: Mapping[str, str | None],
    seed: str,
    key_col: str,
    warn: Callable[[str], None],
) -> tuple[list[pl.DataFrame], pl.DataFrame, dict[str, str]]:
    """Displace or aggregate a dataset's GPS point in each of its tables.

    Returns the tables, the correction log without the entries on the
    coordinate columns (they hold exact coordinates) and what was done, for
    the README. A record moves the same way in every table.
    """
    out, columns, blanked = [], set(), 0
    actions = dict.fromkeys(settings.columns, settings.describe())
    for frame in frames:
        local = settings.for_columns(frame.columns, sources)
        columns |= set(local.columns)
        # Half a point can't be moved: ``spatial.apply`` blanks it.
        halves = dict(zip(local.columns, settings.columns, strict=True))
        present = [c for c in halves if c in frame.columns]
        if len(present) == 1:
            warn(
                f"`{present[0]}` was emptied in a table of the package: its "
                "other GPS coordinate is not in that table, so the point "
                "could not be moved."
            )
            actions[halves[present[0]]] = (
                "emptied where the other coordinate is missing; otherwise "
                + settings.describe()
            )
        # The raw data has the key under the name it was imported with.
        key = key_col
        if key not in frame.columns and sources.get(key) in frame.columns:
            key = sources[key]
        moved, report = spatial.apply(frame, local, seed, key)
        blanked = max(blanked, report.blanked)
        out.append(moved)
    if blanked:
        warn(
            f"{blanked:,} GPS points could not be moved within their "
            "administrative unit and were removed from the package."
        )
    if "column" in correction_log.columns:
        on_gps = pl.col("column").is_in(list(columns)).fill_null(False)
        left_out = correction_log.filter(on_gps).height
        correction_log = correction_log.filter(~on_gps)
        if left_out:
            warn(
                f"{left_out:,} correction log entries on GPS coordinates were "
                "left out of the package."
            )
    return out, correction_log, actions


def build_replication_package(
    project_id: str,
    project_name: str,
    survey_name: str,
    alias: str,
    key_col: str,
    scto_form_xlsx: bytes | None = None,
    form_def: dict | None = None,
    form_id: str = "",
    on_progress: Callable[[str], None] | None = None,
    exclude_reviewer_names: bool = False,
    on_warning: Callable[[str], None] | None = None,
    stata_name_edits: Mapping[str, str] | None = None,
    include_data_dict: bool = False,
    include_pii: bool = False,
) -> bytes:
    """Build the Stata replication package and return it as zip bytes.

    Parameters
    ----------
    project_id : str
        The project identifier.
    project_name : str
        Human-readable project name (used for folder and file naming).
    survey_name : str
        Human-readable survey name (used for file naming).
    alias : str
        The dataset alias stored in DuckDB.
    key_col : str
        The survey key column name (used in generated scripts).
    scto_form_xlsx : bytes | None
        Raw bytes of the SurveyCTO XLS form, if available. When provided the
        file is included in docs/ as ``{survey}_questionnaire.xlsx``.
    form_def : dict | None
        SurveyCTO form definition JSON from ``download_form_definition``.
        When provided, a fully-labelled ``import_data.do`` is generated
        instead of the generic template.
    form_id : str
        SurveyCTO form ID, used in the generated import script header.
    on_progress : Callable[[str], None] | None
        Optional callback invoked with a human-readable status message at each
        major step.  Callers can pass ``st.write`` to stream progress into a
        Streamlit status block.
    exclude_reviewer_names : bool
        When ``True``, blank the ``user`` column in the exported
        ``correction_log.csv``. The column is kept, and the project's stored
        correction log is not modified.
    on_warning : Callable[[str], None] | None
        Optional callback invoked with a message for each problem that does
        not stop the build, such as a prep step that could not be translated
        to Stata. Callers can pass ``st.warning``.
    stata_name_edits : Mapping[str, str] | None
        Stata names people chose for column names Stata can't use, from
        ``stata_names.load_stata_name_edits``. Every other such name gets
        its proposed Stata name (``stata_names.package_name_map``), and the
        scripts and codebook use the Stata names.
    include_data_dict : bool
        When ``True``, add ``1_docs/2_codebooks/data-dict.yaml``, built from
        the same data dictionary as the codebook (``data_dict``), and list it
        in the README. Off by default.
    include_pii : bool
        When ``False`` (the default), the package is de-identified: each
        column's decision (``processing.pii.pii_decisions``) is applied to
        the raw, prepped and corrected data and to both logs before anything
        is generated, so no file or script holds a redacted value. When
        ``True`` the data goes out as it is, with the decisions listed in
        ``4_output/3_logs/pii_decisions.csv``.

    Returns
    -------
    bytes
        Zip file contents ready for download.
    """

    def _step(msg: str) -> None:
        logger.info(msg)
        if on_progress is not None:
            on_progress(msg)

    datasure_version = _get_version()
    safe_project = project_name.lower().replace(" ", "_")
    safe_survey = name_id(survey_name)
    root = f"replication_{safe_project}_{safe_survey}"

    logger.info(
        "Building replication package: project=%s survey=%s", project_name, survey_name
    )

    # Load data
    raw_df = _load_dataset(project_id, alias, "raw")
    _step(f"Raw data loaded — {raw_df.height:,} rows")

    prep_log = _load_prep_log(project_id, alias)
    _step(f"Preparation log loaded — {prep_log.height:,} steps")

    prepped_df = _load_dataset(project_id, alias, "prep")
    _step(f"Prepped dataset loaded — {prepped_df.height:,} rows")

    corrected_df, has_corrections = _load_corrected(project_id, alias)
    _step(
        f"Corrected dataset loaded — {corrected_df.height:,} rows"
        if has_corrections
        else f"No corrections applied — using prepped dataset ({corrected_df.height:,} rows)"
    )

    correction_log = _load_correction_log(project_id, alias)
    _step(f"Correction log loaded — {correction_log.height:,} entries")

    sources = prep_log_source_names(prep_log)
    identifiers = id_columns(project_id, alias, key_col)
    decisions = pii_decisions(
        project_id,
        alias,
        [corrected_df, prepped_df, raw_df],
        protect=identifiers,
        raw=raw_df,
        sources=sources,
    )
    pii_actions = None
    if not include_pii:
        # The salt and the code maps are only read, or made, when a column
        # needs them.
        actions = {d.action for d in decisions.values()}
        code_maps = {}
        if CODE in actions:
            code_maps = build_code_maps(
                [raw_df, prepped_df, corrected_df],
                decisions,
                load_code_maps(project_id, alias),
            )
            save_code_maps(project_id, alias, code_maps)
        salt = get_or_create_pii_salt(project_id) if HASH in actions else None
        # The installed model lets ``text`` find names and places; without
        # one it replaces only what the patterns find.
        model = load_model() if TEXT in actions and model_downloaded() else None
        study_ids = None
        if STUDY_ID in actions:
            # One crosswalk for the project: a value keeps its study ID in
            # every dataset, so links between datasets survive.
            study_ids = build_study_ids(
                [raw_df, prepped_df, corrected_df],
                decisions,
                load_study_ids(project_id),
            )
            save_study_ids(project_id, study_ids)
        redactor = Redactor(decisions, salt, code_maps, model, study_ids)
        raw_df = redactor.frame(raw_df)
        prepped_df = redactor.frame(prepped_df)
        corrected_df = redactor.frame(corrected_df)
        n_corrections = correction_log.height
        correction_log = redactor.correction_log(correction_log)
        correction_log = redactor.log_ids(
            correction_log, key_col, survey_id_columns(project_id, alias)
        )
        n_left_out = n_corrections - correction_log.height
        if n_left_out and on_warning is not None:
            on_warning(
                f"{n_left_out:,} correction log entries on dropped columns were "
                "left out of the package."
            )
        gps = spatial.load_settings(project_id, alias)
        settings = disclosure.load_settings(project_id, alias)
        both = set(gps.columns) & (set(settings.qis) | set(settings.rules))
        if both:
            # Moved, not grouped: a rule would turn the coordinate into text.
            settings = replace(
                settings,
                qis=tuple(q for q in settings.qis if q not in both),
                rules={c: r for c, r in settings.rules.items() if c not in both},
            )
            (on_warning or (lambda _message: None))(
                f"{', '.join(sorted(both))}: GPS coordinates are moved by the GPS "
                "settings, so they were left out of the quasi-identifiers."
            )
        generalized: dict[str, str] = {}
        if settings.qis:
            frames, correction_log, generalized = _limit_disclosure(
                settings,
                [raw_df, prepped_df, corrected_df],
                correction_log,
                sources,
                on_warning or (lambda _message: None),
                key_col,
            )
            raw_df, prepped_df, corrected_df = frames
        if gps.active:
            frames, correction_log, moved = _move_gps(
                gps,
                [raw_df, prepped_df, corrected_df],
                correction_log,
                sources,
                get_or_create_pii_salt(project_id),
                key_col,
                on_warning or (lambda _message: None),
            )
            raw_df, prepped_df, corrected_df = frames
            generalized |= moved
        prep_log, steps = _redact_prep_log(
            prep_log, {*redactor.redacted_columns, *generalized}
        )
        pii_actions = generalized | {
            c: decisions[c].action for c in redactor.redacted_columns
        }
        _step(f"De-identified — {len(pii_actions):,} columns redacted")
        if steps and on_warning is not None:
            on_warning(
                "Preparation steps "
                + ", ".join(str(n) for n in steps)
                + " use a redacted column. The package's scripts run on the "
                "de-identified data, so these steps may not give the same "
                "result when re-run. The bundled datasets are correct."
            )

    # After redaction, which leaves out corrections on dropped columns.
    n_by_action = _action_summary(correction_log)

    name_map = package_name_map(raw_df.columns, prep_log, stata_name_edits)
    if name_map:
        _step(f"{len(name_map):,} column names mapped to Stata names")

    # Generate scripts
    import_script = _select_import_script(
        form_def,
        form_id,
        project_name,
        survey_name,
        datasure_version,
        columns=raw_df.columns,
        name_map=name_map,
    )
    _step(
        "`import_data.do` generated (SurveyCTO — with labels & value labels)"
        if form_def is not None
        else "`import_data.do` generated"
    )

    prepare_data_script = generate_prepare_data_script(
        prep_log=prep_log,
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
        on_warning=on_warning,
        name_map=name_map,
    )
    _step("`prepare_data.do` generated")

    install_packages_script = generate_install_packages_script(
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
    )
    _step("`install_packages.do` generated")

    corrections_script = generate_corrections_script(
        correction_log=correction_log,
        key_col=key_col,
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
        name_map=name_map,
    )
    _step("`corrections.do` generated")

    master_script = generate_master_script(
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
    )
    _step("`0_main.do` generated")

    prepare_data_script_py = generate_prepare_data_script_py(
        prep_log=prep_log,
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
        on_warning=on_warning,
    )
    corrections_script_py = generate_corrections_script_py(
        correction_log=correction_log,
        key_col=key_col,
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
    )
    master_script_py = generate_master_script_py(
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
    )
    _step("Python replication scripts generated (`uv run`-ready)")

    dictionary = _dictionary(project_id, alias, raw_df, form_id, on_warning)
    if dictionary is not None:
        _step("Data dictionary generated")

    readme = generate_readme(
        project_name=project_name,
        survey_name=survey_name,
        datasure_version=datasure_version,
        correction_count=_applied_corrections(correction_log).height,
        prep_count=prep_log.height,
        raw_rows=raw_df.height,
        prepped_rows=prepped_df.height if not prepped_df.is_empty() else 0,
        corrected_rows=corrected_df.height if not corrected_df.is_empty() else 0,
        n_corrections_by_action=n_by_action,
        include_scto_form=scto_form_xlsx is not None,
        include_form_dictionary=dictionary is not None,
        include_data_dict=include_data_dict,
        pii_actions=pii_actions,
    )
    _step("README generated")

    codebooks = _codebook_files(dictionary, corrected_df, name_map, safe_survey)
    _step("Codebook generated")

    if include_data_dict:
        codebooks["data-dict.yaml"] = generate_data_dict(
            corrected_df,
            dictionary,
            table_name=safe_survey,
            label=survey_name,
            description=(
                f"Corrected dataset for {survey_name}, generated by DataSure "
                f"{datasure_version}."
            ),
            key_col=key_col,
            parquet_path=f"../../3_data/3_final/{safe_survey}_corrected.parquet",
            source_names=prep_log_source_names(prep_log),
            datasure_version=datasure_version,
        )
        _step("`data-dict.yaml` generated")

    # Raw CSV (input for import_data.do)
    raw_csv = raw_df.write_csv() if not raw_df.is_empty() else ""

    # Parquet exports (usable without Stata)
    raw_parquet = _to_parquet_bytes(raw_df)
    prepped_parquet = _to_parquet_bytes(prepped_df)
    corrected_parquet = _to_parquet_bytes(corrected_df)
    _step("Parquet exports generated")

    # Audit logs as CSV
    exported_log = correction_log
    # A de-identified package names nobody, the people who corrected it
    # included.
    if exclude_reviewer_names or not include_pii:
        exported_log = _blank_reviewer_names(correction_log)
        _step("Reviewer names removed from `correction_log.csv`")
    correction_log_csv = (
        exported_log.write_csv()
        if not exported_log.is_empty()
        else ",".join(CORRECTION_LOG_SCHEMA) + "\n"
    )
    prep_log_csv = (
        prep_log.with_columns(
            pl.col("prep_args").map_elements(
                _serialize_prep_args,
                return_dtype=pl.String,
            )
        ).write_csv()
        if not prep_log.is_empty()
        else "action,description,prep_args,action_index\n"
    )

    # Assemble zip in memory. DTA files are generated when the scripts are run.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # README
        zf.writestr(f"{root}/README.md", readme)

        # 1_docs/
        if scto_form_xlsx is not None:
            zf.writestr(
                f"{root}/1_docs/1_surveys/{safe_survey}_questionnaire.xlsx",
                scto_form_xlsx,
            )
        else:
            zf.writestr(f"{root}/1_docs/1_surveys/.gitkeep", "")
        for name, content in codebooks.items():
            zf.writestr(f"{root}/1_docs/2_codebooks/{name}", content)
        zf.writestr(f"{root}/1_docs/3_notes/.gitkeep", "")

        # 2_scripts/
        zf.writestr(f"{root}/2_scripts/0_main.{SCRIPT_EXT}", master_script)
        zf.writestr(
            f"{root}/2_scripts/1_install_packages.{SCRIPT_EXT}", install_packages_script
        )
        zf.writestr(f"{root}/2_scripts/2_import_data.{SCRIPT_EXT}", import_script)
        zf.writestr(
            f"{root}/2_scripts/3_prepare_data.{SCRIPT_EXT}", prepare_data_script
        )
        zf.writestr(f"{root}/2_scripts/4_corrections.{SCRIPT_EXT}", corrections_script)
        zf.writestr(f"{root}/2_scripts/0_main.{SCRIPT_EXT_PY}", master_script_py)
        zf.writestr(
            f"{root}/2_scripts/3_prepare_data.{SCRIPT_EXT_PY}", prepare_data_script_py
        )
        zf.writestr(
            f"{root}/2_scripts/4_corrections.{SCRIPT_EXT_PY}", corrections_script_py
        )

        # 3_data/
        zf.writestr(f"{root}/3_data/1_raw/{safe_survey}_raw.csv", raw_csv)
        if raw_parquet:
            zf.writestr(f"{root}/3_data/1_raw/{safe_survey}_raw.parquet", raw_parquet)
        if prepped_parquet:
            zf.writestr(
                f"{root}/3_data/2_intermediate/{safe_survey}_prepped.parquet",
                prepped_parquet,
            )
        else:
            zf.writestr(f"{root}/3_data/2_intermediate/.gitkeep", "")
        if corrected_parquet:
            zf.writestr(
                f"{root}/3_data/3_final/{safe_survey}_corrected.parquet",
                corrected_parquet,
            )
        else:
            zf.writestr(f"{root}/3_data/3_final/.gitkeep", "")

        # 4_output/
        zf.writestr(f"{root}/4_output/1_tables/.gitkeep", "")
        zf.writestr(f"{root}/4_output/2_figures/.gitkeep", "")
        zf.writestr(f"{root}/4_output/3_logs/correction_log.csv", correction_log_csv)
        zf.writestr(f"{root}/4_output/3_logs/prep_log.csv", prep_log_csv)
        if include_pii:
            zf.writestr(
                f"{root}/4_output/3_logs/pii_decisions.csv",
                decisions_table(decisions).write_csv(),
            )

    logger.info("Zip assembled: %s", root)
    _step("Zip file assembled")

    return buf.getvalue()
