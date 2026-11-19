# SPDX-License-Identifier: GPL-3.0-or-later
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import aaf2
import opentimelineio as otio
import numpy as np

from synco_core import (EXPORTERS, FFMPEG, build_tracks, export_aaf, export_edl,
                        export_fcpxml, export_otio, export_xmeml, sync)


def make_media(root):
    def ff(*args):
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", *args], check=True)

    for folder in ("Recorder", "Wide", "Handheld"):
        (root / folder).mkdir()
    recorder = root / "Recorder" / "Recorder mix.wav"
    ff("-f", "lavfi", "-i", "anoisesrc=r=16000:d=19:seed=193:a=0.3", "-ac", "2", recorder)
    paths = []
    for folder, name, start, channels in (("Wide", "Long take 01", 1, 1), ("Wide", "Cutaway", 10, 1),
                                          ("Handheld", "Side", 4, 2)):
        path = root / folder / (name + ".mov")
        ff("-f", "lavfi", "-i", "color=s=96x64:r=30000/1001", "-ss", str(start), "-i", recorder,
           "-t", "5", "-ac", str(channels), "-c:v", "mpeg4", "-c:a", "pcm_s16le",
           "-timecode", "02:10:00;04", path)
        paths.append(path)
    results = sync([*paths, recorder])
    for result, start in zip(results, (1, 10, 4, 0)):
        assert abs(result["start"] - start) < 0.02, result["path"]
    return results


def expected(track):
    return [(Path(c["result"]["path"]).name, c["start"], c["end"]) for c in track["clips"]]


def check_xml(path, plan):
    media = ET.parse(path).find("sequence/media")
    nodes = [(parent.tag, t) for parent in media for t in parent.findall("track")]
    assert len(nodes) == len(plan)
    for (kind, node), track in zip(nodes, plan):
        assert kind == track["kind"] and node.find("name") is None
        items = node.findall("clipitem")
        assert [(i.findtext("name"), int(i.findtext("start")), int(i.findtext("end"))) for i in items] == expected(track)
        for item, clip in zip(items, track["clips"]):
            assert int(item.findtext("sourcetrack/trackindex")) == (track["channel"] or 1)
            assert int(item.findtext("out")) == clip["out"]


def check_fcp(path, plan, names, rate, source_count):
    def seconds(value):
        assert re.fullmatch(r"-?\d+(?:/[1-9]\d*)?s", value), value
        return Fraction(value[:-1])

    xml = ET.parse(path)
    assert xml.getroot().get("version") == "1.10"
    seq = xml.find("./library/event/project/sequence")
    fmt = xml.find(f"./resources/format[@id='{seq.get('format')}']")
    assert seconds(fmt.get("frameDuration")) == 1 / rate
    assets = {a.get("id"): a for a in xml.findall("resources/asset")}
    items = seq.findall("spine/gap/asset-clip")
    assert len(xml.findall(".//asset-clip")) == len(items) == source_count
    by_uri = {assets[i.get("ref")].find("media-rep").get("src"): i for i in items}
    sound_lanes = {}
    for index, track in enumerate(plan, 1):
        name = names.get(track["id"], track["name"])
        for clip in track["clips"]:
            result = clip["result"]
            item = by_uri[Path(result["path"]).as_uri()]
            asset = assets[item.get("ref")]
            assert seconds(item.get("offset")) * rate == clip["start"]
            assert seconds(item.get("duration")) * rate == clip["end"] - clip["start"]
            assert seconds(item.get("start")) == seconds(asset.get("start")) + clip["in"] / rate
            video = result["info"]["has_video"]
            assert asset.get("hasVideo") == str(int(video))
            assert item.get("srcEnable") == ("all" if video else "audio")
            if track["kind"] == "video":
                assert int(item.get("lane")) == index and item.get("videoRole") == name
                continue
            if not video:
                lane = sound_lanes.setdefault((track["group"], track["lane"]), -len(sound_lanes) - 1)
                assert int(item.get("lane")) == lane
            active = item.findall("audio-channel-source[@active='1']")
            roles = {int(ch.get("srcCh")): ch.get("role") for ch in active}
            assert len(active) == result["info"]["channels"]
            assert roles[track["channel"]] == "dialogue." + name
            assert item.get("audioRole") == roles[1]


