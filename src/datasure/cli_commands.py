"""The ``datasure`` subcommands: their help, arguments and actions.

Every command calls the same functions as the app. ``COMMANDS`` is the single
list behind parsing, ``datasure help`` and ``datasure commands``; a command
without a description, an example or help on an option fails the tests.
"""

import argparse
import contextlib
import difflib
import getpass
import json
import logging
import os
import sys
import traceback
import webbrowser
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

import duckdb
from streamlit.logger import set_log_level

from datasure.utils import app_server, projects
from datasure.utils.cache_utils import get_cache_base_dir, get_cache_path
from datasure.utils.project_registry import file_lock
from datasure.utils.projects import ProjectError
from datasure.utils.report_fields import REPORT_CHECKS, REPORT_FIELDS

CURRENT_FILE = "cli.json"
ISSUES_URL = "https://github.com/PovertyAction/datasure/issues"
PROJECT_ENV = "DATASURE_PROJECT"

# One verb, one meaning, in every group. A command may only use a verb listed
# here; docs/CLI.md explains how to add one.
VERBS = {
    "list": "Show every item of a kind",
    "show": "Show one item in detail",
    "create": "Make a new, empty item; fails if it exists",
    "add": "Put something into a project; fails if it is already there",
    "edit": "Change an item that is already in a project",
    "remove": "Take something out of a project; never a whole project",
    "list-forms": "Show the forms on a SurveyCTO server",
    "use": "Remember which project later commands work on",
    "export": "Write to a file outside DataSure",
    "apply": "Set up a project from a file; tests it first, and needs --yes to change",
    "delete": "Remove a whole project; no other command may use this verb",
    "restore": "Undo a delete",
    "open": "Show a project in the app",
    "stop": "Stop the app",
    "commands": "Describe the commands themselves",
    "help": "Describe the commands themselves",
}

PAGES = {"import": "import_view", "prep": "prep_view"}

PURPOSE = """\
DataSure checks the quality of survey data. Run 'datasure' alone to start the
app in this terminal, or use a command below to work without it.

Start here:
  datasure project create "Baseline 2026" --use
  datasure open"""

OVERVIEW = """\
Choose the project a command works on, in this order:
  1. -p "NAME"             this command only
  2. DATASURE_PROJECT      this terminal only (environment variable)
  3. datasure project use  remembered for every terminal
With none of these set, the command stops and lists your projects.

More help:
  datasure help project create   one command in full
  datasure help checks           what each check of a report does and needs
  datasure commands --json       every command, for scripts and agents
  https://github.com/PovertyAction/datasure/issues   questions and problems

Exit codes: 0 done, 1 failed, 2 the command was typed wrong."""


class UsageError(ProjectError):
    """The command was incomplete; exits with 2 instead of 1."""


def alias_path(text: str) -> tuple[str, str]:
    """Parse ALIAS=PATH, for argparse; the path becomes absolute."""
    alias, equals, path = text.partition("=")
    if not (alias.strip() and equals and path.strip()):
        raise argparse.ArgumentTypeError(
            f"'{text}' should be ALIAS=PATH, for example survey=data.csv"
        )
    return alias.strip(), str(Path(path.strip()).resolve())


def port_number(text: str) -> int:
    """Parse a port, for argparse."""
    if not (text.isdecimal() and 1 <= int(text) <= 65535):
        raise argparse.ArgumentTypeError(f"'{text}' isn't a port (1 to 65535)")
    return int(text)


def whole_number(text: str) -> int:
    """Parse a target, for argparse."""
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"'{text}' isn't a whole number")
    return int(text)


def percent(text: str) -> int:
    """Parse a whole percentage, for argparse."""
    if not (text.isdecimal() and int(text) <= 100):
        raise argparse.ArgumentTypeError(f"'{text}' isn't a whole percent (0 to 100)")
    return int(text)


@dataclass(frozen=True)
class Arg:
    """One ``add_argument`` call."""

    flags: tuple[str, ...]
    options: dict


def _arg(*flags: str, **options) -> Arg:
    return Arg(flags, options)


@dataclass(frozen=True)
class Command:
    """One subcommand. ``run`` returns the data that ``--json`` prints."""

    path: tuple[str, ...]
    summary: str
    description: str
    examples: tuple[str, ...]
    effect: Literal["reads", "changes", "replaces", "deletes"]
    run: Callable[[argparse.Namespace], dict | list]
    show: Callable[[dict | list], str]
    args: tuple[Arg, ...] = field(default=())
    uses_project: bool = False


# --- Choosing the project --- #


def _read_current(path: Path) -> str | None:
    """Read the remembered project; the caller holds the file's lock."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())["project_id"]
    except (json.JSONDecodeError, KeyError) as e:
        raise ProjectError(
            f"The remembered project can't be read from {path}. "
            'Choose it again: datasure project use "NAME"'
        ) from e


def _current_project_id() -> str | None:
    path = get_cache_path(CURRENT_FILE)
    with file_lock(path):
        return _read_current(path)


def _set_current(project_id: str) -> None:
    path = get_cache_path(CURRENT_FILE)
    with file_lock(path):
        path.write_text(json.dumps({"project_id": project_id}))


def _clear_current(project_id: str) -> None:
    path = get_cache_path(CURRENT_FILE)
    # One lock for both, or a 'project use' in between would be erased
    with file_lock(path):
        if _read_current(path) == project_id:
            path.unlink()


def _env_project() -> str | None:
    """Return the project set for this terminal; set but empty is an error."""
    name = os.environ.get(PROJECT_ENV)
    if name is not None and not name.strip():
        raise UsageError(f"{PROJECT_ENV} is set but empty. Give it a name or unset it.")
    return name


def _env_note() -> str:
    """Warn that this terminal's variable beats the remembered project."""
    name = _env_project()
    if name is None:
        return ""
    return f"\nThis terminal uses '{name}' instead, because {PROJECT_ENV} is set."


def _selected_project(args: argparse.Namespace) -> tuple[str, dict]:
    """Return the project to work on, or stop when none was chosen."""
    explicit = args.command.effect in ("deletes", "replaces")
    if explicit and args.project is None:
        raise UsageError(
            "This command can delete or replace things, so it never uses the "
            'current project. Name it in the command itself: add -p "NAME".'
        )
    chosen = args.project or _env_project() or _current_project_id()
    if not chosen:
        names = sorted(
            i.get("name", pid) for pid, i in projects.load_projects().items()
        )
        have = f"Your projects: {', '.join(names)}." if names else "You have none yet."
        raise UsageError(
            f"No project chosen. {have} "
            'Add -p "NAME", or run: datasure project use "NAME"'
        )
    project_id, info = projects.find_project(chosen, exact=explicit)
    folder = get_cache_path(project_id)
    if not folder.exists():
        name = info.get("name", project_id)
        raise ProjectError(
            f"The folder of '{name}' is missing: {folder}. If a delete was "
            f'interrupted, undo it with: datasure project restore "{name}"'
        )
    return project_id, info


