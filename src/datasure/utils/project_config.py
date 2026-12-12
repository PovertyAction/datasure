"""Export and import of full project configurations.

Bundles the layers that make up a DataSure project's setup - import
sources, prep steps, HFC (check) configurations with their per-page check
tables, missing codes, and corrections - into a single portable JSON file,
and applies that bundle to a new or existing project. See issues #251 and
#354.

Credentials, machine-specific file paths, and survey data never travel in
the bundle. Applying a bundle assumes any required SurveyCTO credentials
have already been stored for the target project (via the normal
``SurveyCTOUI.render_login_form`` flow) and that a file path has been
supplied for every "local storage" dataset.
"""

import ast
import json
import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import polars as pl
from pydantic import ValidationError

from datasure.connectors.local import FileConfig, load_local_data
from datasure.connectors.scto import FormConfig, SurveyCTOUI, download_forms
from datasure.models.schemas import (
    CheckConfiguration,
    ImportSourceEntry,
    ProjectConfigBundle,
    ProjectPageBundle,
)
from datasure.overview.settings import (
    SUMMARY_REPORT_FILE,
    SummaryReportSettings,
    load_summary_report,
    merge_summary_report,
    save_summary_report,
)
from datasure.processing.correction_log import ensure_log_columns
from datasure.processing.corrections import CorrectionProcessor
from datasure.processing.prep import prep_apply_action
from datasure.utils.cache_utils import get_cache_path
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.duckdb_utils import (
    BC_ATTRIBUTION_TABLE,
    CHECK_TABLE_PREFIXES,
    DESCRIPTIVE_COLUMNS_TABLE,
    LEGACY_DESCRIPTIVE_SELECTION_TABLE,
    OUTLIERS_TABLE,
    alias_clash,
    check_table_name,
    duckdb_get_table,
    duckdb_save_table,
    duckdb_table_exists,
    missing_codes_table_name,
)
from datasure.utils.names import (
    NAME_MAX_LENGTH,
    STORED_NAME,
    name_id,
    validation_message,
)
from datasure.utils.onboarding_utils import DEMO_DATA_SOURCE, build_demo_datasets
from datasure.utils.reapply_utils import ReapplyFailure, warn_reapply_failures
from datasure.utils.secure_credentials import list_stored_credentials
from datasure.utils.view_state import (
    VIEW_STATE_KEY,
    read_settings,
    without_view_state,
    write_settings,
)

logger = logging.getLogger(__name__)

# The bundle format version written by this release. Bundles without one
# predate check tables and missing codes (issue #354).
BUNDLE_VERSION = 2

# Tables holding decisions about individual records rather than settings.
RECORD_LEVEL_TABLE_PREFIXES: frozenset[str] = frozenset({BC_ATTRIBUTION_TABLE})

# Columns older versions saved that are not part of a table's settings.
_LEGACY_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {OUTLIERS_TABLE: ("index",)}

# A descriptive column selection with no columns selected.
_EMPTY_DESCRIPTIVE_SELECTION = pl.DataFrame(
    schema={"Selected": pl.Boolean, "column": pl.String, "type": pl.String}
)


# ============================================================================
# TABLE SERIALIZATION - JSON rows plus a dtype map that restores them exactly
# ============================================================================


def _encode_dtype(dtype: pl.DataType) -> str | dict:
    """Encode a polars dtype as JSON: a type name, or a dict for nested types."""
    if isinstance(dtype, pl.List):
        return {"list": _encode_dtype(dtype.inner)}
    if isinstance(dtype, pl.Datetime):
        return {"datetime": dtype.time_unit, "time_zone": dtype.time_zone}
    return dtype.base_type().__name__


def _decode_dtype(encoded: Any) -> pl.DataType:
    """Decode an ``_encode_dtype`` value; unknown types fall back to String."""
    if isinstance(encoded, dict):
        if "list" in encoded:
            return pl.List(_decode_dtype(encoded["list"]))
        if "datetime" in encoded:
            return pl.Datetime(
                encoded.get("datetime") or "us", encoded.get("time_zone")
            )
    if isinstance(encoded, str):
        dtype = getattr(pl, encoded, None)
        if isinstance(dtype, type) and issubclass(dtype, pl.DataType):
            try:
                return dtype()
            except TypeError as e:
                logger.warning(
                    "Cannot rebuild dtype %r from its name (%s); reading as String",
                    encoded,
                    e,
                )
    return pl.String()


