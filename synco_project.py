import base64
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np


def pack(clips, results, directory):
    entries = []
    indexed = {Path(r["path"]).absolute(): r for r in results or ()}
    for info in clips.values():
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


def unpack(entries, directory, locate):
    paths = []
    for entry in entries:
        path = Path(entry["path"])
        if entry.get("relative"):
            relative = (directory / entry["relative"]).resolve()
            if relative.is_file():
                path = relative
        paths.append(path)
    missing = [p for p in paths if not p.is_file()]
    replacements = {}
    if missing and (folder := locate(missing)):
        wanted = {p.name.casefold() for p in missing}
        for candidate in Path(folder).rglob("*"):
            if candidate.name.casefold() in wanted and candidate.is_file():
                replacements.setdefault(candidate.name.casefold(), []).append(candidate)
    groups, clips, results = {}, {}, []
    relinked = False
    for entry, path in zip(entries, paths):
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
        r = info.pop("result", None)
        if r is not None:
            r = dict(r, path=str(path), info=dict(r["info"]))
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
    return clips, results or None, groups, relinked


def write(path, data):
    f = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    temp = Path(f.name)
    try:
        with f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def read(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != "synco-project" or data.get("version") != 1:
        raise ValueError("Unsupported Synco project format or version")
    return data
