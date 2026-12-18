"""PII detection, decisions and redaction, and the replication package's gate.

Real DuckDB files. All data here is made up.
"""

import io
import zipfile

import polars as pl
import pytest

from datasure.connectors.local import FileConfig, import_local_file
from datasure.processing import data_dictionary as dd
from datasure.processing import disclosure as dc
from datasure.processing import pii
from datasure.processing import spatial as sp
from datasure.processing.pii import Decision, Detection, Redactor, Review, Span
from datasure.replication.package_builder import (
    REDACTED,
    _redact_prep_log,
    build_replication_package,
)
from datasure.utils.duckdb_utils import duckdb_get_table, duckdb_save_table
from datasure.utils.import_log import save_dictionary_settings, save_local_dataset
from tests.processing.test_data_dictionary import workbook

PROJECT = "proj"


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Use real DuckDB files instead of the conftest mocks."""


@pytest.fixture(autouse=True)
def project_dirs(isolated_cache):
    for folder in ("settings", "data"):
        (isolated_cache / PROJECT / folder).mkdir(parents=True)


class TestPatterns:
    @pytest.mark.parametrize(
        ("text", "label"),
        [
            ("write to rosa.mendez@example.org today", pii.EMAIL),
            ("call +254 712 345 678", pii.PHONE),
            ("card 4111 1111 1111 1111", "CREDIT_CARD"),
            ("pay GB82 WEST 1234 5698 7654 32", "IBAN"),
            ("ssn 536-90-4399", "US_SSN"),
            ("from 192.168.10.4", "IP_ADDRESS"),
            ("see https://example.org/a?b=1", "URL"),
        ],
    )
    def test_finds(self, text, label):
        assert [s.label for s in pii.find_patterns(text)] == [label]

    @pytest.mark.parametrize(
        "text",
        [
            "card 4111 1111 1111 1112",  # fails the Luhn check
            "born 2024-05-17",  # a date, not a phone number
            "from 999.1.1.1",  # not an address
            "plot of 12.5 acres, 3 cows",
        ],
    )
    def test_leaves(self, text):
        found = [s.label for s in pii.find_patterns(text)]
        assert "CREDIT_CARD" not in found
        assert pii.PHONE not in found or "1112" in text
        assert "IP_ADDRESS" not in found

    def test_bad_checksum_iban_is_not_an_iban(self):
        assert "IBAN" not in [
            s.label for s in pii.find_patterns("GB82 WEST 1234 5698 7654 33")
        ]

    def test_overlaps_merge_to_the_widest_label(self):
        spans = [Span(0, 4, "PERSON"), Span(0, 11, "LOCATION"), Span(20, 25, "EMAIL")]
        assert pii.merge_spans(spans) == [
            Span(0, 11, "LOCATION"),
            Span(20, 25, "EMAIL"),
        ]

    def test_redact_text_keeps_the_rest(self):
        text = "Call Rosa on 0712345678 after lunch"
        spans = [Span(5, 9, pii.PERSON), *pii.find_patterns(text)]
        assert pii.redact_text(text, spans) == (
            "Call [PERSON] on [PHONE_NUMBER] after lunch"
        )


class TestNameRule:
    @pytest.mark.parametrize(
        ("column", "entity"),
        [
            ("resp_name", pii.PERSON),
            ("Phone2", pii.PHONE),
            ("hh_latitude", pii.LOCATION),
            ("deviceid", "ID"),
            ("nombre_jefe", pii.PERSON),
        ],
    )
    def test_flags(self, column, entity):
        assert pii.name_rule(column) == entity

    @pytest.mark.parametrize(
        "column", ["filename", "age", "plot_size", "KEY", "cell1x"]
    )
    def test_leaves(self, column):
        assert pii.name_rule(column) is None


class _FakeModel:
    """Tags every capitalised or listed word after the column-name prefix."""

    def __init__(self, people=(), decoys=()):
        self.people, self.decoys = people, decoys

    def batch_extract_entities(self, texts, labels, **_):
        results = []
        for text in texts:
            entities = {label: [] for label in labels}
            for word in self.people:
                at = text.find(word)
                if at >= 0:
                    entities["person"].append({"start": at, "end": at + len(word)})
            for word in self.decoys:
                at = text.find(word)
                if at >= 0:
                    span = {"start": at, "end": at + len(word)}
                    entities["person"].append(span)
                    entities["occupation"].append(span)
            results.append({"entities": entities})
        return results


class TestModelSpans:
    def test_offsets_are_those_of_the_text(self):
        spans = pii.model_spans(["met Amina there"], _FakeModel(["Amina"]), "notes")
        assert spans == [[Span(4, 9, pii.PERSON)]]

    def test_decoys_and_lowercase_words_are_not_names(self):
        model = _FakeModel(people=["husband"], decoys=["Farmer"])
        assert pii.model_spans(["her husband is a Farmer"], model) == [[]]

    def test_indirect_identifiers_are_returned_when_asked(self):
        model = _FakeModel(people=["Amina"], decoys=["nurse"])
        text = "Amina is the only nurse here"
        (spans,) = pii.model_spans([text], model, "notes", indirect=True)
        assert sorted(spans) == [Span(0, 5, pii.PERSON), Span(18, 23, "OCCUPATION")]
        redactor = Redactor({"notes": Decision(pii.TEXT)}, model=model)
        out = redactor.frame(pl.DataFrame({"notes": [text]}))
        assert out["notes"].to_list() == ["[PERSON] is the only [OCCUPATION] here"]

    def test_long_text_is_read_to_the_end(self):
        text = "x" * (pii.MODEL_MAX_CHARS * 2) + " Amina"
        (spans,) = pii.model_spans([text], _FakeModel(people=["Amina"]))
        assert [text[s.start : s.end] for s in spans] == ["Amina"]


class TestDetect:
    def test_names_patterns_and_model(self):
        df = pl.DataFrame(
            {
                "resp_name": ["Amina", "Rosa"],
                "contact": ["0712345678", "0798765432"],
                "notes": ["we met Amina at the well", "Rosa was away from home"],
                "crop": ["maize", "beans"],
                "age": [34, 51],
            }
        )
        found = pii.detect(df, _FakeModel(["Amina", "Rosa"]))
        assert found == {
            "resp_name": Detection(pii.NAME_SOURCE, pii.PERSON, 1.0, pii.DROP),
            "contact": Detection(pii.PATTERN_SOURCE, pii.PHONE, 1.0, pii.DROP),
            "notes": Detection(pii.MODEL_SOURCE, pii.PERSON, 1.0, pii.TEXT),
        }

    def test_a_pattern_inside_long_text_does_not_flag_the_column(self):
        df = pl.DataFrame({"notes": ["she said to call 0712345678 after the harvest"]})
        assert pii.detect(df) == {}


class TestReview:
    def test_round_trip_and_scan_keeps_actions(self):
        pii.save_review(PROJECT, "hh", {"a": Review(action=pii.HASH, label="x")})
        review = pii.merge_scan(
            {"a": Detection(pii.NAME_SOURCE, pii.PERSON)},
            pii.load_review(PROJECT, "hh"),
            scanned=["a", "b"],
        )
        pii.save_review(PROJECT, "hh", review)
        loaded = pii.load_review(PROJECT, "hh")
        assert (loaded["a"].action, loaded["a"].source) == (pii.HASH, pii.NAME_SOURCE)
        assert loaded["b"].source == "" and loaded["b"].scanned_at
        assert pii.load_review(PROJECT, "other") == {}

    def test_unknown_action_is_refused(self):
        with pytest.raises(ValueError, match="Unknown PII action"):
            pii.save_review(PROJECT, "hh", {"a": Review(action="shred")})

    def test_delete(self):
        pii.save_review(PROJECT, "hh", {"a": Review(action=pii.DROP)})
        pii.delete_review(PROJECT, "hh")
        assert pii.load_review(PROJECT, "hh") == {}


DATA = pl.DataFrame(
    {
        "KEY": ["k1", "k2", "k3"],
        "resp_name": ["Amina Yusuf", "Rosa Méndez", None],
        "contact": ["0712345678", "0798765432", "0733222111"],
        "village": ["Kpandai", "Kpandai", "Salaga"],
        "notes": ["call 0712345678 later", "no answer", "moved away"],
        "age": [34, 51, 28],
    }
)


@pytest.fixture
def upload(tmp_path):
    path = tmp_path / "hh.csv"
    DATA.write_csv(path)
    save_local_dataset(PROJECT, FileConfig(alias="hh", filename=str(path)))
    import_local_file(PROJECT, "hh", str(path))
    return "hh"


class TestDecisions:
    def test_precedence(self, upload):
        pii.save_review(
            PROJECT,
            upload,
            {
                "village": Review(action=pii.CODE),
                "contact": Review(action=pii.KEEP),
                "notes": Review(source=pii.MODEL_SOURCE, entity=pii.PERSON),
            },
        )
        decisions = pii.pii_decisions(PROJECT, upload, DATA, protect=("KEY",))
        assert {c: d.action for c, d in decisions.items()} == {
            "KEY": pii.STUDY_ID,  # an identifier of the page
            "resp_name": pii.MASK,  # its name, nobody decided
            "contact": pii.KEEP,  # a pattern, but the reviewer chose
            "village": pii.CODE,
            "notes": pii.MASK,  # the saved model scan
            "age": pii.KEEP,
        }
        assert decisions["resp_name"].basis == pii.UNDECIDED
        assert decisions["resp_name"].label == "[PERSON]"
        assert decisions["village"].basis == pii.CHOSEN

    def test_template_yes_and_no_win_over_detections(self, upload):
        template, issues = dd.read_template(
            workbook(
                [
                    ["variable", "pii"],
                    ["resp_name", "no"],
                    ["age", "yes"],
                ]
            )
        )
        assert template is not None, issues
        save_dictionary_settings(PROJECT, upload, dd.TEMPLATE, template)
        decisions = pii.pii_decisions(PROJECT, upload, DATA)
        assert decisions["resp_name"].action == pii.KEEP
        assert decisions["age"].action == pii.MASK
        assert decisions["contact"].action == pii.MASK  # not in the template

    def test_template_action_is_used_until_the_review_chooses(self, upload):
        template, _ = dd.read_template(
            workbook(
                [
                    ["variable", "pii_action"],
                    ["resp_name", "Hash"],
                    ["age", "drop"],
                    ["contact", "shred"],
                ]
            )
        )
        assert template is not None
        issues = dd.check_overlay(template)
        assert ["pii_action" in i.message for i in issues] == [True]
        save_dictionary_settings(PROJECT, upload, dd.TEMPLATE, template)
        decisions = pii.pii_decisions(PROJECT, upload, DATA)
        assert decisions["resp_name"].action == pii.HASH
        assert decisions["age"].action == pii.DROP
        assert decisions["contact"].action == pii.MASK  # unknown action ignored

        pii.save_review(PROJECT, upload, {"age": Review(action=pii.KEEP)})
        assert pii.pii_decisions(PROJECT, upload, DATA)["age"].action == pii.KEEP

    def test_readiness_says_what_is_settled_and_what_is_not(self, upload):
        from datasure.processing import disclosure
        from datasure.utils import pii_ui

        direct, indirect = pii_ui.readiness(PROJECT, upload, DATA)[:2]
        assert direct[0] and "flagged column(s) masked by default" in direct[1]
        assert indirect[0] is False and "not reviewed" in indirect[1]
        # No quasi-identifiers is an answer too, once it is saved.
        disclosure.save_settings(PROJECT, upload, disclosure.Settings())
        settled, sentence = pii_ui.readiness(PROJECT, upload, DATA)[1]
        assert settled and "reviewed, no columns chosen" in sentence

        settings = disclosure.Settings(qis=("village", "age"), k=2)
        disclosure.save_settings(PROJECT, upload, settings)
        settled, sentence = pii_ui.readiness(PROJECT, upload, DATA)[1]
        assert not settled and "3 record(s) below k=2" in sentence

        accepted = settings.accepted(disclosure.Settings(), "A. Reviewer", "t1")
        disclosure.save_settings(PROJECT, upload, accepted)
        settled, sentence = pii_ui.readiness(PROJECT, upload, DATA)[1]
        assert settled and "accepted by A. Reviewer" in sentence

        disclosure.save_settings(PROJECT, upload, disclosure.Settings(qis=("gone",)))
        assert "no longer in the data" in pii_ui.readiness(PROJECT, upload, DATA)[1][1]

    def test_id_groups_offered_and_an_action_chosen_outright_wins(self, upload):
        from datasure.utils import pii_ui

        choice = {"age": pii_ui.DEFAULT_CHOICE}
        pii_ui.save_actions(PROJECT, upload, choice, {"age": "hhid"})
        table = pii_ui.review_table(PROJECT, upload, DATA)
        assert "hhid" in pii_ui.known_groups(PROJECT, upload, table)
        # The group still sits in the row when the action changes to mask.
        pii_ui.save_actions(PROJECT, upload, {"age": pii.MASK}, {"age": "hhid"})
        assert pii.pii_decisions(PROJECT, upload, DATA)["age"].action == pii.MASK
        assert "hhid" not in pii_ui.known_groups(
            PROJECT, upload, pii_ui.review_table(PROJECT, upload, DATA)
        )

    def test_review_dialog_table_and_save(self, upload):
        from datasure.utils import pii_ui

        table = pii_ui.review_table(PROJECT, upload, DATA, ["resp_name"])
        rows = {r["column"]: r for r in table.iter_rows(named=True)}
        assert rows["resp_name"]["export does"] == pii.STUDY_ID  # a key column
        assert rows["resp_name"]["id group"] == "resp_name"
        assert pii_ui.key_columns(PROJECT, upload) == []
        table = pii_ui.review_table(PROJECT, upload, DATA)
        rows = {r["column"]: r for r in table.iter_rows(named=True)}
        assert rows["resp_name"]["action"] == pii_ui.DEFAULT_CHOICE
        assert rows["resp_name"]["export does"] == pii.MASK
        pii_ui.save_actions(
            PROJECT, upload, {"resp_name": pii.HASH, "age": pii_ui.DEFAULT_CHOICE}
        )
        table = pii_ui.review_table(PROJECT, upload, DATA)
        rows = {r["column"]: r for r in table.iter_rows(named=True)}
        assert rows["resp_name"]["export does"] == pii.HASH
        assert rows["age"]["action"] == pii_ui.DEFAULT_CHOICE
        # Typing another column's group makes the column a study ID in it.
        pii_ui.save_actions(
            PROJECT, upload, {"age": pii_ui.DEFAULT_CHOICE}, {"age": "hhid"}
        )
        decision = pii.pii_decisions(PROJECT, upload, DATA)["age"]
        assert (decision.action, decision.label) == (pii.STUDY_ID, "hhid")

    def test_removing_a_dataset_removes_its_review(self, upload):
        from datasure.utils.import_log import remove_dataset

        pii.save_review(PROJECT, upload, {"age": Review(action=pii.DROP)})
        dc.save_settings(PROJECT, upload, dc.Settings(qis=("age",)))
        sp.save_settings(PROJECT, upload, sp.SpatialSettings(grid_km=2))
        remove_dataset(PROJECT, upload)
        assert sp.load_settings(PROJECT, upload) == sp.SpatialSettings()
        assert pii.load_review(PROJECT, upload) == {}
        assert dc.load_settings(PROJECT, upload) == dc.Settings()

    def test_rules_from_the_editor_rows(self):
        from datasure.utils import pii_ui

        rules, errors = pii_ui.rules_from_rows(
            [
                {"column": "age", "rule": dc.BINS, "value": 10.0},
                {"column": "dob", "rule": dc.YEAR, "value": None},
                {"column": "sex", "rule": "", "value": None},
                {"column": "income", "rule": dc.TOP, "value": None},
            ]
        )
        assert rules == {
            "age": {"kind": dc.BINS, "value": 10.0},
            "dob": {"kind": dc.YEAR},
        }
        assert errors == ["`income`: top-code needs a value above 0."]

    def test_a_renamed_column_shares_its_source_decision(self, upload):
        pii.save_review(PROJECT, upload, {"respondent": Review(action=pii.DROP)})
        renamed = DATA.rename({"resp_name": "respondent"})
        decisions = pii.pii_decisions(
            PROJECT, upload, [renamed, DATA], sources={"respondent": "resp_name"}
        )
        assert decisions["respondent"].action == pii.DROP
        assert decisions["resp_name"].action == pii.DROP


def _redactor(**actions) -> Redactor:
    decisions = {c: Decision(a, "[X]", pii.PERSON) for c, a in actions.items()}
    maps = pii.build_code_maps([DATA], decisions)
    return Redactor(decisions, salt="s3cret", code_maps=maps)


class TestRedactor:
    def test_every_action(self):
        out = _redactor(
            resp_name=pii.HASH,
            contact=pii.DROP,
            village=pii.CODE,
            notes=pii.TEXT,
            age=pii.MASK,
            KEY=pii.KEEP,
        ).frame(DATA)
        assert out.columns == ["KEY", "resp_name", "village", "notes", "age"]
        assert out["KEY"].to_list() == ["k1", "k2", "k3"]
        names = out["resp_name"].to_list()
        assert names[2] is None and names[0] != names[1]
        assert all(n.startswith("PERSON_") and len(n) == 15 for n in names[:2])
        codes = out["village"].to_list()
        assert codes[0] == codes[1] != codes[2]
        assert set(codes) == {"VILLAGE_001", "VILLAGE_002"}
        assert out["notes"].to_list() == [
            "call [PHONE_NUMBER] later",
            "no answer",
            "moved away",
        ]
        assert out["age"].to_list() == ["[X]"] * 3

    def test_hash_is_stable_and_needs_the_salt(self):
        first = _redactor(resp_name=pii.HASH).frame(DATA)["resp_name"]
        again = _redactor(resp_name=pii.HASH).frame(DATA)["resp_name"]
        assert first.to_list() == again.to_list()
        other = Redactor({"resp_name": Decision(pii.HASH)}, salt="other").frame(DATA)
        assert other["resp_name"][0] != first[0]

    def test_hash_without_salt_and_code_without_map_mask(self):
        decisions = {"resp_name": Decision(pii.HASH), "village": Decision(pii.CODE)}
        out = Redactor(decisions).frame(DATA)
        assert out["resp_name"].to_list() == [pii.DEFAULT_MASK] * 2 + [None]
        assert out["village"].to_list() == [pii.DEFAULT_MASK] * 3

    def test_code_maps_keep_earlier_codes(self):
        decisions = {"village": Decision(pii.CODE)}
        first = pii.build_code_maps([DATA], decisions)
        more = DATA.with_columns(pl.lit("Yendi").alias("village"))
        second = pii.build_code_maps([DATA, more], decisions, first)
        assert {k: second["village"][k] for k in first["village"]} == first["village"]
        assert second["village"]["Yendi"] == "VILLAGE_003"

    def test_text_uses_the_model_for_names(self):
        decisions = {"notes": Decision(pii.TEXT)}
        data = pl.DataFrame({"notes": ["Amina said call 0712345678"]})
        out = Redactor(decisions, model=_FakeModel(["Amina"])).frame(data)
        assert out["notes"].to_list() == ["[PERSON] said call [PHONE_NUMBER]"]

    def test_correction_log(self):
        log = pl.DataFrame(
            {
                "KEY": ["k1", "k2", "k3"],
                "column": ["resp_name", "contact", "age"],
                "current_value": ["Amina Yusuf", "0712345678", "34"],
                "new_value": ["Amina Y.", None, "35"],
                "reason": ["Amina Yusuf asked", "wrong number", "typo"],
            }
        )
        out = _redactor(resp_name=pii.HASH, contact=pii.DROP).correction_log(log)
        assert out["current_value"][0].startswith("PERSON_")
        assert out["current_value"][0] != out["new_value"][0]
        # A reason can quote the value; a dropped column's rows are left out.
        assert out["reason"].to_list() == [pii.REDACTED, "typo"]
        assert out.row(1) == ("k3", "age", "34", "35", "typo")


class TestPrepLog:
    def test_steps_on_redacted_columns_lose_their_values(self):
        log = pl.DataFrame(
            {
                "action": ["remove row(s)", "transform column(s)", "remove row(s)"],
                "description": ["drop Amina", "upper", "drop young"],
                "prep_args": [
                    '{"source_columns": ["resp_name"], "condition": "Amina Yusuf"}',
                    '{"source_columns": ["resp_name"], "method": "upper"}',
                    '{"source_columns": ["age"], "condition": "18"}',
                ],
            }
        )
        out, steps = _redact_prep_log(log, {"resp_name"})
        assert steps == [1, 2]
        assert "Amina" not in out.write_csv()
        assert REDACTED in out["prep_args"][0]
        assert out["description"].to_list()[1:] == ["upper", "drop young"]
        assert out["prep_args"][2] == log["prep_args"][2]


def _package(alias: str, **options) -> tuple[zipfile.ZipFile, list[str]]:
    warnings: list[str] = []
    data = build_replication_package(
        project_id=PROJECT,
        project_name="P",
        survey_name="S",
        alias=alias,
        key_col="KEY",
        on_warning=warnings.append,
        **options,
    )
    return zipfile.ZipFile(io.BytesIO(data)), warnings


def _everything(package: zipfile.ZipFile) -> str:
    """Every text file, plus the values of every Parquet file."""
    parts = []
    for name in package.namelist():
        content = package.read(name)
        if name.endswith(".parquet"):
            parts.append(pl.read_parquet(io.BytesIO(content)).write_csv())
        elif not name.endswith(".xlsx"):
            parts.append(content.decode())
    return "\n".join(parts)


def _table(package: zipfile.ZipFile, name: str) -> pl.DataFrame:
    path = f"replication_p_s/3_data/{name}.parquet"
    return pl.read_parquet(io.BytesIO(package.read(path)))


def _dataset(tmp_path, alias: str, data: pl.DataFrame) -> None:
    """Import ``data`` as a dataset with no prep steps."""
    path = tmp_path / f"{alias}.csv"
    data.write_csv(path)
    save_local_dataset(PROJECT, FileConfig(alias=alias, filename=str(path)))
    import_local_file(PROJECT, alias, str(path))
    duckdb_save_table(PROJECT, duckdb_get_table(PROJECT, alias, "raw"), alias, "prep")


class TestLinkedDatasets:
    """A household survey, its roster and an individual-level dataset refer
    to each other by identifier. Every link must survive the study IDs.
    """

    HOUSEHOLDS = pl.DataFrame(
        {
            "KEY": ["uuid:a", "uuid:b", "uuid:c"],
            "hhid": [101, 102, 103],
            "district": ["north", "north", "south"],
        }
    )
    ROSTER = pl.DataFrame(
        {
            "KEY": ["uuid:a/m[1]", "uuid:a/m[2]", "uuid:b/m[1]", "uuid:c/m[1]"],
            "PARENT_KEY": ["uuid:a", "uuid:a", "uuid:b", "uuid:c"],
            # The same households, stored another way.
            "hhid": ["101.0", "101.0", " 102", "103"],
            "member_id": ["101-1", "101-2", "102-1", "103-1"],
        }
    )
    INDIVIDUALS = pl.DataFrame(
        {
            "KEY": ["uuid:x", "uuid:y", "uuid:z"],
            "household": [103, 101, 101],  # the household ID, named otherwise
            "member_id": ["103-1", "101-2", "101-1"],
            "score": [7, 5, 9],
        }
    )

    @pytest.fixture
    def project(self, tmp_path):
        from datasure.utils import pii_ui

        _dataset(tmp_path, "hh", self.HOUSEHOLDS)
        _dataset(tmp_path, "roster", self.ROSTER)
        _dataset(tmp_path, "people", self.INDIVIDUALS)
        duckdb_save_table(
            PROJECT,
            pl.DataFrame(
                {
                    "page_name": ["H", "R", "P"],
                    "survey_data_name": ["hh", "roster", "people"],
                    "survey_key": ["KEY"] * 3,
                    "survey_id": ["hhid", "member_id", "member_id"],
                }
            ),
            "check_config",
            "logs",
        )
        # The one thing a person must say: "household" is the household ID.
        pii_ui.save_actions(
            PROJECT,
            "people",
            {"household": pii_ui.DEFAULT_CHOICE},
            {"household": "hhid"},
        )

    @staticmethod
    def _final(alias: str) -> pl.DataFrame:
        return _table(_package(alias)[0], "3_final/s_corrected")

    @pytest.mark.parametrize(
        "order", [("hh", "roster", "people"), ("people", "roster", "hh")]
    )
    def test_every_link_survives_in_any_export_order(self, project, order):
        out = {alias: self._final(alias) for alias in order}
        hh, roster, people = out["hh"], out["roster"], out["people"]
        crosswalk = pii.study_id_crosswalk(PROJECT)

        def original(group: str, study_ids: pl.Series) -> list[str]:
            ids = crosswalk.filter(pl.col("id_group") == group)
            back = dict(zip(ids["study_id"], ids["original"], strict=True))
            return [back[s] for s in study_ids]

        # No original identifier is left, and no value went missing.
        for table, source in zip(
            (hh, roster, people),
            (self.HOUSEHOLDS, self.ROSTER, self.INDIVIDUALS),
            strict=True,
        ):
            assert table.null_count().sum_horizontal()[0] == 0
            for column in set(table.columns) - {"district", "score"}:
                assert all(v.startswith("S") and len(v) == 9 for v in table[column])
                assert table[column].n_unique() == source[column].n_unique() or (
                    column == "hhid"  # "101.0" and " 102" are 101 and 102
                )
        # Household ID: three datasets, three spellings, one study ID each.
        assert original("hhid", hh["hhid"]) == ["101", "102", "103"]
        assert original("hhid", roster["hhid"]) == ["101", "101", "102", "103"]
        assert original("hhid", people["household"]) == ["103", "101", "101"]
        # A repeat group's rows still point at their parent submission.
        assert (
            original("KEY", roster["PARENT_KEY"]) == self.ROSTER["PARENT_KEY"].to_list()
        )
        assert set(roster["PARENT_KEY"]) == set(hh["KEY"])
        # Every join gives what it gave on the original data.
        joined = people.join(roster.drop("KEY"), on="member_id").join(
            hh.drop("KEY"), on="hhid"
        )
        assert joined.height == 3
        expected = (
            self.INDIVIDUALS.join(self.ROSTER.drop("KEY", "hhid"), on="member_id")
            .join(self.HOUSEHOLDS.drop("KEY"), left_on="household", right_on="hhid")
            .sort("score")
        )
        assert expected.height == 3
        assert joined.sort("score")["district"].to_list() == (
            expected["district"].to_list()
        )
        assert (joined["household"] == joined["hhid"]).all()

    def test_a_value_without_a_study_id_stops_the_export(self):
        decisions = {"hhid": Decision(pii.STUDY_ID, "hhid")}
        redactor = Redactor(decisions, study_ids={"hhid": {"101": "S10000001"}})
        assert redactor.frame(pl.DataFrame({"hhid": [101.0, None]}))[
            "hhid"
        ].to_list() == [
            "S10000001",
            None,
        ]
        with pytest.raises(pii.StudyIdError, match="no study ID"):
            redactor.frame(pl.DataFrame({"hhid": [101, 102]}))

    def test_study_ids_are_random_fixed_length_unique_and_kept(self):
        values = [f"hh{i:04d}" for i in range(500)]
        first = pii.extend_study_ids({}, "hhid", values)
        ids = [first["hhid"][v] for v in values]
        assert len(set(ids)) == 500 and {len(i) for i in ids} == {9}
        assert ids != sorted(ids)  # no sort order to read the originals from
        more = pii.extend_study_ids(first, "hhid", [*values, "new"])
        assert {v: more["hhid"][v] for v in values} == first["hhid"]
        other = pii.extend_study_ids(more, "KEY", values)
        assert not set(other["KEY"].values()) & set(other["hhid"].values())

    def test_a_saved_crosswalk_restores_the_same_study_ids(self, project):
        before = self._final("hh")
        saved = pii.study_id_crosswalk(PROJECT)
        duckdb_save_table(PROJECT, saved.clear(), pii.STUDY_ID_TABLE, "logs")
        assert pii.import_study_ids(PROJECT, saved) == saved.height
        assert self._final("hh").equals(before)
        clash = saved.head(1).with_columns(study_id=pl.lit("S99999999"))
        with pytest.raises(pii.StudyIdError, match="another study ID"):
            pii.import_study_ids(PROJECT, clash)
        taken = saved.head(1).with_columns(original=pl.lit("someone else"))
        with pytest.raises(pii.StudyIdError, match="another value"):
            pii.import_study_ids(PROJECT, taken)

    def test_the_log_finds_records_by_their_study_ids(self):
        decisions = {
            "KEY": Decision(pii.STUDY_ID, "KEY"),
            "hhid": Decision(pii.STUDY_ID, "hhid"),
            "member": Decision(pii.STUDY_ID, "member"),
        }
        study_ids = {
            "KEY": {"k1": "S11111111"},
            # Another group holds the value 101 too, and comes first.
            "member": {"101": "S44444444"},
            "hhid": {"101": "S22222222", "102": "S33333333"},
        }
        redactor = Redactor(decisions, study_ids=study_ids)
        log = pl.DataFrame(
            {
                "KEY": ["k1", "gone"],
                "ID": ["101", "999"],
                "column": ["hhid", "age"],
                "current_value": ["101", "34"],
                "new_value": ["102", "35"],
                "reason": ["hhid 101 should be 102", "typo"],
                "status_reason": [None, "Key 'gone' not found in current data"],
            }
        )
        out = redactor.log_ids(redactor.correction_log(log), "KEY", ["hhid"])
        assert out.rows() == [
            (
                "S11111111",
                "S22222222",
                "hhid",
                "S22222222",
                "S33333333",
                "[REDACTED]",
                None,
            ),
            ("[REDACTED]", None, "age", "34", "35", "typo", "[REDACTED]"),
        ]

    def test_a_restored_crosswalk_is_read_as_the_data_is(self):
        rows = {"id_group": ["hhid"], "original": ["101.0"], "study_id": ["S12345678"]}
        assert pii.import_study_ids(PROJECT, pl.DataFrame(rows)) == 1
        assert pii.load_study_ids(PROJECT) == {"hhid": {"101": "S12345678"}}
        # Restoring what the project already holds adds nothing.
        assert pii.import_study_ids(PROJECT, pl.DataFrame(rows)) == 0
        for bad in ({"study_id": ["101"]}, {"original": [" "]}, {"id_group": [""]}):
            with pytest.raises(pii.StudyIdError, match="row without"):
                pii.import_study_ids(PROJECT, pl.DataFrame(rows | bad))


SECRETS = ["Amina", "Yusuf", "Rosa", "Méndez", "0712345678", "0798765432", "Kpandai"]


class TestPackageGate:
    @pytest.fixture
    def project(self, upload):
        raw = duckdb_get_table(PROJECT, upload, "raw")
        duckdb_save_table(PROJECT, raw, upload, "prep")
        duckdb_save_table(
            PROJECT,
            pl.DataFrame(
                {
                    "action": ["remove row(s)"],
                    "description": ["remove rows where resp_name is Rosa Méndez"],
                    "prep_args": [
                        '{"action": "remove row(s)", "source_columns": '
                        '["resp_name"], "condition": "Rosa Méndez"}'
                    ],
                    "action_index": [0],
                    "status": ["Failed"],
                }
            ),
            f"prep_log_{upload}",
            "logs",
        )
        duckdb_save_table(
            PROJECT,
            pl.DataFrame(
                {
                    "date": ["2026-01-01"],
                    "KEY": ["k1"],
                    "ID": ["1"],
                    "action": ["modify value"],
                    "column": ["resp_name"],
                    "current_value": ["Amina Yusuf"],
                    "new_value": ["Amina Yusuf Ali"],
                    "reason": ["typo"],
                }
            ),
            f"corr_log_{upload}",
            "logs",
        )
        pii.save_review(
            PROJECT,
            upload,
            {"village": Review(action=pii.CODE), "notes": Review(action=pii.TEXT)},
        )
        return upload

    def test_de_identified_by_default(self, project):
        package, warnings = _package(project)
        text = _everything(package)
        for secret in SECRETS:
            assert secret not in text, secret
        final = pl.read_parquet(
            io.BytesIO(
                package.read("replication_p_s/3_data/3_final/s_corrected.parquet")
            )
        )
        assert all(k.startswith("S") and len(k) == 9 for k in final["KEY"])
        assert final["KEY"].n_unique() == 3
        assert final["resp_name"].to_list() == ["[PERSON]", "[PERSON]", None]
        assert final["age"].to_list() == [34, 51, 28]
        assert final["notes"][0] == "call [PHONE_NUMBER] later"
        assert "VILLAGE_00" in final["village"][0]
        readme = package.read("replication_p_s/README.md").decode()
        assert "## De-identification" in readme
        assert "- `resp_name`: mask" in readme
        assert any("Preparation steps 1" in w for w in warnings)
        assert not any(n.endswith("pii_decisions.csv") for n in package.namelist())

    def test_records_below_k_stop_the_package_until_accepted(self, project):
        dc.save_settings(PROJECT, project, dc.Settings(qis=("age",), k=2))
        with pytest.raises(dc.DisclosureRiskError, match="3 of 3 records"):
            _package(project)
        _package(project, include_pii=True)  # not a de-identified package

        accepted = dc.Settings(
            qis=("age",), k=2, accepted_by="A. Reviewer", accepted_at="2026-12-17"
        )
        dc.save_settings(PROJECT, project, accepted)
        _, warnings = _package(project)
        assert any("Accepted by A. Reviewer" in w for w in warnings)

    def test_grouped_values_go_out_in_every_file(self, project):
        dc.save_settings(
            PROJECT,
            project,
            dc.Settings(
                qis=("age",), k=2, rules={"age": {"kind": dc.BINS, "value": 100}}
            ),
        )
        package, _ = _package(project)
        text = _everything(package)
        assert "0-99" in text
        for age in ("34", "51", "28"):
            assert f",{age}\n" not in text and f",{age}," not in text, age
        readme = package.read("replication_p_s/README.md").decode()
        assert "- `age`: grouped into bands of 100" in readme

    def test_gps_points_are_moved_alike_in_every_table(self, tmp_path):
        data = DATA.with_columns(
            gps_lat=pl.Series([9.4, 9.41, 9.42]),
            gps_lon=pl.Series([-0.85, -0.86, -0.87]),
        )
        path = tmp_path / "geo.csv"
        data.write_csv(path)
        save_local_dataset(PROJECT, FileConfig(alias="geo", filename=str(path)))
        import_local_file(PROJECT, "geo", str(path))
        duckdb_save_table(
            PROJECT, duckdb_get_table(PROJECT, "geo", "raw"), "geo", "prep"
        )
        # Coordinates are masked until the GPS settings say to move them.
        assert pii.pii_decisions(PROJECT, "geo", data)["gps_lat"].action == pii.MASK
        sp.save_settings(
            PROJECT, "geo", sp.SpatialSettings("gps_lat", "gps_lon", sp.DISPLACE)
        )
        decision = pii.pii_decisions(PROJECT, "geo", data)["gps_lat"]
        assert (decision.action, decision.reason) == (pii.KEEP, pii.GPS_REASON)

        package, _ = _package("geo")
        tables = [
            pl.read_parquet(io.BytesIO(package.read(f"replication_p_s/3_data/{name}")))
            for name in ("1_raw/s_raw.parquet", "3_final/s_corrected.parquet")
        ]
        assert tables[0]["gps_lat"].to_list() == tables[1]["gps_lat"].to_list()
        for true, lat, lon in zip(
            data.iter_rows(named=True),
            tables[1]["gps_lat"],
            tables[1]["gps_lon"],
            strict=True,
        ):
            km = sp.distance_km(true["gps_lat"], true["gps_lon"], lat, lon)
            assert 0 < km <= 10.001
        readme = package.read("replication_p_s/README.md").decode()
        assert "- `gps_lat`: displaced up to 2 km (urban) or 5 km" in readme

    def test_a_renamed_key_and_coordinate_still_move_alike(self, tmp_path):
        from datasure.replication.package_builder import _aliases, _move_gps

        raw = pl.DataFrame({"KEY": ["k1", "k2"], "lat": [9.4, 9.4], "lon": [1.0, 1.0]})
        final = raw.rename({"KEY": "uid", "lat": "y"})
        settings = sp.SpatialSettings("y", "lon", sp.DISPLACE)
        sources = {"uid": "KEY", "y": "lat"}
        (raw_out, final_out), _, _ = _move_gps(
            settings, [raw, final], pl.DataFrame(), sources, "salt", "uid", print
        )
        assert raw_out["lat"].to_list() == final_out["y"].to_list()
        assert raw_out["lat"][0] != raw_out["lat"][1]  # by key, not by point

        steps = pl.DataFrame(
            {
                "action": ["rename column(s)", "rename column(s)"],
                "prep_args": [
                    '{"source_columns": ["lat"], "column_names": ["mid"]}',
                    '{"source_columns": ["mid"], "column_names": ["y"]}',
                ],
            }
        )
        assert _aliases(steps, {"y"}) == {"y", "mid", "lat"}

    def test_half_a_gps_point_is_emptied_with_a_warning(self):
        from datasure.replication.package_builder import _move_gps

        raw = pl.DataFrame({"KEY": ["k1"], "lat": [9.4], "lon": [1.0]})
        final = raw.drop("lon")
        settings = sp.SpatialSettings("lat", "lon", sp.DISPLACE)
        warnings: list[str] = []
        (raw_out, final_out), _, actions = _move_gps(
            settings, [raw, final], pl.DataFrame(), {}, "salt", "KEY", warnings.append
        )
        assert final_out["lat"].to_list() == [None]
        assert raw_out["lat"][0] not in (None, 9.4)
        assert len(warnings) == 1 and "`lat` was emptied" in warnings[0]
        assert actions["lat"].startswith("emptied where the other coordinate")
        assert actions["lon"].startswith("displaced")

    def test_study_ids_replace_the_identifiers_everywhere(self, project):
        duckdb_save_table(
            PROJECT,
            pl.DataFrame(
                {
                    "page_name": ["S"],
                    "survey_data_name": [project],
                    "survey_key": ["KEY"],
                    "survey_id": ["age"],  # stands in for a respondent ID
                }
            ),
            "check_config",
            "logs",
        )
        first, _ = _package(project)
        text = _everything(first)
        for key in ("k1", "k2", "k3"):
            assert key not in text, key
        final = _table(first, "3_final/s_corrected")
        raw = _table(first, "1_raw/s_raw")
        assert final["KEY"].to_list() == raw["KEY"].to_list()
        assert all(v.startswith("S") and len(v) == 9 for v in final["age"])
        # The scripts and the log find a record by its study ID.
        log = first.read("replication_p_s/4_output/3_logs/correction_log.csv").decode()
        do = first.read("replication_p_s/2_scripts/4_corrections.do").decode()
        assert final["KEY"][0] in log and final["KEY"][0] in do
        readme = first.read("replication_p_s/README.md").decode()
        assert "- `KEY`: study id" in readme

        # The same record keeps its study ID; the crosswalk stays behind.
        again, _ = _package(project)
        assert _table(again, "3_final/s_corrected")["KEY"].to_list() == (
            final["KEY"].to_list()
        )
        crosswalk = pii.study_id_crosswalk(PROJECT)
        keys = crosswalk.filter(pl.col("id_group") == "KEY")
        assert dict(zip(keys["original"], keys["study_id"], strict=True)) == dict(
            zip(["k1", "k2", "k3"], final["KEY"], strict=True)
        )
        assert not any("crosswalk" in name for name in again.namelist())

        with_pii, _ = _package(project, include_pii=True)
        assert "k1" in _everything(with_pii)

    def test_salt_is_not_made_or_exported_without_a_hash(self, project):
        package, _ = _package(project)
        assert duckdb_get_table(PROJECT, "pii_salt", "logs").is_empty()
        assert not any("salt" in n for n in package.namelist())

    def test_hash_never_exports_the_salt(self, project):
        pii.save_review(PROJECT, project, {"resp_name": Review(action=pii.HASH)})
        package, _ = _package(project)
        salt = pii.get_or_create_pii_salt(PROJECT)
        assert salt not in _everything(package)

    def test_include_pii_keeps_the_data_and_lists_the_decisions(self, project):
        package, _ = _package(project, include_pii=True)
        text = _everything(package)
        assert "Amina Yusuf" in text
        decisions = package.read(
            "replication_p_s/4_output/3_logs/pii_decisions.csv"
        ).decode()
        assert "resp_name,mask" in decisions and "Amina" not in decisions
        readme = package.read("replication_p_s/README.md").decode()
        assert "includes personally identifiable information" in readme
