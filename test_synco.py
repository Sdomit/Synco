# SPDX-License-Identifier: GPL-3.0-or-later
import os
import json
import subprocess
import sys
import shutil
import tempfile
import threading
import time
import wave
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QFontInfo, QDragEnterEvent, QDropEvent, QPalette, QWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QLineEdit, QMenu, QMessageBox, QPushButton

import synco_core
import synco_cache
import synco_tools
from synco_app import (THEME, NO_POSITION, Cancelled, ClipModel, ClipRow, ExportDialog, SyncoApp,
                       configure, key_for, present_screen, wedding_demo)
from synco_playback import Mixer, active_tracks, clip_at, frame_timecode, grid_size
from synco_core import (FFMPEG, _pathurl, _place_components, _snap_rate, export_xmeml, find_offset,
                        load_audio, probe, require_ffmpeg, sync)


def speech(rng, seconds, sr):
    samples = np.zeros(seconds * sr, dtype=np.float32)
    pos = sr // 10
    while pos < len(samples):
        size = min(len(samples) - pos, int(rng.uniform(0.2, 1.5) * sr))
        n = 1 << (size - 1).bit_length()
        freq = np.fft.rfftfreq(n, 1 / sr)
        spectrum = np.fft.rfft(rng.standard_normal(n))
        spectrum *= (freq > rng.uniform(100, 400)) & (freq < rng.uniform(1600, 3300))
        burst = np.fft.irfft(spectrum, n)[:size] * np.hanning(size)
        samples[pos:pos + size] = 0.18 * 10 ** (rng.uniform(-12, 6) / 20) * burst
        pos += size + int(rng.uniform(0.05, 0.8) * sr)
    return samples


def mic(rng, signal):
    filtered = np.convolve(signal, [0.65, 0.25, 0.1], mode="same") * 0.4
    noise = rng.normal(0, np.sqrt(np.mean(filtered ** 2)), len(filtered))
    return (filtered + noise).astype(np.float32)


def test_offsets():
    rng = np.random.default_rng(147)
    sr = 8000
    long = speech(rng, 120, sr)
    start = round(37.250 * sr)
    short = mic(rng, long[start:start + 5 * sr])
    for a, b, expected in ((long, short, 37.250), (short, long, -37.250)):
        offset, confidence = find_offset(a, b, sr)
        assert abs(offset - expected) < 0.002 and confidence > 8, (offset, confidence)

    signal = speech(rng, 420, sr)
    camera = signal[100 * sr:340 * sr].copy()
    camera[120 * sr:] = rng.normal(0, 0.0002, 120 * sr)
    offset, score = find_offset(signal, camera, sr)
    assert abs(offset - 100) < 0.002 and score >= 8, (offset, score)
    camera[120 * sr:] = signal[30 * sr:150 * sr]
    assert find_offset(signal, camera, sr)[1] == 0
    fragment = np.zeros(8 * sr, dtype=np.float32)
    fragment[:sr] = long[-sr:]
    assert find_offset(long, fragment, sr)[1] == 0
    short = long[31 * sr:34 * sr] + 0.14
    before = short.copy()
    offset, score = find_offset(long, short, sr)
    assert score > 0 and abs(offset - 31) < 0.002
    assert np.array_equal(short, before)
    assert find_offset(np.tile(long, 2), short, sr)[1] == 0


def wav(path, samples, sr, stereo=False):
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setparams((2 if stereo else 1, 2, sr, 0, "NONE", "not compressed"))
        out.writeframes(np.repeat(pcm, 2).tobytes() if stereo else pcm.tobytes())


def movie(folder, name, samples, sr):
    source = folder / "input.wav"
    wav(source, samples, sr)
    path = folder / name
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=128x72:rate=25", "-i", source, "-c:v", "mpeg4",
                    "-q:v", "6", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    "-t", str(len(samples) / sr), "-timecode", "01:02:03:04", path], check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    source.unlink()
    return path


def test_media():
    require_ffmpeg()
    rng = np.random.default_rng(831)
    sr = 48000
    with tempfile.TemporaryDirectory(prefix="synco test ") as temp:
        root = Path(temp)
        for name in ("zoom", "camA", "camB"):
            (root / name).mkdir()
        zoom = root / "zoom" / "recorder.wav"
        signal = speech(rng, 90, sr)
        wav(zoom, signal, sr, stereo=True)
        cams = []
        for folder, start in (("camA", 10), ("camB", 42.5)):
            pos = round(start * sr)
            cams.append(movie(root / folder, folder + ".mp4",
                              mic(rng, signal[pos:pos + 20 * sr]), sr))
        noise = movie(root / "camA", "unrelated.mp4", rng.normal(0, 0.08, 20 * sr), sr)
        bad = root / "broken.mp4"
        bad.write_bytes(b"not a movie")
        paths = [cams[0], zoom, noise, cams[1], bad]
        updates = []
        results = sync(paths, progress=lambda *args: updates.append(args), place_unmatched=False)
        for r in results[:4]:
            assert r["envelope"].dtype == np.float16
            assert r["envelope"].min() >= 0 and r["envelope"].max() == 1
        peaks = np.abs(load_audio(zoom)).reshape(-1, 400).max(axis=1)
        assert len(peaks) == 90 * 20
        np.testing.assert_array_equal(results[1]["envelope"], (peaks / peaks.max()).astype(np.float16))
        assert updates and updates[-1][0] == updates[-1][1]
        assert [r["path"] for r in results] == list(map(str, paths))
        assert [r["reference"] for r in results] == [False, True, False, False, False]
        assert results[4]["start"] is None and results[4]["error"]
        assert results[1]["start"] == 0.0 and results[1]["info"]["channels"] == 2
        for r, expected in ((results[0], 10), (results[3], 42.5)):
            assert abs(r["start"] - results[1]["start"] - expected) < 1 / 25, r
            assert r["info"]["fps"] == 25 and r["confidence"] >= 8
        assert results[2]["start"] is None, results[2]
        check_mixer(results)
        with gui() as window:
            window.sync_finished(results)
            tile = next(iter(window.viewer.tiles.values()))
            for frame in (17, 10):
                window.seek(tile.track["clips"][0]["start"] / 25 + frame / 25)
                deadline = time.monotonic() + 3
                while tile.video.videoSink().videoFrame().startTime() != frame * 40000 and time.monotonic() < deadline:
                    QApplication.processEvents()
                    time.sleep(.005)
                assert tile.video.videoSink().videoFrame().startTime() == frame * 40000

        out = root / "timeline.xml"
        export_xmeml(results, out, 25)
        xml = ET.parse(out)
        assert xml.getroot().attrib == {"version": "5"}
        items = xml.findall(".//clipitem")
        expected = {cams[0].name: 250, cams[1].name: round(42.5 * 25), zoom.name: 0}
        for item in items:
            name = item.findtext("name")
            # 42.5 s lies exactly halfway between two 25 fps frames.
            assert abs(int(item.findtext("start")) - expected[name]) <= (name == cams[1].name)
            r = next(r for r in results if Path(r["path"]).name == name)
            assert int(item.findtext("start")) == round(r["start"] * 25)
            peers = {p.get("id") for p in items if p.findtext("name") == name}
            assert {link.text for link in item.findall("link/linkclipref")} == peers
        assert len(items) == 6
        assert len(xml.findall(".//sequence/media/video/track")) == 2
        assert len(xml.findall(".//sequence/media/audio/track")) == 4
        assert xml.findtext("sequence/timecode/string") == "00:00:00:00"
        assert xml.findtext("sequence/timecode/displayformat") == "NDF"
        assert xml.findtext("sequence/media/audio/numOutputChannels") == "2"
        group = xml.find("sequence/media/audio/outputs/group")
        assert group.findtext("numchannels") == "2"
        assert [c.text for c in group.findall("channel/index")] == ["1", "2"]
        for track in xml.findall("sequence/media/audio/track"):
            assert track.findtext("outputchannelindex") == track.findtext("clipitem/sourcetrack/trackindex")
        for item in xml.findall("sequence/media/video/track/clipitem"):
            assert item.findtext("sourcetrack/mediatype") == "video"
            assert item.findtext("sourcetrack/trackindex") == "1"
            assert item.findtext("file/timecode/string") == "01:02:03:04"
            assert item.findtext("file/timecode/frame") == str(3723 * 25 + 4)
        zoom_channels = [i.findtext("sourcetrack/trackindex") for i in items
                         if i.findtext("name") == zoom.name]
        assert zoom_channels == ["1", "2"]
        files = xml.findall(".//file")
        definitions = [f for f in files if f.find("pathurl") is not None]
        assert len(definitions) == 3
        assert {f.get("id") for f in definitions} == {f.get("id") for f in files}
        assert all(f.findtext("pathurl").startswith("file://localhost/") and
                   "%20" in f.findtext("pathurl") for f in definitions)

        first = dict(results[0], start=0)
        second = dict(first, path=str(cams[0].with_name("next.mp4")), start=19.96)
        first["info"] = dict(first["info"], fps=30000 / 1001, timecode="01:00:00;00")
        export_xmeml([first, second], out, 25)
        xml = ET.parse(out)
        tc = xml.find(".//file/timecode")
        assert tc.findtext("displayformat") == "DF" and tc.findtext("frame") == "107892"
        tracks = xml.findall("sequence/media/*/track")
        assert len(tracks) == 2
        for track in tracks:
            prev, following = track.findall("clipitem")
            assert prev.findtext("end") == prev.findtext("out") == following.findtext("start") == "499"
            assert all(link.text == "2" for link in following.findall("link/clipindex"))

        camera = root / "camA"
        card1, card2 = (camera / "DCIM" / name for name in ("100", "101"))
        for card in (card1, card2):
            card.mkdir(parents=True)
        cams[0].rename(card1 / cams[0].name)
        next_clip = movie(card2, "next.mp4", signal[60 * sr:66 * sr], sr)
        subprocess.run([sys.executable, Path(__file__).with_name("synco_core.py"), "-o", out,
                        "--force", "--no-place-unmatched", camera, root / "camB", zoom], check=True, capture_output=True)
        xml = ET.parse(out)
        tracks = xml.findall("sequence/media/video/track")
        assert len(tracks) == 2
        assert [item.text for item in tracks[0].findall("clipitem/name")] == [cams[0].name, next_clip.name]
        assert tracks[1].findtext("clipitem/name") == cams[1].name
        assert xml.findtext("sequence/media/audio/track/clipitem/name") == zoom.name


def test_drift():
    rng = np.random.default_rng(402)
    sr = 8000
    reference = speech(rng, 1800, sr)
    start = 523
    excerpt = reference[start * sr:(start + 601) * sr]
    clip = np.interp(np.arange(600 * sr) * 1.000030, np.arange(len(excerpt)), excerpt)
    with tempfile.TemporaryDirectory() as temp:
        zoom, camera = (Path(temp) / name for name in ("zoom.wav", "cam.wav"))
        wav(zoom, reference, sr)
        wav(camera, mic(rng, clip), sr)
        del reference, clip, excerpt
        ref, cam = sync([zoom, camera])
        assert ref["component"] == cam["component"]
        assert abs(cam["start"] - ref["start"] - start) < 0.020, cam
        assert abs(cam["drift_ppm"] - 30) < 10 and ref["drift_ppm"] is None


