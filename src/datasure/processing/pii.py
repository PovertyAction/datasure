"""PII detection, per-column decisions and redaction (no Streamlit).

**Detection** suggests which columns hold direct identifiers:

1. Column names against multilingual word lists (in the spirit of
   PovertyAction/PII_detection, MIT).
2. Value patterns with checksums: email, phone, payment card (Luhn), IBAN
   (mod 97), US SSN, IP address and URL.
3. Optionally a GLiNER2 value scan (the ``pii`` extra and a one-time model
   download) for names and places in free text.

**Decisions.** One action per column, kept in the ``pii_review`` table of the
logs database with what flagged the column. Detections never hold values.
``pii_decisions`` is the one reader: every output that leaves DataSure (the
replication package today) asks it what to do with each column. It combines
the saved action with the dataset's data dictionary status
(``processing/data_dictionary.py``) and the detections, and masks a flagged
column nobody decided on.

**Actions**

- ``keep``: untouched
- ``drop``: column removed
- ``mask``: every value replaced with a label (``[PERSON]``)
- ``hash``: HMAC-SHA256 pseudonyms (``PERSON_3fa1b9c2``) keyed with a
  per-project secret salt that never leaves the project, so the same value
  always gives the same token and joins and frequencies still work
- ``code``: sequential codes (``VILLAGE_001``) assigned in random order and
  kept per dataset
- ``text``: the identifiers found inside each value are replaced with their
  label and the rest of the text is kept

Hash and code keep each value's frequency, so a rare value can still stand
out. De-identified output is not anonymous: combinations of the columns left
can identify someone.

gliner2 and huggingface_hub are imported inside functions: they pull in
torch and are only needed when a model scan runs.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import ipaddress
import logging
import re
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

import duckdb
import polars as pl

from datasure.surveycto.pii import SAFE
from datasure.utils import duckdb_utils

logger = logging.getLogger(__name__)

KEEP, DROP, MASK, HASH, CODE, TEXT = "keep", "drop", "mask", "hash", "code", "text"
STUDY_ID = "study id"
ACTIONS = (KEEP, DROP, MASK, HASH, CODE, TEXT, STUDY_ID)
DEFAULT_MASK = "*****"
REDACTED = "[REDACTED]"
HASH_TOKEN_LENGTH = 8

PERSON, PHONE, EMAIL, LOCATION = "PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "LOCATION"

# --- Spans inside a text -------------------------------------------------------


@dataclass(frozen=True, order=True)
class Span:
    """A stretch of a text that identifies someone, and what it is."""

    start: int
    end: int
    label: str


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        n = int(char)
        if index % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _iban(text: str) -> bool:
    moved = text[4:] + text[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


_DATE = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}")
# (label, pattern, check on the matched text). Earlier patterns win a tie.
_PATTERNS: tuple[tuple[str, re.Pattern, Callable[[str], bool] | None], ...] = (
    (EMAIL, re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), None),
    ("URL", re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE), None),
    (
        "IBAN",
        re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"),
        lambda found: _iban(found.replace(" ", "")),
    ),
    (
        "CREDIT_CARD",
        re.compile(r"(?<![\w.])\d(?:[ -]?\d){12,18}(?!\w)"),
        lambda found: _luhn(_digits(found)),
    ),
    (
        "US_SSN",
        re.compile(r"(?<![\w-])(?!000|666|9)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-])"),
        None,
    ),
    ("IP_ADDRESS", re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"), _ip),
    # Seven or more digits, allowing the usual separators: +254 712 345 678.
    (
        PHONE,
        re.compile(r"(?<![\w.])\+?\d(?:[\s().-]?\d){6,}(?!\w)"),
        lambda found: not _DATE.fullmatch(found.strip()),
    ),
)


def find_patterns(text: str) -> list[Span]:
    """Return the identifiers the patterns find in ``text``, overlaps merged."""
    found = [
        Span(match.start(), match.end(), label)
        for label, pattern, check in _PATTERNS
        for match in pattern.finditer(text)
        if check is None or check(match.group())
    ]
    return merge_spans(found)


def merge_spans(spans: Iterable[Span]) -> list[Span]:
    """Merge overlapping spans; the union takes the label of its widest part.

    Otherwise "Rosa" (one detector) inside "Rosa Méndez" (another) would
    leave "Méndez" behind.
    """
    merged: list[tuple[int, int, Span]] = []
    for span in sorted(spans):
        if merged and span.start < merged[-1][1]:
            start, end, widest = merged[-1]
            if span.end - span.start > widest.end - widest.start:
                widest = span
            merged[-1] = (start, max(end, span.end), widest)
        else:
            merged.append((span.start, span.end, span))
    return [Span(start, end, widest.label) for start, end, widest in merged]


def redact_text(text: str, spans: Iterable[Span]) -> str:
    """Return ``text`` with each span replaced by its label: ``[PERSON]``."""
    parts, at = [], 0
    for span in merge_spans(spans):
        parts += [text[at : span.start], f"[{span.label}]"]
        at = span.end
    return "".join(parts) + text[at:]


# --- Column-name rules -----------------------------------------------------------
# A column name is split into words ("resp_phone2" -> resp, phone), so "name"
# flags "resp_name" but not "filename". The survey KEY is never listed: the
# corrections need it, and callers protect it.

_NAME_WORDS: dict[str, frozenset[str]] = {
    PERSON: frozenset(
        [
            "name",
            "fname",
            "lname",
            "firstname",
            "lastname",
            "surname",
            "nickname",
            "nombre",
            "apellido",
            "nom",
            "prenom",
            "jina",
            "beneficiario",
        ]
    ),
    PHONE: frozenset(
        ["phone", "phonenumber", "mobile", "telefono", "telephone", "simu", "fax"]
    ),
    EMAIL: frozenset(["email", "correo", "courriel"]),
    LOCATION: frozenset(
        [
            "address",
            "direccion",
            "adresse",
            "gps",
            "lat",
            "lon",
            "lng",
            "latitude",
            "longitude",
            "latitud",
            "longitud",
            "coord",
            "coordinates",
            "coordenadas",
            "coordonnees",
            "geopoint",
            "ubicacion",
        ]
    ),
    "ID": frozenset(
        [
            "deviceid",
            "subscriberid",
            "simid",
            "simserial",
            "devicephonenum",
            "username",
            "ssn",
            "passport",
            "nid",
            "nationalid",
            "cedula",
            "dni",
        ]
    ),
    "DATE_OF_BIRTH": frozenset(
        ["dob", "birthdate", "birthday", "naissance", "nacimiento"]
    ),
}
_NAME_PART = re.compile(r"[a-z]+")


def name_rule(column: str) -> str | None:
    """Return the entity a column's name suggests, or None."""
    parts = set(_NAME_PART.findall(column.lower()))
    for entity, words in _NAME_WORDS.items():
        if parts & words:
            return entity
    return None


