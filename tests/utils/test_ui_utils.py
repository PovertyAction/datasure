"""Tests for the shared UI helpers module."""

import sys
import threading
from unittest.mock import MagicMock

import pandas as pd
import polars as pl
import pytest

from datasure.utils.ui_utils import (
    confirm_dialog,
    ensure_styler_limit,
    metric_row,
    page_header,
    queue_notice,
    row_styler,
    section_header,
    show_queued_notices,
    stat_list,
    styled_dataframe,
)


@pytest.fixture
def mock_st():
    """Install a mock streamlit in sys.modules for the duration of a test.

    The ui_utils helpers import streamlit at call time, so replacing the
    module here makes them use the mock.
    """
    original = sys.modules.get("streamlit")
    st = MagicMock()
    sys.modules["streamlit"] = st
    try:
        yield st
    finally:
        if original is not None:
            sys.modules["streamlit"] = original
        else:  # pragma: no cover - streamlit is always importable in tests
            del sys.modules["streamlit"]


class TestPageHeader:
    """Test the page_header function."""

    def test_title_only(self, mock_st):
        """Title renders; no caption when subtitle omitted; divider by default."""
        page_header("Import Data")

        mock_st.title.assert_called_once_with("Import Data")
        mock_st.caption.assert_not_called()
        mock_st.divider.assert_called_once()

    def test_title_with_subtitle(self, mock_st):
        """Subtitle renders as a caption."""
        page_header("Prepare Data", "Clean and reshape your data.")

        mock_st.title.assert_called_once_with("Prepare Data")
        mock_st.caption.assert_called_once_with("Clean and reshape your data.")

    def test_divider_can_be_disabled(self, mock_st):
        """No divider when divider=False."""
        page_header("Correct Data", divider=False)

        mock_st.divider.assert_not_called()


class TestSectionHeader:
    """Test the section_header function."""

    def test_plain_label(self, mock_st):
        """Plain text label renders as a subheader without an icon."""
        section_header("Change Log")

        mock_st.subheader.assert_called_once_with("Change Log", anchor=None)

    def test_icon_prefixed_label(self, mock_st):
        """Icon shortcode is prefixed to the label."""
        section_header("Manage Credentials", icon=":material/key:")

        mock_st.subheader.assert_called_once_with(
            ":material/key: Manage Credentials", anchor=None
        )

    def test_fixed_anchor(self, mock_st):
        """A fixed anchor keeps links working when the label changes."""
        section_header("Follow-up :orange-badge[3]", anchor="follow-up")

        mock_st.subheader.assert_called_once_with(
            "Follow-up :orange-badge[3]", anchor="follow-up"
        )


class TestStatList:
    """Test the stat_list function: label-value lines for narrow places."""

    def _markdown(self, mock_st) -> list[tuple]:
        return [
            (c.args[0], c.kwargs.get("help")) for c in mock_st.markdown.call_args_list
        ]

    def test_one_line_per_stat_spread_across_the_width(self, mock_st):
        stat_list([("Latest submission", "14 Dec"), ("Issues resolved", "30")])

        assert mock_st.container.call_count == 2
        mock_st.container.assert_called_with(
            horizontal=True,
            horizontal_alignment="distribute",
            vertical_alignment="center",
            gap="small",
        )
        assert self._markdown(mock_st) == [
            (":gray[Latest submission]", None),
            ("**14 Dec**", None),
            (":gray[Issues resolved]", None),
            ("**30**", None),
        ]

    def test_help_on_the_label_and_the_note_in_grey_after_the_value(self, mock_st):
        stat_list([("Issues still open", "14", "Not yet resolved.", "+2")])

        assert self._markdown(mock_st) == [
            (":gray[Issues still open]", "Not yet resolved."),
            ("**14** :gray[+2]", None),
        ]

    def test_an_empty_note_shows_only_the_value(self, mock_st):
        stat_list([("Issues still open", "14", None, "")])

        assert self._markdown(mock_st)[1] == ("**14**", None)


