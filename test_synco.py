import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import numpy as np

from synco_app import SyncoApp, make_logo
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
        results = sync(paths, progress=lambda *args: updates.append(args))
        assert updates and updates[-1][0] == updates[-1][1]
        assert [r["path"] for r in results] == list(map(str, paths))
        assert [r["reference"] for r in results] == [False, True, False, False, False]
        assert results[4]["start"] is None and results[4]["error"]
        assert results[1]["start"] == 0.0 and results[1]["info"]["channels"] == 2
        for r, expected in ((results[0], 10), (results[3], 42.5)):
            assert abs(r["start"] - results[1]["start"] - expected) < 1 / 25, r
            assert r["info"]["fps"] == 25 and r["confidence"] >= 8
        assert results[2]["start"] is None, results[2]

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
                        "--force", camera, root / "camB", zoom], check=True, capture_output=True)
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

    with (patch("synco_core.probe", side_effect=info),
          patch("synco_core.load_audio", side_effect=[*audio, RuntimeError("decode failed")])):
        updates = []
        results = sync(paths, progress=lambda *args: updates.append(args))
    matches = [message for _, _, message in updates if message.startswith("Matching ")]
    assert matches == [f"Matching {Path(path).name} ({i} of 3)" for i, path in enumerate(paths[1:4], 1)]
    assert [done for done, _, message in updates if message.startswith("Matching ")] == [5, 6, 7]
    assert updates[-1] == (8, 8, "Finished")

    class StopMatching(Exception):
        pass

    def stop(done, total, message):
        if message.startswith("Matching "):
            raise StopMatching(message)

    with (patch("synco_core.probe", side_effect=info),
          patch("synco_core.load_audio", side_effect=audio)):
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
          patch("synco_core.load_audio", side_effect=audio[1:])):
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


def test_gui_groups():
    hint = ("Add one folder per camera plus the recorder audio. "
            "Clips in the same folder are treated as one camera.")
    root = tk.Tk()
    root.withdraw()
    try:
        app = SyncoApp(root)
        assert app.status.get() == app.placeholder.cget("text") == hint
        assert app.placeholder.winfo_manager() == "place"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "A" / "CLIP"
            nested = folder / "card1"
            nested.mkdir(parents=True)
            (nested / "a.mp4").touch()
            loose = Path(temp) / "B" / "CLIP" / "b.mp4"

            def read(path):
                return dict(path=path, has_video=True, has_audio=False, duration=6)

            with (patch.object(app, "start_worker", lambda label, work, done, **kw: done(work())),
                  patch("synco_core.probe", side_effect=read)):
                app.add_media((), folder)
                app.add_media([loose])
                app.sync()
            assert [r["group"] for r in app.results] == [str(folder), str(loose.parent)]
            assert [app.tree.set(key, "Folder") for key in app.clips] == [
                os.path.join(camera, "CLIP") for camera in ("A", "B")]
            assert app.status.get() == "Nothing to export - no clip has a sync position"
            assert app.export_button.instate(["disabled"]) and app.fps.get() == "Auto (25)"
            assert not app.placeholder.winfo_manager()
            with patch("synco_app.messagebox.askokcancel", return_value=True) as confirm:
                app.clear()
                confirm.assert_called_once()
            assert app.status.get() == hint and app.placeholder.winfo_manager() == "place"
            broken = folder / "broken.mp4"
            with (patch.object(app, "start_worker", lambda label, work, done: done(work())),
                  patch("synco_core.probe", side_effect=RuntimeError(f"ffprobe failed\n{broken}: invalid media"))):
                app.add_media([broken])
            assert app.status.get().endswith("broken.mp4: invalid media")
            assert "\n" not in app.status.get() and str(folder) not in app.status.get()
    finally:
        root.update_idletasks()
        root.destroy()


