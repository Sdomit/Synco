# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import json
import os
import re
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import numpy as np

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _FileBasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int64) for name in ("created", "accessed", "written", "changed")]
        _fields_ += [("attributes", wintypes.DWORD)]

    _basic_info = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    _basic_info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(_FileBasicInfo), wintypes.DWORD)
    _basic_info.restype = wintypes.BOOL


CACHE_VERSION = "2-device-metadata"
DEFAULT_LIMIT = 20_000_000_000
_FILES = re.compile(r"([0-9a-f]{40})\.(?:json|audio\.npy|envelope\.npy|[\w-]+\.tmp)\Z")


def directory(folder=None):
    local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    return Path(os.environ.get("SYNCO_CACHE_DIR") or folder or Path(local) / "Synco" / "cache")


def preferences(settings=None):
    if settings is None:
        try:
            from PySide6.QtCore import QSettings
        except ImportError:
            return {}
        settings = QSettings("Synco", "Synco")
    return dict(cache_dir=settings.value("cacheFolder"),
                cache_limit=round(settings.value("cacheGB", DEFAULT_LIMIT / 1e9, type=float) * 1e9))


def entry(folder, path, sr):
    stat = os.stat(path)
    identity = [os.path.normcase(os.path.abspath(path)), stat.st_size, stat.st_mtime_ns, sr, CACHE_VERSION]
    return folder / hashlib.sha1(json.dumps(identity).encode()).hexdigest()


def revision(path):
    # Editors can preserve both size and mtime when rewriting media or BWF timecode.
    if os.name != "nt":
        return os.stat(path).st_ctime_ns
    with open(path, "rb") as source:
        info = _FileBasicInfo()
        if _basic_info(msvcrt.get_osfhandle(source.fileno()), 0, ctypes.byref(info), ctypes.sizeof(info)) and info.changed:
            return info.changed
        return hashlib.file_digest(source, "sha256").hexdigest()


def metadata(base, revision):
    try:
        data = json.loads(base.with_suffix(".json").read_bytes())
        body = data["entry"]
        if data["digest"] == _digest(body) and body["key"] == base.name and body["revision"] == revision:
            return body
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        pass


def _digest(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def arrays(base, body):
    def read(name, dtype):
        path = base.with_suffix(f".{name}.npy")
        array = np.load(path, allow_pickle=False, mmap_mode="r")
        if (array.dtype != dtype or array.ndim != 1 or array.offset + array.nbytes != path.stat().st_size or
                hashlib.sha256(array).hexdigest() != body[name]):
            raise ValueError("Invalid cached " + name)
        return array

    try:
        return read("audio", np.float32), np.array(read("envelope", np.float16))
    except Exception:
        # All malformed NumPy containers are cache misses.
        return None, None


def _atomic(path, write):
    # mkstemp can retry an ACL denial as a name collision on Windows.
    temporary = path.with_name(f"{path.name.split('.')[0]}.{uuid4().hex}.tmp")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            write(output)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save(base, revision, info, mono, envelope):
    base.parent.mkdir(parents=True, exist_ok=True)
    if info.get("creation_time"):
        info = dict(info, creation_time=info["creation_time"].isoformat())
    body = dict(key=base.name, revision=revision, info=info)
    if mono is not None:
        for name, array in (("audio", mono), ("envelope", envelope)):
            body[name] = hashlib.sha256(array).hexdigest()
            _atomic(base.with_suffix(f".{name}.npy"), lambda out: np.save(out, array, allow_pickle=False))
    data = json.dumps(dict(entry=body, digest=_digest(body))).encode()
    _atomic(base.with_suffix(".json"), lambda out: out.write(data))


def trim(folder, limit=None, progress=None):
    entries = {}
    total = 0
    try:
        paths = list(folder.iterdir())
    except OSError:
        paths = []
    for n, path in enumerate(paths):
        if progress:
            progress(n, len(paths) * (1 + (limit is not None)), "Checking cache - " + path.name)
        match = _FILES.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            with suppress(OSError):
                stat = path.stat()
                total += stat.st_size
                entries.setdefault(match[1], []).append((path, stat.st_mtime_ns, stat.st_size))
    remove = []
    projected = total
    if limit is not None and total > limit:
        for files in sorted(entries.values(), key=lambda files: max(t for _, t, _ in files)):
            remove.extend(files)
            projected -= sum(size for _, _, size in files)
            if projected <= limit:
                break
    count = len(paths) + len(remove)
    for n, (path, _, size) in enumerate(remove, len(paths)):
        if progress:
            progress(n, count, "Evicting - " + path.name)
        with suppress(OSError):
            path.unlink()
            total -= size
    if progress:
        progress(count, count, "Cache ready")
    return total
