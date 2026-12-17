"""A dataset's data dictionary: its mode, template overlay and workbooks.

The only way the app reads a dataset's dictionary (no Streamlit). Each dataset
has a mode, stored per alias in the import log's ``dictionary`` column:

- **Auto** (SurveyCTO and .dta default): the form's dictionary, from
  ``processing.form_dictionary.build_form_dictionary``; for a local .dta
  file, its own variable and value labels with the inferred types.
- **Auto + template** (SurveyCTO and .dta): Auto with a template overlaid,
  cell by cell. A blank cell keeps the auto value and a filled one replaces
  it; variables the template leaves out keep their auto row; a template
  choice list replaces the auto list of the same name. A filled cell that
  matches the auto value is not marked as from the template, so a pre-filled
  template uploaded unchanged gives the same dictionary. A row naming a form
  question applies to all its columns, as a template downloaded before the
  form's data loads lists questions, not columns.
- **Template** (other uploads): the template itself.
- **None** (other uploads' default): no dictionary.

Templates are Excel workbooks with a Variables sheet (``variable``, ``label``,
``type``, ``choices``, ``relevance``, ``pii``) and a Choices sheet
(``list_name``, ``value``, ``label``). A dataset's template rows are kept in
``dictionary_overlays`` in the project's logs database, by alias.
"""

import copy
import datetime as dt
import io
import logging
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

import duckdb
import polars as pl
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from datasure.processing.form_dictionary import (
    FormDictionary,
    build_form_dictionary,
    sentinels_from_missing_codes,
)
from datasure.processing.pii import ACTIONS as PII_ACTIONS
from datasure.surveycto.codebook import (
    add_sheet,
    choice_list_name,
    choice_rows,
    save_codebook,
)
from datasure.surveycto.pii import FLAGGED
from datasure.surveycto.questions import build_questions
from datasure.surveycto.stats import COLUMNS as STATS_COLUMNS
from datasure.surveycto.stats import stats_rows
from datasure.surveycto.survey import gates, plain_label, rule
from datasure.surveycto.xml_contract import parse_contract
from datasure.surveycto.xpath import UnsupportedExpression, compile_expression
from datasure.utils.dataset_list import SURVEYCTO_SOURCE
from datasure.utils.duckdb_utils import (
    database_path,
    duckdb_delete_rows,
    duckdb_get_table,
    duckdb_table_exists,
    load_missing_codes_from_db,
    load_stata_labels,
)

logger = logging.getLogger(__name__)

# --- Modes -------------------------------------------------------------------

AUTO = "auto"
AUTO_TEMPLATE = "auto_template"
TEMPLATE = "template"
NONE = "none"
MODE_LABELS = {
    AUTO: "Auto",
    AUTO_TEMPLATE: "Auto + template",
    TEMPLATE: "Template",
    NONE: "None",
}
# The modes that need a template.
TEMPLATE_MODES = frozenset({AUTO_TEMPLATE, TEMPLATE})
_AUTO_MODES = (AUTO, AUTO_TEMPLATE)
_UPLOAD_MODES = (NONE, TEMPLATE)


def is_stata_file(filename: str | None) -> bool:
    """Whether ``filename`` is a Stata .dta file, whose labels it carries."""
    return str(filename or "").lower().endswith(".dta")


def has_auto(source: str, filename: str | None = None) -> bool:
    """Whether a dataset has an Auto dictionary: a SurveyCTO form's, or a
    local .dta file's own variable and value labels.
    """
    return source == SURVEYCTO_SOURCE or is_stata_file(filename)


def modes_for(source: str, filename: str | None = None) -> tuple[str, ...]:
    """Return the modes a dataset can use, its default first.

    ``filename`` is a local file's path: a .dta file gets the Auto modes.
    """
    return _AUTO_MODES if has_auto(source, filename) else _UPLOAD_MODES


def default_mode(source: str, filename: str | None = None) -> str:
    """Return a new dataset's mode: Auto for SurveyCTO and .dta files, None
    for other uploads.
    """
    return modes_for(source, filename)[0]


def dataset_mode(source: str, stored: str | None, filename: str | None = None) -> str:
    """Return a dataset's mode: the stored one if the dataset allows it."""
    modes = modes_for(source, filename)
    return stored if stored in modes else modes[0]


# --- The dictionary ----------------------------------------------------------

VARIABLE_FIELDS = (
    "variable",
    "label",
    "type",
    "choices",
    "relevance",
    "pii",
    "pii_action",
)
CHOICE_FIELDS = ("list_name", "value", "label")


@dataclass(frozen=True)
class Variable:
    """One variable's dictionary row.

    ``pii`` is ``"yes"``, ``"no"`` or ``""`` (not known). ``pii_action`` is
    what a de-identified export does with the column (one of
    ``processing.pii.ACTIONS``), ``""`` when not chosen. ``from_template``
    names the fields whose value came from the template.
    """

    variable: str
    label: str = ""
    type: str = ""
    choices: str = ""
    relevance: str = ""
    pii: str = ""
    pii_action: str = ""
    from_template: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ChoiceList:
    """A choice list: its ``(value, label)`` options in order."""

    name: str
    options: tuple[tuple[str, str], ...]
    from_template: bool = False


@dataclass(frozen=True)
class DataDictionary:
    """A dataset's dictionary in its mode.

    ``form`` is the form's own build (Auto modes), which the workbook and
    skip-aware stats come from. ``data`` is the raw data it describes.
    ``issues`` are warnings about the stored template, such as variables no
    longer in the data after a new form version. ``sentinels`` are the
    project's missing codes, which a Template dictionary's stats count apart
    (an Auto one's come with ``form``).
    """

    mode: str
    variables: tuple[Variable, ...]
    choice_lists: tuple[ChoiceList, ...] = ()
    form: FormDictionary | None = field(default=None, compare=False, repr=False)
    data: pl.DataFrame | None = field(default=None, compare=False, repr=False)
    issues: tuple = ()
    sentinels: dict[int, str] = field(default_factory=dict, compare=False)

    def lists(self) -> dict[str, tuple[tuple[str, str], ...]]:
        """Return each choice list's options by name."""
        return {cl.name: cl.options for cl in self.choice_lists}


