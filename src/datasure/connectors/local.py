import logging
import os
from pathlib import Path
from zipfile import BadZipFile

import duckdb
import polars as pl
import streamlit as st
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from polars_readstat import ScanReadstat, scan_readstat
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)

from datasure.utils.duckdb_utils import (
    alias_clash,
    duckdb_get_table,
    duckdb_save_table,
    save_stata_labels,
)
from datasure.utils.names import (
    NAME_MAX_LENGTH,
    NAME_RULE_HELP,
    STORED_NAME,
    validate_name,
)

logger = logging.getLogger(__name__)

# --- Pydantic Models for Validation ---

# VALID FILE TYPES
VALID_FILE_TYPES = {".csv", ".xlsx", ".json", ".dta", ".parquet"}

# openpyxl cannot read the legacy .xls format
XLS_NOT_SUPPORTED_MESSAGE = (
    "Legacy Excel (.xls) files are not supported. "
    "Open the file in Excel and save it as .xlsx."
)


class FileConfig(BaseModel):
    """Configuration for file import with validation."""

    alias: str = Field(..., min_length=1, description="Unique alias for the file")
    filename: str = Field(..., description="Full path to the file")
    sheet_name: str | None = Field(None, description="Sheet name for Excel files")
    source: str = Field(default="local storage", description="Source of the file")

    @field_validator("alias")
    @classmethod
    def validate_alias(cls, v: str, info: ValidationInfo) -> str:
        """Trim the alias and check it against the shared name rule."""
        return validate_name(v, info, "Alias")

    @field_validator("filename")
    def validate_filename(cls, v):
        "Validate filename to ensure it exists and is of a supported type."
        if not v or not v.strip():
            raise ValueError("File path cannot be empty")

        file_path = Path(v.strip())
        if not file_path.exists():
            raise ValueError("File not found. Please check the file path")

        if not file_path.is_file():
            raise ValueError("Path is not a file")

        if file_path.suffix.lower() == ".xls":
            raise ValueError(XLS_NOT_SUPPORTED_MESSAGE)

        if file_path.suffix.lower() not in VALID_FILE_TYPES:
            raise ValueError(
                f"Invalid file type. Supported types: {', '.join(VALID_FILE_TYPES)}"
            )

        return str(file_path)


class ImportLogEntry(BaseModel):
    """Model for import log entries."""

    refresh: bool = True
    load: bool = True
    alias: str
    filename: str
    sheet_name: str | None = None
    source: str = "local storage"
    server: str = ""
    username: str = ""
    form_id: str = ""
    private_key: str = ""
    save_to: str = ""
    attachments: bool = False


# --- Optimized File Operations ---


def get_excel_sheet_names(file_path: str) -> list[str]:
    """Get sheet names from Excel file efficiently.

    Args:
        file_path: Path to the Excel file

    Returns
    -------
        List of sheet names
    """
    try:
        # Use read_only=True for better performance
        workbook = load_workbook(file_path, read_only=True, data_only=True)
        return workbook.sheetnames  # noqa: TRY300
    except (OSError, ValueError, InvalidFileException, BadZipFile) as e:
        logger.warning("Failed to read Excel file %s: %s", file_path, e)
        st.error(f"Error reading Excel file: {e}")
        return []


class LocalImportError(Exception):
    """A local file couldn't be read into the project; the message says why."""


def read_data_file(filename: str, sheet_name: str | None = None) -> pl.DataFrame:
    """Read a local data file with Polars.

    Raises
    ------
    OSError, ValueError, pl.exceptions.PolarsError
        When the file can't be read or its type isn't supported.
    """
    file_ext = Path(filename).suffix.lower()
    if file_ext == ".csv":
        # Polars CSV reader is much faster than pandas
        return pl.read_csv(
            filename,
            encoding="utf8-lossy",  # More robust encoding handling
            ignore_errors=True,  # Continue reading despite minor errors
            infer_schema_length=10000,  # Better type inference
        )
    if file_ext == ".xlsx":
        return pl.read_excel(filename, sheet_name=sheet_name, engine="openpyxl")
    if file_ext == ".json":
        return pl.read_json(filename)
    if file_ext == ".dta":
        return scan_readstat(filename).collect()
    if file_ext == ".parquet":
        return pl.read_parquet(filename)
    raise ValueError(f"Unsupported file format: {file_ext}")


# Rows a sample reads: the CSV import infers its types from as many.
SAMPLE_ROWS = 10_000