def _json_safe(value: Any) -> Any:
    """Make a table cell JSON-safe: dates and datetimes become ISO strings."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _table_to_rows(df: pl.DataFrame) -> tuple[list[dict], dict[str, str | dict]]:
    """Serialize a table as JSON-safe rows and an encoded dtype map."""
    rows = [{k: _json_safe(v) for k, v in row.items()} for row in df.to_dicts()]
    schema = {col: _encode_dtype(dtype) for col, dtype in df.schema.items()}
    return rows, schema


def _rows_to_table(
    rows: list[dict], schema: dict[str, Any] | None = None
) -> pl.DataFrame:
    """Rebuild a table from ``_table_to_rows`` output.

    Without a dtype map (a hand-edited bundle), dtypes are inferred and
    all-null columns become String so the table can still be saved.
    """
    if not schema:
        df = pl.DataFrame(rows)
        return df.with_columns(
            pl.col(c).cast(pl.String) for c, t in df.schema.items() if t == pl.Null
        )

    dtypes = {col: _decode_dtype(enc) for col, enc in schema.items()}
    temporal = {c: t for c, t in dtypes.items() if t.is_temporal()}
    build = {c: pl.String if c in temporal else t for c, t in dtypes.items()}
    df = pl.DataFrame(rows, schema=build, strict=False)
    return df.with_columns(
        pl.col(c).str.to_datetime(time_unit=t.time_unit, time_zone=t.time_zone)
        if isinstance(t, pl.Datetime)
        else pl.col(c).str.to_date()
        if t == pl.Date
        else pl.col(c).cast(t)
        for c, t in temporal.items()
    )


# ============================================================================
# EXPORT
# ============================================================================


def _decode_prep_args_cell(value: str | dict) -> dict:
    """Decode a prep_log prep_args cell (a JSON string, or already a dict)."""
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return ast.literal_eval(value)


def _read_check_table(project_id: str, prefix: str, page_name: str) -> pl.DataFrame:
    """Read a page's check table.

    A page whose descriptive stats have not been opened since the upgrade
    has no column selection table of its own yet. It gets the selected rows
    of the old project-wide one, which is what the page starts from when
    opened; columns not in the page's data are dropped then. A page with an
    empty selection table of its own keeps that empty selection.
    """
    table = check_table_name(prefix, page_name)
    if prefix != DESCRIPTIVE_COLUMNS_TABLE or duckdb_table_exists(
        project_id, table, "logs"
    ):
        return duckdb_get_table(project_id, alias=table, db_name="logs")
    legacy = duckdb_get_table(
        project_id, LEGACY_DESCRIPTIVE_SELECTION_TABLE, "intermediate"
    )
    if legacy.is_empty():
        return legacy
    return legacy.filter(pl.col("Selected").cast(pl.Boolean))


def _export_check_tables(
    project_id: str, page_name: str, exclude_prefixes: Collection[str]
) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """Read a page's non-empty check tables as bundle rows and dtype maps."""
    tables: dict[str, list[dict]] = {}
    schemas: dict[str, dict] = {}
    for prefix in CHECK_TABLE_PREFIXES:
        if prefix in exclude_prefixes:
            continue
        df = _read_check_table(project_id, prefix, page_name)
        legacy = [c for c in _LEGACY_TABLE_COLUMNS.get(prefix, ()) if c in df.columns]
        df = df.drop(legacy)
        if df.is_empty():
            continue
        tables[prefix], schemas[prefix] = _table_to_rows(df)
    return tables, schemas


def _export_pages(
    project_id: str, exclude_table_prefixes: Collection[str]
) -> list[ProjectPageBundle]:
    """Bundle every HFC page: its config row, settings, and check tables."""
    pages: list[ProjectPageBundle] = []
    check_config = ConfigurationService(project_id).get_all_configurations()
    settings_dir = get_cache_path(project_id, "settings")
    for page_row in check_config.to_dicts() if not check_config.is_empty() else []:
        page_name = page_row["page_name"]
        check_tables, check_table_schemas = _export_check_tables(
            project_id, page_name, exclude_table_prefixes
        )
        pages.append(
            ProjectPageBundle(
                config=page_row,
                # View state is personal (saved filters, last check).
                settings=without_view_state(
                    read_settings(
                        settings_dir / f"page_{name_id(page_name)}_settings.json"
                    )
                ),
                check_tables=check_tables,
                check_table_schemas=check_table_schemas,
            )
        )
    return pages


