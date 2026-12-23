# SPDX-License-Identifier: GPL-3.0-or-later
import base64
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import aaf2
import numpy as np
import opentimelineio as otio

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import synco_core as core
import synco_tools as tools
from test_synco import gui, wait_worker, wav


def ff(*args):
    return subprocess.check_output([core.FFMPEG, "-nostdin", "-v", "error", *args])


def placed(path, start, **extra):
    return dict(path=str(path), info=core.probe(path), group=str(path.parent), start=start,
                component=0, confidence=55, **extra)


def audio(path, rate):
    raw = ff("-i", path, "-map", "0:a:0", "-ar", str(rate), "-ac", "1", "-f", "f32le", "-")
    return np.frombuffer(raw, "<f4")


def test_merge(root):
    sr = 48000
    rng = np.random.default_rng(8732)
    signal = rng.uniform(-.4, .4, 11 * sr)
    recorder, camera = root / "Recorder", root / "Camera"
    recorder.mkdir()
    camera.mkdir()
    a, b = recorder / "r1.wav", recorder / "r2.wav"
    wav(a, signal[:4*sr], sr)
    wav(b, signal[5*sr:], sr)
    cam = camera / "Take 01.mov"
    ff("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=8",
       "-f", "lavfi", "-i", "sine=frequency=700:duration=8", "-c:v", "mpeg4",
       "-c:a", "pcm_s16le", "-timecode", "01:02:03:04", cam)
    results = [placed(cam, 2), placed(a, 0), placed(b, 5)]
    def digest(path):
        return ff("-i", path, "-map", "0:v:0", "-c", "copy", "-f", "md5", "-")
    updates = []
    merged, = tools.merge_clips(results, root / "merged", keep_camera=True, progress=lambda *u: updates.append(u))
    assert [u[0] for u in updates] == sorted(u[0] for u in updates)
    assert updates[-1][0] == updates[-1][1]
    with tempfile.TemporaryDirectory() as temp:
        updates.clear()
        tools.sequence_entries(results, temp, "Sequence", 25, ["xml", "otio"], progress=lambda *u: updates.append(u))
        assert [u[0] for u in updates] == sorted(u[0] for u in updates)
        assert updates[0][0] == 0 and updates[-1][:2] == (2, 2)
        assert any(0 < u[0] < 1 and cam.name in u[2] for u in updates)
    assert merged.name == "Take 01_synced.mov" and digest(cam) == digest(merged)
    info = core.probe(merged)
    assert info["timecode"] == "01:02:03:04" and info["audio_streams"] == [1, 1] and info["audio_depth"] == 24
    samples = audio(merged, sr)
    assert len(samples) == 8*sr and not samples[2*sr:3*sr].any()
    for lo, hi in ((0, 2), (3, 8)):
        assert np.corrcoef(samples[lo*sr:hi*sr], signal[(lo+2)*sr:(hi+2)*sr])[0, 1] > .99
    # Make drift observable over eight seconds with a band-limited recorder signal.
    t = np.arange(len(signal))/sr
    tone = .3 * np.sin(2*np.pi*(250*t + 10*t*t))
    wav(a, tone[:4*sr], sr)
    wav(b, tone[5*sr:], sr)
    mp4 = camera / "Angle.mp4"
    ff("-i", cam, "-map", "0:v", "-map", "0:a", "-c:v", "copy", "-c:a", "aac", mp4)
    corrected, = tools.merge_clips([placed(mp4, 2, drift_ppm=200), *results[1:]], root / "merged")
    assert digest(mp4) == digest(corrected)
    assert core.probe(corrected)["timecode"] == "01:02:03:04"
    decoded = audio(corrected, sr)[6*sr:7*sr]
    expected = np.interp(2 + 1.0002*t[6*sr:7*sr], t, tone)
    assert np.corrcoef(decoded, expected)[0, 1] > .98
    return results