def test_gui_feedback():
    root = tk.Tk()
    root.withdraw()
    try:
        app = SyncoApp(root)
        results, keys = [], []
        with tempfile.TemporaryDirectory() as temp:
            for i in range(17):
                group = str(Path(temp) / "camera")
                path = str(Path(group) / f"clip{i:02}.mov")
                info = dict(path=path, group=group, has_video=i != 0, has_audio=i != 5,
                            duration=12.5, fps=(None, 29.97, 25, 25, 50)[i] if i < 5 else 60,
                            channels=1, width=640, height=480, sample_rate=48000)
                key = os.path.normcase(path)
                keys.append(key)
                app.clips[key] = info
                app.tree.insert("", "end", iid=key)
                result = dict(info=info, path=path, group=group, start=None)
                if i < 5:
                    result.update(start=i, component=int(i > 2), reference=i == 0,
                                  confidence=(None, 57, 9.2, 100, 21)[i])
                elif i == 6:
                    result.update(info={}, error="ffprobe failed\ninvalid data")
                elif i == 7:
                    result["ambiguous"] = True
                results.append(result)
            mixed = [dict(r, clock=r["component"] == 1) if i < 4 else r for i, r in enumerate(results)]
            mixed[4] = dict(mixed[4], component=2)
            app.sync_finished(mixed)
            assert "2 placed by the recorder clock (real time gaps), 1 laid end to end" in app.status.get()
            app.sync_finished(results)
            assert app.status.get() == ("Synced 5 of 17 clips in 2 separate groups "
                                        "(groups are laid end to end, not in sync with each other)")
            assert app.fps.get() == "Auto (25)"
            assert [app.tree.set(k, "Group") for k in keys[:6]] == ["1", "1", "1", "2", "2", ""]
            assert [app.tree.set(k, "Confidence") for k in keys[:3]] == ["reference", "good 57", "weak 9.2"]
            assert [app.tree.set(k, "Status") for k in keys[4:9]] == [
                "synced", "no audio track", "unreadable: invalid data", "matches more than one place", "no match found"]
            assert [app.tree.item(k, "tags")[0] for k in keys[:9]] == [
                "ok", "ok", "weak", "ok", "weak", "bad", "bad", "bad", "bad"]
            assert all(app.tree.set(k, "Start") == "" for k in keys[5:])
            for order in ((2, 4, 1, 3), (3, 1, 4, 2)):
                root.tk.call(app.tree.heading("Confidence", "command"))
                assert [k for k in app.tree.get_children() if k in keys[1:5]] == [keys[i] for i in order]

            scale = root.winfo_fpixels("1i") / 96
            w, h = round(720 * scale), round(380 * scale)
            root.geometry(f"{w}x{h}")
            root.deiconify()
            root.update()
            assert root.minsize()[0] == w and root.minsize()[1] >= h
            h = root.minsize()[1]
            assert (root.winfo_width(), root.winfo_height()) == (w, h)
            for widget in (app.tree, app.sync_button, app.export_button, app.progress, app.status_label):
                x = widget.winfo_rootx() - root.winfo_rootx()
                y = widget.winfo_rooty() - root.winfo_rooty()
                assert widget.winfo_ismapped() and widget.winfo_y() >= 0
                assert 0 <= x < x + widget.winfo_width() <= w
                assert 0 <= y < y + widget.winfo_height() <= h
            assert app.export_button.winfo_width() >= app.export_button.winfo_reqwidth()
            root.withdraw()

            ready = threading.Event()

            def interrupted(paths, progress, groups):
                assert ready.wait(4)
                progress(1, 2, "Matching")
                assert False, "cancelled progress returned"

            with (patch("synco_core.sync", side_effect=interrupted),
                  patch("synco_app.messagebox.showerror") as error,
                  patch("synco_app.messagebox.askokcancel", return_value=False) as confirm):
                app.sync_button.invoke()
                assert app.cancel_button.instate(["!disabled"]) and app.export_button.instate(["disabled"])
                app.close()
                assert "in progress" in confirm.call_args.args[1] and confirm.call_count == 1
                app.cancel_button.invoke()
                ready.set()
                deadline = time.monotonic() + 4
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                assert app.status.get() == "Sync cancelled" and not error.called
                assert app.results is results and app.export_button.instate(["!disabled"])
                assert len(app.timeline.bars) == 17
                assert app.cancel_button.instate(["disabled"])
                app.clear()
                app.media_added(([(keys[0], {})], []))
                app.close()
                assert confirm.call_count == 4 and app.results is results and len(app.clips) == 17
                assert confirm.call_args.args[1] == "This discards the current sync of 17 clips."

            path = str(Path(temp) / "cut.xml")
            app.sequence.set("Cut:1?")
            with (patch("synco_app.messagebox.askokcancel", return_value=True) as confirm,
                  patch("synco_app.filedialog.asksaveasfilename", return_value=path) as save,
                  patch("synco_app.messagebox.askyesno", return_value=True) as success,
                  patch.object(app, "start_worker", lambda label, work, done: done(work())),
                  patch("synco_app.subprocess.Popen") as explorer):
                app.export()
                lines = confirm.call_args.args[1].splitlines()
                assert lines[0].startswith("12 of 17 clips")
                assert lines[1:11] == [Path(k).name for k in keys[5:15]]
                assert lines[11:] == ["... and 2 more", "Clips are 25, 29.97 and 50 fps; the sequence will be 25 fps"]
                assert save.call_args.kwargs["initialfile"] == "Cut_1_.xml"
                assert ET.parse(path).findtext("sequence/rate/timebase") == "25"
                summary = success.call_args.args[1]
                assert "Exported 5 clips on 4 video tracks at 25 fps, 12 skipped" in summary
                assert all(hint in summary for hint in ("Premiere: File > Import", "Resolve: File > Import > Timeline"))
                explorer.assert_called_once_with(["explorer", "/select,", os.path.normpath(path)])
                confirm.reset_mock()
                assert app.confirm_discard(closing=True) and not confirm.called

            app.tree.selection_set(keys[1], *keys[3:5])
            app.remove_selected()
            assert app.results == [results[0], results[2], *results[5:]]
            assert app.tree.set(keys[2], "Start") == "0:00:02.000" and app.export_button.instate(["!disabled"])
            app.fps.set("30")
            with (patch("synco_app.messagebox.askokcancel", return_value=False) as confirm,
                  patch("synco_app.filedialog.asksaveasfilename") as save):
                app.export()
                assert "Clips are 25 fps; the sequence will be 30 fps" in confirm.call_args.args[1]
                assert not save.called
            app.tree.selection_set(keys[0], keys[2])
            app.remove_selected()
            assert app.export_button.instate(["disabled"])
            assert not app.timeline.winfo_manager()
            with patch("synco_app.filedialog.asksaveasfilename") as save:
                app.export()
                assert not save.called and app.status.get() == "Nothing to export - no clip has a sync position"
    finally:
        root.destroy()