# --- The value-scan model ----------------------------------------------------------

PII_MODEL_ID = "fastino/gliner2-privacy-filter-PII-multi"
PII_MODEL_SIZE = "about 1.2 GB"
# GLiNER2 label -> entity. The model reads the label text, so "location" also
# covers villages and neighbourhoods.
MODEL_LABELS: dict[str, str] = {
    "person": PERSON,
    "phone_number": PHONE,
    "email": EMAIL,
    "location": LOCATION,
}
# The model tags roles and relatives ("farmer", "esposo") as person. Asking for
# these labels too lets it claim such words; a span overlapping one is dropped.
DECOY_LABELS: tuple[str, ...] = ("occupation", "family_relationship")
# Indirect identifiers in text: context that narrows down who is meant
# without naming them (Otto et al. 2026). The ``text`` action replaces such
# a span with its label, which keeps what kind of thing was said.
INDIRECT_LABELS: dict[str, str] = {
    "occupation": "OCCUPATION",
    "family_relationship": "FAMILY_RELATIONSHIP",
    "organization": "ORGANIZATION",
    "health_facility": "HEALTH_FACILITY",
    "event": "EVENT",
}
MODEL_SCORE_THRESHOLD = 0.5
MODEL_MAX_CHARS = 500  # what the model reads at once
MODEL_OVERLAP = 50  # shared by neighbouring pieces of a longer text
MODEL_BATCH_SIZE = 16


def value_scan_available() -> bool:
    """Return whether the optional ``pii`` extra (gliner2) is installed."""
    return importlib.util.find_spec("gliner2") is not None


def _model_path(download: bool = False) -> str:
    """Return the model's local snapshot path, downloading it if asked.

    Raises FileNotFoundError when it is not in the Hugging Face cache and
    ``download`` is False.
    """
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        return snapshot_download(PII_MODEL_ID, local_files_only=not download)
    except LocalEntryNotFoundError as e:
        raise FileNotFoundError(f"{PII_MODEL_ID} has not been downloaded") from e


def model_downloaded() -> bool:
    """Return whether the model is in the local Hugging Face cache."""
    if not value_scan_available():
        return False
    try:
        _model_path()
    except FileNotFoundError:
        return False
    return True


def download_model() -> tuple[bool, str]:
    """Download the model into the Hugging Face cache: (success, message)."""
    try:
        _model_path(download=True)
    except Exception as e:
        logger.warning("PII model download failed: %s", e)
        return False, f"Download of {PII_MODEL_ID} failed: {e}"
    return True, f"Model {PII_MODEL_ID} downloaded."


# Loading takes seconds; keep the model for the life of the process.
_MODEL_CACHE: dict[str, object] = {}


def load_model():
    """Return the GLiNER2 model, loaded once, from the local cache only."""
    if PII_MODEL_ID not in _MODEL_CACHE:
        from gliner2 import GLiNER2

        _MODEL_CACHE[PII_MODEL_ID] = GLiNER2.from_pretrained(_model_path())
    return _MODEL_CACHE[PII_MODEL_ID]


def _identifies(found: str) -> bool:
    """A person or place written all in lowercase is left alone.

    The model tags kin and role words ("husband", "treasurer") as confidently
    as names, and only the capital letter separates them. Scripts without
    capitals are unaffected (``islower()`` is False there).
    """
    return len(found.strip()) > 1 and not found.islower()


def _windows(text: str) -> list[tuple[int, str]]:
    """Return ``text`` as overlapping pieces the model can read: (start, piece).

    The overlap keeps a name that straddles two pieces whole in one of them.
    """
    step = MODEL_MAX_CHARS - MODEL_OVERLAP
    stop = max(len(text) - MODEL_OVERLAP, 1)
    return [(at, text[at : at + MODEL_MAX_CHARS]) for at in range(0, stop, step)]


def _is_identifier(text: str, entity: str, found: dict, offset: int, decoys) -> bool:
    start, end = found["start"] - offset, found["end"] - offset
    if start < 0 or any(found["start"] < de and ds < found["end"] for ds, de in decoys):
        return False
    return entity not in (PERSON, LOCATION) or _identifies(text[start:end])


def _entity_spans(
    text: str, entities: dict, offset: int, indirect: bool = False
) -> list[Span]:
    """Return one model result as spans of ``text``.

    A person or place that overlaps an indirect label is left out; with
    ``indirect`` the indirect span is returned in its place.
    """
    others = INDIRECT_LABELS if indirect else dict.fromkeys(DECOY_LABELS, "")
    kept = [
        (e["start"], e["end"], entity)
        for label, entity in others.items()
        for e in entities.get(label, [])
        if e["start"] >= offset
    ]
    decoys = [(start, end) for start, end, _ in kept]
    candidates = [
        (entity, e)
        for label, entity in MODEL_LABELS.items()
        for e in entities.get(label, [])
    ]
    return [
        Span(e["start"] - offset, e["end"] - offset, entity)
        for entity, e in candidates
        if _is_identifier(text, entity, e, offset, decoys)
    ] + [
        Span(start - offset, end - offset, entity)
        for start, end, entity in kept
        if entity
    ]


