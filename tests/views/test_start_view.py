"""Tests for start_view.py - actual imports with proper mocking."""

import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from datasure.utils import projects
from datasure.utils.demo_lifecycle import DEMO_RESET_FAILED_MESSAGE
from datasure.utils.onboarding_utils import DEMO_PROJECT_ID
from datasure.utils.update_check import UPDATE_BANNER_DISMISSED_KEY, UpdateInfo

# --- Module import setup ---
# Unlike most view pages, start_view.py has no project guard: it renders its
# whole page unconditionally at import time. Layout primitives must be
# context-manager capable, and st.tabs must return enough entries for the
# "Learn more" section's 5 workflow tabs, before the module can be imported.
_st = sys.modules["streamlit"]


def _make_columns(spec, **_kwargs):
    """Return one context-manager mock per requested column."""
    n = spec if isinstance(spec, int) else len(spec)
    return [MagicMock() for _ in range(n)]


_st.columns = MagicMock(side_effect=_make_columns)
_st.container = MagicMock()
_st.popover = MagicMock()
_st.tabs = MagicMock(return_value=[MagicMock() for _ in range(5)])

# The project list renders unconditionally at import time (toolbar, pinned
# demo row, and an empty-state message since there are no projects yet), all
# of which read the project registry via get_cache_path. Patch it to a
# throwaway temp dir so import never touches the real cache. show_demo_intro
# is patched too: with no demo project yet, it's called for real - and it
# calls real streamlit's st.info, which (when sys.modules["streamlit"] has
# been swapped for a mock elsewhere) can fail deep inside streamlit's own
# lazy submodule import for emoji extraction.
_fake_import_cache_dir = Path(tempfile.mkdtemp(prefix="datasure_start_view_import_"))

with (
    patch(
        "datasure.utils.cache_utils.get_cache_path",
        side_effect=lambda *parts: _fake_import_cache_dir.joinpath(*parts),
    ),
    # Already imported above, so it holds its own reference to the function
    patch.object(
        projects,
        "get_cache_path",
        side_effect=lambda *parts: _fake_import_cache_dir.joinpath(*parts),
    ),
    patch("datasure.utils.onboarding_utils.show_demo_intro"),
):
    import datasure.views.start_view as start_view


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    """Point start_view's get_cache_path at a fresh temp dir for each test.

    Also re-asserts the layout-primitive mocks this module needs (other view
    test files share the same underlying mock streamlit module and can leave
    `.columns`/`.container`/`.popover` reconfigured differently).
    """
    for module in (start_view, projects):
        monkeypatch.setattr(
            module, "get_cache_path", lambda *parts: tmp_path.joinpath(*parts)
        )
    monkeypatch.setattr(_st, "columns", MagicMock(side_effect=_make_columns))
    monkeypatch.setattr(_st, "container", MagicMock())
    monkeypatch.setattr(_st, "popover", MagicMock())


# === PURE VALIDATION FUNCTION TESTS === #


class TestValidateProjectId:
    """Test valid_project_id."""

    def test_valid_id(self):
        assert projects.valid_project_id("abcd1234") is True

    def test_too_short(self):
        assert projects.valid_project_id("abc123") is False

    def test_non_alnum(self):
        assert projects.valid_project_id("abcd-234") is False


class TestGetProjectId:
    """Test get_project_id."""

    def test_deterministic(self):
        assert start_view.get_project_id("My Project") == start_view.get_project_id(
            "My Project"
        )

    def test_different_names_different_ids(self):
        assert start_view.get_project_id("Project A") != start_view.get_project_id(
            "Project B"
        )

    def test_length_and_format(self):
        project_id = start_view.get_project_id("Any Project Name")
        assert len(project_id) == 8
        assert projects.valid_project_id(project_id)


class TestValidProjectName:
    """Test valid_project_name."""

    def test_empty_name(self, monkeypatch):
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)
        assert start_view.valid_project_name("") is False
        mock_error.assert_called_once()

    def test_too_short(self, monkeypatch):
        monkeypatch.setattr(_st, "error", MagicMock())
        assert start_view.valid_project_name("ab") is False

    def test_invalid_characters(self, monkeypatch):
        monkeypatch.setattr(_st, "error", MagicMock())
        assert start_view.valid_project_name("bad!name") is False

    def test_valid_name(self, monkeypatch):
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)
        assert start_view.valid_project_name("My Project-1") is True
        mock_error.assert_not_called()


class TestNowStr:
    """Test now_str."""

    def test_matches_expected_format(self):
        # Raises ValueError if the format doesn't match.
        datetime.strptime(projects.now_str(), "%Y-%m-%d %H:%M:%S")


