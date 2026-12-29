# SPDX-License-Identifier: GPL-3.0-or-later
import base64
import json
import os
import tempfile
from datetime import datetime
from collections import Counter
from contextlib import suppress
from pathlib import Path

import numpy as np

from synco_core import _utc, probe, recording_time


def pack(clips, results, directory, progress=None):
    entries = []
    indexed = {Path(r["path"]).absolute(): r for r in results or ()}
    for n, info in enumerate(clips.values()):
        if progress:
            progress(n, len(clips)+1, "Saving media - " + Path(info["path"]).name)
        path = Path(info["path"]).absolute()
        entry = dict(info, path=str(path))
        try:
            entry["relative"] = os.path.relpath(path, directory)
        except ValueError:
            entry["relative"] = None
        if path in indexed:
            result = dict(indexed[path])
            if "envelope" in result:
                data = np.asarray(result["envelope"], dtype="<f2").tobytes()
                result["envelope"] = base64.b64encode(data).decode("ascii")
            entry["result"] = result
        entries.append(entry)
    return entries


def unpack(entries, directory, locate, progress=None):
    paths = []
    for n, entry in enumerate(entries):
        if progress:
            progress(n, 2 * len(entries), "Locating - " + Path(entry["path"]).name)
        path = Path(entry["path"])
        if entry.get("relative"):
            relative = (directory / entry["relative"]).resolve()
            if relative.is_file():
                path = relative
        paths.append(path)
    missing = {p for p in paths if not p.is_file()}
    replacements = {}
    if missing and (folder := locate(missing)):
        wanted = {p.name.casefold() for p in missing}
        for candidate in Path(folder).rglob("*"):
            if progress:
                progress(len(entries), 2 * len(entries), "Relinking - " + candidate.name)
            if candidate.name.casefold() in wanted and candidate.is_file():
                replacements.setdefault(candidate.name.casefold(), []).append(candidate)
    groups, clips, results = {}, {}, []
    relinked = False
    for n, (entry, path) in enumerate(zip(entries, paths)):
        if progress:
            progress(len(entries) + n, 2 * len(entries), "Opening - " + path.name)
        old = Path(entry["path"])
        if path in missing and len(matches := replacements.get(path.name.casefold(), [])) == 1:
            path = matches[0]
            relinked = True
        group = entry["group"]
        if path != old and old.is_relative_to(group):
            levels = len(old.relative_to(group).parts)
            if 0 < levels <= len(path.parents):
                groups.setdefault(group, str(path.parents[levels - 1]))
        key = os.path.normcase(str(path))
        if key in clips:
            raise ValueError(f"Multiple project clips resolve to {path}")
        info = dict(entry, path=str(path))
        info.pop("relative", None)
        if info.get("creation_time"):
            info["creation_time"] = _utc(info["creation_time"])
        if "record_start" not in info:
            info["record_start"], info["record_source"] = recording_time(info)
        r = info.pop("result", None)
        refreshed = {}
        # Projects saved before stream ordinals were recorded may include APAC channels.
        if "audio_ordinals" not in info and info.get("has_audio") and path.is_file():
            with suppress(OSError, RuntimeError, ValueError):
                latest = probe(path)
                refreshed = {k: latest[k] for k in ("audio_ordinals", "audio_tracks", "audio_streams", "audio_starts",
                                                     "skipped_audio", "channels", "channel_layout", "has_audio",
                                                     "sample_rate", "audio_depth")}
                info.update(refreshed)
        if r is not None:
            r = dict(r, path=str(path), info={**r["info"], **refreshed})
            for field in ("record_start", "record_source"):
                r.setdefault(field, info.get(field))
                r["info"].setdefault(field, r[field])
            if r["info"].get("creation_time"):
                r["info"]["creation_time"] = _utc(r["info"]["creation_time"])
            if "path" in r["info"]:
                r["info"]["path"] = str(path)
            if "envelope" in r:
                r["envelope"] = np.frombuffer(base64.b64decode(r["envelope"], validate=True), dtype="<f2")
            results.append(r)
        clips[key] = info
    destinations = Counter(groups.get(g, g) for g in {i["group"] for i in clips.values()})
    groups = {g: dest for g, dest in groups.items() if destinations[dest] == 1}
    for info in [*clips.values(), *results, *(r["info"] for r in results)]:
        if info.get("group") in groups:
            info["group"] = groups[info["group"]]
    if progress:
        progress(2 * len(entries), 2 * len(entries), "Project ready")
    return clips, results or None, groups, relinked


def write(path, data, progress=None):
    f = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    temp = Path(f.name)
    try:
        with f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False, default=datetime.isoformat)
            f.flush()
            os.fsync(f.fileno())
        if progress:
            n = len(data["clips"]) + 1
            progress(n, n, "Saving project - " + path.name)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def read(path, progress=None):
    size = path.stat().st_size
    content = bytearray()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            content.extend(chunk)
            if progress:
                progress(len(content), size, "Reading project - " + path.name)
    data = json.loads(content)
    if not isinstance(data, dict) or data.get("format") != "synco-project" or data.get("version") != 1:
        raise ValueError("Unsupported Synco project format or version")
    return data
