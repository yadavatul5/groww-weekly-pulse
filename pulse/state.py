"""Share pipeline state between GitHub Actions and local runs.

Snapshots of `data/pulse.db`, `out/`, and `logs/` are stored as assets of the
`pulse-state` release in the private GitHub repository. A lock asset makes sure
only one process delivers at a time.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from pulse.config import Settings, db_path

WORKFLOW = Path(".github/workflows/weekly-pulse.yml")
RELEASE_TAG = "pulse-state"
LOCK_ASSET = "lock.json"
LOCK_TTL = timedelta(hours=2)
KEEP_SNAPSHOTS = 2
BASE_FILE = ".state-base"
BACKUP_DIR = "backup"
_SNAPSHOT = re.compile(r"state-(\d{8})\.tar\.gz")
_REMOTE = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
_ALLOWED = ("data/pulse.db", "out/", "logs/")

Checkpoint = Callable[[], None]
_ACTIVE: ContextVar[Checkpoint | None] = ContextVar("pulse_state_checkpoint", default=None)


class StateError(RuntimeError):
    pass


class Store(Protocol):
    def assets(self) -> list[str]: ...
    def upload(self, path: Path) -> None: ...
    def download(self, name: str, target: Path) -> None: ...
    def delete(self, name: str) -> None: ...


def github_repo(root: Path) -> str | None:
    """Return `owner/repo` when this checkout shares its state through GitHub."""
    if not (root / WORKFLOW).is_file():
        return None
    configured = os.environ.get("PULSE_GITHUB_REPO", "").strip()
    if configured:
        return configured
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    match = _REMOTE.search(proc.stdout.strip()) if proc.returncode == 0 else None
    return match.group(1) if match else None


class GitHubStore:
    """Release assets in a private GitHub repository, accessed with the `gh` CLI."""

    def __init__(self, repo: str, *, create: bool = False) -> None:
        self.repo = repo
        info = self._api(f"repos/{repo}")
        if not info.get("private"):
            raise StateError(f"{repo} is not private; pipeline state is only stored privately")
        try:
            release = self._api(f"repos/{repo}/releases/tags/{RELEASE_TAG}")
        except StateError as exc:
            if "404" not in str(exc):
                raise
            if not create:
                raise StateError(
                    f"no shared state in {repo}; create it once with `pulse state push --init`"
                ) from exc
            self._gh(
                "release", "create", RELEASE_TAG, "--repo", repo, "--prerelease",
                "--latest=false", "--title", "Pulse state",
                "--notes", "Pipeline state snapshots. Managed by `pulse state`; do not edit.",
            )  # fmt: skip
            release = self._api(f"repos/{repo}/releases/tags/{RELEASE_TAG}")
        self.release_id = release["id"]

    def _gh(self, *args: str) -> str:
        try:
            proc = subprocess.run(
                ["gh", *args], capture_output=True, text=True, check=False, timeout=300
            )
        except FileNotFoundError as exc:
            raise StateError("the GitHub CLI (`gh`) is required to reach the shared state") from exc
        except subprocess.TimeoutExpired as exc:
            raise StateError("GitHub did not respond in time") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().splitlines()
            raise StateError(f"GitHub request failed: {detail[0] if detail else 'unknown error'}")
        return proc.stdout

    def _api(self, path: str) -> Any:
        return json.loads(self._gh("api", path))

    def _listing(self) -> dict[str, dict[str, Any]]:
        raw = self._gh(
            "api", "--paginate",
            f"repos/{self.repo}/releases/{self.release_id}/assets?per_page=100",
            "--jq", ".[] | {id, name, state} | @json",
        )  # fmt: skip
        assets = [json.loads(line) for line in raw.splitlines() if line.strip()]
        return {a["name"]: a for a in assets}

    def assets(self) -> list[str]:
        return [n for n, a in self._listing().items() if a.get("state") == "uploaded"]

    def upload(self, path: Path) -> None:
        if path.name != LOCK_ASSET:
            stale = self._listing().get(path.name)
            if stale and stale.get("state") != "uploaded":
                self.delete(path.name)
        self._gh("release", "upload", RELEASE_TAG, str(path), "--repo", self.repo)

    def download(self, name: str, target: Path) -> None:
        self._gh(
            "release", "download", RELEASE_TAG, "--repo", self.repo,
            "--pattern", name, "--output", str(target), "--clobber",
        )  # fmt: skip

    def delete(self, name: str) -> None:
        asset = self._listing().get(name)
        if asset:
            self._gh("api", "-X", "DELETE", f"repos/{self.repo}/releases/assets/{asset['id']}")


def open_store(root: Path, *, create: bool = False) -> Store:
    repo = github_repo(root)
    if repo is None:
        raise StateError(f"this checkout has no GitHub `origin` remote or no {WORKFLOW}")
    return GitHubStore(repo, create=create)


def _snapshots(store: Store) -> list[tuple[int, str]]:
    found = []
    for name in store.assets():
        match = _SNAPSHOT.fullmatch(name)
        if match:
            found.append((int(match.group(1)), name))
    return sorted(found)


def latest(store: Store) -> str | None:
    found = _snapshots(store)
    return found[-1][1] if found else None


def _base_path(root: Path) -> Path:
    return root / "data" / BASE_FILE


def local_base(root: Path) -> str | None:
    path = _base_path(root)
    return path.read_text(encoding="utf-8").strip() if path.is_file() else None


def _set_base(root: Path, name: str) -> None:
    path = _base_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name + "\n", encoding="utf-8")


def pack(root: Path, archive: Path) -> None:
    source = db_path(root)
    if not source.is_file():
        raise StateError(f"no database at {source}")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "pulse.db"
        src, dst = sqlite3.connect(source), sqlite3.connect(copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with tarfile.open(archive, "w:gz", compresslevel=6) as tar:
            tar.add(copy, arcname="data/pulse.db")
            for folder in ("out", "logs"):
                base = root / folder
                if not base.is_dir():
                    continue
                for path in sorted(base.rglob("*")):
                    if path.is_file() and not path.is_symlink():
                        tar.add(path, arcname=path.relative_to(root).as_posix())


def unpack(archive: Path, target: Path) -> None:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                name = member.name
                allowed = name == _ALLOWED[0] or name.startswith(_ALLOWED[1:])
                if not member.isfile() or not allowed or ".." in Path(name).parts:
                    raise StateError(f"unexpected entry in state snapshot: {name}")
                source = tar.extractfile(member)
                assert source is not None
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with source, path.open("wb") as out:
                    shutil.copyfileobj(source, out)
    except (tarfile.TarError, OSError) as exc:
        raise StateError(f"cannot read state snapshot: {exc}") from exc
    database = db_path(target)
    if not database.is_file():
        raise StateError("state snapshot has no database")
    conn = sqlite3.connect(database)
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError as exc:
        raise StateError(f"state snapshot database is damaged: {exc}") from exc
    finally:
        conn.close()
    if not ok:
        raise StateError("state snapshot database is damaged")


def push(root: Path, store: Store) -> str:
    found = _snapshots(store)
    name = f"state-{(found[-1][0] if found else 0) + 1:08d}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / name
        pack(root, archive)
        store.upload(archive)
    _set_base(root, name)
    for _, old in found[: max(0, len(found) + 1 - KEEP_SNAPSHOTS)]:
        try:
            store.delete(old)
        except StateError:
            break  # leftover snapshots are harmless and removed next time
    return name


def pull(
    root: Path,
    store: Store,
    *,
    backup: bool = True,
    prepare: Callable[[Path], None] | None = None,
    swap: Callable[[], AbstractContextManager[Any]] = nullcontext,
) -> str:
    """Replace local state with the latest snapshot.

    `prepare` may adjust the unpacked copy, and `swap` guards the moment files are replaced.
    """
    name = latest(store)
    if name is None:
        raise StateError(
            "no shared state snapshot exists; create one with `pulse state push --init`"
        )
    (root / "data").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root / "data") as tmp:
        work = Path(tmp)
        archive = work / name
        store.download(name, archive)
        staged = work / "staged"
        staged.mkdir()
        unpack(archive, staged)
        if prepare:
            prepare(staged)

        with swap():
            saved = root / "data" / BACKUP_DIR
            if backup:
                shutil.rmtree(saved, ignore_errors=True)
                saved.mkdir()
            for relative in ("data/pulse.db", "out", "logs"):
                current = root / relative
                if current.exists():
                    if backup:
                        shutil.move(current, saved / current.name)
                    elif current.is_dir():
                        shutil.rmtree(current)
                    else:
                        current.unlink()
                incoming = staged / relative
                if incoming.exists():
                    shutil.move(incoming, current)
            _set_base(root, name)
    return name


@dataclass(frozen=True)
class _Lock:
    owner: str
    expires: datetime


def _read_lock(store: Store) -> _Lock | None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / LOCK_ASSET
        store.download(LOCK_ASSET, path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return _Lock(data["owner"], datetime.fromisoformat(data["expires"]))
        except (ValueError, KeyError, TypeError):
            return None


@contextmanager
def locked(store: Store) -> Iterator[None]:
    owner = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / LOCK_ASSET
        expires = datetime.now(UTC) + LOCK_TTL
        path.write_text(json.dumps({"owner": owner, "expires": expires.isoformat()}))
        if LOCK_ASSET in store.assets():
            held = _read_lock(store)
            if held is not None and held.expires > datetime.now(UTC):
                raise StateError(
                    f"another pulse run holds the shared state until {held.expires:%H:%M} UTC"
                )
            store.delete(LOCK_ASSET)
        try:
            store.upload(path)
        except StateError as exc:
            if LOCK_ASSET in store.assets():
                raise StateError("another pulse run just took the shared state") from exc
            raise
    try:
        yield
    finally:
        try:
            if LOCK_ASSET in store.assets():
                held = _read_lock(store)
                if held is not None and held.owner == owner:
                    store.delete(LOCK_ASSET)
        except StateError:
            pass  # the lock expires on its own


def _require_current(root: Path, store: Store) -> None:
    remote = latest(store)
    if remote is None:
        raise StateError(
            "no shared state snapshot exists; create one with `pulse state push --init`"
        )
    if local_base(root) != remote:
        raise StateError(
            "local data is behind the shared GitHub state. Run `pulse state pull` "
            "(or Sync from GitHub in Settings) first"
        )


@contextmanager
def session(root: Path, store: Store, *, restore: bool) -> Iterator[Checkpoint]:
    """Hold the shared state, checkpointing to it and saving on exit."""
    with locked(store):
        if restore:
            pull(root, store, backup=False)
        else:
            _require_current(root, store)

        def checkpoint() -> None:
            push(root, store)

        token = _ACTIVE.set(checkpoint)
        try:
            yield checkpoint
        finally:
            _ACTIVE.reset(token)
            checkpoint()


@contextmanager
def delivery_session(settings: Settings) -> Iterator[Checkpoint | None]:
    """Tie a delivery to the shared state when this checkout uses it."""
    active = _ACTIVE.get()
    if active is not None:
        yield active
        return
    if github_repo(settings.root) is None:
        yield None
        return
    with session(settings.root, open_store(settings.root), restore=False) as checkpoint:
        yield checkpoint


def push_local(root: Path, *, init: bool = False, force: bool = False) -> str:
    store = open_store(root, create=init)
    with locked(store):
        remote = latest(store)
        if init and remote is not None:
            raise StateError("shared state already exists; refusing to initialise it again")
        if not init and not force:
            _require_current(root, store)
        return push(root, store)