def check_otio(path, plan, names, rate):
    timeline = otio.adapters.read_from_file(str(path))
    assert timeline.global_start_time.value == 3600 * round(rate)
    assert timeline.global_start_time.rate == float(rate)
    for track, saved in zip(plan, timeline.tracks, strict=True):
        assert saved.name == names.get(track["id"], track["name"]) and saved.kind.lower() == track["kind"]
        got = []
        for item in saved:
            if isinstance(item, otio.schema.Gap):
                continue
            span = item.range_in_parent()
            got.append((item.name, span.start_time.value, span.end_time_exclusive().value))
        assert got == expected(track)
        for item, clip in zip(saved.find_clips(), track["clips"], strict=True):
            r = clip["result"]
            assert item.media_reference.target_url == Path(r["path"]).as_uri()
            assert item.media_reference.available_range.duration.value == round(r["info"]["duration"] * rate)
            meta = item.metadata["synco"]
            assert (meta["group"], meta["confidence"], meta["component"]) == (r["group"], r["confidence"], r["component"])


def check_aaf(path, plan, names, rate):
    with aaf2.open(str(path)) as file:
        assert not list(file.content.essencedata)
        comp, = file.content.compositionmobs()
        assert comp.name == "Format test"
        for slot, track in zip(comp.slots, plan, strict=True):
            assert slot.name == names.get(track["id"], track["name"]) and slot.edit_rate == rate
            assert slot.media_kind == ("Picture" if track["kind"] == "video" else "Sound")
            cursor, got = 0, []
            for item in slot.segment.components:
                if isinstance(item, aaf2.components.SourceClip):
                    got.append((item.mob.name, cursor, cursor + item.length))
                    assert isinstance(item.mob, aaf2.mobs.MasterMob)
                    assert item.slot["PhysicalTrackNumber"].value == (track["channel"] or 1)
                    source = item.slot.segment.mob
                    clip = track["clips"][len(got) - 1]
                    assert source.descriptor["Locator"][0]["URLString"].value == Path(clip["result"]["path"]).as_uri()
                else:
                    assert isinstance(item, aaf2.components.Filler)
                cursor += item.length
            assert cursor == slot.segment.length and got == expected(track)