# --- Actions --- #


def _project_row(project_id: str, info: dict) -> dict:
    return {
        "name": info.get("name", project_id),
        "id": project_id,
        "created_at": info.get("created_at"),
        "last_used": info.get("last_used"),
        "folder": str(get_cache_path(project_id)),
    }


def _list(args: argparse.Namespace) -> list:
    if args.trash:
        return [
            {"name": r["name"], "id": r["id"], "trash_id": r["trash_id"]}
            for r in projects.list_trash()
        ]
    current = _current_project_id()
    rows = [
        _project_row(pid, info) | {"current": pid == current}
        for pid, info in projects.load_projects().items()
    ]
    return sorted(rows, key=lambda r: r["last_used"] or "", reverse=True)


def _show_list(rows: list) -> str:
    if not rows:
        return f"Nothing to list in {get_cache_base_dir()}"
    if "trash_id" in rows[0]:
        return _table(rows, ("name", "trash_id"))
    table = _table(
        [r | {"": "*" if r["current"] else ""} for r in rows],
        ("", "name", "id", "last_used"),
    )
    return f"{table}\n\n* = current project. {_env_note()}"


def _create(args: argparse.Namespace) -> dict:
    project_id = projects.create_project(args.name)
    if args.use:
        _set_current(project_id)
    return {
        "name": args.name,
        "id": project_id,
        "folder": str(get_cache_path(project_id)),
        "current": args.use,
    }


def _show_create(row: dict) -> str:
    created = f"Created project '{row['name']}' ({row['id']})."
    if row["current"]:
        return f"{created} It is now the current project.{_env_note()}"
    return f'{created}\nTo work on it: datasure project use "{row["name"]}"'


def _use(args: argparse.Namespace) -> dict:
    project_id, info = projects.find_project(args.name)
    _set_current(project_id)
    return _project_row(project_id, info) | {"overridden_by": _env_project()}


def _show_use(row: dict) -> str:
    return f"Current project: '{row['name']}' ({row['id']}).{_env_note()}"


def _show_project(args: argparse.Namespace) -> dict:
    from datasure.utils.config_utils import ConfigurationService
    from datasure.utils.duckdb_utils import duckdb_get_aliases

    project_id, info = _selected_project(args)
    return _project_row(project_id, info) | {
        "datasets": duckdb_get_aliases(project_id, to_load=False),
        "reports": ConfigurationService(project_id).get_page_names(),
    }


def _show_show(row: dict) -> str:
    lines = {
        k: ", ".join(v) or "none" if isinstance(v, list) else v for k, v in row.items()
    }
    width = max(map(len, lines))
    return "\n".join(f"{k.replace('_', ' '):<{width}}  {v}" for k, v in lines.items())


def _export(args: argparse.Namespace) -> dict:
    from datasure.utils.project_config import export_project_config

    project_id, info = _selected_project(args)
    name = info.get("name", project_id)
    default = (
        f"{name.lower().replace(' ', '_')}_datasure_config_{datetime.now():%Y%m%d}.json"
    )
    target = Path(args.output or default).resolve()
    exists = f"{target} already exists. Add --force to replace it."
    if target.exists() and not args.force:
        raise ProjectError(exists)
    bundle = export_project_config(
        project_id, name, include_record_level=args.with_corrections
    )
    try:
        if args.force:
            temp = target.with_name(f"{target.name}.tmp")
            temp.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
            os.replace(temp, target)  # the old file survives a failed write
        else:
            # "x" fails if the file appeared since the check above
            with open(target, "x", encoding="utf-8") as f:
                f.write(bundle.model_dump_json(indent=2))
    except FileExistsError as e:
        raise ProjectError(exists) from e
    return {
        "name": name,
        "id": project_id,
        "file": str(target),
        "record_level": args.with_corrections,
    }


def _show_export(row: dict) -> str:
    text = f"Exported '{row['name']}' to {row['file']}"
    if row["record_level"]:
        return (
            f"{text}\nIt includes corrections and backcheck decisions, which hold "
            "survey answers. Share it only with people allowed to see that data."
        )
    return (
        f"{text}\nCorrections and backcheck decisions are left out. Before you "
        "share it, check it for usernames and values typed into prep steps."
    )


def _apply(args: argparse.Namespace) -> dict:
    from datasure.utils import project_apply
    from datasure.utils.cache_utils import read_only_reason
    from datasure.utils.project_config import bundle_version_warning

    project_id, info = _selected_project(args)
    name = info.get("name", project_id)
    if reason := read_only_reason(project_id):
        raise ProjectError(f"'{name}' was not changed. {reason}")
    inputs = {}
    for option, pairs in (("--data", args.data), ("--key-file", args.key_file)):
        inputs[option] = dict(pairs or [])
        if len(inputs[option]) != len(pairs or []):
            raise UsageError(f"{option} was given twice for the same dataset.")
    file = Path(args.file).resolve()
    bundle = project_apply.read_setup_file(file)
    in_use = (
        f"'{name}' was not changed, because DataSure is running and may have it "
        "open. Run 'datasure stop' and try again."
    )
    if args.yes and app_server.running_apps():
        raise ProjectError(in_use)
    if not args.json:
        print(f"Testing {file.name} on a copy of '{name}'...", file=sys.stderr)
    # Failures come back as problems; without this they also print as log lines
    logging.getLogger("datasure").addHandler(logging.NullHandler())

    @contextlib.contextmanager
    def _app_closed() -> Iterator[None]:
        with app_server.no_app_running() as safe:
            if not safe:
                raise ProjectError(in_use)
            yield

    changes, flags, previous = project_apply.apply_setup(
        project_id,
        bundle,
        project_apply.SetupInputs(inputs["--data"], inputs["--key-file"]),
        save_while=_app_closed if args.yes else None,
    )
    return {
        "name": name,
        "id": project_id,
        "file": str(file),
        "applied": previous is not None,
        "changes": [asdict(change) for change in changes],
        "flags": [asdict(count) for count in flags],
        "undo_trash_id": previous.name if previous else None,
        "warning": bundle_version_warning(bundle),
    }


def _show_apply(row: dict) -> str:
    lines = [{**c, "action": c["action"].upper()} for c in row["changes"]]
    table = _table(lines, ("action", "part", "item", "detail"))
    name = row["name"]
    if row["flags"]:
        counts = [
            {k: "-" if v is None else v for k, v in f.items()} for f in row["flags"]
        ]
        table += "\n\nWhat each check flags, before (was) and with this file (now):\n"
        table += _table(counts, ("report", "check", "column", "was", "now"))
    if row["warning"]:
        table += f"\n\nWarning: {row['warning']}"
    if all(c["action"] in ("same", "keep") for c in row["changes"]):
        return f"{table}\n\n'{name}' already matches the file. Nothing was changed."
    if row["applied"]:
        return (
            f"{table}\n\nApplied to '{name}'. To see it: datasure open -p \"{name}\"\n"
            "The project as it was before, with its data, is in the trash. To go "
            f'back to it:\n  datasure project delete "{name}" --yes\n'
            f"  datasure project restore {row['undo_trash_id']}"
        )
    return (
        f"{table}\n\nThe test passed. Nothing was changed yet. To go ahead, run "
        "the same command again with --yes."
    )


