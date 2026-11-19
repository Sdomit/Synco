"""Per-user records shared by the editor installer and the CLI service."""
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def directory():
    return Path(os.environ["LOCALAPPDATA"]) / "Synco"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        staged = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


@contextmanager
def exclusive(path):
    """A nonblocking process lock. The OS releases it even if the owner dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            lock = lambda: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            lock()
        except (BlockingIOError, PermissionError) as exc:
            raise BlockingIOError("Another Synco operation is running") from exc
        yield