def test_cut(root, results):
    def cam(name, start, env):
        path = root / (name + ".mov")
        return dict(results[0], path=str(path), group=name, start=start, envelope=np.asarray(env),
                    info=dict(results[0]["info"], duration=len(env)/20))
    a = cam("A", 1, [1]*140 + [.05]*200 + [.4]*140)
    b = cam("B", 1, [.08]*140 + [1]*200 + [.04]*140)
    c = cam("C", 29, [.2]*80)
    all_results = [a, b, c, *results[1:]]
    cut = tools.rough_cut(all_results, 25)
    assert [(s["start"], s["end"], s["result"]["path"]) for s in cut] == [
        (s["start"], s["end"], s["result"]["path"]) for s in tools.rough_cut(all_results, 25)]
    for s in cut:
        r = s["result"]
        assert 3*25 <= s["end"]-s["start"] <= 12*25
        assert s["start"] >= r["start"]*25 and s["end"] <= (r["start"]+r["info"]["duration"])*25
        assert s["in"] == s["start"] - r["start"]*25
    for second, chosen in ((3, a), (12, b), (22, a), (31, c)):
        assert next(s["result"] for s in cut if s["start"] <= second*25 < s["end"]) is chosen
    assert sum(s["end"]-s["start"] for s in cut) == 28*25
    for fmt in ("xml", "fcpxml", "edl", "otio", "aaf"):
        path = root / ("rough." + fmt)
        files = core.export_cut(all_results, cut, path, 25, fmt)
        if fmt == "xml":
            seq = ET.parse(path).find("sequence")
            assert seq.findtext("name") == "Rough Cut"
            video, = seq.findall("media/video/track")
            items = video.findall("clipitem")
            assert len({i.get("id") for i in items}) == len(cut)
            assert [int(i.findtext("in")) for i in items] == [s["in"] for s in cut]
            assert len(seq.findall("media/audio/track")) == 1
        elif fmt == "fcpxml":
            project = ET.parse(path).find("library/event/project")
            assert project.get("name") == "Rough Cut"
            nodes = project.findall(".//asset-clip[@srcEnable='video']")
            assert len(nodes) == len(cut) and {n.get("lane") for n in nodes} == {"1"}
        elif fmt == "otio":
            timeline = otio.adapters.read_from_file(str(path))
            assert timeline.name == "Rough Cut" and len(timeline.tracks) == 2
            assert [i.name for i in timeline.tracks[1].find_clips()] == ["r1.wav", "r2.wav"]
        elif fmt == "aaf":
            with aaf2.open(str(path)) as f:
                comp, = f.content.compositionmobs()
                assert comp.name == "Rough Cut" and len(comp.slots) == 2
        else:
            assert len(files) == 2 and files[0].read_text().count("FROM CLIP NAME") == len(cut)


def test_report(root, results):
    broken = dict(path="broken <clip>.mov", info={}, start=None, group="Other", error="bad & broken")
    out = root / "reports"
    first = tools.export_report([*results, broken], out, "Café Test", 25, ["xml", "otio"], pdf=True)
    html, pdf = first
    assert html.name == "cafe-test_report_cafe-test_v001.html" and pdf.read_bytes().startswith(b"%PDF")
    doc = html.read_text(encoding="utf-8")
    assert all(doc.index("broken &lt;clip&gt;.mov") < doc.index(Path(r["path"]).name) for r in results)
    assert base64.b64decode(re.search(r"base64,([^\" ]+)", doc)[1]).startswith(b"\x89PNG")
    second, = tools.export_report(results, out, "Café Test", 25)
    assert second.name.endswith("v002.html") and html.read_text(encoding="utf-8") == doc


