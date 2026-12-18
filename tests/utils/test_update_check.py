"""Tests for utils/update_check.py: choosing and fetching a newer release."""

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from datasure.utils import update_check
from datasure.utils.update_check import (
    UpdateInfo,
    check_for_update,
    clear_update_cache,
    select_update,
)


def _file(requires_python=None, yanked=False) -> dict:
    """Return one PyPI release-file entry as the JSON API gives it."""
    return {"requires_python": requires_python, "yanked": yanked}


class TestSelectUpdate:
    """select_update picks the newest installable release newer than installed."""

    def test_newer_stable_release_is_announced(self):
        releases = {"1.2.0": [_file()], "1.3.0": [_file()]}
        assert select_update("1.2.0", releases, "3.12.4") == "1.3.0"

    def test_stable_install_is_not_told_about_prereleases(self):
        releases = {"1.2.0": [_file()], "1.2.1": [_file()], "1.3.0a1": [_file()]}
        assert select_update("1.2.0", releases, "3.12.4") == "1.2.1"

    def test_prerelease_install_is_told_about_newer_prereleases(self):
        releases = {"1.3.0a6": [_file()], "1.3.0a7": [_file()]}
        assert select_update("1.3.0a6", releases, "3.12.4") == "1.3.0a7"

    def test_prerelease_install_is_told_about_newer_stable_release(self):
        releases = {"1.3.0a6": [_file()], "1.3.0a7": [_file()], "1.3.0": [_file()]}
        assert select_update("1.3.0a6", releases, "3.12.4") == "1.3.0"

    def test_yanked_release_is_skipped(self):
        releases = {"1.2.1": [_file()], "1.3.0": [_file(yanked=True)]}
        assert select_update("1.2.0", releases, "3.12.4") == "1.2.1"

    def test_release_excluding_running_python_is_skipped(self):
        releases = {
            "1.2.1": [_file(requires_python=">=3.11")],
            "1.3.0": [_file(requires_python=">=3.13")],
        }
        assert select_update("1.2.0", releases, "3.12.4") == "1.2.1"

    def test_release_with_no_files_is_skipped(self):
        assert select_update("1.2.0", {"1.3.0": []}, "3.12.4") is None

    def test_current_install_gets_nothing(self):
        releases = {"1.2.0": [_file()], "1.3.0": [_file()]}
        assert select_update("1.3.0", releases, "3.12.4") is None

    def test_install_newer_than_pypi_gets_nothing(self):
        assert select_update("1.4.0", {"1.3.0": [_file()]}, "3.12.4") is None

    def test_unparseable_versions_are_ignored(self):
        releases = {"not-a-version": [_file()], "1.3.0": [_file()]}
        assert select_update("dev", releases, "3.12.4") is None
        assert select_update("1.2.0", releases, "3.12.4") == "1.3.0"


# === check_for_update: the fetch wrapper === #


def _response(payload) -> MagicMock:
    """Return a fake ``requests`` response whose .json() gives ``payload``."""
    response = MagicMock()
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    return response


def _dist(version: str, direct_url: dict | None = None) -> MagicMock:
    """Return a fake installed distribution of DataSure."""
    dist = MagicMock()
    dist.version = version
    dist.read_text.side_effect = lambda name: (
        json.dumps(direct_url) if name == "direct_url.json" and direct_url else None
    )
    return dist


_PYPI = {"releases": {"1.2.0": [_file()], "1.3.0": [_file()]}}


