"""Create, find, trash and restore projects (no Streamlit).

Shared by the Start page and the command line, so both make the same changes.
"""

import contextlib
import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

from datasure.utils.cache_utils import get_cache_path
from datasure.utils.project_registry import (
    file_lock,
    read_registry,
    try_lock,
    update_registry,
)

PROJECTS_FILE: str = "projects.json"
TRASH_DIR: str = ".trash"
_TRASH_INFO: str = "trash_info.json"


class ProjectError(Exception):
    """A project command that can't be carried out, worded for the user.

    ``details`` are extra values for ``--json``.
    """

    def __init__(self, message: str, **details: object) -> None:
        super().__init__(message)
        self.details = details


def valid_project_id(project_id: str) -> bool:
    """Validate project ID to prevent path traversal attacks."""
    return project_id.isalnum() and len(project_id) == 8


def get_project_id(project_name: str) -> str:
    """Return the project ID: the first 8 characters of the name's hash."""
    return hashlib.sha256(project_name.encode()).hexdigest()[:8]


def project_name_problem(project_name: str) -> str | None:
    """Explain why a project name is not allowed, or None if it is fine."""
    if not project_name:
        return "Project name cannot be empty."
    if len(project_name) < 3:
        return "Project name must be at least 3 characters long."
    if not all(c.isalnum() or c in "-_ " for c in project_name):
        return (
            "Project name can only contain alphanumeric characters, dash, "
            "underscore, and space."
        )
    return None


def load_projects() -> dict:
    """Load available projects from the registry (``{}`` if missing or corrupt)."""
    return read_registry(get_cache_path(PROJECTS_FILE))


def now_str() -> str:
    """Return the current timestamp in the project metadata format."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def check_project_list() -> None:
    """Raise ``ProjectError`` if the project list is damaged.

    The app shows a damaged list as empty and carries on. A command must not:
    it would report no projects, or start a new list over the old one.
    """
    path = get_cache_path(PROJECTS_FILE)
    if path.exists():
        with file_lock(path):
            damaged = f"The project list is damaged, so nothing was done: {path}"
            try:
                listed = json.loads(path.read_text())
            except json.JSONDecodeError as e:
                raise ProjectError(damaged) from e
            if not isinstance(listed, dict):
                raise ProjectError(damaged)


def _one_at_a_time() -> contextlib.AbstractContextManager:
    """Make create, delete and restore wait for each other."""
    return file_lock(get_cache_path("projects-change"))


@contextlib.contextmanager
def _held(project_id: str) -> Iterator[None]:
    """Keep other commands from changing, moving or replacing the project."""
    # Beside the project's folder, not in it, so the folder can still be moved
    lock = try_lock(get_cache_path(f"{project_id}.lock"))
    if lock is None:
        raise ProjectError(
            "Another command is changing this project, so this one did nothing. "
            "Try again when it has finished."
        )
    with lock:
        yield


@contextlib.contextmanager
def hold_project(project_id: str) -> Iterator[None]:
    """Hold a project while changing it, so it can't be deleted meanwhile."""
    with _held(project_id):
        if project_id not in load_projects() or not get_cache_path(project_id).exists():
            raise ProjectError("The project was deleted in the meantime.")
        yield


def update_projects(mutate: Callable[[dict], bool]) -> bool:
    """Read-modify-write the registry under its lock; see ``update_registry``."""
    return update_registry(get_cache_path(PROJECTS_FILE), mutate)


def save_project(project_name: str, project_id: str) -> None:
    """Create the project's folders if needed and register it."""
    if not valid_project_id(project_id):
        raise ValueError(f"Invalid project ID: {project_id}")

    project_path = get_cache_path(project_id)

    project_info_path = project_path / "settings" / "project_info.json"
    if not project_path.exists():
        project_path.mkdir(parents=True, exist_ok=True)
        (project_path / "data").mkdir(exist_ok=True)
        (project_path / "settings").mkdir(exist_ok=True)
        created_at = now_str()
        with open(project_info_path, "w") as f:
            json.dump({"created_at": created_at}, f, indent=4)
    else:
        if project_info_path.exists():
            with open(project_info_path) as f:
                project_info = json.load(f)
            created_at = project_info.get("created_at", now_str())
        else:
            created_at = now_str()
            with open(project_info_path, "w") as f:
                json.dump({"created_at": created_at}, f, indent=4)
    new_project = {
        "name": project_name,
        "created_at": created_at,
        "last_used": now_str(),
    }

    def _register(projects: dict) -> bool:
        projects[project_id] = new_project
        return True

    update_projects(_register)


def _match(name_or_id: str, names: dict[str, str], exact_only: bool) -> list[str]:
    """Return the keys whose name or ID matches, exact matches first."""
    exact = [key for key, name in names.items() if name_or_id in (key, name)]
    if exact or exact_only:
        return exact
    wanted = name_or_id.casefold()
    return [key for key, name in names.items() if name.casefold() == wanted]


def find_project(name_or_id: str, exact: bool = False) -> tuple[str, dict]:
    """Return ``(project_id, info)`` for a project name or ID.

    An exact match wins; otherwise case is ignored, unless ``exact``. Several
    matches raise ``ProjectError`` rather than picking one.
    """
    projects = load_projects()
    names = {pid: info.get("name", pid) for pid, info in projects.items()}
    matches = _match(name_or_id, names, exact)
    if not matches:
        raise ProjectError(
            f"No project named{' exactly' if exact else ''} '{name_or_id}'. "
            "Run 'datasure project list' to see them all."
        )
    if len(matches) > 1:
        found = ", ".join(f"{names[pid]} ({pid})" for pid in matches)
        raise ProjectError(f"'{name_or_id}' matches several projects: {found}.")
    return matches[0], projects[matches[0]]