def model_spans(
    texts: list[str], model, context: str = "", indirect: bool = False
) -> list[list[Span]]:
    """Return the identifiers the model finds in each text.

    ``context`` (a column name) is put before each text, since "village:
    Kpandai" reads as a place and a bare "Kpandai" as a person. A text longer
    than the model reads at once is read in overlapping pieces, so all of it
    is covered. Offsets are those of the text itself. ``indirect`` also
    returns the indirect identifiers (``INDIRECT_LABELS``).
    """
    others = INDIRECT_LABELS if indirect else DECOY_LABELS
    prefix = f"{context}: " if context else ""
    pieces = [
        (index, at, piece)
        for index, text in enumerate(texts)
        for at, piece in _windows(text)
    ]
    results = model.batch_extract_entities(
        [prefix + piece for _, _, piece in pieces],
        [*MODEL_LABELS, *others],
        batch_size=MODEL_BATCH_SIZE,
        threshold=MODEL_SCORE_THRESHOLD,
        include_confidence=True,
        include_spans=True,
    )
    found: list[list[Span]] = [[] for _ in texts]
    for (index, at, piece), result in zip(pieces, results, strict=True):
        entities = result.get("entities", {})
        for span in _entity_spans(piece, entities, len(prefix), indirect):
            found[index].append(Span(span.start + at, span.end + at, span.label))
    return found


# --- Detection -------------------------------------------------------------------

PATTERN_SAMPLE = 200  # distinct values the patterns read per column
PATTERN_COVERAGE = 0.8  # share of a value a find must cover to count
PATTERN_HIT_RATE = 0.5  # share of sampled values with such a find
MODEL_SAMPLE = 30  # distinct values the model reads per column
MODEL_HIT_RATE = 0.3
FREE_TEXT_WORDS = 3  # a value this long is a sentence, not a code
ID_MIN_ROWS = 20

NAME_SOURCE, PATTERN_SOURCE, MODEL_SOURCE = "column name", "pattern", "model"


@dataclass(frozen=True)
class Detection:
    """Why a column was flagged. Never holds values."""

    source: str
    entity: str = ""
    hit_rate: float = 1.0
    suggestion: str = MASK


def _sample(series: pl.Series, size: int) -> list[str]:
    values = series.drop_nulls().cast(pl.String).str.strip_chars()
    return values.filter(values != "").unique(maintain_order=True).head(size).to_list()


def _dominant(spans: Iterable[Span]) -> str:
    counts: dict[str, int] = {}
    for span in spans:
        counts[span.label] = counts.get(span.label, 0) + 1
    return max(counts, key=counts.get)


def _is_free_text(values: list[str]) -> bool:
    long = sum(len(value.split()) >= FREE_TEXT_WORDS for value in values)
    return bool(values) and long * 2 >= len(values)


def _pattern_detection(values: list[str]) -> Detection | None:
    """Flag a column when a pattern makes up most of half its values or more."""
    hits, values_hit = [], 0
    for value in values:
        spans = find_patterns(value)
        covered = sum(s.end - s.start for s in spans)
        if spans and covered >= PATTERN_COVERAGE * len(value):
            hits += spans
            values_hit += 1
    rate = values_hit / len(values)
    if rate < PATTERN_HIT_RATE:
        return None
    return Detection(PATTERN_SOURCE, _dominant(hits), round(rate, 3), DROP)


def _model_detection(values: list[str], column: str, model) -> Detection | None:
    found = model_spans(values, model, context=column)
    hits = [spans for spans in found if spans]
    rate = len(hits) / len(values)
    if rate < MODEL_HIT_RATE:
        return None
    entity = _dominant(span for spans in hits for span in spans)
    suggestion = TEXT if _is_free_text(values) else MASK
    return Detection(MODEL_SOURCE, entity, round(rate, 3), suggestion)


def detect(df: pl.DataFrame, model=None) -> dict[str, Detection]:
    """Return the columns that look like direct identifiers, and why.

    The first of column name, value pattern and (with ``model``) value scan
    that flags a column is kept. Only text columns have their values read.
    """
    found: dict[str, Detection] = {}
    for column in df.columns:
        entity = name_rule(column)
        if entity:
            suggestion = HASH if entity == "ID" else DROP
            found[column] = Detection(NAME_SOURCE, entity, 1.0, suggestion)
            continue
        if df[column].dtype != pl.String:
            continue
        values = _sample(df[column], PATTERN_SAMPLE)
        if not values:
            continue
        detection = _pattern_detection(values)
        if detection is None and model is not None:
            detection = _model_detection(values[:MODEL_SAMPLE], column, model)
        if detection is not None:
            found[column] = detection
    return found


# --- The review table: decisions and what flagged each column ---------------------

REVIEW_TABLE = "pii_review"
_REVIEW_COLUMNS = {
    "variable": "VARCHAR",
    "action": "VARCHAR",
    "label": "VARCHAR",
    "source": "VARCHAR",
    "entity": "VARCHAR",
    "hit_rate": "DOUBLE",
    "scanned_at": "VARCHAR",
}


@dataclass(frozen=True)
class Review:
    """A column's saved row: the action chosen ("" for none) and its detection."""

    action: str = ""
    label: str = ""
    source: str = ""
    entity: str = ""
    hit_rate: float | None = None
    scanned_at: str = ""


def _logs(project_id: str) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(duckdb_utils.database_path(project_id, "logs"))