def auto_dictionary(form: FormDictionary, data: pl.DataFrame | None = None):
    """Return the Auto dictionary of a form's build.

    ``pii`` is ``yes`` for a column the form's rules flag (``contains_pii``
    or ``may_contain_pii``), else ``no``.
    """
    variables = []
    for name, entry in form.dictionary["variables"].items():
        survey = entry["survey"] or {}
        variables.append(
            Variable(
                variable=name,
                label=plain_label(survey.get("question_text") or ""),
                type=survey.get("type") or ("system" if entry.get("system") else ""),
                choices=choice_list_name(survey),
                relevance=rule(gates(survey)) if survey else "",
                pii="yes" if entry["pii"]["status"] in FLAGGED else "no",
            )
        )
    options: dict[str, list[tuple[str, str]]] = {}
    for list_name, value, label in choice_rows(form.dictionary["variables"]):
        options.setdefault(list_name, []).append((str(value), str(label)))
    return DataDictionary(
        AUTO,
        tuple(variables),
        tuple(ChoiceList(name, tuple(opts)) for name, opts in options.items()),
        form=form,
        data=data,
    )


# --- Templates ---------------------------------------------------------------

VARIABLES_SHEET = "Variables"
CHOICES_SHEET = "Choices"
INSTRUCTIONS_SHEET = "Instructions"
ERROR = "error"
WARNING = "warning"
_SHEET_ORDER = {VARIABLES_SHEET: 0, CHOICES_SHEET: 1}
_PII_VALUES = {"yes", "no"}
_NUMERIC_TYPES = {"integer", "decimal"}
# Types a template may use: SurveyCTO's, those inferred for uploads, and
# "system" for columns SurveyCTO adds. The auto dictionary's own types count too.
KNOWN_TYPES = frozenset(
    {
        "text",
        "integer",
        "decimal",
        "select_one",
        "select_multiple",
        "date",
        "datetime",
        "time",
        "calculate",
        "calculate_here",
        "geopoint",
        "geotrace",
        "geoshape",
        "image",
        "audio",
        "video",
        "file",
        "barcode",
        "note",
        "start",
        "end",
        "deviceid",
        "subscriberid",
        "simserial",
        "phonenumber",
        "username",
        "caseid",
        "comments",
        "text_audit",
        "audio_audit",
        "sensor_statistic",
        "sensor_stream",
        "boolean",
        "system",
    }
)
_REF = re.compile(r"\$\{([^}]+)\}")


@dataclass(frozen=True)
class Issue:
    """A problem found in a template, at a sheet and (1-based) row."""

    level: str
    sheet: str
    row: int | None
    message: str

    @property
    def location(self) -> str:
        """Say where the problem is: ``Variables row 4``."""
        return self.sheet if self.row is None else f"{self.sheet} row {self.row}"


@dataclass(frozen=True)
class Template:
    """A template's rows, each a dict of its fields plus its sheet ``row``.

    Blank cells are ``""``. Rows with no ``variable`` (or, on Choices, no
    ``list_name`` or ``value``) are left out.
    """

    variables: tuple[dict, ...] = ()
    choices: tuple[dict, ...] = ()

    def lists(self) -> dict[str, tuple[tuple[str, str], ...]]:
        """Return each choice list's ``(value, label)`` options, in order."""
        options: dict[str, list[tuple[str, str]]] = {}
        for row in self.choices:
            options.setdefault(row["list_name"], []).append(
                (row["value"], row["label"])
            )
        return {name: tuple(opts) for name, opts in options.items()}

    def rows_by_variable(self) -> dict[str, dict]:
        """Return each variable's first row."""
        rows: dict[str, dict] = {}
        for row in self.variables:
            rows.setdefault(row["variable"], row)
        return rows


@dataclass(frozen=True)
class CheckReport:
    """What checking a template found; ``template`` is ``None`` if unreadable."""

    issues: tuple[Issue, ...]
    template: Template | None

    @property
    def errors(self) -> list[Issue]:
        """The issues that stop the template being saved."""
        return [i for i in self.issues if i.level == ERROR]

    @property
    def warnings(self) -> list[Issue]:
        """The issues that allow saving."""
        return [i for i in self.issues if i.level == WARNING]

    @property
    def ok(self) -> bool:
        """Whether the template can be saved: it was read and has no errors."""
        return self.template is not None and not self.errors


def _text(value) -> str:
    """Return a cell's value as text: whole numbers without ``.0``."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    return str(value).strip()


def _sheet_rows(book, name: str) -> tuple[list[str], list] | None:
    """Return a sheet's header and its rows, or ``None`` without the sheet."""
    title = next(
        (t for t in book.sheetnames if t.strip().lower() == name.lower()), None
    )
    if title is None:
        return None
    rows = list(book[title].iter_rows(values_only=True))
    if not rows:
        return [], []
    return [_text(h).lower() for h in rows[0]], rows[1:]


def _records(header: list[str], rows: list, fields: tuple[str, ...]) -> list[dict]:
    """Return each non-blank row as ``{field: text, "row": n}``."""
    index = {name: header.index(name) for name in fields if name in header}
    records = []
    for number, row in enumerate(rows, start=2):
        cells = {
            name: _text(row[i]) if i < len(row) else "" for name, i in index.items()
        }
        if any(cells.values()):
            records.append({**dict.fromkeys(fields, ""), **cells, "row": number})
    return records


def _structure_issues(variables, choices) -> list[Issue]:
    """Return the problems that stop a template being read."""
    issues = []
    if variables is None:
        issues.append(
            Issue(ERROR, VARIABLES_SHEET, None, "The template has no Variables sheet.")
        )
    elif "variable" not in variables[0]:
        issues.append(
            Issue(
                ERROR,
                VARIABLES_SHEET,
                1,
                "The Variables sheet has no `variable` column.",
            )
        )
    if (
        choices is not None
        and choices[1]
        and not {"list_name", "value"} <= set(choices[0])
    ):
        issues.append(
            Issue(
                ERROR,
                CHOICES_SHEET,
                1,
                "The Choices sheet needs `list_name` and `value` columns.",
            )
        )
    return issues


