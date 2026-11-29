"""Runtime privilege, credential and path helpers for Stage 2A hardening."""
from __future__ import annotations

import os
import stat
from pathlib import Path

BRIDGE_UID = 10001
BRIDGE_GID = 10001
BRIDGE_USER = "bridge"
BRIDGE_GROUP = "bridge"

# Feed server bounds
MAX_FEED_CONNECTIONS = 8
FEED_REQUEST_TIMEOUT = 30.0
FEED_HEADER_TIMEOUT = 15.0
MAX_FEED_BYTES = 32 * 1024 * 1024


def read_secret_file(path: Path) -> str:
    """Read a single-line secret file; reject empty or multiline values."""
    value = path.read_text(encoding="utf-8").strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError(f"Missing or invalid secret file: {path}")
    return value


def resolve_credential(env_name: str, file_env_name: str, default_file: Path | None = None) -> tuple[str, str]:
    """Resolve a credential from a file (preferred) or environment variable.

    Returns (value, source) where source is 'file' or 'env'.
    """
    file_path = os.environ.get(file_env_name, "").strip()
    if file_path:
        return read_secret_file(Path(file_path)), "file"
    if default_file is not None and default_file.is_file():
        return read_secret_file(default_file), "file"
    value = os.environ.get(env_name, "").strip()
    if value:
        return value, "env"
    raise ValueError(
        f"Set {file_env_name} (recommended) or {env_name}; "
        f"file-based credentials are preferred"
    )


def ensure_owned(path: Path, uid: int = BRIDGE_UID, gid: int = BRIDGE_GID, mode: int | None = None) -> None:
    """Create a directory if needed and set ownership when running as root."""
    path.mkdir(parents=True, exist_ok=True)
    if os.geteuid() != 0:
        return
    os.chown(path, uid, gid)
    if mode is not None:
        os.chmod(path, mode)
    try:
        for child in path.iterdir():
            os.chown(child, uid, gid)
            if mode is not None and child.is_file():
                os.chmod(child, mode)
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


def prepare_sync_volumes(sync_state: Path, feeds: Path) -> None:
    """Ensure writable sync volumes are owned by the bridge user.

    Read-only secret mounts are repaired by the setup service, not here.
    """
    ensure_owned(sync_state, mode=0o700)
    ensure_owned(feeds, mode=0o755)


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