class TestMetricRow:
    """Test the metric_row function."""

    def test_equal_width_bordered_columns(self, mock_st):
        """Columns are created equal-width with borders, one per metric."""
        cols = [MagicMock(), MagicMock(), MagicMock()]
        mock_st.columns.return_value = cols

        metric_row([("Rows", 100), ("Columns", 12), ("Missing", 3)])

        mock_st.columns.assert_called_once_with(3, border=True)

    def test_metric_values_and_help(self, mock_st):
        """Each metric renders label, value, and optional help text."""
        cols = [MagicMock(), MagicMock()]
        mock_st.columns.return_value = cols

        metric_row([("Rows", 100), ("Missing", 3, "Missing cells")])

        cols[0].metric.assert_called_once_with("Rows", 100, help=None)
        cols[1].metric.assert_called_once_with("Missing", 3, help="Missing cells")

    def test_note_renders_as_a_neutral_delta(self, mock_st):
        """A fourth item shows under the value as grey text without an arrow."""
        cols = [MagicMock()]
        mock_st.columns.return_value = cols

        metric_row([("Mean", "4.70", None, "Rest of team: 11.69")])

        cols[0].metric.assert_called_once_with(
            "Mean",
            "4.70",
            help=None,
            delta="Rest of team: 11.69",
            delta_color="off",
            delta_arrow="off",
        )


class TestConfirmDialog:
    """Test the confirm_dialog function."""

    @staticmethod
    def _passthrough_dialog(mock_st):
        """Make @st.dialog(title) a no-op decorator so the body runs."""
        mock_st.dialog.return_value = lambda fn: fn

    def test_dialog_registered_with_title(self, mock_st):
        """st.dialog is invoked with the provided title."""
        self._passthrough_dialog(mock_st)
        mock_st.columns.return_value = [MagicMock(), MagicMock()]
        mock_st.button.return_value = False

        confirm_dialog(
            "Delete project", "This cannot be undone.", on_confirm=lambda: None
        )

        mock_st.dialog.assert_called_once_with("Delete project")

    def test_danger_shows_warning(self, mock_st):
        """Danger dialogs render the body as a warning callout."""
        self._passthrough_dialog(mock_st)
        mock_st.columns.return_value = [MagicMock(), MagicMock()]
        mock_st.button.return_value = False

        confirm_dialog("Restart demo", "Progress is lost.", on_confirm=lambda: None)

        mock_st.warning.assert_called_once()
        assert mock_st.warning.call_args[0][0] == "Progress is lost."

    def test_non_danger_shows_plain_text(self, mock_st):
        """Non-danger dialogs render the body as plain text."""
        self._passthrough_dialog(mock_st)
        mock_st.columns.return_value = [MagicMock(), MagicMock()]
        mock_st.button.return_value = False

        confirm_dialog(
            "Proceed?", "Continue with export.", on_confirm=lambda: None, danger=False
        )

        mock_st.write.assert_called_once_with("Continue with export.")
        mock_st.warning.assert_not_called()

    def test_confirm_button_runs_callback_and_reruns(self, mock_st):
        """Clicking confirm invokes on_confirm then reruns to dismiss."""
        self._passthrough_dialog(mock_st)
        mock_st.columns.return_value = [MagicMock(), MagicMock()]
        # confirm clicked, cancel not
        mock_st.button.side_effect = [True, False]
        callback = MagicMock()

        confirm_dialog("Delete", "Gone forever.", on_confirm=callback)

        callback.assert_called_once_with()
        mock_st.rerun.assert_called_once()

    def test_cancel_button_reruns_without_callback(self, mock_st):
        """Clicking cancel reruns without invoking on_confirm."""
        self._passthrough_dialog(mock_st)
        mock_st.columns.return_value = [MagicMock(), MagicMock()]
        # confirm not clicked, cancel clicked
        mock_st.button.side_effect = [False, True]
        callback = MagicMock()

        confirm_dialog("Delete", "Gone forever.", on_confirm=callback)

        callback.assert_not_called()
        mock_st.rerun.assert_called_once()

    def test_custom_button_labels(self, mock_st):
        """Custom confirm/cancel labels are forwarded to the buttons."""
        self._passthrough_dialog(mock_st)
        mock_st.columns.return_value = [MagicMock(), MagicMock()]
        mock_st.button.return_value = False

        confirm_dialog(
            "Delete",
            "Gone forever.",
            on_confirm=lambda: None,
            confirm_label="Yes, delete",
            cancel_label="Keep it",
        )

        labels = [c.args[0] for c in mock_st.button.call_args_list]
        assert "Yes, delete" in labels
        assert "Keep it" in labels


