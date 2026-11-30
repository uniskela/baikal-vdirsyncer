"""Runtime privilege, credential and path helpers for Stage 2A hardening."""
from __future__ import annotations

import os
import stat
import tempfile
import time
from pathlib import Path

BRIDGE_UID = 10001
BRIDGE_GID = 10001
BRIDGE_USER = "bridge"
BRIDGE_GROUP = "bridge"

# Feed server bounds
MAX_FEED_CONNECTIONS = 8
FEED_REQUEST_TIMEOUT = 30.0  # inactivity / per-socket timeout
FEED_HEADER_TIMEOUT = 15.0  # inactivity while reading headers
FEED_ABSOLUTE_TIMEOUT = 60.0  # hard deadline from accept, even if bytes keep arriving
MAX_FEED_BYTES = 32 * 1024 * 1024

# Legacy path written by the rejected Stage 2A candidate; never re-create.
OBSOLETE_SYNC_STATE_PASSWORD = ".icloud-app-password"
TMPFS_PASSWORD_PREFIX = ".icloud-app-password-"


def read_secret_file(path: Path) -> str:
    """Read a single-line secret file; reject empty or multiline values."""
    value = path.read_text(encoding="utf-8").strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError(f"Missing or invalid secret file: {path}")
    return value


def resolve_credential(env_name: str, file_env_name: str, default_file: Path | None = None) -> tuple[str, str]:
    """Resolve a credential from a file (preferred) or environment variable.

    Returns (value, source) where source is 'file' or 'env'. For file sources
    the returned value is the secret text; callers that need the path should
    re-resolve via resolve_credential_path.
    """
    path = resolve_credential_path(env_name, file_env_name, default_file)
    if path is not None:
        return read_secret_file(path), "file"
    value = os.environ.get(env_name, "").strip()
    if value:
        return value, "env"
    raise ValueError(
        f"Set {file_env_name} (recommended) or {env_name}; "
        f"file-based credentials are preferred"
    )


def resolve_credential_path(
    env_name: str, file_env_name: str, default_file: Path | None = None
) -> Path | None:
    """Return the approved credential file path, or None when using the env var."""
    file_path = os.environ.get(file_env_name, "").strip()
    if file_path:
        return Path(file_path)
    if default_file is not None and default_file.is_file():
        return default_file
    if os.environ.get(env_name, "").strip():
        return None
    raise ValueError(
        f"Set {file_env_name} (recommended) or {env_name}; "
        f"file-based credentials are preferred"
    )


