import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from xml.etree.ElementTree import ParseError

import duckdb
import polars as pl
import polars.selectors as cs
import pyarrow as pa
import streamlit as st
from pydantic import BaseModel, Field, ValidationInfo, field_validator
from pydantic import ValidationError as PydanticValidationError

from datasure.surveycto.cast import cast_wide
from datasure.surveycto.xml_contract import FormContract, parse_contract
from datasure.utils.dataframe_utils import standardize_missing_values
from datasure.utils.duckdb_utils import (
    alias_clash,
    delete_form_definitions,
    duckdb_get_table,
    duckdb_save_table,
    load_form_definition,
    save_form_definition,
)
from datasure.utils.names import (
    NAME_MAX_LENGTH,
    NAME_RULE_HELP,
    STORED_NAME,
    suggest_name,
    validate_name,
    validation_message,
)
from datasure.utils.scto_api import (
    SurveyCTOAPIClient,
    SurveyCTOAPIConfig,
    SurveyCTOAPIError,
)

# Import secure credential storage
from datasure.utils.secure_credentials import (
    list_stored_credentials,
    retrieve_scto_credentials,
    store_scto_credentials,
)

# --- Constants --- #
SCTO_KEY_IMPORT_OPTIONS = ("Import from File", "Paste private key text")

logger = logging.getLogger(__name__)


class _FormXMLUnavailableError(SurveyCTOAPIError):
    """The form XML could not be downloaded or parsed; ``__cause__`` says why."""


# --- Configuration and Models --- #


class FormType(StrEnum):
    """Enum for form types."""

    REGULAR = "regular"
    SERVER_DATASET = "server_dataset"


class MediaType(StrEnum):
    """Enum for media types."""

    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    FILE = "file"
    COMMENTS = "comments"
    TEXT_AUDIT = "text audit"
    AUDIO_AUDIT = "audio audit"
    SENSOR_STREAM = "sensor stream"


@dataclass
class SurveyCTOConfig:
    """Configuration for SurveyCTO operations."""

    max_retries: int = 3
    timeout: int = 30
    chunk_size: int = 1000
    # Lower bound for the API `date` filter, earlier than any SurveyCTO data.
    # Not 0: SurveyCTO throttles `date=0` (full pull) requests to one per
    # licensed quiet period (HTTP 417), and every refresh is currently a full
    # pull. Revisit once incremental refresh works (#340).
    default_date: datetime = datetime(2010, 1, 1, tzinfo=UTC)


class ServerCredentials(BaseModel):
    """Model for server credentials with validation."""

    server: str = Field(..., min_length=2, max_length=64)
    user: str = Field(..., min_length=4, max_length=128)
    password: str = Field(..., min_length=1)

    @field_validator("server")
    def validate_server(cls, v):
        """Validate server name format."""
        if not re.fullmatch(r"^[a-z][a-z0-9]{1,63}", v):
            raise ValueError("Invalid SurveyCTO server name format")
        return v

    @field_validator("user")
    def validate_user(cls, v):
        """Validate user email format."""
        if not re.fullmatch(
            r"^[A-Za-z0-9\._\-\+%]+@[A-Za-z0-9\.\-]+\.[A-Z|a-z]{2,7}$", v
        ):
            raise ValueError("Invalid email format for SurveyCTO user")
        return v


class FormConfig(BaseModel):
    """Model for form configuration."""

    alias: str = Field(..., min_length=1)
    form_id: str = Field(..., min_length=1, max_length=64)
    server: str = Field(..., min_length=2, max_length=64)
    username: str | None = Field(None, min_length=4, max_length=128)
    private_key: str | None = None
    save_to: str | None = None
    attachments: bool = False
    refresh: bool = True

    @field_validator("alias")
    @classmethod
    def validate_alias(cls, v: str, info: ValidationInfo) -> str:
        """Trim the alias and check it against the shared name rule."""
        return validate_name(v, info, "Alias")


# --- Exceptions --- #


class SurveyCTOError(Exception):
    """Base exception for SurveyCTO operations."""

    pass


class ConnectionError(SurveyCTOError):
    """Exception for connection errors."""

    pass


class ValidationError(SurveyCTOError):
    """Exception for validation errors."""

    pass


class FormDefinitionNotSavedError(SurveyCTOError):
    """Raw data was saved, but its form definitions could not be updated.

    Unlike other import errors, raw already holds the new data, so the
    caller should treat the dataset as loaded. ``new_rows`` is how many rows
    the import added.
    """

    def __init__(self, message: str, new_rows: int) -> None:
        super().__init__(message)
        self.new_rows = new_rows


def _update_definitions_after_raw(update: Callable[[], None], new_rows: int) -> None:
    """Run a form-definition write that follows a raw save.

    Raw and the definitions live in separate databases, so the two writes
    can't share a transaction. A failure here is raised as
    ``FormDefinitionNotSavedError`` so the caller knows raw already changed.
    """
    try:
        update()
    except (duckdb.Error, OSError) as err:
        raise FormDefinitionNotSavedError(
            f"Data saved, but its form definition could not be updated: {err}",
            new_rows,
        ) from err


# --- SurveyCTO Server Connect Button Click Action --- #


# --- Get cache data for SurveyCTO serves --- #
def download_saved_form_xml(
    project_id: str, server: str, username: str, form_id: str
) -> bytes:
    """Return a form's compiled XML, signing in with the server's saved password.

    Raises
    ------
    SurveyCTOAPIError
        When the XML can't be downloaded, such as for a server dataset's ID.
    """
    with saved_api_client(project_id, server, username) as client:
        return client.download_form_xml(form_id)