def read_template(data: bytes) -> tuple[Template | None, list[Issue]]:
    """Read a template workbook; return it (``None`` if unreadable) and issues.

    The Choices sheet is optional. A row with no ``variable`` (or on
    Choices, no ``list_name`` or ``value``) is left out with a warning.
    """
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (OSError, KeyError, ValueError, InvalidFileException, zipfile.BadZipFile):
        # Shown as the check report's error; the reason is only logged.
        logger.warning("Could not read a dictionary template", exc_info=True)
        return None, [
            Issue(
                ERROR,
                "Workbook",
                None,
                "DataSure can't read this file as an Excel workbook (.xlsx).",
            )
        ]
    variables = _sheet_rows(book, VARIABLES_SHEET)
    choices = _sheet_rows(book, CHOICES_SHEET)
    issues = _structure_issues(variables, choices)
    if issues:
        return None, issues
    variable_rows, choice_rows_ = [], []
    for record in _records(*(variables or ([], [])), VARIABLE_FIELDS):
        if record["variable"]:
            variable_rows.append(record)
        else:
            issues.append(
                Issue(
                    WARNING,
                    VARIABLES_SHEET,
                    record["row"],
                    "This row has no variable, so DataSure ignores it.",
                )
            )
    for record in _records(*(choices or ([], [])), CHOICE_FIELDS):
        if record["list_name"] and record["value"]:
            choice_rows_.append(record)
        else:
            issues.append(
                Issue(
                    WARNING,
                    CHOICES_SHEET,
                    record["row"],
                    "This row needs a list_name and a value, so DataSure ignores it.",
                )
            )
    return Template(tuple(variable_rows), tuple(choice_rows_)), issues


def _is_number(code: str) -> bool:
    try:
        float(code)
    except ValueError:
        return False
    return True


def _known_columns(columns: Mapping | None, auto: DataDictionary | None) -> set | None:
    """Return the variables the data or form has, ``None`` when neither is known."""
    if columns is None and auto is None:
        return None
    known = set(columns or ())
    if auto is not None:
        known |= {v.variable for v in auto.variables}
        known |= set(_question_columns(auto))
    return known


def _form_columns(auto: DataDictionary | None) -> dict[str, dict]:
    """Return the form's entry for each column, empty without a form."""
    if auto is None or auto.form is None:
        return {}
    return auto.form.dictionary["variables"]


def _question_columns(auto: DataDictionary | None) -> dict[str, list[Variable]]:
    """Return the auto rows of each form question's columns, by question."""
    columns = _form_columns(auto)
    by_question: dict[str, list[Variable]] = {}
    for variable in auto.variables if columns else ():
        question = (columns.get(variable.variable) or {}).get("question")
        if question:
            by_question.setdefault(question, []).append(variable)
    return by_question


def _row_question(
    name: str, columns: dict[str, dict], questions: Mapping
) -> str | None:
    """Return the form question a template row describes, or ``None``.

    A row names a column (``tools_1``) or, as a template downloaded before
    the form's data loads does, a question with columns of other names
    (``tools``), which it describes as a whole.
    """
    if name in columns:
        return columns[name].get("question") or None
    return name if name in questions else None


def _repeat_chains(form: FormDictionary) -> dict[str, list[str]]:
    """Return each question's enclosing repeats, outermost first."""
    repeats = {
        q["repeat_group_name"] for q in form.questions if q["type"] == "repeat_count"
    }
    return {
        q["variable_name"]: [g for g in q["group_path"] if g in repeats]
        for q in form.questions
    }


def _names(refs) -> str:
    return ", ".join(f"${{{n}}}" for n in sorted(refs))


def _question_ref_issue(
    refs: set[str], chains: dict[str, list[str]], question: str
) -> str | None:
    """Say why a question's relevance can't read ``refs``, as the stats would.

    The stats read questions, not columns, and only those in the question's
    own repeats or outside them.
    """
    unknown = refs - set(chains)
    if unknown:
        return f"{_names(unknown)} isn't a question in the form"
    own = chains.get(question, [])
    outside = {n for n in refs if chains[n] != own[: len(chains[n])]}
    if outside:
        return f"{_names(outside)} sits in a repeat that doesn't enclose `{question}`"
    return None


def _relevance_issue(
    relevance: str,
    known: set | None,
    chains: dict[str, list[str]] | None = None,
    question: str | None = None,
) -> str | None:
    """Say why a relevance can't be read, or ``None`` when it can.

    With ``chains`` (a form's repeats) and the column's ``question``, the
    names it reads must be the form's questions; otherwise, ``known`` columns.
    """
    try:
        compile_expression(relevance)
    except UnsupportedExpression as e:
        return str(e)
    refs = set(_REF.findall(relevance)) - {"."}
    if chains is not None and question:
        return _question_ref_issue(refs, chains, question)
    if known is not None and refs - known:
        return f"{_names(refs - known)} isn't in the data"
    return None


def _variable_issues(
    template: Template,
    columns: Mapping | None,
    auto: DataDictionary | None,
    defined_lists: set[str] | None,
) -> list[Issue]:
    known = _known_columns(columns, auto)
    # Auto + template drops a variable the form lacks; a Template keeps it.
    fate = (
        "so DataSure leaves it out"
        if auto is not None
        else "so it has no summary stats"
    )
    known_types = KNOWN_TYPES | {v.type for v in (auto.variables if auto else ())}
    columns_of_form = _form_columns(auto)
    question_columns = _question_columns(auto)
    chains = _repeat_chains(auto.form) if columns_of_form else None
    first: dict[str, int] = {}
    issues = []

    def add(level: str, row: dict, message: str) -> None:
        issues.append(Issue(level, VARIABLES_SHEET, row["row"], message))

    for row in template.variables:
        name = row["variable"]
        if name in first:
            add(
                ERROR,
                row,
                f"`{name}` is listed more than once (first on row {first[name]}).",
            )
            continue
        first[name] = row["row"]
        if (
            defined_lists is not None
            and row["choices"]
            and row["choices"] not in defined_lists
        ):
            add(
                ERROR,
                row,
                f"Choice list `{row['choices']}` isn't in the Choices sheet.",
            )
        if known is not None and name not in known:
            add(
                WARNING,
                row,
                f"`{name}` isn't in the data or the form, {fate}.",
            )
        if row["type"] and row["type"] not in known_types:
            add(
                WARNING,
                row,
                f"Type `{row['type']}` isn't one DataSure knows; it's kept as written.",
            )
        question = _row_question(name, columns_of_form, question_columns)
        reason = row["relevance"] and _relevance_issue(
            row["relevance"], known, chains, question
        )
        if reason:
            add(
                WARNING,
                row,
                f"DataSure can't read this relevance ({reason}), so summary "
                f"stats count every row for `{name}`.",
            )
        if row["pii"] and row["pii"].lower() not in _PII_VALUES:
            add(WARNING, row, "pii must be yes or no, so DataSure ignores this value.")
        if row["pii_action"] and row["pii_action"].strip().lower() not in PII_ACTIONS:
            add(
                WARNING,
                row,
                f"pii_action must be one of {', '.join(PII_ACTIONS)}, so DataSure "
                "ignores this value.",
            )
    return issues