def check_mixer(results):
    tracks = synco_core.build_tracks(results, 25)
    a, b, cam, _ = [t for t in tracks if t["kind"] == "audio"]
    mixer = Mixer(tracks, 25, solo=[a["id"]])
    try:
        assert mixer.gain_mask() == {a["id"]}
        pcm = mixer.render(1, 48000)
        assert pcm.shape == (48000, 2) and pcm.dtype == np.int16
        assert pcm[:, 0].any() and not pcm[:, 1].any()
        proc = mixer.streams[a["id"]][1]
        mixer.render(2, 960)
        assert mixer.streams[a["id"]][1] is proc
        repeated = mixer.render(1, 48000)
        assert mixer.streams[a["id"]][1] is not proc and np.array_equal(repeated, pcm)
        mixer.muted.add(a["id"])
        assert not mixer.gain_mask() and not mixer.render(1, 960).any() and not mixer.streams
        mixer.solo = {b["id"]}
        right = mixer.render(1, 48000)
        assert np.array_equal(right[:, 1], pcm[:, 0]) and not right[:, 0].any()
        mixer.solo = {cam["id"]}
        mono = mixer.render(11, 48000)
        assert mono.any() and np.array_equal(mono[:, 0], mono[:, 1])
        first = dict(a["clips"][0], start=0, end=25, **{"in": 25})
        second = dict(first, start=25, end=50, **{"in": 75})
        mixer.tracks = [dict(a, clips=[first, second])]
        mixer.solo.clear()
        mixer.muted.clear()
        parts = mixer.render(.98, 1920)
        assert mixer.streams[a["id"]][0] is second
        assert np.array_equal(parts[:960], pcm[-960:])
        assert np.array_equal(parts[960:], mixer.render(1, 960))
    finally:
        mixer.close()


def test_components():
    rng = np.random.default_rng(217)
    sr = 8000
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths = []
        for index, duration, start in ((1, 45, 8), (2, 38, 12)):
            samples = speech(rng, duration, sr)
            zoom = root / f"ZOOM{3 - index:04}.wav"
            wav(zoom, samples, sr)
            os.utime(zoom, (1000 - index, 1000 - index))
            cam = movie(root, f"camera{index}.mp4", mic(rng, samples[start * sr:(start + 6) * sr]), sr)
            paths.extend((cam, zoom))
        c2, z2, c1, z1 = sync(paths[2:] + paths[:2])
        assert c1["component"] == z1["component"] == 0
        assert c2["component"] == z2["component"] == 1
        assert z1["start"] == 0 and z2["start"] == z1["info"]["duration"] + 10
        for cam, zoom, expected in ((c1, z1, 8), (c2, z2, 12)):
            assert abs(cam["start"] - zoom["start"] - expected) < 0.020, cam

        loop = speech(rng, 8, sr)
        zoom, cam = root / "loop.wav", root / "repeat.wav"
        wav(zoom, np.tile(loop, 7), sr)
        wav(cam, mic(rng, np.tile(loop, 2)), sr)
        _, repeat = sync([zoom, cam])
        assert repeat["start"] is None and repeat["ambiguous"], repeat


def test_recorder_clock_placement():
    sr = 48000
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        zoom, camera, other = (root / name for name in ("zoom", "camera", "other"))
        for folder in (zoom, camera, other):
            folder.mkdir()
        source = root / "source.wav"

        def make(*args):
            subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", *args], check=True)

        make("-f", "lavfi", "-i", f"anoisesrc=r={sr}:d=40:seed=217",
             "-af", "highpass=f=150,lowpass=f=3200,tremolo=f=3.7:d=0.9,tremolo=f=0.7:d=0.9", source)
        cams = []
        for start in (2, 28):
            path = camera / f"camera{start}.mov"
            make("-f", "lavfi", "-i", "color=size=64x48:rate=25", "-ss", str(start), "-i", source,
                 "-t", "10", "-c:v", "mpeg4", "-c:a", "pcm_s16le", path)
            cams.append(path)

        def check(times, folder, separation, clock):
            recordings = []
            for n, (parent, tod) in enumerate(zip((zoom, folder), times)):
                path = parent / f"ZOOM{n + 1:04}.WAV"
                make("-ss", str(n * 25), "-i", source, "-t", "15", "-write_bext", "1",
                     "-metadata", f"time_reference={tod * sr}", path)
                os.utime(path, (100000 + n, 100000 + n))
                recordings.append(path)
            second, b, first, a = sync([recordings[1], cams[1], recordings[0], cams[0]])
            assert first["component"] == a["component"] == 0
            assert second["component"] == b["component"] == 1
            assert not first.get("clock") and not a.get("clock")
            assert second.get("clock", False) == b.get("clock", False) == clock
            for result, expected in ((first, 0), (a, 2), (second, separation), (b, separation + 3)):
                assert abs(result["start"] - expected) < 1 / 25, result

        check((36000, 36025), zoom, 25, True)
        check((36000, 36025), other, 25, False)
        check((86390, 5), zoom, 15, True)
        check((36000, 36010), zoom, 25, False)


def test_recorder_blocks():
    results, components = [], []
    for number, (group, tod, offset) in enumerate((
            ("solo", None, 0), ("late", 600, 0), ("early", 135, 5),
            ("late", 625, 3), ("early", 100, 0))):
        camera, recorder = len(results), len(results) + 1
        results.append(dict(group="camera", info=dict(has_video=True, duration=20)))
        results.append(dict(path=f"{number}.wav", group=group, info=dict(
            has_video=False, duration=12, sample_rate=48000,
            time_reference=None if tod is None else tod * 48000)))
        components.append((number, camera, {camera: 0, recorder: offset}))
    with patch("synco_core._mtime", return_value=0):
        _place_components(components, results)
    assert [r["start"] for r in results[::2]] == [112, 60, 30, 82, 0]
    assert [r.get("clock") for r in results[1::2]] == [None, False, True, True, False]


def test_batch():
    sr = 8000
    reference = speech(np.random.default_rng(83), 24, sr)
    paths = ["zoom.wav", "camA/a.mp4", "camB/b.mp4", "camC/c.mp4", "bad.wav"]
    audio = [reference] + [reference[start * sr:(start + 6) * sr] for start in (1, 9, 16)]

    def info(path):
        return dict(has_audio=True, has_video=path.endswith(".mp4"),
                    duration=24 if path == paths[0] else 6)

    def decode(path, sr, info):
        if path == paths[-1]:
            raise RuntimeError("decode failed")
        return audio[paths.index(path)]

    with (patch("synco_core.probe", side_effect=info),
          patch("synco_core.load_audio", side_effect=decode)):
        updates = []
        results = sync(paths, progress=lambda *args: updates.append(args))
    matches = [message for _, _, message in updates if message.startswith("Matching ")]
    fractions = [done / total for done, total, _ in updates]
    assert fractions == sorted(fractions)
    assert matches == [f"Matching {Path(path).name} ({i} of 3)" for i, path in enumerate(paths[1:4], 1)]
    assert [done for done, _, message in updates if message.startswith("Matching ")] == [5, 6, 7]
    assert updates[-1] == (8, 8, "Finished")

    class StopMatching(Exception):
        pass

    def stop(done, total, message):
        if message.startswith("Matching "):
            raise StopMatching(message)

    with (patch("synco_core.probe", side_effect=info),
          patch("synco_core.load_audio", side_effect=decode)):
        try:
            sync(paths[:4], progress=stop)
        except StopMatching as exc:
            assert "a.mp4" in str(exc)
        else:
            assert False, "matching swallowed the progress exception"
    assert [round(r["start"]) for r in results[:-1]] == [0, 1, 9, 16]
    assert all(r['component'] == 0 for r in results[:-1])
    assert results[-1]["start"] is None and results[-1]["error"] == "decode failed"

    with (patch("synco_core.probe", side_effect=info),
          patch("synco_core.load_audio", side_effect=lambda path, sr, info:
                audio[next(i for i, p in enumerate(paths) if Path(p).name == path)])):
        separate = sync([Path(path).name for path in paths[1:4]])
    assert all(r["start"] is None and "component" not in r for r in separate)


SR = 8000


def mock_sync(tracks):
    def info(path):
        return dict(has_audio=True, has_video=path.endswith(".mp4"), duration=len(tracks[path]) / SR)

    with (patch("synco_core.probe", side_effect=info),
          patch("synco_core.load_audio", side_effect=lambda path, sr, info: tracks[path])):
        return sync(tracks)


def test_single_camera():
    rng = np.random.default_rng(925)
    signal = speech(rng, 30, SR)
    starts = (5, 0, 10)
    tracks = {f"flat/{i}.mp4": mic(rng, signal[start * SR:(start + 18) * SR])
              for i, start in enumerate(starts)}
    results = mock_sync(tracks)
    assert all(r["group"] == "flat" for r in results)
    assert all(r["reference"] or r["confidence"] > 0 for r in results)
    assert all(abs(r["start"] - start) < 1 / 25 for r, start in zip(results, starts))


def test_track_layout():
    a = dict(has_video=True, has_audio=True, duration=10, fps=59.94, sample_rate=48000,
             channels=1, width=1920, height=1080)
    clips = [dict(group="A", path="100/a.mov", start=3, info=a),
             dict(group="B", path="b.mov", start=0, info=dict(a, width=3840, height=2160)),
             dict(group="A", path="101/a2.mov", start=12.96, info=dict(a, channels=2)),
             dict(group="Z", path="zoom.wav", start=1, info=dict(a, has_video=False, channels=2))]
    with tempfile.TemporaryDirectory() as temp:
        out = Path(temp) / "timeline.xml"
        export_xmeml(clips, out, 59.94)
        media = ET.parse(out).find("sequence/media")
        video = media.findall("video/track")
        audio = media.findall("audio/track")
        assert len(video) == 2 and len(audio) == 5
        for track in (video[0], audio[2]):
            first, second = track.findall("clipitem")
            assert first.findtext("name") == "a.mov" and second.findtext("name") == "a2.mov"
            assert first.findtext("end") == second.findtext("start")
            assert int(first.findtext("out")) == int(first.findtext("end")) - int(first.findtext("start"))
        assert video[1].findtext("clipitem/name") == "b.mov"
        assert [t.findtext("clipitem/name") for t in audio] == ["zoom.wav", "zoom.wav", "a.mov", "a2.mov", "b.mov"]
        assert audio[3].findtext("clipitem/sourcetrack/trackindex") == "2"
        size = media.find("video/format/samplecharacteristics")
        assert (size.findtext("width"), size.findtext("height")) == ("1920", "1080")


@contextmanager
def gui():
    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as temp:
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, temp)
        settings = QSettings(QSettings.IniFormat, QSettings.UserScope, "SyncoQtTests", "Synco")
        configure(app, settings)
        window = SyncoApp(settings, restore=False)
        window.show()
        app.processEvents()
        try:
            with patch.dict(os.environ, LOCALAPPDATA=temp):
                yield window
        finally:
            window.exported = True
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
                window.close()
            window.deleteLater()
            app.sendPostedEvents(None, QEvent.DeferredDelete)


