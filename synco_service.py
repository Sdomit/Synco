"""Authenticated loopback jobs for Synco's editor panels."""
import hmac
import json
import re
import secrets
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import synco_state
import synco_cache
import synco_core as core
import synco_tools as tools


def validate(body, grouping):
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object")
    paths = body.get("paths")
    if not isinstance(paths, list) or not 1 <= len(paths) <= 4096:
        raise ValueError("Select between 1 and 4096 media files")
    if any(not isinstance(p, str) or not Path(p).is_absolute() or "\0" in p for p in paths):
        raise ValueError("Expected absolute media paths")
    body["paths"] = list(dict.fromkeys(paths))
    hints = body.get("hints", {})
    if not isinstance(hints, dict) or hints.keys() - set(paths) or any(
            not isinstance(label, str) or not label.strip() for label in hints.values()):
        raise ValueError("Expected source track hints for the selected files")
    if grouping:
        return
    if any(Path(p).suffix.lower() not in core.MEDIA_EXTS for p in paths):
        raise ValueError("Unsupported media format")
    if body.get("format", "xml") not in [ext[1:] for ext, _ in core.EXPORTERS.values()]:
        raise ValueError("Unknown timeline format")
    if body.get("layout", "all") not in ("devices", "all") or (
            body.get("layout") == "devices" and body.get("format", "xml") != "xml"):
        raise ValueError("Choose a supported track layout")
    for key in ("groups", "names"):
        mapping = body.get(key, {})
        if not isinstance(mapping, dict) or any(not isinstance(v, str) or not v.strip() for v in mapping.values()):
            raise ValueError(f"Expected {key} to map strings to nonempty labels")
    if set(body.get("groups", {})).difference(paths):
        raise ValueError("Group assignments must refer to selected files")
    fps = body.get("fps")
    if fps is not None and (type(fps) not in (int, float) or not 0 < fps <= 240):
        raise ValueError("Frame rate must be between 0 and 240")
    if not isinstance(body.get("sequence", ""), str):
        raise ValueError("Expected a sequence name")


def apply_track_hints(infos, hints):
    # A tagged clip identifies its track mates unless multiple devices share that track.
    labels = {}
    for info in infos:
        hint = hints.get(Path(info["path"]))
        if hint and any(info.get(k) for k in ("make", "model", "serial")):
            labels.setdefault(hint, set()).add(info["group"])
    for info in infos:
        hint = hints.get(Path(info["path"]))
        if hint and not any(info.get(k) for k in ("make", "model", "serial")):
            known = labels.get(hint, set())
            info["group"] = next(iter(known)) if len(known) == 1 else hint


def export_device_xml(results, directory, sequence, fps, hints, progress):
    # A file used only on an audio track contributes sound even when it has a picture stream.
    # Keep the actual media description in the XML file reference.
    by_path = {r["path"]: r for r in results}
    plan = [dict(r, info=dict(r["info"], has_video=False))
            if hints.get(Path(r["path"]), "").startswith("Audio ") and r["info"].get("has_audio")
            else r for r in results]
    labels = core.device_labels(r["group"] for r in results)
    tracks, groups = [], set()
    for track in core.build_tracks(plan, fps, drift_fix=True):
        if not track["clips"]:
            continue
        first = track["clips"][0]["result"]
        if track["kind"] == "audio" and (first["info"]["has_video"] or track["channel"] != 1):
            continue
        group = track["group"]
        if group in groups:
            raise ValueError(f"'{labels[group]}' needs more than one track. Adjust its device assignments "
                             "or choose All audio channels and lanes.")
        groups.add(group)
        track["name"] = labels[group]
        for edit in track["clips"]:
            edit["result"] = by_path[edit["result"]["path"]]
        tracks.append(track)
    target = directory / "sequence.xml"
    core.export_xmeml(results, target, fps, seq_name=sequence, _tracks=tracks, progress=progress)
    return target, tracks


