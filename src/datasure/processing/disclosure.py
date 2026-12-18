"""Indirect identifiers: columns that identify someone only in combination.

A county, an age band, an occupation and a birthplace each say little; a
record that is the only one with its combination of them can be traced to a
person. Such columns are quasi-identifiers. This module measures that risk
as k-anonymity (Sweeney 2002): every record should share its
quasi-identifier values with at least ``k - 1`` others. It reduces the risk
the way statistical disclosure control does (the vocabulary is sdcMicro's):

- **global recoding** (``generalize``): numbers into bands, top- and
  bottom-coding, dates to the month or year;
- **local suppression** (``suppress``): blanking quasi-identifier cells of
  the records still below ``k``.

The quasi-identifiers, ``k`` and the rules chosen for a dataset are kept in
``disclosure_settings`` (``logs.duckdb``) and applied when data leaves
DataSure in a de-identified replication package. Nothing here imports
Streamlit, and nothing returns row values: a report holds counts only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace

import duckdb
import polars as pl

from datasure.utils import duckdb_utils

DEFAULT_K = 5

# --- Which columns to suggest ------------------------------------------------------

_QI_WORDS = frozenset(
    [
        "age",
        "edad",
        "sex",
        "sexo",
        "gender",
        "genero",
        "occupation",
        "ocupacion",
        "job",
        "profession",
        "education",
        "educacion",
        "religion",
        "ethnicity",
        "ethnic",
        "etnia",
        "tribe",
        "caste",
        "race",
        "nationality",
        "birthplace",
        "marital",
        "language",
        "idioma",
        "village",
        "aldea",
        "pueblo",
        "town",
        "city",
        "ciudad",
        "district",
        "distrito",
        "county",
        "ward",
        "parish",
        "region",
        "province",
        "provincia",
        "state",
        "commune",
        "barangay",
        "municipality",
        "municipio",
        "subcounty",
        "kebele",
        "woreda",
        "upazila",
        "block",
        "cluster",
        "ea",
        "hhsize",
        "household",
        "members",
    ]
)
_WORD = re.compile(r"[a-z]+")
SUGGEST_MAX_LEVELS = 50  # a column with more distinct values is not a category


def suggest_quasi_identifiers(
    df: pl.DataFrame, exclude: Iterable[str] = ()
) -> list[str]:
    """Return the columns whose name reads as a quasi-identifier.

    A column counts when a word of its name is in the list (age, sex,
    occupation, village, district...) and it has few enough distinct values
    to act as a category. Numeric columns are suggested whatever their
    spread, since a rule can band them. A suggestion, for the user to edit.
    """
    exclude = set(exclude)
    found = []
    for column in df.columns:
        if column in exclude or not _QI_WORDS & set(_WORD.findall(column.lower())):
            continue
        series = df[column]
        if series.dtype.is_numeric() or series.n_unique() <= SUGGEST_MAX_LEVELS:
            found.append(column)
    return found


# --- Risk ------------------------------------------------------------------------


@dataclass(frozen=True)
class RiskReport:
    """How identifying a set of quasi-identifiers is. Counts only.

    ``below_k`` records share their combination with fewer than ``k - 1``
    others, ``unique`` with none. ``contribution`` is, per quasi-identifier,
    how many of the ``below_k`` records it accounts for: those no longer
    below ``k`` if that column alone were left out.
    """

    rows: int = 0
    k: int = DEFAULT_K
    below_k: int = 0
    unique: int = 0
    contribution: dict[str, int] = field(default_factory=dict)


def _class_sizes(df: pl.DataFrame, qis: list[str]) -> pl.Series:
    """Return, per record, how many records share its values of ``qis``.

    A missing value is a value: two records missing the same column match.
    """
    return df.select(pl.len().over(qis).alias("n"))["n"]


def _below(df: pl.DataFrame, qis: list[str], k: int) -> int:
    return int((_class_sizes(df, qis) < k).sum()) if qis else 0


def risk(df: pl.DataFrame, qis: Iterable[str], k: int = DEFAULT_K) -> RiskReport:
    """Return the k-anonymity of ``df`` over the quasi-identifiers ``qis``.

    Columns not in ``df`` are ignored.
    """
    qis = [q for q in qis if q in df.columns]
    if not qis or df.is_empty():
        return RiskReport(rows=df.height, k=k)
    sizes = _class_sizes(df, qis)
    below = int((sizes < k).sum())
    return RiskReport(
        rows=df.height,
        k=k,
        below_k=below,
        unique=int((sizes == 1).sum()),
        contribution={
            q: below - _below(df, [other for other in qis if other != q], k)
            for q in qis
        },
    )


# --- Global recoding ---------------------------------------------------------------

BINS, TOP, BOTTOM, MONTH, YEAR = "bins", "top-code", "bottom-code", "month", "year"
NUMBER_RULES = (BINS, TOP, BOTTOM)
DATE_RULES = (MONTH, YEAR)
RULES = (*NUMBER_RULES, *DATE_RULES)


def describe_rule(rule: Mapping) -> str:
    """Return a rule in words, for the package README: no data values."""
    kind, value = rule.get("kind"), rule.get("value")
    return {
        BINS: f"grouped into bands of {value}",
        TOP: f"top-coded at {value}",
        BOTTOM: f"bottom-coded at {value}",
        MONTH: "date reduced to its month",
        YEAR: "date reduced to its year",
    }.get(kind, "generalized")


def _plain(number: float) -> int | float:
    return int(number) if float(number).is_integer() else number


def _generalized(column: str, dtype: pl.DataType, rule: Mapping) -> pl.Expr:
    """Return ``column`` under ``rule``, as text. Nulls stay null."""
    kind = rule.get("kind")
    if kind in DATE_RULES:
        date = pl.col(column)
        if not dtype.is_temporal():
            date = date.cast(pl.String).str.to_date(strict=False)
        return date.dt.strftime("%Y-%m" if kind == MONTH else "%Y")
    if kind not in NUMBER_RULES or not rule.get("value"):
        raise ValueError(f"Unknown rule for {column}: {dict(rule)}")
    value = _plain(float(rule["value"]))
    number = pl.col(column).cast(pl.Float64, strict=False)
    text = pl.col(column).cast(pl.String)
    if kind == TOP:
        return pl.when(number >= value).then(pl.lit(f"{value}+")).otherwise(text)
    if kind == BOTTOM:
        return pl.when(number <= value).then(pl.lit(f"<={value}")).otherwise(text)
    low = (number / value).floor() * value
    as_text = pl.Int64 if isinstance(value, int) else pl.Float64
    band = pl.format(
        "{}-{}",
        low.cast(as_text),
        (low + value - (1 if isinstance(value, int) else 0)).cast(as_text),
    )
    # A value that isn't a number is kept as it is (a missing code's label).
    return pl.when(number.is_not_null()).then(band).otherwise(text)


def generalize(df: pl.DataFrame, rules: Mapping[str, Mapping]) -> pl.DataFrame:
    """Return ``df`` with each rule applied to its column, which becomes text.

    A rule is ``{"kind": ..., "value": ...}``: ``bins`` (band width),
    ``top-code`` and ``bottom-code`` (the bound), ``month`` and ``year``
    (no value). Integer bands are inclusive (``30-39``); decimal bands are
    half-open (``2.5-5.0`` holds 2.5 up to, not including, 5.0). Columns not
    in ``df`` are skipped.
    """
    return df.with_columns(
        _generalized(column, df.schema[column], rule).alias(column)
        for column, rule in rules.items()
        if column in df.columns
    )


# --- Local suppression -------------------------------------------------------------


def _suppress_column(df: pl.DataFrame, qis: list[str], q: str, k: int):
    """Blank ``q`` where that gives records below ``k`` company.

    Works within each group of records alike on the other
    quasi-identifiers, when it has at least ``k`` records: there, the
    records below ``k`` are blanked, and if those blanks number fewer than
    ``k``, so are enough of their neighbours (taken from the largest
    classes first) to make ``k`` blanks.
    """
    group = [name for name in qis if name != q] or [pl.lit(0)]
    marked = df.with_row_index("_row").with_columns(
        pl.len().over(qis).alias("_size"),
        pl.len().over(group).alias("_group_size"),
    )
    marked = marked.with_columns(
        ((pl.col("_size") < k) & pl.col(q).is_not_null()).alias("_risky")
    )
    marked = marked.with_columns(
        pl.col("_risky").sum().over(group).alias("_n_risky"),
        pl.col(q).is_null().sum().over(group).alias("_n_blank"),
        # Neighbours in the order they would be taken.
        pl.int_range(pl.len())
        .over([*group, "_risky"], order_by=[pl.col("_size") * -1, "_row"])
        .alias("_rank"),
    )
    needed = k - pl.col("_n_risky") - pl.col("_n_blank")
    blank = (
        (pl.col("_group_size") >= k)
        & (pl.col("_n_risky") > 0)
        & pl.col(q).is_not_null()
        & (pl.col("_risky") | (pl.col("_rank") < needed))
    )
    marked = marked.with_columns(blank.alias("_blank"))
    cells = int(marked["_blank"].sum())
    return (
        marked.with_columns(
            pl.when("_blank").then(None).otherwise(pl.col(q)).alias(q)
        ).select(df.columns),
        cells,
    )


def suppress(
    df: pl.DataFrame, qis: Iterable[str], k: int = DEFAULT_K
) -> tuple[pl.DataFrame, int]:
    """Blank quasi-identifier cells until no record is below ``k``.

    Returns the data and how many cells were blanked. A blank is a value of
    its own: records with the same blanks, alike on the rest, share a class.
    Takes the quasi-identifiers from the most to the least distinct, and
    goes round again while that still blanks something. Records can remain
    below ``k`` when fewer than ``k`` are alike on any column. The same data
    always gives the same result.
    """
    # ponytail: greedy, and blanks neighbours to give a blank company, so it
    # can blank more cells than needed. sdcMicro's localSuppression (a blank
    # matches any value, fewest blanks) is the upgrade if too much is lost.
    qis = [q for q in qis if q in df.columns]
    order = sorted(qis, key=lambda name: (-df[name].n_unique(), name))
    total = 0
    for _ in range(len(df) + 1):  # each round blanks at least one cell
        blanked = 0
        for q in order:
            if not _below(df, qis, k):
                return df, total + blanked
            df, cells = _suppress_column(df, qis, q, k)
            blanked += cells
        total += blanked
        if not blanked:
            break
    return df, total


# --- Settings ----------------------------------------------------------------------

SETTINGS_TABLE = "disclosure_settings"


@dataclass(frozen=True)
class Settings:
    """What a dataset's de-identified exports do about indirect identifiers.

    ``accepted_by`` and ``accepted_at`` record who let exports go ahead with
    records still below ``k``, and when; empty when nobody has.
    """

    qis: tuple[str, ...] = ()
    k: int = DEFAULT_K
    rules: dict[str, dict] = field(default_factory=dict)
    suppress: bool = False
    accepted_by: str = ""
    accepted_at: str = ""

    @property
    def changed_columns(self) -> set[str]:
        """The columns an export changes: those with a rule, and every
        quasi-identifier when cells are suppressed.
        """
        return set(self.rules) | (set(self.qis) if self.suppress else set())

    def for_columns(
        self, columns: Iterable[str], sources: Mapping[str, str | None] | None = None
    ) -> Settings:
        """Return the settings under the names ``columns`` uses.

        ``sources`` maps a renamed column to its imported name
        (``prep_log_source_names``), so the raw data, which still has the
        imported name, is treated as the prepared data is.
        """
        columns = set(columns)

        def name(column: str) -> str:
            source = (sources or {}).get(column)
            return source if column not in columns and source in columns else column

        return Settings(
            tuple(name(q) for q in self.qis),
            self.k,
            {name(column): rule for column, rule in self.rules.items()},
            self.suppress,
            self.accepted_by,
            self.accepted_at,
        )

    def accepted(self, saved: Settings, reviewer: str, now: str) -> Settings:
        """Return these settings with their remaining risk accepted.

        An acceptance belongs to the settings it was given for: ``saved``'s
        is kept only when nothing else differs, else ``reviewer`` accepts
        now. Raises ValueError without a reviewer to record.
        """
        if saved.accepted_by and replace(saved, accepted_by="", accepted_at="") == (
            replace(self, accepted_by="", accepted_at="")
        ):
            return saved
        if not reviewer.strip():
            raise ValueError(
                "Type your name under Reviewer in the sidebar to accept the remaining risk."
            )
        return replace(self, accepted_by=reviewer.strip(), accepted_at=now)


def _logs(project_id: str) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(duckdb_utils.database_path(project_id, "logs"))


def load_json(project_id: str, table: str, alias: str) -> dict | None:
    """Return a dataset's JSON row of a per-dataset settings table."""
    if not duckdb_utils.duckdb_table_exists(project_id, table, "logs"):
        return None
    with _logs(project_id) as conn:
        row = conn.execute(
            f"SELECT settings FROM {table} WHERE alias = ?", [alias]
        ).fetchone()
    return None if row is None else json.loads(row[0])