def _numeric_list_users(
    template: Template, columns: Mapping | None, auto: DataDictionary | None
) -> dict[str, list[str]]:
    """Return the numeric variables that use each list, template applied.

    A select_multiple's binary columns hold 0 or 1 whatever its codes are, so
    they don't count.
    """
    rows = template.rows_by_variable()
    autos = {v.variable: v for v in (auto.variables if auto else ())}
    binaries = {c for c, e in _form_columns(auto).items() if "choice_value" in e}
    users: dict[str, list[str]] = {}
    for name in [*autos, *(n for n in rows if n not in autos)]:
        if name in binaries:
            continue
        row, base = rows.get(name, {}), autos.get(name, Variable(name))
        list_name = row.get("choices") or base.choices
        dtype = (columns or {}).get(name)
        numeric = (row.get("type") or base.type) in _NUMERIC_TYPES or (
            dtype is not None and dtype.is_numeric()
        )
        if list_name and numeric:
            users.setdefault(list_name, []).append(name)
    return users


def _choice_issues(
    template: Template, columns: Mapping | None, auto: DataDictionary | None
) -> list[Issue]:
    users = _numeric_list_users(template, columns, auto)
    first: dict[tuple[str, str], int] = {}
    issues = []
    for row in template.choices:
        list_name, code = row["list_name"], row["value"]
        if (list_name, code) in first:
            issues.append(
                Issue(
                    ERROR,
                    CHOICES_SHEET,
                    row["row"],
                    f"Code `{code}` is repeated in list `{list_name}` "
                    f"(first on row {first[list_name, code]}).",
                )
            )
            continue
        first[list_name, code] = row["row"]
        numeric = users.get(list_name)
        if numeric and not _is_number(code):
            names = ", ".join(f"`{n}`" for n in numeric)
            subject = (
                f"variable {names} uses"
                if len(numeric) == 1
                else f"variables {names} use"
            )
            issues.append(
                Issue(
                    ERROR,
                    CHOICES_SHEET,
                    row["row"],
                    f"Code `{code}` in list `{list_name}` isn't a number, but "
                    f"numeric {subject} the list.",
                )
            )
    return issues


# Fields every column of a question shares: the stats count a question with
# one relevance, list and type, whichever of its columns a template sets them on.
_QUESTION_FIELDS = ("type", "choices", "relevance")


def _question_overrides(
    template: Template, auto: DataDictionary | None
) -> tuple[dict[str, dict[str, str]], list[Issue]]:
    """Return the template's question-wide values and the conflicts among them.

    A value counts when it differs from its column's auto value, so a
    pre-filled row left as it was doesn't conflict with a sibling's change.
    The first column's value wins; each later column of the same question
    that sets another value is an error.
    """
    columns = _form_columns(auto)
    autos = {v.variable: v for v in (auto.variables if auto else ())}
    question_columns = _question_columns(auto)
    overrides: dict[str, dict[str, str]] = {}
    seen: dict[tuple[str, str], dict] = {}
    issues = []
    for row in template.rows_by_variable().values():
        name = row["variable"]
        question = _row_question(name, columns, question_columns)
        # A question row compares with its first column, as they share these.
        base = autos.get(name) if name in columns else None
        if question and name not in columns:
            base = question_columns[question][0]
        if not question or base is None:
            continue
        for field_name in _QUESTION_FIELDS:
            value = row[field_name]
            if not value or value == getattr(base, field_name):
                continue
            first = seen.setdefault((question, field_name), row)
            shared = overrides.setdefault(question, {})
            if first is row:
                shared[field_name] = value
            elif shared[field_name] != value:
                issues.append(
                    Issue(
                        ERROR,
                        VARIABLES_SHEET,
                        row["row"],
                        f"`{name}` and `{first['variable']}` (row {first['row']}) "
                        f"are columns of the question `{question}`, so they need "
                        f"the same {field_name}.",
                    )
                )
    return overrides, issues


def _sorted(issues: list[Issue]) -> tuple[Issue, ...]:
    """Errors first, then by sheet and row."""
    return tuple(
        sorted(
            issues,
            key=lambda i: (i.level != ERROR, _SHEET_ORDER.get(i.sheet, -1), i.row or 0),
        )
    )


def check_overlay(
    template: Template,
    columns: Mapping | None = None,
    auto: DataDictionary | None = None,
    *,
    form_unknown: bool = False,
) -> tuple[Issue, ...]:
    """Check a template against the data's columns and the auto dictionary.

    Errors: a template with no rows, duplicate variables, a choice list used
    but not defined (an auto list counts as defined), columns of one form
    question given different types, lists or relevance, a code repeated
    within a list, and non-numeric codes in a list a numeric variable uses.
    Warnings: variables not in the data or form, unknown types, relevance
    DataSure can't read, and pii values other than yes or no. ``columns``
    maps each data column to its Polars type; without it or ``auto``, only
    the template itself is checked. ``form_unknown`` says the dataset has a
    form whose lists aren't known yet (a SurveyCTO dataset not loaded), so
    no list counts as undefined.
    """
    defined = (
        None
        if form_unknown
        else set(template.lists()) | set(auto.lists() if auto else {})
    )
    empty = (
        [Issue(ERROR, VARIABLES_SHEET, None, "The template has no variables or lists.")]
        if not template.variables and not template.choices
        else []
    )
    return _sorted(
        empty
        + _variable_issues(template, columns, auto, defined)
        + _question_overrides(template, auto)[1]
        + _choice_issues(template, columns, auto)
    )


def check_template(
    data: bytes,
    columns: Mapping | None = None,
    auto: DataDictionary | None = None,
    *,
    form_unknown: bool = False,
) -> CheckReport:
    """Read and check a template workbook, reporting every issue at once.

    The other arguments are as for :func:`check_overlay`.
    """
    template, issues = read_template(data)
    if template is None:
        return CheckReport(_sorted(issues), None)
    found = check_overlay(template, columns, auto, form_unknown=form_unknown)
    return CheckReport(_sorted([*issues, *found]), template)


# --- Overlays: storage -------------------------------------------------------

OVERLAY_TABLE = "dictionary_overlays"
_OVERLAY_COLUMNS = (
    "variable",
    "label",
    "type",
    "choices",
    "relevance",
    "pii",
    "pii_action",
    "list_name",
    "value",
)


def _ensure_overlay_table(conn: duckdb.DuckDBPyConnection) -> None:
    columns = ", ".join(f"{name} VARCHAR" for name in _OVERLAY_COLUMNS)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {OVERLAY_TABLE} "
        f"(alias VARCHAR, sheet VARCHAR, row INTEGER, {columns})"
    )
    # Tables made before pii_action existed.
    conn.execute(
        f"ALTER TABLE {OVERLAY_TABLE} ADD COLUMN IF NOT EXISTS pii_action VARCHAR"
    )