def test_theme():
    with gui() as w:
        app = QApplication.instance()
        hints = app.styleHints()
        assert w.theme_actions["system"].isChecked()
        w.sync_finished(wedding_demo())

        def choose_light(dialog):
            combo = dialog.findChild(QComboBox)
            assert combo.currentText() == "System"
            combo.setCurrentText("Light")
            return QDialog.Accepted

        with patch.object(QDialog, "exec", choose_light):
            w.preferences_action.trigger()

        def check(mode, resolved):
            app.processEvents()
            assert w.theme_actions[mode].isChecked()
            stored = QSettings(w.settings.fileName(), QSettings.IniFormat)
            assert stored.value("theme") == mode
            target = "dark" if resolved == "light" else "light"
            assert w.theme_button.toolTip() == f"Switch to {target} mode"
            assert not w.grab().isNull()
            return app.styleSheet(), app.palette().color(QPalette.Window)

        light_css, light_window = check("light", "light")
        w.theme_button.click()
        dark_css, dark_window = check("dark", "dark")
        assert light_css != dark_css and light_window != dark_window
        w.theme_actions["system"].trigger()
        check("system", "light" if hints.colorScheme() == Qt.ColorScheme.Light else "dark")
        for scheme, look, window in ((Qt.ColorScheme.Light, "light", light_window),
                                     (Qt.ColorScheme.Unknown, "dark", dark_window)):
            hints.colorSchemeChanged.emit(scheme)
            assert check("system", look)[1] == window
        w.theme_button.click()
        assert check("light", "light")[1] == light_window
        hints.colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        assert app.palette().color(QPalette.Window) == light_window


def wait_worker(window, timeout=5):
    deadline = time.monotonic() + timeout
    while window.busy and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.005)
    assert not window.busy


def test_gui_groups():
    with gui() as window, tempfile.TemporaryDirectory() as temp:
        assert window.placeholder.isVisible() and not window.export_button.isEnabled()
        folder = Path(temp) / "A" / "CLIP"
        card = folder / "card"
        card.mkdir(parents=True)
        clip = card / "clip.mp4"
        clip.touch()
        loose = Path(temp) / "B" / "CLIP" / "loose.mp4"
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in (folder, loose)])
        pos = QPoint(100, 100)
        enter = QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(window, enter)
        assert enter.isAccepted() and window.drop_border.isVisible()
        drop = QDropEvent(QPointF(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        with patch("synco_core.probe", side_effect=lambda p: dict(path=p, has_video=True, has_audio=False, duration=6)):
            QApplication.sendEvent(window, drop)
            wait_worker(window)
            assert not window.drop_border.isVisible() and not window.placeholder.isVisible()
            window.add_media([folder, loose])
            wait_worker(window)
            window.sync_button.click()
            wait_worker(window)
        assert [r["group"] for r in window.results] == [str(folder), str(loose.parent)]
        assert [r.values[1] for r in window.model.rows] == [os.path.join(c, "CLIP") for c in ("A", "B")]
        assert window.status.text() == NO_POSITION and not window.export_button.isEnabled()
        assert window.fps.currentText() == "Auto (25)"
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Ok) as ask:
            window.clear()
            ask.assert_called_once()
        assert window.placeholder.isVisible()
        broken = folder / "broken.mp4"
        with patch("synco_core.probe", side_effect=RuntimeError(f"ffprobe failed\n{broken}: invalid media")):
            window.add_media([broken])
            wait_worker(window)
        assert window.status.text() == "broken.mp4: invalid media"
        assert window.model.rows[0].values[7] == "unreadable: invalid media"


def test_gui_feedback():
    with gui() as window, tempfile.TemporaryDirectory() as temp:
        results = []
        for i in range(17):
            group = str(Path(temp) / "camera")
            path = str(Path(group) / f"clip{i:02}.mov")
            info = dict(path=path, group=group, has_video=i != 0, has_audio=i != 5, duration=12.5,
                        fps=(None, 29.97, 25, 25, 50)[i] if i < 5 else 60, channels=1, sample_rate=48000)
            r = dict(info=info, path=path, group=group, start=None)
            if i < 5:
                r.update(start=(0, 12, 2, 100, 20)[i], component=int(i > 2), reference=i == 0,
                         confidence=(None, 57, 9.2, 100, 21)[i])
            elif i == 6:
                r.update(info={}, error="ffprobe failed\ninvalid data")
            elif i == 7:
                r["ambiguous"] = True
            results.append(r)
        mixed = [dict(r, clock=r["component"] == 1) if i < 4 else r for i, r in enumerate(results)]
        mixed[4] = dict(mixed[4], component=2)
        window.sync_finished(mixed)
        assert "2 placed by the recorder clock (real time gaps), 1 laid end to end" in window.status.text()
        window.sync_finished(results)
        assert window.status.text() == ("Synced 5 of 17 clips in 2 separate groups "
                                        "(groups are laid end to end, not in sync with each other)")
        assert window.fps.currentText() == "Auto (25)" and window.export_button.isEnabled()
        model = window.model
        assert model.rowCount() == 17 and model.columnCount() == 9

        def column(col, count):
            return [model.index(i, col).data() for i in range(count)]

        assert column(6, 6) == ["1", "1", "1", "2", "2", ""]
        assert column(5, 3) == ["reference", "good 57", "weak 9.2"]
        assert column(7, 9)[4:] == ["synced", "no audio track", "unreadable: invalid data",
                                     "matches more than one place", "no match found"]
        assert [model.index(i, 0).data(Qt.ForegroundRole).name() for i in (1, 2, 5, 6)] == [
            THEME[key] for key in ("text", "amber", "red", "red")]
        assert all(model.index(i, 7).data(Qt.DecorationRole) for i in range(17))
        for col, order in ((4, [0, 2, 1, 4, 3]), (5, [2, 4, 1, 3])):
            for direction in (Qt.AscendingOrder, Qt.DescendingOrder):
                window.table.sortByColumn(col, direction)
                ids = [window.proxy.mapToSource(window.proxy.index(i, 0)).row() for i in range(17)]
                assert [i for i in ids if i in order] == (order if direction == Qt.AscendingOrder else order[::-1])
        ready, raised = threading.Event(), threading.Event()

        def interrupted(paths, progress, groups, **options):
            assert ready.wait(5)
            try:
                progress(1, 2, "Matching")
            except Cancelled:
                raised.set()
                raise

        with (patch("synco_core.sync", side_effect=interrupted),
              patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel) as ask):
            window.sync_button.click()
            assert window.cancel_button.isVisible() and not window.export_button.isEnabled()
            assert not window.close() and "in progress" in ask.call_args.args[2]
            window.cancel_button.click()
            ready.set()
            wait_worker(window)
            assert raised.is_set() and window.status.text() == "Sync cancelled"
            assert window.results is results and window.export_button.isEnabled()
            window.clear()
            window.media_added(([(key_for("extra.mov"), {})], []))
            assert not window.close() and ask.call_count == 4 and window.results is results

        path = str(Path(temp) / "cut.xml")
        window.sequence.setText("Cut:1?")

        def show_export(box):
            assert "Exported 5 clips on" in box.text() and "12 skipped" in box.text()
            assert "Premiere: File > Import" in box.text() and "Resolve: File > Import > Timeline" in box.text()
            next(b for b in box.buttons() if b.text() == "Show in Explorer").click()

        def choose(dialog):
            dialog.browse()
            return QDialog.Accepted

        with (patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok) as warn,
              patch.object(ExportDialog, "exec", choose),
              patch.object(QFileDialog, "getSaveFileName", return_value=(path, "")) as save,
              patch.object(QMessageBox, "exec", show_export),
              patch.object(window, "reveal") as reveal):
            window.export()
            wait_worker(window)
            lines = warn.call_args.args[2].splitlines()
            assert lines[0].startswith("12 of 17 clips")
            assert lines[1:11] == [Path(r["path"]).name for r in results[5:15]]
            assert lines[11:] == ["... and 2 more", "Clips are 25, 29.97 and 50 fps; the sequence will be 25 fps"]
            assert Path(save.call_args.args[2]).name == "Cut_1_.xml"
            assert ET.parse(path).findtext("sequence/rate/timebase") == "25"
            reveal.assert_called_once_with(path)
            assert window.exported and window.confirm_discard(closing=True)
        window.select_key(key_for(results[1]["path"]))
        window.remove_selected()
        assert window.results == results[:1] + results[2:] and window.export_button.isEnabled()
        window.fps.setCurrentText("30")
        with (patch.object(ExportDialog, "exec", return_value=QDialog.Accepted),
              patch.object(QMessageBox, "warning", return_value=QMessageBox.Cancel) as warn):
            window.export()
            assert "the sequence will be 30 fps" in warn.call_args.args[2]
        for i in (0, 2, 3, 4):
            window.select_key(key_for(results[i]["path"]))
            window.remove_selected()
        assert not window.export_button.isEnabled()
        with patch.object(QFileDialog, "getSaveFileName") as save:
            window.export()
            assert not save.called and window.status.text() == NO_POSITION


def test_gui_timeline():
    with gui() as window:
        results = wedding_demo()
        extra = dict(results[2], path=os.path.abspath("overlap.mov"), start=6)
        window.sync_finished([*results, extra])
        assert "2 groups placed by the recorder clock (real time gaps)" in window.status.text()
        QApplication.processEvents()
        timeline = window.timeline
        plan = synco_core.build_tracks([*results, extra], 25)
        assert list(timeline.headers) == [t["id"] for t in plan]
        assert timeline.lanes == [(t["name"], t["kind"]) for t in plan] + [("Not synced", "missing")]
        keys = [key_for(r["path"]) for r in results]
        bars = timeline.bars
        assert len(bars) == 14 and bars[key_for(extra["path"])].lane != bars[keys[2]].lane
        assert [bars[k].color for k in (keys[0], keys[2], keys[8], keys[-2], keys[-1])] == ["navy", "blue", "amber", "gray", "red"]
        assert timeline.components == [(0, 140, 0, False), (164, 272, 1, True)]
        assert bars[keys[-1]].width == 20 and bars[keys[-2]].lane == bars[keys[-1]].lane
        window.search.setText("cama")
        assert window.proxy.rowCount() == 7
        window.search.setText("Rings")
        assert window.proxy.rowCount() == 1
        rect = timeline.bar_rect(bars[keys[2]])
        QTest.mouseClick(timeline.viewport(), Qt.LeftButton, pos=rect.center().toPoint())
        assert window.selected_keys() == {keys[2]} and timeline.selected == {keys[2]}
        original = timeline.pps
        anchor = rect.center().x()
        timeline.set_zoom(12, anchor)
        assert timeline.pps == 2 * original
        assert abs(timeline.bar_rect(timeline.bars[keys[2]]).center().x() - anchor) <= 2
        window.slider.setValue(24)
        assert timeline.pps > 2 * original
        timeline.fit()
        assert timeline.pps == original and window.slider.value() == 0
        timeline.viewport().grab()
        assert keys[0] in timeline.waves
        window.resize(1000, 640)
        window.splitter.setSizes([420, 130])
        QApplication.processEvents()
        assert window.sync_button.isVisible() and window.export_button.isVisible()
        bar = window.statusBar().height()
        window.status.setText("Decoding A001_Arrival.mov (17 of 24)  ·  Elapsed 1s  ·  ETA 18s")
        QApplication.processEvents()
        assert window.statusBar().height() == bar
        window.status.setText("word " * 120)
        for _ in range(3):
            QApplication.processEvents()
        assert window.statusBar().height() > bar
        assert all(widget.fontMetrics().inFont("S") for widget in (window.table, window.status))
        assert QFontInfo(window.table.font()).family().startswith("Segoe UI")
        assert window.table.columnWidth(7) >= 120 and window.table.horizontalHeader().visualIndex(7) == 1
        window.select_key(keys[-1])
        assert timeline.verticalScrollBar().value() > 0
        for size in (16, 24, 32, 48, 64, 256):
            assert QSize(size, size) in QApplication.windowIcon().availableSizes()