def _export_corrections(project_id: str, aliases: list[str]) -> dict[str, list[dict]]:
    """Bundle every alias's non-empty correction log, with ISO-format dates."""
    corrections: dict[str, list[dict]] = {}
    for alias in aliases:
        corr_log = duckdb_get_table(
            project_id, alias=f"corr_log_{alias}", db_name="logs"
        )
        if not corr_log.is_empty():
            corrections[alias] = [
                {**r, "date": r["date"].isoformat() if r.get("date") else None}
                for r in corr_log.to_dicts()
            ]
    return corrections


def export_project_config(
    project_id: str,
    project_name: str,
    include_record_level: bool = True,
) -> ProjectConfigBundle:
    """Build a portable configuration bundle for the given project.

    Parameters
    ----------
    project_id : str
        The project to export.
    project_name : str
        The project's display name, recorded for reference only.
    include_record_level : bool, optional
        Include decisions about individual records: corrections and the
        ``RECORD_LEVEL_TABLE_PREFIXES`` check tables (backcheck attribution).
        Defaults to True.

    Returns
    -------
    ProjectConfigBundle
        The assembled bundle, ready to be written to a file.
    """
    import_log = duckdb_get_table(project_id, alias="import_log", db_name="logs")

    datasets: list[ImportSourceEntry] = []
    prep_steps: dict[str, list[dict]] = {}

    for row in import_log.iter_rows(named=True):
        alias = row["alias"]
        datasets.append(
            ImportSourceEntry(
                alias=alias,
                source=row.get("source") or "",
                server=row.get("server") or None,
                form_id=row.get("form_id") or None,
                username=row.get("username") or None,
                filename=row.get("filename") or None,
                sheet_name=row.get("sheet_name") or None,
                attachments=bool(row.get("attachments")),
            )
        )

        prep_log = duckdb_get_table(
            project_id, alias=f"prep_log_{alias}", db_name="logs"
        )
        if not prep_log.is_empty():
            prep_steps[alias] = [
                _decode_prep_args_cell(v) for v in prep_log["prep_args"].to_list()
            ]

    # Corrections and record-level check tables are decisions about individual
    # records, so they are left out when the caller asks for settings only.
    if include_record_level:
        corrections = _export_corrections(project_id, [d.alias for d in datasets])
        exclude_table_prefixes: Collection[str] = frozenset()
    else:
        corrections = {}
        exclude_table_prefixes = RECORD_LEVEL_TABLE_PREFIXES
    pages = _export_pages(project_id, exclude_table_prefixes)
    missing_codes, _ = _table_to_rows(
        duckdb_get_table(
            project_id, alias=missing_codes_table_name(project_id), db_name="logs"
        )
    )

    summary_report_file = get_cache_path(project_id, "settings") / SUMMARY_REPORT_FILE
    summary_report = (
        load_summary_report(summary_report_file).model_dump()
        if summary_report_file.exists()
        else {}
    )

    return ProjectConfigBundle(
        bundle_version=BUNDLE_VERSION,
        exported_from_project=project_name,
        exported_at=datetime.now().isoformat(timespec="seconds"),
        datasets=datasets,
        prep_steps=prep_steps,
        pages=pages,
        missing_codes=missing_codes,
        corrections=corrections,
        summary_report=summary_report,
    )


def parse_project_config(raw: bytes | str) -> ProjectConfigBundle:
    """Parse and validate an uploaded configuration file.

    Raises
    ------
    json.JSONDecodeError
        If the file isn't valid JSON.
    pydantic.ValidationError
        If the file isn't a valid configuration bundle.
    """
    data = json.loads(raw)
    return ProjectConfigBundle(**data)


def bundle_version_warning(bundle: ProjectConfigBundle) -> str | None:
    """Explain what an older bundle leaves out, or None for a current one."""
    if bundle.bundle_version is not None:
        return None
    return (
        "This configuration file was exported by an older version of DataSure. "
        "It doesn't include check tables (such as duplicate, outlier, GPS, "
        "back check, and descriptive column selections) or missing codes, so "
        "those need to be set up again after importing."
    )


# ============================================================================
# RESOLUTION - what the bundle can't carry, and needs from the user
# ============================================================================


def missing_credentials(project_id: str, bundle: ProjectConfigBundle) -> list[str]:
    """Distinct SurveyCTO servers referenced by the bundle with no stored credentials.

    Returns
    -------
    list[str]
        Server names sorted alphabetically, still needing a sign-in.
    """
    servers = {
        d.server for d in bundle.datasets if d.source == "SurveyCTO" and d.server
    }
    stored = list_stored_credentials(project_id).get("credentials", {})
    stored_servers = {cred.get("server") for cred in stored.values()}
    return sorted(servers - stored_servers)


