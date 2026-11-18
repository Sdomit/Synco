# Synco audit

Date: 2026-11-18. Scope: `synco_core.py`, `synco_app.py`, command line. Read-only; nothing was changed.

Three auditors (sync logic, XML export, UI/UX) produced 34 findings. The fourth agent, which was meant to try to disprove each one, failed with an API error, so the 'Checked' column records what was re-checked by hand afterwards. 'Auditor only' means the auditor reports reproducing it and nobody re-checked.

Import into real Premiere Pro or DaVinci Resolve has still not been tested.

## Fix order

- **1. Matching redesign (one change in `_windows`, `_peak`, `_match`):** L-01, L-02, L-03, L-04, L-06, L-07
- **2. Wrong or destroyed output:** X-01, X-02, X-07, L-05, L-08, X-03, X-06
- **3. Camera grouping and track layout:** X-05, U-03, L-09, X-04, X-09, L-10
- **4. App feedback and layout:** U-01, U-02, U-04, U-05, U-07, U-09, U-08, U-06
- **5. Polish:** U-10, U-11, U-12, X-08, X-10, X-11, X-12

## Sync logic

| ID | Severity | Finding | Checked |
|---|---|---|---|
| L-01 | critical | Acceptance threshold sits below the noise maximum: unrelated clips get placed and whole recordings are merged at wrong offsets | Re-checked |
| L-02 | high | Clip only partly covered by the recorder fails when its loudest 90 s lies outside the overlap; split Zoom files are not joined | Re-checked |
| L-03 | high | One 90 s coherent window is smeared by ordinary clock drift, so weak camera audio stops matching at 20-30 ppm | Re-checked |
| L-04 | high | Second-window veto throws away correct matches once drift reaches 50 ppm | Re-checked |
| L-05 | high | load_audio reads only the first audio stream and blindly downmixes to mono, turning usable audio into silence | Re-checked |
| L-06 | medium | Reverberant far-camera clips are falsely declared ambiguous because the runner-up search excludes only +-50 ms | Auditor only |
| L-07 | medium | Clips that simply have no match are labelled 'ambiguous' instead of 'not synced' | Re-checked |
| L-08 | medium | Audio stream start offset inside the container is discarded, shifting the clip by that amount | Auditor only |
| L-09 | low | All videos in one folder and no external audio: nothing is compared and every clip stays 'not synced' with no hint | Re-checked |
| L-10 | low | Unconnected groups are laid out in seed-filename order, not recording order | Re-checked |

### L-01 Acceptance threshold sits below the noise maximum: unrelated clips get placed and whole recordings are merged at wrong offsets

- **Where:** synco_core.py:146-148 (global MAD confidence), :167 (threshold), :174-186 (single-window acceptance), :253-262 (first accepted edge places the clip and makes it a parent)
- **What happens:** Shoot with two Zoom files (2 x 15 min, different takes), two camera folders with about 10 clips each (1-4 min) and 4 B-roll clips. Simulated end to end through sync() with probe/load_audio mocked and synthetic speech: at least one silently wrong placement in 9/24 sessions (realistic level changes plus one loud passage), 6/19 (mild +-3 dB level changes), 5/19 (perfectly stationary audio). In 3/24, 5/19 and 3/19 sessions a single false edge with confidence 11.5-43 (above the 8.0 bar) joined the two unrelated Zoom recordings into one component, so the entire second recording and all its clips land on top of the first. About 9% of B-roll clips get a start time. Root cause measured directly: against a 30-min reference 55% of unrelated 20-60 s clips exceed the threshold when the reference is stationary and 100% when it has level changes (raw confidence 20-90, every false peak inside the loudest passage). The only working gate is the 0.8 runner-up rule, which passes 0.1-0.6% of unrelated comparisons, and one session makes 80-100+ unrelated comparisons because unmatched clips are retried against every placed clip.
- **Fix:** Accept an edge only when two non-overlapping windows agree on the same offset (use ~15-20 s windows so any clip >= 40 s has several; chance agreement within +-10 ms is ~1e-5). Compute confidence on |cc| divided by the reference RMS under the window (cumsum of squares): in a prototype unrelated clips then peaked at <= 18 while true matches without drift were >= 54. For clips too short for two windows require peak >= 2x runner-up.
- **Re-check:** Partly reproduced. 399 of 400 unrelated clips beat the confidence threshold, so the threshold filters nothing. The repeat check then rejected all 400, so I saw no wrong placement in my run (the auditor measured 0.1-0.6% slipping through per comparison).

### L-02 Clip only partly covered by the recorder fails when its loudest 90 s lies outside the overlap; split Zoom files are not joined

- **Where:** synco_core.py:109-118 (_windows returns one primary window chosen by clip energy alone), :178-185 (second window used only as a veto, never as a retry)
- **What happens:** Camera rolling before the recorder was started, or still rolling after it stopped. Monte Carlo of 96 clips (200-900 s) overlapping a 20-min recorder file by 30-70% of their length: 37 (39%) left unsynced, all labelled ambiguous. 34 of the 37 would sync if the second window were tried, 37/37 if windows were stepped across the clip. Split recording ZOOM0001 (0-300 s) + ZOOM0002 (300-600 s) bridged by one straddling camera clip: 3 of 5 clip positions failed, leaving one Zoom file 'not synced' or 'ambiguous' and therefore skipped at export. Also seen with two equal-length 300 s files overlapping 100 s: score 0.
- **Fix:** When the first window fails, measure the second and then further windows stepped through the clip; accept when one passes and none confidently disagrees. Stop treating `second` as veto-only.
- **Re-check:** Reproduced. A clip that starts 300 s before the recorder, with its loudest part outside the overlap, came back unsynced.