def test_jobs(root, results):
    inbox, out = root / "inbox", root / "out"
    take = inbox / "Shoot"
    (take / "Cam A").mkdir(parents=True)
    src = Path(results[1]["path"])
    copy = take / "audio.wav"
    shutil.copy2(src, copy)
    cam = take / "Cam A" / "shot.mov"
    ff("-f", "lavfi", "-i", "color=size=64x48:r=25:d=3", "-ss", "0.5",
       "-i", copy, "-t", "3", "-c:v", "mpeg4", "-c:a", "pcm_s16le", cam)
    bad = inbox / "Faulty"
    bad.mkdir()
    (bad / "bad.wav").write_bytes(b"invalid")
    grow = take / "transfer.tmp"
    grow.touch()
    stop, writing = threading.Event(), threading.Event()
    states = []
    def write():
        for _ in range(8):
            with grow.open("ab") as f:
                f.write(b"x")
            time.sleep(.045)
        writing.set()
    def status(job, state):
        states.append((job, state))
        if job == "Shoot" and state == "Syncing":
            assert writing.is_set()
        if state in ("Done", "Failed") and sum(s in ("Done", "Failed") for _, s in states) == 2:
            stop.set()
    writer = threading.Thread(target=write)
    writer.start()
    try:
        done = tools.run_jobs(inbox, out, ["xml", "otio", "aaf"], watch=True, stable_seconds=.18, poll=.025,
                              cache=False, status=status, stop=stop)
    finally:
        writer.join()
    assert done == {"Shoot": "Done", "Faulty": "Failed"} and ("Shoot", "Growing") in states, states
    assert (inbox / "_done/Shoot/synco.log").is_file() and (inbox / "_failed/Faulty/synco.log").is_file()
    assert len(list(out.glob("*.html"))) == 2
    xml, = out.glob("*.xml")
    assert "_done/Shoot/" in xml.read_text() and len(list(out.glob("*.otio"))) == 1
    with aaf2.open(str(next(out.glob("*.aaf")))) as f:
        for master in f.content.mastermobs():
            desc = master.slots[0].segment.mob.descriptor
            for part in [desc, *desc.get("FileDescriptors", [])]:
                assert "_done/Shoot/" in part["Locator"][0]["URLString"].value
    assert tools.run_jobs(inbox, out) == {}
    return inbox / "_done/Shoot"


def test_cli(root, job):
    out = root / "cli"
    cmd = [sys.executable, core.__file__, "--out", out, "--report", "--rough-cut", "--project", "Client",
           "--sequence", "Edit A", "--format", "xml", "--format", "fcpxml", job / "Cam A", job / "audio.wav"]
    for _ in range(2):
        proc = subprocess.run(cmd, capture_output=True)
        assert proc.returncode == 0, proc.stderr
    for version in ("v001", "v002"):
        for name in ("edit-a", "edit-a-rough-cut"):
            for ext in ("xml", "fcpxml"):
                assert (out / f"client_sync_{name}_{version}.{ext}").is_file()
        assert (out / f"client_report_edit-a_{version}.html").is_file()