def create_project(project_name: str) -> str:
    """Create an empty project and return its ID; never reuses an existing one."""
    problem = project_name_problem(project_name)
    if problem:
        raise ProjectError(problem)
    if project_name != project_name.strip():
        raise ProjectError("Project name can't start or end with a space.")
    with _one_at_a_time():
        return _create_project(project_name)


def _create_project(project_name: str) -> str:
    project_id = get_project_id(project_name)
    for info in load_projects().values():
        existing = info.get("name", "")
        # Names that look alike are how the wrong project gets deleted
        if existing.strip().casefold() == project_name.casefold():
            raise ProjectError(f"Project '{existing}' already exists.")
    folder = get_cache_path(project_id)
    try:
        folder.mkdir()
    except FileExistsError as e:
        raise ProjectError(
            f"A folder for '{project_name}' already exists but isn't in the "
            f"project list: {folder}. Move it away first."
        ) from e
    (folder / "data").mkdir()
    (folder / "settings").mkdir()
    save_project(project_name, project_id)
    return project_id


def trash_project(project_id: str) -> Path | None:
    """Move a project to the trash and return its new folder.

    The folder moves before the project leaves the registry, so a move that
    fails (for example a file held open by the app) changes nothing. Running it
    again after an interruption finishes the job. Returns None if the folder
    was already gone and isn't in the trash.
    """
    with _held(project_id), _one_at_a_time():
        info = load_projects().get(project_id)
        if info is None:
            raise ProjectError(f"Project {project_id} was already deleted.")
        folder = get_cache_path(project_id)
        if folder.exists():
            trashed = _move_to_trash(project_id, folder, info)
        else:
            trashed = next(
                (row["folder"] for row in list_trash() if row["id"] == project_id),
                None,
            )
        update_projects(lambda projects: projects.pop(project_id, None) is not None)
    return trashed


def _move_to_trash(project_id: str, folder: Path, info: dict) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    trashed = get_cache_path(TRASH_DIR, f"{project_id}-{stamp}")
    trashed.parent.mkdir(exist_ok=True)
    # Written first, so a project in the trash can always be restored
    note = folder / _TRASH_INFO
    note.write_text(json.dumps({"id": project_id, "info": info}, indent=4))
    try:
        folder.rename(trashed)
    except PermissionError as e:
        note.unlink()
        raise ProjectError(
            f"'{info.get('name', project_id)}' is in use, so nothing was "
            "changed. Close whatever has it open and retry."
        ) from e
    return trashed


def folder_state(folder: Path) -> dict[str, tuple[int, int]]:
    """Return every file's size and time, to tell whether anything changed."""
    return {
        str(path.relative_to(folder)): (stat.st_size, stat.st_mtime_ns)
        for path in folder.rglob("*")
        if path.is_file()
        for stat in [path.stat()]
    }


def swap_project_folder(project_id: str, new_folder: Path, expected: dict) -> Path:
    """Put ``new_folder`` in the project's place; return the old one, in the trash.

    ``expected`` is the project's ``folder_state`` when ``new_folder`` was
    copied from it. If the project has changed since, nothing is done, so no
    change is lost. After an interruption, ``restore_project`` brings back the
    old folder.
    """
    with _held(project_id), _one_at_a_time():
        info = load_projects().get(project_id)
        folder = get_cache_path(project_id)
        if info is None or not folder.exists() or folder_state(folder) != expected:
            raise ProjectError(
                "The project was changed by something else in the meantime, so "
                "nothing was applied. Run the command again."
            )
        trashed = _move_to_trash(project_id, folder, info)
        try:
            new_folder.rename(folder)
        except OSError:
            trashed.rename(folder)
            (folder / _TRASH_INFO).unlink()
            raise
    return trashed


def list_trash() -> list[dict]:
    """Return the trashed projects, newest first."""
    rows = []
    for info_file in get_cache_path(TRASH_DIR).glob(f"*/{_TRASH_INFO}"):
        entry = json.loads(info_file.read_text())
        folder = info_file.parent
        rows.append(
            {
                "name": entry["info"].get("name", entry["id"]),
                "id": entry["id"],
                "trash_id": folder.name,
                "info": entry["info"],
                "folder": folder,
            }
        )
    return sorted(rows, key=lambda row: row["trash_id"][-22:], reverse=True)


def restore_project(name_or_trash_id: str) -> tuple[str, dict]:
    """Move a trashed project back and return ``(project_id, info)``."""
    with _one_at_a_time():
        return _restore_project(name_or_trash_id)


def _restore_project(name_or_trash_id: str) -> tuple[str, dict]:
    trash = {row["trash_id"]: row for row in list_trash()}
    matches = _match(
        name_or_trash_id, {key: r["name"] for key, r in trash.items()}, False
    )
    if not matches:
        raise ProjectError(
            f"'{name_or_trash_id}' isn't in the trash. "
            "Run 'datasure project list --trash' to see what is."
        )
    if len(matches) > 1:
        raise ProjectError(
            f"'{name_or_trash_id}' was deleted more than once. "
            f"Restore one by its trash ID: {', '.join(matches)}."
        )
    row = trash[matches[0]]
    project_id, target = row["id"], get_cache_path(row["id"])
    # A project still listed without its folder is an interrupted delete
    if target.exists():
        raise ProjectError(
            f"A project named '{row['name']}' already exists, so the deleted "
            "one can't be restored over it."
        )

    def _register(projects: dict) -> bool:
        projects[project_id] = row["info"]
        return True

    # Listed first: if this stops halfway, the project is listed without its
    # folder, and running restore again finishes it
    update_projects(_register)
    row["folder"].rename(target)
    (target / _TRASH_INFO).unlink()
    return project_id, row["info"]