def test_gui_timeline():
    root = tk.Tk()
    root.withdraw()
    try:
        palette = {(22, 35, 63), (79, 141, 255), (255, 176, 32)}
        for size in (16, 32, 48, 64):
            image = make_logo(root, size)
            assert (image.width(), image.height()) == (size, size)
            assert image.transparency_get(0, 0) and image.get(size // 2, size // 2) in palette
            blue = {(x, y) for x in range(size) for y in range(size // 2)
                    if image.get(x, y) == (79, 141, 255)}
            amber = {(x, size - 1 - y) for x in range(size) for y in range(size // 2, size)
                     if image.get(x, y) == (255, 176, 32)}
            assert blue and blue == amber
            xs = sorted(x for x, y in blue if y == (size * 2 // 3 - 1) // 2)
            gaps = [b - a - 1 for a, b in zip(xs, xs[1:]) if b > a + 1]
            assert len(gaps) == 2 * min(5, 2 + size // 16) - 1 and len(set(gaps)) == 1
            assert abs(xs[0] - (size - 1 - xs[-1])) <= 1

        app = SyncoApp(root)
        timeline = app.timeline
        canvas = timeline.canvas
        root.attributes("-alpha", 0)
        root.deiconify()
        root.update()
        assert not timeline.winfo_ismapped()
        base_min = root.minsize()
        results, keys = [], []

        def labels():
            return [canvas.itemcget(item, "text") for item in canvas.find_withtag("lane")]

        def clip(folder, name, start, duration, component=None, score=80):
            group = os.path.abspath(folder)
            path = os.path.join(group, name)
            key = os.path.normcase(path)
            video = name.endswith(".mov")
            info = dict(path=path, group=group, has_audio=True, has_video=video, duration=duration)
            app.clips[key] = info
            app.tree.insert("", "end", iid=key)
            keys.append(key)
            results.append(dict(path=path, group=group, info=info, start=start, component=component,
                                confidence=score, reference=not video and start is not None))

        clip("B", "later.mov", 44, 8, 1)
        clip("Recorder", "rec.wav", 0, 30, 0)
        clip("A", "a.mov", 2, 12, 0)
        clip("B", "earlier.mov", 5, 14, 0, 15)
        clip("A", "unmatched.mov", None, 40)
        clip("A", "silent.mov", None, 20)
        app.sync_finished(results)
        root.update()
        assert timeline.winfo_ismapped()
        assert labels() == ["Recorder", "B", "A", "Not synced"]
        assert len(canvas.find_withtag("bar")) == len(results)
        bars = [timeline.bars[key] for key in keys]
        assert [canvas.itemcget(b, "fill") for b in bars] == [
            "#2f6fde", "#1b3f8f", "#2f6fde", "#d9a300", "#b8b8b8", "#b8b8b8"]
        coords = [canvas.coords(b) for b in bars]
        assert coords[3][0] < coords[0][0] and coords[3][1] == coords[0][1]
        assert coords[4][0] == coords[1][0] and coords[4][2] == coords[5][0]
        assert coords[1][2] < canvas.coords("separator")[0] < coords[0][0]
        assert {"group 1", "group 2"} <= {timeline.ruler.itemcget(i, "text")
                                         for i in timeline.ruler.find_all() if timeline.ruler.type(i) == "text"}

        x, y = round(coords[3][0] + 6), round((coords[3][1] + coords[3][3]) / 2)
        canvas.event_generate("<Motion>", x=x, y=y)
        assert all(s in app.detail.get() for s in ("earlier.mov", " |  B  | ", "0:00:05.000", "synced"))
        canvas.event_generate("<Button-1>", x=x, y=y)
        canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
        root.update()
        assert app.tree.selection() == (keys[3],) and app.tree.focus() == keys[3]
        canvas.event_generate("<Motion>", x=2, y=y)
        assert app.detail.get() == results[3]["path"]
        app.tree.selection_set(keys[2])
        root.update()
        assert canvas.itemcget(bars[2], "outline") == "#ff7a00"
        assert float(canvas.itemcget(bars[2], "width")) == 2 and not canvas.itemcget(bars[3], "outline")
        app.remove_button.invoke()
        root.update()
        assert set(timeline.bars) == set(keys) - {keys[2]}

        for i in range(9):
            clip(f"Extra{i}", f"{i}.mov", i, 1, 0)
        app.sync_finished([r for r in results if os.path.normcase(r["path"]) in app.clips])
        w, h = base_min
        root.geometry(f"{w}x{h}")
        root.update()
        assert len(timeline.lanes) == 12 and timeline.scroll.winfo_ismapped()
        assert canvas.winfo_height() in range(timeline.row_height, 6 * timeline.row_height + 1, timeline.row_height)
        canvas.yview_moveto(0)
        canvas.event_generate("<MouseWheel>", delta=-120)
        assert canvas.yview()[0] > 0
        canvas.yview_moveto(1)
        app.tree.selection_set(keys[1])
        root.update()
        assert canvas.yview()[0] == 0
        app.tree.selection_set(keys[-1])
        root.update()
        bar = canvas.coords(timeline.bars[keys[-1]])
        assert canvas.canvasy(0) <= bar[1] < bar[3] <= canvas.canvasy(canvas.winfo_height())
        app.tree.yview_moveto(0)
        second = app.tree.bbox(app.tree.get_children()[1])
        assert second and second[1] + second[3] <= app.tree.winfo_height()
        h = root.winfo_height()
        assert root.minsize() == (w, h)
        for widget in (app.cancel_button, app.sync_button, app.export_button, app.progress, app.status_label):
            x, y = widget.winfo_rootx() - root.winfo_rootx(), widget.winfo_rooty() - root.winfo_rooty()
            assert widget.winfo_ismapped() and widget.winfo_width() >= widget.winfo_reqwidth()
            assert 0 <= x < x + widget.winfo_width() <= w and 0 <= y < y + widget.winfo_height() <= h
        with patch("synco_app.messagebox.askokcancel", return_value=True):
            current = app.results
            extra = dict(app.clips[keys[1]], path=os.path.abspath("extra.wav"))
            app.media_added(([(os.path.normcase(extra["path"]), extra)], []))
            root.update()
            assert app.results is None and not timeline.winfo_ismapped()
            app.sync_finished([*current, dict(path=extra["path"], group=extra["group"], info=extra, start=None)])
            app.clear_button.invoke()
        root.update()
        assert not timeline.winfo_ismapped() and not canvas.find_withtag("bar")
        assert root.minsize() == base_min

        root.geometry(f"{app.pixels(960)}x{app.pixels(550)}")
        results.clear()
        keys.clear()
        clip("Camera", "first.mov", 13, 10, 0)
        clip("Camera", "next.mov", 27, 30, 1)
        results[0]["clock"], results[1]["clock"] = False, True
        app.sync_finished(results)
        root.update()
        assert "2 groups placed by the recorder clock" in app.status.get()
        assert "group 2 (clock)" in [timeline.ruler.itemcget(i, "text") for i in timeline.ruler.find_all()
                                     if timeline.ruler.type(i) == "text"]
        assert labels() == ["Camera"] and (timeline.origin, timeline.duration) == (13, 44)
        before = [canvas.coords(timeline.bars[k])[::2] for k in keys]
        clip("Camera", "broken.mov", None, 60)
        results[-1]["error"] = "unreadable"
        clip("Camera", "empty.mov", None, 0)
        for i in range(30):
            clip("Camera", f"long{i}.mov", None, 600)
        app.sync_finished(results)
        root.update()
        for key, bounds in zip(keys, before):
            assert all(abs(a - b) <= 1 for a, b in zip(canvas.coords(timeline.bars[key])[::2], bounds))
        grey_end = canvas.coords(timeline.bars[keys[-1]])[2]
        for key in keys[2:4]:
            item = timeline.bars[key]
            left, top, right, bottom = canvas.coords(item)
            assert left == grey_end and right - left == app.pixels(10)
            assert right <= before[1][1] + 1 and canvas.itemcget(item, "fill") == "#b00020"
            x, y = round((left + right) / 2), round((top + bottom) / 2)
            canvas.event_generate("<Motion>", x=x, y=y)
            canvas.event_generate("<Button-1>", x=x, y=y)
            canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
            root.update()
            assert app.tree.selection() == (key,)
            grey_end = right
        app.tree.selection_set(keys[0])
        app.remove_selected()
        root.update()
        assert (timeline.origin, timeline.duration) == (27, 30)
        assert canvas.coords(timeline.bars[keys[1]])[0] == timeline.gutter
        ticks = [timeline.ruler.coords(i)[0] for i in timeline.ruler.find_all()
                 if timeline.ruler.type(i) == "line"]
        assert ticks and ticks[0] > timeline.gutter

        app.tree.selection_set(app.tree.get_children())
        app.remove_selected()
        results.clear()
        keys.clear()
        for i, (start, duration) in enumerate(((0, 100), (20, 10), (0, 100))):
            clip("Camera", f"overlap{i}.mov", start, duration, i)
        app.sync_finished(results)
        root.update()
        boxes = [canvas.bbox(timeline.bars[k]) for k in keys]
        assert len({b[1] for b in boxes}) == len(set(boxes)) == 3 and labels() == ["Camera"]
        groups = [timeline.ruler.itemcget(i, "text") for i in timeline.ruler.find_all()
                  if timeline.ruler.type(i) == "text"]
        assert [s for s in groups if s.startswith("group ")] == ["group 1", "group 2"]
        clip("Camera", "audio.wav", 0, 100, 0)
        app.sync_finished(results)
        root.update()
        assert labels() == ["Camera (audio)", "Camera (video)"]
        long_label = "Recorder/" * 10 + "Camera (video)"
        head, tail = timeline.lane_label(long_label).split("…")
        assert head and tail and long_label.startswith(head) and long_label.endswith(tail)

        chip_count = canvas.winfo_width() // app.pixels(10) + 1
        for i in range(chip_count):
            clip("Camera", f"empty{i}.mov", None, 0)
        app.sync_finished(results)
        root.update()
        assert labels().count("Not synced") == 1
        app.tree.selection_set(keys[-1])
        root.update()
        left, top, right, bottom = canvas.coords(timeline.bars[keys[-1]])
        assert timeline.gutter <= left < right <= canvas.winfo_width()
        assert canvas.canvasy(0) <= top < bottom <= canvas.canvasy(canvas.winfo_height())
    finally:
        root.withdraw()
        root.destroy()


def test_gui_drop_keys():
    root = tk.Tk()
    root.withdraw()
    try:
        app = SyncoApp(root)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "camera"
            card = folder / "card1"
            card.mkdir(parents=True)
            clip, loose = card / "clip.wav", Path(temp) / "audio.wav"
            clip.touch()
            loose.touch()
            with (patch.object(app, "start_worker", lambda label, work, done: done(work())),
                  patch("synco_core.probe", side_effect=lambda p: dict(path=p, has_audio=True))):
                root.after_cancel(app.poll_timer)
                app.events.put(("drop", [folder, loose]))
                app.poll_events()
            keys = app.tree.get_children()
            assert len(keys) == 2
            assert [(i["path"], i["group"]) for i in app.clips.values()] == [
                (str(clip), str(folder)), (str(loose), str(loose.parent))]
            root.deiconify()
            root.update()
            app.tree.focus_force()
            root.update()
            root.withdraw()
            root.update()
            app.tree.selection_set(keys[0])
            root.update()
            assert app.detail.get() == str(clip)
            app.tree.event_generate("<Control-a>")
            root.update()
            assert app.tree.selection() == keys
            with patch("synco_core.DEFAULT_FPS", 50):
                app.results = [dict(path=str(clip), start=0, info={"has_video": False})]
                app.update_auto_fps()
                assert app.fps.get() == "Auto (50)"
                with (patch("synco_app.filedialog.asksaveasfilename", return_value="cut.xml"),
                      patch.object(app, "start_worker", side_effect=lambda label, work, done: work()),
                      patch("synco_core.export_xmeml") as export,
                      patch("synco_app.ET.parse")):
                    app.export()
                    assert export.call_args.args[2] == 50
            with patch.object(app, "sync") as sync_action:
                app.sync_button.configure(command=sync_action)
                app.tree.event_generate("<Return>")
                sync_action.assert_called_once()
                app.busy = True
                app.update_controls()
                app.tree.event_generate("<Return>")
                app.tree.event_generate("<Delete>")
                root.update()
                sync_action.assert_called_once()
                assert app.tree.selection() == keys
            app.busy = False
            app.update_controls()
            app.tree.event_generate("<Delete>")
            root.update()
            assert not app.tree.get_children() and not app.clips and not app.detail.get()
    finally:
        root.destroy()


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
        assert run("-o", out, media, copy).returncode == 0 and out.is_file()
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
            last_row, error = locked.stdout.splitlines()[-2:]
            assert last_row.endswith("\tsynced") and out.name in error


if __name__ == "__main__":
    began = time.perf_counter()
    assert _pathurl(Path(r"\\nas01\projects\cam A\C0001.MP4")) == "file://nas01/projects/cam%20A/C0001.MP4"
    test_offsets()
    test_media()
    test_drift()
    test_components()
    test_recorder_clock_placement()
    test_recorder_blocks()
    test_batch()
    test_single_camera()
    test_track_layout()
    test_gui_groups()
    test_gui_feedback()
    test_gui_timeline()
    test_gui_drop_keys()
    test_export_rates()
    test_recorder_media()
    test_audio_channel_selection()
    test_cli()
    test_false_accepts()
    test_clock_rates()
    test_weak_drift()
    test_partial_overlap()
    test_split()
    test_reverb()
    test_loop()
    test_hum()
    print(f"Runtime {time.perf_counter() - began:.2f} s")
    print("ALL OK")
