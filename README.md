# Synco deliverables

## Windows distribution

With 64-bit Python 3.11, the requirements, PyInstaller 6.20.0 and the Gyan FFmpeg 9.0.2 full build installed, run `.\packaging\build.ps1` from PowerShell. Set `SYNCO_FFMPEG_DIR` to select the directory containing both media executables. The build produces `dist/Synco/` and a versioned win64 ZIP. Extract the entire ZIP before running `Synco.exe` or `synco-cli.exe`. The console executable accepts the same options as `synco_core.py`.

Run `python test_distribution.py --bundle dist/Synco` to check the screenshot and generated timeline exports with a system-only PATH. The same test checks update handling with a mock feed and tries an FCPXML import when a running Resolve instance is reachable.

In **Edit > Preferences**, enable **Check for updates** and enter an HTTP(S) JSON feed URL to check at startup. The feed supplies `version`, `url` and `notes`. Download opens the release page in your browser. Both settings start empty or off.

To use the Media Pool utility, follow the [Resolve installation instructions](resolve/README.md).

Add one folder per camera and the recorder audio, then sync. The File menu exports timelines, merged clips and sync reports. Choose **Also export auto rough cut** for a second timeline in each selected format. **View → Show rough cut** displays its shots above the tracks. Edit the shot limits and versioned naming in **Edit → Preferences**.

```powershell
python synco_core.py CamA CamB Recorder --out Exports --project "Concert" --sequence "Set One" --format xml,fcpxml,otio --rough-cut --report --pdf
python synco_core.py CamA CamB Recorder --merge-dir Merged --keep-camera-audio
python synco_core.py --watch Incoming --out Exports --format xml,otio
python synco_core.py --batch Incoming --out Exports
```

Folder exports use the project, deliverable type, name and next free version. Timeline and report names use the sequence. Merged clips use the source clip name, and per-track EDLs include the track name. An explicit `-o FILE` or **Custom name** supplies the timeline filename. Use `--legacy-names` for older folder naming. Legacy merged clips are named `<source>_synced.mov` or `<source>_synced.mp4`.

## Merged audio and clock drift

Synco copies the camera video packets. It seeks separately into each overlapping recorder file, writes PCM at the corresponding camera sample positions and fills uncovered intervals with silence. If recorders overlap, the earliest-starting take supplies audio until it ends. The output contains 48 kHz, 24-bit PCM in MOV or 320 kb/s AAC in MP4. The optional second track contains the first camera audio stream. Stream copying requires the source video codec to be supported by the output container.

The synchronizer measures reference seconds per source second as `1 + drift_ppm / 1,000,000`. With camera scale C and recorder scale R, one camera second requires C/R recorder seconds. For a scratch PCM clock of F Hz, FFmpeg's `aresample` generates round(F × R/C) samples per recorder second. Reading those samples at F Hz puts the recorder audio on the unchanged camera clock. Equal clocks need only ordinary sample-format conversion. Synco selects an intermediate rate that approximates the measured ratio and removes the temporary PCM after muxing each clip. Allow space in the destination for the staged videos and one uncompressed audio intermediate.

## Rough cuts and batch jobs

The cut planner scores camera envelopes relative to each clip's mean, favors quiet edit points and uses stable ordering for ties. Defaults are 3–12 seconds. Isolated coverage shorter than the minimum produces a shorter shot. A single available angle can span adjacent shots. Coverage gaps remain gaps, and recorder tracks retain their sync positions. AAF uses recorded playback speed.

Place each job directly under the incoming folder, with camera folders and recorder audio inside it. Watch mode checks file lists, sizes and modification times for 30 seconds of stability and rechecks before archiving. Batch mode takes one pass over the folders present at startup. Each completed job has a log in `_done` or `_failed`. Timeline media references point to the archive, so keep it with the exported timelines.
