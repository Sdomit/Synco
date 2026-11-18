# Handoff — Synco: audio-waveform multicam sync tool (PluralEyes/Syncaila style)
2026-11-18 · repo synco · branch master (last commit 4b70f8f; everything after it is uncommitted)

## Goal
Desktop app + CLI that syncs multicam clips to a field recorder by audio and exports timelines for Premiere, Resolve, Final Cut, Avid and OTIO pipelines.

## Status
- Done (uncommitted, all 4 test files ALL OK): PySide6 dark UI, waveform timeline, track rename, mute/solo, playback (48 kHz mixer), single + multicam viewer, export dialog (FCP7 XML, FCPXML, EDL, OTIO, AAF, several at once).
- Done: recorder-clock placement of split/restarted recorder files (BWF time_reference, midnight-safe); clip nudge + manual placement + undo; .synco project files with autosave/relink; drift measurement + speed correction in XML/FCPXML/OTIO/EDL.
- Done: analysis cache + parallel sync (18.8 s -> 9.3 s cold, 7.4 s warm on a test set); merged clips (video stream copy); auto rough cut; watch/batch mode; [project]_[type]_[name]_[version] naming; HTML/PDF report.
- Done: dist/Synco-0.1.0-win64.zip (PyInstaller onedir, ffmpeg bundled, 235 MB zip / 593 MB folder), smoke-tested without Python/ffmpeg on PATH; opt-in update check; Resolve Utility script in resolve/.
- Not verified: any import into Premiere/Resolve/FCP/Avid; real Resolve script run; video preview of ProRes/BRAW (QtMultimedia codecs); X-10 mono panning.

## Next step
Real shoot test: run dist/Synco/Synco.exe, sync a wedding, export every format, import each into Premiere and Resolve; then commit.

## Key files
- `synco_core.py` — probe/load_audio/matching/sync, build_tracks, 5 exporters, drift, CLI.
- `synco_app.py` — PySide6 UI; `synco_playback.py` mixer/viewer; `synco_project.py` .synco files; `synco_cache.py`; `synco_tools.py` merge/rough cut/watch/naming/report; `synco_update.py`.
- `packaging/` build.ps1 + spec + make_icon.py; `resolve/Synco Sync.py`; `THIRD_PARTY_NOTICES.txt` (ffmpeg is GPL).
- Tests: `test_synco.py` (~140 s), `test_formats.py`, `test_tools.py`, `test_distribution.py` (`--live-resolve` touches the open Resolve project, off by default).

## Decisions & gotchas
- Camera = folder the user added; build_tracks is the single source of track layout for screen and every export.
- FCP7 xmeml has no track-name field: renamed tracks show in FCPXML/OTIO/AAF/EDL only.
- Drift fix defaults on, applied only when |drift| >= 5 ppm and both windows are confident; AAF and in-app playback do not retime.
- Loading DaVinciResolveScript outside Resolve can segfault Python; keep live Resolve checks opt-in.
- ffmpeg is not on the bash PATH; prepend `$LOCALAPPDATA/Microsoft/WinGet/Packages/Gyan.FFmpeg_.../ffmpeg-9.0.2-full_build/bin`.
- Coding goes through Codex (gpt-6.2-astra high); Claude reviews and runs all tests between batches.

## Resume
- Verify: `python test_synco.py`, `python test_formats.py`, `python test_tools.py`, `python test_distribution.py` (each prints ALL OK).
- Build: `powershell -File packaging/build.ps1`.
- Open questions: does Premiere pan mono outputchannelindex 1 hard left (X-10)? Does Premiere honour the Time Remap speed for drift?

## Resume prompt (paste into new chat)
> Continue Synco in C:\Users\sarma\Documents\GitHub\synco. Read HANDOFF.md. Next: verify exports in Premiere/Resolve from a real shoot, fix what breaks, then commit.
> Send coding to Codex and review it; run all four test files before reporting.