### L-03 One 90 s coherent window is smeared by ordinary clock drift, so weak camera audio stops matching at 20-30 ppm

- **Where:** synco_core.py:95 (90 s width), :121-158 (_peak)
- **What happens:** Camera at the back of a hall (direct-to-reverb -10 dB, SNR -6 dB) with a 20 ppm clock mismatch against the Zoom: 3/12 clips sync versus 12/12 at 0 ppm; 30 ppm 5/12; 50 ppm 0/12. Close camera at -18 dB SNR, 2-min clips: 20 ppm 2/6, 30 ppm 1/6. Even a clean 5-min clip drops from confidence ~1080 to ~80 at 20 ppm and ~58 at 30 ppm, which is inside the range false peaks reach (20-90). The failures are reported as ambiguous. A 15 s window cut from the same clips synced 10/12 at 20 ppm, 10/12 at 30 ppm and 5/12 at 50 ppm. This is a match failure, separate from the accepted 'no time-stretch' limitation.
- **Fix:** Replace the single 90 s window with several ~15-20 s windows and take their consensus (this also yields a drift estimate), or retry the window resampled at +-20/+-40 ppm before giving up.
- **Re-check:** Partly reproduced. On clean audio the match score fell from 1008 to 89 at 30 ppm drift; the weak-audio failures were not rerun.

### L-04 Second-window veto throws away correct matches once drift reaches 50 ppm

- **Where:** synco_core.py:183-185 (tolerance = 0.004 + 50e-6 * distance)
- **What happens:** Clean 5-18 min clips that match correctly on the first window: at 50 ppm drift 9/48 (19%) are rejected, at 100 ppm 37/48 (77%), at 150 ppm 40/48 (83%). 60 s clips with the same drift, which have no second window, sync 48/48. Both windows found the right place; the veto zeroes the score because their offsets differ by the drift itself plus peak smear. Older Zoom recorders against consumer cameras reach this range.
- **Fix:** Widen the tolerance to about 0.010 + 250e-6 * distance. Tested by patching the constant: 72/72 clips at 50-150 ppm sync versus 26/72 today. A false second match is off by seconds, so the veto keeps its purpose.
- **Re-check:** Reproduced. A 10-minute clip synced at 0, 30 and 50 ppm and was rejected at 100 and 150 ppm, although the offset found was right.

### L-05 load_audio reads only the first audio stream and blindly downmixes to mono, turning usable audio into silence

- **Where:** synco_core.py:72-73 (-map 0:a:0 -ac 1), :54 (probe takes first audio stream)
- **What happens:** Reproduced with real ffmpeg files: (a) stereo camera track with L = -R (balanced XLR mic into a stereo 3.5 mm input) decodes to RMS 0.00000 and the clip is not synced; (b) MOV with four mono streams where the scratch mic is on stream 3 decodes silence; (c) 6-channel Zoom poly WAV with the only live mic on channel 4: ffmpeg assumes 5.1 and drops the LFE slot, result silence. In every case has_audio is True, no error is raised, the clip just shows 'not synced'.
- **Fix:** Decode every audio stream without -ac 1 (per stream, or -map 0:a with amerge), reshape to channels and use the channel with the most 100-3500 Hz energy (or try channels in turn) instead of a sum.
- **Re-check:** Read in code (first audio stream only, summed to mono). Not rerun.

### L-06 Reverberant far-camera clips are falsely declared ambiguous because the runner-up search excludes only +-50 ms

- **Where:** synco_core.py:149-151, :158
- **What happens:** Dry recorder near the speaker, camera far away in a live room. RT60 1.5 s with little direct sound: 9-12 of 30 true matches are flagged ambiguous and left unsynced. RT60 2.5 s (church): 18-21 of 30. The runner-up is a later reflection of the same correlation peak 50+ ms away, not a repeat of the audio. RT60 0.8 s: 1 of 30.
- **Fix:** Use an exclusion radius of about 0.3 s. Tested by patching the constant: 30/30 synced in all three reverb cases, and a 2 s music loop is still flagged ambiguous.

### L-07 Clips that simply have no match are labelled 'ambiguous' instead of 'not synced'

- **Where:** synco_core.py:158, :174-179, :254-255, :275-277 (shown by synco_app.py:274-275)
- **What happens:** B-roll or clips shot while the recorder was off. Because noise peaks clear the threshold (L-01) and the two largest noise peaks are always within 20% of each other, 55-58% of unrelated clips against a stationary reference and 99-100% against any reference with level changes come back ambiguous=True. In the session simulations 73 of 76 unmatched clips were flagged. The user reads 'ambiguous' as repeated audio and goes looking for a problem that does not exist; the same label hides the L-02 and L-03 failures.
- **Fix:** Set ambiguous only when the runner-up is itself a significant match (for example runner-up confidence >= 3x threshold after the per-lag normalisation from L-01); otherwise return a plain no-match.
- **Re-check:** Reproduced. 399 of 400 unrelated clips were labelled ambiguous.

### L-08 Audio stream start offset inside the container is discarded, shifting the clip by that amount