def _connect_project(args: argparse.Namespace, *, change: bool) -> tuple[str, dict]:
    """Return the project's ID and the values that every result starts with."""
    from datasure.utils.cache_utils import read_only_reason

    project_id, info = _selected_project(args)
    name = info.get("name", project_id)
    if change and (reason := read_only_reason(project_id)):
        raise ProjectError(f"'{name}' was not changed. {reason}")
    # Failures are reported as errors; without this they also print as log lines
    logging.getLogger("datasure").addHandler(logging.NullHandler())
    return project_id, {"name": name, "id": project_id}


def _progress(args: argparse.Namespace, text: str) -> None:
    """Say that something slow has started."""
    if not args.json:
        print(text, file=sys.stderr, flush=True)


def _person_at_terminal() -> bool:
    """Whether a prompt can be answered; a script must fail, not wait forever."""
    if not sys.stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    # Windows also calls its empty input, NUL, a terminal. Only a real one has
    # a console mode.
    import ctypes
    import msvcrt

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    mode = ctypes.c_ulong()
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def _read_password(args: argparse.Namespace) -> str:
    """Read the password from standard input or a hidden prompt."""
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    elif _person_at_terminal():
        password = getpass.getpass(f"SurveyCTO password for {args.username}: ")
    else:
        raise UsageError(
            "The password can't be asked for here, because this isn't an "
            "interactive terminal. Run the command in a terminal window, or use "
            "--password-stdin in a script."
        )
    if not password:
        raise UsageError("No password was given, so nothing was saved.")
    return password


def _connection_add(args: argparse.Namespace) -> dict:
    from datasure.utils import surveycto_setup

    project_id, project = _connect_project(args, change=True)
    surveycto_setup.check_new_connection(project_id, args.server, args.username)
    password = _read_password(args)
    _progress(args, f"Signing in to '{args.server}'...")
    forms = surveycto_setup.add_connection(
        project_id, args.server, args.username, password
    )
    return project | {
        "server": args.server,
        "username": args.username,
        "forms": forms,
    }


def _show_connection_add(row: dict) -> str:
    return (
        f"Connected '{row['name']}' to '{row['server']}' as {row['username']}. "
        f"It has {row['forms']} forms. The password is in your computer's keychain."
        "\nTo see them: datasure connection list-forms --server "
        f'{row["server"]} -p "{row["name"]}"'
    )


def _connection_list(args: argparse.Namespace) -> list:
    from datasure.utils import surveycto_setup

    project_id, _ = _connect_project(args, change=False)
    saved = surveycto_setup.connections(project_id)
    return [{"server": s, "username": u} for s, u in sorted(saved.items())]


def _connection_list_forms(args: argparse.Namespace) -> list:
    from datasure.utils import surveycto_setup

    project_id, _ = _connect_project(args, change=False)
    server, username = surveycto_setup.choose_connection(project_id, args.server)
    _progress(args, f"Reading the forms on '{server}'...")
    return surveycto_setup.list_forms(project_id, server, username)


def _show_forms(rows: list) -> str:
    if not rows:
        return "This account can't see any forms on the server."
    rows = [r | {"encrypted": "yes" if r["encrypted"] else ""} for r in rows]
    return _table(rows, ("form_id", "encrypted", "title"))


def _connection_remove(args: argparse.Namespace) -> dict:
    from datasure.utils import surveycto_setup

    project_id, project = _connect_project(args, change=True)
    server, username = surveycto_setup.choose_connection(project_id, args.server)
    if not args.yes:
        raise UsageError(
            f"This would disconnect '{project['name']}' from '{server}' and "
            f"forget the password of {username}. Nothing was changed. To go "
            "ahead, run the same command again with --yes."
        )
    surveycto_setup.remove_connection(project_id, server)
    return project | {"server": server, "username": username}


def _add_scto(args: argparse.Namespace) -> dict:
    from datasure.utils import surveycto_setup

    project_id, project = _connect_project(args, change=True)
    _progress(
        args,
        f"Checking '{args.form}'..."
        if args.dry_run
        else f"Adding '{args.form}' and downloading its data...",
    )
    key = str(Path(args.private_key).resolve()) if args.private_key else None
    return project | surveycto_setup.add_form(
        project_id, args.form, args.server, args.alias, key, args.dry_run
    )


def _show_add_scto(row: dict) -> str:
    what = f"form '{row['form_id']}' from '{row['server']}'"
    if row["added"]:
        text = (
            f"Added {what} to '{row['name']}' as '{row['dataset']}', with "
            f'{row["rows"]:,} rows.\nTo see it: datasure open -p "{row["name"]}"'
        )
    else:
        text = (
            f"This would add {what} to '{row['name']}' as '{row['dataset']}'. "
            "Nothing was changed. To go ahead, leave out --dry-run."
        )
    return f"{text}\nWarning: {row['warning']}" if row["warning"] else text


def _dataset_show(args: argparse.Namespace) -> dict:
    project_id, project = _connect_project(args, change=False)
    _progress(args, f"Reading '{args.name}'...")
    from datasure.utils import dataset_profile

    return project | dataset_profile.show_dataset(project_id, args.name, args.column)


def _show_dataset(row: dict) -> str:
    title = f"{row['dataset']} (in '{row['name']}'), {row['rows']:,} rows"
    codes = "; ".join(
        f"{c['label']}: {', '.join(c['codes'])}" for c in row["missing_codes"]
    )
    title += f"\nMissing codes: {codes or 'none set'}"
    if row["dictionary"] is None:
        title += "\nIt has no form or data dictionary, so its questions aren't known."
    if len(row["columns"]) == 1:
        return f"{title}\n\n{_column_text(row['columns'][0])}"
    rows = [
        {k: "" if v is None else _value_text(v) for k, v in c.items()}
        | {"question": _shortened(c["label"] or "")}
        for c in row["columns"]
    ]
    shown = ("column", "type", "holds", "answered", "blank", "min", "median", "max")
    if row["dictionary"] is None:
        shown = tuple(n for n in shown if n != "type")
    else:
        shown += ("question",)
    return (
        f"{title}\n\n{_table(rows, shown)}\n\nOne column in full:\n  datasure "
        f'dataset show {row["dataset"]} -p "{row["name"]}" --column COLUMN'
    )