def missing_local_files(bundle: ProjectConfigBundle) -> list[ImportSourceEntry]:
    """Local-storage datasets that need a file path re-supplied on this machine."""
    return [d for d in bundle.datasets if d.source == "local storage"]


def _stored_username_for_server(project_id: str, server: str) -> str | None:
    """Look up the username a credential was stored under for a server."""
    stored = list_stored_credentials(project_id).get("credentials", {})
    for cred in stored.values():
        if cred.get("server") == server:
            return cred.get("username")
    return None


# ============================================================================
# APPLY
# ============================================================================


@dataclass
class ConfigApplyResult:
    """Outcome of applying a project configuration bundle."""

    datasets_imported: list[str] = field(default_factory=list)
    datasets_skipped: list[ReapplyFailure] = field(default_factory=list)
    prep_failures: list[ReapplyFailure] = field(default_factory=list)
    pages_created: list[str] = field(default_factory=list)
    pages_skipped: list[ReapplyFailure] = field(default_factory=list)
    correction_failures: list[ReapplyFailure] = field(default_factory=list)


def _append_import_log_row(project_id: str, entry: dict) -> None:
    """Append one row to the project's import_log table."""
    import_log = duckdb_get_table(project_id, alias="import_log", db_name="logs")
    new_row = pl.DataFrame([entry])
    updated = (
        pl.concat([import_log, new_row], how="diagonal")
        if not import_log.is_empty()
        else new_row
    )
    duckdb_save_table(project_id, updated, alias="import_log", db_name="logs")


def _seed_prep_log(project_id: str, alias: str, steps: list[dict]) -> None:
    """Write bundled prep steps as the alias's prep_log, ready to be replayed.

    Only the ``prep_args`` column matters here - ``prep_apply_action`` reads
    it to rebuild the data, then rewrites the whole log (action, description,
    status) from what actually happened this time.
    """
    if not steps:
        return
    log_df = pl.DataFrame(
        {
            "action": [s.get("action", "") for s in steps],
            "description": ["" for _ in steps],
            "prep_args": [json.dumps(s) for s in steps],
            "action_index": [str(i) for i in range(len(steps))],
            "status": ["Successful" for _ in steps],
        }
    )
    duckdb_save_table(project_id, log_df, alias=f"prep_log_{alias}", db_name="logs")


def _seed_correction_log(project_id: str, alias: str, rows: list[dict]) -> None:
    """Write bundled corrections as the alias's correction log, ready to be replayed."""
    if not rows:
        return
    log_df = pl.DataFrame(rows)
    if log_df.schema.get("date") == pl.String:
        log_df = log_df.with_columns(pl.col("date").str.to_datetime(strict=False))
    # Type all-null columns (e.g. `check_type` with no acceptances) as strings;
    # DuckDB would otherwise save them as INTEGER
    log_df = ensure_log_columns(log_df)
    duckdb_save_table(project_id, log_df, alias=f"corr_log_{alias}", db_name="logs")


def _apply_corrections(
    project_id: str,
    bundle: ProjectConfigBundle,
    imported_aliases: set[str],
    prepped_aliases: list[str],
) -> list[ReapplyFailure]:
    """Rebuild corrected data for every alias whose inputs the bundle changed.

    Bundled corrections are seeded and replayed. An alias whose prep was just
    rebuilt but has no bundled corrections still has its existing corrected
    table, if any, replayed against the new prep output.
    """
    processor = CorrectionProcessor(project_id)
    failures: list[ReapplyFailure] = []
    for alias, rows in bundle.corrections.items():
        if alias not in imported_aliases:
            continue
        _seed_correction_log(project_id, alias, rows)
        failures.extend(processor.refresh_corrected_data(alias))

    for alias in prepped_aliases:
        if alias not in bundle.corrections:
            failures.extend(processor.refresh_existing_corrected_data(alias))
    return failures


