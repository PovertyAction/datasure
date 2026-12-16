"""Probe SurveyCTO with an encrypted form: right key, wrong key and no key.

Issue #513 needs this before the configuration setup can test a private key: it
is not known whether a wrong key gives an HTTP error or a 200 response with the
encrypted fields blank.

The script downloads one encrypted form three times and prints, for each try,
only:

- the HTTP status code,
- the error text with quoted strings, numbers and long tokens masked,
- counts of rows, encrypted (non-publishable) columns, and how many encrypted
  cells came back blank.

It never prints submission values, column names or the key. Run it locally
with your own credentials and paste the output on issue #513:

    uv run python scripts/probe_scto_wrong_key.py SRV FORM --key k.pem --wrong-key w.pem

``k.pem`` is the form's private key. ``w.pem`` is any other RSA private key in
SurveyCTO's PKCS#1 format (``BEGIN RSA PRIVATE KEY``), for example one made
with ``openssl genrsa -traditional -out w.pem 2048``. On Windows, Git ships
openssl at ``C:/Program Files/Git/usr/bin/openssl.exe``. The password is
asked for at the prompt and is not saved.
"""

import argparse
import getpass
import logging
import re
import sys
import time
from pathlib import Path

from datasure.surveycto.xml_contract import parse_contract
from datasure.utils.scto_api import (
    SurveyCTOAPIClient,
    SurveyCTOAPIConfig,
    SurveyCTOAPIError,
)

# Longest error text kept after masking.
_MAX_ERROR = 300


def _mask(text: str) -> str:
    """Mask anything in an error message that could carry data."""
    text = re.sub(r"\S+@\S+", "<email>", text)
    text = re.sub(r"\"[^\"]*\"|'[^']*'", "<str>", text)
    text = re.sub(r"[A-Za-z0-9+/=_-]{24,}", "<token>", text)
    text = re.sub(r"\d+", "<n>", text)
    return " ".join(text.split())[:_MAX_ERROR]


def _server_message(error: SurveyCTOAPIError) -> dict:
    """SurveyCTO's own JSON error: its keys and its message, long tokens masked.

    The message explains the request (a missing parameter, a bad key), not the
    submissions, so it is kept; emails and long tokens are still masked.
    """
    response = getattr(error.__cause__, "response", None)
    if response is None:
        return {}
    try:
        body = response.json()
    except ValueError:
        return {"server_body": "not JSON"}
    inner = body.get("error", body) if isinstance(body, dict) else {}
    if not isinstance(inner, dict):
        return {"server_body_type": type(inner).__name__}
    out = {"server_error_keys": sorted(inner)}
    for field in ("code", "message"):
        if isinstance(inner.get(field), (str, int)):
            text = str(inner[field])
            text = re.sub(r"\S+@\S+", "<email>", text)
            text = re.sub(r"[A-Za-z0-9+/=_-]{24,}", "<token>", text)
            out[f"server_{field}"] = text[:_MAX_ERROR]
    return out


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _summarise(rows: list[dict], contract) -> dict:
    """Count encrypted and publishable cells without reading their values out."""
    columns = sorted({col for row in rows for col in row})
    encrypted_cols, publishable_cols = [], []
    for col in columns:
        mapped = contract.map_column(col)
        if mapped["kind"] != "matched":
            continue
        node = contract.nodes[mapped["node_path"]]
        (publishable_cols if node.publishable else encrypted_cols).append(col)

    def blanks(cols: list[str]) -> tuple[int, int, int]:
        cells = len(rows) * len(cols)
        blank_cells = sum(_blank(row.get(c)) for row in rows for c in cols)
        all_blank_cols = sum(all(_blank(row.get(c)) for row in rows) for c in cols)
        return cells, blank_cells, all_blank_cols

    enc_cells, enc_blank, enc_all_blank = blanks(encrypted_cols)
    pub_cells, pub_blank, _ = blanks(publishable_cols)
    with_any_encrypted_value = sum(
        any(not _blank(row.get(c)) for c in encrypted_cols) for row in rows
    )
    return {
        "rows": len(rows),
        "columns": len(columns),
        "encrypted_columns_present": len(encrypted_cols),
        "encrypted_cells": enc_cells,
        "encrypted_cells_blank": enc_blank,
        "encrypted_columns_blank_in_every_row": enc_all_blank,
        "rows_with_any_encrypted_value": with_any_encrypted_value,
        "publishable_columns_present": len(publishable_cols),
        "publishable_cells_blank": f"{pub_blank}/{pub_cells}",
    }


# SurveyCTO allows one full pull of a form every few minutes and answers 417
# with "Please wait for N seconds" until then. It serves one API request at a
# time and answers 409 while another is still running.
_RATE_LIMITED = 417
_BUSY = 409
_BUSY_WAIT = 60
_WAIT = re.compile(r"wait for (\d+) seconds")