- **Where:** synco_core.py:72-73 (raw f32le output drops timestamps), probe() :48-68 never reads start_time
- **What happens:** MOV, MKV and MTS files built so the audio stream starts 0.5 s after the video (ffprobe start_time 0.5 vs 0.0; MTS 1.934667 vs 1.440000): load_audio returns 29.5 s with the leading gap removed and the match reports offset 0.000. An NLE that honours container timing will then play that clip's sound 0.5 s away from the Zoom audio. Camera originals (AVCHD/MTS, MP4/MOV with edit lists) carry smaller offsets of the same kind, which adds a fixed error on top of frame rounding.
- **Fix:** Read start_time of the video stream and of the chosen audio stream in probe(), then pad or trim (audio_start - video_start) * sr samples at the head of the decoded audio (or subtract that value from the clip start).

### L-09 All videos in one folder and no external audio: nothing is compared and every clip stays 'not synced' with no hint

- **Where:** synco_core.py:243-245
- **What happens:** User copies both cameras' cards into one folder (or adds a single folder of overlapping videos) without a recorder WAV. The same-folder skip removes every pair: 0 calls to _match, all rows 'not synced'. Adding a WAV to that folder makes it work, which shows the rule is the cause.
- **Fix:** Apply the same-folder skip only when files from other folders or audio-only files exist, or run a final pass over still-unsynced clips with the rule switched off.
- **Re-check:** Read in code.

### L-10 Unconnected groups are laid out in seed-filename order, not recording order

- **Where:** synco_core.py:222-228, :266-269
- **What happens:** ZOOM0001 group, ZOOM0002 group, and a later camera-only group whose longest clip is A003.MP4: the timeline comes out as A003 group at 0 s, ZOOM0001 at 110 s, ZOOM0002 at 270 s. The group recorded last is placed first because the sort key starts with the casefolded seed name; mtime only breaks ties between identical names.
- **Fix:** Sort components by estimated recording start of the seed (mtime minus duration) and use the name only as a tiebreak.
- **Re-check:** Read in code.

## XML export and command line

| ID | Severity | Finding | Checked |
|---|---|---|---|
| X-01 | high | CLI overwrites a source media file with the XML when OUT.xml is omitted | Re-checked |
| X-02 | high | Frame math uses the raw fps float while <rate> declares a rounded timebase/NTSC flag, so non-exact rates drift by seconds | Re-checked |
| X-03 | medium | Zoom BWF start timecode is dropped; recorder files are written with timecode 00:00:00:00 | Auditor only, not reproduced |
| X-04 | medium | Lane reuse tolerates only a 1-frame overlap, so spanned clips of one camera spill onto extra video/audio tracks | Auditor only |
| X-05 | medium | Camera identity is the file's immediate parent folder, not the folder the user added | Re-checked |
| X-06 | medium | Only the first audio stream and its first two channels reach the timeline | Auditor only |
| X-07 | medium | Export with zero synced clips writes an empty sequence and reports success | Re-checked |
| X-08 | medium | CLI validates the output path only after the full sync, then dies with a traceback and no result table | Auditor only |
| X-09 | low | Track order and sequence frame size depend on which clip happens to start first | Auditor only |
| X-10 | low | Mono sources are routed to output channel 1 only | Auditor only, not reproduced |
| X-11 | low | --fps is not validated: negative values produce negative frame numbers, 0 silently means auto | Auditor only |
| X-12 | low | CLI hides read errors and ambiguous matches behind the same '-' as an ordinary non-match | Auditor only |

### X-01 CLI overwrites a source media file with the XML when OUT.xml is omitted

- **Where:** synco_core.py:446-449 and 458 (open(out_path,"wb") at 439)
- **What happens:** User runs `python synco_core.py camA\A001.mov camB\B001.mov zoom\ZOOM0001.WAV` and forgets the output name. argparse binds the first positional to OUT.xml, syncs the other two, then export_xmeml truncates A001.mov and writes the timeline into it. Reproduced on a sacrificial copy: the 712,356-byte MOV became a 10,183-byte file starting with `<?xml version="1.0"`, exit code 0, no warning. Camera original is gone. An existing .xml is also overwritten without notice.
- **Fix:** Validate before sync: `out = Path(args.out_path); if out.suffix.lower() != ".xml" or out.is_dir(): parser.error("OUT must be a .xml file")`. Better: make the output a required `-o/--output` option and refuse to overwrite an existing file without `--force`.
- **Re-check:** Read in code. The first argument is always taken as the output file.

### X-02 Frame math uses the raw fps float while <rate> declares a rounded timebase/NTSC flag, so non-exact rates drift by seconds

- **Where:** synco_core.py:286-290 (_rate), 384-385, 342, 322; fps chosen at 457 and synco_app.py:297-300
- **What happens:** _rate marks NTSC only when fps is within 0.001 of 24/30/60*1000/1001, yet all positions are seconds*fps. `--fps 23.98` writes timebase 24 / ntsc FALSE (true 24.000 fps) while a clip at 5300 s is put on frame 127094 = 5295.58 s: 4.4 s out of sync with the Zoom track. Auto fps takes ffprobe avg_frame_rate of the first clip: 29.98 (phone/VFR) -> 30/FALSE, -3.5 s at 88 min; a generated VFR clip (avg 13320000/449449 = 29.636) run through the CLI gave sequence 30/FALSE and a clip truly at 40.0 s placed at frame 1185 = 39.5 s. 48000/1001 and 120000/1001 are declared 48/120 non-NTSC (-5.3 s at 88 min). 23.976, 29.97, 59.94 and exact n/1001 values are fine.
- **Fix:** Snap fps once to a standard (timebase, ntsc) pair: nearest of 24/25/30/48/50/60/100/120 and their 1000/1001 variants. Then use the exact effective rate (timebase*1000/1001 when ntsc, else timebase) for every seconds-to-frames conversion: clip start/length, file duration, timecode frame. Apply the same snapping to the per-file source_fps.
- **Re-check:** Reproduced. fps 23.98 is written as 24 fps and a clip at 5300 s lands at 5295.58 s.