def saved_api_client(project_id: str, server: str, username: str) -> SurveyCTOAPIClient:
    """Return an API client signed in with the server's saved password."""
    stored = retrieve_scto_credentials(project_id, type="scto_login", server=server)
    password = (stored or {}).get("credentials", {}).get("password", "")
    return SurveyCTOAPIClient(
        SurveyCTOAPIConfig(server_name=server, username=username, password=password)
    )


def list_saved_server_forms(
    project_id: str, server: str, username: str
) -> list[tuple[str, str, bool]]:
    """Return ``(form_id, title, encrypted)`` for each form on a saved server.

    Asks the API client directly, so unlike ``SurveyCTOClient.connect`` it
    draws nothing on the page.

    Raises
    ------
    SurveyCTOAPIError
        When the server can't be reached with the saved password.
    """
    with saved_api_client(project_id, server, username) as client:
        forms = client.list_forms()
    return [
        (form.get("id", ""), form.get("title", ""), bool(form.get("encrypted")))
        for form in forms
    ]


def scto_server_connect(servername: str, username: str, password: str) -> str:
    """Validate SurveyCTO account details and load user data.

    PARAMS
    ------
    servername: SurveyCTO server name
    username: SurveyCTO account username (email address)
    password: SurveyCTO account password

    Return:
    ------
    SurveyCTO object

    """
    # check that required fields are not empty
    if not servername or not username or not password:
        st.warning("Complete all required fields.")
        st.stop()

    # check that servername is valid
    elif not re.fullmatch(r"^[a-z][a-z0-9]{1,63}$", servername):
        st.warning("Invalid server name.")
        st.stop()


# --- Core Classes --- #


class CacheManager:
    """Manages caching operations for SurveyCTO data."""

    def __init__(self, project_id: str):
        self.project_id = project_id
        self.default_date = SurveyCTOConfig().default_date
        self.logger = logging.getLogger(__name__)

    def get_existing_data(self, alias) -> tuple[pl.DataFrame, datetime]:
        """Load existing data from duckdb and return with latest submission date."""
        existing_data = duckdb_get_table(
            self.project_id,
            db_name="raw",
            alias=alias,
        )
        if existing_data.is_empty():
            return existing_data, self.default_date
        else:
            if "SubmissionDate" in existing_data.columns:
                latest_date = (
                    existing_data.select(pl.col("SubmissionDate").max()).to_dicts()[0]
                ).get("SubmissionDate", self.default_date)
                if isinstance(latest_date, datetime):
                    return existing_data, latest_date
                elif isinstance(latest_date, str):
                    try:
                        parsed_date = datetime.fromisoformat(latest_date)
                        return existing_data, parsed_date  # noqa: TRY300
                    except ValueError:
                        self.logger.warning(
                            f"Failed to parse SubmissionDate '{latest_date}' as ISO format. Using default date."
                        )
                        return existing_data, self.default_date
                else:
                    self.logger.warning(
                        f"Unexpected type for SubmissionDate: {type(latest_date)}. Using default date."
                    )
                    return existing_data, self.default_date
            else:
                self.logger.warning(
                    "SubmissionDate column not found in existing data. Using default date."
                )
                return existing_data, self.default_date


def typed_frame(table: pa.Table) -> pl.DataFrame:
    """Return a cast submissions table as a Polars frame for the raw database.

    SurveyCTO timestamps are UTC. They are stored naive, as DataSure has always
    stored them, because the checks compare them with naive dates and times.
    ``formdef_version`` is cast to an integer because the enumerator check picks it
    from the numeric columns and takes its maximum as the latest version.
    """
    return pl.from_arrow(table).with_columns(
        cs.datetime(time_zone="UTC").dt.replace_time_zone(None).cast(pl.Datetime("us")),
        pl.col("formdef_version").cast(pl.Int64),
    )


def media_columns(contract: FormContract, data_cols: list[str]) -> list[str]:
    """Return the data columns that hold a media field's attachment URL.

    A column counts only when the contract resolves it to a ``binary`` leaf,
    so a repeat media field's ``voice_1``, ``voice_2`` are kept and a sibling
    field that merely shares the prefix (``photo_1`` beside ``photo``) is not.
    Only columns present in the data are returned: a form with no new
    submissions, or a repeat with no instances, has none.
    """
    columns = []
    for col in data_cols:
        mapped = contract.map_column(col)
        if mapped["kind"] != "matched":
            continue
        node = contract.nodes[mapped["node_path"]]
        if node.xml_type == "binary" and node.is_leaf:
            columns.append(col)
    return columns


def media_field_names(contract: FormContract) -> list[str]:
    """Return the names of the form's media fields, in form order.

    The compiled XML binds every media field as ``binary``: uploads (image,
    audio, video, file) and the fields SurveyCTO fills itself (comments, text
    and audio audits, sensor streams), which have no upload control. Disabled
    fields are not compiled, so none is returned.
    """
    return list(
        dict.fromkeys(
            node.name
            for node in contract.nodes.values()
            if node.xml_type == "binary" and node.is_leaf
        )
    )


def merged_schema(
    earlier: bytes | None, existing: pl.DataFrame, batch: pa.Schema
) -> pa.Schema:
    """Return the cast schema of raw after adding a batch to earlier batches.

    Raw is the diagonal concat of the batches, so its columns are the union of
    theirs. A column in both takes the batch's field.

    ``earlier`` is the stored schema of the batches raw already holds. Without
    one (raw imported by 1.3.0a4 or earlier, which kept no schema), the earlier
    columns come from raw itself: their types are kept, but not the form
    metadata the dictionary reads, so the dictionary lists them without form
    details.
    """
    earlier_schema = (
        pa.ipc.read_schema(pa.py_buffer(earlier))
        if earlier is not None
        else existing.to_arrow().schema
    )
    fields = {f.name: f for f in earlier_schema}
    fields.update({f.name: f for f in batch})
    return pa.schema(list(fields.values()), metadata=batch.metadata)