# === PROJECT REGISTRY PERSISTENCE TESTS === #


class TestUpdateProjects:
    """Test update_projects (registry I/O itself is covered in
    tests/utils/test_project_registry.py).
    """

    def test_writes_json(self, tmp_path):
        projects.update_projects(
            lambda p: p.update({"abcd1234": {"name": "X"}}) or True
        )
        written = json.loads((tmp_path / "projects.json").read_text())
        assert written == {"abcd1234": {"name": "X"}}


class TestLoadProjects:
    """Test load_projects."""

    def test_no_file_returns_empty_dict(self):
        assert start_view.load_projects() == {}

    def test_reads_existing_file(self, tmp_path):
        (tmp_path / "projects.json").write_text(
            json.dumps({"abcd1234": {"name": "Test"}})
        )
        assert start_view.load_projects() == {"abcd1234": {"name": "Test"}}

    def test_corrupt_file_returns_empty_dict(self, tmp_path):
        (tmp_path / "projects.json").write_text('{"abcd1234": {"na')
        assert start_view.load_projects() == {}


class TestSaveProject:
    """Test save_project."""

    def test_invalid_id_raises(self):
        with pytest.raises(ValueError, match="Invalid project ID"):
            start_view.save_project("My Project", "bad-id")

    def test_creates_directories_and_metadata(self, tmp_path):
        start_view.save_project("My Project", "abcd1234")
        project_path = tmp_path / "abcd1234"
        assert (project_path / "data").is_dir()
        assert (project_path / "settings").is_dir()
        info = json.loads((project_path / "settings" / "project_info.json").read_text())
        assert "created_at" in info

    def test_registers_project(self, tmp_path):
        start_view.save_project("My Project", "abcd1234")
        projects = json.loads((tmp_path / "projects.json").read_text())
        assert projects["abcd1234"]["name"] == "My Project"
        assert "created_at" in projects["abcd1234"]
        assert "last_used" in projects["abcd1234"]

    def test_existing_project_preserves_created_at(self, tmp_path):
        start_view.save_project("My Project", "abcd1234")
        first = json.loads((tmp_path / "projects.json").read_text())["abcd1234"]

        start_view.save_project("My Project", "abcd1234")
        second = json.loads((tmp_path / "projects.json").read_text())["abcd1234"]

        assert second["created_at"] == first["created_at"]

    def test_project_dir_without_info_file_recreates_it(self, tmp_path):
        project_path = tmp_path / "abcd1234"
        (project_path / "settings").mkdir(parents=True)
        (project_path / "data").mkdir()

        start_view.save_project("My Project", "abcd1234")

        assert (project_path / "settings" / "project_info.json").exists()


class TestDeleteProject:
    """Test delete_project."""

    def test_delete_existing_project(self, tmp_path, monkeypatch):
        start_view.save_project("My Project", "abcd1234")
        mock_success = MagicMock()
        monkeypatch.setattr(_st, "success", mock_success)

        start_view.delete_project("abcd1234")

        assert "abcd1234" not in start_view.load_projects()
        assert not (tmp_path / "abcd1234").exists()
        mock_success.assert_called_once()

    def test_delete_nonexistent_project_shows_error(self, monkeypatch):
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)

        start_view.delete_project("abcd1234")

        mock_error.assert_called_once()

    def test_delete_invalid_id_shows_error(self, monkeypatch):
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)

        start_view.delete_project("bad-id")

        mock_error.assert_called_once()


class TestNonDemoProjects:
    """Test _non_demo_projects."""

    def test_empty_registry(self):
        assert start_view._non_demo_projects({}) == []

    def test_excludes_demo_projects(self):
        projects = {
            "demoid": {"name": "Demo Copy", "is_demo": True},
            start_view.DEMO_PROJECT_ID: {"name": "DataSure Demo"},
            "id1": {"name": "Real Project"},
        }
        rows = start_view._non_demo_projects(projects)
        assert rows == [("id1", {"name": "Real Project"})]


class TestFilterAndSortProjects:
    """Test _filter_and_sort_projects."""

    ROWS: ClassVar = [
        ("id1", {"name": "Older", "last_used": "2024-01-01 00:00:00"}),
        ("id2", {"name": "Newer", "last_used": "2024-06-01 00:00:00"}),
    ]

    def test_sorts_by_last_used_most_recent_first(self):
        result = start_view._filter_and_sort_projects(self.ROWS, "", "Last used")
        assert [pid for pid, _ in result] == ["id2", "id1"]

    def test_sorts_by_name(self):
        result = start_view._filter_and_sort_projects(self.ROWS, "", "Name")
        assert [pid for pid, _ in result] == ["id2", "id1"]

    def test_filters_by_case_insensitive_substring(self):
        result = start_view._filter_and_sort_projects(self.ROWS, "new", "Name")
        assert [pid for pid, _ in result] == ["id2"]

    def test_empty_search_matches_all(self):
        result = start_view._filter_and_sort_projects(self.ROWS, "", "Name")
        assert len(result) == 2

    def test_no_match_returns_empty(self):
        result = start_view._filter_and_sort_projects(self.ROWS, "zzz", "Name")
        assert result == []


