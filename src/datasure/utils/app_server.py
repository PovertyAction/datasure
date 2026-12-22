"""Find, start and stop DataSure apps from the command line (no Streamlit).

Each app started by ``datasure`` holds an OS lock on ``cache/apps/<pid>.lock``
and records its address in ``cache/apps/<pid>.json``. The OS drops the lock
when the app ends, even in a crash, so a held lock always means that app is
running and serves this cache folder. Several can run at once, on different
ports.

Registering, listing and ``no_app_running`` all take one short lock first, so
an app can't appear halfway through any of them.
"""

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from datasure.utils.cache_utils import get_cache_path
from datasure.utils.project_registry import file_lock

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

DEFAULT_PORT = 8501
_START_TIMEOUT_SECONDS = 60

# Held for the life of the app process; closing the file drops the lock.
_held_lock: IO[bytes] | None = None


def _try_lock(path: Path) -> IO[bytes] | None:
    """Lock a file without waiting; None if another process holds it."""
    fh = open(path, "a+b")  # noqa: SIM115
    try:
        if sys.platform == "win32":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def register_app(host: str, port: int) -> None:
    """Record this process as a running app until it ends."""
    global _held_lock
    folder = get_cache_path("apps")
    with file_lock(folder):
        folder.mkdir(exist_ok=True)
        _held_lock = _try_lock(folder / f"{os.getpid()}.lock")
        (folder / f"{os.getpid()}.json").write_text(
            json.dumps({"pid": os.getpid(), "host": host, "port": port})
        )


def _list_apps() -> list[dict]:
    """List the running apps and clear away ended ones; caller holds the lock."""
    apps = []
    for lock_file in sorted(get_cache_path("apps").glob("*.lock")):
        record = lock_file.with_suffix(".json")
        lock = _try_lock(lock_file)
        if lock is None:
            apps.append(json.loads(record.read_text()))
        else:
            lock.close()
            record.unlink(missing_ok=True)
            lock_file.unlink()
    return apps


def running_apps() -> list[dict]:
    """Return ``{pid, host, port}`` for each app using this cache."""
    with file_lock(get_cache_path("apps")):
        return _list_apps()


@contextlib.contextmanager
def no_app_running() -> Iterator[bool]:
    """Yield whether no app is running, and keep new ones waiting meanwhile."""
    with file_lock(get_cache_path("apps")):
        yield not _list_apps()


def app_url(app: dict) -> str:
    """Return the address to open an app at."""
    host = "localhost" if app["host"] == "0.0.0.0" else app["host"]
    return f"http://{host}:{app['port']}"


def _port_is_free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


def _is_ready(app: dict) -> bool:
    try:
        with urllib.request.urlopen(f"{app_url(app)}/_stcore/health", timeout=2) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _launch(port: int) -> subprocess.Popen:
    if sys.platform == "win32":
        detach = {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
        }
    else:
        detach = {"start_new_session": True}
    with open(get_cache_path("app.log"), "wb") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "datasure.cli", "--port", str(port)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            # The caller opens the browser, once, at the right page
            env={**os.environ, "STREAMLIT_SERVER_HEADLESS": "true"},
            **detach,
        )


def find_or_start_app(port: int | None) -> tuple[dict, bool]:
    """Return a running app and whether it was started now.

    Commands that arrive together take turns, so they share one app. With no
    port, any running app will do, or else the first free port from 8501.
    Raises ``RuntimeError`` if the port can't be used or the app doesn't start.
    """
    with file_lock(get_cache_path("app-start")):
        apps = running_apps()
        for app in apps:
            if port in (None, app["port"]):
                return app, False
        if apps:
            raise RuntimeError(
                f"DataSure is already running at {app_url(apps[0])}. "
                "Leave out --port, or stop it first with 'datasure stop'."
            )
        if port is None:
            port = next(p for p in range(DEFAULT_PORT, 65536) if _port_is_free(p))
        elif not _port_is_free(port):
            raise RuntimeError(f"Port {port} is already in use. Choose another --port.")

        process = _launch(port)
        try:
            deadline = time.monotonic() + _START_TIMEOUT_SECONDS
            while time.monotonic() < deadline and process.poll() is None:
                for app in running_apps():
                    if app["port"] == port and _is_ready(app):
                        return app, True
                time.sleep(0.3)
        except BaseException:
            process.kill()  # for example Ctrl+C while waiting
            raise
        process.kill()
        raise RuntimeError(f"DataSure didn't start. See {get_cache_path('app.log')}.")


def stop_app(app: dict) -> None:
    """Stop a running app and wait until it has ended."""
    os.kill(app["pid"], signal.SIGTERM)
    deadline = time.monotonic() + 15
    while app in running_apps():
        if time.monotonic() > deadline:
            raise RuntimeError(f"DataSure (process {app['pid']}) didn't stop.")
        time.sleep(0.2)