def read_data_sample(filename: str, sheet_name: str | None = None) -> pl.DataFrame:
    """Read a local data file's columns and up to :data:`SAMPLE_ROWS` rows.

    Enough to name and type the columns without reading a large file whole.
    Excel and JSON files are read whole: their readers can't stop early.

    Raises
    ------
    OSError, ValueError, pl.exceptions.PolarsError
        When the file can't be read or its type isn't supported.
    """
    file_ext = Path(filename).suffix.lower()
    if file_ext == ".csv":
        return pl.read_csv(
            filename,
            encoding="utf8-lossy",
            ignore_errors=True,
            infer_schema_length=SAMPLE_ROWS,
            n_rows=SAMPLE_ROWS,
        )
    if file_ext == ".dta":
        return scan_readstat(filename).head(SAMPLE_ROWS).collect()
    if file_ext == ".parquet":
        return pl.scan_parquet(filename).head(SAMPLE_ROWS).collect()
    return read_data_file(filename, sheet_name)


def read_stata_labels(filename: str) -> dict:
    """Return a .dta file's labels by column, from the Stata reader's metadata.

    Each column maps to its variable ``label``, its value-label ``list``
    name and the list's ``values`` (code to label); missing ones are
    ``None`` or empty.
    """
    labels = {}
    for variable in ScanReadstat(filename).metadata.get("variables", []):
        values = variable.get("value_labels") or {}
        labels[variable["name"]] = {
            "label": variable.get("label") or None,
            "list": (variable.get("value_label_name") or None) if values else None,
            "values": {str(code): str(label) for code, label in values.items()},
        }
    return labels


def load_data_efficiently(filename: str, sheet_name: str | None = None) -> pl.DataFrame:
    """Load data efficiently using Polars, showing an error if it fails.

    Args:
        filename: Path to the file
        sheet_name: Sheet name for Excel files

    Returns
    -------
        Polars DataFrame with the loaded data, empty when it couldn't be read
    """
    try:
        return read_data_file(filename, sheet_name)
    except (OSError, ValueError, pl.exceptions.PolarsError) as e:
        logger.warning("Failed to load file %s: %s", filename, e)
        st.error(f"Error loading file {filename}: {e}")
        return pl.DataFrame()


def import_local_file(
    project_id: str, alias: str, filename: str, sheet_name: str | None = None
) -> int:
    """Read a local file into the project's raw data and return its row count.

    A file that can't be read, or has no data, leaves the imported copy as it
    was.

    Raises
    ------
    LocalImportError
        When the file can't be read or has no data.
    """
    try:
        data = read_data_file(filename, sheet_name)
    except (OSError, ValueError, pl.exceptions.PolarsError) as e:
        logger.warning("Failed to load file %s: %s", filename, e)
        raise LocalImportError(f"couldn't read {filename}: {e}") from e
    if data.is_empty():
        raise LocalImportError(f"{filename} has no data")
    duckdb_save_table(project_id, data, alias=alias, db_name="raw")
    # Kept for the dictionary's pre-filled template; another file type has none.
    is_stata = Path(filename).suffix.lower() == ".dta"
    save_stata_labels(
        project_id, alias, read_stata_labels(filename) if is_stata else None
    )
    return data.height


# --- Streamlit Form with Enhanced Validation ---


def render_local_file_form(
    project_id: str, edit_mode: bool = False, defaults: dict | None = None
) -> None:
    """Create form for adding files from local storage with enhanced validation.

    Args:
        project_id: Project identifier
        edit_mode: Whether in edit mode
        defaults: Default values for form fields
    """
    defaults = defaults or {}
    mode = "edit" if edit_mode else "add"

    # UI Setup
    assets_dir = Path(__file__).parent.parent / "assets"
    image_path = assets_dir / "hard-disk.png"
    if image_path.exists():
        st.image(str(image_path), width=100)

    st.subheader("Add File from Local Storage")

    if edit_mode:
        st.info("You are in edit mode. Please modify the file details below.")

    # Form inputs with validation
    with st.container(border=True):
        disable_submit = True
        sheets = []
        sheet_name = None
        default_index = None
        alias = st.text_input(
            label="Alias*",
            value=defaults.get("alias", ""),
            help=f"Unique, short, descriptive name for the file. {NAME_RULE_HELP}",
            disabled=edit_mode,
            max_chars=NAME_MAX_LENGTH,
            key=f"alias_input_{mode}",
        )

        file_path = st.text_input(
            label="File Path*",
            value=defaults.get("filename", None),
            help="Add full file name and path. e.g., C:/data/survey.dta",
            key=f"file_path_input_{mode}",
        )

        # Dynamic sheet selection for Excel files
        if file_path is not None:
            path_obj = Path(file_path)
            # validate file accessibility
            if not validate_file_accessibility(path_obj):
                st.error(
                    "File is not accessible. Please check the path, filename or permissions."
                )

            elif path_obj.suffix.lower() == ".xls":
                st.error(XLS_NOT_SUPPORTED_MESSAGE)

            else:
                if path_obj.suffix.lower() == ".xlsx":
                    # get_excel_sheet_names returns [] on read failure
                    sheets = get_excel_sheet_names(file_path)
                    if sheets and defaults.get("sheet_name") in sheets:
                        default_index = sheets.index(defaults.get("sheet_name"))

                    disable_submit = bool(not sheets)
                else:
                    disable_submit = False  # Non-Excel files
                    sheets = []

                if path_obj.suffix.lower() == ".xlsx":
                    sheet_name = st.selectbox(
                        label="Sheet Name",
                        options=sheets,
                        index=default_index,
                    )

        st.markdown("**required*")

        # Submit button
        if st.button(
            "Update File" if edit_mode else "Add File",
            type="primary",
            width="stretch",
            disabled=disable_submit,
        ):
            _handle_form_submission(
                project_id=project_id,
                alias=alias,
                file_path=file_path,
                sheet_name=sheet_name or "",
                edit_mode=edit_mode,
                defaults=defaults,
            )


