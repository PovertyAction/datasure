"""Check PyPI for a newer DataSure release.

`select_update` decides which version, if any, to announce; it is pure so
the rules are easy to test. `check_for_update` is the thin wrapper that
fetches the release data from PyPI and never raises.
"""

import json
import logging
import os
import platform
import threading
import time
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution

import requests
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

logger = logging.getLogger(__name__)

PYPI_URL = "https://pypi.org/pypi/datasure/json"
RELEASE_NOTES_URL = "https://github.com/PovertyAction/datasure/releases/tag/v{version}"
DISABLE_ENV_VAR = "DATASURE_NO_UPDATE_CHECK"
REQUEST_TIMEOUT_SECONDS = 2
CACHE_TTL_SECONDS = 6 * 60 * 60

# Session-state key set by the start page's Dismiss button. App-wide, so
# demo_lifecycle keeps it when the demo is exited or restarted.
UPDATE_BANNER_DISMISSED_KEY = "update_banner_dismissed"


@dataclass(frozen=True)
class UpdateInfo:
    """A newer DataSure release the user can install."""

    installed: str
    latest: str

    @property
    def release_notes_url(self) -> str:
        """Return the GitHub release page for the newer version."""
        return RELEASE_NOTES_URL.format(version=self.latest)


def _installable(files: list, python_version: str) -> bool:
    """Return whether any of a release's files can be installed here.

    A file counts if it is not yanked and its ``requires_python`` (if any)
    admits the running Python. A release with no files can't be installed.
    """
    if not isinstance(files, list):
        return False
    for file in files:
        if not isinstance(file, dict) or file.get("yanked"):
            continue
        requires = file.get("requires_python")
        if not requires:
            return True
        if not isinstance(requires, str):
            continue
        try:
            if SpecifierSet(requires).contains(python_version, prereleases=True):
                return True
        except InvalidSpecifier:
            continue
    return False


def select_update(installed: str, releases: dict, python_version: str) -> str | None:
    """Return the newest release worth announcing, or None.

    Parameters
    ----------
    installed : str
        The running DataSure version.
    releases : dict
        PyPI's ``releases`` mapping: version string to its list of files.
    python_version : str
        The running Python version, e.g. ``"3.12.4"``.
    """
    try:
        current = Version(installed)
    except InvalidVersion:
        return None
    candidates = []
    for raw in releases:
        try:
            candidate = Version(raw)
        except InvalidVersion:
            continue
        if candidate.is_prerelease and not current.is_prerelease:
            continue
        if candidate > current and _installable(releases[raw], python_version):
            candidates.append((candidate, raw))
    # PyPI's own spelling, which matches the release's git tag.
    return max(candidates)[1] if candidates else None


# PyPI's ``releases`` mapping (or None after a failed fetch) and the
# time.monotonic() it was fetched at. Shared by every session in the server
# process, so one fetch serves every start page load for CACHE_TTL_SECONDS.
_cache: dict = {}
_cache_lock = threading.Lock()


def clear_update_cache() -> None:
    """Forget the cached PyPI response so the next check fetches again."""
    with _cache_lock:
        _cache.clear()


def _check_disabled() -> bool:
    """Return whether the user turned the check off with the env var."""
    return os.environ.get(DISABLE_ENV_VAR, "").strip().lower() in {"1", "true", "yes"}


def _installed_version() -> str | None:
    """Return the installed DataSure version, or None if it shouldn't be checked.

    Editable (developer) installs return None: they run from a checkout, so
    upgrading from PyPI doesn't apply to them.
    """
    try:
        dist = distribution("datasure")
    except PackageNotFoundError:
        logger.debug("DataSure is not installed; skipping the update check")
        return None
    direct_url = dist.read_text("direct_url.json")
    if direct_url:
        try:
            if json.loads(direct_url).get("dir_info", {}).get("editable"):
                return None
        except (ValueError, AttributeError):
            logger.debug("Unreadable direct_url.json; treating as a normal install")
    return dist.version


def _fetch_releases() -> dict | None:
    """Fetch PyPI's ``releases`` mapping for DataSure, or None on any failure."""
    try:
        response = requests.get(PYPI_URL, timeout=REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
        releases = response.json()["releases"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        logger.debug("Update check failed: %s", e)
        return None
    if not isinstance(releases, dict):
        logger.debug("Update check failed: unexpected PyPI response shape")
        return None
    return releases


def _fetch_releases_within_timeout() -> dict | None:
    """Run `_fetch_releases`, giving up after REQUEST_TIMEOUT_SECONDS in total.

    requests' timeout bounds each socket wait, not DNS lookup or a slow
    trickle, so the fetch runs on its own thread and the page stops waiting
    after the timeout. The thread is a daemon: an abandoned fetch finishes
    (or times out) in the background and never holds up process exit.
    """
    result: dict = {}

    def run() -> None:
        result["releases"] = _fetch_releases()

    worker = threading.Thread(target=run, name="update-check", daemon=True)
    worker.start()
    worker.join(REQUEST_TIMEOUT_SECONDS)
    if worker.is_alive():
        logger.debug("Update check failed: no answer within the timeout")
        return None
    return result.get("releases")


def _cached_releases() -> dict | None:
    """Return PyPI's releases, fetching at most once per CACHE_TTL_SECONDS.

    A failed fetch is cached too, so an offline machine doesn't wait on the
    timeout at every start page load. The lock is held during the fetch, so
    sessions that load the start page meanwhile wait on that one request
    (at most REQUEST_TIMEOUT_SECONDS) instead of each sending their own.
    """
    with _cache_lock:
        fetched_at = _cache.get("fetched_at")
        if fetched_at is None or time.monotonic() - fetched_at >= CACHE_TTL_SECONDS:
            _cache["releases"] = _fetch_releases_within_timeout()
            _cache["fetched_at"] = time.monotonic()
        return _cache["releases"]


def check_for_update() -> UpdateInfo | None:
    """Return the newer release to announce, or None.

    Never raises and never makes a request when the check is disabled or
    DataSure is an editable install. Failures are logged at debug level.
    """
    if _check_disabled():
        return None
    installed = _installed_version()
    if installed is None:
        return None
    releases = _cached_releases()
    if releases is None:
        return None
    latest = select_update(installed, releases, platform.python_version())
    return UpdateInfo(installed=installed, latest=latest) if latest else None