### X-03 Zoom BWF start timecode is dropped; recorder files are written with timecode 00:00:00:00

- **Where:** synco_core.py:343 (_file_element) fed by probe lines 57-59
- **What happens:** H-series WAVs are BWF with a bext time_reference (time of day). ffprobe exposes it as tag `time_reference`, not `timecode`, so probe returns timecode None and the XML states the file starts at 00:00:00:00, frame 0. Reproduced: WAV with time_reference=2400000000 (13:53:20) -> `<string>00:00:00:00</string><frame>0</frame>`. Resolve reads the BWF timecode itself and by default conforms on embedded source timecode, so the XML source range 00:00:00:00+ does not lie inside media that starts at 13:53:20:00: expected result is 'timecode extents do not match' / offline or shifted recorder audio, the one track the user needs. Premiere uses <in> as an offset from media start and is not affected. Resolve behaviour not tested here.
- **Fix:** In probe, when no timecode tag exists and tags.time_reference is present, set start seconds = int(time_reference) / sample_rate; in _file_element write the timecode from it (frame = round(seconds * rate), string built from that frame count). Keep 00:00:00:00 only when neither exists.

### X-04 Lane reuse tolerates only a 1-frame overlap, so spanned clips of one camera spill onto extra video/audio tracks

- **Where:** synco_core.py:389-398
- **What happens:** One continuous take split by the camera into A001/A002/A003, each chunk synced independently. With 30-50 ppm clock drift over a 20 min chunk the placed chunks overlap by 36-60 ms. Hand-built export, 34 ms overlap at 59.94 fps: A001 on V1 (599-72527), A002 start 72525 fails `lane["end"] <= start + 1` and gets a new lane = V3, camera B sits on V2 between them, A003 returns to V1, plus two extra audio tracks (A7/A8). Same at 25 fps with a 60 ms overlap (A002 on V3). Split Zoom WAV files in one folder behave the same. One-track-per-camera is lost and the take checkerboards across tracks.
- **Fix:** A single device cannot overlap itself, so treat small overlaps as contiguous: select the lane with `lane["end"] <= start + round(0.5 * fps)` (or any overlap under about 1 s) and keep the existing trim of the previous items' end/out, which already works for any overlap size. Optionally snap start to the previous end when the gap is 1-2 frames to avoid a black frame between chunks.

### X-05 Camera identity is the file's immediate parent folder, not the folder the user added

- **Where:** synco_core.py:388 (same assumption in sync 218/243); recursion at synco_app.py:180 and CLI rglob at synco_core.py:453
- **What happens:** User adds the folder CamA that contains DCIM\100CANON and DCIM\101CANON (card rollover, Day1/Day2, card1/card2), or a Canon XF / P2 style card with one folder per clip. GUI and CLI both recurse, but lanes are keyed by path.parent. Hand-built export of CamA\DCIM\100CANON + 101CANON and CamB\CONTENTS\CLIPS001\AA0001..AA0003 produced 5 video tracks and 12 audio tracks for 2 cameras plus Zoom (V1 and V4 = CamA, V2/V3/V5 = CamB, one track per clip folder).
- **Fix:** Record the user-supplied root on each result (e.g. result["group"] set in add_media for folder adds and in the CLI directory loop) and key `groups` by `result.get("group", path.parent)`; use the same key for the same-camera skip in sync.
- **Re-check:** Read in code.

### X-06 Only the first audio stream and its first two channels reach the timeline

- **Where:** synco_core.py:403 and 350 (probe lines 54, 66)
- **What happens:** Pro-camera MXF with 4 mono audio streams (shotgun on ch1, lav on ch2): a generated C001.mxf run through the CLI gives `<channelcount>1</channelcount>` and a single audio clipitem (source channel 1). Channels 2-4 are missing in the NLE timeline. A MOV with one 4-channel stream declares channelcount 4 but only channels 1-2 are placed (`min(channels, 2)`). Nothing tells the user that channels were dropped.
- **Fix:** In probe sum channels across all audio streams (keep per-stream counts so <media> can carry one <audio> entry per stream). In export iterate `range(1, total_channels + 1)`, one track/clipitem per source channel with sourcetrack trackindex n and outputchannelindex alternating 1/2. At minimum surface a warning listing clips with dropped channels.

### X-07 Export with zero synced clips writes an empty sequence and reports success

- **Where:** synco_core.py:354 and 437-441; CLI 456-463; synco_app.py:101 and 284-306
- **What happens:** CLI on a folder without media, on two unrelated recordings, or with a mistyped input path: a 1.4 KB XML with no tracks and <duration>0</duration> is written, only the header or '-' rows are printed, exit code 0 (all three reproduced). In the GUI the Export button is enabled whenever results exist (line 101), so after a sync where nothing matched the user confirms the 'will be skipped' dialog and sees 'Exported ...' for a timeline with nothing in it (GUI path read from code, not run).
- **Fix:** At the top of export_xmeml: `if not clips: raise ValueError("No synced clips to export")` (the GUI worker already shows exceptions). CLI: exit 1 with a message when no inputs were found or nothing synced, and skip the export.
- **Re-check:** Reproduced. An export with nothing synced writes a 1.4 KB file and raises no error.