def _shortened(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 50 else f"{text[:47]}..."


def _column_text(column: dict) -> str:
    """Show everything known about one column, one line each."""
    shown = {k: v for k, v in column.items() if v is not None and k != "choices"}
    width = max(map(len, shown))
    lines = [
        f"{k.replace('_', ' '):<{width}}  {_value_text(v)}" for k, v in shown.items()
    ]
    if column["choices"]:
        lines.append("choices")
        lines += [f"  {c['value']}  {c['label']}" for c in column["choices"]]
    return "\n".join(lines)


def _value_text(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _list_reports(args: argparse.Namespace) -> list:
    from datasure.utils import report_setup

    project_id, _ = _connect_project(args, change=False)
    return report_setup.list_reports(project_id)


def _show_reports(rows: list) -> str:
    if not rows:
        return "This project has no reports yet. Add one with: datasure report add"
    return _table(rows, ("report", "survey", "backcheck", "tracking"))


def _given_fields(args: argparse.Namespace) -> dict:
    """Return the report fields typed in the command, by their saved name."""
    given = {f.saved_as: getattr(args, f.saved_as) for f in REPORT_FIELDS}
    return {name: value for name, value in given.items() if value is not None}


def _field_text(value: str | float | None) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value or "-")


def _report_fields_text(row: dict) -> str:
    """Show a report's fields, and the checks that don't follow them."""
    fields = {k.replace("_", " "): v for k, v in row["fields"].items()}
    width = max(map(len, fields))
    lines = [f"  {k:<{width}}  {_field_text(v)}" for k, v in fields.items()]
    if row["overrides"]:
        lines.append(
            "\nThese checks have their own setting, which they use instead. To "
            "change it, open the check's settings in the app:"
        )
        lines += [
            f"  {o['check']}: {o['field'].replace('_', ' ')} is {o['value'] or 'empty'}"
            for o in row["overrides"]
        ]
    return "\n".join(lines)


def _report_show(args: argparse.Namespace) -> dict:
    from datasure.utils import report_setup

    project_id, project = _connect_project(args, change=False)
    setup = report_setup.show_report(project_id, args.name)
    _progress(args, f"Running the checks of '{setup['report']}'...")
    from datasure.utils import report_results

    if args.check:
        one = report_results.check_records(project_id, setup["report"], args.check)
        return project | {"report": setup["report"]} | one
    checks = report_results.check_results(project_id, setup["report"])
    problems = report_results.column_problems(project_id, setup["report"])
    return project | setup | {"checks": checks, "column_problems": problems}


def _show_report(row: dict) -> str:
    if "records" in row:
        return _check_text(row)
    text = (
        f"{row['report']} (in '{row['name']}')\n{_report_fields_text(row)}\n\n"
        f"{_results_table(row['checks'])}"
    )
    if row["column_problems"]:
        text += "\n\nWarning: these columns in the checks' settings don't work:\n"
        text += "\n".join(
            f"  {p['used_by']}: {p['reason']}" for p in row["column_problems"]
        )
    lists = [c.name for c in REPORT_CHECKS if c.lists]
    flagged = [
        c["check"]
        for c in row["checks"]
        if c["state"] == "flagged" and c["check"] in lists
    ]
    if flagged:
        text += (
            f"\n\nTo list what a check flags:\n  datasure report show "
            f'"{row["report"]}" -p "{row["name"]}" --check {flagged[0]}'
        )
    return f"{text}\n\nWhat each check does and needs: datasure help checks"


def _results_table(checks: list[dict]) -> str:
    rows = [c | {"state": c["state"].replace("_", " ")} for c in checks]
    return _table(rows, ("check", "state", "value", "detail"))


def _check_text(row: dict) -> str:
    """Show one check's result and the records it flags."""
    title = f"{row['report']} (in '{row['name']}')\n\n{_results_table([row])}"
    if not row["records"]:
        return title
    names = ("key", "id", "enumerator", "column", "value", "reason")
    # A column with nothing in it, such as value for GPS, only takes up room
    used = tuple(n for n in names if any(r[n] is not None for r in row["records"]))
    return (
        f"{title}\n\n{_table(row['records'], used)}\n\nA flag is a question for "
        "the field team, not an error. To review these, open the check in the app."
    )


def _report_add(args: argparse.Namespace) -> dict:
    from datasure.utils import report_setup

    project_id, project = _connect_project(args, change=True)
    values = _given_fields(args)
    return project | report_setup.add_report(
        project_id, args.name, values, args.dry_run
    )


def _show_report_add(row: dict) -> str:
    text = _report_fields_text(row)
    if row["added"]:
        return (
            f"Added the report '{row['report']}' to '{row['name']}'.\n{text}\n"
            f'To see it: datasure open -p "{row["name"]}"'
        )
    return (
        f"This would add the report '{row['report']}' to '{row['name']}'.\n{text}\n"
        "Nothing was changed. To go ahead, leave out --dry-run."
    )


def _report_edit(args: argparse.Namespace) -> dict:
    from datasure.utils import report_setup

    project_id, project = _connect_project(args, change=True)
    values = _given_fields(args)
    by_name = {f.name: f for f in REPORT_FIELDS}
    clear = [by_name[name.replace("-", "_")] for name in args.clear or []]
    if not values and not clear:
        raise UsageError("Say what to change, for example: --enumerator enum_id")
    for f in clear:
        if f.saved_as in values:
            raise UsageError(f"{f.option} is both given and cleared. Choose one.")
    return project | report_setup.edit_report(
        project_id, args.name, values, [f.saved_as for f in clear], args.dry_run
    )


def _show_report_edit(row: dict) -> str:
    if not row["changes"]:
        return f"'{row['report']}' is already set up like that. Nothing was changed."
    did = "Changed" if row["changed"] else "This would change"
    lines = [f"{did} the report '{row['report']}' in '{row['name']}':"]
    lines += [
        f"  {c['field'].replace('_', ' ')}: {_field_text(c['was'])} -> {_field_text(c['now'])}"
        for c in row["changes"]
    ]
    changed = {c["field"] for c in row["changes"]}
    lines += [
        f"Warning: the {o['check']} check has its own setting for "
        f"{o['field'].replace('_', ' ')} ({o['value'] or 'empty'}) and keeps using "
        "it. To change it, open the check's settings in the app."
        for o in row["overrides"]
        if o["field"] in changed
    ]
    if not row["changed"]:
        lines.append("Nothing was changed. To go ahead, leave out --dry-run.")
    return "\n".join(lines)


def _report_remove(args: argparse.Namespace) -> dict:
    from datasure.utils import report_setup

    project_id, project = _connect_project(args, change=True)
    report_setup.check_removal(project_id, args.name)
    if not args.yes:
        raise UsageError(
            f"This would remove the report '{args.name}' from '{project['name']}'. "
            "Nothing was changed. To go ahead, run the same command again with --yes."
        )
    report_setup.remove_report(project_id, args.name)
    return project | {"report": args.name}


def _show_report_remove(row: dict) -> str:
    return (
        f"Removed the report '{row['report']}' from '{row['name']}'. The data and "
        "corrections are untouched. The settings of its checks are kept, and a "
        "new report with the same name uses them again."
    )


def _delete(args: argparse.Namespace) -> dict:
    from datasure.utils.cache_utils import read_only_reason
    from datasure.utils.secure_credentials import list_stored_credentials

    project_id, info = projects.find_project(args.name, exact=True)
    name = info.get("name", project_id)
    if reason := read_only_reason(project_id):
        raise ProjectError(f"'{name}' was not deleted. {reason}")
    if not args.yes:
        raise UsageError(
            f"This would delete '{name}' ({project_id}) and all its data. "
            f'Nothing was changed. To go ahead: datasure project delete "{name}" --yes'
        )
    passwords = bool(list_stored_credentials(project_id).get("count"))
    with app_server.no_app_running() as safe:
        if not safe:
            raise ProjectError(
                f"'{name}' was not deleted, because DataSure is running and may "
                "have it open. When nothing is loading there, run 'datasure stop' "
                "and try again."
            )
        trashed = projects.trash_project(project_id)
    _clear_current(project_id)
    return {
        "name": name,
        "id": project_id,
        "trash_folder": str(trashed) if trashed else None,
        "passwords_kept": passwords,
    }


def _show_delete(row: dict) -> str:
    if row["trash_folder"] is None:
        return f"'{row['name']}' had no folder, so it was only taken off the list."
    text = (
        f"Deleted '{row['name']}' ({row['id']}).\n"
        f'To undo: datasure project restore "{row["name"]}"\n'
        f"Its data stays in {row['trash_folder']} until you delete that folder."
    )
    if row["passwords_kept"]:
        text += "\nIts saved SurveyCTO passwords are still in your computer's keychain."
    return text


def _restore(args: argparse.Namespace) -> dict:
    project_id, info = projects.restore_project(args.name)
    return _project_row(project_id, info)


def _open(args: argparse.Namespace) -> dict:
    project_id, info = _selected_project(args)
    if not args.json and not app_server.running_apps():
        print("Starting DataSure...", file=sys.stderr, flush=True)
    app, started = app_server.find_or_start_app(args.port)
    # It may have been deleted while the app started. From here on it can't be:
    # a delete is refused while an app runs.
    try:
        projects.find_project(project_id, exact=True)
    except ProjectError:
        if started:
            app_server.stop_app(app)
        raise
    url = f"{app_server.app_url(app)}/{PAGES[args.page]}?project={project_id}"
    if not args.no_browser:
        webbrowser.open(url)
    return {
        "name": info.get("name", project_id),
        "id": project_id,
        "url": url,
        "started": started,
    }


def _show_open(row: dict) -> str:
    text = f"'{row['name']}' is open at {row['url']}"
    if row["started"]:
        text += "\nDataSure is running in the background. To stop it: datasure stop"
    return text


def _stop(args: argparse.Namespace) -> dict:
    apps = app_server.running_apps()
    if args.port is not None:
        apps = [app for app in apps if app["port"] == args.port]
    if len(apps) > 1:
        ports = ", ".join(str(app["port"]) for app in apps)
        raise UsageError(
            f"DataSure is running on several ports: {ports}. "
            "Say which to stop, for example: "
            f"datasure stop --port {apps[0]['port']}"
        )
    if not apps:
        return {"stopped": False, "port": None}
    app_server.stop_app(apps[0])
    return {"stopped": True, "port": apps[0]["port"]}


def _commands(args: argparse.Namespace) -> list:
    return [
        {
            "command": " ".join(("datasure", *c.path)),
            "summary": c.summary,
            "description": c.description,
            "effect": c.effect,
            "uses_project": c.uses_project,
            "options": [
                {
                    "name": a.options.get("metavar", a.flags[-1])
                    if not a.flags[0].startswith("-")
                    else a.flags[-1],
                    "required": a.options.get("nargs") not in ("*", "?")
                    if not a.flags[0].startswith("-")
                    else a.options.get("required", False),
                    "help": a.options["help"],
                }
                | ({"choices": list(ch)} if (ch := a.options.get("choices")) else {})
                for a in _all_args(c)
            ],
            "examples": list(c.examples),
        }
        for c in COMMANDS
    ]


def _checks_help() -> str:
    lines = [
        f"  {c.name}\n      {c.covers}\n      Needs: {c.needs}" for c in REPORT_CHECKS
    ]
    lists = [f"  {c.name:<12}{c.lists}" for c in REPORT_CHECKS if c.lists]
    return "\n".join(
        (
            "The checks in every report. An option, such as --id, is one of "
            "'datasure report add'.",
            "",
            *lines,
            "",
            "'datasure report show REPORT --check NAME' lists:",
            *lists,
        )
    )


def _help(args: argparse.Namespace) -> dict:
    if args.command_words == ["checks"]:
        return {"help": _checks_help()}
    parser = args.root_parser
    for word in args.command_words:
        children = _children(parser)
        if word not in children:
            typed = " ".join(args.command_words)
            raise UsageError(
                f"There is no command '{typed}'. Run 'datasure help' to see them all."
            )
        parser = children[word]
    return {"help": parser.format_help().rstrip()}


# --- The commands --- #

_NAME_HELP = "Project name (in quotes if it has spaces) or its 8-character ID"

_SERVER_ARG = _arg(
    "server",
    metavar="SERVER",
    help="Server name: for https://myserver.surveycto.com it is myserver",
)
_SERVER_OPTION = _arg(
    "--server",
    metavar="SERVER",
    help="Connected server to use (needed only if the project has several)",
)

_DRY_RUN_ARG = _arg(
    "-n",
    "--dry-run",
    action="store_true",
    help="Check everything, but change nothing",
)
_REPORT_ARG = _arg("name", metavar="REPORT", help="Report name, in quotes if needed")


def _report_field_args(*, adding: bool) -> tuple[Arg, ...]:
    """Return an option for each field of a report."""
    metavars = {"dataset": "DATASET", "number": "N", "percent": "N"}
    types = {"number": whole_number, "percent": percent}
    return tuple(
        _arg(
            f.option,
            dest=f.saved_as,
            metavar=metavars.get(f.holds, "COLUMN"),
            type=types.get(f.holds, str),
            required=adding and f.required,
            help=f.help + (" (required)" if adding and f.required else ""),
        )
        for f in REPORT_FIELDS
    )


COMMANDS: tuple[Command, ...] = (
    Command(
        ("project", "list"),
        "List your projects",
        "List every project on this computer, most recently used first. "
        "The current project is marked with *.",
        ("datasure project list", "datasure project list --trash --json"),
        "reads",
        _list,
        _show_list,
        (
            _arg(
                "--trash",
                action="store_true",
                help="List deleted projects that can be restored instead",
            ),
        ),
    ),
    Command(
        ("project", "create"),
        "Create an empty project",
        "Create an empty project. Names need at least 3 characters: letters, "
        "numbers, spaces, - and _. It fails if the project already exists.",
        (
            'datasure project create "Baseline 2026"',
            'datasure project create "Baseline 2026" --use',
        ),
        "changes",
        _create,
        _show_create,
        (
            _arg("name", metavar="NAME", help="Name for the new project"),
            _arg(
                "--use",
                action="store_true",
                help="Also make it the current project",
            ),
        ),
    ),
    Command(
        ("project", "use"),
        "Choose the current project",
        "Remember a project, so later commands work on it. The choice is shared "
        "by every terminal; if you work on two projects at once, use -p instead.",
        ('datasure project use "Baseline 2026"',),
        "changes",
        _use,
        _show_use,
        (_arg("name", metavar="NAME", help=_NAME_HELP),),
    ),
    Command(
        ("project", "show"),
        "Show what is in a project",
        "Show a project's datasets, reports, dates and folder.",
        ("datasure project show", 'datasure project show -p "Endline" --json'),
        "reads",
        _show_project,
        _show_show,
        uses_project=True,
    ),
    Command(
        ("project", "export"),
        "Save a project's setup to a file",
        "Save the project's setup (datasets, prep steps, reports and their "
        "settings) to a JSON file that DataSure can import into another project. "
        "To use it there, see 'datasure project apply'. It never includes the "
        "survey data or passwords. Corrections and backcheck decisions hold "
        "survey answers, so they are left out unless you add "
        "--with-corrections. DataSure saves your work as you go, so this is for "
        "sharing or reusing a setup, not for saving or backing up.",
        (
            "datasure project export",
            'datasure project export -p "Endline" -o endline.json --with-corrections',
        ),
        "reads",
        _export,
        _show_export,
        (
            _arg(
                "-o",
                "--output",
                metavar="FILE",
                help="File to write (default: NAME_datasure_config_DATE.json here)",
            ),
            _arg(
                "--with-corrections",
                action="store_true",
                help="Also include corrections and backcheck decisions, which "
                "hold survey answers",
            ),
            _arg(
                "-f",
                "--force",
                action="store_true",
                help="Replace the file if it already exists",
            ),
        ),
        uses_project=True,
    ),
    Command(
        ("project", "apply"),
        "Set up a project from a file someone exported",
        "Set up a project from a file written by 'datasure project export'. It "
        "runs the whole file on a copy of the project: load the data, run the "
        "prep steps, set up the reports, apply any corrections, then run every "
        "check. "
        "Without --yes, it only says what would change. If any part doesn't "
        "work, the project is left as it was, even with --yes. The file adds "
        "and replaces but never removes, and a dataset the project already has "
        "keeps its own data. Before a change, the project is copied to the "
        "trash, so you can go back. With --yes, DataSure must be closed.",
        (
            'datasure project apply baseline.json -p "Endline"',
            'datasure project apply baseline.json -p "Endline" --yes',
            'datasure project apply baseline.json -p "Endline" --data survey=data.csv',
        ),
        "replaces",
        _apply,
        _show_apply,
        (
            _arg("file", metavar="FILE", help="File to set the project up from"),
            _arg(
                "--data",
                metavar="ALIAS=PATH",
                type=alias_path,
                action="append",
                help="File on this computer to load a dataset from; needed for "
                "each new dataset that isn't on SurveyCTO (repeat for several)",
            ),
            _arg(
                "--key-file",
                metavar="ALIAS=PATH",
                type=alias_path,
                action="append",
                help="Private key file (.pem) of an encrypted SurveyCTO form "
                "(repeat for several)",
            ),
            _arg(
                "--yes",
                action="store_true",
                help="Go ahead. Without it, nothing is changed",
            ),
        ),
        uses_project=True,
    ),
    Command(
        ("project", "delete"),
        "Delete a project (can be undone)",
        "Move a project and all its data to DataSure's trash. You must name the "
        "project; the current one is never assumed. Without --yes, it only says "
        "what would be deleted. The name must match exactly. DataSure must be "
        "stopped first, because the app may have the project open.",
        ('datasure project delete "Pilot test" --yes',),
        "deletes",
        _delete,
        _show_delete,
        (
            _arg("name", metavar="NAME", help=_NAME_HELP),
            _arg("--yes", action="store_true", help="Confirm the deletion"),
        ),
    ),
    Command(
        ("project", "restore"),
        "Bring back a deleted project",
        "Restore a project deleted with 'datasure project delete'. Projects "
        "deleted in the app are gone for good and can't be restored.",
        ('datasure project restore "Pilot test"',),
        "changes",
        _restore,
        lambda row: f"Restored '{row['name']}' ({row['id']}).",
        (
            _arg(
                "name",
                metavar="NAME",
                help="Project name or trash ID, from 'project list --trash'",
            ),
        ),
    ),
    Command(
        ("connection", "add"),
        "Connect a project to a SurveyCTO server",
        "Sign in to a SurveyCTO server, so the project can load its forms. It "
        "asks for the password without showing it, tries it, and saves it in "
        "your computer's keychain only if it works. Each project has its own "
        "connections. The account needs permission to download data.",
        (
            "datasure connection add myserver --username me@example.org",
            'datasure connection add myserver --username me@example.org -p "Endline"',
        ),
        "changes",
        _connection_add,
        _show_connection_add,
        (
            _SERVER_ARG,
            _arg(
                "--username",
                metavar="EMAIL",
                required=True,
                help="Email address of the SurveyCTO account (required)",
            ),
            _arg(
                "--password-stdin",
                action="store_true",
                help="Read the password from standard input, for scripts",
            ),
        ),
        uses_project=True,
    ),
    Command(
        ("connection", "list"),
        "List a project's SurveyCTO servers",
        "List the SurveyCTO servers a project is connected to, and the account "
        "used for each. It never shows passwords.",
        ("datasure connection list", 'datasure connection list -p "Endline" --json'),
        "reads",
        _connection_list,
        lambda rows: (
            _table(rows, ("server", "username"))
            if rows
            else "This project isn't connected to SurveyCTO."
        ),
        uses_project=True,
    ),
    Command(
        ("connection", "list-forms"),
        "List the forms on a SurveyCTO server",
        "List the forms a connected account can see, with the form ID that "
        "'datasure dataset add scto' needs. It also shows that the saved "
        "password still works.",
        (
            "datasure connection list-forms",
            'datasure connection list-forms --server myserver -p "Endline"',
        ),
        "reads",
        _connection_list_forms,
        _show_forms,
        (_SERVER_OPTION,),
        uses_project=True,
    ),
    Command(
        ("connection", "remove"),
        "Disconnect a project from a SurveyCTO server",
        "Forget a server's account and password in one project. Its datasets "
        "keep the data they have, but can't be refreshed until you connect "
        "again. Without --yes, it only says what would be removed.",
        ('datasure connection remove myserver -p "Endline" --yes',),
        "deletes",
        _connection_remove,
        lambda row: f"Disconnected '{row['name']}' from '{row['server']}'.",
        (
            _SERVER_ARG,
            _arg("--yes", action="store_true", help="Confirm the removal"),
        ),
        uses_project=True,
    ),
    Command(
        ("dataset", "add", "scto"),
        "Add a SurveyCTO form and load its data",
        "Add a form from a connected SurveyCTO server to a project, and "
        "download its data. Connect first with 'datasure connection add'. If "
        "the form isn't found, its key is wrong or the download fails, nothing "
        "is added. Media files and server datasets can only be added in the app.",
        (
            "datasure dataset add scto baseline_2026",
            'datasure dataset add scto baseline_2026 --alias survey -p "Endline"',
            "datasure dataset add scto baseline_2026 --private-key key.pem --dry-run",
        ),
        "changes",
        _add_scto,
        _show_add_scto,
        (
            _arg(
                "form",
                metavar="FORM_ID",
                help="Form ID, from 'datasure connection list-forms'",
            ),
            _SERVER_OPTION,
            _arg(
                "--alias",
                metavar="ALIAS",
                help="Name for the dataset in this project (default: the form ID)",
            ),
            _arg(
                "--private-key",
                metavar="FILE",
                help="Private key file (.pem); needed if the form is encrypted",
            ),
            _DRY_RUN_ARG,
        ),
        uses_project=True,
    ),
    Command(
        ("dataset", "show"),
        "Show a dataset's questions and a summary of each",
        "Show each column of a dataset: its question, type, choices, skip logic "
        "and limits, if it came from a SurveyCTO form or has a data dictionary, "
        "and how many answers it has, with the range of the numbers. Use it to "
        "choose a report's columns and checks. It shows totals, never single "
        "answers, and no numbers for columns that the form marks as possibly "
        "identifying someone, or that look like a location.",
        (
            'datasure dataset show survey -p "Endline"',
            "datasure dataset show survey --column age",
            "datasure dataset show survey --json",
        ),
        "reads",
        _dataset_show,
        _show_dataset,
        (
            _arg("name", metavar="DATASET", help="Dataset name in the project"),
            _arg("--column", metavar="COLUMN", help="Show only this column, in full"),
        ),
        uses_project=True,
    ),
    Command(
        ("report", "add"),
        "Add a report: the checks on one survey",
        "Add a report, the full set of checks on one survey, by saying which "
        "columns identify the interviews and, if there is one, the backchecks. "
        "It fails unless every column exists and has the right kind of values. "
        "A check runs when the columns it needs are given. In the app, each "
        "report is a page under DQA Reports.",
        (
            'datasure report add "Baseline HFC" --survey survey --key KEY --id hhid',
            'datasure report add "Baseline HFC" --survey survey --key KEY --id hhid '
            "--enumerator enum_id --backcheck backcheck --backchecker bcer_id",
        ),
        "changes",
        _report_add,
        _show_report_add,
        (
            _arg("name", metavar="REPORT", help="Name for the new report"),
            *_report_field_args(adding=True),
            _DRY_RUN_ARG,
        ),
        uses_project=True,
    ),
    Command(
        ("report", "list"),
        "List a project's reports",
        "List a project's reports and the datasets each one uses, in the order "
        "the app shows them.",
        ("datasure report list", 'datasure report list -p "Endline" --json'),
        "reads",
        _list_reports,
        _show_reports,
        uses_project=True,
    ),
    Command(
        ("report", "show"),
        "Show how a report is set up, and its results",
        "Show the datasets and columns a report uses, then run every check and "
        "show its result, as the report's Summary in the app does. It also lists "
        "the checks that use another column or target, chosen in the check's own "
        "settings. This shows totals only; --check also shows survey answers.",
        (
            'datasure report show "Baseline HFC"',
            'datasure report show "Baseline HFC" -p "Endline" --json',
            'datasure report show "Baseline HFC" --check outliers',
        ),
        "reads",
        _report_show,
        _show_report,
        (
            _REPORT_ARG,
            _arg(
                "--check",
                metavar="CHECK",
                choices=tuple(c.name for c in REPORT_CHECKS if c.lists),
                help="List what one check flags, with the answers: "
                + ", ".join(c.name for c in REPORT_CHECKS if c.lists),
            ),
        ),
        uses_project=True,
    ),
    Command(
        ("report", "edit"),
        "Change a report's columns or datasets",
        "Change the fields you give and leave the rest as they are. It says what "
        "each one was before, and fails unless the whole report still works. "
        "To empty a field, use --clear. A report's name can't be changed here.",
        (
            'datasure report edit "Baseline HFC" --enumerator enum_id --target 1200',
            'datasure report edit "Baseline HFC" --clear team --dry-run',
        ),
        "changes",
        _report_edit,
        _show_report_edit,
        (
            _REPORT_ARG,
            *_report_field_args(adding=False),
            _arg(
                "--clear",
                metavar="FIELD",
                action="append",
                choices=tuple(
                    f.option.removeprefix("--") for f in REPORT_FIELDS if not f.required
                ),
                help="Field to empty, such as team; clearing backcheck clears its "
                "columns too (repeat for several)",
            ),
            _DRY_RUN_ARG,
        ),
        uses_project=True,
    ),
    Command(
        ("report", "remove"),
        "Remove a report from a project",
        "Take a report off a project. The data and corrections stay. The name "
        "must match exactly. Without --yes, it only says what would be removed.",
        ('datasure report remove "Baseline HFC" -p "Endline" --yes',),
        "deletes",
        _report_remove,
        _show_report_remove,
        (_REPORT_ARG, _arg("--yes", action="store_true", help="Confirm the removal")),
        uses_project=True,
    ),
    Command(
        ("open",),
        "See a project in the app",
        "Open the project in your browser. It uses DataSure if it is already "
        "running, and otherwise starts it in the background.",
        ("datasure open", 'datasure open -p "Endline" --page prep'),
        "reads",
        _open,
        _show_open,
        (
            _arg(
                "--page",
                choices=tuple(PAGES),
                default="import",
                help="Page to open: import (the default) or prep",
            ),
            _arg(
                "--port",
                metavar="PORT",
                type=port_number,
                help="Port to start on (default: the first free one from 8501)",
            ),
            _arg(
                "--no-browser",
                action="store_true",
                help="Print the address without opening a browser",
            ),
        ),
        uses_project=True,
    ),
    Command(
        ("stop",),
        "Stop the app",
        "Stop the DataSure app running on this computer. Your work is already "
        "saved, but a load in progress is cut short, so check first. If several "
        "are running, say which with --port.",
        ("datasure stop", "datasure stop --port 8502"),
        "changes",
        _stop,
        lambda row: (
            "DataSure stopped." if row["stopped"] else "DataSure isn't running."
        ),
        (
            _arg(
                "--port",
                metavar="PORT",
                type=port_number,
                help="Port of the app to stop, if several are running",
            ),
        ),
    ),
    Command(
        ("commands",),
        "List every command",
        "List every command with its options and examples. With --json, a script "
        "or an AI agent can read what DataSure can do.",
        ("datasure commands", "datasure commands --json"),
        "reads",
        _commands,
        lambda rows: _table(rows, ("command", "effect", "summary")),
    ),
    Command(
        ("help",),
        "Explain a command",
        "Show help for DataSure, a group of commands, or one command. 'help "
        "checks' says what each check of a report does and needs.",
        (
            "datasure help",
            "datasure help project",
            "datasure help project create",
            "datasure help checks",
        ),
        "reads",
        _help,
        lambda row: row["help"],
        (
            _arg(
                "command_words",
                metavar="COMMAND",
                nargs="*",
                help="The command to explain, for example: project create",
            ),
        ),
    ),
)

# A group inside a group is named in full, after the one it is in
GROUPS = {
    "project": "Create, choose, export, delete and restore projects",
    "connection": "Connect a project to SurveyCTO servers",
    "dataset": "Work with a project's datasets",
    "dataset add": "Add a dataset to a project",
    "report": "Set up the reports that check a project's data, and see results",
}

_PROJECT_ARG = _arg(
    "-p",
    "--project",
    metavar="NAME",
    help="Project to work on, by name or ID (default: DATASURE_PROJECT, "
    "then the current project)",
)
_JSON_ARG = _arg(
    "--json", action="store_true", help="Print the result as JSON, for scripts"
)


def _all_args(command: Command) -> tuple[Arg, ...]:
    project = (_PROJECT_ARG,) if command.uses_project else ()
    return (*command.args, *project, _JSON_ARG)


# --- Parsing and running --- #


def _children(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


class CommandParser(argparse.ArgumentParser):
    """A parser that explains mistakes and never accepts shortened options."""

    def __init__(self, **kwargs):
        super().__init__(**{"allow_abbrev": False} | kwargs)

    def _check_value(self, action: argparse.Action, value: object) -> None:
        if action.choices is None or value in action.choices:
            return
        names = [str(choice) for choice in action.choices]
        close = difflib.get_close_matches(str(value), names, n=1)
        hint = f" Did you mean '{close[0]}'?" if close else ""
        raise argparse.ArgumentError(
            None, f"'{value}' isn't one of: {', '.join(names)}.{hint}"
        )

    def error(self, message: str) -> None:
        """Exit with 2; a group typed alone gets its help instead."""
        if message.endswith("required: COMMAND"):
            self.print_help(sys.stderr)
            self.exit(2)
        super().error(message)


class _Help(argparse.RawDescriptionHelpFormatter):
    """Wrap the description, but keep the examples one per line."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        purpose, _, examples = text.partition("\n\n")
        wrapped = argparse.HelpFormatter._fill_text(self, purpose, width, indent)
        return f"{wrapped}\n\n{examples}" if examples else wrapped


def _with_examples(purpose: str, examples: list[str] | tuple[str, ...]) -> str:
    return f"{purpose}\n\nexamples:\n" + "\n".join(f"  {e}" for e in examples)


def add_commands(parser: argparse.ArgumentParser) -> None:
    """Add every command to the main ``datasure`` parser."""
    top = parser.add_subparsers(title="commands", metavar="COMMAND")
    groups = {}
    for name, summary in GROUPS.items():
        outer, _, word = name.rpartition(" ")
        examples = [
            c.examples[0] for c in COMMANDS if " ".join(c.path).startswith(f"{name} ")
        ]
        group = groups.get(outer, top).add_parser(
            word,
            help=summary,
            description=_with_examples(f"{summary}.", examples),
            formatter_class=_Help,
        )
        groups[name] = group.add_subparsers(
            title="commands", metavar="COMMAND", required=True
        )
    for command in COMMANDS:
        parent = groups.get(" ".join(command.path[:-1]), top)
        sub = parent.add_parser(
            command.path[-1],
            help=command.summary,
            description=_with_examples(command.description, command.examples),
            formatter_class=_Help,
        )
        for arg in _all_args(command):
            sub.add_argument(*arg.flags, **arg.options)
        sub.set_defaults(command=command, root_parser=parser)


def _table(rows: list[dict], columns: tuple[str, ...]) -> str:
    cells = [[c.replace("_", " ").upper() for c in columns]]
    cells += [["" if row[c] is None else str(row[c]) for c in columns] for row in rows]
    widths = [max(len(line[i]) for line in cells) for i in range(len(columns))]
    return "\n".join(
        "  ".join(c.ljust(w) for c, w in zip(line, widths, strict=True)).rstrip()
        for line in cells
    )


def run_command(args: argparse.Namespace) -> int:
    """Run the parsed command, print its result and return the exit code."""
    # Outside the app, Streamlit warns about its missing runtime on import
    set_log_level("error")
    # A project name the terminal can't show must not fail the command
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")

    command = args.command
    about_projects = command.run not in (_help, _commands, _stop)
    if about_projects and not args.json and Path("pyproject.toml").exists():
        # Otherwise the same command shows other projects from another folder
        print(f"Using the projects in {get_cache_base_dir()}", file=sys.stderr)
    try:
        if about_projects:
            projects.check_project_list()
        result = command.run(args)
        text = json.dumps(result, indent=2) if args.json else command.show(result)
    except duckdb.IOException as e:
        return _fail(
            args,
            "The project's data is in use, probably by the DataSure app. "
            f"Wait a moment and retry. ({e})",
        )
    except (ProjectError, RuntimeError, OSError) as e:
        details = e.details if isinstance(e, ProjectError) else {}
        return _fail(args, str(e), 2 if isinstance(e, UsageError) else 1, **details)
    except KeyboardInterrupt:
        return _fail(args, "Stopped before finishing.", 130)
    except Exception as e:
        # UI boundary: a bug must read as one, with its details kept
        log = get_cache_path("cli-error.log")
        log.write_text(traceback.format_exc(), encoding="utf-8")
        return _fail(
            args,
            f"This is a problem in DataSure, not in what you typed ({e!r}). "
            f"Please report it at {ISSUES_URL} with the details in {log}",
        )
    print(text)
    return 0


def _fail(
    args: argparse.Namespace, message: str, code: int = 1, **details: object
) -> int:
    text = (
        json.dumps({"error": message} | details) if args.json else f"Error: {message}"
    )
    print(text, file=sys.stderr)
    return code
