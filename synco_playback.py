# SPDX-License-Identifier: GPL-3.0-or-later
import queue
import subprocess
import threading
from bisect import bisect_right
from math import floor
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QSizePolicy, QStackedWidget, QVBoxLayout

import synco_core


SAMPLE_RATE = 48000
BLOCK = 960


def frame_timecode(frame, fps):
    seconds, frames = divmod(max(0, int(frame)), round(fps))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}:{frames:02}"


def active_tracks(tracks, kind, muted, solo):
    candidates = [t for t in tracks if t["kind"] == kind]
    has_solo = any(t["id"] in solo for t in candidates)
    return [t for t in candidates if t["id"] not in muted and (not has_solo or t["id"] in solo)]


def clip_at(track, frame, fps):
    clips = track["clips"]
    index = bisect_right(clips, frame, key=lambda c: c["end"])
    if index < len(clips) and clips[index]["start"] <= frame:
        clip = clips[index]
        return clip, (frame - clip["start"] + clip["in"]) / fps
    return None, 0.0


class Mixer:
    def __init__(self, tracks, fps, muted=(), solo=()):
        self.tracks = tracks
        self.fps = synco_core._snap_rate(fps).fps
        self.muted, self.solo = set(muted), set(solo)
        self.streams, self.levels = {}, {}
        self.cancelled = threading.Event()
        self.lock = threading.Lock()

    def gain_mask(self):
        with self.lock:
            muted, solo = self.muted, self.solo
        return {t["id"] for t in active_tracks(self.tracks, "audio", muted, solo)}

    def set_state(self, muted, solo):
        with self.lock:
            self.muted, self.solo = set(muted), set(solo)

    def interrupt(self):
        self.cancelled.set()
        with self.lock:
            for _, proc, _ in self.streams.values():
                if proc.poll() is None:
                    proc.kill()

    def release(self, track_id):
        with self.lock:
            entry = self.streams.pop(track_id, None)
        if entry:
            proc = entry[1]
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.wait()

    def close(self):
        for track_id in list(self.streams):
            self.release(track_id)

    def stream(self, track_id, clip, sample, seek, stream, channel):
        current = self.streams.get(track_id)
        if current and current[0] is clip and current[2] == sample:
            return current[1]
        self.release(track_id)
        args = [synco_core.FFMPEG, "-nostdin", "-loglevel", "error", "-ss", f"{seek:.9f}",
                "-i", clip["result"]["path"], "-map", f"0:a:{stream}", "-af", f"pan=mono|c0=c{channel}",
                "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"]
        with self.lock:
            if self.cancelled.is_set():
                return None
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.streams[track_id] = (clip, proc, sample)
        return proc

    def render(self, start_seconds, n_samples):
        start = round(start_seconds * SAMPLE_RATE)
        end = start + n_samples
        mix = np.zeros((n_samples, 2), dtype=np.float32)
        active = self.gain_mask()
        self.levels = {}
        jobs = []
        for track in self.tracks:
            track_id = track["id"]
            if track_id not in active:
                self.release(track_id)
                continue
            clips = track["clips"]
            index = bisect_right(clips, start, key=lambda c: round(c["end"] * SAMPLE_RATE / self.fps))
            while index < len(clips):
                clip = clips[index]
                index += 1
                first = round(clip["start"] * SAMPLE_RATE / self.fps)
                if first >= end:
                    break
                last = min(end, round(clip["end"] * SAMPLE_RATE / self.fps))
                info = clip["result"]["info"]
                channel = track["channel"] - 1
                counts = info.get("audio_streams") or [info.get("channels") or 1]
                for stream, count in enumerate(counts):
                    if channel < count:
                        break
                    channel -= count
                starts = info.get("audio_starts") or []
                audio = starts[stream] if stream < len(starts) else None
                video = info.get("video_start")
                origin = min((s for s in [video, *starts] if s is not None), default=0)
                source = video if video is not None else origin
                trim = round(clip["in"] * SAMPLE_RATE / self.fps)
                delay = 0 if audio is None else round((audio - source) * SAMPLE_RATE)
                sample = max(start, first, first + delay - trim)
                if sample >= last:
                    continue
                seek = (sample - first + trim) / SAMPLE_RATE + source - origin
                jobs.append((sample, track_id, clip, max(0, seek), synco_core.audio_ordinal(info, stream), channel, last,
                             slice(None) if sum(counts) == 1 else (track["channel"] - 1) % 2))
        jobs.sort(key=lambda job: job[0])
        # Launch simultaneous channels before waiting on the first pipe.
        primed = set()
        for sample, tid, clip, seek, stream, channel, _, _ in jobs:
            if tid not in primed:
                self.stream(tid, clip, sample, seek, stream, channel)
                primed.add(tid)
        for tid in self.streams.keys() - primed:
            self.release(tid)
        for sample, tid, clip, seek, stream, channel, last, side in jobs:
            proc = self.stream(tid, clip, sample, seek, stream, channel)
            if proc is None or self.cancelled.is_set():
                break
            raw = proc.stdout.read(2 * (last - sample))
            pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
            self.streams[tid] = (clip, proc, last)
            self.levels[tid] = max(self.levels.get(tid, 0), float(np.abs(pcm).max(initial=0)))
            out = mix[sample - start:sample - start + len(pcm), side]
            out += pcm[:, None] if out.ndim == 2 else pcm
        return (np.tanh(mix) * 32767).astype("<i2")