def test_status_shapes():
    model = ClipModel()
    states = (("navy", ""), ("blue", ""), ("blue", "manual"), ("amber", ""), ("red", ""), ("muted", ""))
    model.rows = [ClipRow(str(i), ("",) * 5 + (score, "", "", ""), (), color, {}, {}) for i, (color, score) in enumerate(states)]
    masks = set()
    for row in range(len(states)):
        image = model.data(model.index(row, 7), Qt.DecorationRole).pixmap(20, 20).toImage()
        masks.add(tuple(image.pixelColor(x, y).alpha() > 128 for y in range(image.height()) for x in range(image.width())))
    assert len(masks) == len(states)


def test_batch_dialog():
    opened = []
    with gui() as window, tempfile.TemporaryDirectory() as temp, \
            patch.object(QFileDialog, "getExistingDirectory", return_value=temp), \
            patch.object(QDialog, "exec", lambda dialog: opened.append(
                [b.objectName() for b in dialog.findChildren(QPushButton) if b.text() == "Run batch"])):
        window.batch()
    assert opened == [["primary"]]


def test_presentation():
    class Screen:
        def __init__(self, name, width, height):
            self.name = lambda: name
            self.size = lambda: QSize(width, height)

    main = Screen("Main", 1920, 1080)
    side = Screen("Side", 1080, 1920)
    wide = Screen("Wide", 2560, 1440)
    assert present_screen([main], main, "") is main
    assert present_screen([side, main], main, "") is side
    assert present_screen([main, side, wide], main, "") is wide
    assert present_screen([main, side, wide], main, "Side") is side
    assert present_screen([main, side], main, "Main") is main
    assert present_screen([main, side, wide], main, "Missing") is wide

    with gui() as w:
        viewer = w.viewer
        panel = viewer.parentWidget()
        layout = panel.layout()
        slot = layout.indexOf(viewer)
        assert not w.present_button.isEnabled() and not w.present_action.isEnabled()
        w.toggle_presentation()
        assert w.presentation is None and viewer.parentWidget() is panel
        w.sync_finished(wedding_demo()[:-2])
        assert w.present_button.isEnabled() and w.present_action.isEnabled()
        tile = next(iter(viewer.tiles.values()))
        player = tile.player
        margins, spacing = viewer.grid.contentsMargins(), viewer.grid.spacing()
        edge = tile.layout().contentsMargins()
        header = layout.itemAt(0).widget().height()
        w.seek(1)
        frame = w.frame
        with patch.object(w.audio, "start", return_value=True):
            w.play()
            w.present_button.click()
            window = w.presentation
            QApplication.processEvents()
            assert window.isFullScreen() and viewer.parentWidget() is window
            assert layout.itemAt(slot).widget() is w.present_placeholder and w.present_placeholder.isVisible()
            assert layout.itemAt(0).widget().height() == header
            assert viewer.tiles[tile.track["id"]] is tile and tile.player is player
            assert viewer.grid.contentsMargins().isNull() and viewer.grid.spacing() == 0
            assert tile.layout().contentsMargins().isNull() and tile.label.isHidden()
            assert w.playing and w.frame == frame
            window.close()
            QApplication.processEvents()
            assert w.playing and w.frame == frame
            assert w.presentation is None and layout.itemAt(slot).widget() is viewer
            assert viewer.parentWidget() is panel and w.present_placeholder.isHidden()
            assert viewer.grid.contentsMargins() == margins and viewer.grid.spacing() == spacing
            assert tile.layout().contentsMargins() == edge and tile.label.isVisible()
            assert viewer.tiles[tile.track["id"]] is tile and tile.player is player
            w.pause()

        QTest.keyClick(w, Qt.Key_F11)
        window = w.presentation
        QApplication.processEvents()
        QTest.keyClick(window, Qt.Key_End)
        assert w.frame == w.end_frame
        QTest.keyClick(window, Qt.Key_Home)
        QTest.keyClick(window, Qt.Key_Right, Qt.ShiftModifier)
        assert w.frame == round(w.rate)
        QTest.keyClick(window, Qt.Key_M)
        QApplication.processEvents()
        assert len(viewer.tiles) == 2 and all(t.label.isVisible() for t in viewer.tiles.values())
        other = next(t for t in viewer.tiles.values() if t is not tile)
        assert other.layout().contentsMargins().isNull()
        other.stack.setCurrentWidget(other.video)
        QApplication.processEvents()
        surfaces = window.windowHandle().findChildren(QWindow)
        surface = next((s for s in surfaces if s.isVisible()), other.video)
        window.cursor_timer.timeout.emit()
        assert surface.cursor().shape() == Qt.BlankCursor
        QTest.mouseMove(surface, QPoint(10, 10))
        assert surface.cursor().shape() != Qt.BlankCursor
        QTest.mouseClick(surface, Qt.LeftButton)
        assert w.single.isChecked() and viewer.selected == other.track["id"]
        assert all(t.label.isHidden() for t in viewer.tiles.values())
        QTest.keyClick(window, Qt.Key_Escape)
        assert w.presentation is None and all(t.label.isVisible() for t in viewer.tiles.values())
        w.present_action.trigger()
        w.results = []
        w.refresh()
        assert w.presentation is None and viewer.parentWidget() is panel


def test_player_export():
    for fps, frame, expected in ((25, 25 * 3661 + 13, "01:01:01:13"),
                                 (29.97, 1798, "00:00:59:28"), (29.97, 1800, "00:01:00:00")):
        assert frame_timecode(frame, fps) == expected
    for count, shape in zip((1, 2, 4, 5, 9, 12), ((1, 1), (2, 1), (2, 2), (3, 2), (3, 3), (3, 3))):
        assert grid_size(count) == shape
    with gui() as window, tempfile.TemporaryDirectory() as temp:
        assert not window.transport.isEnabled() and not window.viewer.tiles
        results = wedding_demo()[:-2]
        window.sync_finished(results)
        tracks, timeline, grid = window.tracks, window.timeline, window.viewer
        a, b = tracks[:2]
        aid, bid = a["id"], b["id"]
        assert list(grid.tiles) == [aid]
        window.multi.click()
        assert list(grid.tiles) == [aid, bid]
        QTest.mouseClick(grid.tiles[bid].blank, Qt.LeftButton)
        assert window.single.isChecked() and list(grid.tiles) == [bid]
        window.multi.click()
        header = timeline.headers[aid]
        QTest.mouseDClick(header.name, Qt.LeftButton)
        with patch.object(window, "start_worker") as work:
            QTest.keyClicks(header.name, "Bride cam")
            QTest.keyClick(header.name, Qt.Key_Return)
            assert timeline.names[aid] == "Bride cam" and not work.called
        QTest.keyClick(header.name, Qt.Key_F2)
        QTest.keyClicks(header.name, "cancel")
        QTest.keyClick(header.name, Qt.Key_Escape)
        assert header.name.text() == "Bride cam"
        QTest.keyClick(header.name, Qt.Key_F2)
        header.name.clear()
        QTest.keyClick(header.name, Qt.Key_Return)
        assert header.name.text() == a["name"]
        QTest.keyClick(header.name, Qt.Key_F2)
        QTest.keyClicks(header.name, "Bride cam")
        QTest.keyClick(header.name, Qt.Key_Return)
        window.sync_finished(results)
        header = timeline.headers[aid]
        assert header.name.text() == "Bride cam" and grid.tiles[aid].label.text() == "Bride cam"
        window.seek(108)
        clip, local = clip_at(a, window.frame, 25)
        assert clip["result"] is results[4] and local == 18
        assert clip_at(b, window.frame, 25)[1] == 28
        assert clip_at(a, 40 * 25, 25)[0] is None
        assert clip_at(a, 44 * 25, 25) == (a["clips"][1], 0)
        timeline.setFocus()
        QTest.keyClick(timeline, Qt.Key_Right)
        assert window.frame == 2701
        QTest.keyClick(timeline, Qt.Key_Left, Qt.ShiftModifier)
        assert window.frame == 2676
        QTest.keyClick(timeline, Qt.Key_J)
        assert window.frame == 2551
        QTest.keyClick(timeline, Qt.Key_End)
        assert window.frame == window.end_frame
        QTest.keyClick(timeline, Qt.Key_Home)
        assert window.frame == 0
        x = timeline.gutter + round(12 * timeline.pps)
        QTest.mouseClick(timeline.viewport(), Qt.LeftButton, pos=QPoint(x, 10))
        assert abs(window.frame / 25 - 12) <= 1 / timeline.pps
        header.findChild(QPushButton, "solo").click()
        assert list(grid.tiles) == [aid]
        header.findChild(QPushButton, "mute").click()
        assert not grid.tiles
        header.findChild(QPushButton, "solo").click()
        assert list(grid.tiles) == [bid]
        audio = tracks[2]["id"]
        timeline.headers[audio].findChild(QPushButton, "solo").click()
        assert active_tracks(tracks, "video", timeline.muted, timeline.solo) == [b]
        assert Mixer(tracks, 25, timeline.muted, timeline.solo).gain_mask() == {audio}
        root = Path(temp)
        calls = []
        registry = dict(synco_core.EXPORTERS)
        title = next(iter(registry))
        def capture(*args, **kwargs):
            calls.append(kwargs)
            return export_xmeml(*args, **kwargs)

        def choose(dialog):
            assert list(dialog.formats) == list(registry) and not dialog.skip.isChecked()
            assert dialog.preview.item(0, 0).text() == "Bride cam"
            dialog.preview.item(1, 0).setText("Groom cam")
            assert timeline.headers[bid].name.text() == "Groom cam"
            dialog.skip.click()
            assert dialog.preview.rowCount() == len(tracks) - 1
            for check in dialog.formats.values():
                check.setChecked(True)
            dialog.path.setText(str(root / "wedding.xml"))
            return QDialog.Accepted

        with (patch.dict(synco_core.EXPORTERS, {title: (".xml", capture)}),
              patch.object(ExportDialog, "exec", choose),
              patch.object(QMessageBox, "exec", return_value=QMessageBox.Ok)):
            window.export()
            wait_worker(window)
        assert calls[0]["names"] == {aid: "Bride cam", bid: "Groom cam"} and calls[0]["skip"] == {aid}
        assert {p.suffix for p in root.iterdir()} == {ext for ext, _ in registry.values()}
        media = ET.parse(root / "wedding.xml").find("sequence/media")
        assert len(media.findall("video/track")) == 1 and len(media.findall("audio/track")) == len(tracks) - 2
        assert (root / "wedding_Groom cam.edl").exists() and not (root / "wedding_Bride cam.edl").exists()
        assert window.settings.value("exportFolder") == str(root)
        many = [dict(results[2], group=f"Camera {i}", path=f"camera{i}.mov") for i in range(12)]
        window.sync_finished(many)
        assert len(grid.tiles) == 9 and window.extra_cameras.text() == "+3"


