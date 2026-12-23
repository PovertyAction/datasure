"""Connect a project to SurveyCTO and add a form to it (no page needed).

Used by the ``datasure connection`` and ``datasure dataset`` commands. The
work is the app's own: the same sign-in store, dataset list and import.
"""

import difflib
from pathlib import Path

from pydantic import ValidationError

from datasure.connectors.scto import (
    FormConfig,
    FormDefinitionNotSavedError,
    ServerCredentials,
    SurveyCTOClient,
    list_saved_server_forms,
)
from datasure.models.schemas import ImportSourceEntry
from datasure.utils import project_config
from datasure.utils.import_log import (
    DatasetExistsError,
    alias_clash_message,
    record_load,
    remove_dataset,
    save_surveycto_dataset,
)
from datasure.utils.names import validation_message
from datasure.utils.projects import ProjectError, hold_project
from datasure.utils.scto_api import (
    SurveyCTOAPIClient,
    SurveyCTOAPIConfig,
    SurveyCTOAPIError,
)
from datasure.utils.secure_credentials import (
    delete_stored_credentials,
    keyring_backend_problem,
    list_stored_credentials,
    store_scto_credentials,
)


def connections(project_id: str) -> dict[str, str]:
    """Return the username saved for each SurveyCTO server."""
    saved = list_stored_credentials(project_id).get("credentials", {}).values()
    return {c["server"]: c["username"] for c in saved}


def check_new_connection(project_id: str, server: str, username: str) -> None:
    """Raise if the connection can't be added, before a password is asked for."""
    if server in connections(project_id):
        raise ProjectError(
            f"This project is already connected to '{server}' as "
            f"{connections(project_id)[server]}. To change the account or "
            "password, remove the connection first: datasure connection remove "
            f'{server} -p "NAME" --yes'
        )
    if problem := keyring_backend_problem():
        raise ProjectError(f"The password can't be saved safely here. {problem}")
    _credentials(server, username, "not asked for yet")


def _credentials(server: str, username: str, password: str) -> ServerCredentials:
    try:
        return ServerCredentials(server=server, user=username, password=password)
    except ValidationError as e:
        # Not the error's own text: it can quote the password
        wrong = {error["loc"][0] for error in e.errors()}
        if "server" in wrong:
            raise ProjectError(
                f"'{server}' isn't a server name. For https://myserver.surveycto.com "
                "it is: myserver"
            ) from None
        raise ProjectError(
            f"'{username}' isn't a SurveyCTO account's email address."
        ) from None


def _server_problem(error: SurveyCTOAPIError, server: str) -> ProjectError:
    """Say what to do about a failed request to a server."""
    reasons = {
        401: "SurveyCTO didn't accept this username and password.",
        403: "This account isn't allowed to see the server's forms.",
        404: "There is no such server. Check its name.",
    }
    reason = reasons.get(error.status_code, str(error))
    return ProjectError(f"Couldn't connect to '{server}'. {reason}")


def add_connection(project_id: str, server: str, username: str, password: str) -> int:
    """Sign in to a server and save the sign-in; return its number of forms."""
    credentials = _credentials(server, username, password)
    config = SurveyCTOAPIConfig(server, credentials.user, credentials.password)
    try:
        with SurveyCTOAPIClient(config) as client:
            forms = client.list_forms()
    except SurveyCTOAPIError as e:
        raise _server_problem(e, server) from e
    with hold_project(project_id):
        check_new_connection(project_id, server, username)
        saved = store_scto_credentials(project_id, username, password, server)
    if not saved["success"]:
        raise ProjectError(saved["error"])
    return len(forms)


def choose_connection(project_id: str, server: str | None) -> tuple[str, str]:
    """Return ``(server, username)``; the server may be left out if there is one."""
    saved = connections(project_id)
    if not saved:
        raise ProjectError(
            "This project isn't connected to SurveyCTO yet. Connect it first: "
            "datasure connection add SERVER --username EMAIL"
        )
    if server is None and len(saved) == 1:
        server = next(iter(saved))
    if server not in saved:
        have = ", ".join(sorted(saved))
        raise ProjectError(
            f"This project isn't connected to '{server}'. It is connected to: {have}."
            if server
            else f"This project has several servers. Add --server with one of: {have}."
        )
    return server, saved[server]