class TestQueuedNotices:
    """Notices queued before a rerun are shown once on the next run."""

    @pytest.fixture
    def st_with_state(self, mock_st):
        mock_st.session_state = {}
        return mock_st

    def test_shows_notices_in_queue_order_at_their_level(self, st_with_state):
        queue_notice("prep_survey", "success", "Step added")
        queue_notice("prep_survey", "warning", "Some skipped")
        queue_notice("prep_survey", "error", "Rebuild failed")

        show_queued_notices("prep_survey")

        st_with_state.success.assert_called_once_with("Step added")
        st_with_state.warning.assert_called_once_with("Some skipped")
        st_with_state.error.assert_called_once_with("Rebuild failed")

    def test_notices_are_shown_only_once(self, st_with_state):
        queue_notice("prep_survey", "success", "Step added")

        show_queued_notices("prep_survey")
        show_queued_notices("prep_survey")

        st_with_state.success.assert_called_once()

    def test_notices_are_scoped(self, st_with_state):
        queue_notice("prep_survey", "success", "Step added")

        show_queued_notices("prep_other")

        st_with_state.success.assert_not_called()

    def test_showing_with_nothing_queued_is_a_no_op(self, st_with_state):
        shown = show_queued_notices("prep_survey")

        assert shown is False
        st_with_state.success.assert_not_called()
        st_with_state.warning.assert_not_called()
        st_with_state.error.assert_not_called()

    def test_toast_notices_render_as_toasts(self, st_with_state):
        queue_notice("outliers", "toast", "Saved")

        shown = show_queued_notices("outliers")

        assert shown is True
        st_with_state.toast.assert_called_once_with("Saved")


@pytest.fixture
def small_limit():
    """Start from a low global Styler limit and restore it afterwards."""
    with pd.option_context("styler.render.max_elements", 10):
        yield


class TestEnsureStylerLimit:
    """The global Styler limit only ever goes up."""

    def test_raises_a_lower_limit(self, small_limit):
        ensure_styler_limit(100)

        assert pd.get_option("styler.render.max_elements") == 100

    def test_never_lowers_the_limit(self, small_limit):
        ensure_styler_limit(100)
        ensure_styler_limit(20)

        assert pd.get_option("styler.render.max_elements") == 100

    def test_concurrent_raises_keep_the_largest(self, small_limit):
        sizes = list(range(11, 211))
        threads = [
            threading.Thread(target=ensure_styler_limit, args=(size,)) for size in sizes
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert pd.get_option("styler.render.max_elements") == max(sizes)


class TestStyledDataframe:
    """Styled tables render whatever their size."""

    def test_the_limit_fits_the_table_while_it_renders(self, mock_st, small_limit):
        styler = pd.DataFrame({"a": range(50), "b": range(50)}).style
        seen_limits = []
        mock_st.dataframe.side_effect = lambda *a, **k: seen_limits.append(
            pd.get_option("styler.render.max_elements")
        )

        styled_dataframe(styler, width="stretch")

        assert seen_limits == [100]
        mock_st.dataframe.assert_called_once_with(styler, width="stretch")

    def test_the_limit_is_not_lowered_afterwards(self, mock_st, small_limit):
        """Restoring a lower limit could break a render in another session."""
        styled_dataframe(pd.DataFrame({"a": range(50)}).style)

        assert pd.get_option("styler.render.max_elements") == 50

    def test_never_lowers_a_higher_limit(self, mock_st):
        seen_limits = []
        mock_st.dataframe.side_effect = lambda *a, **k: seen_limits.append(
            pd.get_option("styler.render.max_elements")
        )

        with pd.option_context("styler.render.max_elements", 1_000):
            styled_dataframe(pd.DataFrame({"a": [1, 2]}).style)

        assert seen_limits == [1_000]

    def test_returns_what_st_dataframe_returns(self, mock_st):
        result = styled_dataframe(pd.DataFrame({"a": [1]}).style)

        assert result is mock_st.dataframe.return_value


class TestRowStyler:
    """Styling a table must not change how its values are displayed."""

    @staticmethod
    def _display_values(styler) -> list[list[str]]:
        body = styler._translate(False, False)["body"]
        return [[cell["display_value"] for cell in row[1:]] for row in body]

    def test_values_display_as_in_the_unstyled_table(self):
        df = pl.DataFrame(
            {
                "KEY": ["K1", "K2"],
                "age": [150, None],
                "income": [1234.5678912, 70.5],
                "note": ["x", None],
            }
        )

        styler = row_styler(df, lambda row: [""] * len(row))

        assert self._display_values(styler) == [
            ["K1", "150", "1234.5678912", "x"],
            ["K2", "None", "70.5", "None"],
        ]

    def test_applies_the_row_style(self):
        df = pl.DataFrame({"KEY": ["K1", "K2"], "flag": ["yes", None]})

        def green_if_flagged(row):
            flagged = isinstance(row["flag"], str)
            return ["background-color: green" if flagged else ""] * len(row)

        cell_styles = row_styler(df, green_if_flagged)._compute().ctx

        styled_rows = {row for (row, _), props in cell_styles.items() if props}
        assert styled_rows == {0}
