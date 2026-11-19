# SPDX-License-Identifier: GPL-3.0-or-later
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime, timezone
from fractions import Fraction
from itertools import islice
from pathlib import Path, PureWindowsPath
from typing import NamedTuple
from urllib.parse import quote
from uuid import uuid4

import numpy as np

import synco_cache

__version__ = "0.1.0"


def _executable(name):
    if getattr(sys, "frozen", False):
        for folder in (Path(sys.executable).parent, getattr(sys, "_MEIPASS", None)):
            if folder:
                binary = Path(folder) / (name + ".exe" if os.name == "nt" else name)
                if binary.is_file():
                    return str(binary)
    found = shutil.which(name)
    directory = os.environ.get("SYNCO_FFMPEG_DIR")
    return found or (shutil.which(name, path=directory) if directory else None)


FFMPEG = _executable("ffmpeg")
FFPROBE = _executable("ffprobe")
DEFAULT_FPS = 25
MEDIA_EXTS = set(".mp4 .mov .mxf .mts .m2ts .avi .mkv .wav .mp3 .m4a .aac .flac .aif .aiff".split())


def require_ffmpeg() -> None:
    if not (FFMPEG and FFPROBE):
        raise RuntimeError("ffmpeg/ffprobe not found on PATH or in SYNCO_FFMPEG_DIR")


_worker = threading.local()
_LOAD_BYTES = 1536 * 1024 ** 2


class _AnalysisPool:
    def __init__(self, workers):
        self.workers = workers
        self.executor = ThreadPoolExecutor(workers, initializer=setattr, initargs=(_worker, "pool", self))
        self.condition = threading.Condition()
        self.processes = set()
        self.decode_activity = {}
        self.detailed = False
        self.stopped = False
        self.loading = 0

    def check(self):
        if self.stopped:
            raise RuntimeError("Sync cancelled")

    @contextmanager
    def reserve(self, size):
        size = min(_LOAD_BYTES, max(1, size))
        with self.condition:
            self.condition.wait_for(lambda: self.stopped or self.loading + size <= _LOAD_BYTES)
            self.check()
            self.loading += size
        try:
            yield
        finally:
            with self.condition:
                self.loading -= size
                self.condition.notify_all()

    def ordered(self, fn, jobs, progress):
        jobs = iter(jobs)
        pending = deque()
        def submit(job):
            if not pending:
                progress(job, False)
            pending.append((job, self.executor.submit(fn, job)))

        for job in islice(jobs, self.workers):
            submit(job)
        while pending:
            job, future = pending.popleft()
            while not wait((future,), timeout=.2).done:
                progress(job, True)
            yield future.result()
            if pending:
                progress(pending[0][0], False)
            for job in islice(jobs, 1):
                submit(job)

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if kind is not None:
            with self.condition:
                self.stopped = True
                self.condition.notify_all()
                for proc in self.processes:
                    with suppress(OSError):
                        proc.kill()
        self.executor.shutdown(wait=kind is None, cancel_futures=True)


def _run(args):
    require_ffmpeg()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    pool = getattr(_worker, "pool", None)
    if pool is None:
        proc = subprocess.run(args, capture_output=True, creationflags=flags)
        stdout, stderr = proc.stdout, proc.stderr
    else:
        with pool.condition:
            pool.check()
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
            pool.processes.add(proc)
        try:
            with proc:
                stdout, stderr = proc.communicate()
        finally:
            with pool.condition:
                pool.processes.discard(proc)
    if proc.returncode:
        raise RuntimeError(stderr.decode(errors="replace").strip() or f"{args[0]} failed")
    return stdout


def _number(value):
    try:
        number = float(Fraction(str(value)))
        return number if number > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _utc(value):
    if value:
        with suppress(ValueError, TypeError, OverflowError):
            dt = value if isinstance(value, datetime) else datetime.fromisoformat(value.split(";", 1)[0])
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _family(path):
    name = Path(path).stem.upper()
    for pattern, label in ((r"^(GX|GH|GP)\d{6}$", "GoPro"), (r"^GOPR\d{4}", "GoPro"),
                           (r"^C\d{4}$", "Sony"), (r"^MVI_", "Canon MVI"), (r"^DJI_", "DJI"),
                           (r"^(PXL|IMG|VID)_", name[:3]), (r"^ZOOM\d+", "ZOOM"),
                           (r"^TASCAM|^DR[-_]?\d+", "Tascam"), (r"_TR(?:\d+|LR)$", "Recorder tracks")):
        if re.search(pattern, name):
            return "GoPro " + name[:2] if label == "GoPro" and name[:2] in ("GX", "GH") else label


def _device_tags(tags, values):
    def tag(*keys):
        return next((tags[k].strip() for k in keys if tags.get(k, "").strip()), None)

    make = tag("com.apple.quicktime.make", "com.android.manufacturer", "make", "manufacturer")
    model = tag("com.apple.quicktime.model", "com.android.model", "model")
    encoder = tag("encoder")
    if not (make or model):
        evidence = " ".join(values)
        models = re.finditer(r"\b(GoPro|DJI|Sony|Zoom|Tascam)\b(?:[\s_:-]+(HERO\s*\d+\w*|H\d\w*|F\d\w*|DR-?\d+\w*|XAVC))?", evidence, re.I)
        match = max(models, key=lambda m: bool(m[2]), default=None)
        if match:
            make = {"gopro": "GoPro", "dji": "DJI", "zoom": "ZOOM"}.get(match[1].lower(), match[1].title())
            model = match[2].upper() if match[2] else None
        elif re.search(r"\bXAVC\b", evidence, re.I):
            make, model = "Sony", "XAVC"
        elif any(k.startswith("com.samsung.") for k in tags):
            make = "Samsung"
    brands = {"gopro": "GoPro", "dji": "DJI", "samsung": "Samsung", "sony": "Sony", "apple": "Apple",
              "canon": "Canon", "zoom": "ZOOM", "tascam": "Tascam"}
    return brands.get((make or "").casefold(), make), model, encoder