### X-08 CLI validates the output path only after the full sync, then dies with a traceback and no result table

- **Where:** synco_core.py:456-459 (open at 439)
- **What happens:** Output folder mistyped or missing, or the user puts the output last (`synco_core.py camB zoom out.xml` binds OUT to the folder camB and treats out.xml as an input). The whole sync runs with no progress output (sync is called without a progress callback; minutes for 90 min recordings), then FileNotFoundError / PermissionError traceback, exit 1. The offsets table is never shown because export runs before the print loop. Both cases reproduced.
- **Fix:** Before sync: `parser.error` if `Path(out).parent` is not a directory or out is a directory. Print the table before exporting, pass a progress callback that writes to stderr, and catch OSError around export to print a one-line message.

### X-09 Track order and sequence frame size depend on which clip happens to start first

- **Where:** synco_core.py:354, 363, 376-394, 404-405
- **What happens:** Tracks are created on first use while iterating clips by start time. If camera B rolled before camera A: V1 = camB, V2 = camA. Zoom audio is A1-2 when the recorder started first, otherwise A3-4 or A5-6 (camB first, Zoom last -> Zoom on A5/A6). A camera whose first clip is mono and a later clip stereo gets its channels on non-adjacent tracks (A1 and A4 with Zoom on A2-3). Sequence width/height come from the earliest video clip: a 4K B-cam that starts first yields a 3840x2160 sequence for a 1080p A-cam. The layout changes from shoot to shoot, so the editor cannot rely on 'A-cam is V1, recorder is A1/A2'.
- **Fix:** Create groups and their tracks up front in a deterministic order (input/folder order for cameras; recorder audio first or last by a fixed rule; allocate two audio tracks for a group if any of its clips is stereo) before placing clips. Take the sequence size from the first camera folder or the most common clip size.

### X-10 Mono sources are routed to output channel 1 only

- **Where:** synco_core.py:433-436
- **What happens:** A camera with a mono mic, or a mono lav WAV, gets one audio track with `<outputchannelindex>1</outputchannelindex>` inside the stereo output group (confirmed in generated XML; two different mono sources both get index 1). FCP7 XML from third-party tools imports into Premiere with tracks panned according to this index (stereo pairs arrive as L/R), so the mono clip is expected to play hard left. Not verified in Premiere.
- **Fix:** Check one mono import in Premiere. If it is panned left, emit mono sources on a pair of tracks (two clipitems, both sourcetrack trackindex 1, outputchannelindex 1 and 2, linked), which centres the sound in any importer without relying on pan filters.

### X-11 --fps is not validated: negative values produce negative frame numbers, 0 silently means auto

- **Where:** synco_core.py:447 and 457
- **What happens:** `--fps -5` writes `<timebase>-5</timebase>`, clip start -25 / end -125, file duration -300 and exits 0. `--fps 0` falls through `args.fps or ...` to auto detection. With audio-only inputs the CLI falls back to 25 while the GUI falls back to 30 (synco_app.py:300), so the same material gives different timelines.
- **Fix:** Use an argparse type that rejects values <= 0 (and unreasonably large ones), test `args.fps is None` instead of truthiness, and share one default constant between CLI and GUI.

### X-12 CLI hides read errors and ambiguous matches behind the same '-' as an ordinary non-match

- **Where:** synco_core.py:459-463
- **What happens:** `synco_core.py out.xml nope.mp4 zoom\ZOOM0001.WAV` (typo, unreadable file, unsupported codec): sync stores result["error"], but the table prints `nope.mp4  -  -` and exits 0, identical to a clip that simply did not match; result["ambiguous"] is not shown either. Rows show basenames only, so C0001.MP4 from two cards cannot be told apart.
- **Fix:** Add a Status column (synced / not synced / ambiguous / error: <message>), write errors to stderr, print the path relative to its input root, and return a non-zero exit code when any input failed to read.

## UI and UX

| ID | Severity | Finding | Checked |
|---|---|---|---|
| U-01 | high | Progress bar freezes for minutes while matching against a long recorder file; no Cancel, no close confirmation | Auditor only |
| U-02 | high | Separate recording groups are shown as one synced timeline; reference clip and group are never displayed | Re-checked |
| U-03 | high | The 'one folder = one camera' rule is invisible: a flat folder of camera clips gives 'Synced 0 of 3' with no reason, and the Folder column cannot tell cameras apart | Re-checked |
| U-04 | medium | Why a clip failed is never shown; confidence is a raw number; failed rows look like good rows and cannot be sorted together | Re-checked |
| U-05 | medium | FPS 'Auto' silently takes the first clip in list order that has a frame rate; mixed-rate shoots get no warning and the chosen rate is never shown | Auditor only |
| U-06 | medium | Removing or adding a single clip throws away the entire sync; Clear and window close discard results without asking | Auditor only |
| U-07 | medium | Sync/Export row, progress bar and status line disappear at window sizes the app allows; Export label is clipped at minimum width | Re-checked |
| U-08 | medium | 'Unsynced clips' confirmation lists every full path with no limit and grows far beyond the screen | Auditor only |
| U-09 | medium | Export is enabled and reports success when nothing synced; the success message carries no summary and the path cannot be opened or copied | Auditor only |
| U-10 | medium | No drag-and-drop from Explorer; every camera folder needs its own trip through the folder picker | Auditor only |
| U-11 | low | Process is DPI-unaware, so the window is bitmap-stretched on scaled 4K displays; hard-coded pixel sizes break as soon as awareness is switched on | Auditor only, not reproduced |
| U-12 | low | Table basics missing: Delete, Ctrl+A and Enter do nothing, long names are cut with no way to read them, and the progress bar colours read inverted | Auditor only |