class TestProjectStats:
    """Test _project_stats."""

    def test_returns_dataset_and_page_counts(self):
        with (
            patch(
                "datasure.views.start_view.duckdb_get_aliases",
                return_value=["household", "individual"],
            ),
            patch("datasure.views.start_view.ConfigurationService") as mock_cs,
        ):
            mock_cs.return_value.get_all_configurations.return_value.height = 3
            result = start_view._project_stats("abcd1234")

        assert result == (2, 3)


# === PROJECT ACTIVATION / NAVIGATION TESTS === #


class TestActivateProject:
    """Test _activate_project."""

    def test_sets_state_syncs_and_switches_page(self, monkeypatch):
        monkeypatch.setitem(_st.session_state, "st_project_id", None)
        monkeypatch.setitem(_st.session_state, "st_import_data_page", "import_page")
        mock_switch_page = MagicMock()
        monkeypatch.setattr(_st, "switch_page", mock_switch_page)

        with patch("datasure.views.start_view.ConfigurationService") as mock_cs:
            start_view._activate_project("abcd1234")

        assert _st.session_state["st_project_id"] == "abcd1234"
        mock_cs.assert_called_once_with("abcd1234")
        mock_cs.return_value.sync_output_view_files.assert_called_once()
        mock_switch_page.assert_called_once_with("import_page")


class TestRecordLastUsed:
    """Test that opening a project stamps last_used in the registry."""

    def _open(self, monkeypatch, project_id):
        monkeypatch.setitem(_st.session_state, "st_import_data_page", "import_page")
        monkeypatch.setattr(_st, "switch_page", MagicMock())
        with patch("datasure.views.start_view.ConfigurationService"):
            start_view._activate_project(project_id)

    def test_activation_updates_last_used(self, tmp_path, monkeypatch):
        (tmp_path / "projects.json").write_text(
            json.dumps(
                {
                    "abcd1234": {
                        "name": "P",
                        "created_at": "2025-01-01 00:00:00",
                        "last_used": "2025-01-01 00:00:00",
                    }
                }
            )
        )
        self._open(monkeypatch, "abcd1234")
        entry = json.loads((tmp_path / "projects.json").read_text())["abcd1234"]
        assert entry["last_used"] > "2025-01-01 00:00:00"
        assert entry["created_at"] == "2025-01-01 00:00:00"
        datetime.strptime(entry["last_used"], "%Y-%m-%d %H:%M:%S")

    def test_unknown_project_leaves_registry_untouched(self, tmp_path, monkeypatch):
        registry = {"abcd1234": {"name": "P", "last_used": "2025-01-01 00:00:00"}}
        (tmp_path / "projects.json").write_text(json.dumps(registry))
        self._open(monkeypatch, "zzzz9999")
        assert json.loads((tmp_path / "projects.json").read_text()) == registry

    def test_unwritable_registry_still_opens_project(self, tmp_path, monkeypatch):
        registry = {"abcd1234": {"name": "P", "last_used": "2025-01-01 00:00:00"}}
        (tmp_path / "projects.json").write_text(json.dumps(registry))
        monkeypatch.setattr(
            "datasure.utils.project_registry.os.replace",
            MagicMock(side_effect=OSError("read-only")),
        )
        self._open(monkeypatch, "abcd1234")
        assert _st.session_state["st_project_id"] == "abcd1234"
        # The failed write left the previous registry intact.
        assert json.loads((tmp_path / "projects.json").read_text()) == registry


class TestCreateAndLoadProject:
    """Test _create_and_load_project."""

    def test_saves_project_then_activates_it(self, tmp_path):
        with patch("datasure.views.start_view._activate_project") as mock_activate:
            start_view._create_and_load_project("My Project", "abcd1234")

        assert "abcd1234" in start_view.load_projects()
        mock_activate.assert_called_once_with("abcd1234")


class TestDeleteProjectAndReset:
    """Test _delete_project_and_reset."""

    def test_deletes_project_and_clears_session_state(self, tmp_path, monkeypatch):
        start_view.save_project("My Project", "abcd1234")
        monkeypatch.setitem(_st.session_state, "st_project_id", "abcd1234")

        start_view._delete_project_and_reset("abcd1234")

        assert start_view.load_projects() == {}
        assert _st.session_state["st_project_id"] == ""