def test_cli_output_encoding(root, job):
    out = root / "sortie \u65e5\u672c"
    proc = subprocess.run([sys.executable, core.__file__, job, "--out", out, "--format", "xml"],
                          capture_output=True, env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"})
    assert proc.returncode == 0 and list(out.glob("*.xml")), proc.stderr


def test_batch_cli(root, archived):
    inbox = root / "intake"
    job = inbox / "Repeat shoot"
    shutil.copytree(archived, job)
    out = root / "batch-deliverables"
    began = time.monotonic()
    proc = subprocess.run([sys.executable, core.__file__, "--batch", inbox, "--out", out, "--format", "xml,otio"],
                          capture_output=True, timeout=65)
    assert proc.returncode == 0, proc.stderr
    assert time.monotonic() - began >= 30 and not job.exists()
    assert sorted(p.suffix for p in out.iterdir()) == [".html", ".otio", ".xml"]
    assert (inbox / "_done" / job.name / "synco.log").is_file()


def test_denied_output(root):
    message = f"Cannot write to {root}: permission denied"
    check = TestCase()
    with patch.object(Path, "open", side_effect=PermissionError), patch.object(core, "sync") as sync:
        for option, target in (("--out", root), ("-o", root / "sync.xml"), ("--merge-dir", root)):
            began = time.monotonic()
            argv = ["synco", option, str(target), str(root / "input.wav")]
            with patch.object(sys, "argv", argv), patch.object(sys, "stderr", new_callable=io.StringIO) as err:
                with check.assertRaises(SystemExit) as failure:
                    tools.main()
                assert failure.exception.code == 1 and err.getvalue() == message + "\n"
            assert time.monotonic() - began < 5
        sync.assert_not_called()
        for ext, exporter in core.EXPORTERS.values():
            began = time.monotonic()
            with check.assertRaises(PermissionError) as failure:
                exporter([], root / ("test" + ext), 25)
            assert str(failure.exception) == message and time.monotonic() - began < 5

    # Windows can allow creating a file but deny creating a subdirectory.
    with patch.object(Path, "mkdir", side_effect=PermissionError) as mkdir:
        with check.assertRaises(PermissionError) as failure, core.export_staging(root):
            assert False, "denied staging folder was opened"
        mkdir.assert_called_once()
        assert str(failure.exception) == message


def test_publication(root):
    out = root / "versions"
    out.mkdir()
    a, b = root / "first.tmp", root / "second.tmp"
    a.write_bytes(b"new A")
    b.write_bytes(b"new B")
    entries = [(a, "sync", "A", "a.tmp"), (b, "sync", "B", "b.tmp")]
    incumbent = tools.output_name(out, "P", "sync", "B", ".tmp")
    real_publish = core._publish_files
    def collide(*args, **kwargs):
        if not incumbent.exists():
            incumbent.write_bytes(b"other writer")
        return real_publish(*args, **kwargs)
    with patch.object(core, "_publish_files", side_effect=collide):
        paths = tools.publish(out, entries, "P", True)
    assert incumbent.read_bytes() == b"other writer" and not (out / "p_sync_a_v001.tmp").exists()
    assert [p.read_bytes() for p in paths] == [b"new A", b"new B"]
    assert all(p.stem.endswith("v002") for p in paths)


def test_ui(root, results):
    from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox
    from synco_app import ExportDialog
    out = root / "ui"
    out.mkdir()
    with gui() as w:
        w.sync_finished(results)
        dialog = ExportDialog(w)
        dialog.path.setText(str(out / "test.xml"))
        with patch.object(Path, "open", side_effect=PermissionError), patch.object(QMessageBox, "warning") as warning:
            dialog.accept()
            warning.assert_called_once_with(dialog, "Export", f"Cannot write to {out}: permission denied")
            assert dialog.result() != QDialog.Accepted
        dialog.deleteLater()
        w.sequence.setText("Day One")
        w.show_cut.setChecked(True)
        assert w.timeline.cut
        w.timeline.grab()
        def choose(dialog):
            dialog.folder = out
            dialog.project.setText("Production")
            dialog.rough.setChecked(True)
            dialog.suggest_path()
            return QDialog.Accepted
        with patch.object(ExportDialog, "exec", choose), patch.object(QMessageBox, "exec", return_value=QMessageBox.Ok):
            for i in (1, 2):
                w.export()
                wait_worker(w)
                for name in ("day-one", "day-one-rough-cut"):
                    assert (out / f"production_sync_{name}_v{i:03}.xml").exists()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(out)), patch.object(w, "deliverable_options", return_value=True):
            w.export_report()
            wait_worker(w, timeout=20)
            assert next(out.glob("*.pdf")).read_bytes().startswith(b"%PDF")
        path = out / "edit.synco"
        assert w.save_project(path)
        w.project_name = ""
        assert w.open_project(path) and w.project_name == "Production" and w.export_formats == ["xml"]


if __name__ == "__main__":
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="synco tools ") as folder:
        root = Path(folder)
        os.environ["SYNCO_CACHE_DIR"] = str(root / "cache")
        results = test_merge(root)
        test_cut(root, results)
        test_report(root, results)
        test_denied_output(root)
        test_publication(root)
        test_ui(root, results)
        archived = test_jobs(root, results)
        test_cli(root, archived)
        test_cli_output_encoding(root, archived)
        test_batch_cli(root, archived)
    print(f"Runtime {time.perf_counter()-start:.2f} s")
    print("ALL OK")