### U-01 Progress bar freezes for minutes while matching against a long recorder file; no Cancel, no close confirmation

- **Where:** synco_app.py:254-262 (sync), synco_app.py:106-123 (start_worker has no cancel path); root cause of the single step at synco_core.py:248-257 (one report() per reference file, none per clip)
- **What happens:** Ran the real app on one 90-min WAV plus 12 three-minute clips in 3 folders. Reading took 8.8 s, then the bar sat at 14/26 with the unchanged text 'Matching against ZOOM0007.WAV' for 192 s of a 201 s sync (about 16 s per clip here, other processes were running; it scales linearly with clip count, so 60 clips is roughly a quarter of an hour at one bar position). All buttons are disabled, there is no Cancel, and the only way out is closing the window, which quits instantly without asking and loses the clip list. An editor used to PluralEyes will assume it hung. Screenshot: <scratch>\audit\ui\shots\20_long_matching_stuck.png
- **Fix:** In synco_core.sync call report() inside the `for _, parent, i in sorted(edges)` loop with the clip name and a per-clip counter ('Matching A001_C004.mp4 (7 of 36)'), and size `total` accordingly. In the app add a Cancel button enabled only while busy that sets a threading.Event; the progress callback raises a small Cancelled exception when the event is set (verified: raising from the progress callback unwinds sync() cleanly), and poll_events treats it as 'Sync cancelled' instead of an error dialog. Add root.protocol('WM_DELETE_WINDOW', ...) that asks before closing while busy.

### U-02 Separate recording groups are shown as one synced timeline; reference clip and group are never displayed

- **Where:** synco_app.py:264-282 (sync_finished ignores result['reference'] and result['component']); synco_app.py:55 (no column for it)
- **What happens:** Recorder stopped and restarted (ZOOM0001.WAV 60 s, ZOOM0002.WAV 40 s, clips cut from each). After Sync the table shows ZOOM0002.WAV at Start 0:01:10.000 and its clips at 0:01:14 / 0:01:22, formatted exactly like measured positions, and the status says 'Synced 9 of 12 clips.' In reality group 2 was just parked 10 s after the end of group 1 (core cursor + 10.0); the two groups are not in sync with each other. Nothing in the UI says there are 2 groups, which clip is the reference of each (both reference rows simply have an empty Confidence cell), or which group a clip belongs to. The editor will trust a relative position that was never measured.
- **Fix:** Add a 'Group' column filled from result.get('component') + 1, print 'reference' in the Confidence cell when result['reference'] is true, and make the status read e.g. 'Synced 9 of 12 clips in 2 separate groups (groups are laid end to end, not in sync with each other)'. Optionally insert the rows under one parent item per group (Treeview show='tree headings').
- **Re-check:** Seen in the auditor's screenshot.

### U-03 The 'one folder = one camera' rule is invisible: a flat folder of camera clips gives 'Synced 0 of 3' with no reason, and the Folder column cannot tell cameras apart

- **Where:** synco_app.py:29 and 251 (only hint is 'Add media files or a folder to begin.'), synco_app.py:228 (Folder = path.parent.name), synco_app.py:282 (status after sync)
- **What happens:** First trial of the tool: three overlapping clips from three cameras copied into one folder, Add Folder, Sync. Result: 'Synced 0 of 3 clips.', every row 'not synced', no explanation. The same three files left in their own camera folders give 'Synced 3 of 3'. The core deliberately never compares two video clips from the same folder, but the window never says that a folder is a camera, so the user concludes the matcher is broken. Second effect: two Sony cards (camC\PRIVATE\M4ROOT\CLIP and camD\PRIVATE\M4ROOT\CLIP) both show Folder = 'CLIP', so the per-camera grouping that decides the video tracks cannot be read from the table.
- **Fix:** Change the idle hint and add a placeholder label over the empty table: 'Add one folder per camera plus the recorder audio. Clips in the same folder are treated as one camera.' Show the folder relative to the common root of all clips (os.path.relpath(parent, os.path.commonpath(parents))) instead of the leaf name. When a sync ends with 0 synced and all video clips share one parent folder, say so in the status instead of the bare count.
- **Re-check:** Seen in the auditor's screenshot (the empty window has one line of guidance).

### U-04 Why a clip failed is never shown; confidence is a raw number; failed rows look like good rows and cannot be sorted together