def test_gui_drop_keys():
    with gui() as window:
        results = wedding_demo()
        window.sync_finished(results)
        window.table.setFocus()
        QTest.keyClick(window.table, Qt.Key_A, Qt.ControlModifier)
        assert len(window.selected_keys()) == len(results)
        with patch.object(window, "start_worker") as work:
            QTest.keyClick(window.table, Qt.Key_Return)
            work.assert_called_once()
            window.busy, window.cancellable = True, True
            window.update_controls()
            QTest.keyClick(window.table, Qt.Key_Return)
            QTest.keyClick(window.table, Qt.Key_Delete)
            assert work.call_count == 1 and len(window.clips) == len(results)
        window.busy = False
        window.update_controls()
        QTest.keyClick(window.table, Qt.Key_Delete)
        assert not window.clips and window.placeholder.isVisible()
        window.resize(1000, 698)
        window.splitter.setSizes([340, 250])
        QApplication.processEvents()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            window.close()
        other = SyncoApp(window.settings)
        other.show()
        QApplication.processEvents()
        assert other.size() == window.size() and other.splitter.sizes() == window.splitter.sizes()
        other.close()


def test_project_edits():
    with gui() as w, tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        original = root / "original"
        media = original / "audio"
        media.mkdir(parents=True)
        results = []
        for name, start in (("first", 2.0), ("second", None)):
            path = media / (name + ".wav")
            path.touch()
            info = dict(path=str(path), has_video=False, has_audio=True, duration=10, channels=1,
                        sample_rate=8000, fps=None)
            results.append(dict(info=info, path=str(path), group=str(media), start=start, confidence=None,
                                envelope=np.array([0, .25, 1], np.float16)))
        first, second = results
        w.sync_finished(results)
        w.fps.setCurrentText("25")
        t = w.timeline
        key, unsynced = (key_for(r["path"]) for r in results)
        w.select_key(key)
        w.timeline.setFocus()
        QTest.keyClick(t, Qt.Key_Right, Qt.AltModifier)
        assert first["start"] == 2 + 1 / 25
        QTest.keyClick(t, Qt.Key_Right, Qt.AltModifier | Qt.ShiftModifier)
        assert abs(first["start"] - 2.44) < 1e-9 and w.model.rows[0].values[7] == "synced (nudged +11f)"
        QTest.keyClick(t, Qt.Key_Z, Qt.ControlModifier)
        assert first["start"] == 2 + 1 / 25
        QTest.keyClick(t, Qt.Key_Z, Qt.ControlModifier)
        assert first["start"] == 2
        QTest.keyClick(t, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert first["start"] == 2 + 1 / 25

        def drag(start, finish, modifier=Qt.NoModifier):
            QTest.mousePress(t.viewport(), Qt.LeftButton, modifier, start)
            QTest.mouseMove(t.viewport(), finish)
            QTest.mouseRelease(t.viewport(), Qt.LeftButton, modifier, finish)

        start = t.bar_rect(t.bars[key]).center().toPoint()
        finish = start + QPoint(round(t.pps), 0)
        drag(start, finish)
        assert first["start"] == 2 + 1 / 25
        drag(start, finish, Qt.AltModifier)
        assert first["start"] == 3 + 1 / 25 and abs(first["nudge"] - 1.04) < 1e-8
        start = t.bar_rect(t.bars[unsynced]).topLeft().toPoint() + QPoint(4, 8)
        drag(start, QPoint(t.gutter + round(6 * t.pps) + 4, t.ruler + 15))
        assert second["start"] == 6 and second["manual"]
        assert w.model.rows[1].values[5:8] == ("manual", "", "placed manually")
        w.undo_stack.undo()
        assert second["start"] is None and not second.get("manual")
        w.undo_stack.redo()
        export_xmeml(w.results, root / "manual.xml", 25)
        assert ET.parse(root / "manual.xml").findtext(".//clipitem[name='second.wav']/start") == "150"
        tid = w.tracks[0]["id"]
        w.rename_track(tid, "主 Mic")
        for toggle in ("mute", "solo"):
            t.headers[tid].findChild(QPushButton, toggle).click()
        w.sequence.setText("Take α")
        w.set_mode(True)
        w.seek(5)
        t.set_zoom(24)
        t.horizontalScrollBar().setValue(70)
        view = w.timeline_view()
        path = original / "edit.synco"
        assert w.modified and w.save_project(path) and w.windowTitle() == "Synco - edit"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["format"] == "synco-project" and data["version"] == 1
        assert isinstance(data["clips"][0]["result"]["envelope"], str)
        w.move_clip(key, 5)
        assert w.modified
        w.undo_stack.undo()
        assert not w.modified
        w.sequence.setText("unsaved")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel) as ask:
            w.new_project()
            assert ask.called and w.sequence.text() == "unsaved"
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            w.new_project()
        assert not w.clips and not w.modified
        moved = original.rename(root / "moved")
        path = moved / "edit.synco"
        assert w.open_project(path)
        assert list(w.clips) == [key_for(moved / "audio" / name) for name in ("first.wav", "second.wav")]
        assert w.timeline_view() == view and w.frame == 125 and w.multi.isChecked()
        assert w.fps.currentText() == "25" and w.sequence.text() == "Take α"
        assert t.names == {w.tracks[0]["id"]: "主 Mic"} and t.muted == t.solo == set(t.names)
        assert w.results[1]["manual"] and w.results[0]["start"] == first["start"]
        np.testing.assert_array_equal(w.results[0]["envelope"], first["envelope"])
        folder = (moved / "audio").rename(root / "relocated")
        with patch.object(w, "locate_missing", return_value=str(folder)) as locate:
            assert w.open_project(path) and len(locate.call_args.args[0]) == 2
        assert all(Path(i["path"]).parent == folder for i in w.clips.values()) and w.modified
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Save):
            assert w.maybe_save() and not w.modified
        w.sequence.setText("recover this edit")
        assert w.autosave_timer.interval() == 120000
        w.autosave_timer.timeout.emit()
        backup = w.autosave_path()
        assert backup.is_file() and w.modified
        os.utime(backup, (path.stat().st_mtime + 5,) * 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as ask:
            other = SyncoApp(w.settings)
            other.show()
            QApplication.processEvents()
            assert ask.call_count == 1 and other.modified and other.project_path == path
            assert other.sequence.text() == "recover this edit" and other.save_project()
        other.close()
        assert not backup.exists()


def rms(x):
    return np.sqrt(np.mean(np.square(x), dtype=np.float64))


def clock_drift(signal, ppm):
    grid = np.arange(len(signal), dtype=np.float64)
    return np.interp(grid * (1 + ppm * 1e-6), grid, signal).astype(np.float32)


def room_mic(rng, signal, rt60, direct_db, snr):
    tail = rng.standard_normal(round(rt60 * SR)) * np.exp(
        -np.log(1000) * np.arange(round(rt60 * SR)) / (rt60 * SR))
    tail[0] = 0
    tail *= 10 ** (-direct_db / 20) / np.sqrt(np.sum(tail ** 2))
    tail[0] = 1
    n = 1 << (len(signal) + len(tail) - 2).bit_length()
    reverberant = np.fft.irfft(np.fft.rfft(signal, n) * np.fft.rfft(tail, n), n)[:len(signal)]
    noise = rng.standard_normal(len(signal), dtype=np.float32)
    return (reverberant + noise * (rms(reverberant) / rms(noise) * 10 ** (-snr / 20))).astype(np.float32)


def test_false_accepts():
    rng = np.random.default_rng(202)
    ref = speech(rng, 180, SR)
    ref[68 * SR:88 * SR] *= 10 ** (12 / 20)
    tracks = {"zoom/Z.wav": ref}
    for i in range(60):
        clip = speech(rng, int(rng.integers(20, 61)), SR)
        tracks[f"camA/{i}.mp4"] = clip
        offset, score = find_offset(ref, clip, SR)
        assert score == 0.0, (i, offset, score)
    _, *unrelated = mock_sync(tracks)
    assert all(r["start"] is None and "ambiguous" not in r and "error" not in r for r in unrelated)
    print("a  0/60 false accepts, 0/60 placed, 0 ambiguous")


def test_segment_boundary():
    # Sub-second, high-pass excerpt straddling the reference FFT block boundary.
    rng = np.random.default_rng(217)
    samples = rng.standard_normal(243 * SR).astype(np.float32)
    spectrum = np.fft.rfft(samples)
    spectrum[:2000 * 243] = 0
    samples = np.fft.irfft(spectrum)
    first = 240 * SR - 1300
    offset, score = find_offset(samples, samples[first:first + SR // 2], SR)
    assert score > 0 and round(offset * SR) == first, (offset, score)


def test_clock_rates():
    rng = np.random.default_rng(325)
    ref = speech(rng, 1200, SR)
    start, duration = 237, 600
    excerpt = ref[start * SR:(start + duration) * SR]
    errors = []
    for ppm in (100, -150):
        offset, score = find_offset(ref, clock_drift(excerpt, ppm), SR)
        error = abs(offset - (start + ppm * 1e-6 * duration / 2))
        assert score > 0 and error < 0.25 * abs(ppm) * 1e-6 * duration + 0.005, (ppm, offset, score)
        errors.append(error)
    print("b  2/2 matched, errors (ms)", [round(e * 1000, 3) for e in errors])


def test_weak_drift():
    rng = np.random.default_rng(739)
    errors = []
    for i in range(6):
        ref = speech(rng, 300, SR)
        start = 12 + 17 * i
        camera = room_mic(rng, ref[start * SR:(start + 180) * SR], 1.5, -10, -6)
        offset, score = find_offset(ref, clock_drift(camera, 30), SR)
        if score:
            errors.append(abs(offset - start))
    assert len(errors) >= 5 and max(errors) < 0.050, errors
    print(f"c  {len(errors)}/6 matched, worst {max(errors) * 1000:.3f} ms")


def test_partial_overlap():
    rng = np.random.default_rng(823)
    ref = speech(rng, 960, SR)
    errors = []
    for i, duration in enumerate((300, 490, 720, 900, 380, 550, 700, 860)):
        overlap = duration * 3 // 10
        outside = speech(rng, duration - overlap, SR) * 10 ** (10 / 20)
        if i < 4:
            start = overlap - duration
            clip = np.r_[outside, ref[:overlap * SR]]
        else:
            start = len(ref) / SR - overlap
            clip = np.r_[ref[-overlap * SR:], outside]
        offset, score = find_offset(ref, clip, SR)
        assert score > 0 and abs(offset - start) < 0.020, (i, start, offset, score)
        errors.append(abs(offset - start))
    print(f"d  8/8 matched, worst {max(errors) * 1000:.3f} ms")


def test_split():
    rng = np.random.default_rng(667)
    ref = speech(rng, 600, SR)
    errors = []
    for start in (210, 230, 250, 270, 290):
        z1, z2, cam = mock_sync({"zoom/Z1.wav": ref[:300 * SR], "zoom/Z2.wav": ref[300 * SR:],
                                 "camA/A.mp4": mic(rng, ref[start * SR:(start + 100) * SR])})
        assert cam["component"] == z1["component"] == z2["component"]
        error = abs(z2["start"] - z1["start"] - 300)
        assert error < 0.05 and abs(cam["start"] - z1["start"] - start) < 0.05, (z1, z2, cam)
        errors.append(error)
    print(f"e  5/5 joined, worst recorder separation error {max(errors) * 1000:.3f} ms")


def test_reverb():
    rng = np.random.default_rng(492)
    ref = speech(rng, 640, SR)
    tracks = {"zoom/Z.wav": ref}
    starts = list(range(9, 609, 60))
    for i, start in enumerate(starts):
        tracks[f"camA/{i}.mp4"] = room_mic(rng, ref[start * SR:(start + 60) * SR], 2.5, -20, 3)
    zoom, *cameras = mock_sync(tracks)
    errors = []
    for cam, start in zip(cameras, starts):
        assert cam["start"] is not None and "ambiguous" not in cam, cam
        errors.append(abs(cam["start"] - zoom["start"] - start))
    assert max(errors) < 0.050, errors
    print(f"f  10/10 matched, 0 ambiguous, worst {max(errors) * 1000:.3f} ms")


def test_loop():
    rng = np.random.default_rng(353)
    ref = np.tile(speech(rng, 8, SR), 75)
    unique = speech(rng, 600, SR)
    ref += unique * (rms(ref) / rms(unique) * 10 ** (-26 / 20))
    start = 191.25
    clip = ref[round(start * SR):round((start + 60) * SR)]
    zoom, cam = mock_sync({"zoom/Z.wav": ref, "camA/A.mp4": clip})
    if cam["start"] is None:
        assert cam.get("ambiguous"), cam
        print("g  1/1 ambiguous, 0 misplaced")
    else:
        error = abs(cam["start"] - zoom["start"] - start)
        assert error < 0.050, cam
        print(f"g  1/1 matched, worst {error * 1000:.3f} ms")


def test_hum():
    rng = np.random.default_rng(935)
    cycle = np.arange(SR // 50) * (2 * np.pi * 50 / SR)
    hum = sum(np.sin(k * cycle + rng.uniform(0, 2 * np.pi)) / np.sqrt(k) for k in range(1, 71))
    hum = (hum / rms(hum)).astype(np.float32)

    def hummed(signal):
        return signal + np.resize(hum, len(signal)) * rms(signal)

    ref = speech(rng, 150, SR)
    long = hummed(ref)
    offset, score = find_offset(long, hummed(speech(rng, 40, SR)), SR)
    assert score == 0.0, (offset, score)
    start = round(37.25 * SR)
    offset, score = find_offset(long, hummed(ref[start:start + 40 * SR]), SR)
    error = abs(offset - 37.25)
    assert score > 0 and error < 0.002, (offset, score)
    print(f"h  1/1 unrelated rejected, 1/1 matched, worst {error * 1000:.3f} ms")


def test_export_rates():
    for fps, base, ntsc in ((23.98, 24, True), (29.636, 30, True), (29.98, 30, True),
                            (48000 / 1001, 48, True), (59.94, 60, True), (25, 25, False)):
        assert _snap_rate(fps) == (base, ntsc)
    with tempfile.TemporaryDirectory() as temp:
        out = Path(temp) / "timeline.xml"
        for results in ([], [{"start": None}]):
            try:
                export_xmeml(results, out, 25)
            except ValueError as exc:
                assert str(exc) == "No synced clips to export"
            else:
                assert False, "empty export succeeded"
            assert not out.exists()
        info = dict(has_video=True, has_audio=False, duration=5300, fps=29.636)
        export_xmeml([dict(path="camera.mov", start=5300, info=info)], out, 23.98)
        seq = ET.parse(out).find("sequence")
        item = seq.find("media/video/track/clipitem")
        assert round(5300 * 24000 / 1001) == 127073
        for key in ("duration", "start", "out"):
            assert item.findtext(key) == "127073"
        assert item.findtext("in") == "0"
        assert seq.findtext("duration") == item.findtext("end") == str(2 * 127073)
        for node in (seq, item, item.find("file")):
            assert node.findtext("rate/ntsc") == "TRUE"
        assert seq.findtext("rate/timebase") == item.findtext("rate/timebase") == "24"
        assert item.findtext("file/rate/timebase") == "30"
        assert item.findtext("file/duration") == str(round(5300 * 30000 / 1001))


def test_recorder_media():
    require_ffmpeg()

    def make(*args):
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", *args], check=True)

    sr = 16000
    signal = speech(np.random.default_rng(707), 20, sr)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        mono, ref = root / "mono.wav", root / "zoom.wav"
        wav(mono, signal, sr)
        reference = sr * 50000 + sr // 4
        make("-i", mono, "-write_bext", "1", "-metadata", f"time_reference={reference}", ref)
        wav(mono, signal[4 * sr:12 * sr], sr)
        anti, poly, streams, early = (root / name for name in
                                      ("inverted.wav", "poly.wav", "streams.mov", "early.mov"))
        make("-i", mono, "-af", "pan=stereo|c0=c0|c1=-1*c0", anti)
        make("-i", mono, "-af", "pan=5.1|c3=c0", poly)
        video = ["-f", "lavfi", "-i", "color=size=64x48:rate=25:duration=9"]
        make(*video, "-f", "lavfi", "-i", f"anullsrc=r={sr}:cl=mono:d=8",
             "-itsoffset", "0.5", "-i", mono, "-map", "0:v", "-map", "1:a", "-map", "1:a",
             "-map", "2:a", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "pcm_s16le", streams)
        make("-itsoffset", "0.48", *video, "-i", mono, "-map", "0:v", "-map", "1:a",
             "-c:v", "mpeg4", "-c:a", "pcm_s16le", early)
        source = load_audio(mono)
        for path, channels, offset in ((anti, [2], 0), (poly, [6], 0),
                                       (streams, [1] * 4, 0.5), (early, [1], -0.48)):
            info = probe(path)
            assert info["channels"] == sum(channels) and info["audio_streams"] == channels
            if info["has_video"]:
                mic_stream = 2 if path == streams else 0
                assert info["audio_starts"][mic_stream] - info["video_start"] == offset
            decoded = load_audio(path)
            pad = round(offset * SR)
            assert len(decoded) == len(source) + pad
            if pad > 0:
                assert not decoded[:pad].any()
            assert np.corrcoef(decoded[max(0, pad):], source[max(0, -pad):])[0, 1] > 0.9
        noisy = root / "rumble.wav"
        make("-i", mono, "-af", "aeval=0.5+0.3*sin(2*PI*50*t)|val(0)", noisy)
        assert np.corrcoef(load_audio(noisy), source)[0, 1] > 0.9

        zoom, *clips = sync([ref, anti, poly, streams, early])
        for clip, expected in zip(clips, (4, 4, 3.5, 4.48)):
            assert clip["start"] is not None and abs(clip["start"] - zoom["start"] - expected) <= 1 / 25, clip
        assert zoom["info"]["time_reference"] == reference
        out = root / "timeline.xml"
        export_xmeml([zoom, *clips], out, 23.98)
        xml = ET.parse(out)
        tc = xml.find(f".//file[name='{ref.name}']/timecode")
        frames = round(reference / sr * 24000 / 1001)
        h, m, s, f = map(int, tc.findtext("string").split(":"))
        assert ((h * 60 + m) * 60 + s) * 24 + f == frames == int(tc.findtext("frame"))
        assert tc.findtext("displayformat") == "NDF"
        for path, count in ((streams, 4), (poly, 6), (early, 1)):
            assert xml.findtext(f".//file[name='{path.name}']/media/audio/channelcount") == str(count)
            routing = [(int(item.findtext("sourcetrack/trackindex")), int(track.findtext("outputchannelindex")))
                       for track in xml.findall("sequence/media/audio/track")
                       for item in track.findall(f"clipitem[name='{path.name}']")]
            assert routing == [(i + 1, 1 + i % 2) for i in range(count)]


def test_audio_channel_selection():
    require_ffmpeg()
    sr = 16000
    signal = speech(np.random.default_rng(721), 20, sr)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        mono, poly, clip, late = (root / name for name in ("mono.wav", "poly.wav", "clip.wav", "late.wav"))
        wav(mono, signal, sr)
        wav(clip, signal[4 * sr:12 * sr], sr)
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-i", mono,
                        "-af", "pan=5.1|c4=c0", poly], check=True)
        info = probe(poly)
        assert info["audio_streams"] == [6]
        np.testing.assert_array_equal(load_audio(poly, info=info), load_audio(mono))
        reference, synced = sync([poly, clip])
        assert synced["start"] is not None and abs(synced["start"] - reference["start"] - 4) < 0.002

        signal[:3 * sr] = 0
        wav(mono, signal, sr)
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-i", mono,
                        "-af", "pan=stereo|c1=c0", late], check=True)
        with patch("synco_core._AUDIO_SCORE_SECONDS", 2):
            np.testing.assert_array_equal(load_audio(late), load_audio(mono))