def load_review(project_id: str, alias: str) -> dict[str, Review]:
    """Return a dataset's saved review rows by column."""
    if not duckdb_utils.duckdb_table_exists(project_id, REVIEW_TABLE, "logs"):
        return {}
    with _logs(project_id) as conn:
        rows = conn.execute(
            f"SELECT {', '.join(_REVIEW_COLUMNS)} FROM {REVIEW_TABLE} WHERE alias = ?",
            [alias],
        ).fetchall()
    return {
        variable: Review(action or "", label or "", source or "", entity or "", *rest)
        for variable, action, label, source, entity, *rest in rows
    }


def save_review(project_id: str, alias: str, review: Mapping[str, Review]) -> None:
    """Keep a dataset's review rows, replacing those it had."""
    for column, row in review.items():
        if row.action and row.action not in ACTIONS:
            raise ValueError(f"Unknown PII action for {column}: {row.action}")
    columns = ", ".join(f"{name} {kind}" for name, kind in _REVIEW_COLUMNS.items())
    with _logs(project_id) as conn:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {REVIEW_TABLE} (alias VARCHAR, {columns})"
        )
        conn.execute(f"DELETE FROM {REVIEW_TABLE} WHERE alias = ?", [alias])
        if review:
            conn.executemany(
                f"INSERT INTO {REVIEW_TABLE} VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    [alias, column, r.action, r.label, r.source, r.entity]
                    + [r.hit_rate, r.scanned_at]
                    for column, r in review.items()
                ],
            )


def delete_review(project_id: str, alias: str) -> None:
    """Delete a dataset's review rows and code maps, if it has any."""
    if duckdb_utils.duckdb_table_exists(project_id, REVIEW_TABLE, "logs"):
        with _logs(project_id) as conn:
            conn.execute(f"DELETE FROM {REVIEW_TABLE} WHERE alias = ?", [alias])
    duckdb_utils.duckdb_remove_table(project_id, _code_table(alias), "logs")


def merge_scan(
    detections: Mapping[str, Detection],
    saved: Mapping[str, Review],
    scanned: Iterable[str],
) -> dict[str, Review]:
    """Return the review after a scan, keeping every action already chosen.

    Each column in ``scanned`` gets the new detection, or a row with no
    source when the scan found nothing, which records it as read and clean.
    """
    now = datetime.now().isoformat(timespec="seconds")
    review = dict(saved)
    for column in scanned:
        old = saved.get(column, Review())
        found = detections.get(column)
        review[column] = Review(
            old.action,
            old.label,
            found.source if found else "",
            found.entity if found else "",
            found.hit_rate if found else None,
            now,
        )
    return review


# --- Decisions -------------------------------------------------------------------

_ENTITY_MASKS = {
    PERSON: "[PERSON]",
    PHONE: "[PHONE]",
    EMAIL: "[EMAIL]",
    LOCATION: "[LOCATION]",
}
CHOSEN, UNDECIDED, NOT_FLAGGED = "chosen", "flagged, not decided", "not flagged"


@dataclass(frozen=True)
class Decision:
    """What to do with a column wherever its data leaves DataSure."""

    action: str
    label: str = DEFAULT_MASK
    entity: str = ""
    basis: str = NOT_FLAGGED
    reason: str = ""

    @property
    def redacts(self) -> bool:
        """Whether the column's values are changed or removed."""
        return self.action != KEEP


TEMPLATE_REASON = "data dictionary template"
GPS_REASON = "GPS settings: moved, not removed"


def _dictionary_status(project_id: str, alias: str, raw: pl.DataFrame | None) -> dict:
    """Return each column's dictionary PII verdict: (flagged, reason, action).

    ``action`` is the template's ``pii_action``, ``""`` when it has none.

    A template's yes or no wins. A form's rules flag ``contains_pii``; what
    they leave open (``may_contain_pii``) is left to the detections, and
    what they clear is cleared. A dataset without a dictionary gives nothing.
    """
    # Imported here: data_dictionary imports the import log, which imports
    # the connectors.
    from datasure.processing.data_dictionary import dataset_dictionary

    try:
        dictionary = dataset_dictionary(project_id, alias, raw)
    except Exception:
        logger.exception("No data dictionary for the PII decisions of %s", alias)
        return {}
    if dictionary is None:
        return {}
    blocks = dictionary.form.dictionary["variables"] if dictionary.form else {}
    status: dict[str, tuple[bool | None, str, str]] = {}
    for variable in dictionary.variables:
        name = variable.variable
        action = variable.pii_action
        if "pii" in variable.from_template or (not blocks and variable.pii):
            status[name] = (variable.pii == "yes", TEMPLATE_REASON, action)
        elif name in blocks:
            block = blocks[name]["pii"]
            if block["status"] == "contains_pii":
                status[name] = (True, f"form: {', '.join(block['basis'])}", action)
            elif block["status"] in SAFE:
                status[name] = (False, f"form: {', '.join(block['basis'])}", action)
            else:
                status[name] = (None, "form: text not scanned", action)
        elif action:
            status[name] = (None, "", action)
    return status


def _decide(
    saved: Review,
    detection: Detection | None,
    status: tuple[bool | None, str, str],
    group: str,
) -> Decision:
    """Return one column's decision from its review row, detection and
    dictionary status (see :func:`pii_decisions` for the order). ``group``
    is the column's ID group, the label of a ``study id`` decision.
    """
    entity = saved.entity or (detection.entity if detection else "")
    label = saved.label or _ENTITY_MASKS.get(entity, DEFAULT_MASK)
    flagged, reason, chosen = status
    if STUDY_ID in (saved.action, "" if saved.action else chosen):
        return Decision(
            STUDY_ID,
            group,
            entity,
            CHOSEN,
            "review" if saved.action else TEMPLATE_REASON,
        )
    if saved.action:
        return Decision(saved.action, label, entity, CHOSEN, "review")
    if chosen:
        return Decision(chosen, label, entity, CHOSEN, TEMPLATE_REASON)
    if flagged is False:
        return Decision(KEEP, reason=reason)
    if flagged:
        why = reason
    elif saved.source or detection:
        why = saved.source or detection.source
    else:
        # What the form leaves open stays masked until a scan has read it.
        why = "" if saved.scanned_at else reason
    if not why:
        return Decision(KEEP)
    if entity == "ID":
        # An identifier is replaced, not masked: other datasets may refer
        # to it, and a mask would cut every such link.
        return Decision(STUDY_ID, group, entity, UNDECIDED, why)
    return Decision(MASK, label, entity, UNDECIDED, why)