- **Where:** synco_app.py:223-228 (row), synco_app.py:269-280 (labels 'error' / 'ambiguous' / 'not synced', confidence f'{:.1f}'), synco_app.py:58 (headings have no command), synco_app.py:119 and 141-143 (error dialog text = str(exc))
- **What happens:** After Sync: garbage.mp4 shows 'error' (the ffprobe text flashed once in the status line at add time and was overwritten; result['error'] is kept but never displayed). A video with no audio track shows 'not synced', same as a clip that simply did not match. 'ambiguous' is unexplained. Confidence reads 574.6, 804.7, 1094.1 while the accept threshold is about 8, so the editor cannot tell a marginal 9 from a solid match. All rows are black on white (no tags), and the headings do not sort, so in a 150-clip shoot the failures have to be found by scrolling. A sync-level exception with an empty message (MemoryError()) produced a completely blank error dialog. The add-time failure message repeats the full path twice and takes 3 status lines (237 chars).
- **Fix:** Replace the overloaded Start text with a 'Status' column holding a reason: 'no audio track' (info['has_audio'] false), 'unreadable: <last line of the error>', 'matches more than one place', 'no match found'. Tag rows (tree.tag_configure('bad', foreground='#b00020'); 'weak' for confidence under about 2x the threshold) and print confidence as 'weak 9.2' / 'good 57'. Add a 6-line heading sort (tree.heading(col, command=...) using tree.move). In start_worker use `str(exc) or type(exc).__name__`.
- **Re-check:** Seen in the auditor's screenshot.

### U-05 FPS 'Auto' silently takes the first clip in list order that has a frame rate; mixed-rate shoots get no warning and the chosen rate is never shown

- **Where:** synco_app.py:297-300 (export), synco_app.py:73-77 (unexplained 'Auto' entry)
- **What happens:** List contained 25 fps (camA), 29.97 fps (camB) and 50 fps (camC/camD) clips. Export with Auto wrote a sequence with timebase 25 / ntsc FALSE because camA sorts first; no dialog, no status text, and the success message does not mention the rate. The pick also counts clips that did not sync or errored, so a stray 50 fps B-roll file in the alphabetically first folder would set the whole multicam sequence to 50. The editor only finds out after import. With no video at all the GUI falls back to 30 while the CLI falls back to 25.
- **Fix:** Resolve Auto from synced video clips only, using the most common value (collections.Counter). Show it: set the combobox text to 'Auto (25)' after sync. If synced clips have more than one distinct rate, or a manual choice differs from all of them, add one line to the pre-export confirmation ('Clips are 25, 29.97 and 50 fps; the sequence will be 25 fps').

### U-06 Removing or adding a single clip throws away the entire sync; Clear and window close discard results without asking

- **Where:** synco_app.py:238-245 (remove_selected -> invalidate_sync), synco_app.py:207-214 (media_added), synco_app.py:247-252 (clear), synco_app.py:230-236
- **What happens:** After a sync (9 of 12), selected the one unrelated, unsynced clip and pressed Remove Selected to get it out of the export warning. Every row went back to 'not synced', results became None and Export was disabled; the status only says 'Removed 1 clip(s).' On the 90-minute set that is another 3+ minutes of waiting for no reason, since the remaining offsets are still valid. Clear sits next to Remove Selected and wipes list and results with one click; closing the window does the same.
- **Fix:** In remove_selected keep the results: `removed = set(selected); self.results = [r for r in self.results if os.path.normcase(os.path.abspath(r['path'])) not in removed]` and do not call invalidate_sync (export only reads self.results). Before discarding results in media_added / clear / window close, ask once: messagebox.askokcancel('Synco', 'This discards the current sync of N clips.').

### U-07 Sync/Export row, progress bar and status line disappear at window sizes the app allows; Export label is clipped at minimum width

- **Where:** synco_app.py:33 (minsize 720x380), synco_app.py:43-84 (pack order: table before options/progress/status), synco_app.py:56 (Treeview default height=10 requests 291 px)
- **What happens:** The layout needs 470 px of height, but minsize allows 380. Resized to 720x400: the options row is squashed to an 8 px strip (Sync and Export unusable) and the progress bar and status line are outside the window; at 720x380 nothing below the table is visible at all. Pack gives the table its full requested height first and starves whatever was packed later. At 720 px width the options row needs 702 px but only 688 are available, so the last button reads 'Export XML (Premiere / Resol'. A multi-line status has the same effect at larger sizes (at 900x500 a 3-line status is already clipped). Screenshots: <scratch>\audit\ui\shots\07_700x400.png and <scratch>\audit\ui\shots\08_min_720x380.png
- **Fix:** Pack the bottom rows first with side='bottom' (status_label, then self.progress, then options) and pack `table` last with fill='both', expand=True; create the Treeview with height=3 so it is the widget that shrinks. Applied from outside the app this keeps every row visible at 720x380 (<scratch>\audit\ui\shots\40_fix_720x380.png). Raise minsize width to 760 or shorten the label to 'Export XML'.
- **Re-check:** Seen in the auditor's screenshot at 720x380.

### U-08 'Unsynced clips' confirmation lists every full path with no limit and grows far beyond the screen

- **Where:** synco_app.py:286-291
- **What happens:** Measured the real native dialog: 12 unsynced clips = 465 px tall, 60 clips = 933 px, 200 clips = 2753 px tall on a 1080p screen with the OK button at y=2712, i.e. unreachable with the mouse (only Enter/Esc work). A B-roll folder or a camera that was not rolling during the recorder take easily produces 60+ unsynced clips. Each entry is a full path that wraps to two lines, which hides the file name the editor is looking for.
- **Fix:** Show counts and a capped list of names: f'{len(unsynced)} of {len(results)} clips have no sync position and will be left out:' + first 10 Path(...).name + f'... and {n - 10} more'. The full list is already in the table (see U-04 for making it sortable).

### U-09 Export is enabled and reports success when nothing synced; the success message carries no summary and the path cannot be opened or copied