# === HANDLER FUNCTION TESTS (with mocked Streamlit widgets) === #


class TestRenderNewProjectModeSwitch:
    """Test _render_new_project_mode_switch."""

    def test_defaults_to_blank(self):
        _st.session_state.pop("new_project_mode", None)
        assert start_view._render_new_project_mode_switch() == "blank"

    def test_clicking_config_button_switches_and_persists(self, monkeypatch):
        _st.session_state.pop("new_project_mode", None)
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(side_effect=lambda label=None, *a, **k: "configuration" in label),
        )

        mode = start_view._render_new_project_mode_switch()

        assert mode == "config"
        assert _st.session_state["new_project_mode"] == "config"

    def test_clicking_blank_button_switches_back(self, monkeypatch):
        _st.session_state["new_project_mode"] = "config"
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(
                side_effect=lambda label=None, *a, **k: "Start from scratch" in label
            ),
        )

        mode = start_view._render_new_project_mode_switch()

        assert mode == "blank"
        assert _st.session_state["new_project_mode"] == "blank"

    def test_no_click_keeps_current_mode(self, monkeypatch):
        _st.session_state["new_project_mode"] = "config"
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        assert start_view._render_new_project_mode_switch() == "config"


class TestRenderNewProjectForm:
    """Test _render_new_project_form."""

    def _mock_button_for_label(self, monkeypatch, wanted_label):
        """Only the button whose label contains `wanted_label` reports a click."""
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(side_effect=lambda label=None, *a, **k: wanted_label in label),
        )

    def test_blank_mode_creates_and_activates_the_project(self, tmp_path, monkeypatch):
        """No confirmation dialog: this dialog can't open a second one."""
        _st.session_state["new_project_mode"] = "blank"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value="My New Project"))
        self._mock_button_for_label(monkeypatch, "Create Project")

        with patch("datasure.views.start_view._activate_project") as mock_activate:
            start_view._render_new_project_form()

        project_id = start_view.get_project_id("My New Project")
        assert project_id in start_view.load_projects()
        mock_activate.assert_called_once_with(project_id)

    def test_duplicate_name_shows_error_and_stops(self, tmp_path, monkeypatch):
        existing_id = start_view.get_project_id("Existing")
        start_view.save_project("Existing", existing_id)
        _st.session_state["new_project_mode"] = "blank"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value="Existing"))
        self._mock_button_for_label(monkeypatch, "Create Project")
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)
        monkeypatch.setattr(_st, "stop", MagicMock(side_effect=StopIteration))

        with (
            patch("datasure.views.start_view._activate_project") as mock_activate,
            pytest.raises(StopIteration),
        ):
            start_view._render_new_project_form()

        mock_error.assert_called_once()
        mock_activate.assert_not_called()

    def test_no_button_click_does_nothing(self, monkeypatch):
        _st.session_state["new_project_mode"] = "blank"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value=""))
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with patch("datasure.views.start_view._activate_project") as mock_activate:
            start_view._render_new_project_form()

        mock_activate.assert_not_called()

    def _mock_uploaded_config_file(self, content: str) -> MagicMock:
        """Build a fake `st.file_uploader` return value with the given content."""
        mock_file = MagicMock()
        mock_file.getvalue.return_value = content
        return mock_file

    def test_from_configuration_file_creates_project_and_stores_bundle(
        self, tmp_path, monkeypatch
    ):
        """Clicking through doesn't open a second dialog (Streamlit forbids
        nesting one), so it stores the bundle and reruns instead.
        """
        _st.session_state.pop("new_project_created_id", None)
        _st.session_state.pop("new_project_bundle", None)
        _st.session_state["new_project_mode"] = "config"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value="My New Project"))
        self._mock_button_for_label(monkeypatch, "Create Project & Continue")
        uploaded = self._mock_uploaded_config_file(
            json.dumps({"exported_from_project": "Other Project", "exported_at": "t"})
        )
        monkeypatch.setattr(_st, "file_uploader", MagicMock(return_value=uploaded))

        start_view._render_new_project_form()

        project_id = start_view.get_project_id("My New Project")
        assert project_id in start_view.load_projects()
        assert _st.session_state["new_project_created_id"] == project_id
        assert (
            _st.session_state["new_project_bundle"].exported_from_project
            == "Other Project"
        )

    def test_from_configuration_file_button_disabled_without_upload(self, monkeypatch):
        _st.session_state.pop("new_project_created_id", None)
        _st.session_state["new_project_mode"] = "config"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value="My New Project"))
        monkeypatch.setattr(_st, "file_uploader", MagicMock(return_value=None))
        mock_button = MagicMock(return_value=False)
        monkeypatch.setattr(_st, "button", mock_button)

        start_view._render_new_project_form()

        assert "new_project_created_id" not in _st.session_state
        submit_call = next(
            call
            for call in mock_button.call_args_list
            if "Create Project & Continue" in call.args[0]
        )
        assert submit_call.kwargs["disabled"] is True

    def test_from_configuration_file_invalid_upload_shows_error(self, monkeypatch):
        _st.session_state.pop("new_project_created_id", None)
        _st.session_state["new_project_mode"] = "config"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value="My New Project"))
        uploaded = self._mock_uploaded_config_file("not json")
        monkeypatch.setattr(_st, "file_uploader", MagicMock(return_value=uploaded))
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)

        start_view._render_new_project_form()

        mock_error.assert_called_once()
        assert "new_project_created_id" not in _st.session_state

    def test_from_configuration_file_unexpected_parse_error_shows_error(
        self, monkeypatch
    ):
        """A non-JSON/non-ValidationError parse failure must still surface an
        error - not leave the button silently disabled with no explanation.
        """
        _st.session_state.pop("new_project_created_id", None)
        _st.session_state["new_project_mode"] = "config"
        monkeypatch.setattr(_st, "text_input", MagicMock(return_value="My New Project"))
        uploaded = self._mock_uploaded_config_file("{}")
        monkeypatch.setattr(_st, "file_uploader", MagicMock(return_value=uploaded))
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)

        with patch(
            "datasure.views.start_view.parse_project_config",
            side_effect=TypeError("boom"),
        ):
            start_view._render_new_project_form()

        mock_error.assert_called_once()
        assert "new_project_created_id" not in _st.session_state

    def test_resumes_resolution_after_project_already_created(self, monkeypatch):
        """Once created_id is set, the form skips straight to resolve/apply
        on every later rerun, instead of asking for name/mode again.
        """
        _st.session_state["new_project_created_id"] = "abcd1234"
        _st.session_state["new_project_bundle"] = "a-bundle-placeholder"

        with patch(
            "datasure.views.start_view.render_config_resolution_and_apply"
        ) as mock_resolve:
            start_view._render_new_project_form()

        mock_resolve.assert_called_once()
        assert mock_resolve.call_args.args[0] == "abcd1234"
        assert mock_resolve.call_args.args[1] == "a-bundle-placeholder"