def save_overlay(project_id: str, alias: str, template: Template) -> None:
    """Keep a dataset's template rows, replacing any it had."""
    rows = [
        [alias, VARIABLES_SHEET, r["row"], *(r.get(c, "") for c in VARIABLE_FIELDS)]
        + ["", ""]
        for r in template.variables
    ] + [
        [alias, CHOICES_SHEET, r["row"], "", r["label"], "", "", "", "", ""]
        + [r["list_name"], r["value"]]
        for r in template.choices
    ]
    with duckdb.connect(database_path(project_id, "logs")) as conn:
        _ensure_overlay_table(conn)
        conn.execute(f"DELETE FROM {OVERLAY_TABLE} WHERE alias = ?", [alias])
        if rows:
            placeholders = ", ".join("?" * (3 + len(_OVERLAY_COLUMNS)))
            conn.executemany(
                f"INSERT INTO {OVERLAY_TABLE} "
                f"(alias, sheet, row, {', '.join(_OVERLAY_COLUMNS)}) "
                f"VALUES ({placeholders})",
                rows,
            )


def load_overlay(project_id: str, alias: str) -> Template | None:
    """Return a dataset's stored template, or ``None`` when it has none.

    A template with no rows at all is stored as nothing, so it reads back as
    ``None``.
    """
    if not duckdb_table_exists(project_id, OVERLAY_TABLE, "logs"):
        return None
    with duckdb.connect(database_path(project_id, "logs")) as conn:
        _ensure_overlay_table(conn)
        rows = conn.execute(
            f"SELECT sheet, row, {', '.join(_OVERLAY_COLUMNS)} FROM {OVERLAY_TABLE} "
            "WHERE alias = ? ORDER BY sheet DESC, row",
            [alias],
        ).fetchall()
    if not rows:
        return None
    variables, choices = [], []
    for sheet, number, *values in rows:
        cells = dict(zip(_OVERLAY_COLUMNS, values, strict=True))
        if sheet == VARIABLES_SHEET:
            variables.append(
                {c: cells[c] or "" for c in VARIABLE_FIELDS} | {"row": number}
            )
        else:
            choices.append({c: cells[c] or "" for c in CHOICE_FIELDS} | {"row": number})
    return Template(tuple(variables), tuple(choices))


def delete_overlay(project_id: str, alias: str) -> None:
    """Delete a dataset's template rows, if it has any."""
    if duckdb_table_exists(project_id, OVERLAY_TABLE, "logs"):
        duckdb_delete_rows(
            project_id=project_id,
            alias=OVERLAY_TABLE,
            db_name="logs",
            column="alias",
            value=alias,
        )


# --- Overlays: merging -------------------------------------------------------


def _pii(value: str) -> str:
    """Return a template pii cell as ``yes``/``no``, ``""`` if blank or invalid."""
    value = value.strip().lower()
    return value if value in _PII_VALUES else ""


def _cell(row: dict, name: str) -> str:
    value = row.get(name, "")
    if name == "pii":
        return _pii(value)
    if name == "pii_action":
        value = value.strip().lower()
        return value if value in PII_ACTIONS else ""
    return value


def apply_overlay(auto: DataDictionary, template: Template) -> DataDictionary:
    """Return Auto + template: ``template`` overlaid on ``auto`` cell by cell.

    A blank cell keeps the auto value and a filled one replaces it, marked
    as from the template unless it equals the auto value. Variables the
    template leaves out keep their auto row; variables not in ``auto`` are
    left out. A row naming a form question whose columns have other names
    (``tools`` for ``tools_1``, ``plot_size`` for ``plot_size_1``) applies to
    each column without a row of its own. A template list replaces the auto
    list of the same name; new lists are added after the auto ones. A type,
    list or relevance set on one column of a form question applies to all
    its columns, as the stats count the question (see
    :func:`_question_overrides`).
    """
    template_lists = template.lists()
    lists = [
        ChoiceList(
            cl.name, template_lists[cl.name], template_lists[cl.name] != cl.options
        )
        if cl.name in template_lists
        else cl
        for cl in auto.choice_lists
    ]
    auto_names = set(auto.lists())
    lists += [
        ChoiceList(name, options, True)
        for name, options in template_lists.items()
        if name not in auto_names
    ]
    rows = template.rows_by_variable()
    columns = _form_columns(auto)
    overrides, _ = _question_overrides(template, auto)
    variables = []
    for variable in auto.variables:
        question = (columns.get(variable.variable) or {}).get("question")
        row = rows.get(variable.variable)
        if row is None and question and question not in columns:
            # A question row describes each of its columns.
            row = rows.get(question)
        shared = overrides.get(question, {}) if question else {}
        if row is None and not shared:
            variables.append(variable)
            continue
        cells = {name: _cell(row or {}, name) for name in VARIABLE_FIELDS[1:]}
        cells.update(shared)
        changed = {
            name: value
            for name, value in cells.items()
            if value and value != getattr(variable, name)
        }
        variables.append(replace(variable, **changed, from_template=frozenset(changed)))
    return replace(
        auto, mode=AUTO_TEMPLATE, variables=tuple(variables), choice_lists=tuple(lists)
    )


def template_dictionary(
    template: Template, data: pl.DataFrame | None = None
) -> DataDictionary:
    """Return the Template dictionary: the template itself, every value marked."""
    variables = []
    for row in template.rows_by_variable().values():
        values = {name: _cell(row, name) for name in VARIABLE_FIELDS[1:]}
        variables.append(
            Variable(
                row["variable"],
                **values,
                from_template=frozenset(n for n, v in values.items() if v),
            )
        )
    return DataDictionary(
        TEMPLATE,
        tuple(variables),
        tuple(ChoiceList(n, o, True) for n, o in template.lists().items()),
        data=data,
    )


