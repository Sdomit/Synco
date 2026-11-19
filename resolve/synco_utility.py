# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve host operations and Synco's loopback job protocol. Standard library only."""
import http.client
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path


class UtilityError(RuntimeError):
    pass


def current_project(resolve):
    try:
        manager = resolve.GetProjectManager() if resolve else None
        project = manager.GetCurrentProject() if manager else None
    except Exception as exc:
        raise UtilityError("Open a Resolve project first.") from exc
    if not project:
        raise UtilityError("Open a Resolve project first.")
    return project


def file_key(path):
    return path.replace("\\", "/").casefold()


def media_path(item):
    try:
        return item.GetClipProperty("File Path") if item else None
    except Exception:
        return None  # A generator or inaccessible pool entry.


def tracks(timeline):
    for kind in ("video", "audio"):
        for index in range(1, timeline.GetTrackCount(kind) + 1):
            yield kind, index, timeline.GetItemListInTrack(kind, index) or []


def item_path(item):
    try:
        return media_path(item.GetMediaPoolItem())
    except Exception:
        return None


def read_source(project, mode):
    try:
        original = project.GetCurrentTimeline()
    except Exception as exc:
        if mode == "timeline":
            raise UtilityError("Resolve could not read the current timeline. Open a timeline or choose another source.") from exc
        original = None
    pool = project.GetMediaPool()
    if mode == "timeline":
        if not original:
            raise UtilityError("Open a timeline or choose Selected clips or Current bin.")
        entries = ((item_path(item), f"{kind.title()} {index}")
                   for kind, index, items in tracks(original) for item in items)
        empty = "The current timeline contains no file-backed audio or video clips."
    elif mode == "selected":
        try:
            selected = pool.GetSelectedClips()
        except Exception as exc:
            if "no media item is selected" not in str(exc).lower() and not isinstance(exc, AttributeError):
                raise UtilityError("Resolve could not read the Media Pool selection.") from exc
            selected = []
        entries = ((media_path(item), None) for item in selected or [])
        empty = "Select media clips in the Media Pool or choose another source."
    elif mode == "bin":
        folder = pool.GetCurrentFolder()
        clips = folder.GetClipList() if folder else []
        entries = ((media_path(item), None) for item in clips or [])
        empty = "The current bin contains no file-backed media. Open a bin containing audio or video."
    else:
        raise UtilityError("Choose a source to read.")
    seen, paths, hints, skipped = set(), [], {}, 0
    for path, hint in entries:
        if not path:
            skipped += 1
        elif file_key(path) not in seen:
            seen.add(file_key(path))
            paths.append(path)
            if hint:
                hints[path] = hint
    if not paths:
        raise UtilityError(empty)
    return dict(project=project.GetUniqueId(), original=original.GetUniqueId() if original else None,
                name=original.GetName() if original else project.GetName(), paths=paths, hints=hints,
                warnings=[f"Skipped {skipped} items without source media."] if skipped else [])


def timelines(project, source):
    if project.GetUniqueId() != source["project"]:
        raise UtilityError("The active Resolve project changed. Read the source again.")
    existing = {}
    for index in range(1, project.GetTimelineCount() + 1):
        timeline = project.GetTimelineByIndex(index)
        existing[timeline.GetUniqueId()] = timeline
    if source["original"] and source["original"] not in existing:
        raise UtilityError("The original timeline is no longer in this project.")
    return existing


def restore(resolve, source):
    project = current_project(resolve)
    original = timelines(project, source).get(source["original"])
    if not original or not project.SetCurrentTimeline(original):
        raise UtilityError("Resolve could not reopen the original timeline.")


def available(base, names):
    name = base
    index = 2
    while name.casefold() in names:
        name = f"{base} {index}"
        index += 1
    return name


