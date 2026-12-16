"""Check that a private key decrypts a SurveyCTO form, before importing it.

SurveyCTO does not reject a wrong key: it answers 200 with no submissions at
all. Without a key it returns every submission with the encrypted fields
blank. So a key decrypts a form when, for some recent window of submissions,
the keyed download has a value in at least one non-publishable field. When
the keyed download is empty but the same window downloaded without a key is
not, the key is wrong. Keyed rows whose encrypted fields are all blank show
the key was accepted but prove nothing, so the window widens. A key nothing
could prove either way is untested. See the probe results on issue #513.
"""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from datasure.connectors.scto import SurveyCTOConfig
from datasure.surveycto.xml_contract import FormContract, parse_contract

# Windows tried in turn, newest first, so the test downloads as little as it
# can. None is every submission, from the same lower bound the import uses:
# SurveyCTO throttles only `date=0` full pulls.
KEY_CHECK_WINDOWS: tuple[timedelta | None, ...] = (
    timedelta(days=7),
    timedelta(days=30),
    timedelta(days=90),
    timedelta(days=365),
    None,
)


class KeyCheck(StrEnum):
    """What testing a private key against a form found."""

    DECRYPTS = "decrypts"
    WRONG_KEY = "wrong_key"
    UNTESTED = "untested"


class _FormDataClient(Protocol):
    def download_form_xml(self, form_id: str) -> bytes: ...

    def download_form_data_json(
        self,
        form_id: str,
        params: dict[str, Any] | None = None,
        private_key: bytes | str | None = None,
    ) -> Any: ...


def _has_value(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def has_decrypted_values(rows: list[dict], contract: FormContract) -> bool:
    """Whether any row has a value in a field SurveyCTO encrypts."""
    encrypted_columns = set()
    for column in {column for row in rows for column in row}:
        mapped = contract.map_column(column)
        if (
            mapped["kind"] == "matched"
            and not contract.nodes[mapped["node_path"]].publishable
        ):
            encrypted_columns.add(column)
    return any(_has_value(row.get(c)) for row in rows for c in encrypted_columns)


def check_private_key(
    client: _FormDataClient,
    form_id: str,
    private_key: str,
    now: datetime | None = None,
) -> KeyCheck:
    """Test a private key on the form's most recent submissions.

    Raises
    ------
    SurveyCTOAPIError
        When the form or its submissions can't be downloaded.
    """
    contract = parse_contract(client.download_form_xml(form_id))
    now = now or datetime.now(UTC)
    for window in KEY_CHECK_WINDOWS:
        since = now - window if window else SurveyCTOConfig().default_date
        params = {"date": int(since.timestamp())}
        rows = client.download_form_data_json(
            form_id, params=params, private_key=private_key
        )
        if rows:
            if has_decrypted_values(rows, contract):
                return KeyCheck.DECRYPTS
            continue
        if client.download_form_data_json(form_id, params=params):
            return KeyCheck.WRONG_KEY
    return KeyCheck.UNTESTED