class MediaDownloader:
    """Handles media file downloads."""

    def __init__(self, scto_client: SurveyCTOAPIClient, config: SurveyCTOConfig):
        self.scto_client = scto_client
        self.config = config
        self.logger = logging.getLogger(__name__)

    def download_media_files(
        self,
        media_columns: list[str],
        data: pl.DataFrame,
        media_folder: Path,
        encryption_key: str | None = None,
    ) -> None:
        """Download the attachments in the given media columns of the data."""
        media_folder.mkdir(parents=True, exist_ok=True)

        for col in media_columns:
            self._download_field_media(col, data, media_folder, encryption_key)

    def _download_field_media(
        self,
        col: str,
        data: pl.DataFrame,
        media_folder: Path,
        encryption_key: str | None,
    ) -> None:
        """Download the attachments in one media column."""
        # A column can be absent (no submissions, an empty repeat), and a media
        # URL is always a string; anything else cannot hold an attachment.
        if col not in data.columns or data.schema[col] != pl.String:
            self.logger.info(f"No media column '{col}' to download")
            return

        media_data = (
            data.filter(pl.col(col).is_not_null())
            .select(["KEY", col])
            .filter(pl.col(col).str.strip_chars() != "")
        )

        if media_data.is_empty():
            self.logger.info(f"No media files found for field '{col}'")
            return

        progress_bar = st.progress(0, text=f"Downloading {col} media files...")

        for idx, row in enumerate(media_data.iter_rows(named=True)):
            try:
                self._download_single_file(
                    row[col], row["KEY"], col, media_folder, encryption_key
                )
                progress_bar.progress(
                    (idx + 1) / len(media_data),
                    text=f"Downloading {col}... {idx + 1}/{len(media_data)}",
                )
            except (SurveyCTOAPIError, OSError):
                self.logger.exception(f"Failed to download {col} for {row['KEY']}")
        # The dataset's line in the load status says how it went.
        progress_bar.empty()

    def _download_single_file(
        self,
        url: str,
        submission_key: str,
        field_name: str,
        media_folder: Path,
        encryption_key: str | None,
    ) -> None:
        """Download a single media file."""
        file_ext = Path(url).suffix or ".csv"
        clean_key = submission_key.replace("uuid:", "")
        filename = f"{field_name}_{clean_key}{file_ext}"

        # if file exists, skip download
        if not (media_folder / filename).exists():
            # Convert encryption key to bytes if provided
            private_key = encryption_key.encode() if encryption_key else None
            media_content = self.scto_client.download_attachment_from_url(
                url, private_key=private_key
            )
            (media_folder / filename).write_bytes(media_content)