def recording_time(info):
    duration = info.get("duration") or 0
    modified = _mtime(info["path"])
    created = _utc(info.get("creation_time"))
    if created:
        stamp = created.timestamp()
        return (stamp - duration, "creation_time_end") if modified is not None and abs(stamp - modified) <= 2 else (stamp, "creation_time")
    date = info.get("origination_date")
    midnight = _utc(date)
    if midnight:
        reference, rate = info.get("time_reference"), info.get("sample_rate")
        if rate and reference is not None and 0 < reference < 86400 * rate:
            return midnight.timestamp() + reference / rate, "bwf"
        stamp = _utc(f"{date}T{info.get('origination_time')}")
        if stamp:
            return stamp.timestamp(), "bwf"
        if reference == 0:
            return midnight.timestamp(), "bwf"
    tc = re.fullmatch(r"(\d\d):(\d\d):(\d\d)[:;](\d\d)", info.get("timecode") or "")
    if tc and info.get("fps") and (midnight or modified):
        h, m, s, f = map(int, tc.groups())
        if h < 24 and m < 60 and s < 60 and f < math.ceil(info["fps"]) and (h or m or s):
            day = midnight or datetime.fromtimestamp(modified, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            tod = h * 3600 + m * 60 + s + f / info["fps"]
            # A file modification date alone cannot distinguish preset sequence TC from a wall clock.
            if midnight or abs(day.timestamp() + tod + duration - modified) < 120:
                return day.timestamp() + tod, "timecode"
    return (modified - duration, "mtime") if modified is not None else (None, None)


def device_labels(groups):
    groups = list(dict.fromkeys(groups))
    labels = {g: PureWindowsPath(g).name or g for g in groups}
    counts = Counter(label.casefold() for label in labels.values())
    for g, label in labels.items():
        if counts[label.casefold()] > 1:
            peers = [p for p in groups if (PureWindowsPath(p).name or p).casefold() == label.casefold()]
            try:
                labels[g] = os.path.relpath(g, os.path.commonpath(peers))
            except ValueError:
                labels[g] = g
    return labels


def detect_devices(infos):
    infos = list(infos.values() if isinstance(infos, dict) else infos)
    assigned, labels, counts = {}, {}, Counter()
    used = {Path(i["group"]).name.casefold() for i in infos if i.get("group")}
    evidence, families = [], {}
    for info in infos:
        path = info["path"]
        make, model = info.get("make"), info.get("model")
        family = info.get("file_family") or _family(path)
        label = model if model and make and model.lower().startswith(make.lower()) else " ".join(filter(None, (make, model)))
        kind = "Camera" if info.get("has_video") else "Audio"
        serial = info.get("serial") or ""
        if label and family and (not info.get("group") or info.get("auto_device")):
            families.setdefault((kind, family), set()).add((label, serial))
        evidence.append((info, kind, family, label, serial))
    for info, kind, family, label, serial in evidence:
        if not label:
            candidates = families.get((kind, family), ())
            label, serial = next(iter(candidates)) if len(candidates) == 1 else (family, serial)
        signature = tuple(str(info.get(k)) for k in ("video_codec", "width", "height",
                                                      "fps", "sample_rate", "channel_layout", "channels"))
        key = (kind, label.casefold() if label else signature, serial)
        if group := info.get("group"):
            if info.get("auto_device"):
                labels[key] = group
        elif key in labels:
            group = labels[key]
        else:
            if not label:
                counts[kind] += 1
                while f"{kind} {counts[kind]}".casefold() in used:
                    counts[kind] += 1
                label = f"{kind} {counts[kind]}"
            group, suffix = label, 1
            while group.casefold() in used:
                suffix += 1
                group = f"{label} {suffix}"
            used.add(group.casefold())
            labels[key] = group
        assigned[info["path"]] = group
    return assigned


def _wave_ixml(path):
    if Path(path).suffix.lower() != ".wav":
        return {}
    with suppress(OSError, ValueError, ET.ParseError), open(path, "rb") as stream:
        header = stream.read(12)
        if header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
            return {}
        while len(chunk := stream.read(8)) == 8:
            size = int.from_bytes(chunk[4:], "little")
            if chunk[:4].lower() == b"ixml" and 0 < size <= 1024 * 1024:
                root = ET.fromstring(stream.read(size).rstrip(b"\\0"))
                return {e.tag.lower(): e.text.strip() for e in root.iter() if e.text and e.text.strip()}
            stream.seek(size + size % 2, 1)
    return {}


def probe(path) -> dict:
    data = json.loads(_run([FFPROBE, "-v", "error", "-print_format", "json",
                            "-show_streams", "-show_format", path]))
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), {})
    audios = [s for s in streams if s["codec_type"] == "audio"]
    audio = audios[0] if audios else {}
    channels = [int(s["channels"]) for s in audios]
    container = data.get("format", {})
    duration = _number(container.get("duration"))
    timecode = next((value for source in [video, *streams, container]
                     for key, value in source.get("tags", {}).items()
                     if key.lower() == "timecode" and value), None)
    sources = [container, video, *streams]
    tags = {k.casefold(): str(v) for source in reversed(sources) for k, v in source.get("tags", {}).items()}
    evidence = [str(v) for source in sources for k, v in source.get("tags", {}).items()
                if k.lower() in ("encoder", "handler_name", "originator", "encoded_by", "description", "comment", "ixml")]
    if extra := _wave_ixml(path):
        evidence.extend(extra.values())
        tags.update({k: v for k, v in extra.items() if k in ("make", "model", "manufacturer")})
        if "recorder_model" in extra:
            tags.setdefault("model", extra["recorder_model"])
    make, model, encoder = _device_tags(tags, evidence)
    reference = tags.get("time_reference")
    time_reference = int(reference) if str(reference).isdecimal() else None

    def start_time(stream):
        try:
            return float(stream["start_time"])
        except (KeyError, TypeError, ValueError):
            return None

    container_name = container.get("format_name")
    if container_name and container_name.startswith("mov,mp4"):
        container_name = "mov" if tags.get("major_brand", "").strip() == "qt" else "mp4"
    info = dict(path=str(path), duration=duration or max(_number(s.get("duration")) or 0.0
                                                         for s in (video, *audios)),
                has_video=bool(video), has_audio=bool(audio), make=make, model=model, encoder=encoder,
                serial=tags.get("serial_number") or tags.get("camera_serial_number"),
                creation_time=_utc(tags.get("creation_time")) or _utc(tags.get("com.apple.quicktime.creationdate")), origination_date=tags.get("origination_date") or tags.get("date"),
                origination_time=tags.get("origination_time") or (tags.get("creation_time") if time_reference is not None else None), file_family=_family(path),
                container=container_name, video_codec=video.get("codec_name"),
                video_duration=_number(video.get("duration")), video_frames=int(_number(video.get("nb_frames")) or 0),
                container_start=start_time(container),
                channel_layout=[s.get("channel_layout") for s in audios],
                fps=_number(video.get("avg_frame_rate")) or _number(video.get("r_frame_rate")),
                width=video.get("width"), height=video.get("height"),
                sample_rate=int(audio["sample_rate"]) if audio.get("sample_rate") else None,
                channels=sum(channels), audio_streams=channels, timecode=timecode,
                time_reference=time_reference, video_start=start_time(video),
                audio_starts=[start_time(s) for s in audios],
                audio_depth=int(_number(audio.get("bits_per_raw_sample"))
                                or _number(audio.get("bits_per_sample")) or 16) if audio else None)
    info["record_start"], info["record_source"] = recording_time(info)
    return info


def _band_energy(samples, sr):
    size = 4096
    band = slice(math.ceil(100 * size / sr), int(3500 * size / sr) + 1)
    energy = 0.0
    pool = getattr(_worker, "pool", None)
    for pos in range(0, len(samples), size):
        if pool is not None:
            pool.check()
        block = samples[pos:pos + size]
        spectrum = np.fft.rfft(block - block.mean(dtype=np.float64), n=size)
        energy += np.sum(np.abs(spectrum[band]) ** 2)
    return energy


_AUDIO_SCORE_SECONDS = 600


def load_audio(path, sr=8000, *, info=None) -> np.ndarray:
    if info is None:
        info = probe(path)
    streams, video_start = info["audio_streams"], info["video_start"]
    offsets = [round((start - video_start) * sr) if start is not None and video_start is not None else 0
               for start in info["audio_starts"]]

    pool = getattr(_worker, "pool", None)
    duration = info.get("duration") or 0
    preview = min(duration, _AUDIO_SCORE_SECONDS) * len(streams) if streams != [1] else 0
    decoded = 0.

    def decode(index, channel=None, seconds=None):
        nonlocal decoded
        args = [FFMPEG, "-nostdin", "-v", "error", "-i", path, "-map", f"0:a:{index}",
                "-ar", str(sr), "-f", "f32le"]
        trim = max(0, -offsets[index])
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "audio.f32"
            if seconds is not None:
                filters = ["-af", "asetpts=N/SR/TB", "-t", str(seconds)]
                channels = streams[index]
            else:
                filters = ["-af", f"pan=mono|c0=c{channel}"]
                channels = 1
            if pool and pool.detailed:
                pool.decode_activity[str(path)] = output, 4 * channels * sr, decoded, duration + preview
            _run([*args, *filters, output])
            decoded += min(seconds or duration, duration)
            samples = np.fromfile(output, dtype="<f4")
            if seconds is not None:
                samples = samples.reshape(-1, channels)
            return samples[trim:]

    def padded(samples, index):
        padding = offsets[index]
        return np.pad(samples, (padding, 0)) if padding > 0 else samples

    if len(streams) == 1 and streams[0] == 1:
        samples = decode(0, channel=0)
        limit = max(0, round(_AUDIO_SCORE_SECONDS * sr) + min(0, offsets[0]))
        if (_band_energy(samples[:limit], sr) > 0 or
                (len(samples) > limit and _band_energy(samples, sr) > 0)):
            return padded(samples, 0)
    else:
        for seconds in (_AUDIO_SCORE_SECONDS, None):
            winner, best_energy = None, 0.0
            for index, channels in enumerate(streams):
                if seconds is None:
                    energies = [_band_energy(decode(index, channel=ch), sr) for ch in range(channels)]
                else:
                    samples = decode(index, seconds=seconds)
                    energies = [_band_energy(samples[:, ch], sr) for ch in range(channels)]
                    del samples
                channel = int(np.argmax(energies))
                if energies[channel] > best_energy:
                    winner, best_energy = (index, channel), energies[channel]
            if winner is not None:
                index, channel = winner
                return padded(decode(index, channel=channel), index)
    raise ValueError(f"No audio signal in the 100-3500 Hz band in {Path(path).name}")