def _handle_form_submission(
    project_id: str,
    alias: str,
    file_path: str,
    sheet_name: str,
    edit_mode: bool,
    defaults: dict,
) -> None:
    """Handle form submission with validation."""
    try:
        # Validate using Pydantic
        file_config = FileConfig.model_validate(
            {"alias": alias, "filename": file_path, "sheet_name": sheet_name},
            # The alias can't be edited, so a stored one is kept as is.
            context=STORED_NAME if edit_mode else None,
        )

        # Get existing import log
        import_log = duckdb_get_table(project_id, alias="import_log", db_name="logs")

        # Aliases sharing a storage ID would share one DuckDB table
        if not edit_mode and not import_log.is_empty():
            clash = alias_clash(file_config.alias, import_log["alias"].to_list())
            if clash:
                st.error(clash)
                return

        if edit_mode:
            # Update existing entry
            import_log = import_log.with_columns(
                [
                    pl.when(pl.col("alias") == defaults.get("alias"))
                    .then(pl.lit(file_config.filename))
                    .otherwise(pl.col("filename"))
                    .alias("filename"),
                    pl.when(pl.col("alias") == defaults.get("alias"))
                    .then(pl.lit(file_config.sheet_name))
                    .otherwise(pl.col("sheet_name"))
                    .alias("sheet_name"),
                ]
            )
        else:
            # Create new entry
            new_entry = ImportLogEntry(
                alias=file_config.alias,
                filename=file_config.filename,
                sheet_name=file_config.sheet_name,
            )

            new_row_df = pl.DataFrame([new_entry])

            if import_log.is_empty():
                import_log = new_row_df
            else:
                import_log = pl.concat([import_log, new_row_df], how="vertical")

        # Save updated log
        duckdb_save_table(project_id, import_log, alias="import_log", db_name="logs")

        st.success(f"File {'updated' if edit_mode else 'added'} successfully!")

    except ValidationError as e:
        st.error(f"Validation error: {e}")
    except duckdb.Error as e:
        logger.exception("Failed to save import configuration for alias %s", alias)
        st.error(f"Failed to save import configuration: {e}")


# --- Optimized Data Loading ---


def load_local_data(
    project_id: str, alias: str, filename: str, sheet_name: str | None = None
) -> None:
    """Load data from local storage with optimized performance.

    Args:
        project_id: Project identifier
        alias: Alias for the data
        filename: Path to the file
        sheet_name: Sheet name for Excel files
    """
    try:
        # Load data efficiently
        data = load_data_efficiently(filename, sheet_name)
        if data.is_empty():
            st.warning(f"No data loaded from {filename}")
            return

        # Save to DuckDB
        duckdb_save_table(project_id, data, alias=alias, db_name="raw")

        st.success(f"Data loaded successfully! Shape: {data.shape}")

    except Exception as e:
        # UI boundary: a failed import must not crash the page, but the
        # error has to be visible in the logs, not just the toast.
        logger.exception("Failed to load local data for alias %s", alias)
        st.error(f"Error loading data: {e}")


# --- Utility Functions ---


def validate_file_accessibility(file_path: Path) -> bool:
    """Check if file is accessible and readable."""
    try:
        path_obj = Path(file_path)
        return (
            path_obj.exists() and path_obj.is_file() and os.access(file_path, os.R_OK)
        )
    except OSError as e:
        logger.debug("File accessibility check failed for %s: %s", file_path, e)
        return False


def get_file_info(file_path: Path) -> dict:
    """Get file information for display."""
    try:
        path_obj = Path(file_path)
        stat = path_obj.stat()
        return {
            "size": stat.st_size,
            "modified": stat.st_mtime,
            "extension": path_obj.suffix.lower(),
            "exists": path_obj.exists(),
        }
    except OSError as e:
        logger.debug("Could not stat file %s: %s", file_path, e)
        return {"exists": False}
