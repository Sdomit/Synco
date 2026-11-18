import argparse
import base64
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime
from fractions import Fraction
from html import escape
from pathlib import Path

import numpy as np

import synco_cache
import synco_core as core


DEFAULT_SEQUENCE = "Synco Multicam"


def slug(value):
    ascii_name = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub("[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:80] or "untitled"


def legacy_name(value):
    name = core._edl_label(value)[:160]
    return "_" + name if Path(name).is_reserved() else name


def unique_name(name, used):
    candidate, number = name, 1
    while slug(candidate) in used:
        number += 1
        candidate = f"{slug(name)[:70]}-{number}"
    used.add(slug(candidate))
    return candidate


def output_name(directory, project, kind, name, ext, version=1):
    return Path(directory) / f"{slug(project)}_{kind}_{slug(name)}_v{version:03}{ext}"


def publish(directory, entries, project, versioned):
    # Entries are (temporary file, type, logical name, legacy filename).
    directory = Path(directory)
    sources = [src for src, *_ in entries]
    version = 1
    while True:
        targets = [output_name(directory, project, kind, name, src.suffix, version) if versioned
                   else directory / legacy for src, kind, name, legacy in entries]
        if len(set(targets)) != len(targets):
            raise ValueError("Duplicate output names in this export")
        if not versioned or not any(os.path.lexists(target) for target in targets):
            try:
                core._publish_files(sources, directory, False, targets=targets)
                return targets
            except FileExistsError:
                if not versioned:
                    raise
        version += 1


def preferences(settings=None):
    if settings is None:
        from PySide6.QtCore import QSettings
        settings = QSettings("Synco", "Synco")
    return dict(versioned=settings.value("versionedNames", True, type=bool),
                min_shot=settings.value("minShot", 3., type=float),
                max_shot=settings.value("maxShot", 12., type=float))


def rough_cut(results, fps, min_shot=3, max_shot=12, *, skip=None, drift_fix=True):
    rate = core._snap_rate(fps).fps
    minimum, maximum = math.ceil(min_shot * rate), math.floor(max_shot * rate)
    if minimum < 1 or maximum < minimum:
        raise ValueError("Choose shot lengths spanning at least one timeline frame")
    cameras = [c for t in core.build_tracks(results, rate, drift_fix=drift_fix)
               if t["kind"] == "video" and t["id"] not in (skip or ())
               for c in t["clips"] if c["end"] > c["start"]]
    cameras.sort(key=lambda c: (c["start"], c["result"]["path"]))
    islands = []
    end = -1
    for c in cameras:
        if c["start"] > end:
            islands.append([])
        islands[-1].append(c)
        end = max(end, c["end"])
    shots = []
    for island in islands:
        shots.extend(_cut_island(island, rate, minimum, maximum))
    return shots


def _cut_island(cameras, fps, minimum, maximum):
    # Score candidate edits on a quarter-second grid plus exact coverage boundaries.
    # A large short-shot penalty allows complete coverage even for an isolated short take.
    boundaries = {c[k] for c in cameras for k in ("start", "end")}
    step = max(1, min(round(fps / 4), minimum, maximum - minimum or 1))
    begin, end = min(boundaries), max(boundaries)
    grid = set(range(begin, end + 1, step)) | boundaries
    for t in boundaries:
        grid.update((t - minimum, t + minimum, t - maximum, t + maximum))
    grid = np.array(sorted(t for t in grid if begin <= t <= end))
    best = np.full(len(grid), -np.inf)
    best[0] = 0
    previous = np.zeros(len(grid), dtype=int)
    choice = np.full(len(grid), -1)
    levels, starting, ending = [], {}, {}
    for c in cameras:
        a, b = np.searchsorted(grid, (c["start"], c["end"]))
        env = np.asarray(c["result"].get("envelope", []), dtype=float)
        avg = env.mean() if env.size else 0
        positions = (grid[a:b+1] - c["start"]) * c["speed"] * 20 / fps
        if avg > 0:
            values = np.interp(positions, np.arange(len(env)), env) / avg
            # Integrate the envelope between edit points, including short speech bursts.
            integral = np.interp(positions, np.arange(len(env)+1), np.r_[0., np.cumsum(env / avg)])
            integral *= fps / (20 * c["speed"])
        else:
            values = integral = np.zeros(b-a+1)
        starting.setdefault(a + 1, []).append(len(levels))
        ending.setdefault(b + 1, []).append(len(levels))
        levels.append((a, values, integral))
    active = {}
    for j in range(1, len(grid)):
        left = np.searchsorted(grid, grid[j] - maximum)
        for i in ending.get(j, ()):
            active.pop(i)
        for i in starting.get(j, ()):
            active[i] = levels[i]
        for i, (a, values, integral) in active.items():
            first = max(a, left)
            starts = slice(first, j)
            duration = grid[j] - grid[starts]
            score = best[starts] + integral[j-a] - integral[first-a:j-a]
            score -= np.maximum(0, minimum-duration) * 1e5 + (duration < minimum) * 1e7
            dip = values[first-a:j-a] + values[j-a]
            score -= fps * (.8 + .15 * dip + 1.5 * (choice[starts] == i))
            k = int(score.argmax())
            if score[k] > best[j]:
                best[j], previous[j], choice[j] = score[k], first+k, i
    shots = []
    j = len(grid)-1
    while j:
        c = cameras[choice[j]]
        k = previous[j]
        start, end = int(grid[k]), int(grid[j])
        source = round((start - c["start"]) * c["speed"])
        shots.append(dict(c, start=start, end=end, **{"in": source, "out": round((end-c["start"])*c["speed"])}))
        j = k
    return shots[::-1]


def _ffmpeg(args, cancel, stdout=None, heartbeat=None):
    core.require_ffmpeg()
    with subprocess.Popen([core.FFMPEG, "-nostdin", "-v", "error", *args], stdout=stdout,
                          stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Merge cancelled")
                try:
                    _, errors = proc.communicate(timeout=.15)
                    break
                except subprocess.TimeoutExpired:
                    if heartbeat:
                        heartbeat()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        if proc.returncode:
            raise RuntimeError(errors.decode(errors="replace").strip() or "FFmpeg failed")


def _clock(result):
    return 1 + (result.get("drift_ppm") or 0) / 1e6


def _merge(camera, recorders, output, keep_camera, cancel, progress):
    info = camera["info"]
    timing = json.loads(core._run([core.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_entries",
                                   "stream=start_time,duration:format=start_time", "-of", "json", camera["path"]]))
    video = timing["streams"][0]
    duration = core._number(video.get("duration")) or info["duration"]
    delay = float(video.get("start_time", 0)) - float(timing["format"].get("start_time", 0))
    start, scale = camera["start"], _clock(camera)
    end = start + duration * scale
    pieces = []
    cursor = start
    for r in recorders:
        lo = max(cursor, r["start"])
        hi = min(end, r["start"] + r["info"]["duration"] * _clock(r))
        if hi > lo:
            pieces.append((r, lo, hi))
            cursor = hi
    channels = max(((r["info"].get("audio_streams") or [r["info"]["channels"]])[0] for r, _, _ in pieces), default=2)
    # One camera second spans scale reference seconds. For each recorder slice,
    # swresample generates R * recorder_scale / camera_scale samples per source
    # second. The muxer reads that PCM at R on the unchanged video clock. Using
    # a rational rate keeps the intermediate small for common drift values.
    ratios = {_clock(r) / scale for r, _, _ in pieces if _clock(r) != scale}
    rate = 48000
    if len(ratios) == 1:
        ratio, = ratios
        for limit in (96000, 192000, 384000):
            fraction = Fraction(ratio).limit_denominator(limit)
            rate = fraction.denominator * math.ceil(48000 / fraction.denominator)
            if abs(float(fraction) - ratio) < 1e-7:
                break
    elif ratios:
        rate = 384000
    stride = channels * 3
    raw = output.with_suffix(".pcm")
    with raw.open("w+b") as pcm:
        for r, lo, hi in pieces:
            clock = _clock(r)
            first, last = (round((t-start)/scale*rate) for t in (lo, hi))
            pcm.seek(first * stride)
            filters = [f"aresample={round(rate*clock/scale)}", f"atrim=end_sample={last-first}"] if clock != scale else []
            args = ["-ss", f"{(lo-r['start'])/clock:.9f}", "-t", f"{(hi-lo)/clock:.9f}", "-i", r["path"],
                    "-map", "0:a:0", "-ac", str(channels)]
            args += ["-af", ",".join(filters)] if filters else ["-ar", str(rate)]
            def reading():
                if progress:
                    progress(min(.8, .8 * pcm.tell() / (duration * rate * stride)), f"Reading {Path(r['path']).name}")
            _ffmpeg([*args, "-f", "s24le", "-"], cancel, pcm, reading)
            pcm.truncate(min(pcm.tell(), last * stride))
        pcm.truncate(round(duration*rate)*stride)
    args = ["-itsoffset", f"{-delay:.9f}", "-i", camera["path"], "-f", "s24le", "-ar", str(rate),
            "-ac", str(channels), "-i", raw, "-map", "0:V:0", "-map", "1:a:0"]
    if keep_camera:
        args.extend(["-map", "0:a:0?"])
    args += ["-map_metadata", "0", "-c:v", "copy", "-ar", "48000"]
    args += ["-c:a", "aac", "-b:a", "320k"] if output.suffix == ".mp4" else ["-c:a", "pcm_s24le"]
    if info.get("timecode"):
        args += ["-timecode", info["timecode"]]
    if progress:
        progress(.8, f"Copying video from {Path(camera['path']).name}")
    _ffmpeg([*args, output], cancel)


def merge_clips(results, out_dir, *, keep_camera=False, project=DEFAULT_SEQUENCE, versioned=False,
                progress=None, cancel=None):
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    placed = [r for r in results if r.get("start") is not None]
    cameras = [r for r in placed if r["info"].get("has_video")]
    recorders = sorted((r for r in placed if not r["info"].get("has_video") and r["info"].get("has_audio")),
                       key=lambda r: (r["start"], r["path"]))
    if not cameras:
        raise ValueError("No synced camera clips")
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        entries = []
        used = set()
        for i, c in enumerate(cameras):
            source = Path(c["path"])
            name = unique_name(source.stem, used)
            def update(fraction, message):
                if progress:
                    progress(round((i + fraction)*1000), len(cameras)*1000, message)
            update(0, f"Merging {source.name}")
            ext = ".mp4" if source.suffix.lower() == ".mp4" else ".mov"
            path = Path(temp) / f"{i}{ext}"
            _merge(c, recorders, path, keep_camera, cancel, update)
            path.with_suffix(".pcm").unlink()
            entries.append((path, "merged", name, name + "_synced" + ext))
        if progress:
            progress(len(cameras), len(cameras), "Merged clips ready")
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Merge cancelled")
        return publish(directory, entries, project, versioned)


def _report_html(results, project, fps, formats, png):
    rate = core._snap_rate(fps)
    by_camera = {}
    groups = {}
    placed = 0
    for r in results:
        info = r["info"]
        start = r.get("start")
        confidence = r.get("confidence")
        group = r.get("component")
        if group is not None:
            groups[group] = ("Recorder clock" if r.get("clock") else
                             "Recorder clock anchor" if "clock" in r else "Relative placement")
        if start is None:
            severity = 0
            status = r.get("error") or ("Ambiguous" if r.get("ambiguous") else
                                        "No audio track" if info.get("has_audio") is False else "Unsynced")
        else:
            placed += 1
            weak = confidence is not None and confidence < 2 * core._CONFIDENCE_FLOOR
            severity = 1 if weak else 2
            status = ("Manual" if r.get("manual") else "Reference" if r.get("reference") else
                      "Weak match" if weak else "Synced")
        tc = "—" if start is None else core._edl_time(round(start*rate.fps), rate.timebase, 0)
        drift = r.get("drift_ppm")
        row = (Path(r["path"]).name, tc, info.get("timecode") or "—", f"{info.get('duration', 0):.3f} s",
               "—" if confidence is None else f"{confidence:.1f}", "—" if drift is None else f"{drift:+.1f} ppm", status)
        by_camera.setdefault((severity, r.get("group", "")), []).append(row)
    title = escape(project)
    css = """body{font:14px sans-serif;color:#1d2630;background:white;max-width:1100px;margin:2em auto}
h1,h2{margin-bottom:.4em}table{border-collapse:collapse;width:100%;margin-bottom:1.4em}
td,th{text-align:left;padding:.45em;border-bottom:1px solid #8795a5}img{width:100%;max-width:960px}
@media(prefers-color-scheme:dark){body{background:#202328;color:#e9edf2}}
@media print{body{background:white;color:black;margin:0}tr,img,h2{break-inside:avoid}h2{break-after:avoid}}"""
    parts = [f'<!doctype html><html><head><meta charset="utf-8"><title>{title} — Sync report</title>'
             f'<style>{css}</style></head><body><h1>{title} — Sync report</h1>',
             f'<p>{datetime.now().astimezone():%Y-%m-%d %H:%M %Z} · {placed}/{len(results)} clips placed · '
             f'{len(groups)} sync groups · {rate.fps:.3f} fps · Formats exported: '
             f'{escape(", ".join(formats) or "None")}</p>']
    for n, clock in sorted(groups.items()):
        parts.append(f'<p>Group {n+1} · {clock}</p>')
    parts.append(f'<img width="720" alt="Sync timeline" src="data:image/png;base64,{base64.b64encode(png).decode()}">')
    for (severity, group), rows in sorted(by_camera.items()):
        label = escape(Path(group).name or group)
        parts.append(f'<h2>{label} · {("Problem clips", "Review", "Placed")[severity]}</h2><table><thead><tr>')
        parts.extend(f"<th>{s}</th>" for s in ("Clip", "Start TC", "Source TC", "Duration", "Confidence", "Drift", "Status"))
        parts.append("</tr></thead><tbody>")
        for row in sorted(rows):
            parts.append("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>")
        parts.append("</tbody></table>")
    return "".join(parts) + "</body></html>"


def report_entries(results, temp, project, name, fps, formats, pdf=False):
    from synco_app import report_image
    png = report_image(results, fps)
    html = _report_html(results, project, fps, formats, png)
    path = Path(temp) / "report.html"
    path.write_text(html, encoding="utf-8")
    entries = [(path, "report", name, legacy_name(name) + "_report.html")]
    if pdf:
        from PySide6.QtGui import QTextDocument
        from PySide6.QtPrintSupport import QPrinter
        printer = QPrinter(QPrinter.HighResolution)
        printer.setOutputFormat(QPrinter.PdfFormat)
        path = path.with_suffix(".pdf")
        printer.setOutputFileName(str(path))
        doc = QTextDocument()
        doc.setHtml(html)
        doc.print_(printer)
        if not path.is_file() or not path.stat().st_size:
            raise OSError("PDF printing failed")
        entries.append((path, "report", name, legacy_name(name) + "_report.pdf"))
    return entries


def export_report(results, out_dir, project, fps, formats=(), *, sequence=None, pdf=False, versioned=True):
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        entries = report_entries(results, temp, project, sequence or project, fps, formats, pdf)
        return publish(directory, entries, project, versioned)


def sequence_entries(results, temp, sequence, fps, formats, *, rough=False, min_shot=3, max_shot=12,
                     names=None, skip=None, drift_fix=True):
    entries = []
    for fmt in formats:
        ext, exporter = next(pair for pair in core.EXPORTERS.values() if pair[0] == "." + fmt)
        used = set()
        for cut in ([False, True] if rough else [False]):
            label = sequence + (" Rough Cut" if cut else "")
            target = Path(temp) / (("cut" if cut else "sequence") + ext)
            if cut:
                fix = drift_fix and fmt != "aaf"
                shots = rough_cut(results, fps, min_shot, max_shot, skip=skip, drift_fix=fix)
                files = core.export_cut(results, shots, target, fps, fmt, names=names, skip=skip, drift_fix=fix)
            else:
                files = exporter(results, target, fps, seq_name=sequence, names=names, skip=skip, drift_fix=drift_fix)
            for p in files or [target]:
                suffix = p.stem[len(target.stem):]
                name = unique_name(label + suffix.replace("_", " "), used)
                legacy = legacy_name(sequence) + (" Rough Cut" if cut else "") + suffix + ext
                entries.append((p, "sync", name, legacy))
    return entries


def media_groups(inputs):
    groups = {}
    for entry in inputs:
        if entry.is_dir():
            for p in sorted(entry.rglob("*")):
                if p.is_file() and p.suffix.lower() in core.MEDIA_EXTS:
                    groups.setdefault(p, str(entry.absolute()))
        else:
            groups.setdefault(entry, str(entry.absolute().parent))
    return groups


def auto_fps(results):
    rates = Counter(round(r["info"]["fps"], 3) for r in results
                    if r["start"] is not None and r["info"].get("has_video") and r["info"].get("fps"))
    return rates.most_common(1)[0][0] if rates else core.DEFAULT_FPS


def snapshot(job):
    return tuple(sorted((p.relative_to(job), s.st_size, s.st_mtime_ns)
                        for p in job.rglob("*") if p.is_file() for s in (p.stat(),)))


def archive_path(root, name):
    target = root / name
    i = 1
    while target.exists():
        i += 1
        target = root / f"{name}-{i}"
    return target


def _job(job, output, observed, formats, project, fps, cache, options, rough, pdf, drift_fix, status):
    inputs = [p for p in sorted(job.iterdir()) if p.is_dir() or p.suffix.lower() in core.MEDIA_EXTS]
    groups = media_groups(inputs)
    status(job.name, "Syncing")
    try:
        results = core.sync(groups, groups=groups, cache=cache, **(synco_cache.preferences() if cache else {}))
    except Exception as exc:
        results = [dict(path=str(p), group=g, start=None, info={}, error=str(exc)) for p, g in groups.items()]
    rate = fps or auto_fps(results)
    name = job.name
    project = project or name
    errors = [f"{r['path']}: {r['error']}" for r in results if r.get("error")]
    placed = any(r["start"] is not None for r in results)
    if not placed:
        errors.append("No synced clips")
    def destination():
        return archive_path(job.parent / ("_failed" if errors else "_done"), name)
    archived = destination()
    # Stage with final archive URLs. AAF still reads headers at the current physical path.
    for r in results:
        r["_probe_path"] = r["path"]
        r["path"] = str(archived / Path(r["path"]).relative_to(job))
        r["group"] = str(archived / Path(r["group"]).relative_to(job))
    status(name, "Exporting")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        entries = []
        if placed:
            try:
                entries = sequence_entries(results, temp, name, rate, formats, rough=rough, drift_fix=drift_fix,
                                           min_shot=options["min_shot"], max_shot=options["max_shot"])
            except Exception as exc:
                errors.append(str(exc))
        entries.extend(report_entries(results, temp, project, name, rate, formats if entries else [], pdf))
        if snapshot(job) != observed:
            return "Growing"
        if errors and archived.parent.name != "_failed":
            archived = destination()
        archived.parent.mkdir(exist_ok=True)
        job.rename(archived)
        try:
            files = publish(output, entries, project, options["versioned"])
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
            if archived.parent.name != "_failed":
                failed = destination()
                failed.parent.mkdir(exist_ok=True)
                archived = archived.rename(failed)
            files = publish(archived, [entry for entry in entries if entry[1] == "report"], project, True)
    state = "Failed" if errors else "Done"
    log = archive_path(archived, "synco.log")
    lines = [f"{datetime.now().isoformat()} {state}", *errors, *map(str, files)]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return state


def run_jobs(in_dir, out_dir, formats=("xml",), *, watch=False, stable_seconds=30, poll=2, stop=None,
             status=None, project=None, fps=None, cache=True, rough=False, pdf=False, drift_fix=True, options=None):
    root, output = Path(in_dir).resolve(), Path(out_dir).resolve()
    if not root.is_dir() or root == output:
        raise ValueError("Choose separate input and output folders")
    if output.is_relative_to(root) and output.parent != root:
        raise ValueError("Output cannot be inside a job or archive")
    if output.name.casefold() in ("_done", "_failed") and output.parent == root:
        raise ValueError("Output cannot be an archive folder")
    stop = stop or threading.Event()
    status = status or (lambda job, state: print(f"{job}\t{state}", flush=True))
    options = preferences() if options is None else options
    def folders():
        return sorted(p for p in root.iterdir() if p.is_dir() and p != output
                      and p.name.casefold() not in ("_done", "_failed"))
    pending = folders()
    observations, finished = {}, {}
    while not stop.is_set():
        jobs = folders() if watch else pending[:]
        for p in set(observations) - set(jobs):
            observations.pop(p)
        for job in jobs:
            if stop.is_set():
                break
            try:
                try:
                    stamp = snapshot(job)
                except PermissionError:
                    observations.pop(job, None)
                    status(job.name, "Waiting for file access")
                    continue
                now = time.monotonic()
                if job not in observations or observations[job][0] != stamp:
                    status(job.name, "Growing" if job in observations else "Waiting for stable files")
                    observations[job] = stamp, now
                    continue
                if now - observations[job][1] < stable_seconds:
                    continue
                state = _job(job, output, stamp, formats, project, fps, cache, options, rough, pdf, drift_fix, status)
            except FileNotFoundError:
                if job.exists():
                    observations.pop(job, None)
                    continue
                state = "Moved"
            except (OSError, ValueError, RuntimeError) as exc:
                if not job.exists():
                    raise
                parent = root / "_failed"
                parent.mkdir(exist_ok=True)
                dest = job.rename(archive_path(parent, job.name))
                archive_path(dest, "synco.log").write_text(str(exc), encoding="utf-8")
                state = "Failed"
            observations.pop(job, None)
            status(job.name, state)
            if state != "Growing":
                finished[job.name] = state
                if not watch:
                    pending.remove(job)
        if not watch and not pending:
            break
        stop.wait(poll)
    return finished



def main():
    def frame_rate(value):
        fps = float(value)
        if not 0 < fps <= 240:
            raise argparse.ArgumentTypeError("fps must be greater than 0 and at most 240")
        return fps

    def progress(done, total, message):
        print(f"[{done}/{total}] {message}", file=sys.stderr, flush=True)

    parser = argparse.ArgumentParser()
    formats = {ext[1:]: exporter for ext, exporter in core.EXPORTERS.values()}
    parser.add_argument("-o", "--output", type=Path, metavar="OUT")
    def format_list(value):
        selected = value.lower().split(",")
        if any(fmt not in formats for fmt in selected):
            raise argparse.ArgumentTypeError("Choose from " + ", ".join(formats))
        return selected

    parser.add_argument("--format", type=format_list, action="extend", metavar="FORMAT",
                        help="repeat or separate formats with commas")
    parser.add_argument("--force", action="store_true", help="overwrite existing export files")
    parser.add_argument("--fps", type=frame_rate)
    parser.add_argument("--no-cache", action="store_true", help="skip the analysis cache")
    parser.add_argument("--no-drift-fix", action="store_true", help="export at the recorded playback speed")
    parser.add_argument("inputs", nargs="*", metavar="FILE_OR_DIR", type=Path)
    parser.add_argument("--input-list", type=Path, help="UTF-8 JSON array of media paths")
    jobs = parser.add_mutually_exclusive_group()
    jobs.add_argument("--watch", type=Path)
    jobs.add_argument("--batch", type=Path)
    parser.add_argument("--out", type=Path, help="destination folder for automatically named exports")
    parser.add_argument("--merge-dir", type=Path)
    parser.add_argument("--keep-camera-audio", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--pdf", action="store_true", help="also write the report as PDF")
    parser.add_argument("--rough-cut", action="store_true")
    parser.add_argument("--project")
    parser.add_argument("--sequence")
    parser.add_argument("--legacy-names", action="store_true")
    args = parser.parse_intermixed_args()
    if args.input_list:
        try:
            items = json.loads(args.input_list.read_text(encoding="utf-8"))
            if not isinstance(items, list) or not all(isinstance(p, str) and p for p in items):
                raise ValueError("Expected an array of nonempty paths")
            args.inputs.extend(map(Path, items))
        except (OSError, ValueError) as exc:
            parser.error(f"Invalid input list: {exc}")
    options = preferences()
    if args.legacy_names:
        options["versioned"] = False
    requested = list(dict.fromkeys(args.format or ["xml"]))
    if args.watch or args.batch:
        if not args.out or args.inputs or args.output or args.merge_dir:
            parser.error("Job mode requires --out DIR and reads inputs from each job folder")
        try:
            states = run_jobs(args.watch or args.batch, args.out, requested, watch=bool(args.watch),
                              project=args.project, fps=args.fps, cache=not args.no_cache, pdf=args.pdf,
                              rough=args.rough_cut, drift_fix=not args.no_drift_fix, options=options)
        except KeyboardInterrupt:
            return 130
        except (OSError, RuntimeError, ValueError) as exc:
            parser.exit(1, f"{exc}\n")
        return int("Failed" in states.values())
    if not args.inputs or not (args.output or args.out or args.merge_dir or args.report or args.pdf):
        parser.error("Supply media and an output file, output folder, merge folder or --report")
    if args.output and (args.out or len(requested) > 1):
        parser.error("Use --out DIR for multiple timeline formats")
    sequence = args.sequence or (args.output.stem if args.output else DEFAULT_SEQUENCE)
    project = args.project or sequence
    groups = media_groups(args.inputs)
    paths = list(groups)
    output = args.output
    exporter = formats.get((args.format or [output.suffix[1:].lower() if output else "xml"])[0], core.export_xmeml)

    def validate(target):
        destination = target.resolve()
        exists = target.exists()
        if target.is_dir():
            parser.error(f"Output is a directory: {target}")
        for path in [*args.inputs, *paths]:
            if path.resolve() == destination or (exists and path.exists() and target.samefile(path)):
                parser.error("Output is also an input file")
        if os.path.lexists(target) and not args.force:
            parser.error("Output already exists (use --force to overwrite)")
        if not target.parent.is_dir() or (exists and not os.access(target, os.W_OK)):
            parser.error(f"Output path is not writable: {target}")


    try:
        if output:
            validate(output)
            if exporter is core.export_edl:
                for target in core._existing_edls(output, groups):
                    validate(target)
        if not paths:
            parser.exit(1, "No media found\n")
        results = core.sync(paths, progress=progress, groups=groups, cache=not args.no_cache,
                            **({} if args.no_cache else synco_cache.preferences()))
        read_failed = False
        print("Name\tGroup\tStart (s)\tConfidence\tStatus")
        for result in results:
            start, score = result["start"], result["confidence"]
            group = result["group"]
            name = os.path.relpath(result["path"], group)
            if "error" in result:
                detail = result["error"].strip() or "Unknown read error"
                status = f"error: {detail.splitlines()[-1]}"
                print(f"{result['path']}: {status}", file=sys.stderr)
                read_failed = True
            elif start is not None:
                status = "synced"
            elif result["info"].get("has_audio") is False:
                status = "no audio track"
            elif result.get("ambiguous"):
                status = "ambiguous"
            else:
                status = "not synced"
            print(name, group, "-" if start is None else f"{start:.3f}",
                  "-" if score is None else f"{score:.2f}", status, sep="\t")
        sys.stdout.flush()
        if read_failed and all(r["start"] is None for r in results) and not (args.report or args.pdf):
            parser.exit(2, "No synced clips to export\n")
        fps = args.fps or auto_fps(results)
        fix = not args.no_drift_fix
        directory = args.out or (output.parent if output else args.merge_dir or Path.cwd())
        directory.mkdir(parents=True, exist_ok=True)
        exported = []
        missing_timeline = bool((output or args.out) and not any(r["start"] is not None for r in results))
        report_only = missing_timeline and (args.report or args.pdf)
        if output and not report_only:
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                staged = Path(temp) / output.name
                files = exporter(results, staged, fps, seq_name=args.sequence or DEFAULT_SEQUENCE, drift_fix=fix) or [staged]
                for p in files:
                    validate(directory / p.name)
                core._publish_files(files, directory, args.force)
                exported = [next(k for k, fn in formats.items() if fn is exporter)]
        if args.merge_dir:
            for p in merge_clips(results, args.merge_dir, project=project, versioned=options["versioned"],
                                 keep_camera=args.keep_camera_audio, progress=progress):
                print(p)
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            entries = []
            if args.out and not report_only:
                entries = sequence_entries(results, temp, sequence, fps, requested, rough=args.rough_cut,
                                           drift_fix=fix, min_shot=options["min_shot"], max_shot=options["max_shot"])
                exported = requested
            elif output and args.rough_cut and not report_only:
                fmt = exported[0]
                correct = fix and fmt != "aaf"
                cut = rough_cut(results, fps, options["min_shot"], options["max_shot"], drift_fix=correct)
                path = Path(temp) / ("cut." + fmt)
                files = core.export_cut(results, cut, path, fps, fmt, drift_fix=correct) or [path]
                for p in files:
                    label = sequence + " Rough Cut" + p.stem[3:]
                    entries.append((p, "sync", label, legacy_name(label) + p.suffix))
            if args.report or args.pdf:
                entries.extend(report_entries(results, temp, project, sequence, fps, exported, args.pdf))
            if entries:
                for p in publish(directory, entries, project, options["versioned"]):
                    print(p)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{' '.join(str(exc).splitlines())}\n")
    if missing_timeline:
        print("No synced clips to export", file=sys.stderr)
    return 2 if read_failed else int(missing_timeline)