@pytest.fixture
def pypi(monkeypatch):
    """Enable the check, install DataSure 1.2.0, and fake PyPI's response.

    Yields the mocked ``requests.get``; tests can change its return value or
    side effect.
    """
    monkeypatch.delenv("DATASURE_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(update_check, "distribution", lambda _name: _dist("1.2.0"))
    monkeypatch.setattr(update_check.platform, "python_version", lambda: "3.12.4")
    clear_update_cache()
    with patch.object(update_check.requests, "get") as get:
        get.return_value = _response(_PYPI)
        yield get
    clear_update_cache()


class TestCheckForUpdate:
    """check_for_update fetches PyPI once per window and never raises."""

    def test_newer_release_is_reported_with_release_notes_link(self, pypi):
        assert check_for_update() == UpdateInfo(installed="1.2.0", latest="1.3.0")
        assert check_for_update().release_notes_url == (
            "https://github.com/PovertyAction/datasure/releases/tag/v1.3.0"
        )

    def test_request_goes_to_pypi_with_a_short_timeout(self, pypi):
        check_for_update()
        pypi.assert_called_once_with("https://pypi.org/pypi/datasure/json", timeout=2)

    def test_release_notes_link_uses_pypis_spelling_of_the_version(
        self, pypi, monkeypatch
    ):
        monkeypatch.setattr(update_check, "distribution", lambda _n: _dist("1.3.0a1"))
        pypi.return_value.json.return_value = {"releases": {"1.3.0-rc.1": [_file()]}}
        assert check_for_update().release_notes_url.endswith("/tag/v1.3.0-rc.1")

    def test_up_to_date_install_gets_nothing(self, pypi, monkeypatch):
        monkeypatch.setattr(update_check, "distribution", lambda _n: _dist("1.3.0"))
        assert check_for_update() is None

    @pytest.mark.parametrize("value", ["1", "true", "YES"])
    def test_env_var_disables_the_check_without_a_request(
        self, pypi, monkeypatch, value
    ):
        monkeypatch.setenv("DATASURE_NO_UPDATE_CHECK", value)
        assert check_for_update() is None
        pypi.assert_not_called()

    def test_env_var_set_to_zero_leaves_the_check_on(self, pypi, monkeypatch):
        monkeypatch.setenv("DATASURE_NO_UPDATE_CHECK", "0")
        assert check_for_update() is not None

    def test_editable_install_gets_nothing_without_a_request(self, pypi, monkeypatch):
        editable = _dist(
            "1.2.0", {"url": "file:///src", "dir_info": {"editable": True}}
        )
        monkeypatch.setattr(update_check, "distribution", lambda _n: editable)
        assert check_for_update() is None
        pypi.assert_not_called()

    def test_non_editable_local_install_is_still_checked(self, pypi, monkeypatch):
        wheel = _dist("1.2.0", {"url": "file:///dist/x.whl", "archive_info": {}})
        monkeypatch.setattr(update_check, "distribution", lambda _n: wheel)
        assert check_for_update() is not None

    @pytest.mark.parametrize(
        "failure",
        [
            requests.ConnectionError("offline"),
            requests.Timeout("slow"),
        ],
    )
    def test_network_failure_gives_nothing(self, pypi, failure, caplog):
        pypi.side_effect = failure
        with caplog.at_level("DEBUG", logger="datasure.utils.update_check"):
            assert check_for_update() is None
        assert [r.levelname for r in caplog.records] == ["DEBUG"]

    def test_http_error_gives_nothing(self, pypi):
        pypi.return_value.raise_for_status.side_effect = requests.HTTPError("503")
        assert check_for_update() is None

    @pytest.mark.parametrize(
        "payload",
        [
            ValueError("not json"),
            {"info": {}},
            ["releases"],
            {"releases": ["1.3.0"]},
            {"releases": {"1.3.0": "not-a-list"}},
            {"releases": {"1.3.0": None}},
            {"releases": {"1.3.0": 7}},
            {"releases": {"1.3.0": [{"requires_python": 7}]}},
            {"releases": {"1.3.0": [{"requires_python": [">=3.11"]}]}},
        ],
    )
    def test_malformed_response_gives_nothing(self, pypi, payload):
        if isinstance(payload, Exception):
            pypi.return_value.json.side_effect = payload
        else:
            pypi.return_value.json.return_value = payload
        assert check_for_update() is None

    def test_repeat_checks_within_six_hours_make_one_request(self, pypi, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(update_check.time, "monotonic", lambda: now[0])
        check_for_update()
        now[0] += update_check.CACHE_TTL_SECONDS - 1
        check_for_update()
        assert pypi.call_count == 1

    def test_check_after_six_hours_fetches_again(self, pypi, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(update_check.time, "monotonic", lambda: now[0])
        check_for_update()
        now[0] += update_check.CACHE_TTL_SECONDS
        check_for_update()
        assert pypi.call_count == 2

    def test_hanging_request_is_abandoned_after_the_timeout(self, pypi, monkeypatch):
        # requests' own timeout bounds each socket wait, not DNS or a slow
        # trickle, so the page must stop waiting on its own.
        monkeypatch.setattr(update_check, "REQUEST_TIMEOUT_SECONDS", 0.05)
        release = threading.Event()

        def hang(*_args, **_kwargs):
            release.wait(5)
            raise requests.Timeout("released")

        pypi.side_effect = hang
        try:
            started = time.monotonic()
            assert check_for_update() is None
            assert time.monotonic() - started < 1
        finally:
            release.set()

    def test_fetch_runs_on_a_daemon_thread(self, pypi):
        # A non-daemon worker is joined at interpreter exit, so a stuck
        # fetch would hold up shutdown after the page stopped waiting.
        daemon = []

        def record(*_args, **_kwargs):
            daemon.append(threading.current_thread().daemon)
            raise requests.ConnectionError("offline")

        pypi.side_effect = record
        check_for_update()
        assert daemon == [True]

    def test_failed_check_is_not_retried_within_six_hours(self, pypi):
        pypi.side_effect = requests.ConnectionError("offline")
        check_for_update()
        check_for_update()
        assert pypi.call_count == 1