- **Where:** synco_app.py:101 (export enabled whenever results is not None), synco_app.py:284-306
- **What happens:** Sync of three files ended 'Synced 0 of 3 clips.' Export stayed enabled, wrote an XML with 0 clipitems and the status said 'Exported ...\empty.xml - import via File > Import (Premiere) or File > Import > Timeline (Resolve)'. The editor imports an empty sequence. On a normal export the only confirmation is that same status line: it does not say how many clips or camera tracks were written, how many were skipped or which frame rate was used, and it is a plain label, so the path cannot be clicked or copied. The save dialog always proposes 'synco_multicam.xml' regardless of the sequence name.
- **Fix:** Enable Export only when any(r['start'] is not None for r in self.results), otherwise show 'Nothing to export - no clip has a sync position'. On success show a messagebox with the summary ('Exported 9 clips on 4 video tracks at 25 fps, 3 skipped') plus the two import hints, and offer 'Show in Explorer' via subprocess.Popen(['explorer', '/select,', os.path.normpath(path)]). Use the sequence name for initialfile.

### U-10 No drag-and-drop from Explorer; every camera folder needs its own trip through the folder picker

- **Where:** synco_app.py:46-47 and 159-169 (Add Files / Add Folder are the only inputs; add_media takes one folder)
- **What happens:** PluralEyes and Syncaila users drag the card folders onto the window. Here dropping does nothing, and askdirectory selects one folder at a time, so 3 cameras plus the recorder is four picker round trips unless the user works out that picking the common parent recurses. This is the first interaction of every session.
- **Fix:** Stdlib only, about 35 lines of ctypes: shell32.DragAcceptFiles(hwnd, True) on root.winfo_id() and self.tree.winfo_id(), subclass the window with user32.SetWindowLongPtrW(hwnd, -4, WNDPROC) and handle WM_DROPFILES (0x0233) with DragQueryFileW / DragFinish. Prototype at <scratch>\audit\ui\exp_dnd2.py added a dropped folder to the real app (tested with a posted WM_DROPFILES, not a real mouse drag). Two rules from the prototype: inside the WNDPROC only do self.events.put(('drop', paths)) and handle it in poll_events (calling tkinter from the WNDPROC killed the interpreter with 'Fatal Python error: PyEval_RestoreThread'), and keep a reference to the WNDPROC object. Let add_media accept a mixed list of files and folders. Free extra: also add sys.argv[1:] at startup so folders can be dropped on a shortcut.

### U-11 Process is DPI-unaware, so the window is bitmap-stretched on scaled 4K displays; hard-coded pixel sizes break as soon as awareness is switched on

- **Where:** synco_app.py:309-311 (main creates Tk without declaring DPI awareness), synco_app.py:32-33, 39, 57 (pixel constants: geometry, minsize, rowheight=26, column widths)
- **What happens:** GetProcessDpiAwareness for the app's python.exe returned 0 (unaware). On a 4K monitor at 150-200 percent Windows therefore renders the 960x550 window at 96 dpi and scales the bitmap, giving soft text next to Premiere/Resolve. This display is 1080p at 100 percent, so the blur itself was not observed. Simulating the naive fix (Tk scaling for 200 percent, constants unchanged): font line height 37 px in 26 px rows so rows overlap, headers truncate to 'Duratic' / 'Confid', and the Export button is pushed out of the window (<scratch>\audit\ui\shots\30_sim_200pct.png).
- **Fix:** Before tk.Tk(): try: ctypes.windll.shcore.SetProcessDpiAwareness(1) except Exception: pass. Then scale = root.winfo_fpixels('1i') / 96 and multiply geometry, minsize, paddings and column widths by it; set rowheight from the font: tkfont.Font(font=('Segoe UI', 10)).metrics('linespace') + 8.

### U-12 Table basics missing: Delete, Ctrl+A and Enter do nothing, long names are cut with no way to read them, and the progress bar colours read inverted

- **Where:** synco_app.py:66 (only <<TreeviewSelect>> is bound), synco_app.py:57-61 (Name/Folder share the stretch, no tooltip or horizontal scroll), synco_app.py:36 and 81 (clam theme progress bar)
- **What happens:** With a row selected and the table focused, Delete removed nothing and Ctrl+A left 1 of 12 rows selected; Enter on the focused Sync button did not start it (ttk buttons only bind Space). 'B_CAM_interview_wide_shot_take_03_final_FINAL_v2_2026-11-17_GH010042.mp4' needs 456 px but the Name column is 315 px at the default size, so it is cut mid-glyph with no ellipsis and the unique part (GH010042) is the hidden part, while Folder gets 210 px for a 4-character value. In the clam theme the bar fill is the same light grey as the window and the trough is darker, so the idle bar looks full and the finished bar looks empty (compare shots 05_exported.png and 04_synced.png in <scratch>\audit\ui\shots).
- **Fix:** self.tree.bind('<Delete>', lambda e: self.remove_button.instate(['!disabled']) and self.remove_selected()); self.tree.bind('<Control-a>', lambda e: self.tree.selection_set(self.tree.get_children())); root.bind('<Return>', ...) to invoke Sync when enabled. Make only Name stretch (Folder fixed about 120) and show the selected row's full path in the status line or a detail label on <<TreeviewSelect>>. style.configure('Horizontal.TProgressbar', background='#2f6fde', troughcolor='#ecebe8') (checked in the fix screenshot).