class AudioTransport(QObject):
    advanced = Signal(float, object)
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(8)
        self.timer.timeout.connect(self.pump)
        self.sink = self.mixer = self.device = None
        self.origin = 0.0

    def start(self, tracks, fps, seconds, muted, solo):
        self.stop()
        fmt = QAudioFormat()
        fmt.setSampleRate(SAMPLE_RATE)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.Int16)
        output = QMediaDevices.defaultAudioOutput()
        if output.isNull() or not output.isFormatSupported(fmt):
            self.failed.emit("Playback requires a 48 kHz stereo audio output.")
            return False
        self.sink = QAudioSink(output, fmt, self)
        self.sink.setBufferSize(BLOCK * 4 * 8)
        self.device = self.sink.start()
        if self.device is None:
            self.stop()
            self.failed.emit("Could not start the audio output.")
            return False
        self.origin, self.pending, self.levels = seconds, b"", {}
        self.blocks = blocks = queue.Queue(maxsize=2)
        self.mixer = mixer = Mixer(tracks, fps, muted, solo)

        def produce():
            sample = round(seconds * SAMPLE_RATE)
            try:
                while not mixer.cancelled.is_set():
                    data = mixer.render(sample / SAMPLE_RATE, BLOCK)
                    item = data.tobytes(), mixer.levels
                    while not mixer.cancelled.is_set():
                        try:
                            blocks.put(item, timeout=.025)
                            break
                        except queue.Full:
                            pass
                    sample += BLOCK
            except Exception as exc:
                while not mixer.cancelled.is_set():
                    try:
                        blocks.put((None, str(exc)), timeout=.025)
                        break
                    except queue.Full:
                        pass
            finally:
                mixer.close()

        threading.Thread(target=produce, daemon=True).start()
        self.timer.start()
        return True

    def pump(self):
        free = self.sink.bytesFree()
        while free > 0:
            if not self.pending:
                try:
                    self.pending, self.levels = self.blocks.get_nowait()
                except queue.Empty:
                    break
                if self.pending is None:
                    self.failed.emit(self.levels)
                    return
            written = self.device.write(self.pending[:free])
            if written <= 0:
                break
            self.pending = self.pending[written:]
            free -= written
        if self.sink.error() not in (self.sink.error().NoError, self.sink.error().UnderrunError):
            self.failed.emit("Audio output stopped: " + self.sink.error().name)
            return
        self.advanced.emit(self.seconds(), self.levels)

    def seconds(self):
        return self.origin + (self.sink.processedUSecs() / 1e6 if self.sink else 0)

    def stop(self):
        self.timer.stop()
        if self.mixer:
            self.mixer.interrupt()
            self.mixer = None
        if self.sink:
            self.sink.reset()
            self.sink.deleteLater()
            self.sink = self.device = None


def grid_size(count):
    if count <= 1:
        return 1, 1
    if count <= 4:
        return 2, 1 if count == 2 else 2
    return 3, 2 if count <= 6 else 3