class TestRenderProjectRow:
    """Test _render_project_row."""

    def test_open_activates_the_project(self, tmp_path, monkeypatch):
        project_id = start_view.get_project_id("My Project")
        start_view.save_project("My Project", project_id)
        monkeypatch.setattr(_st, "button", MagicMock(return_value=True))
        mock_popover = MagicMock()
        monkeypatch.setattr(_st, "popover", mock_popover)

        with (
            patch("datasure.views.start_view._project_stats", return_value=(0, 0)),
            patch("datasure.views.start_view._activate_project") as mock_activate,
            patch("datasure.views.start_view._show_delete_project_option"),
            patch("datasure.views.start_view._show_update_from_config_option"),
            patch("datasure.views.start_view._show_export_config_option"),
        ):
            start_view._render_project_row(
                project_id, {"name": "My Project", "last_used": "today"}, {}
            )

        mock_activate.assert_called_once_with(project_id)
        # Regression: the popover needs a project-specific key, or rendering
        # more than one project's row raises StreamlitDuplicateElementId.
        assert mock_popover.call_args.kwargs["key"] == f"project_menu_{project_id}"

    def test_no_click_does_not_activate(self, monkeypatch):
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with (
            patch("datasure.views.start_view._project_stats", return_value=(0, 0)),
            patch("datasure.views.start_view._activate_project") as mock_activate,
            patch("datasure.views.start_view._show_delete_project_option"),
            patch("datasure.views.start_view._show_update_from_config_option"),
            patch("datasure.views.start_view._show_export_config_option"),
        ):
            start_view._render_project_row(
                "abcd1234", {"name": "My Project", "last_used": "today"}, {}
            )

        mock_activate.assert_not_called()

    def test_menu_renders_export_update_and_delete_options(self, monkeypatch):
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with (
            patch("datasure.views.start_view._project_stats", return_value=(2, 1)),
            patch(
                "datasure.views.start_view._show_delete_project_option"
            ) as mock_delete,
            patch(
                "datasure.views.start_view._show_update_from_config_option"
            ) as mock_update,
            patch(
                "datasure.views.start_view._show_export_config_option"
            ) as mock_export,
        ):
            start_view._render_project_row(
                "abcd1234", {"name": "My Project", "last_used": "today"}, {}
            )

        mock_export.assert_called_once_with("My Project", "abcd1234")
        mock_update.assert_called_once_with("My Project", "abcd1234")
        mock_delete.assert_called_once_with("My Project", "abcd1234", {})

    def test_rendering_row_builds_no_export_bundle(self, monkeypatch):
        """Listing projects must not export each one's configuration."""
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with (
            patch("datasure.views.start_view._project_stats", return_value=(2, 1)),
            patch("datasure.views.start_view.export_project_config") as mock_export,
        ):
            start_view._render_project_row(
                "abcd1234", {"name": "My Project", "last_used": "today"}, {}
            )

        mock_export.assert_not_called()