def save_json(project_id: str, table: str, alias: str, settings: dict) -> None:
    """Keep a dataset's JSON row, replacing the one it had."""
    with _logs(project_id) as conn:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (alias VARCHAR, settings VARCHAR)"
        )
        conn.execute(f"DELETE FROM {table} WHERE alias = ?", [alias])
        conn.execute(
            f"INSERT INTO {table} VALUES (?, ?)", [alias, json.dumps(settings)]
        )


def delete_json(project_id: str, table: str, alias: str) -> None:
    """Delete a dataset's JSON row, if it has one."""
    if duckdb_utils.duckdb_table_exists(project_id, table, "logs"):
        with _logs(project_id) as conn:
            conn.execute(f"DELETE FROM {table} WHERE alias = ?", [alias])


def load_settings(project_id: str, alias: str) -> Settings:
    """Return a dataset's saved settings, the defaults when it has none."""
    saved = load_json(project_id, SETTINGS_TABLE, alias)
    if saved is None:
        return Settings()
    return Settings(**{**saved, "qis": tuple(saved.get("qis", ()))})


def reviewed(project_id: str, alias: str) -> bool:
    """Return whether settings were ever saved for the dataset, even empty
    ones: no quasi-identifiers is a valid answer.
    """
    return load_json(project_id, SETTINGS_TABLE, alias) is not None