def _write_page_settings(project_id: str, page_name: str, settings: dict) -> None:
    """Write a page's check settings JSON file.

    The local ``view_state`` is kept and any in the bundle is ignored, since
    view state is personal and never part of a configuration. A bundle's
    retired ``missing_settings`` are accepted when parsing but never written.
    """
    page_name_id = name_id(page_name)
    settings_dir = get_cache_path(project_id, "settings")
    settings_dir.mkdir(parents=True, exist_ok=True)
    settings = without_view_state(settings)
    if settings:
        settings_file = settings_dir / f"page_{page_name_id}_settings.json"
        local_view_state = read_settings(settings_file).get(VIEW_STATE_KEY)
        if local_view_state is not None:
            settings[VIEW_STATE_KEY] = local_view_state
        write_settings(settings_file, settings)


def _write_check_tables(
    project_id: str, page_name: str, page: ProjectPageBundle
) -> None:
    """Write a newly created page's bundled check tables to ``logs``.

    Only registered prefixes are written; empty tables are skipped. A page
    bundled without a descriptive column selection gets an empty one, so it
    does not start from this project's old project-wide selection.
    """
    for prefix, rows in page.check_tables.items():
        if prefix not in CHECK_TABLE_PREFIXES or not rows:
            continue
        df = _rows_to_table(rows, page.check_table_schemas.get(prefix))
        duckdb_save_table(
            project_id, df, alias=check_table_name(prefix, page_name), db_name="logs"
        )
    if not page.check_tables.get(DESCRIPTIVE_COLUMNS_TABLE):
        duckdb_save_table(
            project_id,
            _EMPTY_DESCRIPTIVE_SELECTION,
            alias=check_table_name(DESCRIPTIVE_COLUMNS_TABLE, page_name),
            db_name="logs",
        )


def _apply_summary_report(project_id: str, bundled: dict) -> None:
    """Merge a bundle's Summary Report settings into the project's.

    A project with saved settings keeps its own title, description and
    enable toggle; one with none saved takes the bundle's. The bundle's
    included pages are added to the project's own (see
    `merge_summary_report`). A bundle without them, or with settings that
    no longer fit the model, changes nothing.
    """
    if not bundled:
        return
    try:
        incoming = SummaryReportSettings.model_validate(bundled)
    except ValidationError:
        logger.warning("Ignoring Summary Report settings that do not fit the model")
        return
    path = get_cache_path(project_id, "settings") / SUMMARY_REPORT_FILE
    local = load_summary_report(path) if path.exists() else None
    save_summary_report(path, merge_summary_report(local, incoming))


def _merge_missing_codes(project_id: str, rows: list[dict]) -> None:
    """Merge bundled missing codes into the project's missing codes.

    Codes are keyed by ``label``: a bundled label replaces the project's
    entry with the same label, and the project's other labels are kept.
    """
    if not rows:
        return
    incoming = _rows_to_table(rows).with_columns(pl.all().cast(pl.String))
    if "label" not in incoming.columns:
        return
    table = missing_codes_table_name(project_id)
    existing = duckdb_get_table(project_id, alias=table, db_name="logs")
    if existing.is_empty() or "label" not in existing.columns:
        merged = incoming
    else:
        kept = existing.filter(~pl.col("label").is_in(incoming["label"].implode()))
        merged = pl.concat([kept, incoming], how="diagonal_relaxed")
    duckdb_save_table(project_id, merged, alias=table, db_name="logs")


def _import_local_dataset(
    project_id: str, ds: ImportSourceEntry, local_file_paths: dict[str, str]
) -> tuple[bool, str | None]:
    """Import a "local storage" dataset from the path the user supplied."""
    path = local_file_paths.get(ds.alias)
    if not path:
        return False, "No file path was provided"
    try:
        file_config = FileConfig(
            alias=ds.alias, filename=path, sheet_name=ds.sheet_name
        )
    except ValidationError as e:
        return False, validation_message(e)
    _append_import_log_row(
        project_id,
        {
            "refresh": True,
            "load": True,
            "source": "local storage",
            "alias": file_config.alias,
            "filename": file_config.filename,
            "sheet_name": file_config.sheet_name or "",
            "server": "",
            "username": "",
            "form_id": "",
            "private_key": "",
            "save_to": "",
            "attachments": False,
        },
    )
    load_local_data(
        project_id, file_config.alias, file_config.filename, file_config.sheet_name
    )
    return True, None