class TestShowDeleteProjectOption:
    """Test _show_delete_project_option."""

    def test_click_opens_confirm_dialog(self, monkeypatch):
        mock_button = MagicMock(return_value=True)
        monkeypatch.setattr(_st, "button", mock_button)

        with patch("datasure.views.start_view.confirm_dialog") as mock_confirm:
            start_view._show_delete_project_option("My Project", "abcd1234", {})

        mock_confirm.assert_called_once()
        assert mock_confirm.call_args.kwargs["confirm_label"] == "Delete project"
        # Regression: the button needs a project-specific key, or rendering
        # more than one project's row raises StreamlitDuplicateElementId.
        assert mock_button.call_args.kwargs["key"] == "delete_project_abcd1234"

    def test_no_click_does_nothing(self, monkeypatch):
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with patch("datasure.views.start_view.confirm_dialog") as mock_confirm:
            start_view._show_delete_project_option("My Project", "abcd1234", {})

        mock_confirm.assert_not_called()


class TestShowExportConfigOption:
    """Test _show_export_config_option."""

    def test_no_click_builds_no_bundle(self, monkeypatch):
        """Rendering the menu must not export anything until the dialog opens."""
        mock_button = MagicMock(return_value=False)
        monkeypatch.setattr(_st, "button", mock_button)

        with (
            patch("datasure.views.start_view.export_project_config") as mock_export,
            patch("datasure.views.start_view._export_config_dialog") as mock_dialog,
        ):
            start_view._show_export_config_option("My Project", "abcd1234")

        mock_export.assert_not_called()
        mock_dialog.assert_not_called()
        # Regression: the button needs a project-specific key, or rendering
        # more than one project's row raises StreamlitDuplicateElementId.
        assert mock_button.call_args.kwargs["key"] == "export_config_abcd1234"

    def test_click_opens_export_dialog(self, monkeypatch):
        monkeypatch.setattr(_st, "button", MagicMock(return_value=True))

        with patch("datasure.views.start_view._export_config_dialog") as mock_dialog:
            start_view._show_export_config_option("My Project", "abcd1234")

        mock_dialog.assert_called_once_with("My Project", "abcd1234")


class TestRenderExportConfigForm:
    """Test _render_export_config_form, the body of the export dialog."""

    def _render(self, monkeypatch, ticked):
        mock_checkbox = MagicMock(return_value=ticked)
        mock_download = MagicMock()
        monkeypatch.setattr(_st, "checkbox", mock_checkbox)
        monkeypatch.setattr(_st, "download_button", mock_download)
        mock_bundle = MagicMock()
        mock_bundle.model_dump_json.return_value = '{"bundle_version": 2}'
        with patch(
            "datasure.views.start_view.export_project_config",
            return_value=mock_bundle,
        ) as mock_export:
            start_view._render_export_config_form("My Project", "abcd1234")
        return mock_checkbox, mock_download, mock_export

    def test_record_level_option_is_ticked_by_default(self, monkeypatch):
        mock_checkbox, _, _ = self._render(monkeypatch, ticked=True)

        assert mock_checkbox.call_args.kwargs["value"] is True
        assert (
            "corrections and backcheck attribution" in (mock_checkbox.call_args.args[0])
        )

    def test_ticked_exports_record_level_decisions(self, monkeypatch):
        _, mock_download, mock_export = self._render(monkeypatch, ticked=True)

        mock_export.assert_called_once_with(
            "abcd1234", "My Project", include_record_level=True
        )
        assert mock_download.call_args.kwargs["data"] == '{"bundle_version": 2}'
        assert mock_download.call_args.kwargs["file_name"].startswith("my_project_")
        # A download inside the dialog shouldn't rerun the app.
        assert mock_download.call_args.kwargs["on_click"] == "ignore"

    def test_unticked_leaves_out_record_level_decisions(self, monkeypatch):
        _, mock_download, mock_export = self._render(monkeypatch, ticked=False)

        mock_export.assert_called_once_with(
            "abcd1234", "My Project", include_record_level=False
        )
        mock_download.assert_called_once()