def import_timeline(resolve, source, result, sequence, duplicate):
    project = current_project(resolve)
    existing = timelines(project, source)
    original = existing.get(source["original"])
    names = {t.GetName().casefold() for t in existing.values()}
    name = available(sequence, names)
    pool = project.GetMediaPool()
    if duplicate and original:
        copy = original.DuplicateTimeline(available(original.GetName() + " - Original copy", names))
        if not copy:
            raise UtilityError("Resolve could not duplicate the original timeline.")
        existing[copy.GetUniqueId()] = copy
    expected = {file_key(c["path"]) for c in result["clips"] if c["start"] is not None}
    for import_sources in (False, True):
        try:
            new = pool.ImportTimelineFromFile(result["timeline_path"],
                                              dict(timelineName=name, importSourceClips=import_sources))
        except Exception:
            new = None
        if not new:
            continue
        new_id = new.GetUniqueId()
        if not new_id or new_id in existing:
            raise UtilityError("Resolve did not return a new timeline.")
        found, count = set(), 0
        for _, _, items in tracks(new):
            count += 1
            for item in items:
                path = item_path(item)
                found.add(file_key(path) if path else None)
        if None in found or not expected.issubset(found):
            if not pool.DeleteTimelines([new]):
                raise UtilityError("Resolve could not remove the incomplete import. Check the Media Pool.")
            continue
        if new.GetName() != name and not new.SetName(name):
            raise UtilityError("Timeline imported, but Resolve could not assign its name. Check the Media Pool.")
        message = f"Created timeline '{name}' with {len(found)} clips on {count} tracks"
        named = True
        for kind, labels in result["track_names"].items():
            for index, label in enumerate(labels, 1):
                try:
                    if not new.SetTrackName(kind, index, label):
                        named = False
                except Exception:
                    named = False
        if not named:
            message += ". Some track names could not be set."
        try:
            opened = project.SetCurrentTimeline(new) and resolve.OpenPage("edit")
        except Exception:
            opened = False
        return message if opened else message + ". Open the timeline from the Media Pool."
    raise UtilityError("Resolve could not import and link the synced media. Check that the source files are online.")


class Service:
    def __init__(self, install=None):
        self.folder = Path(os.environ["LOCALAPPDATA"]) / "Synco"
        self.install = install
        self.record = None
        self.version = None

    def request(self, method, route, body=None):
        port, token = self.record["port"], self.record["token"]
        if type(port) is not int or not 0 < port <= 65535 or not isinstance(token, str):
            raise UtilityError("Invalid Synco service record.")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
        try:
            conn.request(method, route, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json", "X-Synco-Token": token})
            reply = conn.getresponse()
            value = json.loads(reply.read())
            if reply.status >= 300:
                raise UtilityError(value.get("error") or "Service request failed.")
            return value
        finally:
            conn.close()

    def probe(self):
        try:
            self.record = json.loads((self.folder / "service.json").read_text(encoding="utf-8"))
            self.version = self.request("GET", "/health")["version"]
            return True
        except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, UtilityError):
            return False

    def connect(self, cancelled):
        if self.probe() or cancelled.is_set():
            return
        try:
            cli = (Path(self.install) / "synco-cli.exe" if self.install else
                   Path(json.loads((self.folder / "plugins.json").read_text(encoding="utf-8"))["cli"]))
            if not cli.is_absolute() or cli.name.lower() != "synco-cli.exe":
                raise ValueError("Invalid CLI path")
            subprocess.Popen([str(cli), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise UtilityError("Reinstall the Utility script from the extracted Synco app.") from exc
        deadline = time.monotonic() + 20
        while not cancelled.wait(.25):
            if self.probe():
                return
            if time.monotonic() >= deadline:
                raise UtilityError("Synco did not start. Check the installation in Synco's Plugins menu.")


class SyncJob:
    """Advance one service request per tick on a single worker. Resolve stays on its UI thread."""
    def __init__(self, service, source, sequence, layout="devices"):
        self.service = service
        self.body = dict(paths=source["paths"], hints=source["hints"])
        self.sequence = sequence
        self.layout = layout
        self.phase = "groups"
        self.route = None
        self.cancelled = threading.Event()
        self.sent_cancel = False
        self.warnings = list(source["warnings"])

    def cancel_active(self):
        if self.route and not self.sent_cancel:
            self.service.request("POST", self.route + "/cancel")
            self.sent_cancel = True

    def step(self):
        if not self.route:
            if self.phase == "groups":
                self.service.connect(self.cancelled)
            if self.cancelled.is_set():
                return dict(state="cancelled", done=0, message="Cancelled")
            key = self.service.request("POST", "/" + self.phase, self.body)["id"]
            if not re.fullmatch("[0-9a-f]{32}", key):
                raise UtilityError("Invalid Synco job ID.")
            self.route = "/jobs/" + key
        if self.cancelled.is_set():
            self.cancel_active()
        job = self.service.request("GET", self.route)
        if job["state"] == "complete" and self.phase == "groups" and not self.cancelled.is_set():
            result = job["result"]
            groups = result["groups"]
            self.warnings.extend(result["warnings"])
            self.body = dict(paths=list(groups), groups=groups, hints=result["hints"],
                             format="xml", layout=self.layout, sequence=self.sequence)
            self.phase, self.route = "sync", None
            return dict(state="running", done=0, message=f"{len(groups)} clips loaded")
        return job