def _same_volume_root(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def chown_tree(
    root: Path,
    uid: int = BRIDGE_UID,
    gid: int = BRIDGE_GID,
    *,
    dir_mode: int | None = 0o700,
    file_mode: int | None = None,
) -> None:
    """Recursively repair ownership under root without following symlinks.

    Escapes (symlink leaving root) raise RuntimeError. Idempotent when already
    owned by uid/gid. No-op when not running as root.
    """
    if os.geteuid() != 0:
        return
    root = root.resolve()
    if not root.is_dir():
        raise RuntimeError(f"Migration root is not a directory: {root}")
    if root.is_symlink():
        raise RuntimeError(f"Refusing to migrate through symlink root: {root}")

    def _chown_path(path: Path, mode: int | None) -> None:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            target = path.resolve()
            if not _same_volume_root(root, target):
                raise RuntimeError(f"Symlink escapes migration volume: {path}")
            # Do not follow: ownership of the link itself only.
            os.lchown(path, uid, gid)
            return
        if st.st_uid != uid or st.st_gid != gid:
            os.chown(path, uid, gid)
        if mode is not None and (st.st_mode & 0o777) != mode:
            os.chmod(path, mode)

    _chown_path(root, dir_mode)
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        # Skip and do not descend into symlink directories.
        keep_dirs = []
        for name in dirnames:
            child = current / name
            st = child.lstat()
            if stat.S_ISLNK(st.st_mode):
                target = child.resolve()
                if not _same_volume_root(root, target):
                    raise RuntimeError(f"Symlink escapes migration volume: {child}")
                os.lchown(child, uid, gid)
                continue
            if not _same_volume_root(root, child):
                raise RuntimeError(f"Path escapes migration volume: {child}")
            _chown_path(child, dir_mode)
            keep_dirs.append(name)
        dirnames[:] = keep_dirs
        for name in filenames:
            child = current / name
            st = child.lstat()
            if stat.S_ISLNK(st.st_mode):
                target = child.resolve()
                if not _same_volume_root(root, target):
                    raise RuntimeError(f"Symlink escapes migration volume: {child}")
                os.lchown(child, uid, gid)
                continue
            if not _same_volume_root(root, child):
                raise RuntimeError(f"Path escapes migration volume: {child}")
            _chown_path(child, file_mode)


def purge_obsolete_sync_state_password(sync_state: Path) -> bool:
    """Remove a leftover Apple password file from sync-state if present.

    Does not delete unrelated state. Returns True when a file was removed.
    Historical volume backups may still contain prior copies.
    """
    obsolete = sync_state / OBSOLETE_SYNC_STATE_PASSWORD
    if not obsolete.exists() and not obsolete.is_symlink():
        return False
    if obsolete.is_symlink() or not obsolete.is_file():
        raise RuntimeError("Refusing to touch unexpected obsolete password path")
    # Overwrite then unlink so residual blocks are less likely to retain the secret.
    size = max(obsolete.stat().st_size, 1)
    with obsolete.open("r+b", buffering=0) as handle:
        handle.write(b"\0" * size)
        handle.flush()
        os.fsync(handle.fileno())
    obsolete.unlink()
    return True


def materialize_password_tmpfs(
    password: str, tmp_dir: Path | None = None, path: Path | None = None
) -> Path:
    """Write an Apple password to tmpfs only (default /tmp), mode 0600.

    When ``path`` is provided, rewrite that file in place (reuse). Otherwise a
    per-process filename is created so root pre-drop materialisation cannot leave
    a root-owned fixed path that later blocks the bridge user.
    """
    base = Path(tmp_dir) if tmp_dir is not None else Path("/tmp")
    if not base.is_dir():
        raise RuntimeError("tmpfs credential directory missing")
    if path is not None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(password + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(path, 0o600)
            if os.geteuid() == 0:
                os.chown(path, BRIDGE_UID, BRIDGE_GID)
        except Exception:
            raise
        return path
    fd, name = tempfile.mkstemp(
        prefix=f"{TMPFS_PASSWORD_PREFIX}{os.getuid()}-",
        dir=str(base),
        text=True,
    )
    created = Path(name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(password + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if os.geteuid() == 0:
            os.chown(created, BRIDGE_UID, BRIDGE_GID)
            os.chmod(created, 0o600)
    except Exception:
        created.unlink(missing_ok=True)
        raise
    return created


def wipe_password_tmpfs(path: Path | None) -> None:
    """Overwrite and unlink a tmpfs Apple password file if present."""
    if path is None:
        return
    try:
        if path.is_symlink() or not path.is_file():
            return
        size = max(path.stat().st_size, 1)
        with path.open("r+b", buffering=0) as handle:
            handle.write(b"\0" * size)
            handle.flush()
            os.fsync(handle.fileno())
        path.unlink(missing_ok=True)
    except OSError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def drop_privileges(uid: int = BRIDGE_UID, gid: int = BRIDGE_GID) -> None:
    """Drop root to the dedicated bridge user. No-op when already non-root."""
    if os.geteuid() != 0:
        return
    os.setgid(gid)
    os.setgroups([])
    os.setuid(uid)
    if os.geteuid() == 0 or os.getuid() == 0:
        raise RuntimeError("Failed to drop root privileges")


def migrate_writable_volumes(sync_state: Path, feeds: Path) -> None:
    """Idempotent ownership repair for sync-state and feeds (root only).

    Nested item databases (for example mirror/*.items) are included. Host
    bind-mounted Apple/Baïkal secret files are never touched here.
    """
    if os.geteuid() != 0:
        raise RuntimeError("Volume migration requires root")
    sync_state.mkdir(parents=True, exist_ok=True)
    feeds.mkdir(parents=True, exist_ok=True)
    purge_obsolete_sync_state_password(sync_state)
    chown_tree(sync_state, dir_mode=0o700, file_mode=None)
    chown_tree(feeds, dir_mode=0o755, file_mode=None)
    assert_volumes_usable(sync_state, feeds, require_write=True)


def prepare_sync_volumes(sync_state: Path, feeds: Path) -> None:
    """Repair writable volumes when root; otherwise verify usability fail-closed."""
    sync_state.mkdir(parents=True, exist_ok=True)
    feeds.mkdir(parents=True, exist_ok=True)
    purge_obsolete_sync_state_password(sync_state)
    if os.geteuid() == 0:
        migrate_writable_volumes(sync_state, feeds)
        return
    assert_volumes_usable(sync_state, feeds, require_write=True)


def assert_volumes_usable(sync_state: Path, feeds: Path, *, require_write: bool) -> None:
    """Fail closed when the bridge user cannot use migrated volumes."""
    if not sync_state.is_dir() or sync_state.is_symlink():
        raise RuntimeError("sync-state is missing or unsafe")
    if not feeds.is_dir() or feeds.is_symlink():
        raise RuntimeError("feeds volume is missing or unsafe")
    if not require_write:
        return
    probe = sync_state / ".bridge-write-probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise RuntimeError(
            "sync-state is not writable by the bridge user; "
            "run volume migration as root before starting sync"
        ) from exc
    # Nested item DB directories from baseline deployments must also be usable.
    for dirpath, dirnames, filenames in os.walk(sync_state, topdown=True, followlinks=False):
        current = Path(dirpath)
        for name in list(dirnames):
            child = current / name
            if child.is_symlink():
                dirnames.remove(name)
                continue
            if not os.access(child, os.R_OK | os.X_OK):
                raise RuntimeError(
                    f"Nested sync-state directory is not accessible after migration: {child}"
                )
            if not os.access(child, os.W_OK):
                raise RuntimeError(
                    f"Nested sync-state directory is not writable after migration: {child}"
                )
        for name in filenames:
            child = current / name
            if child.is_symlink():
                continue
            if not os.access(child, os.R_OK):
                raise RuntimeError(
                    f"Nested sync-state file is not readable after migration: {child}"
                )


def remaining_deadline(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def socket_timeout_for(deadline: float, inactivity: float) -> float:
    rem = remaining_deadline(deadline)
    if rem <= 0:
        raise TimeoutError("Feed absolute request deadline exceeded")
    return min(inactivity, rem)


def safe_feed_path(feeds_root: Path, name: str) -> Path:
    """Resolve a feed basename under feeds_root; reject escapes and non-files."""
    if "/" in name or "\\" in name or name in (".", "..") or ".." in name:
        raise ValueError("Unsafe feed path")
    root = feeds_root.resolve()
    candidate = feeds_root / name
    if candidate.is_symlink():
        raise ValueError("Refusing symlinked feed")
    if not candidate.exists():
        raise FileNotFoundError(name)
    st = candidate.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("Refusing non-regular feed")
    if st.st_size > MAX_FEED_BYTES:
        raise ValueError("Feed exceeds size limit")
    path = candidate.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("Unsafe feed path") from exc
    return path


def redact_exception(exc: BaseException) -> str:
    """Return a log-safe failure label without credential or URL material."""
    return type(exc).__name__