def _import_surveycto_dataset(
    project_id: str, ds: ImportSourceEntry
) -> tuple[bool, str | None]:
    """Download a SurveyCTO dataset with the project's stored credentials."""
    username = _stored_username_for_server(project_id, ds.server or "") or ds.username
    if not ds.server or not username:
        return False, "No SurveyCTO credentials were provided for this server"
    try:
        form_config = FormConfig.model_validate(
            {
                "alias": ds.alias.strip(),
                "form_id": ds.form_id or "",
                "server": ds.server,
                "username": username,
                "attachments": ds.attachments,
            },
            # SurveyCTO aliases were once allowed up to 64 characters
            context=STORED_NAME if len(ds.alias.strip()) > NAME_MAX_LENGTH else None,
        )
    except ValidationError as e:
        return False, validation_message(e)
    _append_import_log_row(
        project_id,
        {
            "refresh": True,
            "load": True,
            "source": "SurveyCTO",
            "alias": form_config.alias,
            "filename": "",
            "sheet_name": "",
            "server": form_config.server,
            "username": form_config.username or "",
            "form_id": form_config.form_id,
            "private_key": "",
            "save_to": "",
            "attachments": form_config.attachments,
        },
    )
    download_forms(project_id, [form_config])
    return True, None


def _import_demo_dataset(
    project_id: str, ds: ImportSourceEntry
) -> tuple[bool, str | None]:
    """Rebuild a demo dataset, as the demo builds it.

    The demo's raw tables are generated from the packaged files, not read
    from a file the user has, so there is nothing to resolve.
    """
    try:
        data = build_demo_datasets().get(ds.alias)
    except Exception as e:
        logger.exception("Failed to build the demo data for %s", ds.alias)
        return False, f"The demo data could not be built: {e}"
    if data is None:
        return False, f"The demo has no dataset named '{ds.alias}'"
    _append_import_log_row(
        project_id,
        {
            "refresh": True,
            "load": True,
            "source": DEMO_DATA_SOURCE,
            "alias": ds.alias,
            "filename": ds.filename or "",
            "sheet_name": "",
            "server": "",
            "username": "",
            "form_id": "",
            "private_key": "",
            "save_to": "",
            "attachments": False,
        },
    )
    duckdb_save_table(project_id, data, alias=ds.alias, db_name="raw")
    return True, None


def _import_dataset(
    project_id: str, ds: ImportSourceEntry, local_file_paths: dict[str, str]
) -> tuple[bool, str | None]:
    """Import one dataset from the bundle.

    Returns
    -------
    tuple[bool, str | None]
        (True, None) on success, or (False, reason) if it was skipped.
    """
    if ds.source == "local storage":
        return _import_local_dataset(project_id, ds, local_file_paths)
    if ds.source == "SurveyCTO":
        return _import_surveycto_dataset(project_id, ds)
    if ds.source == DEMO_DATA_SOURCE:
        return _import_demo_dataset(project_id, ds)
    return False, f"Unknown import source: {ds.source}"


def apply_project_config(
    project_id: str,
    bundle: ProjectConfigBundle,
    local_file_paths: dict[str, str],
) -> ConfigApplyResult:
    """Apply a parsed configuration bundle to a new or existing project.

    Runs the same pipeline a person would run by hand: import each dataset,
    replay its prep steps, create each HFC page, then replay corrections. A
    dataset, page, or step that can't be applied is skipped and reported,
    not fatal to the rest of the bundle.

    Parameters
    ----------
    project_id : str
        The project to apply the configuration to. Must already exist.
    bundle : ProjectConfigBundle
        The parsed configuration.
    local_file_paths : dict[str, str]
        Alias -> file path, for every "local storage" dataset in the bundle.
        SurveyCTO credentials are looked up from the project's stored
        credentials instead, and must already be saved before calling this.

    Returns
    -------
    ConfigApplyResult
        What was imported, applied, created, or skipped (and why).
    """
    result = ConfigApplyResult()
    imported_aliases: set[str] = set()
    import_log = duckdb_get_table(project_id, alias="import_log", db_name="logs")
    existing_aliases = (
        import_log["alias"].to_list() if "alias" in import_log.columns else []
    )

    for ds in bundle.datasets:
        # The importers trim the alias; ds.alias stays the bundle's lookup key
        clash = alias_clash(ds.alias.strip(), existing_aliases)
        if clash:
            result.datasets_skipped.append(ReapplyFailure(ds.alias, clash))
            continue
        ok, reason = _import_dataset(project_id, ds, local_file_paths)
        if ok:
            existing_aliases.append(ds.alias.strip())
            imported_aliases.add(ds.alias)
            result.datasets_imported.append(ds.alias)
        else:
            result.datasets_skipped.append(
                ReapplyFailure(ds.alias, reason or "Unknown error")
            )

    prepped_aliases: list[str] = []
    for alias, steps in bundle.prep_steps.items():
        if alias not in imported_aliases:
            continue
        _seed_prep_log(project_id, alias, steps)
        result.prep_failures.extend(prep_apply_action(project_id, alias))
        prepped_aliases.append(alias)

    config_service = ConfigurationService(project_id)
    for page in bundle.pages:
        page_name = page.config.get("page_name", "")
        clash = config_service.page_name_clash(page_name)
        if clash:
            result.pages_skipped.append(ReapplyFailure(page_name, clash))
            continue
        survey_data_name = page.config.get("survey_data_name")
        if survey_data_name not in imported_aliases:
            result.pages_skipped.append(
                ReapplyFailure(
                    page_name, f"Dataset '{survey_data_name}' was not imported"
                )
            )
            continue
        try:
            check_config = CheckConfiguration(**page.config)
        except ValidationError as e:
            result.pages_skipped.append(
                ReapplyFailure(page_name, validation_message(e))
            )
            continue
        # Write settings under the trimmed name the page is saved with
        page_name = check_config.page_name
        config_service.add_configuration(check_config, rerun=False)
        _write_page_settings(project_id, page_name, page.settings)
        _write_check_tables(project_id, page_name, page)
        result.pages_created.append(page_name)

    _merge_missing_codes(project_id, bundle.missing_codes)
    _apply_summary_report(project_id, bundle.summary_report)

    result.correction_failures.extend(
        _apply_corrections(project_id, bundle, imported_aliases, prepped_aliases)
    )

    config_service.sync_output_view_files()
    return result