def _download(client: SurveyCTOAPIClient, form_id: str, key: str | None, since: int):
    """Download submissions since ``since``, waiting out SurveyCTO's limits."""
    params = {"date": since}
    for attempt in range(4):
        try:
            return client.download_form_data_json(
                form_id, params=params, private_key=key
            )
        except SurveyCTOAPIError as e:
            if attempt == 3:
                raise
            wait = _WAIT.search(_server_message(e).get("server_message", ""))
            if e.status_code == _RATE_LIMITED and wait is not None:
                seconds = int(wait.group(1)) + 5
            elif e.status_code == _BUSY:
                seconds = _BUSY_WAIT
            else:
                raise
            print(f"  (HTTP {e.status_code}: waiting {seconds}s)", flush=True)
            time.sleep(seconds)
    raise AssertionError("unreachable")


# Windows tried, in days, to find recent submissions; 0 is every submission.
_WINDOWS = (7, 30, 90, 180, 365, 730, 0)


def _since(days: int) -> int:
    return int(time.time()) - days * 86400 if days else 0


def _find_window(client: SurveyCTOAPIClient, form_id: str) -> int:
    """Return the smallest window with submissions, trying with no key.

    Prints only each window and its row count.
    """
    for days in _WINDOWS:
        rows = _download(client, form_id, None, _since(days))
        count = len(rows) if isinstance(rows, list) else 0
        print(f"window_days: {days} rows: {count}", flush=True)
        if count:
            return days
    return 0


def _try(client, form_id: str, key: str | None, contract, since: int) -> dict:
    started = time.monotonic()
    try:
        data = _download(client, form_id, key, since)
    except SurveyCTOAPIError as e:
        return {
            "outcome": "error",
            "seconds": round(time.monotonic() - started),
            "status": e.status_code,
            "error": _mask(str(e)),
            **_server_message(e),
        }
    if not isinstance(data, list):
        return {
            "outcome": "200, not a list",
            "seconds": round(time.monotonic() - started),
            "status": 200,
            "type": type(data).__name__,
            "keys": len(data) if isinstance(data, dict) else None,
        }
    return {
        "outcome": "ok",
        "seconds": round(time.monotonic() - started),
        "status": 200,
        **_summarise(data, contract),
    }


def main() -> int:
    """Run the three downloads and print the masked results."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("server", help="SurveyCTO server name, without .surveycto.com")
    parser.add_argument("form_id", help="ID of an encrypted form on that server")
    parser.add_argument(
        "--key", type=Path, help="The right key (not needed with --skip-right-key)"
    )
    parser.add_argument("--wrong-key", type=Path, required=True, help="Another key")
    parser.add_argument("--username", help="Asked for when left out")
    parser.add_argument(
        "--skip-right-key", action="store_true", help="Try only the wrong and no key"
    )
    parser.add_argument(
        "--since-days",
        type=int,
        help=(
            "Download submissions from the last N days (0 for all). Left out, "
            "the smallest window with submissions is found by itself"
        ),
    )
    parser.add_argument(
        "--timeout", type=int, default=900, help="Seconds to wait for each download"
    )
    args = parser.parse_args()
    # The client logs the server's raw reply on errors; keep it off the screen.
    logging.disable(logging.CRITICAL)

    if not args.skip_right_key and args.key is None:
        parser.error("--key is required unless --skip-right-key is given")
    key_paths = [args.wrong_key] if args.skip_right_key else [args.key, args.wrong_key]
    for key_path in key_paths:
        if not key_path.is_file():
            print(f"No key file at {key_path}", file=sys.stderr)
            return 2

    username = args.username or input("SurveyCTO username: ")
    password = getpass.getpass("SurveyCTO password: ")
    config = SurveyCTOAPIConfig(
        server_name=args.server,
        username=username,
        password=password,
        timeout=args.timeout,
    )

    with SurveyCTOAPIClient(config) as client:
        try:
            xml = client.download_form_xml(args.form_id)
        except SurveyCTOAPIError as e:
            print(
                f"Could not download form {args.form_id!r} from server "
                f"{args.server!r} (HTTP {e.status_code}). Check the server name, "
                "form ID and credentials.",
                file=sys.stderr,
            )
            return 1
        contract = parse_contract(xml)
        print(f"form_encrypted_per_xml: {contract.encrypted}")
        print(
            "non_publishable_fields_in_form: "
            f"{sum(n.is_leaf and not n.publishable for n in contract.nodes.values())}"
        )
        # Sent as the app sends it: the file's text, stripped.
        tries = (
            {} if args.skip_right_key else {"right_key": args.key.read_text().strip()}
        )
        tries["wrong_key"] = args.wrong_key.read_text().strip()
        tries["no_key"] = None
        days = args.since_days
        if days is None:
            days = _find_window(client, args.form_id)
        since = _since(days)
        print(f"since_days: {days}")
        for name, key in tries.items():
            print(f"\n[{name}]")
            for field, value in _try(
                client, args.form_id, key, contract, since
            ).items():
                print(f"  {field}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