class Job:
    def __init__(self):
        self.data = dict(state="queued", done=0, total=100, message="Queued", eta=None, result=None)
        self.cancel = threading.Event()
        self.started = time.monotonic()
        self.lock = threading.Lock()

    def snapshot(self):
        with self.lock:
            return self.data.copy()

    def update(self, **values):
        with self.lock:
            self.data.update(values)

    def request_cancel(self):
        with self.lock:
            if self.data["state"] in ("queued", "running"):
                self.cancel.set()
                if self.data["state"] == "queued":
                    self.data.update(state="cancelled", message="Cancelled", eta=None)

    def stage(self, start, span):
        def report(done, total, message):
            if self.cancel.is_set():
                raise InterruptedError("Cancelled")
            elapsed = time.monotonic() - self.started
            with self.lock:
                pct = max(self.data["done"], min(99, int(start + span * done / max(1, total))))
                self.data.update(done=pct, eta=round(elapsed * (100 - pct) / pct) if pct else None,
                                 message=str(message))
        return report

    def run(self, body, grouping, output):
        log_path = None
        friendly = ""
        try:
            with self.lock:
                if self.cancel.is_set():
                    return
                self.data["state"] = "running"
            self.stage(0, 0)(0, 1, "Reading media")
            paths = [p for p in body["paths"] if Path(p).suffix.lower() in core.MEDIA_EXTS]
            if not paths:
                raise ValueError("The selection contains no supported audio or video files.")
            infos, failures = tools.read_media(paths, progress=self.stage(0, 99 if grouping else 12))
            if len(paths) < len(body["paths"]):
                failures.append(f"Skipped {len(body['paths']) - len(paths)} unsupported items.")
            if grouping:
                infos = [info for info in infos if not info.get("error")]
            if not infos:
                raise ValueError("No readable media. Relink offline files and read the source again.")
            hints = {Path(p): label for p, label in body.get("hints", {}).items()}
            apply_track_hints(infos, hints)
            groups = tools._groups(infos)
            if grouping:
                labels = core.device_labels(groups.values())
                result = dict(groups={str(p): labels[g] for p, g in groups.items()},
                              hints={str(p): hints[p] for p in groups if p in hints}, warnings=failures)
            else:
                groups.update({Path(p): g for p, g in body.get("groups", {}).items() if Path(p) in groups})
                results = core.sync(groups, groups=groups, metadata=infos, detailed_progress=True,
                                    progress=self.stage(12, 82), quick_match=tools.preferences()["quick_match"],
                                    **synco_cache.preferences())
                log_path = results[0]["log_path"]
                friendly = "\n".join(f"{Path(r['path']).name} - {core.failure_line(r)}" for r in results if r.get("friendly"))
                clips = [dict(path=str(r["path"]), status=clip_status(r), start=r["start"],
                              confidence=r.get("confidence"), friendly=core.failure_line(r)) for r in results]
                placed = sum(c["start"] is not None for c in clips)
                if not placed:
                    summary = "No clips could be placed. " + " ".join(failures)
                    self.update(result=dict(timeline_path=None, files=[], summary=summary.strip(), clips=clips))
                    raise ValueError(summary.strip())
                output.mkdir(parents=True)
                fps = body.get("fps") or tools.auto_fps(results)
                sequence = body.get("sequence") or tools.DEFAULT_SEQUENCE
                progress = self.stage(94, 5)
                if body.get("layout") == "devices":
                    path, tracks = export_device_xml(results, output, sequence, fps, hints, progress)
                    paths = [str(path)]
                else:
                    files = tools.sequence_entries(results, output, sequence, fps, [body.get("format", "xml")],
                                                   names=body.get("names"), progress=progress)
                    paths = [str(entry[0]) for entry in files]
                    tracks = core.build_tracks(results, fps, drift_fix=True)
                track_names = {kind: [body.get("names", {}).get(t["id"], t["name"]) for t in tracks
                                      if t["kind"] == kind] for kind in ("video", "audio")}
                result = dict(track_names=track_names, timeline_path=paths[0], files=paths,
                              summary=f"Placed {placed} of {len(clips)} clips.", clips=clips)
            if log_path:
                result.update(log_path=log_path, friendly=friendly)
            with self.lock:
                if self.cancel.is_set():
                    raise InterruptedError("Cancelled")
                self.data.update(state="complete", done=100, message="Complete", eta=0, result=result)
        except Exception as exc:
            shutil.rmtree(output, ignore_errors=True)
            if self.cancel.is_set():
                self.update(state="cancelled", message=str(exc), eta=None)
                return
            log_path = getattr(exc, "log_path", None) or log_path
            if not log_path:
                with core._run_log() as (log, log_path):
                    log.exception("Service job failed")
            message = friendly or (" ".join(core.friendly_error(exc, {})) if getattr(exc, "log_path", None) else str(exc))
            self.update(state="error", friendly=message, message=message, error=str(exc), log_path=log_path, eta=None)