# ============================================================================
# UI COMPONENTS
# ============================================================================


def _count_label(count: int, noun: str) -> str:
    """Format a "N noun(s)" label, or "No nouns" when the count is zero."""
    if count == 0:
        return f"No {noun}s"
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _render_config_summary(bundle: ProjectConfigBundle) -> None:
    """Render the parsed bundle's contents as an ordered checklist.

    One line per layer, in the order it will be applied, with a check when
    the bundle actually has that layer and an X when it doesn't.
    """
    import streamlit as st

    prep_count = sum(len(v) for v in bundle.prep_steps.values())
    correction_count = sum(len(v) for v in bundle.corrections.values())
    check_table_count = sum(
        1 for page in bundle.pages for rows in page.check_tables.values() if rows
    )
    missing_code_count = len(bundle.missing_codes)

    st.markdown("**Project loaded.**")

    checklist = [
        (True, f"Project info — *{bundle.exported_from_project}*"),
        (len(bundle.datasets) > 0, _count_label(len(bundle.datasets), "dataset")),
        (prep_count > 0, _count_label(prep_count, "prep step")),
        (len(bundle.pages) > 0, _count_label(len(bundle.pages), "HFC page")),
        (check_table_count > 0, _count_label(check_table_count, "check table")),
        (missing_code_count > 0, _count_label(missing_code_count, "missing code")),
        (correction_count > 0, _count_label(correction_count, "correction")),
    ]
    for available, label in checklist:
        icon = (
            ":green[:material/check_circle:]"
            if available
            else ":red[:material/cancel:]"
        )
        st.markdown(f"{icon} {label}")


def _render_config_resolution(
    project_id: str, bundle: ProjectConfigBundle
) -> dict[str, str]:
    """Render credential and file-path inputs for what the bundle can't carry.

    Returns
    -------
    dict[str, str]
        Alias -> resolved file path, for local-storage datasets that now
        have a non-empty path entered.
    """
    import streamlit as st

    for server in missing_credentials(project_id, bundle):
        with st.container(border=True):
            st.markdown(f'**SurveyCTO &middot; server "{server}"**')
            SurveyCTOUI(project_id).render_login_form()

    local_paths: dict[str, str] = {}
    for ds in missing_local_files(bundle):
        hint = f" (expected {ds.filename})" if ds.filename else ""
        path = st.text_input(
            f'Local file for "{ds.alias}"{hint}',
            key=f"cfg_local_path_{ds.alias}",
            placeholder="Full path, e.g. C:/data/survey.dta",
        )
        if path:
            local_paths[ds.alias] = path

    return local_paths