def test_cli():
    def run(*args, combined=False):
        return subprocess.run([sys.executable, Path(__file__).with_name("synco_core.py"), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT if combined else subprocess.PIPE,
                              text=True)

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        out, media, copy = (root / name for name in ("timeline.xml", "input.wav", "copy.wav"))
        empty = run("-o", out, root)
        assert empty.returncode == 1 and "No media found" in empty.stderr and not out.exists()
        wav(media, speech(np.random.default_rng(601), 6, SR), SR)
        original = media.read_bytes()
        copy.write_bytes(original)
        for fps in ("0", "-5", "241"):
            invalid = run("--fps", fps, "-o", out, media, copy)
            assert invalid.returncode and "greater than 0 and at most 240" in invalid.stderr
            assert not out.exists() and "Reading" not in invalid.stderr
        assert run(media, media, copy).returncode and media.read_bytes() == original
        assert run("-o", media, "--force", media, copy).returncode and media.read_bytes() == original
        failed = run(media, "-o", out)
        assert failed.returncode == 1 and "No synced clips to export" in failed.stderr and not out.exists()
        assert "Status" in failed.stdout and "\tnot synced" in failed.stdout
        out.write_bytes(b"prior XML")
        assert run("-o", out, media, copy).returncode and out.read_bytes() == b"prior XML"
        collision = run("--force", "-o", out, media, out, copy)
        assert collision.returncode and "input file" in collision.stderr and out.read_bytes() == b"prior XML"
        failed = run("--force", "-o", out, media)
        assert failed.returncode == 1 and out.read_bytes() == b"prior XML"
        folder = root / "camera.xml"
        folder.mkdir()
        for invalid_path in (root / "missing" / "out.xml", folder):
            failed = run("-o", invalid_path, media, copy)
            assert failed.returncode and "Reading" not in failed.stderr
        ok = run("--force", "--output", out, media, copy)
        assert ok.returncode == 0 and ET.parse(out).find(".//clipitem") is not None, ok.stderr
        assert ET.parse(out).findtext("sequence/rate/timebase") == "25"
        out.unlink()
        disabled = root / "disabled"
        with patch.dict(os.environ, SYNCO_CACHE_DIR=str(disabled)):
            assert run("--no-cache", "-o", out, media, copy).returncode == 0 and out.is_file()
        assert not disabled.exists()
        card = folder / "card"
        card.mkdir()
        copy = copy.rename(card / copy.name)
        missing = root / "missing.wav"
        out.unlink()
        mixed = run("-o", out, folder, media, missing)
        assert mixed.returncode == 2, mixed.stderr
        assert "Matching" in mixed.stderr and f"{missing}: error:" in mixed.stderr
        rows = [line.split("\t") for line in mixed.stdout.splitlines()]
        assert rows[0][-1] == "Status" and rows[1][0] == str(copy.relative_to(folder))
        assert [row[-1] for row in rows[1:3]] == ["synced", "synced"]
        assert rows[3][0] == missing.name and rows[3][-1].startswith("error: ")
        assert {n.text for n in ET.parse(out).findall(".//file/name")} == {media.name, copy.name}
        if os.name == "nt":
            with out.open("rb"):
                locked = run("--force", "-o", out, media, copy, combined=True)
            assert locked.returncode == 1 and "Traceback" not in locked.stdout
            *output, error = locked.stdout.splitlines()
            last_row = next(line for line in reversed(output) if "\t" in line)
            assert last_row.endswith("\tsynced") and out.name in error


def test_analysis_cache():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        folder = root / "cache"
        signal = speech(np.random.default_rng(42), 14, SR)
        paths = [root / f"{i}.wav" for i in range(4)]
        for path, samples in zip(paths, [signal, signal[SR:5*SR], signal[7*SR:11*SR], signal[3*SR:8*SR]]):
            wav(path, samples, SR)

        def equal(left, right):
            for a, b in zip(left, right, strict=True):
                assert a.keys() == b.keys()
                for key in a:
                    if key == "log_path":
                        assert Path(a[key]).is_file() and Path(b[key]).is_file()
                    elif key == "envelope":
                        np.testing.assert_array_equal(a[key], b[key])
                    else:
                        assert a[key] == b[key], (key, a[key], b[key])

        with (patch.dict(os.environ, SYNCO_CACHE_DIR=str(folder)),
              patch.object(subprocess, "Popen", wraps=subprocess.Popen) as run):
            serial = sync(paths, cache=False, workers=1)
            assert not folder.exists()
            equal(serial, sync(paths, cache=False))
            equal(serial, sync(paths))
            run.reset_mock()
            equal(serial, sync(paths, workers=1))
            assert not run.called
            stat = paths[1].stat()
            os.utime(paths[1], ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
            updated = sync(paths)
            assert updated[1]["record_start"] == serial[1]["record_start"] + 2
            serial[1]["record_start"] = serial[1]["info"]["record_start"] = updated[1]["record_start"]
            equal(serial, updated)

            def decodes():
                return [args[0][args[0].index("-i") + 1] for args, _ in run.call_args_list if args[0][0] == FFMPEG]

            assert decodes() == [paths[1]]
            base = synco_cache.entry(folder, paths[0], SR)
            for ext in (".audio.npy", ".envelope.npy", ".json"):
                file = base.with_suffix(ext)
                if ext == ".audio.npy":
                    data = bytearray(file.read_bytes())
                    data[-1] ^= 1
                    file.write_bytes(data)
                elif ext == ".envelope.npy":
                    file.unlink()
                else:
                    file.write_text("{")
                run.reset_mock()
                equal(serial, sync(paths))
                assert decodes() == [paths[0]]
                run.reset_mock()
                equal(serial, sync(paths))
                assert not run.called
            keep = sum(p.stat().st_size for p in folder.glob(base.name + ".*"))
            unrelated = folder / "other.npy"
            unrelated.write_bytes(b"keep")
            sync(paths[:1], cache_limit=keep)
            assert synco_cache.trim(folder) == keep and base.with_suffix(".json").exists()
            assert unrelated.read_bytes() == b"keep"

        with gui() as window, patch.dict(os.environ):
            os.environ.pop("SYNCO_CACHE_DIR", None)

            def edit(dialog):
                dialog.findChild(QLineEdit).setText(str(folder))
                dialog.findChild(QLineEdit).editingFinished.emit()
                clear = next(b for b in dialog.findChildren(QPushButton) if b.text().startswith("Clear cache"))
                assert clear.isEnabled() and "MB" in clear.text()
                clear.click()
                assert not clear.isEnabled() and unrelated.exists()
                dialog.findChild(QDoubleSpinBox).setValue(.25)
                return QDialog.Accepted

            with patch.object(QDialog, "exec", edit):
                window.preferences_action.trigger()
            assert synco_cache.preferences(window.settings) == dict(cache_dir=str(folder), cache_limit=250_000_000)


def test_load_budget():
    active = peak = 0
    lock = threading.Lock()
    workers = min(2, os.cpu_count() or 1)
    together = threading.Event()

    def load(*args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if peak == workers:
                together.set()
        assert together.wait(timeout=2)
        time.sleep(.01)
        with lock:
            active -= 1
        return np.zeros(SR, dtype=np.float32)

    info = dict(duration=1, has_audio=True, has_video=False)
    with (patch("synco_core.probe", return_value=info), patch("synco_core.load_audio", side_effect=load),
          patch("synco_core._LOAD_BYTES", workers * 3 * SR * 4)):
        results = sync(["input.wav"] * 8, cache=False)
    assert peak == workers and all("error" not in r for r in results)


def test_parallel_cancel():
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "slow.wav"
        wav(path, np.ones(SR), SR)
        processes = []
        popen = subprocess.Popen
        workers = min(2, os.cpu_count() or 1)

        def slow(args, **kwargs):
            if args[0] != FFMPEG:
                return popen(args, **kwargs)
            index = args.index("-i")
            proc = popen([*args[:index], "-re", "-stream_loop", "-1", *args[index:]], **kwargs)
            processes.append(proc)
            return proc

        deadline = time.monotonic() + 8
        requested = None

        def cancel(done, total, message):
            nonlocal requested
            assert time.monotonic() < deadline
            if len(processes) == workers:
                assert all(p.poll() is None for p in processes)
                requested = time.monotonic()
                raise Cancelled()

        with patch.object(subprocess, "Popen", side_effect=slow):
            try:
                sync([path] * 12, cancel, cache=False, workers=workers)
            except Cancelled:
                assert time.monotonic() - requested < 1
            else:
                assert False, "cancel did not propagate"
            for proc in processes:
                assert proc.wait(timeout=1) != 0
            assert len(processes) == workers


def test_devices_and_time():
    from datetime import datetime, timezone
    settings = dict(has_video=True, video_codec="h264", width=1920, height=1080, fps=25,
                    sample_rate=48000, channel_layout=["stereo"], channels=2)
    devices = synco_core.detect_devices([
        dict(settings, path="one.mp4", container="mp4"),
        dict(settings, path="two.mov", container="mov"),
        dict(settings, path="three.mov", container="mov", fps=50),
    ])
    assert devices["one.mp4"] == devices["two.mov"] != devices["three.mov"]
    stamp = datetime(2026, 4, 1, 9, tzinfo=timezone.utc).timestamp()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        def ff(*args):
            subprocess.run([FFMPEG, "-nostdin", "-v", "error", *args], check=True)
        def camera(name, model, start):
            date = datetime.fromtimestamp(stamp + start, timezone.utc).isoformat()
            path = root / name
            ff("-f", "lavfi", "-i", "color=size=64x48:r=25:d=1", "-c:v", "mpeg4",
               "-metadata", "creation_time=" + date, "-metadata", "make=Sony", "-metadata", "model=" + model,
               "-movflags", "use_metadata_tags", path)
            return path
        early = camera("z.mp4", "Alpha", 0)
        late = camera("a.mp4", "Alpha", 20)
        other = camera("b.mp4", "Beta", 30)
        os.utime(other, (stamp+30,) * 2)
        for name in ("GX010123", "GX020123", "GX010124"):
            ff("-i", early, "-map_metadata", "-1", "-c", "copy", root / (name + ".mp4"))
        zoom = root / "ZOOM0001_Tr1.wav"
        ff("-f", "lavfi", "-i", "anoisesrc=r=8000:d=1", "-write_bext", "1", "-metadata", "originator=ZOOM H6",
           "-metadata", "origination_date=2026-04-01", "-metadata", "origination_time=09:00:00",
           "-metadata", "time_reference=259200800", zoom)
        shutil.copyfile(zoom, root / "ZOOM0001_Tr2.wav")
        updates = []
        infos, errors = synco_tools.read_media([root], progress=lambda *u: updates.append(u))
        assert not errors and updates[-1][:2] == (8, 8)
        assert [u[0] for u in updates] == sorted(u[0] for u in updates)
        devices = {Path(i["path"]).name: i["group"] for i in infos}
        assert set(devices.values()) == {"Sony Alpha", "Sony Beta", "GoPro GX", "ZOOM H6"}, devices
        assert devices["z.mp4"] == devices["a.mp4"] == "Sony Alpha"
        by_name = {Path(i["path"]).name: i for i in infos}
        assert by_name["b.mp4"]["record_start"] == stamp + 29
        assert by_name[zoom.name]["record_start"] == stamp + .1
        stripped = dict(by_name["ZOOM0001_Tr2.wav"], group=None, make=None, model=None)
        assert set(synco_core.detect_devices([stripped, dict(by_name[zoom.name], group=None)]).values()) == {"ZOOM H6"}
        assert by_name[early.name]["creation_time"].tzinfo == timezone.utc
        placed = [dict(info=i, path=i["path"], group=i["group"], start=i["record_start"] - stamp)
                  for i in (by_name[late.name], by_name[early.name])]
        tr, = synco_core.build_tracks(placed, 25)
        assert [Path(c["result"]["path"]).name for c in tr["clips"]] == ["z.mp4", "a.mp4"]
        results = [dict(path=str(n), info=dict(has_video=True, duration=5), group=g, record_start=t)
                   for n, (g, t) in enumerate((("A", 100), ("B", 101), ("A", 130), ("C", 131), ("D", 180), ("E", 181)))]
        comps = [(results[i]["record_start"], i, {i: 0, i+1: 1}) for i in (4, 2, 0)]
        _place_components(comps, results)
        assert [(r["start"], r["placement"]) for r in results[::2]] == [(0, "audio"), (30, "timestamp"), (46, "order")]
        # A later audio link verifies the clocks of two otherwise unrelated overlapping takes.
        results = [dict(path=str(n), info=dict(has_video=True, duration=5), group=g, record_start=t)
                   for n, (g, t) in enumerate((("A", 100), ("X", 101), ("B", 102), ("Y", 103),
                                               ("A", 130), ("B", 131)))]
        _place_components([(i, i, {i: 0, i+1: 1}) for i in (0, 2, 4)], results)
        assert [r["start"] for r in results[::2]] == [0, 2, 30]
        source = speech(np.random.default_rng(372), 10, SR)
        wav(root/"reference.wav", source, SR)
        wav(root/"matched.wav", source[2*SR:7*SR], SR)
        unmatched = root/"unmatched.wav"
        wav(unmatched, speech(np.random.default_rng(994), 4, SR), SR)
        os.utime(root/"matched.wav", (stamp+5,)*2)
        os.utime(unmatched, (stamp+14,)*2)
        groups = {root/"reference.wav": "master", root/"matched.wav": "device", unmatched: "device"}
        updates.clear()
        ref, matched, extra = sync(groups, groups=groups, progress=lambda *u: updates.append(u), detailed_progress=True)
        fractions = [n / total for n, total, _ in updates]
        assert fractions == sorted(fractions) and fractions[-1] == 1
        assert extra["placement"] == "timestamp" and extra["confidence"] is None and not extra["reference"]
        assert abs(extra["start"] - matched["start"] - 10) < .001
        track = next(t for t in synco_core.build_tracks([ref, matched, extra], 25) if t["group"] == "device")
        assert [c["result"]["path"] for c in track["clips"]] == [matched["path"], extra["path"]]
        assert synco_core.placement_status(extra) == "placed by file time (not audio-verified)"
        with gui() as window:
            window.add_media([root])
            wait_worker(window)
            key = key_for(early)
            before = window.clips[key]["group"]
            def pick():
                menu = QApplication.activePopupWidget()
                try:
                    move = menu.findChild(QMenu, "moveDevice")
                    next(a for a in move.actions() if a.text() == "Sony Beta").trigger()
                finally:
                    menu.close()
            QTimer.singleShot(20, pick)
            window.context_menu(key, QPoint())
            assert window.clips[key]["group"] == "Sony Beta"
            window.undo_stack.undo()
            assert window.clips[key]["group"] == before


def test_worker_heartbeat():
    with tempfile.TemporaryDirectory() as temp, gui() as window:
        root = Path(temp)
        source = speech(np.random.default_rng(715), 8, SR)
        wav(root/"take000.wav", source, SR)
        for n in range(1, 200):
            shutil.copyfile(root/"take000.wav", root/f"take{n:03}.wav")
        timer = QTimer(interval=20)
        ticks = []
        timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
        def monitor(start):
            ticks[:] = [time.perf_counter()]
            timer.start()
            start()
            deadline = time.monotonic() + 60
            while window.busy and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(.001)
            timer.stop()
            ticks.append(time.perf_counter())
            assert not window.busy and len(ticks) > 2
            worst = max(np.diff(ticks))
            assert worst < .2, worst
            return worst
        adding = monitor(lambda: window.add_media([root]))
        assert len(window.clips) == 200
        # Exercise parallel FFT matching without manufacturing 19,900 identical pairs.
        window.clips = dict(list(window.clips.items())[:24])
        window.refresh()
        syncing = monitor(window.sync)
        print(f"Longest heartbeat interval: import {adding*1000:.0f} ms, sync {syncing*1000:.0f} ms")
        assert len(window.results) == 24 and all(r["start"] is not None for r in window.results)


def test_iphone_audio():
    stereo = dict(codec_type="audio", codec_name="aac", channels=2, channel_layout="stereo",
                  index=1, start_time="0.125", sample_rate="48000", disposition={"default": 1})
    spatial = dict(stereo, index=2, codec_name="apple_apac", channels=4, disposition={"default": 0})
    video = dict(codec_type="video", index=0, start_time="0")
    for tracks in ([stereo, spatial], [spatial, stereo]):
        data = {"streams": [video, *tracks], "format": {"duration": "30"}}
        with patch("synco_core._run", return_value=json.dumps(data)):
            info = probe("camera.mov")
        assert info["audio_streams"] == [2] and info["channels"] == 2 and info["has_audio"]
        assert info["audio_starts"] == [.125] and info["channel_layout"] == ["stereo"]
        assert info["sample_rate"] == 48000 and info["audio_ordinals"] == [tracks.index(stereo)]
        assert info["skipped_audio"] == ["stream 2 apple_apac (spatial audio, not decodable)"]
        assert [(t["codec"], t["default"]) for t in info["audio_tracks"]] == [
            (s["codec_name"], s["disposition"]["default"]) for s in tracks]
        assert synco_core._source_channel(info, 1) == (5 if tracks[0] == spatial else 1)

    # A codec can pass ffprobe filtering and still fail when ffmpeg opens it.
    tracks = [dict(stereo, index=0, codec_name="unknown"), stereo, spatial, dict(stereo, index=3),
              dict(stereo, index=4, codec_name="none")]
    with patch("synco_core._run", return_value=json.dumps({"streams": [video, *tracks], "format": {"duration": "1"}})):
        info = probe("streams.mov")
    assert info["audio_ordinals"] == [1, 3] and info["channels"] == 4
    def decode(args):
        mapping = args[args.index("-map") + 1]
        if mapping != "0:a:3":
            raise RuntimeError("decoder rejected " + mapping)
        channels = 1 if "pan=mono" in args[args.index("-af") + 1] else 2
        np.tile(np.array([1., -1., 0.], dtype="<f4"), channels * 400).tofile(args[-1])
    with patch("synco_core._run", side_effect=decode):
        assert len(load_audio("streams.mov", info=info)) > 0
    assert info["audio_ordinals"] == [3] and info["channels"] == 2

    directory = os.environ.get("SYNCO_IPHONE_DIR")
    if directory:
        paths = [Path(directory) / n for n in ("IMG_2651.MOV", "IMG_7880.MOV", "20261102_225546.mp4")]
        if all(p.is_file() for p in paths):
            results = sync(paths, cache=False, place_unmatched=False)
            assert all(r["start"] is not None and r["placement"] == "audio" for r in results), [
                (r["path"], r["start"], r.get("error")) for r in results]


def test_friendly_errors():
    f = synco_core.friendly_error
    spatial = dict(has_audio=False, audio_tracks=[dict(codec="apple_apac")])
    assert f(RuntimeError("No usable audio track"), spatial)[1].startswith("The file only has spatial audio")
    assert f(ValueError("No audio signal in the 100-3500 Hz band"), {})[0].startswith("Audio too quiet")
    assert f(RuntimeError("no match"), {})[0].startswith("No match found")
    assert f(FileNotFoundError("x"), {})[0] == "File is locked or unreadable."
    assert f(KeyError("x"), {})[0] == "Unexpected error."


def test_quick_match():
    rng = np.random.default_rng(9001)
    signal = rng.normal(0, .1, 540 * SR).astype(np.float32)
    offset = 19.25
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        ref, cam = root / "recorder.wav", root / "camera.mov"
        wav(ref, signal, SR)
        start = round(offset * SR)
        source = signal[start:start + 490 * SR]
        def camera(samples):
            wav(root / "source.wav", samples, SR)
            subprocess.run([FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", "color=s=16x16:r=1",
                            "-i", root / "source.wav", "-shortest", "-c:v", "mpeg4", "-c:a", "copy", cam], check=True)

        def match(quick):
            with patch.dict(os.environ, SYNCO_CACHE_DIR=str(root / "cache")):
                ref_result, result = sync([ref, cam], place_unmatched=False, quick_match=quick)
            assert ref_result["reference"] and result["confidence"]
            return result
        camera(clock_drift(source, 35))
        fast = match(True)
        cached = synco_cache.entry(root / "cache", cam, SR).with_suffix(".audio.npy")
        assert not cached.exists()
        full = match(False)
        assert cached.is_file()
        assert fast["quick"] and not full["quick"]
        assert abs(fast["start"] - full["start"]) <= .001 and abs(fast["start"] - offset) <= .001
        assert abs(fast["drift_ppm"] - 35) < 3
        silent = source.copy()
        for lo, hi in synco_core._probe_chunks(490, SR):
            silent[lo:hi] = 0
        camera(silent)
        fallback = match(True)
        assert fallback["quick_fallback"] and not fallback["quick"] and abs(fallback["start"] - offset) <= .001
        assert "falling back" in Path(fallback["log_path"]).read_text(encoding="utf-8")


def test_mobile_devices():
    root = Path(os.environ.get("SYNCO_SAMPLE_DIR", ""))
    if not os.environ.get("SYNCO_SAMPLE_DIR") or not root.is_dir():
        print("SKIP Mobile Devices sample")
        return
    groups = synco_tools.media_groups([root])
    assert len(set(groups.values())) == 3
    results = {Path(r["path"]).name: r for r in sync(groups, groups=groups, cache=False)}
    assert sum(r["info"]["has_video"] for r in results.values()) == 2
    anchor = results["20261118_204229.mp4"]["start"]
    for name, offset in (("video.mp4", 3.882), ("sound.mp3", 3.835)):
        assert results[name]["placement"] == "audio" and abs(results[name]["start"] - anchor - offset) <= .002


def main():
    began = time.perf_counter()
    assert _pathurl(Path(r"\\nas01\projects\cam A\C0001.MP4")) == "file://nas01/projects/cam%20A/C0001.MP4"
    test_theme()
    test_devices_and_time()
    test_worker_heartbeat()
    test_mobile_devices()
    test_iphone_audio()
    test_quick_match()
    test_friendly_errors()
    print(f"Device and progress tests {time.perf_counter() - began:.2f} s")
    test_offsets()
    test_media()
    test_drift()
    test_components()
    test_recorder_clock_placement()
    test_recorder_blocks()
    test_batch()
    test_analysis_cache()
    test_load_budget()
    test_parallel_cancel()
    test_single_camera()
    test_track_layout()
    test_gui_groups()
    test_gui_feedback()
    test_gui_timeline()
    test_status_shapes()
    test_batch_dialog()
    test_presentation()
    test_player_export()
    test_gui_drop_keys()
    test_project_edits()
    test_export_rates()
    test_recorder_media()
    test_audio_channel_selection()
    test_cli()
    test_false_accepts()
    test_segment_boundary()
    test_clock_rates()
    test_weak_drift()
    test_partial_overlap()
    test_split()
    test_reverb()
    test_loop()
    test_hum()
    print(f"Runtime {time.perf_counter() - began:.2f} s")
    print("ALL OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ, SYNCO_CACHE_DIR=cache):
        main()