class SurveyCTOClient:
    """Main client for SurveyCTO operations."""

    def __init__(self, project_id: str, config: SurveyCTOConfig | None = None):
        self.project_id = project_id
        self.config = config or SurveyCTOConfig()
        self.cache_manager = CacheManager(project_id)
        self.logger = logging.getLogger(__name__)
        self._scto_client: SurveyCTOAPIClient | None = None

    def connect(
        self, credentials: ServerCredentials, validate_permissions: bool = False
    ) -> dict[str, any]:
        """
        Establish connection to SurveyCTO server and validate credentials.

        Args:
            credentials: Server credentials to use for connection
            validate_permissions: Whether to validate permissions by listing forms

        Returns
        -------
            Dict containing connection info and available form

        Raises
        ------
            ConnectionError: If connection or validation fails
        """
        connection_info = self._initialize_connection_info(
            credentials.server, validate_permissions
        )

        try:
            self._create_api_client(credentials)

            if validate_permissions:
                self._validate_connection(credentials, connection_info)
            else:
                self._skip_validation(credentials.server, connection_info)

        except ConnectionError:
            # Already translated by the validation handlers; do not re-wrap.
            raise
        except Exception as e:
            self._handle_connection_error(e, credentials.server)

        return connection_info

    def _initialize_connection_info(
        self, server: str, validate_permissions: bool
    ) -> dict[str, any]:
        """Initialize connection info dictionary."""
        return {
            "server": server,
            "connected": False,
            "forms_count": 0,
            "forms_list": [],
            "validation_attempted": validate_permissions,
        }

    def _create_api_client(self, credentials: ServerCredentials) -> None:
        """Create SurveyCTO API client."""
        api_config = SurveyCTOAPIConfig(
            server_name=credentials.server,
            username=credentials.user,
            password=credentials.password,
            timeout=self.config.timeout,
            max_retries=self.config.max_retries,
        )
        self._scto_client = SurveyCTOAPIClient(api_config)

    def _validate_connection(
        self, credentials: ServerCredentials, connection_info: dict[str, any]
    ) -> None:
        """Validate connection by listing forms."""
        try:
            forms_list = self._fetch_forms_list(credentials.server)
            self._update_connection_info(
                connection_info, forms_list, credentials.server
            )
        except SurveyCTOAPIError as api_err:
            self._handle_api_error(api_err, credentials.server)
        except Exception as validation_err:
            self._handle_validation_error(validation_err)

    def _fetch_forms_list(self, server: str) -> list[tuple[str, str, bool]]:
        """Fetch forms list from server."""
        with st.spinner(f"Validating connection to {server}..."):
            server_response = self._scto_client.list_forms()
            return [
                (
                    form.get("id", "no id"),
                    form.get("title", "No title"),
                    form.get("encrypted", False),
                )
                for form in server_response
            ]

    def _update_connection_info(
        self, connection_info: dict[str, any], forms_list: list, server: str
    ) -> None:
        """Update connection info with forms data."""
        connection_info.update(
            {
                "connected": True,
                "forms_count": len(forms_list),
                "forms_list": forms_list,
            }
        )

        self.logger.info(
            f"Successfully connected to {server}. Found {len(forms_list)} forms."
        )

        self._show_connection_status(forms_list, server)

    def _show_connection_status(self, forms_list: list, server: str) -> None:
        """Display connection status message."""
        if len(forms_list) > 0:
            st.success(f"✅ Connection to server '{server}' successful!.")
        else:
            st.warning(
                f"⚠️ Connection successful, but no forms found on server '{server}'."
            )

    def _handle_api_error(self, api_err: SurveyCTOAPIError, server: str) -> None:
        """Handle API errors with user-friendly messages.

        An HTTP error is classified by its status. The message also carries
        SurveyCTO's response body, so its words could match a keyword for an
        unrelated cause. Keywords classify only errors with no status
        (connection errors, timeouts).
        """
        self._scto_client = None
        error_msg = str(api_err)

        status_messages = {
            401: "🔐 Invalid credentials. Please check your username and password.",
            403: "🚫 Access forbidden. Your account may not have permission to access this server.",
            404: f"🔍 Server '{server}' not found. Please verify the server name.",
        }
        if api_err.status_code is not None:
            message = status_messages.get(
                api_err.status_code, f"❌ API error: {api_err}"
            )
            raise ConnectionError(message) from api_err

        error_mapping = {
            (
                "401",
                "Invalid credentials",
            ): "🔐 Invalid credentials. Please check your username and password.",
            (
                "403",
                "forbidden",
            ): "🚫 Access forbidden. Your account may not have permission to access this server.",
            ("404",): f"🔍 Server '{server}' not found. Please verify the server name.",
            (
                "timeout",
            ): f"⏱️ Connection timeout to server '{server}'. The server may be slow or unavailable. Please try again.",
            (
                "connection",
            ): f"🔌 Cannot connect to server '{server}'. Please check your internet connection and verify the server name.",
        }

        for keywords, message in error_mapping.items():
            if any(
                keyword in error_msg or keyword in error_msg.lower()
                for keyword in keywords
            ):
                raise ConnectionError(message) from api_err

        raise ConnectionError(f"❌ API error: {api_err}") from api_err

    def _handle_validation_error(self, validation_err: Exception) -> None:
        """Handle validation errors."""
        self._scto_client = None
        self.logger.exception(f"Validation error: {validation_err}")
        raise ConnectionError(
            f"❌ Failed to validate credentials: {validation_err}"
        ) from validation_err

    def _skip_validation(self, server: str, connection_info: dict[str, any]) -> None:
        """Skip validation and mark connection as successful."""
        connection_info["connected"] = True
        st.success(f"✅ Connection created for server '{server}' (validation skipped).")

    def _handle_connection_error(self, error: Exception, server: str) -> None:
        """Handle connection creation errors."""
        self._scto_client = None
        self.logger.exception("Connection creation error")

        if "Invalid server name" in str(error):
            raise ConnectionError(
                f"🏷️ Invalid server name '{server}'. "
                f"Server names should contain only lowercase letters and numbers."
            )
        raise ConnectionError(f"❌ Failed to create connection: {error}")

    def import_data(self, form_config: FormConfig) -> int:
        """Import data from SurveyCTO form."""
        if not self._scto_client:
            server = form_config.server
            user = form_config.username
            if not server or not user:
                raise ValueError("Server and username must be provided")
            try:
                scto_cred = retrieve_scto_credentials(
                    self.project_id, type="scto_login", server=server
                )
                password = scto_cred.get("credentials", {}).get("password", "")
            except KeyError:
                raise KeyError("Credentials not found in secure storage") from None

            credentials = ServerCredentials(server=server, user=user, password=password)
            try:
                api_config = SurveyCTOAPIConfig(
                    server_name=credentials.server,
                    username=credentials.user,
                    password=credentials.password,
                    timeout=self.config.timeout,
                    max_retries=self.config.max_retries,
                )
                self._scto_client = SurveyCTOAPIClient(api_config)
            except SurveyCTOAPIError as e:
                raise ConnectionError(f"Not connected to server: {e}") from e
        try:
            return self._import_regular_form(form_config)
        except _FormXMLUnavailableError as unavailable:
            # A server dataset has no form XML. Which status SurveyCTO answers
            # for a dataset ID is not documented, so any failure to get or
            # parse the XML checks the dataset list. Any other ID raises the
            # XML error itself.
            if self._is_server_dataset(form_config.form_id):
                return self._import_server_dataset(form_config)
            raise unavailable.__cause__ from unavailable.__cause__.__cause__

    def _is_server_dataset(self, form_id: str) -> bool:
        """Return whether the ID is on the server's dataset list.

        A failed listing (an account without dataset access, a 5xx) answers
        False, so the caller raises the form's own error rather than a
        dataset-list error unrelated to the cause.
        """
        try:
            datasets = self._scto_client.list_datasets()
        except SurveyCTOAPIError:
            self.logger.warning(
                "Could not list server datasets to check %r", form_id, exc_info=True
            )
            return False
        return form_id in {d["id"] for d in datasets}

    def _download_contract(self, form_id: str) -> tuple[bytes, FormContract]:
        """Download and parse the deployed form's compiled XML.

        Raises ``_FormXMLUnavailableError``, caused by the original error,
        when the XML cannot be downloaded or parsed.
        """
        try:
            xml = self._scto_client.download_form_xml(form_id)
            return xml, parse_contract(xml)
        except (SurveyCTOAPIError, ParseError, ValueError) as err:
            raise _FormXMLUnavailableError(
                str(err), getattr(err, "status_code", None)
            ) from err

    def _import_server_dataset(self, form_config: FormConfig) -> int:
        """Import from server dataset."""
        data_csv = self._scto_client.download_dataset_csv(form_config.form_id)
        data = pl.read_csv(data_csv)

        # standardize missing values
        data = standardize_missing_values(data)

        # Save to DuckDB
        duckdb_save_table(self.project_id, data, alias=form_config.alias, db_name="raw")
        # Raw is no longer the form's cast, so its definitions no longer apply.
        _update_definitions_after_raw(
            lambda: delete_form_definitions(self.project_id, form_config.alias),
            len(data),
        )

        return len(data)

    def _import_private_key(self, private_key: str) -> str:
        """Import private key from file."""
        if not private_key or not Path(private_key).exists():
            raise ValidationError("Private key file does not exist or is empty")

        try:
            with open(private_key) as f:
                return f.read().strip()
        except (OSError, UnicodeDecodeError) as e:
            raise ValidationError(f"Failed to read private key: {e}") from e

    def _import_regular_form(self, form_config: FormConfig) -> int:
        """Import from regular form with incremental updates."""
        # Load existing data
        existing_data, last_date = (
            self.cache_manager.get_existing_data(form_config.save_to)
            if form_config.save_to
            else (pl.DataFrame(), self.config.default_date)
        )

        if not form_config.refresh:
            return 0

        # Prepare parameters for API request
        params = {"date": int(last_date.timestamp())} if last_date else None

        # Prepare private key if provided
        private_key = None
        if form_config.private_key:
            private_key = self._import_private_key(form_config.private_key)

        # The deployed form's compiled XML types the submissions
        xml, contract = self._download_contract(form_config.form_id)

        # Get new data
        new_data_json = self._scto_client.download_form_data_json(
            form_id=form_config.form_id,
            params=params,
            private_key=private_key,
        )

        table = cast_wide(new_data_json, contract)
        new_data = typed_frame(table)
        new_count = len(new_data)

        # Combine data
        if not existing_data.is_empty():
            combined_data = pl.concat([existing_data, new_data], how="diagonal")
        else:
            combined_data = new_data

        combined_data = standardize_missing_values(combined_data)

        # Download media if requested
        if form_config.attachments and form_config.save_to:
            self._download_attachments(
                media_columns(contract, new_data.columns),
                new_data,
                form_config,
                private_key,
            )

        # Raw holds the earlier batches too: their columns stay in the schema.
        # Worked out before raw is saved, so a failure here leaves raw as it was.
        schema = table.schema
        if not existing_data.is_empty():
            earlier = load_form_definition(self.project_id, form_config.alias)
            schema = merged_schema(earlier and earlier[1], existing_data, schema)

        # Save to DuckDB
        duckdb_save_table(
            self.project_id, combined_data, alias=form_config.alias, db_name="raw"
        )
        # After raw, so a definition always describes data raw holds.
        _update_definitions_after_raw(
            lambda: save_form_definition(
                self.project_id,
                form_config.alias,
                form_config.form_id,
                contract.formdef_version,
                xml,
                schema.serialize().to_pybytes(),
            ),
            new_count,
        )

        return new_count

    def _download_attachments(
        self,
        media_fields: list[str],
        data: pl.DataFrame,
        form_config: FormConfig,
        private_key: str | None = None,
    ) -> None:
        """Download the attachments of the given media fields."""
        if media_fields:
            media_folder = Path(form_config.save_to).parent / "media"

            downloader = MediaDownloader(self._scto_client, self.config)
            downloader.download_media_files(
                media_fields, data, media_folder, private_key
            )