def preview_frames(dictionary: DataDictionary) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Return the dictionary's variables and choices as tables to show.

    ``from_template`` lists the fields (or, for choices, says ``yes`` for
    the lists) that came from the template.
    """
    variables = pl.DataFrame(
        [
            {name: getattr(v, name) for name in VARIABLE_FIELDS}
            | {
                "from_template": ", ".join(
                    n for n in VARIABLE_FIELDS if n in v.from_template
                )
            }
            for v in dictionary.variables
        ],
        schema=dict.fromkeys([*VARIABLE_FIELDS, "from_template"], pl.String),
    )
    choices = pl.DataFrame(
        [
            {
                "list_name": cl.name,
                "value": value,
                "label": label,
                "from_template": "yes" if cl.from_template else "",
            }
            for cl in dictionary.choice_lists
            for value, label in cl.options
        ],
        schema=dict.fromkeys([*CHOICE_FIELDS, "from_template"], pl.String),
    )
    return variables, choices


# --- The dictionary workbook -------------------------------------------------

TEMPLATE_BASIS = "template"


def _pii_block(pii: str) -> dict:
    """Return the PII block a template's yes or no gives a column."""
    status = "contains_pii" if pii == "yes" else "cleared_by_template"
    return {"status": status, "basis": [TEMPLATE_BASIS]}


def _choices(options: tuple[tuple[str, str], ...]) -> list[dict] | None:
    return [{"value": v, "label": label} for v, label in options] or None


def _set_list(survey: dict, name: str, options: tuple) -> None:
    survey.update(choice_list=name or None, choices=_choices(options))
    survey["choices_withheld"] = None


def _value_labels(entry: dict, options: tuple) -> list[dict] | None:
    """Return a column's value labels from its list's options."""
    if "choice_value" in entry:
        label = dict(options).get(entry["choice_value"], "(not in the list)")
        return [{"value": "1", "label": label}, {"value": "0", "label": "not chosen"}]
    return [{"value": v, "label": label} for v, label in options] or None


def _repeat_depth(question: dict, repeats: set[str]) -> int:
    return sum(1 for group in question.get("group_path", []) if group in repeats)


def _overlay_question(
    question: dict, variable: Variable, lists: dict, list_changed: bool, depth: int
) -> None:
    """Give a question the template's relevance and choice list, for the stats."""
    if "relevance" in variable.from_template:
        question.update(relevance=variable.relevance, group_relevances=[])
        question["gates"] = [
            {"group": None, "relevance": variable.relevance, "repeat_depth": depth}
        ]
    if list_changed:
        _set_list(question, variable.choices, lists.get(variable.choices, ()))
    if "type" in variable.from_template:
        question["type"] = variable.type


def _overlaid_form(
    dictionary: DataDictionary, form: FormDictionary
) -> tuple[dict, list[dict]]:
    """Return the form's dictionary and stats with the template's values applied.

    Labels, types, choice lists, relevance and PII flags marked as from the
    template replace the form's. A column's relevance or list applies to its
    question, so the summary stats are counted again with them.
    """
    template_lists = {cl.name for cl in dictionary.choice_lists if cl.from_template}
    if not template_lists and not any(v.from_template for v in dictionary.variables):
        return form.dictionary, form.stats
    built = copy.deepcopy(form.dictionary)
    questions = copy.deepcopy(form.questions)
    by_name = {q["variable_name"]: q for q in questions}
    repeats = {q["repeat_group_name"] for q in questions if q["type"] == "repeat_count"}
    lists = dictionary.lists()
    for variable in dictionary.variables:
        entry = built["variables"][variable.variable]
        marked = variable.from_template
        list_changed = "choices" in marked or variable.choices in template_lists
        if marked - {"pii", "pii_action"} or list_changed:
            survey = entry["survey"] = entry["survey"] or {
                "group_path": "",
                "relevance": None,
                "group_relevances": [],
            }
            if "label" in marked:
                survey["question_text"] = variable.label
            if "type" in marked:
                survey["type"] = variable.type
            if "relevance" in marked:
                survey.update(relevance=variable.relevance, group_relevances=[])
            if list_changed:
                options = lists.get(variable.choices, ())
                _set_list(survey, variable.choices, options)
                entry["value_labels"] = _value_labels(entry, options)
        if "pii" in marked:
            entry["pii"] = _pii_block(variable.pii)
        question = by_name.get(entry["question"])
        if question is not None:
            _overlay_question(
                question,
                variable,
                lists,
                list_changed,
                _repeat_depth(question, repeats),
            )
    stats = stats_rows(form.table, questions, built, form.sentinels)
    return built, stats


class _UploadRow:
    """The evaluation context of one column on one row of an upload."""

    def __init__(self, values: dict[str, list], row: int, own):
        self.values, self.row, self.own = values, row, own

    def ref(self, name: str):
        if name == ".":
            return self.own
        if name not in self.values:
            raise UnsupportedExpression(f"${{{name}}} is not a column in the data")
        return self.values[name][self.row]

    def index(self) -> int:
        raise UnsupportedExpression("index() outside a repeat")


def _plain(value):
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    return value


def _eligible(relevance: str, values: dict[str, list], column: str, n_rows: int):
    """Return (per-row eligibility, evaluated, note) for an upload's column."""
    if not relevance:
        return [True] * n_rows, True, ""
    try:
        fn = compile_expression(relevance)
        own = values[column]
        return (
            [bool(fn(_UploadRow(values, r, own[r]))) for r in range(n_rows)],
            True,
            "",
        )
    except UnsupportedExpression as e:
        # Reported in the stats' eligibility_note, as the form's stats do.
        logger.debug("Relevance %r not evaluated for %s: %s", relevance, column, e)
        return [True] * n_rows, False, f"{e}; counted over all rows"


def _sentinel_codes(sentinels: dict[int, str]) -> dict:
    """Return the missing codes as numbers and as text, as the form's stats do."""
    return {
        **{c: m for c, m in sentinels.items() if isinstance(c, int)},
        **{str(c): m for c, m in sentinels.items()},
    }


def _counts(column: list, eligible: list[bool], codes: dict) -> dict:
    """Count a column's eligible answers, missing codes, gaps and stray values."""
    hits: dict = {}
    answered = missing = outside = 0
    for v, ok in zip(column, eligible, strict=True):
        if v is None:
            missing += ok
        elif not ok:
            outside += 1
        elif (
            isinstance(v, (int, float, str)) and not isinstance(v, bool) and v in codes
        ):
            hits[v] = hits.get(v, 0) + 1
        else:
            answered += 1
    return {
        "answered": answered,
        "hits": hits,
        "missing": missing,
        "outside": outside,
    }