def _fft_size(target):
    best = 1 << (target - 1).bit_length()
    five = 1
    while five < best:
        odd = five
        while odd < best:
            scale = ((target + odd - 1) // odd - 1).bit_length()
            best = min(best, odd << scale)
            odd *= 3
        five *= 5
    return best


def _taper(x, sr):
    count = min(sr // 10, len(x) // 4)
    if count:
        ramp = np.sin(np.linspace(0, np.pi / 2, count, dtype=np.float32)) ** 2
        x[:count] *= ramp
        x[-count:] *= ramp[::-1]
    return x


class _Clip:
    def __init__(self, samples, sr):
        self.samples = x = np.array(samples, dtype=np.float32, copy=True)
        self.energy = np.empty(0)
        if not len(x):
            return
        x -= x.mean(dtype=np.float64)
        full = x[:len(x) // sr * sr].reshape(-1, sr)
        energy = np.einsum("ij,ij->i", full, full) / sr
        tail = x[full.size:]
        if tail.size:
            energy = np.append(energy, np.dot(tail, tail) / tail.size)
        self.energy = energy
        rms = np.sqrt(energy)
        rms = np.maximum(rms, max(1e-8, 0.005 * rms.max(), 0.08 * np.percentile(rms, 90)))
        centers = np.arange(len(rms)) * sr + sr / 2
        centers[-1] = (len(rms) - 1) * sr + (tail.size or sr) / 2
        for pos in range(0, len(x), 16 * sr):
            block = x[pos:pos + 16 * sr]
            block /= np.interp(np.arange(pos, pos + len(block)), centers, rms)
        _taper(x, sr)

    def __len__(self):
        return len(self.samples)


def _windows(clip, sr):
    length = len(clip)
    width = length if length < 4 * sr else min(20 * sr, length // 2)
    last = length - width
    if not last:
        return width, [0]
    sums = np.r_[0.0, np.cumsum(clip.energy, dtype=np.float64)]
    times = np.minimum(np.arange(len(sums)) * sr, length)
    sums[-1] -= clip.energy[-1] * (times[-2] + sr - length) / sr

    def energy(starts):
        return np.interp(starts + width, times, sums) - np.interp(starts, times, sums)

    starts = [0, last]
    segments = min(4, length // width)
    for i in range(segments):
        left = max(width, i * length // segments)
        right = min(last - width, (i + 1) * length // segments - width)
        if right >= left:
            grid = np.r_[np.arange(left, right, sr), right]
            starts.append(int(grid[np.argmax(energy(grid))]))
    return width, sorted(starts, key=energy, reverse=True)


def _phat(x, n, sr):
    spectrum = np.fft.rfft(x, n).astype(np.complex64, copy=False)
    low, high = math.ceil(100 * n / sr), math.floor(3500 * n / sr) + 1
    spectrum[:low] = spectrum[high:] = 0
    band = spectrum[low:high]
    if not band.size:
        return spectrum
    magnitude = np.abs(band)
    # Bins below the broadband floor mostly contain leakage from the cut edges.
    floor = max(1e-12, 0.05 * np.percentile(magnitude[::max(1, len(band) // 8192)], 80))
    band /= np.maximum(magnitude, floor, out=magnitude)
    return spectrum


def _noise(cc):
    sample = cc[::max(1, len(cc) // 16384)]
    median = float(np.median(sample))
    mad = np.median(np.abs(sample - median), overwrite_input=True)
    return median, max(1e-12, 1.4826 * float(mad))


_CONFIDENCE_FLOOR = 13.0


def _peak(long, window, sr, cache):
    width = len(window)
    n = _fft_size(len(long) + 20 * sr - 1)
    if n not in cache:
        with cache.get("lock", nullcontext()):
            if n not in cache:
                cache[n] = _phat(long, n, sr)
    spectrum = _phat(_taper(window.copy(), sr)[::-1], n, sr)
    spectrum *= cache[n]
    cc = np.fft.irfft(spectrum, n).astype(np.float32, copy=False)
    del spectrum
    # Reversing the query puts negative and positive linear lags in one contiguous slice.
    support = min(2 * sr, (width + 1) // 2)
    first_lag = support - width
    cc = cc[support - 1:len(long) + width - support]
    np.abs(cc, out=cc)
    median, scale = _noise(cc)
    radius = round(0.3 * sr)
    peaks = []
    for _ in range(5):
        index = int(cc.argmax())
        value = float(cc[index])
        if value <= 0:
            break
        peaks.append((index + first_lag, value, (value - median) / scale))
        cc[max(0, index - radius):index + radius + 1] = 0
    return peaks


# Search successive four-minute lag ranges, usually at 1 kHz. The shared
# tail contains a full query window so cuts at block boundaries are searchable.
def _coarse_peaks(long, window, sr, cache):
    stride = max(1, min(sr // 1000, len(window) // 128))
    # Preserve high-pass material that has no usable low-frequency waveform.
    # Inspect several short frames so a pause in one frame cannot choose the band.
    size = min(1024, len(window))
    last = len(window) - size
    frames = np.stack([window[pos:pos + size] for pos in (0, last // 2, last)])
    power = (np.abs(np.fft.rfft(frames * np.hanning(size))) ** 2).sum(axis=0)
    low = math.ceil(100 * size / sr)
    band = power[low:math.floor(3500 * size / sr) + 1].sum()
    if power[low:size // (2 * stride) + 1].sum() < .02 * band:
        stride = 1
    rate = sr / stride
    block = min(math.ceil(len(long) / stride), int(240 * rate))
    tail = math.ceil(20 * rate)
    n = _fft_size(block + 2 * tail)
    key = ("blocks", stride)
    if key not in cache:
        with cache.get("lock", nullcontext()):
            if key not in cache:
                blocks = []
                step = block * stride
                for pos in range(0, len(long), step):
                    if pool := getattr(_worker, "pool", None):
                        pool.check()
                    part = long[pos:pos + step + tail * stride]
                    part = part[:len(part) // stride * stride].reshape(-1, stride).mean(axis=1)
                    blocks.append(_phat(part, n, rate))
                cache[key] = blocks
    query = window[:len(window) // stride * stride].reshape(-1, stride).mean(axis=1)
    spectrum = _phat(_taper(query, round(rate))[::-1], n, rate)
    support = min(round(2 * rate), (len(query) + 1) // 2)
    radius = round(.3 * rate)
    peaks = []
    for j, reference in enumerate(cache[key]):
        if pool := getattr(_worker, "pool", None):
            pool.check()
        origin = j * block
        first = support - len(query) if j == 0 else 0
        end = min(block, len(long) // stride - origin - support + 1)
        if end <= first:
            break
        zero = len(query) - 1
        cc = np.abs(np.fft.irfft(reference * spectrum, n)[zero + first:zero + end])
        median, scale = _noise(cc)
        for _ in range(5):
            index = int(cc.argmax())
            score = (float(cc[index]) - median) / scale
            # This lower cutoff only nominates lags for full-rate verification.
            if score < 6:
                break
            peaks.append(((origin + first + index) * stride, score))
            cc[max(0, index - radius):index + radius + 1] = 0
    return sorted(peaks, key=lambda hit: hit[1], reverse=True)[:5]


def _local(long, window, start, predicted, sr, spectra, fixed=False):
    width = len(window)
    margin = 2 * sr
    n = _fft_size(width + 2 * margin)
    if start not in spectra:
        spectra[start] = _phat(_taper(window.copy(), sr), n, sr).conj()
    left = predicted - margin
    right = min(len(long), predicted + width + margin)
    segment = np.zeros(n, dtype=np.float32)
    begin = max(0, left)
    segment[begin - left:right - left] = long[begin:right]
    _taper(segment[begin - left:right - left], sr)
    spectrum = _phat(segment, n, sr)
    spectrum *= spectra[start]
    cc = np.abs(np.fft.irfft(spectrum, n)[:2 * margin + 1])
    median, scale = _noise(cc)
    index = margin if fixed else int(cc.argmax())
    return left + index, (float(cc[index]) - median) / scale


def _splice(long, short, windows, missing, offset, sr, spectra, threshold):
    # A joined take can contain two independently corroborated, incompatible offsets.
    alternatives = []
    for start in missing:
        first = (start + sr - 1) // sr
        end = (start + len(windows[start])) // sr
        if end - first < 4:
            continue
        shape = short.energy[first:end]
        grid = np.lib.stride_tricks.sliding_window_view(long.energy, len(shape))
        distances = np.mean(np.abs(grid / np.maximum(grid.mean(axis=1, keepdims=True), 1e-16)
                                   - shape / max(shape.mean(), 1e-16)), axis=1)
        closest = int(distances.argmin())
        predicted = start + (closest - first) * sr
        if distances[closest] > 0.25 or abs(predicted - start - offset) <= sr:
            continue
        actual, score = _local(long.samples, windows[start], start, predicted, sr, spectra)
        other = actual - start
        if score >= threshold and abs(actual - predicted) < sr:
            if any(abs(other - pos) <= 0.010 * sr + 250e-6 * abs(start - prev)
                   for prev, pos in alternatives):
                return True
            alternatives.append((start, other))
    return False


def _match(a, b, sr, min_confidence, cache):
    swapped = len(a) < len(b)
    long, short = (b, a) if swapped else (a, b)
    if not len(short) or not short.energy.any() or not long.energy.any():
        return 0.0, 0.0, False
    width, starts = _windows(short, sr)
    threshold = max(_CONFIDENCE_FLOOR, min_confidence)
    lags = len(long) + width - 1
    # |N(0,1)| has median 0.6745 and MAD 0.3991.
    ceiling = 1.6 * (math.sqrt(2 * math.log(2 * lags)) - 0.6745) / (1.4826 * 0.3991)
    spectra = {}
    windows = {start: short.samples[start:start + width] for start in starts}
    segmented = len(long) >= 120 * sr
    for first in starts:
        if pool := getattr(_worker, "pool", None):
            pool.check()
        if segmented:
            candidates = _coarse_peaks(long.samples, windows[first], sr, cache)
            peaks = []
            for predicted, _ in candidates:
                lag, score = _local(long.samples, windows[first], first, predicted, sr, spectra)
                if all(abs(lag - p[0]) > .3 * sr for p in peaks):
                    peaks.append((lag, score, score))
            peaks.sort(key=lambda p: p[1], reverse=True)
        else:
            peaks = _peak(long.samples, windows[first], sr, cache)
        matches = []
        single = None
        for lag, value, primary_score in peaks:
            if segmented and primary_score < threshold:
                continue
            offset = lag - first
            offsets, scores = [offset], [primary_score]
            missing = set(starts) - {first}
            coverable = False
            for start in starts:
                predicted = offset + start
                if start == first or min(len(long) - predicted, predicted + width) < width / 2:
                    continue
                coverable = True
                actual, score = _local(long.samples, windows[start], start, predicted, sr, spectra)
                if score >= threshold and abs(actual - predicted) <= 0.010 * sr + 250e-6 * abs(start - first):
                    offsets.append(actual - start)
                    scores.append(score)
                    missing.remove(start)
            if len(scores) > 1:
                _, scores[0] = _local(long.samples, windows[first], first, lag, sr, spectra, fixed=True)
                strength = float(np.mean(scores))
                if strength >= min_confidence:
                    matches.append((strength, float(np.median(offsets)), missing))
            elif (not coverable and lag == peaks[0][0] and primary_score >= max(threshold, ceiling)
                  and (len(peaks) == 1 or value >= 2 * peaks[1][1])):
                single = offset, primary_score
        if matches:
            matches.sort(key=lambda match: match[0], reverse=True)
            score, offset, missing = matches[0]
            if any(other >= 0.75 * score and abs(pos - offset) > 0.3 * sr
                   for other, pos, _ in matches[1:]):
                return 0.0, 0.0, True
            if len(missing) >= 2 and _splice(long, short, windows, missing, offset, sr, spectra, threshold):
                return 0.0, 0.0, False
        elif single:
            offset, score = single
        else:
            continue
        return (-offset if swapped else offset) / sr, score, False
    return 0.0, 0.0, False


def find_offset(a, b, sr):
    rate = int(round(sr))
    offset, score, _ = _match(_Clip(a, rate), _Clip(b, rate), rate, _CONFIDENCE_FLOOR, {})
    return offset * rate / sr, score


def _mtime(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def _recorder_chain(entries, durations):
    chain = []
    previous, day = 0, 0
    for _, number, tod, local_start in sorted(entries):
        if previous - tod > 3600:
            day += 86400
        previous = tod
        origin = day + tod - local_start
        pos = bisect_left(chain, (origin, number))
        if pos:
            start, earlier = chain[pos - 1]
            if start + durations[earlier] - origin > 1:
                continue
        if pos < len(chain) and origin + durations[number] - chain[pos][0] > 1:
            continue
        chain.insert(pos, (origin, number))
    return chain


def _place_components(components, results):
    components.sort(key=lambda c: (min(record_order(results[i]) for i in c[2]), c[0]))
    durations, recorders = [], {}
    for number, (_, seed, starts) in enumerate(components):
        results[seed]["reference"] = True
        first = min(starts.values())
        clocked = []
        for i, start in starts.items():
            result = results[i]
            result.update(start=start - first, component=number, placement="audio")
            info = result["info"]
            if not info["has_video"] and info.get("time_reference") is not None and info.get("sample_rate"):
                clocked.append(i)
        durations.append(max(results[i]["start"] + results[i]["info"]["duration"] for i in starts))
        if clocked:
            i = max(clocked, key=lambda i: (i == seed, results[i]["info"]["duration"], -i))
            result = results[i]
            info = result["info"]
            tod = info["time_reference"] / info["sample_rate"]
            recorders.setdefault(result["group"], []).append(
                (result.get("record_start") or _mtime(result["path"]) or 0, number, tod, result["start"], result.get("record_source") == "bwf"))

    blocks, chained = [], set()
    for entries in recorders.values():
        dated = all(entry[4] for entry in entries)
        chain = _recorder_chain([(stamp, n, stamp if dated else tod, start)
                                 for stamp, n, tod, start, _ in entries], durations)
        if len(chain) > 1:
            blocks.append(chain)
            chained.update(number for _, number in chain)

    blocks.sort()
    blocks.extend([(0, n)] for n in range(len(components)) if n not in chained)
    def times(block):
        anchors = {}
        for origin, n in block:
            for i in components[n][2]:
                r = results[i]
                if r.get("record_start") is not None:
                    anchors.setdefault(r["group"], []).append(r["record_start"] - r["start"] - origin + block[0][0])
        return {g: float(np.median(v)) for g, v in anchors.items() if max(v) - min(v) <= 2}

    clocks = [times(block) for block in blocks]
    verified = {frozenset((a, b)) for component in range(len(components))
                for offsets in [times([(0, component)])]
                for a in offsets for b in offsets if a != b and abs(offsets[a] - offsets[b]) <= 2}
    intervals = {}
    for block in blocks:
        spans = []
        for origin, n in block:
            for i in components[n][2]:
                r = results[i]
                start = origin - block[0][0] + r["start"]
                spans.append((r["group"], start, start + r["info"]["duration"]))
        intervals[id(block)] = spans
    chains = []
    def block_order(item):
        block, offsets = item
        return min(offsets.values()) if offsets else min(record_order(results[i]) for _, n in block for i in components[n][2])

    for block, offsets in sorted(zip(blocks, clocks), key=block_order):
        length = max(origin - block[0][0] + durations[n] for origin, n in block)
        for chain in chains:
            positions = [position + t - u for _, old, position, _ in chain
                         for a, t in offsets.items() for b, u in old.items()
                         if a == b or frozenset((a, b)) in verified]
            if not positions or max(positions) - min(positions) > 2:
                continue
            position = float(np.median(positions))
            conflict = any(group == other and min(end + position, hi + p) - max(start + position, lo + p) > 1
                           for old_block, _, p, _ in chain for other, lo, hi in intervals[id(old_block)]
                           for group, start, end in intervals[id(block)])
            if position >= 0 and not conflict:
                chain.append((block, offsets, position, length))
                break
        else:
            chains.append([(block, offsets, 0, length)])

    cursor = 0.
    for chain in chains:
        for index, (block, _, position, length) in enumerate(chain):
            anchor, first = block[0]
            method = "timestamp" if index else "order" if cursor else "audio"
            for origin, number in block:
                for i in components[number][2]:
                    results[i]["start"] += cursor + position + origin - anchor
                    results[i]["placement"] = "clock" if number != first else method
                    if len(block) > 1:
                        results[i]["clock"] = number != first
        cursor += max(position + length for _, _, position, length in chain) + 10


def _clock_fit(parent, child, offset, sr, threshold):
    shift = round(offset * sr)
    first, last = max(0, -shift), min(len(child), len(parent) - shift)
    if last - first < 120 * sr:
        return offset, None
    width = 8 * sr
    offsets = []
    for pos in (first, last - width):
        ref = _Clip(parent.samples[pos + shift:pos + shift + width], sr)
        cam = _Clip(child.samples[pos:pos + width], sr)
        lag, score, repeated = _match(ref, cam, sr, threshold, {})
        if repeated or score < max(threshold, _CONFIDENCE_FLOOR):
            return offset, None
        offsets.append(shift / sr + lag)
    slope = (offsets[1] - offsets[0]) * sr / (last - width - first)
    return offsets[0] - slope * (first + width / 2) / sr, slope


def _analyze(path, group, sr, folder, pool, metadata=None):
    result = dict(path=str(path), group=group, info={}, start=None, confidence=None,
                  reference=False, nudge=0.0, manual=False, drift_ppm=None, placement=None, record_start=None, record_source=None)
    base = body = samples = None
    try:
        pool.check()
        if folder is not None:
            with suppress(OSError):
                revision = synco_cache.revision(path)
                base = synco_cache.entry(folder, path, sr)
                body = synco_cache.metadata(base, revision)
        if body:
            info = dict(body["info"], path=str(path))
        elif metadata is None:
            info = dict(probe(path))
        else:
            if metadata.get("error"):
                raise ValueError(metadata["error"])
            info = {k: v for k, v in metadata.items() if k not in ("group", "auto_device")}
        result["info"] = info
        if info.get("creation_time"):
            info["creation_time"] = _utc(info["creation_time"])
        result["record_start"], result["record_source"] = recording_time(dict(info, path=str(path)))
        if info["has_audio"]:
            duration = info["duration"]
            channels = max(info.get("audio_streams") or [1])
            # Include mono normalization and multichannel scoring buffers.
            size = max(2 * duration, 3 * channels * min(duration, _AUDIO_SCORE_SECONDS)) * sr * 4
            with pool.reserve(size if duration > 0 else _LOAD_BYTES):
                mono, envelope = synco_cache.arrays(base, body) if body else (None, None)
                if mono is None:
                    mono = load_audio(path, sr, info=info)
                    pool.check()
                    peaks = np.maximum.reduceat(np.abs(mono), np.arange(0, len(mono), sr // 20))
                    peak = peaks.max(initial=0)
                    envelope = (peaks / peak if peak else peaks).astype(np.float16)
                    if base:
                        with suppress(OSError):
                            synco_cache.save(base, revision, info, mono, envelope)
                result["envelope"] = envelope
                samples = _Clip(mono, sr)
                del mono
        elif base and not body:
            with suppress(OSError):
                synco_cache.save(base, revision, info, None, None)
        if body:
            with suppress(OSError):
                os.utime(base.with_suffix(".json"))
    except Exception as exc:
        result["error"] = str(exc)
    return result, samples


def sync(paths, progress=None, min_confidence=_CONFIDENCE_FLOOR, *, groups=None, cache=True,
         workers=None, cache_dir=None, cache_limit=synco_cache.DEFAULT_LIMIT, place_unmatched=True, detailed_progress=False, metadata=None) -> list[dict]:
    maximum = min(8, os.cpu_count() or 1)
    folder = synco_cache.directory(cache_dir) if cache else None
    with _AnalysisPool(maximum if workers is None else min(maximum, workers)) as pool:
        pool.detailed = bool(progress and detailed_progress)
        results = _sync(list(paths), progress, min_confidence, groups, folder, pool, place_unmatched, cache_limit, metadata)
    return results


def _sync(paths, progress, min_confidence, groups, folder, pool, place_unmatched, cache_limit, metadata):
    known = {Path(i["path"]): i for i in metadata or ()}
    group_keys = {Path(p): str(key) for p, key in (groups or {}).items()}
    total = len(paths) + math.comb(len(paths), 2)
    matched = 0

    def report(done, message):
        if progress is not None:
            progress(done, total + int(pool.detailed and folder is not None), message)

    results, audio = [], {}
    sr = 8000

    def analyze(path):
        group = group_keys.get(Path(path), str(Path(path).parent))
        return _analyze(path, group, sr, folder, pool, known.get(Path(path)))

    read_done = 0.
    def reading(path, waiting):
        nonlocal read_done
        fraction, detail = 0., ""
        if activity := pool.decode_activity.get(str(path)):
            output, stride, decoded, seconds = activity
            actual = decoded
            with suppress(OSError):
                actual += output.stat().st_size / stride
            if seconds:
                fraction = min(.999, actual / seconds)
                detail = f" - decoded {actual:.1f}s of {seconds:.1f}s"
        read_done = max(read_done, len(results) + fraction)
        report(read_done, f"Reading {Path(path).name} ({len(results)+1} of {len(paths)}){detail}")

    for i, (result, samples) in enumerate(pool.ordered(analyze, paths, reading)):
        results.append(result)
        if samples:
            audio[i] = samples

    if groups is None and len({Path(p).parent for p in paths}) == 1:
        infos = [dict(r["info"], path=r["path"]) for r in results]
        if any(i.get("container") or i.get("model") or i.get("make") for i in infos):
            devices = detect_devices(infos)
            for r in results:
                r["group"] = devices[r["path"]]
    single_camera = (len({results[i]["group"] for i in audio}) == 1
                     and all(results[i]["info"]["has_video"] for i in audio))
    remaining = set(audio)
    components, ambiguous = [], set()

    def recording_order(i):
        stamp = results[i].get("record_start")
        return stamp if stamp is not None else math.inf, i

    order = {i: recording_order(i) for i in audio}
    # Search recorder edges first. If two clips have direct matches and one
    # lies inside a recorder searched by the other, reuse those edges. Two
    # protruding clips may bridge a gap beyond either recorder's coverage.
    recorders = {i for i in audio if not results[i]["info"]["has_video"] and len(audio[i]) >= 120 * sr}
    direct, anchored, covered_by = {}, set(), {}
    if len(recorders) > 1:
        for ref in sorted(recorders):
            children = [i for i in audio if i not in recorders and len(audio[i]) <= len(audio[ref])]
            spectra = {"lock": threading.Lock()}

            def search(i):
                return i, _match(audio[ref], audio[i], sr, min_confidence, spectra)

            def searching(i, waiting):
                report(len(paths) + matched, f"Searching {Path(paths[ref]).name} for {Path(paths[i]).name}")

            for i, hit in pool.ordered(search, children, searching):
                matched += 1
                direct[ref, i] = hit
                offset, score, _ = hit
                if score:
                    anchored.add(i)
                    if 0 <= offset and offset * sr + len(audio[i]) <= len(audio[ref]):
                        covered_by[i] = ref
    while remaining:
        seed = min(remaining, key=lambda i: (-len(audio[i]), order[i]))
        remaining.remove(seed)
        starts = {seed: 0.0}
        scales = {seed: 1.0}
        frontier = [seed]
        while frontier and remaining:
            pairs, best = {}, {}

            def consider(parent, i, hit):
                offset, score, repeated = hit
                if repeated:
                    ambiguous.add(i)
                if score and (i not in best or score > best[i][0]):
                    best[i] = score, parent, offset

            for parent in frontier:
                for i in remaining:
                    if (not single_camera and results[i]["group"] == results[parent]["group"]
                            and results[i]["info"]["has_video"]
                            and results[parent]["info"]["has_video"]):
                        continue
                    if (parent, i) in direct:
                        consider(parent, i, direct[parent, i])
                        continue
                    if (i, parent) in direct:
                        offset, score, repeated = direct[i, parent]
                        consider(parent, i, (-offset, score, repeated))
                        continue
                    if (parent in anchored and i in anchored and
                            ((covered_by.get(parent), i) in direct or (covered_by.get(i), parent) in direct)):
                        continue
                    long = parent if len(audio[parent]) >= len(audio[i]) else i
                    pairs.setdefault(long, []).append((min(len(audio[parent]), len(audio[i])), parent, i))
            comparisons = matched + sum(len(edges) for edges in pairs.values())
            # Each remaining pair can only be matched once. Tighten the upper
            # bound each round so the displayed percentage never goes backwards.
            already_searched = sum(a in remaining and b in remaining for a, b in direct)
            total = len(paths) + comparisons + math.comb(len(remaining), 2) - already_searched

            def jobs():
                for edges in pairs.values():
                    spectra = {"lock": threading.Lock()}
                    for _, parent, i in sorted(edges):
                        yield parent, i, spectra

            def compare(job):
                parent, i, spectra = job
                return parent, i, _match(audio[parent], audio[i], sr, min_confidence, spectra)

            def matching(job, waiting):
                prefix = "Waiting for" if waiting else "Matching"
                report(len(paths) + matched,
                       f"{prefix} {Path(paths[job[1]]).name} ({matched + 1} of {comparisons})")

            for parent, i, hit in pool.ordered(compare, jobs(), matching):
                matched += 1
                consider(parent, i, hit)
            def fit(i):
                score, parent, offset = best[i]
                offset, slope = _clock_fit(audio[parent], audio[i], offset, sr, min_confidence)
                return i, score, parent, offset, slope

            def fitting(i, waiting):
                if waiting:
                    report(len(paths) + matched, f"Checking drift for {Path(paths[i]).name}")

            for i, score, parent, offset, slope in pool.ordered(fit, best, fitting):
                starts[i] = starts[parent] + offset * scales[parent]
                scales[i] = scales[parent] * (1 + (slope or 0))
                ppm = (scales[i] - 1) * 1e6
                if slope is not None and abs(ppm) >= 5:
                    results[i]["drift_ppm"] = ppm
                results[i]["confidence"] = score
            remaining.difference_update(best)
            frontier = list(best)
        # A clip that matched nothing is unsynced, not a timeline of its own.
        if len(starts) > 1:
            components.append((min(order[i] for i in starts), seed, starts))

    _place_components(components, results)
    if place_unmatched:
        anchors = {}
        for r in results:
            if r["start"] is not None and r.get("record_start") is not None:
                anchors.setdefault(r["group"], []).append(r)
        for r in results:
            stamp = r.get("record_start")
            if r["start"] is None and stamp is not None and r["group"] in anchors and r.get("info", {}).get("duration"):
                a = min(anchors[r["group"]], key=lambda a: abs(stamp - a["record_start"]))
                r.update(start=a["start"] + (stamp - a["record_start"]), component=a["component"], placement="timestamp")
        first = min((r["start"] for r in results if r["start"] is not None), default=0)
        if first < 0:
            for r in results:
                if r["start"] is not None:
                    r["start"] -= first
    for i in ambiguous:
        if results[i]["start"] is None:
            results[i]["ambiguous"] = True
    total = len(paths) + matched
    if folder is not None:
        # Eviction uses its own file counts inside the last unit of work.
        def trimming(n, count, message):
            if progress:
                progress(total + n / max(1, count), total + 1, f"{message} ({n} of {count})")
        synco_cache.trim(folder, cache_limit, trimming if pool.detailed else None)
    report(total + int(pool.detailed and folder is not None), "Finished")
    return results


def _tag(parent, name, value):
    ET.SubElement(parent, name).text = str(value)


class _FrameRate(NamedTuple):
    timebase: int
    ntsc: bool

    @property
    def fps(self):
        return self.timebase * 1000 / 1001 if self.ntsc else self.timebase

    @property
    def fraction(self):
        return Fraction(self.timebase * 1000, 1001) if self.ntsc else Fraction(self.timebase)


def _snap_rate(fps):
    rates = (_FrameRate(base, ntsc) for base in (24, 25, 30, 48, 50, 60, 100, 120)
             for ntsc in (False, True))
    return min(rates, key=lambda rate: abs(fps / rate.fps - 1))


def _rate(parent, frame_rate):
    rate = ET.SubElement(parent, "rate")
    _tag(rate, "timebase", frame_rate.timebase)
    _tag(rate, "ntsc", "TRUE" if frame_rate.ntsc else "FALSE")


def _video_format(parent, info, frame_rate):
    sample = ET.SubElement(parent, "samplecharacteristics")
    _rate(sample, frame_rate)
    _tag(sample, "width", info.get("width") or 1920)
    _tag(sample, "height", info.get("height") or 1080)
    _tag(sample, "pixelaspectratio", "square")


def _audio_format(parent, sr, depth=16):
    sample = ET.SubElement(parent, "samplecharacteristics")
    _tag(sample, "depth", depth)
    _tag(sample, "samplerate", sr or 48000)


def _pathurl(path):
    if str(path).startswith("\\\\"):
        path = PureWindowsPath(path)
    if path.drive.startswith("\\\\"):
        return "file:" + quote(path.as_posix(), safe="/")
    return "file://localhost/" + quote(path.as_posix().lstrip("/"), safe="/:")


def _timecode(parent, rate, value=None, seconds=0):
    base = rate.timebase
    if value:
        try:
            frame = _tc_frame(value, rate)
        except ValueError:
            value, frame = "00:00:00:00", 0
    else:
        frame = round(seconds * rate.fps)
        sec, f = divmod(frame, base)
        minutes, s = divmod(sec, 60)
        h, m = divmod(minutes, 60)
        value = f"{h:02}:{m:02}:{s:02}:{f:02}"
    tc = ET.SubElement(parent, "timecode")
    _rate(tc, rate)
    _tag(tc, "string", value)
    _tag(tc, "frame", frame)
    _tag(tc, "displayformat", "DF" if ";" in value else "NDF")


def _file_element(item, path, info, seq_rate, files):
    if path in files:
        ET.SubElement(item, "file", id=files[path])
        return
    file_id = files[path] = f"file-{len(files) + 1}"
    file = ET.SubElement(item, "file", id=file_id)
    _tag(file, "name", path.name)
    _tag(file, "pathurl", _pathurl(path))
    rate = _snap_rate(info["fps"]) if info["fps"] else seq_rate
    _rate(file, rate)
    _tag(file, "duration", round(info["duration"] * rate.fps))
    seconds = (info.get("time_reference") or 0) / info["sample_rate"] if info.get("sample_rate") else 0
    _timecode(file, rate, info.get("timecode"), seconds)
    media = ET.SubElement(file, "media")
    if info["has_video"]:
        _video_format(ET.SubElement(media, "video"), info, rate)
    if info["has_audio"]:
        audio = ET.SubElement(media, "audio")
        _audio_format(audio, info["sample_rate"], info.get("audio_depth") or 16)
        _tag(audio, "channelcount", info["channels"] or 1)


class _Placement(NamedTuple):
    num: int
    result: dict
    start: int
    end: int


def _speed(result, drift_fix):
    ppm = result.get("drift_ppm")
    return 1 / (1 + ppm / 1e6) if drift_fix and ppm is not None and abs(ppm) >= 5 else 1.0


def placement_status(result):
    return {"timestamp": "placed by file time (not audio-verified)", "clock": "placed by recorder clock",
            "order": "placed in recording order"}.get(result.get("placement"), "synced")


def record_order(result):
    stamp = result.get("record_start", result.get("info", {}).get("record_start"))
    return math.inf if stamp is None else stamp


def _plan_lanes(clips, fps, drift_fix):
    lanes = []
    tolerance = round(fps)
    for num, result in sorted(clips, key=lambda entry: (entry[1]["start"], record_order(entry[1]))):
        start = round(result["start"] * fps)
        end = start + round(result["info"]["duration"] * fps / _speed(result, drift_fix))
        lane = next((lane for lane in lanes if lane[-1].end <= start + tolerance and lane[-1].start < start), None)
        if lane is None:
            lane = []
            lanes.append(lane)
        elif lane[-1].end > start:
            lane[-1] = lane[-1]._replace(end=start)
        lane.append(_Placement(num, result, start, end))
    return lanes


def build_tracks(results, fps, *, drift_fix=False):
    groups, earliest = {}, {}
    for num, result in enumerate(results, 1):
        if "has_video" not in result.get("info", {}):
            continue
        key = result.get("group", str(Path(result["path"]).parent)), result["info"]["has_video"]
        clips = groups.setdefault(key, [])
        earliest[key] = min(earliest.get(key, math.inf), record_order(result))
        if result["start"] is not None:
            clips.append((num, result))
    rate = _snap_rate(fps)
    labels = device_labels(g for g, _ in groups)
    tracks = []
    for (group, video), clips in sorted(groups.items(), key=lambda pair: (pair[0][1], earliest[pair[0]])):
        lanes = _plan_lanes(clips, rate.fps, drift_fix)
        label = labels[group]
        channels = max((r["info"]["channels"] or 1 for _, r in clips if r["info"]["has_audio"]), default=0)
        for index, lane in enumerate(lanes):
            edits = []
            for _, r, start, end in lane:
                speed = _speed(r, drift_fix)
                source_frames = r["info"]["duration"] * rate.fps
                out = round(source_frames) if end - start == round(source_frames / speed) else round((end - start) * speed)
                edits.append(dict(result=r, start=start, end=end, speed=speed, **{"in": 0, "out": out}))
            for channel in range(0 if video else 1, channels + 1):
                if channel:
                    kind, code = "audio", "VA" if video else "A"
                    name = f"{label} A{channel}" + (f" L{index + 1}" if len(lanes) > 1 else "")
                    selected = [c for c in edits if c["result"]["info"]["has_audio"]
                                and channel <= (c["result"]["info"]["channels"] or 1)]
                else:
                    kind, code = "video", "V"
                    name = label + (f" V{index + 1}" if len(lanes) > 1 else "")
                    selected = edits
                tracks.append(dict(id=f"{group}|{code}|{index}|{channel}", kind=kind, group=group,
                                   lane=index, channel=channel, name=name, clips=selected))
    # xmeml serializes all picture tracks, then the recorder and camera audio tracks.
    return sorted(tracks, key=lambda track: track["kind"] == "audio")


def _export_tracks(results, fps, names, skip=None, drift_fix=True):
    tracks = build_tracks(results, fps, drift_fix=drift_fix)
    if skip:
        tracks = [track for track in tracks if track["id"] not in skip]
    if not tracks:
        raise ValueError("No synced clips to export")
    for track in tracks:
        if names and track["id"] in names:
            track["name"] = names[track["id"]]
    return tracks


def _sequence_size(results):
    groups = {}
    for r in results:
        info = r.get("info", {})
        if info.get("has_video"):
            group = groups.setdefault(r.get("group", str(Path(r["path"]).parent)), Counter())
            if r.get("start") is not None:
                group[info.get("width") or 1920, info.get("height") or 1080] += 1
    sizes = Counter()
    for group in groups.values():
        sizes.update(group)
    return max(sizes, key=sizes.get) if sizes else (1920, 1080)


def check_output_directory(directory, *, create=False):
    directory = Path(directory)
    probe = directory / (".synco-probe-" + uuid4().hex)
    try:
        if create:
            directory.mkdir(parents=True, exist_ok=True)
        with probe.open("xb"):
            pass
        probe.unlink()
    except PermissionError as exc:
        raise PermissionError(f"Cannot write to {directory}: permission denied") from exc


@contextmanager
def export_staging(directory):
    # tempfile.mkdtemp retries PermissionError on Windows when os.access misses an ACL.
    stage = Path(directory) / (".synco-stage-" + uuid4().hex)
    try:
        stage.mkdir(mode=0o700)
    except PermissionError as exc:
        raise PermissionError(f"Cannot write to {directory}: permission denied") from exc
    try:
        yield stage
    finally:
        shutil.rmtree(stage)


def _export_progress(callback, count, output):
    done = 0
    def advance(path=None):
        nonlocal done
        if callback:
            if path is None:
                callback(count, count, f"Exported - {Path(output).name}")
            else:
                callback(done, count, f"Writing {Path(output).name} - {Path(path).name}")
                done += 1
    return advance


def export_xmeml(results, out_path, fps, seq_name="Synco Multicam", names=None, *, skip=None, drift_fix=True, _tracks=None, progress=None) -> None:
    check_output_directory(Path(out_path).parent)
    results = [dict(r) for r in results] if _tracks is None else list(results)
    tracks = _tracks if _tracks is not None else _export_tracks(results, fps, names, skip, drift_fix)
    rate = _snap_rate(fps)
    root = ET.Element("xmeml", version="5")
    seq = ET.SubElement(root, "sequence", id="sequence-1")
    _tag(seq, "name", seq_name)
    duration = ET.SubElement(seq, "duration")
    _rate(seq, rate)
    _timecode(seq, rate)
    media = ET.SubElement(seq, "media")
    video, audio = (ET.SubElement(media, kind) for kind in ("video", "audio"))
    width, height = _sequence_size(results)
    _video_format(ET.SubElement(video, "format"), dict(width=width, height=height), rate)
    _tag(audio, "numOutputChannels", 2)
    _audio_format(ET.SubElement(audio, "format"), 48000)
    group = ET.SubElement(ET.SubElement(audio, "outputs"), "group")
    _tag(group, "index", 1)
    _tag(group, "numchannels", 2)
    _tag(group, "downmix", 0)
    for channel in (1, 2):
        _tag(ET.SubElement(group, "channel"), "index", channel)
    files = {}
    counts = Counter()
    numbers = {id(result): i for i, result in enumerate(results, 1)}
    placements = {}
    advance = _export_progress(progress, 2 * sum(len(t["clips"]) for t in tracks) + 1, out_path)
    last_frame = 0
    for track in tracks:
        kind, channel = track["kind"], track["channel"] or 1
        counts[kind] += 1
        node = ET.SubElement(video if kind == "video" else audio, "track")
        for clip_index, clip in enumerate(track["clips"], 1):
            result = clip["result"]
            advance(result["path"])
            num = numbers[id(result)]
            info, path = result["info"], Path(result["path"])
            last_frame = max(last_frame, clip["end"])
            item_id = f"clip-{num}-{kind}-{channel}"
            if _tracks is not None:
                item_id += f"-{clip_index}"
            item = ET.SubElement(node, "clipitem", id=item_id)
            _tag(item, "name", path.name)
            _tag(item, "duration", round(info["duration"] * rate.fps / clip["speed"]))
            _rate(item, rate)
            for key in ("start", "end"):
                _tag(item, key, clip[key])
            source_in = round(clip["in"] / clip["speed"])
            _tag(item, "in", source_in)
            # xmeml counts clipitem in/out on the speed-adjusted clip clock.
            _tag(item, "out", source_in + clip["end"] - clip["start"])
            placements.setdefault(num, []).append((item, kind, counts[kind], clip_index, channel))
        if kind == "audio":
            _tag(node, "outputchannelindex", 1 + (channel - 1) % 2)
    for num in sorted(placements, key=lambda n: results[n - 1]["info"]["has_video"]):
        result = results[num - 1]
        links = placements[num]
        for item, kind, _, _, channel in links:
            advance(result["path"])
            _file_element(item, Path(os.path.abspath(result["path"])), result["info"], rate, files)
            source = ET.SubElement(item, "sourcetrack")
            _tag(source, "mediatype", kind)
            _tag(source, "trackindex", channel)
            speed = _speed(result, drift_fix)
            if speed != 1:
                effect = ET.SubElement(ET.SubElement(item, "filter"), "effect")
                for key, value in (("name", "Time Remap"), ("effectid", "timeremap"),
                                   ("effectcategory", "motion"), ("effecttype", "motion"), ("mediatype", kind)):
                    _tag(effect, key, value)
                for key, value in (("variablespeed", "0"), ("speed", f"{100 * speed:.10f}"),
                                   ("reverse", "FALSE"), ("frameblending", "FALSE")):
                    param = ET.SubElement(effect, "parameter", authoringApp="PremierePro")
                    _tag(param, "parameterid", key)
                    _tag(param, "name", key)
                    if key in ("speed", "variablespeed"):
                        _tag(param, "valuemin", -100000 if key == "speed" else 0)
                        _tag(param, "valuemax", 100000 if key == "speed" else 1)
                    _tag(param, "value", value)
        if len(links) > 1 and (_tracks is None or not result["info"]["has_video"]):
            for item, *_ in links:
                for target, kind, index, clip_index, _ in links:
                    link = ET.SubElement(item, "link")
                    _tag(link, "linkclipref", target.get("id"))
                    _tag(link, "mediatype", kind)
                    _tag(link, "trackindex", index)
                    _tag(link, "clipindex", clip_index)
                    if kind == "audio":
                        _tag(link, "groupindex", 1)
    duration.text = str(last_frame)
    advance(out_path)
    ET.indent(root)
    with open(out_path, "wb") as output:
        output.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n')
        ET.ElementTree(root).write(output, encoding="utf-8")
    advance()


def _tc_frame(value, rate):
    h, m, s, f = map(int, value.replace(";", ":").split(":"))
    minutes = 60 * h + m
    frames = (60 * minutes + s) * rate.timebase + f
    if ";" in value:
        frames -= round(rate.timebase / 15) * (minutes - minutes // 10)
    return frames


def _source_origin(info, seq_rate):
    if info.get("timecode"):
        rate = _snap_rate(info["fps"]) if info.get("fps") else seq_rate
        try:
            return _tc_frame(info["timecode"], rate) / rate.fraction
        except ValueError:
            pass
    return Fraction(info.get("time_reference") or 0, info.get("sample_rate") or 1)


def _fcpxml_lanes(tracks):
    # build_tracks shares each edit between its picture and selected channel tracks.
    # Group by edit identity so repeated uses of the same file remain separate edits.
    lanes = {}
    for track in tracks:
        for clip in track["clips"]:
            key = (track["group"], track["lane"], clip["result"]["info"]["has_video"])
            _, edits = lanes.setdefault(key, (track, {}))
            _, roles = edits.setdefault(id(clip), (clip, {}))
            if track["kind"] == "audio":
                roles[track["channel"]] = "dialogue." + track["name"]
    return lanes.values()


def export_fcpxml(results, out_path, fps, seq_name="Synco Multicam", names=None, *, skip=None, drift_fix=True, _tracks=None, progress=None):
    check_output_directory(Path(out_path).parent)
    results = list(results)
    tracks = _tracks if _tracks is not None else _export_tracks(results, fps, names, skip, drift_fix)
    rate = _snap_rate(fps)
    tick = 1 / rate.fraction
    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    formats, assets = {}, {}

    def format_id(width, height, frame_duration):
        key = width, height, frame_duration
        if key not in formats:
            formats[key] = f"f{len(formats) + 1}"
            ET.SubElement(resources, "format", id=formats[key], width=str(width), height=str(height),
                          frameDuration=f"{frame_duration}s")
        return formats[key]

    seq_format = format_id(*_sequence_size(results), tick)
    library = ET.SubElement(root, "library")
    project = ET.SubElement(ET.SubElement(library, "event", name=seq_name), "project", name=seq_name)
    last = max(c["end"] for t in tracks for c in t["clips"])
    duration = f"{last * tick}s"
    seq = ET.SubElement(project, "sequence", format=seq_format, duration=duration, tcStart="0s")
    gap = ET.SubElement(ET.SubElement(seq, "spine"), "gap", name="Gap", start="0s", duration=duration)
    lanes = Counter()
    planned = list(_fcpxml_lanes(tracks))
    advance = _export_progress(progress, sum(len(edits) for _, edits in planned) + 1, out_path)
    for track, edits in planned:
        kind = track["kind"]
        lanes[kind] += 1
        lane = str(lanes[kind] if kind == "video" else -lanes[kind])
        for clip, roles in edits.values():
            result = clip["result"]
            advance(result["path"])
            info, path = result["info"], Path(result["path"]).absolute()
            origin = _source_origin(info, rate)
            if path not in assets:
                assets[path] = f"a{len(assets) + 1}"
                native = _snap_rate(info["fps"]).fraction if info.get("fps") else rate.fraction
                units = native if info["has_video"] else info.get("sample_rate") or native
                attributes = {"hasVideo": "0"}
                if info["has_video"]:
                    attributes.update(hasVideo="1", format=format_id(info.get("width") or 1920,
                                                                     info.get("height") or 1080, 1 / native))
                length = Fraction(round(info["duration"] * units), units)
                asset = ET.SubElement(resources, "asset", id=assets[path], name=path.name,
                                      start=f"{origin}s", duration=f"{length}s", **attributes)
                if info["has_audio"]:
                    asset.attrib.update(hasAudio="1", audioChannels=str(info["channels"] or 1),
                                        audioSources=str(len(info.get("audio_streams") or [1])),
                                        audioRate=str(info.get("sample_rate") or 48000))
                ET.SubElement(asset, "media-rep", kind="original-media", src=path.as_uri())
            item = ET.SubElement(gap, "asset-clip", ref=assets[path], name=path.name, lane=lane,
                                 offset=f"{clip['start'] * tick}s", start=f"{origin + clip['in'] * tick}s",
                                 duration=f"{(clip['end'] - clip['start']) * tick}s",
                                 srcEnable="all" if kind == "video" and roles else kind)
            if clip["speed"] != 1:
                mapping = ET.SubElement(item, "timeMap")
                source = origin + clip["in"] * tick
                length = clip["end"] - clip["start"]
                for frames in (0, length):
                    elapsed = frames * tick
                    value = (source + elapsed * Fraction(clip["speed"])).limit_denominator(1000000)
                    ET.SubElement(mapping, "timept", time=f"{source + elapsed}s", value=f"{value}s", interp="linear")
            if kind == "video":
                item.set("videoRole", track["name"])
            if roles:
                item.set("audioRole", next(iter(roles.values())))
                for ch in range(1, (info["channels"] or 1) + 1):
                    channel = ET.SubElement(item, "audio-channel-source", srcCh=str(ch),
                                            active="1" if ch in roles else "0")
                    if ch in roles:
                        channel.set("role", roles[ch])
    advance(out_path)
    ET.indent(root)
    with open(out_path, "wb") as output:
        output.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n')
        ET.ElementTree(root).write(output, encoding="utf-8")
    advance()


def _edl_time(frame, base, drop):
    if drop:
        minute = base * 60 - drop
        tens, rest = divmod(frame, 10 * minute + drop)
        frame += drop * (9 * tens + max(0, (rest - drop) // minute))
    seconds, frames = divmod(frame, base)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours % 24:02}:{minutes:02}:{seconds:02}{';' if drop else ':'}{frames:02}"


def _publish_files(staged, directory, force, *, targets=None):
    installed = []
    with export_staging(staged[0].parent) as backups:
        try:
            for index, path in enumerate(staged):
                target = directory / path.name if targets is None else targets[index]
                backup = None
                if force is True or (force and target in force):
                    if len(staged) > 1 and os.path.lexists(target):
                        backup = Path(backups) / str(index)
                        shutil.copy2(target, backup, follow_symlinks=False)
                    path.replace(target)
                elif os.name == "nt":
                    path.rename(target)
                else:
                    os.link(path, target)
                installed.append((path, target, backup))
        except OSError as exc:
            denied_new_file = isinstance(exc, PermissionError) and not os.path.lexists(target)
            for path, target, backup in reversed(installed):
                if path.exists():
                    target.unlink()
                else:
                    target.replace(path)
                if backup is not None:
                    backup.replace(target)
            if denied_new_file:
                raise PermissionError(f"Cannot write to {directory}: permission denied") from exc
            raise


def _edl_label(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "Track"


def _existing_edls(output, groups):
    candidates = Counter()
    labels = device_labels(groups.values())
    for group, count in Counter(groups.values()).items():
        label = labels[group]
        names = [label, f"{label} A1"]
        if count > 1:
            for i in range(1, count + 1):
                names.extend((f"{label} V{i}", f"{label} A1 L{i}"))
        candidates.update(_edl_label(name).casefold() for name in names)
    stems = set()
    for label, count in candidates.items():
        prefix = f"{output.stem}_{label}".casefold()
        stems.add(prefix + ".edl")
        stems.update(f"{prefix}_{i}.edl" for i in range(2, count + 1))
    return (path for path in output.parent.iterdir() if path.name.casefold() in stems)


def _edl_outputs(tracks, out_path):
    stem = Path(out_path)
    used = set()
    for track in tracks:
        if track["kind"] == "audio" and (track["channel"] != 1 or not track["clips"] or
                                         track["clips"][0]["result"]["info"]["has_video"]):
            continue
        label = _edl_label(track["name"])
        filename = label
        number = 1
        while filename.casefold() in used:
            number += 1
            filename = f"{label}_{number}"
        used.add(filename.casefold())
        yield track, stem.with_name(f"{stem.stem}_{filename}.edl")


def export_edl(results, out_path, fps, seq_name="Synco Multicam", names=None, *, skip=None, drift_fix=True, _tracks=None, progress=None):
    check_output_directory(Path(out_path).parent)
    tracks = _tracks if _tracks is not None else _export_tracks(results, fps, names, skip, drift_fix)
    rate = _snap_rate(fps)
    drop = rate.timebase // 15 if rate.ntsc and rate.timebase in (30, 60) else 0
    hour = rate.timebase * 3600 - 54 * drop
    stem = Path(out_path)
    documents = {}
    outputs = list(_edl_outputs(tracks, stem))
    advance = _export_progress(progress, sum(len(t["clips"]) + 1 for t, _ in outputs), out_path)
    for track, path in outputs:
        title = " ".join(f"{seq_name} - {track['name']}".splitlines())
        lines = [f"TITLE: {title}", "FCM: " + ("DROP FRAME" if drop else "NON-DROP FRAME"), ""]
        for i, clip in enumerate(track["clips"], 1):
            result = clip["result"]
            advance(result["path"])
            source = Path(result["path"]).absolute()
            reel = re.sub("[^A-Z0-9]", "", source.stem.upper())[:8] or "SOURCE"
            origin = round(_source_origin(result["info"], rate) * rate.fraction)
            frames = (origin + clip["in"], origin + clip["out"], hour + clip["start"], hour + clip["end"])
            times = " ".join(_edl_time(frame, rate.timebase, drop) for frame in frames)
            kind = "V" if track["kind"] == "video" else ("AA" if (result["info"]["channels"] or 1) >= 2 else "A")
            lines.append(f"{i:03}  {reel:<8} {kind:<5} C        {times}")
            if clip["speed"] != 1:
                lines.append(f"M2   {reel:<8} {clip['speed'] * rate.fps:.8f}  {_edl_time(frames[0], rate.timebase, drop)}")
            lines.extend([f"* FROM CLIP NAME: {source.name}", f"* SOURCE FILE: {source}", ""])
        documents[path] = "\n".join(lines) + "\n"
    if not documents:
        raise ValueError("No video or recorder channel 1 tracks to export as EDL")
    with export_staging(stem.parent) as temp:
        staged = []
        for path, document in documents.items():
            advance(path)
            staged.append(Path(temp) / path.name)
            staged[-1].write_text(document, encoding="utf-8")
        _publish_files(staged, stem.parent, True)
    advance()
    return list(documents)


def export_otio(results, out_path, fps, seq_name="Synco Multicam", names=None, *, skip=None, drift_fix=True, _tracks=None, progress=None):
    check_output_directory(Path(out_path).parent)
    tracks = _tracks if _tracks is not None else _export_tracks(results, fps, names, skip, drift_fix)
    import opentimelineio as otio

    rate = _snap_rate(fps)
    def time(frame):
        return otio.opentime.RationalTime(frame, rate.fps)

    def span(start, length):
        return otio.opentime.TimeRange(time(start), time(length))

    advance = _export_progress(progress, sum(len(t["clips"]) for t in tracks) + 1, out_path)
    timeline = otio.schema.Timeline(name=seq_name, global_start_time=time(3600 * rate.timebase))
    for track in tracks:
        target = otio.schema.Track(name=track["name"], kind=track["kind"].title())
        timeline.tracks.append(target)
        cursor = 0
        for clip in track["clips"]:
            result = clip["result"]
            advance(result["path"])
            info, path = result["info"], Path(result["path"]).absolute()
            if clip["start"] > cursor:
                target.append(otio.schema.Gap(source_range=span(0, clip["start"] - cursor)))
            origin = float(_source_origin(info, rate) * rate.fraction)
            ref = otio.schema.ExternalReference(target_url=path.as_uri(),
                                               available_range=span(origin, round(info["duration"] * rate.fps)))
            item = otio.schema.Clip(name=path.name, media_reference=ref,
                                    source_range=span(origin + clip["in"], clip["end"] - clip["start"]))
            if clip["speed"] != 1:
                item.effects.append(otio.schema.LinearTimeWarp(time_scalar=clip["speed"]))
            item.metadata["synco"] = dict(group=track["group"], component=result.get("component"),
                                          confidence=result.get("confidence"), channel=track["channel"])
            target.append(item)
            cursor = clip["end"]
    advance(out_path)
    otio.adapters.write_to_file(timeline, str(out_path), adapter_name="otio_json")
    advance()


def _aaf_master(file, path, info, rate, probe_path=None):
    from aaf2.ama import FormatInfo, create_network_locator

    source = file.create.SourceMob(path.name)
    descriptor = None
    physical = Path(probe_path) if probe_path else path
    if physical.is_file() and path.suffix.lower() in (".wav", ".aif", ".aiff", ".mov", ".mp4", ".m4a"):
        metadata = json.loads(_run([FFPROBE, "-v", "error", "-of", "json", "-show_format", "-show_streams", physical]))
        streams = [s for s in metadata["streams"] if not s.get("disposition", {}).get("attached_pic")]
        metadata["streams"] = streams
        for s in streams:
            if s["codec_type"] == "audio":
                s.setdefault("duration_ts", round(info["duration"] * int(s["sample_rate"])))
                s.setdefault("bit_rate", 0)
            elif s["codec_type"] == "video":
                s.setdefault("nb_frames", round(info["duration"] * (info.get("fps") or rate.fps)))
                source.comments["Video"] = s["codec_name"]
        try:
            descriptor = FormatInfo(metadata).create_descriptor(file, str(physical))
            if descriptor is not None and physical != path:
                for desc in [descriptor, *descriptor.get("FileDescriptors", [])]:
                    for locator in desc["Locator"]:
                        locator["URLString"].value = path.as_uri()
        except (KeyError, ValueError, TypeError, ZeroDivisionError):
            # Some containers lack the codec fields required for an AMA file descriptor.
            pass
    if descriptor is None:
        descriptor = file.create.ImportDescriptor()
        descriptor["Locator"].append(create_network_locator(file, str(path)))
    source.descriptor = descriptor
    master = file.create.MasterMob(path.name)
    file.content.mobs.append(source)
    file.content.mobs.append(master)
    kinds = [("picture", 0, _snap_rate(info.get("fps") or rate.fps).fraction)] if info["has_video"] else []
    if info["has_audio"]:
        kinds.extend(("sound", ch, info.get("sample_rate") or 48000) for ch in range(1, (info["channels"] or 1) + 1))
    slots = {}
    for kind, channel, native in kinds:
        length = round(info["duration"] * native)
        src_slot = source.create_timeline_slot(str(native))
        src_slot.segment = file.create.SourceClip(media_kind=kind, length=length)
        slot = master.create_timeline_slot(str(native))
        slot.segment = source.create_source_clip(src_slot.slot_id, length=length)
        src_slot["PhysicalTrackNumber"].value = slot["PhysicalTrackNumber"].value = channel or 1
        slots[channel] = slot
    if info.get("timecode") or info.get("time_reference") is not None:
        clock = _snap_rate(info.get("fps") or rate.fps)
        tc = file.create.Timecode(clock.timebase, ";" in (info.get("timecode") or ""),
                                  round(info["duration"] * clock.fps))
        tc.start = round(_source_origin(info, clock) * clock.fraction)
        source.create_timeline_slot(str(clock.fraction)).segment = tc
    return master, slots


def export_aaf(results, out_path, fps, seq_name="Synco Multicam", names=None, *, skip=None, drift_fix=True, _tracks=None, progress=None):
    check_output_directory(Path(out_path).parent)
    tracks = _tracks if _tracks is not None else _export_tracks(results, fps, names, skip, False)
    import aaf2

    advance = _export_progress(progress, sum(len(t["clips"]) for t in tracks) + 1, out_path)
    rate = _snap_rate(fps)
    with aaf2.open(str(out_path), "w") as file:
        comp = file.create.CompositionMob(seq_name)
        comp.usage = "Usage_TopLevel"
        file.content.mobs.append(comp)
        masters = {}
        for track in tracks:
            kind = "picture" if track["kind"] == "video" else "sound"
            slot = comp.create_empty_sequence_slot(str(rate.fraction), media_kind=kind)
            slot.name = track["name"]
            seq, cursor = slot.segment, 0
            for clip in track["clips"]:
                result = clip["result"]
                advance(result["path"])
                path = Path(result["path"]).absolute()
                if path not in masters:
                    masters[path] = _aaf_master(file, path, result["info"], rate, result.get("_probe_path"))
                master, slots = masters[path]
                src_slot = slots[track["channel"]]
                if clip["start"] > cursor:
                    seq.components.append(file.create.Filler(kind, clip["start"] - cursor))
                start = round(clip["in"] * src_slot.edit_rate / rate.fraction)
                item = master.create_source_clip(src_slot.slot_id, start=start)
                item.length = clip["end"] - clip["start"]
                seq.components.append(item)
                cursor = clip["end"]
            seq.length = cursor
        advance(out_path)
    advance()


EXPORTERS = {
    "FCP7 XML (Premiere, Resolve)": (".xml", export_xmeml),
    "FCPXML (Final Cut, Resolve)": (".fcpxml", export_fcpxml),
    "EDL (CMX3600)": (".edl", export_edl),
    "OpenTimelineIO": (".otio", export_otio),
    "AAF (Avid, Premiere)": (".aaf", export_aaf),
}


def export_cut(results, cut, out_path, fps, fmt, *, names=None, skip=None, drift_fix=True, progress=None):
    registry = {ext[1:]: fn for ext, fn in EXPORTERS.values()}
    exporter = registry[fmt.lower().lstrip(".")] if fmt not in EXPORTERS else EXPORTERS[fmt][1]
    if not cut:
        raise ValueError("No camera coverage for rough cut")
    tracks = [dict(id="rough-cut", kind="video", group="Rough Cut", lane=0, channel=0,
                   name="Rough Cut", clips=cut)]
    tracks.extend(t for t in _export_tracks(results, fps, names, skip, drift_fix and exporter is not export_aaf)
                  if t["kind"] == "audio" and t["clips"] and not t["clips"][0]["result"]["info"]["has_video"])
    return exporter(results, out_path, fps, "Rough Cut", drift_fix=drift_fix, _tracks=tracks, progress=progress)


if __name__ == "__main__":
    sys.modules["synco_core"] = sys.modules[__name__]
    from synco_tools import main
    sys.exit(main())
