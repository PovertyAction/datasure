"""Test and apply a project setup file from the command line (no Streamlit UI).

The app's ``apply_project_config`` reports what failed and keeps the rest, and
skips whatever the project already has. Here the whole file is run on a
temporary copy of the project: load the data, replay the prep steps, set up the
reports, replay the corrections, run every check. If any of it fails, the project
is left as it was. If all of it works, the copy takes the project's place and the old
project goes to the trash, so it can be restored exactly.

The file adds and replaces; it never removes. A dataset the project already has
keeps its own source and data, so one project's checks can be used on another
project's form.
"""

import json
import shutil
import tempfile
from collections.abc import Callable, Container, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
import streamlit as st
from pydantic import ValidationError

from datasure.connectors.local import read_data_file
from datasure.connectors.scto import SurveyCTOClient
from datasure.models.schemas import (
    CheckConfiguration,
    ImportSourceEntry,
    ProjectConfigBundle,
    ProjectPageBundle,
)
from datasure.processing.correction_log import REQUIRED_LOG_COLUMNS
from datasure.processing.corrections import CorrectionProcessor
from datasure.processing.prep import prep_apply_action
from datasure.utils import project_config as config
from datasure.utils.cache_utils import get_cache_path, use_cache_dir
from datasure.utils.config_utils import ConfigurationService, _apply_config_schema
from datasure.utils.duckdb_utils import (
    CHECK_TABLE_PREFIXES,
    RULE_COLUMNS,
    alias_clash,
    check_table_name,
    duckdb_get_table,
    duckdb_remove_table,
    duckdb_save_table,
)
from datasure.utils.import_log import record_load
from datasure.utils.names import STORED_NAME, name_id, validation_message
from datasure.utils.onboarding_utils import build_demo_datasets
from datasure.utils.projects import ProjectError, folder_state, swap_project_folder
from datasure.utils.report_fields import DATASET_FIELDS
from datasure.utils.report_results import flag_counts, report_problems
from datasure.utils.report_setup import field_problems, suggest
from datasure.utils.view_state import VIEW_STATE_KEY, read_settings, write_settings


@dataclass(frozen=True)
class Change:
    """One line of the result: what happens to one item of the project.

    ``action`` is "add", "replace", "keep" (only in the project, or its own
    data) or "same".
    """

    action: str
    part: str
    item: str
    detail: str


@dataclass(frozen=True)
class Flags:
    """How many answers one check flags in one column, before and after.

    ``was`` is None if the report is new. ``column`` is None for GPS, which flags
    interviews, and Missing, which flags columns.
    """

    report: str
    check: str
    column: str | None
    was: int | None
    now: int


@dataclass(frozen=True)
class Problem:
    """One thing in the file that doesn't work on this project."""

    part: str
    item: str
    reason: str


@dataclass
class SetupInputs:
    """What the file can't carry: this computer's data files and key files."""

    data_files: dict[str, str] = field(default_factory=dict)
    key_files: dict[str, str] = field(default_factory=dict)