def pii_decisions(
    project_id: str,
    alias: str,
    frames: pl.DataFrame | Iterable[pl.DataFrame],
    protect: Iterable[str] = (),
    raw: pl.DataFrame | None = None,
    sources: Mapping[str, str | None] | None = None,
) -> dict[str, Decision]:
    """Return what to do with each column of ``frames``.

    The one place every output asks. In order:

    1. ``protect`` columns (a dataset's identifiers: ``id_columns``) get
       study IDs, as does any other column that reads as an identifier
       unless an action was chosen for it. The GPS
       coordinates an export displaces or aggregates (``processing.spatial``).
    2. An action saved in the review is used, then the ``pii_action`` of
       the data dictionary template.
    3. A column the data dictionary flags, or clears, follows it.
    4. A column a detection flags (its name, a value pattern, or the last
       model scan saved in the review) is masked.
    5. A column the form leaves open ("may contain PII", such as any text
       question) is masked until a saved scan has read it and found nothing.

    Everything else is kept. ``frames`` are the tables going out (raw,
    prepped, corrected): a column is decided once, from the first frame that
    has it. ``raw`` is the dataset's raw data, read from the project when not
    given, which the dictionary is built from. ``sources`` maps a renamed
    column to its imported name (``prep_log_source_names``), so both names
    share one decision.
    """
    frames = [frames] if isinstance(frames, pl.DataFrame) else list(frames)
    protect = set(protect)
    review = load_review(project_id, alias)
    status = _dictionary_status(project_id, alias, raw)
    # Imported here: spatial imports disclosure, which nothing here needs.
    from datasure.processing import spatial

    moved = set(spatial.load_settings(project_id, alias).columns)
    found: dict[str, Detection] = {}
    for frame in frames:
        found = {**detect(frame.select(set(frame.columns) - set(found))), **found}
    other = {new: old for new, old in (sources or {}).items() if old}
    other |= {old: new for new, old in other.items()}

    def linked(table: Mapping, column: str, default=None):
        return table.get(column) or table.get(other.get(column), default)

    decisions = {}
    for column in dict.fromkeys(c for frame in frames for c in frame.columns):
        saved = linked(review, column, Review())
        # By the imported name, so the raw and the prepared data agree.
        group = id_group(
            (sources or {}).get(column) or column,
            saved.label if saved.action == STUDY_ID else "",
        )
        source = (sources or {}).get(column) or column
        if {column, source} & protect or source.upper() in _DEFAULT_GROUPS:
            decisions[column] = Decision(STUDY_ID, group, "ID", CHOSEN, STUDY_ID_REASON)
            continue
        if column in moved or other.get(column) in moved:
            decisions[column] = Decision(KEEP, basis=CHOSEN, reason=GPS_REASON)
            continue
        decisions[column] = _decide(
            saved,
            linked(found, column),
            linked(status, column, (None, "", "")),
            group,
        )
    return decisions


# --- Pseudonyms: salted hash tokens ---------------------------------------------


def get_or_create_pii_salt(project_id: str) -> str:
    """Return the project's secret salt, made on first use.

    It stays in the project's logs database and is never exported, so
    someone holding a de-identified file cannot hash a list of names and
    compare. It is stable, so tokens agree across exports.
    """
    stored = duckdb_utils.duckdb_get_table(project_id, "pii_salt", "logs")
    if not stored.is_empty():
        return stored["salt"][0]
    salt = secrets.token_hex(16)
    duckdb_utils.duckdb_save_table(
        project_id, pl.DataFrame({"salt": [salt]}), alias="pii_salt", db_name="logs"
    )
    return salt


def token_prefix(column: str, entity: str = "") -> str:
    """Return a column's pseudonym prefix: its entity, else its name."""
    raw = entity or column
    return "".join(ch if ch.isalnum() else "_" for ch in raw).upper()


def hash_token(value: object, salt: str, prefix: str) -> str:
    """Return a salted pseudonym such as ``PERSON_3fa1b9c2``."""
    digest = hmac.new(salt.encode(), str(value).encode(), hashlib.sha256).hexdigest()
    return f"{prefix}_{digest[:HASH_TOKEN_LENGTH]}"


def _map_values(column: str, convert: Callable[[str], str]) -> pl.Expr:
    return (
        pl.col(column)
        .cast(pl.String)
        .map_elements(convert, return_dtype=pl.String)
        .alias(column)
    )


# --- Pseudonyms: codes -------------------------------------------------------------


def _code_table(alias: str) -> str:
    return f"pii_code_map_{alias}"


def load_code_maps(project_id: str, alias: str) -> dict[str, dict[str, str]]:
    """Return a dataset's saved value-to-code maps: {column: {value: code}}."""
    stored = duckdb_utils.duckdb_get_table(project_id, _code_table(alias), "logs")
    maps: dict[str, dict[str, str]] = {}
    for row in stored.iter_rows(named=True):
        maps.setdefault(row["column"], {})[row["value"]] = row["code"]
    return maps


def save_code_maps(project_id: str, alias: str, maps: Mapping[str, Mapping]) -> None:
    """Keep a dataset's value-to-code maps."""
    rows = [
        {"column": column, "value": value, "code": code}
        for column, mapping in maps.items()
        for value, code in mapping.items()
    ]
    if rows:
        duckdb_utils.duckdb_save_table(
            project_id, pl.DataFrame(rows), alias=_code_table(alias), db_name="logs"
        )


