"""The Summary Report settings that turn on and shape the Project Overview page.

Saved per project as ``settings/summary_report_settings.json`` and carried by
the project configuration bundle. Pages are included by their
``page_name_id``, the ID their settings files and check tables use, so
removing a page never moves an include onto another page. No Streamlit.
"""

import json
import logging
from collections.abc import Collection
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError, field_validator

from datasure.utils import cache_utils
from datasure.utils.view_state import read_settings, write_settings

logger = logging.getLogger(__name__)

SUMMARY_REPORT_FILE = "summary_report_settings.json"

TITLE_MAX_LENGTH = 120
DESCRIPTION_MAX_LENGTH = 1000
# Breakdown columns a page can have, and the suppression threshold's bounds.
MAX_BREAKDOWNS = 3
DEFAULT_SUPPRESSION_THRESHOLD = 5
MIN_SUPPRESSION_THRESHOLD = 2
MAX_SUPPRESSION_THRESHOLD = 100


class SummaryReportSettings(BaseModel):
    """Whether Project Overview is shown, its title and text, and its pages.

    Attributes
    ----------
    enabled : bool
        Show the Project Overview page.
    title : str
        The project title the page shows; empty shows "Project Overview".
    description : str
        A short description shown under the title.
    included_pages : list[str]
        The ``page_name_id`` of each HFC page the overview includes. A page
        not listed is left out, so a new page starts left out.
    breakdowns : dict[str, list[str]]
        Up to `MAX_BREAKDOWNS` columns each page, by ``page_name_id``, can be
        broken down by in Survey details. Pages with none are left out.
    suppression_threshold : int
        Breakdown groups with fewer submissions than this are hidden.
    """

    enabled: bool = False
    title: str = Field("", max_length=TITLE_MAX_LENGTH)
    description: str = Field("", max_length=DESCRIPTION_MAX_LENGTH)
    included_pages: list[str] = Field(default_factory=list)
    breakdowns: dict[str, list[str]] = Field(default_factory=dict)
    suppression_threshold: int = Field(
        DEFAULT_SUPPRESSION_THRESHOLD,
        ge=MIN_SUPPRESSION_THRESHOLD,
        le=MAX_SUPPRESSION_THRESHOLD,
    )

    @field_validator("title", "description")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("included_pages")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @field_validator("breakdowns")
    @classmethod
    def _breakdowns(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        kept = {}
        for page, columns in value.items():
            unique = list(dict.fromkeys(columns))
            if len(unique) > MAX_BREAKDOWNS:
                raise ValueError(
                    f"A page can have at most {MAX_BREAKDOWNS} breakdown columns."
                )
            if unique:
                kept[page] = unique
        return kept

    def breakdown_columns(self, page_id: str) -> list[str]:
        """Return the columns a page, by ``page_name_id``, can be broken down by."""
        return list(self.breakdowns.get(page_id, []))

    def with_breakdowns(
        self, breakdowns: dict[str, list[str]]
    ) -> "SummaryReportSettings":
        """Return a copy with the given pages' breakdown columns set.

        Pages not in `breakdowns`, such as a page removed since, keep their
        saved columns; a page given no columns has none.

        Parameters
        ----------
        breakdowns : dict[str, list[str]]
            Each page's breakdown columns, by ``page_name_id``.
        """
        kept = {
            page: columns
            for page, columns in self.breakdowns.items()
            if page not in breakdowns
        }
        return SummaryReportSettings.model_validate(
            {**self.model_dump(), "breakdowns": {**kept, **breakdowns}}
        )

    def included(self, page_ids: Collection[str]) -> list[str]:
        """Return the pages among `page_ids` the overview includes, in their order.

        Parameters
        ----------
        page_ids : Collection[str]
            The project's HFC pages by ``page_name_id``, in navigation order.
        """
        chosen = set(self.included_pages)
        return [page_id for page_id in page_ids if page_id in chosen]

    def shows_overview(self, page_ids: Collection[str]) -> bool:
        """Whether Project Overview appears: enabled with an existing page included.

        Parameters
        ----------
        page_ids : Collection[str]
            The project's HFC pages by ``page_name_id``. An include for a page
            that no longer exists does not count.
        """
        return self.enabled and bool(self.included(page_ids))

    def with_includes(self, includes: dict[str, bool]) -> "SummaryReportSettings":
        """Return a copy with the given pages included or left out.

        Pages not in `includes`, such as a page removed since, keep their
        saved choice.

        Parameters
        ----------
        includes : dict[str, bool]
            Whether each page, by ``page_name_id``, is included.
        """
        kept = [page for page in self.included_pages if page not in includes]
        added = [page for page, on in includes.items() if on]
        return self.model_copy(update={"included_pages": kept + added})


def summary_report_path(project_id: str) -> Path:
    """Return the project's Summary Report settings file."""
    return cache_utils.get_cache_path(project_id, "settings", SUMMARY_REPORT_FILE)


def load_summary_report(path: str | Path) -> SummaryReportSettings:
    """Read Summary Report settings; a missing or unreadable file gives defaults.

    A file that can't be read or no longer fits the model is logged and read
    as the defaults, which leave the overview off.

    Parameters
    ----------
    path : str | Path
        The settings file, from `summary_report_path`.
    """
    try:
        return SummaryReportSettings.model_validate(read_settings(path))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValidationError):
        logger.warning("Could not read the Summary Report settings %s", path)
        return SummaryReportSettings()


def save_summary_report(path: str | Path, settings: SummaryReportSettings) -> None:
    """Write Summary Report settings, creating the settings folder if needed."""
    write_settings(path, settings.model_dump())


def merge_summary_report(
    local: SummaryReportSettings | None, incoming: SummaryReportSettings
) -> SummaryReportSettings:
    """Merge a configuration bundle's Summary Report settings into the local ones.

    A project that has saved settings keeps its own enable toggle, title
    and description, even when it saved the overview off with no title;
    only a project with nothing saved takes the bundle's. Includes are
    combined, so the bundle's pages are added and the project's own stay
    included. Breakdown columns are taken from the bundle for the pages the
    project has none for, and the stricter (higher) suppression threshold is
    kept, so an import never loosens it.

    Parameters
    ----------
    local : SummaryReportSettings | None
        The target project's saved settings; None when it has none saved.
    incoming : SummaryReportSettings
        The bundle's settings.
    """
    if local is None:
        return incoming.model_copy()
    return local.model_copy(
        update={
            "included_pages": list(
                dict.fromkeys(local.included_pages + incoming.included_pages)
            ),
            "breakdowns": {**incoming.breakdowns, **local.breakdowns},
            "suppression_threshold": max(
                local.suppression_threshold, incoming.suppression_threshold
            ),
        }
    )