# --- Streamlit UI Components --- #


class SurveyCTOUI:
    """Streamlit UI components for SurveyCTO integration."""

    def __init__(self, project_id: str):
        self.project_id = project_id
        self.client = SurveyCTOClient(project_id)
        self.logger = logging.getLogger(__name__)

    def _get_logo_path(self) -> str:
        """Get path to SurveyCTO logo."""
        assets_dir = Path(__file__).parent.parent / "assets"
        image_path = assets_dir / "SurveyCTO-Logo-CMYK.png"
        return str(image_path)

    def _get_forms_info(self, credentials: ServerCredentials) -> dict[str, any]:
        """Get connection info for the current server."""
        connection_info = self.client.connect(
            credentials=credentials,
            validate_permissions=True,
        )
        return {
            "connected": connection_info["connected"],
            "forms_count": connection_info["forms_count"],
            "forms_list": connection_info["forms_list"],
        }

    def render_login_form(self, expected_server: str | None = None) -> None:
        """Render server login form.

        With ``expected_server``, the form signs in to that server only: the
        server name is filled in and fixed, and its widgets are keyed by the
        server so one page can show a form per server.
        """

        def key(field: str) -> str | None:
            return f"scto_login_{field}_{expected_server}" if expected_server else None

        with st.container(border=True):
            st.image(self._get_logo_path(), width=200)
            st.markdown("*Server Details:*")

            server = st.text_input(
                "Server name*",
                value=expected_server or "",
                disabled=expected_server is not None,
                help="e.g., 'myserver'",
                key=key("server"),
            )
            email = st.text_input(
                "Email address*",
                help="Your SurveyCTO account email",
                key=key("email"),
            )
            password = st.text_input("Password*", type="password", key=key("password"))

            st.markdown("**required*")

            if st.button(
                ":material/key_vertical: Connect & Save Credentials",
                type="primary",
                width="stretch",
                key=key("connect"),
            ):
                try:
                    credentials = ServerCredentials(
                        server=server, user=email, password=password
                    )
                    self.client.connect(credentials, validate_permissions=True)
                    store_scto_credentials(
                        self.project_id,
                        username=email,
                        password=password,
                        server=server,
                        type="scto_login",
                    )
                except Exception as e:
                    # UI boundary: surface the failure without crashing the
                    # page, but keep the traceback in the logs.
                    self.logger.exception("SurveyCTO connection failed")
                    st.error(f"Connection failed: {e}")

    def _validate_private_key_text(self, private_key_text: str) -> bool:
        """Validate the private key text format."""
        if (
            not private_key_text
            or private_key_text is None
            or not isinstance(private_key_text, str)
        ):
            raise ValidationError("Private key text cannot be empty")

        startswith_p = "-----BEGIN RSA PRIVATE KEY-----"
        endswith_p = "-----END RSA PRIVATE KEY-----"

        # Check for PEM format
        if not private_key_text.startswith(
            startswith_p
        ) or not private_key_text.endswith(endswith_p):
            raise ValidationError(
                f"Private key must start with '{startswith_p}' and end with '{endswith_p}'"
            )

        return True

    def render_form_config(
        self, edit_mode: bool = False, defaults: dict | None = None
    ) -> None:
        """Render form configuration interface with form selection."""
        defaults = defaults or {}

        with st.container(border=True):
            self._render_logo()

            # Get and validate credentials
            credentials = self._get_server_credentials(edit_mode)
            if not credentials:
                return

            # Get form selection
            form_data = self._render_form_selection(credentials, defaults)
            if not form_data:
                return

            # Render form configuration fields
            config_data = self._render_config_fields(form_data, defaults, edit_mode)
            if config_data is None:
                return

            # Handle form submission
            self._handle_form_submission(edit_mode, credentials, form_data, config_data)

    def _render_logo(self) -> None:
        """Render logo or header."""
        logo_path = self._get_logo_path()
        if logo_path and Path(logo_path).exists():
            st.image(logo_path, width=200)
        else:
            st.markdown("### SurveyCTO Form Configuration")

    def _get_server_credentials(
        self, edit_mode: bool = False
    ) -> ServerCredentials | None:
        """Get and validate server credentials."""
        login_credentials = list_stored_credentials(self.project_id).get(
            "credentials", {}
        )
        if not login_credentials:
            st.warning(
                "No SurveyCTO servers configured. Please connect to a server using the credential manager."
            )
            return None

        select_cred = st.selectbox(
            "Select Server Credentials*",
            options=list(login_credentials.keys()),
            index=None,
            help="Select the server credentials to use for this form",
            key=f"scto_select_cred{edit_mode}",
        )

        try:
            server = login_credentials[select_cred]["server"]
            user = login_credentials[select_cred]["username"]
            scto_cred = retrieve_scto_credentials(
                self.project_id, type="scto_login", server=server
            )
            password = (
                scto_cred.get("credentials", {}).get("password", "")
                if scto_cred
                else ""
            )

            credentials = ServerCredentials(server=server, user=user, password=password)

            # Validate credentials
            try:
                self.client.connect(credentials, validate_permissions=False)
            except ConnectionError as e:
                st.error(f"Connection failed: {e}")
                return None

            return credentials  # noqa: TRY300

        except KeyError:
            st.info("Select SurveyCTO server credentials to proceed.")
            return None

    def _render_form_selection(
        self, credentials: ServerCredentials, defaults: dict
    ) -> dict | None:
        """Render form selection dropdown and return form data."""
        forms_info = self._get_forms_info(credentials)

        form_options = [f"{form[0]} ({form[1]})" for form in forms_info["forms_list"]]
        form_ids_only = [form[0] for form in forms_info["forms_list"]]

        default_index = self._get_default_form_index(defaults, form_ids_only)

        selected_form = st.selectbox(
            "Select Form ID*",
            options=form_options,
            index=default_index,
            help="Select a form from the available forms on the server",
        )

        if not selected_form:
            return None

        return self._parse_selected_form(selected_form, form_options, forms_info)

    def _get_default_form_index(
        self, defaults: dict, form_ids_only: list
    ) -> int | None:
        """Get default index for form selection."""
        if defaults and defaults.get("form_id", "") in form_ids_only:
            return form_ids_only.index(defaults.get("form_id", ""))
        return None

    def _parse_selected_form(
        self, selected_form: str, form_options: list, forms_info: dict
    ) -> dict:
        """Parse selected form and return form data."""
        selected_form_split = re.match(r"^(\S+) \((.*)\)$", selected_form)
        form_id = selected_form_split.group(1) if selected_form_split else selected_form
        form_title = selected_form_split.group(2) if selected_form_split else "No title"

        form_index = form_options.index(selected_form)
        encrypted = (
            forms_info["forms_list"][form_index][2]
            if len(forms_info["forms_list"]) > form_index
            else False
        )

        with st.expander("📋 Form Details", expanded=False):
            st.write(f"**Form ID:** {form_id}")
            st.write(f"**Title:** {form_title}")
            st.write(f"**Encrypted:** {'Yes' if encrypted else 'No'}")

        return {
            "form_id": form_id,
            "form_title": form_title,
            "encrypted": encrypted,
        }

    def _render_config_fields(
        self, form_data: dict, defaults: dict, edit_mode: bool
    ) -> dict | None:
        """Render configuration fields and return values."""
        alias = self._render_alias_field(form_data, defaults, edit_mode)

        private_key_file = self._render_private_key_field(
            form_data["encrypted"], defaults, edit_mode
        )
        if private_key_file is None:
            return None

        save_file = self._render_save_file_field(defaults)
        if save_file is None:
            return None

        attachments = st.checkbox(
            "Download attachments",
            value=defaults.get("attachments", False),
            disabled=False,
            help="Download media files (images, audio, etc.)",
        )

        st.markdown("**required*")

        return {
            "alias": alias,
            "private_key_file": private_key_file,
            "save_file": save_file,
            "attachments": attachments,
        }

    def _render_alias_field(
        self, form_data: dict, defaults: dict, edit_mode: bool
    ) -> str:
        """Render alias input field."""
        return st.text_input(
            "Alias*",
            help=f"Unique name for this form. {NAME_RULE_HELP}",
            value=defaults.get("alias", suggest_name(form_data["form_title"])),
            key=f"surveyctoui_alias{edit_mode}",
            disabled=edit_mode,
            # A stored alias may predate the limit; it can't be edited anyway.
            max_chars=None if edit_mode else NAME_MAX_LENGTH,
        )

    def _render_private_key_field(
        self, encrypted: bool, defaults: dict, edit_mode: bool
    ) -> str | None:
        """Render and validate private key field."""
        private_key_file = st.text_input(
            "File path for Private Key",
            value=defaults.get("private_key", ""),
            disabled=not encrypted,
            key=f"surveyctoui_private_key{edit_mode}",
            help="Enter encryption key if the form is encrypted (optional) eg. C/Users/documents/Surevy_PRIVATEKEY.pem",
        )

        if not encrypted:
            return ""

        if not private_key_file:
            st.warning(
                "Encryption key is required for encrypted forms. Only published fields will be downloaded."
            )
            return ""

        if not self._validate_private_key_path(private_key_file):
            return None

        return private_key_file

    def _validate_private_key_path(self, private_key_file: str) -> bool:
        """Validate private key file path."""
        if not os.path.exists(str(private_key_file)):
            st.error("Encryption key must be a valid file path to a key file.")
            return False

        if not private_key_file.endswith(".pem"):
            st.error("Encryption key file must have a .pem extension.")
            return False

        return True

    def _render_save_file_field(self, defaults: dict) -> str | None:
        """Render and validate save file field."""
        save_file = st.text_input(
            "File path to save data",
            value=defaults.get("save_to", ""),
            disabled=False,
            help="File path to save the data (e.g., C:/Users/documents/data/survey.csv)",
        )

        if save_file and os.path.exists(str(save_file)):
            save_path = Path(str(save_file)).parent
            if not save_path.exists():
                st.error(
                    f"Save directory '{save_path}' does not exist. Please create it first."
                )
                return None

        return save_file

    def _handle_form_submission(
        self,
        edit_mode: bool,
        credentials: ServerCredentials,
        form_data: dict,
        config_data: dict,
    ) -> None:
        """Handle form submission button click."""
        if not st.button(
            "Add Form" if not edit_mode else "Update Form",
            type="primary",
            width="stretch",
        ):
            return

        if not config_data["alias"]:
            st.error("Please enter an alias for the form.")
            return

        if not form_data["form_id"]:
            st.error("Please select or enter a form ID.")
            return

        try:
            form_config = FormConfig.model_validate(
                {
                    "alias": config_data["alias"],
                    "form_id": form_data["form_id"],
                    "server": credentials.server,
                    "username": credentials.user,
                    "private_key": str(config_data["private_key_file"]) or None,
                    "save_to": str(config_data["save_file"]) or None,
                    "attachments": config_data["attachments"],
                },
                # The alias can't be edited, so a stored one is kept as is.
                context=STORED_NAME if edit_mode else None,
            )
        except PydanticValidationError as e:
            st.error(validation_message(e))
            return

        try:
            if edit_mode:
                self._update_form_on_project(form_config)
                st.success("Form updated successfully")
            else:
                self._add_form_to_project(form_config)
                st.success("Form added successfully")
        except Exception as e:
            # UI boundary: surface the failure without crashing the page.
            self.logger.exception(
                "Failed to %s form %s",
                "update" if edit_mode else "add",
                form_config.alias,
            )
            st.error(f"Failed to {'update' if edit_mode else 'add'} form: {e}")
        else:
            # Outside the try block: st.rerun() raises a Streamlit
            # control-flow exception that must not be caught above.
            st.rerun()

    def _get_form_options(self, server: str) -> list[tuple[str, str]] | None:
        """
        Get list of available forms for the selected server.

        Returns
        -------
            List of tuples (form_id, form_title) or None if connection failed
        """
        try:
            with st.spinner(f"Loading forms from {server}..."):
                # Get list of forms with metadata
                forms = self.client._scto_client.list_forms()

                form_options = []
                for form in forms:
                    try:
                        form_id = form.get("id", "unknown")
                        title = form.get("title", "Title unavailable")
                        form_options.append((form_id, title))

                    except (AttributeError, TypeError) as e:
                        # If we can't get the title, just use the form ID
                        self.logger.warning(f"Could not get title for form {form}: {e}")
                        form_options.append((str(form), "Title unavailable"))

                # Sort by form ID for consistency
                form_options.sort(key=lambda x: x[0])
                return form_options

        except SurveyCTOAPIError as e:
            self.logger.exception(f"Failed to load forms for server {server}")
            st.error(f"Failed to load forms: {e}")
            return None

    def _extract_form_title(self, form_def: dict, form_id: str) -> str:
        """
        Extract form title from form definition.

        Args:
            form_def: Form definition dictionary from SurveyCTO
            form_id: Form ID as fallback

        Returns
        -------
            Form title or form_id if title not found
        """
        try:
            # Try settings first
            title = self._extract_title_from_settings(form_def)
            if title:
                return title

            # Try survey sheet as fallback
            title = self._extract_title_from_fields(form_def)
            if title:
                return title

            return form_id  # noqa: TRY300

        except (KeyError, IndexError, TypeError, AttributeError) as e:
            self.logger.warning(f"Error extracting title for form {form_id}: {e}")
            return form_id

    def _extract_title_from_settings(self, form_def: dict) -> str | None:
        """Extract title from form settings."""
        if "settings" not in form_def:
            return None

        settings = form_def["settings"]
        if not isinstance(settings, list) or len(settings) <= 1:
            return None

        headers = settings[0]
        data = settings[1]

        return self._find_title_in_headers(headers, data)

    def _find_title_in_headers(self, headers: list, data: list) -> str | None:
        """Find title value from headers and data rows."""
        title_fields = ["form_title", "title", "form_name", "name"]

        for field in title_fields:
            if field in headers:
                index = headers.index(field)
                if index < len(data) and data[index]:
                    return str(data[index])

        return None

    def _extract_title_from_fields(self, form_def: dict) -> str | None:
        """Extract title from survey fields (fieldsRowsAndColumns)."""
        if "fieldsRowsAndColumns" not in form_def:
            return None

        fields = form_def["fieldsRowsAndColumns"]
        if len(fields) <= 1:
            return None

        # Look for a title field in the first few rows
        for i in range(1, min(5, len(fields))):
            row = fields[i]
            if len(row) > 1 and "title" in str(row).lower():
                # This is a heuristic - might need adjustment
                continue

        return None

    def _add_form_to_project(self, form_config: FormConfig) -> None:
        """Add form configuration to project."""
        # Check for duplicate alias
        import_log = duckdb_get_table(
            self.project_id, alias="import_log", db_name="logs"
        )
        # Aliases sharing a storage ID would share one DuckDB table
        clash = alias_clash(form_config.alias, import_log.get_column("alias").to_list())
        if clash:
            raise ValidationError(clash)

        # Add to import log
        new_entry = {
            "refresh": True,
            "load": True,
            "source": "SurveyCTO",
            "alias": form_config.alias,
            "filename": "",
            "sheet_name": "",
            "server": form_config.server,
            "username": form_config.username or "",
            "form_id": form_config.form_id,
            "private_key": form_config.private_key or "",
            "save_to": form_config.save_to or "",
            "attachments": form_config.attachments,
        }

        updated_log = pl.concat([import_log, pl.DataFrame([new_entry])], how="diagonal")
        duckdb_save_table(
            self.project_id, updated_log, alias="import_log", db_name="logs"
        )

    def _update_form_on_project(self, form_config: FormConfig) -> None:
        """Update existing form configuration in project."""
        import_log = duckdb_get_table(
            self.project_id, alias="import_log", db_name="logs"
        )

        # Find existing entry
        existing_entry = import_log.filter(pl.col("alias") == form_config.alias)
        if existing_entry.is_empty():
            raise ValidationError(f"Alias '{form_config.alias}' does not exist")

        # Update entry
        updated_entry = {
            "refresh": True,
            "load": True,
            "source": "SurveyCTO",
            "alias": form_config.alias,
            "filename": "",
            "sheet_name": "",
            "server": form_config.server,
            "form_id": form_config.form_id,
            "private_key": form_config.private_key,
            "save_to": form_config.save_to,
            "attachments": form_config.attachments,
        }

        updated_log = import_log.with_columns(
            [
                pl.when(pl.col("alias") == form_config.alias)
                .then(pl.lit(value))
                .otherwise(pl.col(column))
                .alias(column)
                for column, value in updated_entry.items()
            ]
        )

        duckdb_save_table(
            self.project_id, updated_log, alias="import_log", db_name="logs"
        )


# --- Main Functions --- #


def download_forms(project_id: str, form_configs: list[FormConfig]) -> None:
    """Download data for multiple forms with progress tracking."""
    if not form_configs:
        st.warning("No forms selected for download")
        return

    client = SurveyCTOClient(project_id)
    progress_bar = st.progress(0, text="Downloading from SurveyCTO...")

    success_count = 0
    failed_count = 0
    for i, form_config in enumerate(form_configs):
        try:
            new_count = client.import_data(form_config)
            st.write(
                f"{i + 1}/{len(form_configs)}: Downloaded {new_count} new records for {form_config.alias}"
            )
            success_count += 1
        except Exception as e:
            # UI boundary: one failed form must not abort the batch, but the
            # traceback has to land in the logs.
            logger.exception("Failed to download form %s", form_config.alias)
            st.error(f"Failed to download {form_config.alias}: {e}")
            failed_count += 1
        finally:
            progress_bar.progress(
                (i + 1) / len(form_configs),
                text=f"Progress: {i + 1}/{len(form_configs)}",
            )

    if success_count > 0:
        st.success(f"Successfully downloaded {success_count} forms")
    if failed_count > 0:
        st.error(f"Failed to download {failed_count} forms")