def extend_code_map(mapping: Mapping[str, str], values: Iterable[str], prefix: str):
    """Return ``mapping`` with a code for each new value.

    Codes already given are kept, so exports agree. New values are numbered
    in random order, so a code says nothing about alphabetical rank.
    """
    extended = dict(mapping)
    new_values = sorted(set(values) - set(extended))
    # Not the default generator: its order could be reproduced from a seed.
    secrets.SystemRandom().shuffle(new_values)
    for number, value in enumerate(new_values, start=len(extended) + 1):
        extended[value] = f"{prefix}_{number:03d}"
    return extended


# --- Study IDs -------------------------------------------------------------------
#
# A de-identified dataset gets new unique identifiers in place of the
# originals (IPA's "use new UID in deidentified dataset"; J-PAL's data
# de-identification guide). A study ID is random, tied to no sort order and
# derived from nothing, of one length and always text.
#
# Datasets of a project refer to each other by identifier: a household
# survey, its roster and an individual-level dataset share a household ID.
# So study IDs are not kept per dataset. The project has ONE crosswalk,
# ``study_ids`` in its logs database, of (id group, original value, study
# ID). A column's ID group is, by default, the name it was imported under,
# so same-named identifier columns of different datasets share a group. A
# value's study ID depends on its group and nothing else: not on the
# dataset, the table, the export or the order of anything. That is what
# keeps every link between datasets intact. The crosswalk is never put in a
# package.

STUDY_ID_TABLE = "study_ids"
STUDY_ID_PREFIX = "S"
STUDY_ID_DIGITS = 8
STUDY_ID_REASON = "identifier of a check page"
# A SurveyCTO repeat group's rows point at their parent submission's KEY.
_DEFAULT_GROUPS = {"PARENT_KEY": "KEY"}
_WHOLE_NUMBER = r"^(-?\d+)\.0+$"


_STUDY_ID = re.compile(rf"{STUDY_ID_PREFIX}\d{{{STUDY_ID_DIGITS}}}")


class StudyIdError(Exception):
    """An identifier value has no study ID, so a link would break."""


def id_group(column: str, label: str = "") -> str:
    """Return a column's ID group: the one chosen, else by its name."""
    return label.strip() or _DEFAULT_GROUPS.get(column.upper(), column)


def id_text(column: str | pl.Expr) -> pl.Expr:
    """Return an identifier column as the text its study ID is looked up by.

    Datasets store the same identifier differently: 101 as a number in
    one, "101" or "101.0" as text in another, with a space after it in a
    third. All of them read as "101" here. An empty value is missing.
    """
    expr = pl.col(column) if isinstance(column, str) else column
    text = expr.cast(pl.String).str.strip_chars().str.replace(_WHOLE_NUMBER, "$1")
    return pl.when(text != "").then(text)


def _id_value(value: object) -> str:
    return pl.select(id_text(pl.lit(str(value))))[0, 0] or ""


def id_columns(project_id: str, alias: str, key_col: str = "") -> list[str]:
    """Return the identifier columns ``alias`` may hold: the key and the ID
    column of every check page of the project, plus ``key_col``.

    Of the project, not of the dataset: a roster that carries the household
    ID is no page's own identifier, yet it must get the household survey's
    study IDs, or the link breaks and the real ID ships. ``alias`` comes
    first, so its own key leads the list.
    """
    columns: dict[str, None] = {}
    configs = duckdb_utils.duckdb_get_table(project_id, "check_config", "logs")
    if {"survey_data_name", "survey_key", "survey_id"} <= set(configs.columns):
        pages = configs.sort(pl.col("survey_data_name") != alias, maintain_order=True)
        columns |= dict.fromkeys(pages["survey_key"].drop_nulls())
        columns |= dict.fromkeys(pages["survey_id"].drop_nulls())
    if key_col:
        columns[key_col] = None
    columns.pop("", None)
    return list(columns)


def survey_id_columns(project_id: str, alias: str) -> list[str]:
    """Return the ID column of each check page on ``alias``: the columns a
    correction log's ``ID`` field is read from.
    """
    configs = duckdb_utils.duckdb_get_table(project_id, "check_config", "logs")
    if not {"survey_data_name", "survey_id"} <= set(configs.columns):
        return []
    pages = configs.filter(pl.col("survey_data_name") == alias)
    return list(dict.fromkeys(c for c in pages["survey_id"].drop_nulls() if c))


def load_study_ids(project_id: str) -> dict[str, dict[str, str]]:
    """Return the project's crosswalk: {id group: {original: study ID}}."""
    stored = duckdb_utils.duckdb_get_table(project_id, STUDY_ID_TABLE, "logs")
    groups: dict[str, dict[str, str]] = {}
    for row in stored.iter_rows(named=True):
        groups.setdefault(row["id_group"], {})[row["original"]] = row["study_id"]
    return groups


def check_study_ids(groups: Mapping[str, Mapping[str, str]]) -> None:
    """Raise StudyIdError unless every study ID stands for one value."""
    study_ids = [s for mapping in groups.values() for s in mapping.values()]
    if len(set(study_ids)) != len(study_ids):
        raise StudyIdError(
            "Two identifier values share a study ID, so nothing was saved "
            "and no package was built. Try again; if it repeats, report it."
        )


def save_study_ids(project_id: str, groups: Mapping[str, Mapping[str, str]]) -> None:
    """Keep the project's crosswalk."""
    check_study_ids(groups)
    rows = [
        {"id_group": group, "original": value, "study_id": study_id}
        for group, mapping in groups.items()
        for value, study_id in mapping.items()
    ]
    if rows:
        duckdb_utils.duckdb_save_table(
            project_id, pl.DataFrame(rows), alias=STUDY_ID_TABLE, db_name="logs"
        )