def _template_codebook(dictionary: DataDictionary) -> tuple[dict, list[dict]]:
    """Return a Template dictionary as the workbook's dictionary and stats.

    Stats count only the rows where the template's relevance holds, as for
    a form, with the project's missing codes counted apart from the answers;
    a column with no pii in the template is ``not_checked``.
    """
    data = dictionary.data if dictionary.data is not None else pl.DataFrame()
    values = {
        name: [_plain(v) for v in column]
        for name, column in data.to_dict(as_series=False).items()
    }
    arrow_schema = data.to_arrow().schema
    codes = _sentinel_codes(dictionary.sentinels)
    lists = dictionary.lists()
    n_rows = data.height
    variables, stats = {}, []
    for variable in dictionary.variables:
        options = lists.get(variable.choices, ())
        in_data = variable.variable in values
        pii = (
            _pii_block(variable.pii)
            if variable.pii
            else {"status": "not_checked", "basis": ["no form"]}
        )
        column = values.get(variable.variable, [])
        non_null = sum(v is not None for v in column)
        variables[variable.variable] = {
            "question": None,
            "survey": {
                "question_text": variable.label,
                "type": variable.type,
                "relevance": variable.relevance or None,
                "group_relevances": [],
                "group_path": "",
                "choice_list": variable.choices or None,
                "choices": _choices(options),
                "choices_withheld": None,
            },
            "value_labels": _value_labels({}, options) or [],
            "parquet": {
                "arrow_type": str(arrow_schema.field(variable.variable).type)
                if in_data
                else ""
            },
            "non_null_count": non_null if in_data else "",
            "missing_rate": round(1 - non_null / n_rows, 4)
            if in_data and n_rows
            else "",
            "pii": pii,
        }
        if not in_data:
            continue
        eligible, evaluated, note = _eligible(
            variable.relevance, values, variable.variable, n_rows
        )
        counts = _counts(column, eligible, codes)
        labels = dict(options)
        row: dict = dict.fromkeys(STATS_COLUMNS, "")
        row.update(
            variable=variable.variable,
            type=variable.type,
            pii_status=pii["status"],
            relevance=variable.relevance,
            eligibility_evaluated=evaluated,
            eligibility_note=note,
            rows=n_rows,
            eligible=sum(eligible),
            skipped_by_logic=n_rows - sum(eligible),
            answered=counts["answered"],
            sentinel=sum(counts["hits"].values()),
            sentinel_detail="; ".join(
                f"{c} {labels.get(str(c), codes[c])}: {n}"
                for c, n in sorted(counts["hits"].items(), key=str)
            ),
            missing_when_eligible=counts["missing"],
            answered_when_skipped=counts["outside"],
            n_valid=counts["answered"],
        )
        stats.append(row)
    return {"variables": variables}, stats


def dictionary_workbook(
    dictionary: DataDictionary, final: dict[str, dict] | None = None
) -> bytes:
    """Return the dictionary workbook to share, with template values applied.

    Sheets: Instructions, Variables, Choices and Summary stats, as
    ``form_dictionary.dictionary_xlsx`` writes them. ``final``
    (``replication.codebook.final_columns``) adds each column's Stata name
    and final-data counts to Variables.
    """
    if dictionary.form is not None:
        built, stats = _overlaid_form(dictionary, dictionary.form)
    else:
        built, stats = _template_codebook(dictionary)
    buffer = io.BytesIO()
    save_codebook(buffer, built, stats, final)
    return buffer.getvalue()


# --- A dataset's dictionary --------------------------------------------------


def _import_entry(project_id: str, alias: str) -> dict | None:
    import_log = duckdb_get_table(project_id, "import_log", "logs")
    if import_log.is_empty() or "alias" not in import_log.columns:
        return None
    rows = import_log.filter(pl.col("alias") == alias).to_dicts()
    return rows[0] if rows else None


def stored_mode(project_id: str, alias: str) -> str:
    """Return a dataset's mode from the import log.

    A dataset not in the import log is treated as SurveyCTO, so a stored
    form definition still gives it a dictionary.
    """
    return _entry_mode(_import_entry(project_id, alias) or {})


def _entry_mode(entry: dict) -> str:
    return dataset_mode(
        entry.get("source") or SURVEYCTO_SOURCE,
        entry.get("dictionary"),
        entry.get("filename"),
    )


def _raw(project_id: str, alias: str) -> pl.DataFrame:
    return duckdb_get_table(project_id, alias, "raw")


def dataset_dictionary(
    project_id: str,
    alias: str,
    raw: pl.DataFrame | None = None,
    missing_codes: pl.DataFrame | None = None,
    mode: str | None = None,
) -> DataDictionary | None:
    """Return a dataset's dictionary in its mode, or ``None`` without one.

    ``raw`` and ``missing_codes`` are read from the project when not given,
    and ``mode`` from the import log. Auto modes need a stored form
    definition, or for a local .dta file, its labels kept at import; Template
    needs a stored template.
    """
    entry = _import_entry(project_id, alias) or {}
    mode = mode or _entry_mode(entry)
    if mode == NONE:
        return None
    raw = _raw(project_id, alias) if raw is None else raw
    if not raw.columns:
        return None
    template = load_overlay(project_id, alias) if mode in TEMPLATE_MODES else None
    if mode == TEMPLATE and template is None:
        return None
    if missing_codes is None:
        missing_codes = load_missing_codes_from_db(project_id)
    if mode == TEMPLATE:
        return replace(
            template_dictionary(template, raw),
            issues=check_overlay(template, raw.schema),
            sentinels=sentinels_from_missing_codes(missing_codes),
        )
    if entry.get("source") != SURVEYCTO_SOURCE and is_stata_file(entry.get("filename")):
        auto = replace(
            stata_dictionary(raw, load_stata_labels(project_id, alias)),
            sentinels=sentinels_from_missing_codes(missing_codes),
        )
    else:
        form = build_form_dictionary(project_id, alias, raw, missing_codes)
        if form is None:
            return None
        auto = auto_dictionary(form, raw)
    if template is None:
        return auto
    return replace(
        apply_overlay(auto, template),
        issues=check_overlay(template, raw.schema, auto),
    )


def dictionary_for(
    mode: str,
    auto: DataDictionary | None,
    template: Template | None,
    data: pl.DataFrame | None = None,
) -> DataDictionary | None:
    """Return the dictionary ``mode`` gives from its parts, ``None`` for none.

    Auto + template without a template is Auto; Template without one is
    nothing.
    """
    if mode == AUTO:
        return auto
    if mode == AUTO_TEMPLATE:
        if template is None or auto is None:
            return auto
        return apply_overlay(auto, template)
    if mode == TEMPLATE and template is not None:
        return template_dictionary(template, data)
    return None


# --- The pre-filled template -------------------------------------------------