def read_setup_file(path: Path) -> ProjectConfigBundle:
    """Read a file written by ``project export`` or the app's export."""
    try:
        bundle = config.parse_project_config(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ProjectError(f"There is no file {path}.") from e
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as e:
        raise ProjectError(f"{path} isn't a DataSure setup file: {e}") from e
    except ValidationError as e:
        where = ", ".join(
            ".".join(map(str, err["loc"])) or "file" for err in e.errors()
        )
        raise ProjectError(
            f"{path} isn't a DataSure setup file. Problem in: {where}"
        ) from e
    if (bundle.bundle_version or 0) > config.BUNDLE_VERSION:
        raise ProjectError(
            f"{path} was made by a newer version of DataSure. Update DataSure first."
        )
    return bundle


def apply_setup(
    project_id: str,
    bundle: ProjectConfigBundle,
    inputs: SetupInputs,
    save_while: Callable[[], AbstractContextManager] | None,
) -> tuple[list[Change], list[Flags], Path | None]:
    """Run a setup file on a copy of the project, and maybe keep the result.

    ``save_while`` is entered for the moment the copy takes the project's
    place, to keep the app out; None only tests the file.

    Returns what changes, what the file's reports flag, and where the previous
    project went (None if nothing was saved). Raises ``ProjectError`` listing every
    problem found, with the project untouched.
    """
    folder = get_cache_path(project_id)
    before_copy = folder_state(folder)
    with _copy_of(folder) as copy:
        with use_cache_dir(copy.parent):
            st.cache_data.clear()  # results cached for the real project
            # The "uuid" prep step reads it from here; not needed after #456
            st.session_state["st_project_id"] = project_id
            old = _as_json(project_id)
            was = _flags(project_id, bundle, old)
            _run(project_id, bundle, inputs, old)
            new = _as_json(project_id)
            changes = _compare(project_id, old, new, bundle)
            flags = _compare_flags(was, _flags(project_id, bundle, new))
        st.cache_data.clear()
        if save_while is None or all(c.action in ("same", "keep") for c in changes):
            return changes, flags, None
        with save_while():
            return changes, flags, swap_project_folder(project_id, copy, before_copy)


@contextmanager
def _copy_of(folder: Path) -> Iterator[Path]:
    """Yield a temporary copy of a project, next to it so it can be renamed."""
    with tempfile.TemporaryDirectory(prefix=".apply-", dir=folder.parent) as temp:
        copy = Path(temp) / folder.name
        try:
            shutil.copytree(folder, copy)
        except shutil.Error as e:
            raise ProjectError(
                "The project is in use, probably by the DataSure app, so it "
                "couldn't be tested. Wait a moment and retry."
            ) from e
        yield copy


def _as_json(project_id: str) -> dict:
    """Return the project's setup as it would be exported."""
    bundle = config.export_project_config(project_id, "")
    return json.loads(bundle.model_dump_json())


# --- Running the file --- #


def _stop_on(problems: list[Problem]) -> None:
    """Raise if a part failed; later parts would only repeat its problems."""
    if not problems:
        return
    lines = "\n".join(f"  {p.part}  {p.item}: {p.reason}" for p in problems)
    raise ProjectError(
        f"The file doesn't work on this project, so nothing was changed.\n{lines}",
        problems=[asdict(p) for p in problems],
    )


def _run(
    project_id: str, bundle: ProjectConfigBundle, inputs: SetupInputs, old: dict
) -> None:
    """Apply every part to the copy, in order, stopping after a part that fails."""
    existing = [d["alias"] for d in old["datasets"]]
    _stop_on(_load_data(project_id, bundle, inputs, existing))
    aliases = {*existing, *(d.alias.strip() for d in bundle.datasets)}
    prepped = {
        alias: steps
        for alias, steps in bundle.prep_steps.items()
        if steps != old["prep_steps"].get(alias)
    }
    others = _other_reports(project_id, bundle, {*prepped, *bundle.corrections})
    _stop_on(_run_prep(project_id, prepped, aliases))
    _stop_on(
        [
            Problem("reports", page.config.get("page_name") or "?", reason)
            for page in bundle.pages
            if (reason := _set_up_page(project_id, page))
        ]
    )
    _stop_on(
        [
            Problem(
                "missing codes",
                str(row.get("label") or "?"),
                'needs a "label" and "codes", both text, such as "-88,-99".',
            )
            for row in bundle.missing_codes
            if not all(isinstance(row.get(k), str) for k in ("label", "codes"))
        ]
    )
    config._merge_missing_codes(project_id, bundle.missing_codes)
    config._apply_summary_report(project_id, bundle.summary_report)
    _stop_on(_run_corrections(project_id, bundle, old, set(prepped), aliases))
    st.cache_data.clear()  # results from before the file, used to compare
    _stop_on(_run_checks(project_id, bundle, others))


def _other_reports(
    project_id: str, bundle: ProjectConfigBundle, changing: set[str]
) -> list[str]:
    """Return the working reports not in the file whose data it changes.

    A report that is already broken isn't the file's fault, so it is left out.
    """
    in_file = {page.config.get("page_name") for page in bundle.pages}
    return [
        row["page_name"]
        for row in ConfigurationService(project_id).get_all_configurations().to_dicts()
        if row["page_name"] not in in_file
        and changing & {row.get(field) for field in DATASET_FIELDS}
        and not report_problems(project_id, row["page_name"])
    ]


def _run_checks(
    project_id: str, bundle: ProjectConfigBundle, others: list[str]
) -> list[Problem]:
    """Run every check of the file's reports, and of others on data it changed."""
    names = [page.config["page_name"].strip() for page in bundle.pages]
    return [
        Problem("reports", name, reason)
        for name in [*names, *others]
        for reason in report_problems(project_id, name)
    ]


def _load_data(
    project_id: str,
    bundle: ProjectConfigBundle,
    inputs: SetupInputs,
    existing: list[str],
) -> list[Problem]:
    new = [d for d in bundle.datasets if d.alias.strip() not in existing]
    problems = _input_problems(inputs, new)
    if problems:
        return problems

    adding = bundle.model_copy(update={"datasets": new})
    signed_out = set(config.missing_credentials(project_id, adding))
    keys = config.ConfigApplyResult()
    setups = {
        alias: config.DatasetSetup(private_key=path)
        for alias, path in inputs.key_files.items()
    }
    signed_in = [d for d in new if d.server not in signed_out]
    config._check_keys(project_id, signed_in, setups, keys)
    problems = [Problem("data", f.step, f.reason) for f in keys.key_failures]
    failed = {p.item for p in problems}

    names = list(existing)
    for ds in new:
        if ds.alias in failed:
            continue
        if ds.source == "SurveyCTO" and ds.server in signed_out:
            reason = (
                f"needs a sign-in to the SurveyCTO server '{ds.server}'. Run "
                f"'datasure connection add {ds.server} --username EMAIL' for this "
                "project, then run this again."
            )
        elif not (reason := alias_clash(ds.alias.strip(), names)):
            reason = _load_dataset(project_id, ds, inputs, setups)
        if reason:
            problems.append(Problem("data", ds.alias, reason))
        names.append(ds.alias.strip())
    problems += [
        Problem("data", d.alias, "is in the project but has no data loaded yet.")
        for d in bundle.datasets
        if d.alias.strip() in existing and not _rows(project_id, d.alias.strip())
    ]
    return problems


def _input_problems(inputs: SetupInputs, new: list[ImportSourceEntry]) -> list[Problem]:
    """Check --data and --key-file against the datasets that need them."""
    needs = {
        "--data": (
            inputs.data_files,
            {d.alias: d for d in new if d.source == "local storage"},
        ),
        "--key-file": (
            inputs.key_files,
            {d.alias: d for d in new if d.source == "SurveyCTO"},
        ),
    }
    problems = []
    for option, (given, wanted) in needs.items():
        problems += [
            Problem(
                "data", alias, f"doesn't take {option}: it isn't added by this file."
            )
            for alias in given
            if alias not in wanted
        ]
        problems += [
            Problem("data", alias, f"there is no file {path}.")
            for alias, path in given.items()
            if alias in wanted and not Path(path).is_file()
        ]
    given, wanted = needs["--data"]
    problems += [
        Problem(
            "data",
            alias,
            f"needs its file on this computer: --data {alias}=PATH "
            f"(it was {Path(ds.filename or '').name or 'not named'}).",
        )
        for alias, ds in wanted.items()
        if alias not in given
    ]
    return problems


def _load_dataset(
    project_id: str,
    ds: ImportSourceEntry,
    inputs: SetupInputs,
    setups: dict[str, config.DatasetSetup],
) -> str | None:
    """Add a dataset and load its data; return what went wrong, if anything."""
    try:
        if ds.source == "local storage":
            path = inputs.data_files[ds.alias]
            file = config.register_local_dataset(project_id, ds, path)
            data = read_data_file(file.filename, file.sheet_name)
            duckdb_save_table(project_id, data, alias=file.alias, db_name="raw")
        elif ds.source == "SurveyCTO":
            setup = setups.get(ds.alias, config.DatasetSetup())
            form = config.register_surveycto_dataset(project_id, ds, setup)
            SurveyCTOClient(project_id).import_data(form)
        elif ds.alias in build_demo_datasets():
            config._import_demo_dataset(project_id, ds)
        else:
            return "isn't one of the demo's datasets."
    except Exception as e:
        # Boundary with files and servers: any failure means "no data", and is
        # shown to the user as this dataset's problem
        return f"couldn't be loaded: {e}"
    if not _rows(project_id, ds.alias.strip()):
        return "has no rows yet, so the rest can't be tested."
    record_load(project_id, ds.alias.strip())
    return None


def _rows(project_id: str, alias: str) -> int:
    return duckdb_get_table(project_id, alias, "raw").height


def _run_prep(
    project_id: str, prep_steps: dict[str, list[dict]], aliases: set[str]
) -> list[Problem]:
    problems = []
    for alias, steps in prep_steps.items():
        if alias.strip() not in aliases:
            problems.append(Problem("prep", alias, "isn't a dataset in the file."))
            continue
        try:
            config._seed_prep_log(project_id, alias, steps)
            failures = prep_apply_action(project_id, alias)
        except Exception as e:
            # A file edited by hand can hold steps DataSure can't read at all
            problems.append(
                Problem("prep", alias, f"has steps that can't be read: {e}")
            )
            continue
        problems += [Problem("prep", alias, f"{f.step}: {f.reason}") for f in failures]
    return problems


def _set_up_page(project_id: str, page: ProjectPageBundle) -> str | None:
    """Add or replace a report; return why it can't work, if it can't."""
    service = ConfigurationService(project_id)
    saved = service.get_all_configurations()
    names = service.get_page_names()
    name = page.config.get("page_name") or ""
    replacing = name in names
    try:
        # A name the project already uses is kept even if it predates the rule
        checked = CheckConfiguration.model_validate(
            page.config, context=STORED_NAME if replacing else None
        )
    except ValidationError as e:
        return validation_message(e)
    if not replacing and (clash := service.page_name_clash(checked.page_name)):
        return clash
    if problems := field_problems(project_id, checked.to_dict()):
        return " ".join(f"{p.field.saved_as}: {p.reason}" for p in problems)
    if problems := _rule_problems(page):
        return " ".join(problems)

    rows = saved.to_dicts()
    if replacing:
        rows[names.index(name)] = checked.to_dict()
        _clear_page(project_id, name, page)
    else:
        rows.append(checked.to_dict())
    # Not through ConfigurationService: that also writes the page files the
    # running app shares between projects. The app writes them on opening.
    table = _apply_config_schema(pl.DataFrame(rows, infer_schema_length=None))
    duckdb_save_table(project_id, table, alias="check_config", db_name="logs")
    config._write_page_settings(project_id, checked.page_name, page.settings)
    if replacing:
        page = page.model_copy(
            update={"check_tables": {k: v for k, v in page.check_tables.items() if v}}
        )
    config._write_check_tables(project_id, checked.page_name, page)
    return None


def _rule_problems(page: ProjectPageBundle) -> list[str]:
    """Return what DataSure would ignore or can't read in a report's rules.

    A misspelled name would otherwise leave the report without the rule.
    """
    problems = []
    for kind, rows in page.check_tables.items():
        if kind not in CHECK_TABLE_PREFIXES:
            hint = suggest(kind, list(CHECK_TABLE_PREFIXES))
            problems.append(f"There are no rules called '{kind}'.{hint}")
        if not (columns := RULE_COLUMNS.get(kind)):
            continue
        # An older version's extra columns come with their type
        known = {*columns, *page.check_table_schemas.get(kind, {})}
        for number, row in enumerate(rows, 1):
            where = f"{kind} rule {number}"
            for name, value in row.items():
                if name not in known:
                    hint = suggest(name, list(columns))
                    problems.append(f"{where} has no setting '{name}'.{hint}")
                elif name in columns and not _fits(value, columns[name]):
                    problems.append(
                        f"{where}: '{name}' can't be {json.dumps(value)}; it takes "
                        f"{_TAKES[columns[name]]}."
                    )
    return problems


_TAKES = {
    pl.String: "text",
    pl.Boolean: "true or false",
    pl.Int64: "a whole number",
    pl.Float64: "a number",
    pl.List(pl.String): "a list of names",
    pl.List(pl.Float64): "a list of numbers",
}


def _fits(value: object, dtype: pl.DataType) -> bool:
    if value is None:
        return True
    # Polars would take "age" as a list of letters, and true as the number 1
    if isinstance(value, list) != isinstance(dtype, pl.List):
        return False
    if isinstance(value, bool) != (dtype == pl.Boolean):
        return False
    try:
        pl.Series([value], dtype=dtype)
    except (TypeError, pl.exceptions.PolarsError):
        return False
    return True


def _clear_page(project_id: str, page_name: str, page: ProjectPageBundle) -> None:
    """Drop a page's settings and check tables, so the file's replace them.

    Personal view settings stay, and so do decisions about individual records
    unless the file brings its own.
    """
    settings_file = (
        get_cache_path(project_id, "settings")
        / f"page_{name_id(page_name)}_settings.json"
    )
    if settings_file.exists():
        view = read_settings(settings_file).get(VIEW_STATE_KEY)
        write_settings(settings_file, {VIEW_STATE_KEY: view} if view else {})
    for prefix in CHECK_TABLE_PREFIXES:
        if prefix in config.RECORD_LEVEL_TABLE_PREFIXES and not page.check_tables.get(
            prefix
        ):
            continue
        duckdb_remove_table(project_id, check_table_name(prefix, page_name), "logs")


def _run_corrections(
    project_id: str,
    bundle: ProjectConfigBundle,
    old: dict,
    prepped: set[str],
    aliases: set[str],
) -> list[Problem]:
    """Replay the file's corrections, and the project's own on data that changed."""
    processor = CorrectionProcessor(project_id)
    changed = {
        alias: rows
        for alias, rows in bundle.corrections.items()
        if rows != old["corrections"].get(alias)
    }
    problems = []
    for alias in sorted({*changed, *prepped}):
        if alias.strip() not in aliases:
            problems.append(
                Problem("corrections", alias, "isn't a dataset in the file.")
            )
            continue
        missing = {
            c for r in changed.get(alias, ()) for c in REQUIRED_LOG_COLUMNS - set(r)
        }
        if missing:
            reason = f"every correction needs these too: {', '.join(sorted(missing))}."
            problems.append(Problem("corrections", alias, reason))
            continue
        if alias in changed:
            config._seed_correction_log(project_id, alias, changed[alias])
            failures = processor.refresh_corrected_data(alias)
        else:
            failures = processor.refresh_existing_corrected_data(alias)
        problems += [
            Problem("corrections", alias, f"{f.step}: {f.reason}") for f in failures
        ]
    return problems


# --- Saying what changed --- #


def _flags(project_id: str, bundle: ProjectConfigBundle, setup: dict) -> dict:
    """Count what each report in the file flags now, if the project has it."""
    in_file = {page.config.get("page_name", "").strip() for page in bundle.pages}
    return {
        name: flag_counts(project_id, name)
        for name in _pages_by_name(setup)
        if name in in_file
    }


def _compare_flags(was: dict[str, dict], now: dict[str, dict]) -> list[Flags]:
    return [
        Flags(
            report,
            check,
            column,
            was[report].get((check, column), 0) if report in was else None,
            counts.get((check, column), 0),
        )
        for report, counts in now.items()
        for check, column in dict.fromkeys([*counts, *was.get(report, ())])
    ]


def _count(items: list, noun: str) -> str:
    return f"{len(items)} {noun}{'' if len(items) == 1 else 's'}"


def _source(ds: dict) -> str:
    if ds["source"] == "SurveyCTO":
        return f"form {ds['form_id']} on {ds['server']}"
    return Path(ds["filename"] or "").name or ds["source"]


def _compare(
    project_id: str, old: dict, new: dict, bundle: ProjectConfigBundle
) -> list[Change]:
    """Compare the setup before and after, as exported, so nothing is guessed."""
    return [
        *_compare_data(project_id, old, new, bundle),
        *_compare_items(
            "prep",
            old["prep_steps"],
            new["prep_steps"],
            bundle.prep_steps,
            lambda steps: _count(steps, "step"),
        ),
        *_compare_items(
            "reports",
            _pages_by_name(old),
            _pages_by_name(new),
            {p.config.get("page_name", "").strip() for p in bundle.pages},
            lambda page: f"on {page['config']['survey_data_name']}",
        ),
        *_compare_items(
            "corrections",
            old["corrections"],
            new["corrections"],
            bundle.corrections,
            lambda rows: _count(rows, "correction"),
        ),
        *_compare_settings(old, new, bundle),
    ]


def _action(was: object, now: object, in_file: bool) -> str:
    """Name what happens to one item; ``was`` is None if the project lacked it."""
    if was is None:
        return "add"
    if now != was:
        return "replace"
    return "same" if in_file else "keep"


def _pages_by_name(setup: dict) -> dict:
    return {p["config"]["page_name"]: p for p in setup["pages"]}


def _compare_data(
    project_id: str, old: dict, new: dict, bundle: ProjectConfigBundle
) -> Iterator[Change]:
    had = {d["alias"] for d in old["datasets"]}
    in_file = {d.alias.strip(): _source(d.model_dump()) for d in bundle.datasets}
    for ds in new["datasets"]:
        alias, source = ds["alias"], _source(ds)
        detail = f"{_rows(project_id, alias):,} rows from {source}"
        if in_file.get(alias, source) != source:
            detail += f"; the file used {in_file[alias]}"
        yield Change("keep" if alias in had else "add", "data", alias, detail)


def _compare_items(
    part: str,
    was: dict,
    now: dict,
    in_file: Container[str],
    describe: Callable[[Any], str],
) -> Iterator[Change]:
    for item, value in now.items():
        action = _action(was.get(item), value, item in in_file)
        detail = describe(value)
        if action == "replace" and describe(was[item]) != detail:
            detail = f"{describe(was[item])} -> {detail}"
        yield Change(action, part, item, detail)


def _compare_settings(
    old: dict, new: dict, bundle: ProjectConfigBundle
) -> Iterator[Change]:
    if codes := new["missing_codes"]:
        action = _action(
            old["missing_codes"] or None, codes, bool(bundle.missing_codes)
        )
        yield Change(action, "missing codes", "all pages", _count(codes, "code"))
    if report := new["summary_report"]:
        action = _action(
            old["summary_report"] or None, report, bool(bundle.summary_report)
        )
        yield Change(action, "project overview", "settings", "")