def check_edl(paths, plan, names, rate):
    base = round(rate)
    drop = base // 15 if rate.denominator == 1001 and base in (30, 60) else 0

    def frames(tc):
        assert bool(";" in tc) == bool(drop)
        h, m, s, f = map(int, re.split("[:;]", tc))
        assert not (drop and m % 10 and s == 0 and f < drop)
        minutes = 60 * h + m
        return (minutes * 60 + s) * base + f - drop * (minutes - minutes // 10)

    selected = [t for t in plan if t["kind"] == "video" or t["name"] == "Recorder A1"]
    hour = base * 3600 - drop * 54
    for path, track in zip(paths, selected, strict=True):
        name = names.get(track["id"], track["name"])
        assert path.name == "test_" + name.replace("/", "_") + ".edl"
        lines = path.read_text(encoding="utf-8").splitlines()
        assert lines[0].endswith(name) and lines[1] == "FCM: " + ("DROP FRAME" if drop else "NON-DROP FRAME")
        events = [line.split() for line in lines if line[:1].isdigit()]
        for index, (event, clip) in enumerate(zip(events, track["clips"], strict=True), 1):
            number, reel, kind, cut, sin, sout, rin, rout = event
            source = Path(clip["result"]["path"])
            assert int(number) == index and cut == "C" and reel == re.sub("[^A-Z0-9]", "", source.stem.upper())[:8]
            assert f"* FROM CLIP NAME: {source.name}" in lines and f"* SOURCE FILE: {source}" in lines
            assert frames(rin) == hour + clip["start"] and frames(rout) == hour + clip["end"]
            assert frames(sout) - frames(sin) == clip["out"] - clip["in"]
            if kind == "V":
                native_frames = (2 * 3600 + 10 * 60) * 30 + 4 - 2 * (130 - 13)
                assert frames(sin) == round(native_frames * rate / Fraction(30000, 1001))


def round_trip(root, results, fps, rate):
    plan = build_tracks(results, fps)
    assert [t["name"] for t in plan] == ["Wide", "Handheld", "Recorder A1", "Recorder A2",
                                         "Wide A1", "Handheld A1", "Handheld A2"]
    names = {plan[0]["id"]: "Main/Wide", plan[2]["id"]: "Boom ISO"}
    checks = {export_xmeml: check_xml, export_fcpxml: check_fcp, export_otio: check_otio,
              export_aaf: check_aaf, export_edl: check_edl}
    for ext, exporter in EXPORTERS.values():
        path = root / ("test" + ext)
        outputs = exporter(results, path, fps, "Format test", names)
        if exporter is export_xmeml:
            check_xml(path, plan)
        elif exporter is export_fcpxml:
            check_fcp(path, plan, names, rate, len(results))
        else:
            checks[exporter](outputs if exporter is export_edl else path, plan, names, rate)


def test_lanes(results):
    first = results[0]
    clips = [dict(first, start=t) for t in (0, 1, 4.8)]
    tracks = build_tracks([*clips, dict(results[-1], group=first["group"])], 25)
    assert len({t["id"] for t in tracks}) == len(tracks)
    assert [t["name"] for t in tracks[:2]] == ["Wide V1", "Wide V2"]
    assert [(c["start"], c["end"]) for c in tracks[0]["clips"]][0] == (0, 120)
    assert tracks[0]["clips"][0]["out"] == 120 and tracks[1]["clips"][0]["start"] == 25
    assert [t["name"] for t in tracks[-2:]] == ["Wide A1 L1", "Wide A1 L2"]


def test_fcp_channel_selection(root, stereo):
    # Reusing a file creates distinct edits, even when one edit has its picture muted.
    results = [dict(stereo, start=0), dict(stereo, start=1)]
    tracks = build_tracks(results, 25)
    skip = {t["id"] for t in tracks if (t["kind"] == "video" and t["lane"] == 1) or t["channel"] == 1}
    path = root / "selection.fcpxml"
    export_fcpxml(results, path, 25, skip=skip)
    xml = ET.parse(path)
    assert len(xml.findall("resources/asset")) == 1
    items = xml.findall(".//asset-clip")
    assert [(i.get("offset"), i.get("srcEnable"), i.get("lane")) for i in items] == [
        ("0s", "all", "1"), ("1s", "audio", "-1")]
    for item in items:
        channels = item.findall("audio-channel-source")
        assert [(ch.get("srcCh"), ch.get("active")) for ch in channels] == [("1", "0"), ("2", "1")]
        assert item.get("audioRole") == channels[1].get("role")


def test_edl_boundaries(root, results):
    for base, rate, drop in ((30, 30000 / 1001, 2), (60, 60000 / 1001, 4)):
        starts = [base * 60 - 1, base * 60, base * 600 - 9 * drop]
        clips = [dict(results[0], group=f"Camera {i}", start=start / rate) for i, start in enumerate(starts)]
        plan = build_tracks(clips, rate)
        names = {t["id"]: "Preview" for t in plan if t["kind"] == "video"}
        paths = export_edl(clips, root / "boundary.edl", rate, names=names)
        assert [p.stem for p in paths] == ["boundary_Preview", "boundary_Preview_2", "boundary_Preview_3"]
        record = [next(s.split()[-2] for s in p.read_text().splitlines() if s.startswith("001")) for p in paths]
        assert record == [f"01:00:59;{base - 1:02}", f"01:01:00;{drop:02}", "01:10:00;00"]


def test_drift_formats(root):
    from test_synco import speech, wav

    sr, rate = 8000, 25
    ref, camera = root / "Recorder" / "clock.wav", root / "Wide" / "drift.wav"
    source = speech(np.random.default_rng(802), 300, sr)
    grid = np.arange(len(source))
    wav(ref, source, sr)
    wav(camera, np.interp(3 * sr + grid[:296 * sr] * 1.000080, grid, source), sr)
    from synco_tools import media_groups
    groups = media_groups([ref, camera])
    results = sync(groups, groups=groups)
    stable, drifted = results
    assert stable["drift_ppm"] is None and abs(drifted["drift_ppm"] - 80) < 10
    assert abs(drifted["start"] - stable["start"] - 3) < .002
    slow = 1 / (1 + drifted["drift_ppm"] / 1e6)
    for fix in (True, False):
        length = round(296 * rate / (slow if fix else 1))
        for ext, exporter in EXPORTERS.values():
            path = root / ("drift" + ext)
            if fix or ext == ".aaf":
                paths = exporter(results, path, rate, drift_fix=fix)
            else:
                subprocess.run([sys.executable, Path(__file__).with_name("synco_core.py"), "--no-drift-fix",
                                "--force", "-o", path, ref, camera], check=True, capture_output=True)
                paths = sorted(root.glob("drift_*.edl"))
            if ext == ".xml":
                for item in ET.parse(path).findall(".//clipitem"):
                    changed = item.findtext("name") == camera.name and fix
                    effect = item.find("filter/effect[effectid='timeremap']")
                    assert (effect is not None) == changed
                    if changed:
                        assert abs(float(effect.findtext("parameter[parameterid='speed']/value")) / 100 - slow) < 1e-8
                    if item.findtext("name") == camera.name:
                        assert int(item.findtext("end")) - int(item.findtext("start")) == length
                        assert int(item.findtext("out")) == int(item.findtext("duration")) == length
            elif ext == ".fcpxml":
                for item in ET.parse(path).findall(".//asset-clip"):
                    pts = item.findall("timeMap/timept")
                    assert len(pts) == (2 if item.get("name") == camera.name and fix else 0)
                    if pts:
                        def delta(attr):
                            return Fraction(pts[1].get(attr)[:-1]) - Fraction(pts[0].get(attr)[:-1])
                        assert abs(delta("value") / delta("time") - slow) < 1e-8
                    if item.get("name") == camera.name:
                        assert Fraction(item.get("duration")[:-1]) * rate == length
            elif ext == ".otio":
                timeline = otio.adapters.read_from_file(str(path))
                for item in timeline.find_clips():
                    assert len(item.effects) == int(item.name == camera.name and fix)
                    if item.effects:
                        assert isinstance(item.effects[0], otio.schema.LinearTimeWarp)
                        assert abs(item.effects[0].time_scalar - slow) < 1e-8
                    if item.name == camera.name:
                        assert item.range_in_parent().duration.value == length
            elif ext == ".edl":
                for output in paths:
                    lines = output.read_text().splitlines()
                    motion = [line.split() for line in lines if line.startswith("M2 ")]
                    is_camera = f"* FROM CLIP NAME: {camera.name}" in lines
                    assert len(motion) == int(is_camera and fix)
                    if is_camera:
                        event = next(line.split() for line in lines if line.startswith("001"))
                        def frames(text):
                            h, m, s, f = map(int, text.split(":"))
                            return ((h * 60 + m) * 60 + s) * rate + f
                        assert frames(event[-1]) - frames(event[-2]) == length
                    if motion:
                        assert abs(float(motion[0][2]) / rate - slow) < 1e-8 and motion[0][3] == event[4]
            else:
                with aaf2.open(str(path)) as f:
                    comp, = f.content.compositionmobs()
                    clip = comp.slots[1].segment.components[-1]
                    assert clip.length == 296 * rate and isinstance(clip, aaf2.components.SourceClip)
    for ppm in (None, -4.99, 0, 4.99):
        c = build_tracks([dict(drifted, drift_ppm=ppm)], rate, drift_fix=True)[0]["clips"][0]
        assert c["speed"] == 1 and c["end"] - c["start"] == 296 * rate


def test_cli(root, results):
    def cli(*args):
        return subprocess.run([sys.executable, Path(__file__).with_name("synco_core.py"), *args,
                               results[0]["path"], results[-1]["path"]], capture_output=True, text=True)

    out = root / "cli.OTIO"
    assert cli("-o", out).returncode == 0 and len(otio.adapters.read_from_file(str(out)).tracks) == 4
    out = root / "timeline.export"
    assert cli("-o", out).returncode == 0 and ET.parse(out).getroot().tag == "xmeml"
    assert cli("-o", out, "--format", "fcpxml", "--force").returncode == 0
    assert ET.parse(out).getroot().tag == "fcpxml"
    edl = root / "cli.edl"
    assert cli("--format", "edl", "-o", edl).returncode == 0
    outputs = sorted(root.glob("cli_*.edl"))
    assert len(outputs) == 2 and not edl.exists()
    outputs[1].write_text("keep")
    rejected = cli("-o", edl)
    assert rejected.returncode and "Matching" not in rejected.stderr and outputs[1].read_text() == "keep"
    assert cli("-o", edl, "--force").returncode == 0 and outputs[1].read_text().startswith("TITLE:")


if __name__ == "__main__":
    began = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="synco formats ") as folder:
        root = Path(folder)
        os.environ["SYNCO_CACHE_DIR"] = str(root / "cache")
        for ext, exporter in EXPORTERS.values():
            for results in ([], [dict(start=None)]):
                try:
                    exporter(results, root / ("empty" + ext), 25)
                except ValueError as exc:
                    assert str(exc) == "No synced clips to export"
                else:
                    assert False, exporter
        assert not list(root.iterdir())
        results = make_media(root)
        test_lanes(results)
        test_fcp_channel_selection(root, results[2])
        test_edl_boundaries(root, results)
        for fps, rate in [(29.97, Fraction(30000, 1001)), (25, Fraction(25)), (59.94, Fraction(60000, 1001))]:
            round_trip(root, results, fps, rate)
        test_cli(root, results)
        test_drift_formats(root)
    print(f"Runtime {time.perf_counter() - began:.2f} s")
    print("ALL OK")