def extend_study_ids(
    groups: Mapping[str, Mapping[str, str]], group: str, values: Iterable[str]
) -> dict[str, dict[str, str]]:
    """Return the crosswalk with a study ID for each new value of ``group``.

    A value that has a study ID keeps it, always. A new one is the prefix
    and ``STUDY_ID_DIGITS`` random digits, different from every study ID of
    the project, whatever its group.
    """
    extended = {name: dict(mapping) for name, mapping in groups.items()}
    mapping = extended.setdefault(group, {})
    taken = {s for each in extended.values() for s in each.values()}
    low, high = 10 ** (STUDY_ID_DIGITS - 1), 10**STUDY_ID_DIGITS
    new_values = sorted(set(values) - set(mapping) - {""})
    if len(taken) + len(new_values) > (high - low) // 2:
        raise StudyIdError("The project has used up its study IDs.")
    random = secrets.SystemRandom()
    for value in new_values:
        while (study_id := f"{STUDY_ID_PREFIX}{random.randrange(low, high)}") in taken:
            pass
        taken.add(study_id)
        mapping[value] = study_id
    return extended


def build_study_ids(
    frames: Iterable[pl.DataFrame],
    decisions: Mapping[str, Decision],
    existing: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, dict[str, str]]:
    """Return the crosswalk with every value of the ``study id`` columns of
    ``frames``.
    """
    frames = list(frames)
    groups = {name: dict(mapping) for name, mapping in (existing or {}).items()}
    for column, decision in decisions.items():
        if decision.action != STUDY_ID:
            continue
        values: set[str] = set()
        for frame in frames:
            if column in frame.columns:
                values.update(frame.select(id_text(column)).to_series().drop_nulls())
        groups = extend_study_ids(groups, decision.label, values)
    return groups


def study_id_crosswalk(project_id: str) -> pl.DataFrame:
    """Return the project's crosswalk: id_group, original, study_id.

    Identifying: it re-identifies every de-identified export, so it belongs
    with the project's PII.
    """
    rows = [
        {"id_group": group, "original": value, "study_id": study_id}
        for group, mapping in load_study_ids(project_id).items()
        for value, study_id in mapping.items()
    ]
    schema = dict.fromkeys(["id_group", "original", "study_id"], pl.String)
    return pl.DataFrame(rows, schema=schema)


def import_study_ids(project_id: str, crosswalk: pl.DataFrame) -> int:
    """Add a saved crosswalk to the project's; return how many IDs it added.

    For a project set up again, or a later survey round, so that values
    keep the study IDs already shared. Original values are read as
    ``id_text`` reads the data, so "101.0" restores the ID of 101. Raises
    StudyIdError when a study ID is not one of ours, or the file disagrees
    with the project: a value with another study ID, or a study ID that
    stands for another value.
    """
    if not {"id_group", "original", "study_id"} <= set(crosswalk.columns):
        raise StudyIdError("A crosswalk has id_group, original and study_id columns.")
    groups = load_study_ids(project_id)
    added = 0
    for row in crosswalk.iter_rows(named=True):
        group, study_id = str(row["id_group"]).strip(), str(row["study_id"]).strip()
        value = _id_value(row["original"]) if row["original"] is not None else ""
        if not group or not value or not _STUDY_ID.fullmatch(study_id):
            raise StudyIdError(
                "The crosswalk has a row without a group or a value, or with "
                f"a study ID that is not {STUDY_ID_PREFIX} and {STUDY_ID_DIGITS} "
                "digits."
            )
        mapping = groups.setdefault(group, {})
        added += value not in mapping
        if mapping.setdefault(value, study_id) != study_id:
            raise StudyIdError(
                f"The crosswalk gives a value of {group} another study ID than "
                "the project has."
            )
    try:
        save_study_ids(project_id, groups)
    except StudyIdError as e:
        raise StudyIdError(
            "The crosswalk uses a study ID the project gave another value."
        ) from e
    return added


def build_code_maps(
    frames: Iterable[pl.DataFrame],
    decisions: Mapping[str, Decision],
    existing: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, dict[str, str]]:
    """Return the code maps of every ``code`` column, over all ``frames``.

    Raw, prepped and corrected data share one map, so a value has one code.
    """
    frames = list(frames)
    maps = {column: dict(mapping) for column, mapping in (existing or {}).items()}
    for column, decision in decisions.items():
        if decision.action != CODE:
            continue
        values: set[str] = set()
        for frame in frames:
            if column in frame.columns:
                values.update(frame[column].drop_nulls().cast(pl.String).unique())
        maps[column] = extend_code_map(
            maps.get(column, {}), values, token_prefix(column)
        )
    return maps


# --- Redaction -------------------------------------------------------------------