def remove_connection(project_id: str, server: str) -> None:
    """Forget a server's sign-in, in the project and in the keyring."""
    with hold_project(project_id):
        choose_connection(project_id, server)
        removed = delete_stored_credentials(project_id, server)
    if not removed["success"]:
        raise ProjectError(removed["error"])


def list_forms(project_id: str, server: str, username: str) -> list[dict]:
    """List a connected server's forms, by ID."""
    try:
        forms = list_saved_server_forms(project_id, server, username)
    except SurveyCTOAPIError as e:
        raise _server_problem(e, server) from e
    return [
        {"form_id": form_id, "title": title, "encrypted": encrypted}
        for form_id, title, encrypted in sorted(forms)
    ]


def _find_form(forms: list[dict], form_id: str, server: str) -> dict:
    for form in forms:
        if form["form_id"] == form_id:
            return form
    close = difflib.get_close_matches(form_id, [f["form_id"] for f in forms], n=3)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    raise ProjectError(
        f"There is no form '{form_id}' on '{server}'.{hint} To see them all: "
        f"datasure connection list-forms --server {server}"
    )


def _check_key(
    project_id: str, config: FormConfig, encrypted: bool, key: str | None
) -> str | None:
    """Test the private key on the form; return a warning if it couldn't be."""
    if not encrypted:
        if key:
            raise ProjectError(
                f"'{config.form_id}' isn't encrypted, so leave out --private-key."
            )
        return None
    if key is None:
        raise ProjectError(
            f"'{config.form_id}' is encrypted. Add its private key file "
            "(.pem) with --private-key FILE."
        )
    if not Path(key).is_file():
        raise ProjectError(f"There is no file {key}.")
    dataset = ImportSourceEntry(
        alias=config.alias,
        source="SurveyCTO",
        server=config.server,
        form_id=config.form_id,
        encrypted=True,
    )
    result = project_config.ConfigApplyResult()
    setups = {config.alias: project_config.DatasetSetup(private_key=key)}
    project_config._check_keys(project_id, [dataset], setups, result)
    if result.key_failures:
        raise ProjectError(result.key_failures[0].reason)
    if result.key_notes:
        return "The form has no submissions yet, so its private key couldn't be tested."
    return None


def add_form(
    project_id: str,
    form_id: str,
    server: str | None,
    alias: str | None,
    private_key: str | None,
    dry_run: bool,
) -> dict:
    """Add a form as a dataset and load its data, or change nothing."""
    server, username = choose_connection(project_id, server)
    try:
        config = FormConfig(
            alias=alias or form_id,
            form_id=form_id,
            server=server,
            username=username,
            private_key=private_key,
        )
    except ValidationError as e:
        raise ProjectError(
            f"{validation_message(e)}. Choose a name with --alias."
        ) from e
    if clash := alias_clash_message(project_id, config.alias):
        raise ProjectError(clash)
    form = _find_form(list_forms(project_id, server, username), form_id, server)
    warning = _check_key(project_id, config, form["encrypted"], private_key)
    rows = None
    if not dry_run:
        rows, problem = _load_new_form(project_id, config)
        warning = problem or warning
    return {
        "dataset": config.alias,
        "server": server,
        **form,
        "added": not dry_run,
        "rows": rows,
        "warning": warning,
    }


def _load_new_form(project_id: str, config: FormConfig) -> tuple[int, str | None]:
    with hold_project(project_id):
        # Listed before the download, so nobody else can take the name meanwhile
        try:
            save_surveycto_dataset(project_id, config)
        except DatasetExistsError as e:
            raise ProjectError(str(e)) from e
        problem = None
        try:
            rows = SurveyCTOClient(project_id).import_data(config)
        except FormDefinitionNotSavedError as e:
            rows, problem = e.new_rows, str(e)  # the data itself was saved
        except BaseException as e:  # Ctrl+C too: a failed add leaves nothing
            remove_dataset(project_id, config.alias)
            if not isinstance(e, Exception):
                raise
            raise ProjectError(
                f"'{config.form_id}' was not added, because its data couldn't be "
                f"loaded: {e}"
            ) from e
        record_load(project_id, config.alias)
    return rows, problem