def save_settings(project_id: str, alias: str, settings: Settings) -> None:
    """Keep a dataset's settings, replacing those it had."""
    for column, rule in settings.rules.items():
        if rule.get("kind") not in RULES:
            raise ValueError(f"Unknown rule for {column}: {rule}")
    if settings.k < 2:
        raise ValueError("k must be at least 2")
    save_json(project_id, SETTINGS_TABLE, alias, asdict(settings))


def delete_settings(project_id: str, alias: str) -> None:
    """Delete a dataset's settings, if it has any."""
    delete_json(project_id, SETTINGS_TABLE, alias)


def apply(df: pl.DataFrame, settings: Settings) -> tuple[pl.DataFrame, int]:
    """Return ``df`` as an export leaves it, and the cells suppressed."""
    df = generalize(df, settings.rules)
    if not settings.suppress:
        return df, 0
    return suppress(df, settings.qis, settings.k)


def apply_together(
    frames: list[pl.DataFrame], settings: list[Settings], key: str = ""
) -> list[pl.DataFrame]:
    """Return several tables of the same records as an export leaves them.

    ``settings`` gives each table's settings under its own column names
    (``Settings.for_columns``). Suppression is worked out once, on the last
    table (the final data), and the same cells are blanked in the others by
    ``key``: blanking different cells of one record in each table would let
    a join on the key put the record back together. A table is then
    suppressed further only for what is still below ``k`` in it, such as
    records the final data no longer has. Without ``key`` in every table,
    each is treated on its own.
    """
    out = [generalize(f, s.rules) for f, s in zip(frames, settings, strict=True)]
    last = settings[-1]
    if not last.suppress:
        return out
    final, _ = suppress(out[-1], last.qis, last.k)
    if key and all(key in frame.columns for frame in out):
        for index, (frame, local) in enumerate(zip(out[:-1], settings, strict=False)):
            for q, q_final in zip(local.qis, last.qis, strict=True):
                if q not in frame.columns or q_final not in final.columns:
                    continue
                blanked = final.filter(
                    pl.col(q_final).is_null() & out[-1][q_final].is_not_null()
                )[key]
                frame = frame.with_columns(
                    pl.when(pl.col(key).is_in(blanked.implode()))
                    .then(None)
                    .otherwise(pl.col(q))
                    .alias(q)
                )
            out[index] = frame
    out[-1] = final
    return [
        frame if frame is final else suppress(frame, local.qis, local.k)[0]
        for frame, local in zip(out, settings, strict=True)
    ]


class DisclosureRiskError(Exception):
    """Records are still below ``k`` and nobody has accepted the risk."""