_TEMPLATE_INSTRUCTIONS = [
    [VARIABLES_SHEET, "", "One row per variable. Only the variable column is required"],
    [VARIABLES_SHEET, "variable", "Column name in the data, exactly as it appears"],
    [VARIABLES_SHEET, "label", "Label: what the variable holds"],
    [
        VARIABLES_SHEET,
        "type",
        "Type, as in SurveyCTO: text, integer, decimal, select_one, "
        "select_multiple, date, datetime...",
    ],
    [VARIABLES_SHEET, "choices", "Name of the variable's list in the Choices sheet"],
    [
        VARIABLES_SHEET,
        "relevance",
        "When the variable is asked, in SurveyCTO syntax, such as ${consent} = 1. "
        "Summary stats count only the rows where it holds",
    ],
    [
        VARIABLES_SHEET,
        "pii",
        "yes or no: whether the variable holds personal information. Overrides "
        "DataSure's rule-based flag",
    ],
    [
        VARIABLES_SHEET,
        "pii_action",
        "What a de-identified export does with the variable: "
        f"{', '.join(PII_ACTIONS)}. Blank masks a variable flagged as personal "
        "information and keeps the others. A choice made in Prepare Data > "
        "PII review replaces this one",
    ],
    [CHOICES_SHEET, "", "One row per code of each choice list"],
    [CHOICES_SHEET, "list_name", "The list's name, as the Variables sheet names it"],
    [CHOICES_SHEET, "value", "The code stored in the data"],
    [CHOICES_SHEET, "label", "What the code means"],
    [
        "",
        "",
        "For a SurveyCTO dataset (Auto + template), a blank cell keeps DataSure's "
        "value and a filled one replaces it; a list replaces DataSure's list of "
        "the same name; variables left out keep DataSure's row",
    ],
]


def _inferred_type(column: pl.Series) -> str:
    """Return a template type for an upload's column, from its data."""
    dtype = column.dtype
    if dtype == pl.Boolean:
        return "boolean"
    if dtype.is_integer():
        return "integer"
    if dtype.is_float():
        values = column.drop_nulls()
        whole = values.len() > 0 and bool((values == values.round(0)).all())
        return "integer" if whole else "decimal"
    if dtype == pl.Date:
        return "date"
    if isinstance(dtype, pl.Datetime):
        return "datetime"
    if dtype == pl.Time:
        return "time"
    return "text"


def _code_order(code: str):
    return (0, float(code), code) if _is_number(code) else (1, 0.0, code)


def stata_dictionary(raw: pl.DataFrame, labels: dict | None) -> DataDictionary:
    """Return a local .dta file's Auto dictionary: its columns and inferred
    types with the file's variable and value labels.
    """
    return replace(upload_dictionary(raw, labels), mode=AUTO)


# A form question that describes its repeat, not a column of the data.
_NOT_A_COLUMN = frozenset({"repeat_count"})


def form_template_dictionary(xml: bytes) -> DataDictionary:
    """Return what a SurveyCTO form's template is filled from before its data
    loads: one row per question of the compiled form ``xml``, with its label,
    type, choice list and relevance, and the form's choice lists.

    Questions stand for their columns, which only the data names (a
    select_multiple's ``tools_1``, a repeat's ``plot_size_1``); the overlay
    applies a question's row to each of them. PII is left blank: the form's
    rules flag it once the data loads.
    """
    questions = [
        q
        for q in build_questions(parse_contract(xml))
        if q["type"] not in _NOT_A_COLUMN
    ]
    variables = tuple(
        Variable(
            q["variable_name"],
            label=plain_label(q.get("question_text") or ""),
            type=q["type"],
            choices=choice_list_name(q),
            relevance=rule(gates(q)),
        )
        for q in questions
    )
    options: dict[str, list[tuple[str, str]]] = {}
    for list_name, value, label in choice_rows(
        {q["variable_name"]: {"survey": q} for q in questions}
    ):
        options.setdefault(list_name, []).append((str(value), str(label)))
    return DataDictionary(
        NONE,
        variables,
        tuple(ChoiceList(name, tuple(opts)) for name, opts in options.items()),
    )


def upload_dictionary(raw: pl.DataFrame, labels: dict | None = None) -> DataDictionary:
    """Return what an upload's pre-filled template starts from.

    Its column names and inferred types, plus a .dta file's variable and
    value labels (``labels``, as ``connectors.local.read_stata_labels``
    returns them). Its mode is None: it is not the dataset's dictionary.
    """
    labels = labels or {}
    variables, lists = [], {}
    for name in raw.columns:
        stata = labels.get(name) or {}
        list_name = stata.get("list") or (name if stata.get("values") else "")
        if list_name and list_name not in lists:
            lists[list_name] = tuple(
                sorted(stata["values"].items(), key=lambda item: _code_order(item[0]))
            )
        variables.append(
            Variable(
                name,
                label=stata.get("label") or "",
                type=_inferred_type(raw[name]),
                choices=list_name,
            )
        )
    return DataDictionary(
        NONE,
        tuple(variables),
        tuple(ChoiceList(n, o) for n, o in lists.items()),
        data=raw,
    )


def template_workbook(dictionary: DataDictionary | None) -> bytes:
    """Return a template workbook (Variables, Choices, Instructions) filled in
    from ``dictionary``; a blank template for ``None``.
    """
    variables = [] if dictionary is None else dictionary.variables
    lists = [] if dictionary is None else dictionary.choice_lists
    book = Workbook(write_only=True)
    add_sheet(
        book,
        VARIABLES_SHEET,
        list(VARIABLE_FIELDS),
        [[getattr(v, f) for f in VARIABLE_FIELDS] for v in variables],
    )
    add_sheet(
        book,
        CHOICES_SHEET,
        list(CHOICE_FIELDS),
        [[cl.name, value, label] for cl in lists for value, label in cl.options],
    )
    add_sheet(
        book,
        INSTRUCTIONS_SHEET,
        ["sheet", "column", "description"],
        _TEMPLATE_INSTRUCTIONS,
    )
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def template_base(
    project_id: str, alias: str, raw: pl.DataFrame | None = None
) -> DataDictionary | None:
    """Return what a dataset's pre-filled template is filled from.

    Its current dictionary, or for a dataset without one, its columns and
    inferred types (and a .dta file's labels). ``None`` before it is loaded.
    """
    raw = _raw(project_id, alias) if raw is None else raw
    if not raw.columns:
        return None
    current = dataset_dictionary(project_id, alias, raw)
    if current is not None:
        return current
    return upload_dictionary(raw, load_stata_labels(project_id, alias))


def prefilled_template(project_id: str, alias: str) -> bytes:
    """Return a dataset's template workbook, filled in from its current state."""
    return template_workbook(template_base(project_id, alias))