class CameraTile(QFrame):
    picked = Signal(str)

    def __init__(self, track):
        super().__init__()
        self.track, self.clip = track, None
        self.target, self.running = 0, False
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        self.stack = QStackedWidget()
        self.blank = QLabel("No clip")
        self.blank.setAlignment(Qt.AlignCenter)
        self.blank.setObjectName("viewerBlank")
        self.video = QVideoWidget()
        self.stack.addWidget(self.blank)
        self.stack.addWidget(self.video)
        layout.addWidget(self.stack, 1)
        self.label = QLabel()
        self.label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.label.setObjectName("viewerCaption")
        layout.addWidget(self.label)
        self.player = QMediaPlayer(self)
        self.player.setVideoOutput(self.video)
        self.player.setActiveAudioTrack(-1)
        self.player.mediaStatusChanged.connect(self.loaded)
        self.player.errorOccurred.connect(self.unavailable)
        for widget in (self.video, self.label, self.blank):
            widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.picked.emit(self.track["id"])
            return True
        return super().eventFilter(obj, event)

    def loaded(self, status):
        if status == QMediaPlayer.LoadedMedia and self.clip:
            self.player.setActiveAudioTrack(-1)
            self.player.setPosition(self.target)
            if self.running:
                self.player.play()
            else:
                self.player.pause()

    def unavailable(self, *_):
        self.blank.setText("Preview unavailable")
        self.stack.setCurrentWidget(self.blank)

    def display(self, name, frame, fps, playing, single):
        clip, local = clip_at(self.track, frame, fps)
        changed = clip is not self.clip
        self.clip, self.running = clip, playing
        self.target = round(local * 1000)
        label = name
        if clip:
            path = Path(clip["result"]["path"])
            info = clip["result"]["info"]
            native = info.get("fps") or fps
            native_frame = floor(local * native + 1e-7)
            if not playing:
                # Qt can return the preceding frame when seeking exactly to its end timestamp.
                self.target = round((native_frame + .5) * 1000 / native)
            video_start = info.get("video_start")
            if video_start is not None:
                starts = [s for s in info.get("audio_starts", ()) if s is not None]
                self.target += round(1000 * (video_start - min([video_start, *starts])))
            if single:
                rate = synco_core._snap_rate(native)
                source_frame = native_frame + round(synco_core._source_origin(info, rate) * rate.fraction)
                drop = round(rate.timebase / 15) if ";" in (info.get("timecode") or "") else 0
                tc = synco_core._edl_time(source_frame, rate.timebase, drop)
                label = f"{name}   ·   {path.name}   ·   {tc}"
        self.label.setText(label)
        self.label.setToolTip(label)
        if changed:
            self.player.stop()
            available = clip and path.is_file()
            self.player.setSource(QUrl.fromLocalFile(str(path.absolute())) if available else QUrl())
            self.stack.setCurrentWidget(self.video if available else self.blank)
            self.blank.setText("Preview unavailable" if clip else "No clip")
        if clip and self.stack.currentWidget() == self.video:
            if changed or not playing or abs(self.player.position() - self.target) > 2000 / fps:
                self.player.setPosition(self.target)
            if playing and self.player.playbackState() != QMediaPlayer.PlayingState:
                self.player.play()
            elif not playing and self.player.playbackState() == QMediaPlayer.PlayingState:
                self.player.pause()


class CameraGrid(QFrame):
    picked = Signal(str)

    def __init__(self):
        super().__init__()
        self.grid = QGridLayout(self)
        self.presenting = False
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("secondary")
        self.grid.addWidget(self.empty, 0, 0)
        self.tiles = {}
        self.selected = None
        self.cameras = []

    def set_presentation(self, on, multi):
        self.presenting = on
        margin = 0 if on else 6
        self.grid.setContentsMargins(margin, margin, margin, margin)
        self.grid.setSpacing(0 if on else 4)
        edge = 0 if on else 1
        for tile in self.tiles.values():
            tile.layout().setContentsMargins(edge, edge, edge, edge)
            tile.label.setVisible(multi or not on)

    def single_target(self, frame, fps):
        # The picked camera wins while it has footage at the playhead, otherwise the topmost camera that does.
        chosen = next((t for t in self.cameras if t["id"] == self.selected), None)
        if chosen and clip_at(chosen, frame, fps)[0]:
            return chosen
        return next((t for t in self.cameras if clip_at(t, frame, fps)[0]), chosen)

    def arrange(self, tracks, muted, solo, multi, frame=0, fps=25):
        cameras = self.cameras = active_tracks(tracks, "video", muted, solo)
        ids = [t["id"] for t in cameras]
        if self.selected not in ids:
            self.selected = ids[0] if ids else None
        target = None if multi else self.single_target(frame, fps)
        shown = cameras[:9] if multi else [target] if target else []
        for tid, tile in list(self.tiles.items()):
            if not any(t["id"] == tid and tile.track is t for t in shown):
                self.grid.removeWidget(tile)
                tile.player.stop()
                tile.hide()
                tile.deleteLater()
                del self.tiles[tid]
        cols, rows = grid_size(len(shown))
        for n in range(3):
            self.grid.setColumnStretch(n, int(n < cols))
            self.grid.setRowStretch(n, int(n < rows))
        for i, track in enumerate(shown):
            tid = track["id"]
            if tid not in self.tiles:
                self.tiles[tid] = CameraTile(track)
                self.tiles[tid].picked.connect(self.picked)
            self.grid.addWidget(self.tiles[tid], i // cols, i % cols)
        self.set_presentation(self.presenting, multi)
        self.empty.setVisible(not shown)
        self.empty.setText("No visible cameras" if tracks else "Sync clips to preview")
        return max(0, len(cameras) - 9) if multi else 0