@dataclass
class Redactor:
    """Applies decisions to a dataset's tables and logs, the same way to each.

    ``model`` (``load_model()``) adds names, places and indirect
    identifiers (occupation, family relationship, organization, health
    facility, event) to what ``text`` finds; without it ``text`` replaces
    only what the patterns find.
    """

    decisions: Mapping[str, Decision]
    salt: str | None = None
    code_maps: Mapping[str, Mapping[str, str]] | None = None
    model: object | None = None
    study_ids: Mapping[str, Mapping[str, str]] | None = None

    def _study_ids(self, decision: Decision) -> Mapping[str, str]:
        return (self.study_ids or {}).get(decision.label, {})

    def _text(self, column: str, values: list[str]) -> dict[str, str]:
        found = [find_patterns(value) for value in values]
        if self.model is not None and values:
            named = model_spans(values, self.model, context=column, indirect=True)
            found = [a + b for a, b in zip(found, named, strict=True)]
        return {
            value: redact_text(value, spans)
            for value, spans in zip(values, found, strict=True)
        }

    def value(self, column: str, value: object) -> object:
        """Return one value of ``column`` as its decision leaves it.

        For values outside the data, such as a correction's old and new
        value. A dropped column's values are masked.
        """
        decision = self.decisions.get(column)
        if value is None or decision is None or not decision.redacts:
            return value
        text = str(value)
        if decision.action == STUDY_ID:
            return self._study_ids(decision).get(_id_value(text), REDACTED)
        if decision.action == HASH and self.salt:
            return hash_token(text, self.salt, token_prefix(column, decision.entity))
        if decision.action == CODE:
            return (self.code_maps or {}).get(column, {}).get(text, DEFAULT_MASK)
        if decision.action == TEXT:
            return self._text(column, [text])[text]
        return decision.label

    def _redact(self, df: pl.DataFrame, column: str, decision: Decision):
        """Return ``df`` with one column's decision applied."""
        action = decision.action
        codes = (self.code_maps or {}).get(column)
        if (action == HASH and not self.salt) or (action == CODE and not codes):
            logger.warning("Masking %s: nothing to %s it with", column, action)
            action = MASK
        if action == DROP:
            return df.drop(column)
        if action == STUDY_ID:
            try:
                # Strict: a value without a study ID stops the export.
                return df.with_columns(
                    id_text(column)
                    .replace_strict(self._study_ids(decision), return_dtype=pl.String)
                    .alias(column)
                )
            except pl.exceptions.InvalidOperationError as e:
                raise StudyIdError(
                    f"A value of {column} has no study ID, so no package was "
                    "built: links between datasets would break."
                ) from e
        text = pl.col(column).cast(pl.String)
        if action == HASH:
            prefix = token_prefix(column, decision.entity)
            return df.with_columns(
                _map_values(column, lambda v: hash_token(v, self.salt, prefix))
            )
        if action == TEXT:
            texts = df[column].drop_nulls().cast(pl.String).unique().to_list()
            return df.with_columns(text.replace(self._text(column, texts)))
        redacted = (
            text.replace_strict(codes, default=DEFAULT_MASK)
            if action == CODE
            else pl.lit(decision.label)
        )
        return df.with_columns(
            pl.when(pl.col(column).is_not_null())
            .then(redacted)
            .otherwise(pl.lit(None, dtype=pl.String))
            .alias(column)
        )

    def frame(self, df: pl.DataFrame) -> pl.DataFrame:
        """Return ``df`` with every decision applied. Nulls stay null.

        Redacted columns become text. Hash without a salt and code without
        a map fall back to mask, so nothing leaves unredacted.
        """
        result = df
        for column, decision in self.decisions.items():
            if column in result.columns and decision.redacts:
                result = self._redact(result, column, decision)
        return result

    def _log_id(
        self, value: object, key_col: str, id_cols: Iterable[str] | None
    ) -> object:
        """Return a log entry's ``KEY`` or ``ID`` under the study IDs.

        ``KEY`` (``id_cols`` is None) follows the key column. ``ID`` follows
        the first of ``id_cols`` that knows the value; one nobody knows is
        blanked.
        """
        if value is None:
            return None
        if id_cols is None:
            decision = self.decisions.get(key_col)
            return self.value(key_col, value) if decision is not None else value
        decisions = (self.decisions.get(c) for c in id_cols)
        found = (
            self._study_ids(d).get(_id_value(value))
            for d in decisions
            if d is not None and d.action == STUDY_ID
        )
        return next((study_id for study_id in found if study_id), None)

    def log_ids(
        self, log: pl.DataFrame, key_col: str, id_cols: Iterable[str] = ()
    ) -> pl.DataFrame:
        """Return a correction log with its ``KEY`` and ``ID`` fields under
        the study IDs, so the scripts find each record in the exported data.

        ``id_cols`` are the dataset's survey ID columns
        (``survey_id_columns``): another group can hold the same original
        value, so ``ID`` is looked up in theirs only. ``status_reason``,
        which names the key of a record a correction did not find, is
        replaced.
        """
        if log.is_empty() or not {"KEY", "ID"} & set(log.columns):
            return log
        if not any(d.action == STUDY_ID for d in self.decisions.values()):
            return log
        id_cols = list(id_cols)
        rows = []
        for row in log.iter_rows(named=True):
            if "KEY" in row:
                row["KEY"] = self._log_id(row["KEY"], key_col, None)
            if "ID" in row:
                row["ID"] = self._log_id(row["ID"], key_col, id_cols)
            if row.get("status_reason"):
                row["status_reason"] = REDACTED
            rows.append(row)
        return pl.DataFrame(rows, schema=log.schema)

    def correction_log(self, log: pl.DataFrame) -> pl.DataFrame:
        """Return a correction log that holds no value of a redacted column.

        On a redacted column's rows, ``current_value`` and ``new_value``
        (which the generated correction scripts also write out) are
        redacted as the column is, and ``reason``, free text that can quote
        either, is replaced. Rows on a dropped column are left out: the
        scripts would correct a column the data no longer has.
        """
        fields = [f for f in ("current_value", "new_value") if f in log.columns]
        if log.is_empty() or "column" not in log.columns or not fields:
            return log
        rows = []
        for row in log.iter_rows(named=True):
            decision = self.decisions.get(row["column"])
            if decision is None or not decision.redacts:
                rows.append(row)
            elif decision.action != DROP:
                row |= {f: self.value(row["column"], row[f]) for f in fields}
                if row.get("reason"):
                    row["reason"] = REDACTED
                rows.append(row)
        return pl.DataFrame(rows, schema=log.schema)

    @property
    def redacted_columns(self) -> list[str]:
        """The columns whose values are changed or removed."""
        return [c for c, decision in self.decisions.items() if decision.redacts]


def decisions_table(decisions: Mapping[str, Decision]) -> pl.DataFrame:
    """Return the decisions as a table to show or export. Holds no values."""
    return pl.DataFrame(
        [
            {
                "column": column,
                "action": d.action,
                "decided": d.basis,
                "reason": d.reason,
                "entity": d.entity,
            }
            for column, d in decisions.items()
        ],
        schema=dict.fromkeys(
            ["column", "action", "decided", "reason", "entity"], pl.String
        ),
    )