class TestShowUpdateFromConfigOption:
    """Test _show_update_from_config_option."""

    def test_click_opens_config_wizard(self, monkeypatch):
        mock_button = MagicMock(return_value=True)
        monkeypatch.setattr(_st, "button", mock_button)

        with patch(
            "datasure.views.start_view.render_project_config_wizard"
        ) as mock_wizard:
            start_view._show_update_from_config_option("My Project", "abcd1234")

        mock_wizard.assert_called_once()
        assert mock_wizard.call_args.args[:2] == ("abcd1234", "My Project")
        # Regression: the button needs a project-specific key, or rendering
        # more than one project's row raises StreamlitDuplicateElementId.
        assert mock_button.call_args.kwargs["key"] == "update_config_abcd1234"

    def test_no_click_does_nothing(self, monkeypatch):
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with patch(
            "datasure.views.start_view.render_project_config_wizard"
        ) as mock_wizard:
            start_view._show_update_from_config_option("My Project", "abcd1234")

        mock_wizard.assert_not_called()


class TestLaunchFreshDemo:
    """Test _launch_fresh_demo."""

    def test_success_path_resets_demo_and_opens_import(self, monkeypatch):
        mock_switch_page = MagicMock()
        monkeypatch.setattr(_st, "switch_page", mock_switch_page)

        with patch(
            "datasure.views.start_view.reset_demo_project", return_value=True
        ) as mock_reset:
            start_view._launch_fresh_demo()

        mock_reset.assert_called_once_with()
        mock_switch_page.assert_called_once()

    def test_failure_shows_error_after_the_dialog_reruns(self, monkeypatch):
        """The error survives the rerun that closes the Restart dialog."""
        mock_error = MagicMock()
        monkeypatch.setattr(_st, "error", mock_error)
        mock_switch_page = MagicMock()
        monkeypatch.setattr(_st, "switch_page", mock_switch_page)
        monkeypatch.setattr(_st, "rerun", MagicMock())
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with patch("datasure.views.start_view.reset_demo_project", return_value=False):
            start_view._launch_fresh_demo()
        mock_switch_page.assert_not_called()

        # The dialog's st.rerun() clears whatever this run rendered.
        mock_error.reset_mock()
        with (
            patch("datasure.views.start_view.show_demo_intro"),
            patch(
                "datasure.views.start_view.load_projects",
                return_value={DEMO_PROJECT_ID: {}},
            ),
        ):
            start_view._render_demo_row()

        mock_error.assert_called_once_with(DEMO_RESET_FAILED_MESSAGE)


