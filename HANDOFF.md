# Handoff — Synco: audio-waveform multicam sync tool (PluralEyes/Syncaila style)
20261118-160732 · repo synco · branch master (initial commit 105fa9e, no remote)

## Goal
Desktop app + CLI that syncs multicam clips to a Zoom recorder by audio and exports FCP7 xmeml for Premiere Pro / DaVinci Resolve.

## Status
- Done: AUDIT.md batches 1-5 fixed (34 findings minus X-10); `python test_synco.py` ALL OK in 97 s; GUI opens.
- Done: matcher benchmark old vs new: false accepts 1/150 -> 0/150, drift 100-150 ppm rejected -> synced within 1.7 ms, partial overlap 0/6 -> 6/6, echoey room 3/8 -> 8/8.
- Not done: X-10 (mono source routed to output channel 1 only; may play hard left in Premiere). Needs one real Premiere import before changing.
- Not verified: real import in Premiere/Resolve; drag-and-drop with a real mouse drag (only the handler was tested).
- AUDIT.md re-check column not updated to mark fixes.

## Next step
Export a real shoot (2 camera folders + Zoom WAV) via the GUI, import into Premiere (File > Import) and Resolve (File > Import > Timeline); check sync, track layout, timecode, mono panning (X-10).

## Key files
- `synco_core.py` — probe, load_audio, find_offset/_match (GCC-PHAT multi-window), sync(groups=...), export_xmeml, CLI (`-o OUT.xml [--force] [--fps N] FILE_OR_DIR...`).
- `synco_app.py` — tkinter GUI: Status/Group columns, Cancel, sortable headings, DnD via ctypes, DPI scaling.
- `test_synco.py` — plain asserts, prints ALL OK; generates media with ffmpeg lavfi.
- `AUDIT.md` — 34 findings with scenario/fix; X-10 still open.

## Decisions & gotchas
- Camera = folder the user added (result["group"]); same-group pairs are skipped unless all clips share one group.
- Public API stable: probe, load_audio, find_offset, sync, export_xmeml, require_ffmpeg, MEDIA_EXTS, DEFAULT_FPS=25.
- load_audio scores channels on the first 600 s, then decodes one channel (pan filter); a channel silent for 10 min while another has signal can be missed.
- ffmpeg 9.0.2 is installed per user (winget Gyan.FFmpeg) but not on the bash PATH; prepend `$LOCALAPPDATA/Microsoft/WinGet/Packages/Gyan.FFmpeg_.../ffmpeg-9.0.2-full_build/bin`.
- Coding goes through Codex (`codex exec ... -m gpt-6.2-astra` for logic, `gpt-6.2-sol` for small fixes); Claude reviews the diff and runs the tests.
- Git history starts at 105fa9e; earlier batch snapshots lived only in a temporary session folder.

## Resume
- Verify: `python test_synco.py` (expect ALL OK, ~100-145 s) and `python synco_app.py`.
- Open questions: does Premiere pan a mono clip with outputchannelindex 1 hard left (X-10)?

## Resume prompt (paste into new chat)
> Continue Synco in C:\Users\sarma\Documents\GitHub\synco. Read HANDOFF.md and AUDIT.md. Next: real Premiere/Resolve import test, then decide X-10.
> Keep the public API stable; send coding to Codex and review it; run test_synco.py before reporting.