def _render_config_apply_result(result: ConfigApplyResult) -> None:
    """Render a summary of what applying a configuration did."""
    import streamlit as st

    summary = (
        f"Imported {len(result.datasets_imported)} dataset(s) and created "
        f"{len(result.pages_created)} HFC page(s)."
    )
    if result.datasets_imported or result.pages_created:
        st.success(summary)
    else:
        st.error(f"{summary} Nothing was set up; the reasons are listed below.")
    warn_reapply_failures(
        result.datasets_skipped, "Some datasets could not be imported"
    )
    warn_reapply_failures(
        result.prep_failures, "Some prep steps could not be reapplied"
    )
    warn_reapply_failures(result.pages_skipped, "Some HFC pages could not be created")
    warn_reapply_failures(
        result.correction_failures, "Some corrections could not be reapplied"
    )


def render_config_resolution_and_apply(
    project_id: str,
    bundle: ProjectConfigBundle | None,
    on_complete: Callable[[], None],
) -> None:
    """Render the resolve-then-apply steps for an already-parsed bundle.

    Streamlit does not allow opening a dialog from within another dialog, so
    this renders inline into whatever dialog is already open - the
    standalone "Set Up Project From a Configuration File" dialog after its
    own upload step, or the "New Project" dialog directly, since that one
    already has its own uploader.

    Parameters
    ----------
    project_id : str
        The (already-created) project to apply the configuration to.
    bundle : ProjectConfigBundle, optional
        The parsed configuration to resolve and apply. Only read before an
        apply has happened yet - once `apply_project_config` has run, the
        stored result is shown instead and this is ignored.
    on_complete : callable
        Called after the user dismisses a completed apply, to navigate away.
    """
    import streamlit as st

    result_key = f"cfg_result_{project_id}"
    if result_key in st.session_state:
        _render_config_apply_result(st.session_state[result_key])
        if st.button("Continue", type="primary", width="stretch"):
            del st.session_state[result_key]
            on_complete()
        return

    st.caption(f"Exported from **{bundle.exported_from_project}**")
    version_warning = bundle_version_warning(bundle)
    if version_warning:
        st.warning(version_warning, icon=":material/warning:")
    _render_config_summary(bundle)
    st.divider()

    local_paths = _render_config_resolution(project_id, bundle)

    servers_needed = missing_credentials(project_id, bundle)
    files_needed = [
        ds.alias for ds in missing_local_files(bundle) if ds.alias not in local_paths
    ]
    ready = not servers_needed and not files_needed

    if not ready:
        st.caption(
            f"Resolve the items above before continuing "
            f"({len(servers_needed)} credential(s), "
            f"{len(files_needed)} file(s) remaining)."
        )

    if st.button(
        "Import, Prep & Configure",
        type="primary",
        width="stretch",
        disabled=not ready,
        key=f"apply_config_{project_id}",
    ):
        with st.spinner("Setting up your project..."):
            result = apply_project_config(project_id, bundle, local_paths)
        st.session_state[result_key] = result
        # scope="fragment": a dialog is implemented as a fragment, and a
        # plain (app-scoped) rerun exits that fragment, closing the dialog
        # instead of just refreshing its content to show the result.
        st.rerun(scope="fragment")


def render_project_config_wizard(
    project_id: str, project_name: str, on_complete: Callable[[], None]
) -> None:
    """Render the standalone "set up project from a configuration file" dialog.

    Used by "Update from configuration" on an existing project, which has no
    bundle yet: asks for the file itself, then hands off to
    `render_config_resolution_and_apply`. The New Project dialog already has
    its own uploader and calls that function directly instead, since a
    dialog can't open another dialog from within itself.

    Parameters
    ----------
    project_id : str
        The (already-created) project to apply the configuration to.
    project_name : str
        Display name, used in the dialog heading only.
    on_complete : callable
        Called after the user dismisses a completed apply, to navigate away.
    """
    import streamlit as st

    @st.dialog(title="Set Up Project From a Configuration File", width="large")
    def _dialog() -> None:
        st.caption(f"Applying to **{project_name}**")

        result_key = f"cfg_result_{project_id}"
        if result_key not in st.session_state:
            uploaded = st.file_uploader(
                "Configuration file", type=["json"], key="cfg_upload"
            )
            if not uploaded:
                st.info(
                    "Upload a DataSure configuration file exported from another project."
                )
                return

            try:
                bundle = parse_project_config(uploaded.getvalue())
            except (json.JSONDecodeError, ValidationError) as e:
                st.error(f"This doesn't look like a valid configuration file: {e}")
                return
        else:
            bundle = None  # unused: the stored apply result takes over instead

        render_config_resolution_and_apply(project_id, bundle, on_complete)

    _dialog()