def clip_status(result):
    if result.get("error"):
        return result["error"]
    if result["start"] is None:
        return "Ambiguous" if result.get("ambiguous") else "Unsynced"
    if result.get("placement") in ("clock", "order", "timestamp"):
        return core.placement_status(result)
    return "Reference" if result.get("reference") else "Synced"


class Server(ThreadingHTTPServer):
    def __init__(self, folder):
        super().__init__(("127.0.0.1", 0), Handler)
        self.folder = folder
        self.token = secrets.token_urlsafe(32)
        self.jobs = {}
        self.lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sync")
        self.last = time.monotonic()
        self.timeout = .25

    def server_close(self):
        super().server_close()
        if hasattr(self, "executor"):
            self.executor.shutdown(wait=True)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *args):
        pass

    def reply(self, code, value):
        raw = json.dumps(value, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def dispatch(self):
        s = self.server
        host = f"127.0.0.1:{s.server_port}"
        if self.headers.get_all("Host") != [host] or self.headers.get_all("Origin", []) not in ([], ["http://" + host]):
            return self.reply(403, {"error": "Local requests only"})
        token = self.headers.get("X-Synco-Token", "")
        if not hmac.compare_digest(token.encode(), s.token.encode()):
            return self.reply(401, {"error": "Authentication required"})
        with s.lock:
            s.last = time.monotonic()
        if self.command == "GET" and self.path == "/health":
            return self.reply(200, {"version": core.__version__})
        if self.command == "POST" and self.path in ("/sync", "/groups"):
            try:
                length = int(self.headers.get("Content-Length", -1))
                if not 0 < length <= 2**20 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a JSON body of at most 1 MiB")
                body = json.loads(self.rfile.read(length))
                grouping = self.path == "/groups"
                validate(body, grouping)
            except (TypeError, ValueError, RecursionError) as exc:
                return self.reply(400, {"error": str(exc)})
            key = uuid.uuid4().hex
            job = Job()
            with s.lock:
                s.jobs[key] = job
                s.executor.submit(job.run, body, grouping, s.folder / "timelines" / key)
            return self.reply(202, {"id": key})
        match = re.fullmatch(r"/jobs/([0-9a-f]{32})(/cancel)?", self.path)
        if match and ((self.command == "POST") == bool(match[2])):
            with s.lock:
                job = s.jobs.get(match[1])
            if job:
                if match[2]:
                    job.request_cancel()
                return self.reply(200, job.snapshot())
        return self.reply(404, {"error": "Unknown job or route"})

    do_GET = do_POST = dispatch


def serve(folder=None, idle=600):
    folder = Path(folder) if folder else synco_state.directory()
    record = folder / "service.json"
    try:
        with synco_state.exclusive(folder / "service.lock"), Server(folder) as server:
            synco_state.write_json(record, dict(port=server.server_port, token=server.token))
            try:
                while True:
                    server.handle_request()
                    with server.lock:
                        if time.monotonic() - server.last > idle and all(
                            j.snapshot()["state"] not in ("queued", "running") for j in server.jobs.values()
                        ):
                            break
                        if any(j.snapshot()["state"] in ("queued", "running") for j in server.jobs.values()):
                            server.last = time.monotonic()
            finally:
                record.unlink(missing_ok=True)
    except BlockingIOError:
        pass  # Another editor won the simultaneous startup race.
    return 0