class TestRenderDemoRow:
    """Test _render_demo_row."""

    def test_resume_demo_activates_it_when_it_exists(self, monkeypatch):
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(side_effect=lambda *a, key=None, **k: key == "demo_resume"),
        )

        with (
            patch("datasure.views.start_view.show_demo_intro") as mock_intro,
            patch(
                "datasure.views.start_view.load_projects",
                return_value={DEMO_PROJECT_ID: {}},
            ),
            patch("datasure.views.start_view._activate_project") as mock_activate,
        ):
            start_view._render_demo_row()

        mock_activate.assert_called_once_with(DEMO_PROJECT_ID)
        mock_intro.assert_not_called()

    def test_restart_demo_opens_confirm_dialog(self, monkeypatch):
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(side_effect=lambda *a, key=None, **k: key == "demo_restart"),
        )

        with (
            patch("datasure.views.start_view.show_demo_intro"),
            patch(
                "datasure.views.start_view.load_projects",
                return_value={DEMO_PROJECT_ID: {}},
            ),
            patch("datasure.views.start_view.confirm_dialog") as mock_confirm,
        ):
            start_view._render_demo_row()

        mock_confirm.assert_called_once()
        assert mock_confirm.call_args.kwargs["on_confirm"] is (
            start_view._launch_fresh_demo
        )

    def test_restart_dialog_describes_what_is_deleted(self, monkeypatch):
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(side_effect=lambda *a, key=None, **k: key == "demo_restart"),
        )

        with (
            patch("datasure.views.start_view.show_demo_intro"),
            patch(
                "datasure.views.start_view.load_projects",
                return_value={DEMO_PROJECT_ID: {}},
            ),
            patch("datasure.views.start_view.confirm_dialog") as mock_confirm,
        ):
            start_view._render_demo_row()

        message = mock_confirm.call_args.args[1].lower()
        for deleted in ("corrections", "check pages", "settings", "data preparation"):
            assert deleted in message

    def test_export_opens_the_export_dialog_for_the_demo(self, monkeypatch):
        """The demo can be exported, using the same dialog as other projects."""
        monkeypatch.setattr(
            _st,
            "button",
            MagicMock(side_effect=lambda *a, key=None, **k: key == "demo_export"),
        )

        with (
            patch("datasure.views.start_view.show_demo_intro"),
            patch(
                "datasure.views.start_view.load_projects",
                return_value={DEMO_PROJECT_ID: {}},
            ),
            patch("datasure.views.start_view._export_config_dialog") as mock_dialog,
        ):
            start_view._render_demo_row()

        mock_dialog.assert_called_once_with("DataSure Demo", DEMO_PROJECT_ID)

    def test_rendering_demo_row_builds_no_export_bundle(self, monkeypatch):
        """Showing the Export button must not export the demo on every rerun."""
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))

        with (
            patch("datasure.views.start_view.show_demo_intro"),
            patch(
                "datasure.views.start_view.load_projects",
                return_value={DEMO_PROJECT_ID: {}},
            ),
            patch("datasure.views.start_view.export_project_config") as mock_export,
            patch("datasure.views.start_view._export_config_dialog") as mock_dialog,
        ):
            start_view._render_demo_row()

        mock_export.assert_not_called()
        mock_dialog.assert_not_called()

    def test_no_export_before_the_demo_exists(self, monkeypatch):
        mock_button = MagicMock(return_value=False)
        monkeypatch.setattr(_st, "button", mock_button)

        with (
            patch("datasure.views.start_view.show_demo_intro"),
            patch("datasure.views.start_view.load_projects", return_value={}),
        ):
            start_view._render_demo_row()

        keys = [c.kwargs.get("key") for c in mock_button.call_args_list]
        assert "demo_export" not in keys

    def test_start_demo_when_no_demo_exists(self, monkeypatch):
        monkeypatch.setattr(_st, "button", MagicMock(return_value=True))

        with (
            patch("datasure.views.start_view.show_demo_intro") as mock_intro,
            patch("datasure.views.start_view.load_projects", return_value={}),
            patch("datasure.views.start_view._launch_fresh_demo") as mock_launch,
        ):
            start_view._render_demo_row()

        mock_launch.assert_called_once()
        mock_intro.assert_called_once()


# === UPDATE BANNER === #


# The streamlit calls the update banner writes its text with.
_TEXT_CALLS = ("markdown", "info", "code")


class TestRenderUpdateBanner:
    """The start page announces a newer release until the user dismisses it."""

    _UPDATE = UpdateInfo(installed="1.2.0", latest="1.3.0")

    @pytest.fixture(autouse=True)
    def _fresh_streamlit(self, monkeypatch):
        """Record every text call, and start each test with no dismissal."""
        for name in _TEXT_CALLS:
            monkeypatch.setattr(_st, name, MagicMock())
        monkeypatch.setattr(_st, "button", MagicMock(return_value=False))
        _st.session_state.pop(UPDATE_BANNER_DISMISSED_KEY, None)
        yield
        _st.session_state.pop(UPDATE_BANNER_DISMISSED_KEY, None)

    @staticmethod
    def _rendered_text() -> str:
        """Return all text the banner rendered, joined for searching."""
        calls = [c for name in _TEXT_CALLS for c in getattr(_st, name).call_args_list]
        return "\n".join(str(c.args[0]) for c in calls if c.args)

    def test_banner_shows_versions_link_and_upgrade_steps(self):
        with patch.object(start_view, "check_for_update", return_value=self._UPDATE):
            start_view._render_update_banner()

        text = self._rendered_text()
        assert "DataSure 1.3.0 is out" in text
        assert "You have 1.2.0" in text
        assert ":material/rocket_launch:" in text
        assert "https://github.com/PovertyAction/datasure/releases/tag/v1.3.0" in text
        assert "Ctrl+C" in text
        assert "Start `datasure` again" in text

    def test_upgrade_command_is_a_copyable_code_block(self):
        with patch.object(start_view, "check_for_update", return_value=self._UPDATE):
            start_view._render_update_banner()

        _st.code.assert_called_once()
        assert _st.code.call_args.args[0] == "uv tool upgrade datasure"

    def test_no_banner_without_an_update(self):
        with patch.object(start_view, "check_for_update", return_value=None):
            start_view._render_update_banner()

        assert self._rendered_text() == ""
        _st.button.assert_not_called()

    def test_dismiss_hides_the_banner_for_the_session(self):
        with patch.object(start_view, "check_for_update", return_value=self._UPDATE):
            start_view._render_update_banner()
            on_click = _st.button.call_args.kwargs["on_click"]
            on_click()
            for name in _TEXT_CALLS:
                getattr(_st, name).reset_mock()

            start_view._render_update_banner()

        assert self._rendered_text() == ""
