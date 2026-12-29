<p align="center"><img src="docs/images/banner.png" alt="Synco: sync every camera to your recorder" width="100%"></p>

<p align="center">
  <a href="https://github.com/Sdomit/Synco/releases"><img src="https://img.shields.io/github/v/release/Sdomit/Synco?display_name=tag" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-GPL--3.0--or--later-blue" alt="GPL-3.0-or-later"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%20%2F%2011%20x64-0078D4" alt="Windows 10 and 11 x64">
  <img src="https://img.shields.io/badge/python-3.11-3776AB" alt="Python 3.11">
  <a href="#supported-formats"><img src="https://img.shields.io/badge/formats-XML%20%7C%20FCPXML%20%7C%20EDL%20%7C%20AAF%20%7C%20OTIO-16826C" alt="XML, FCPXML, EDL, AAF and OTIO"></a>
</p>

<p align="center"><small><a href="https://www.sarmaddomit.com/">Made by Sarmad Domit</a></small></p>

<p align="center"><b><a href="https://github.com/Sdomit/Synco/releases/latest">Download for Windows</a></b> &nbsp;·&nbsp; <a href="#quick-start">Quick start</a> &nbsp;·&nbsp; <a href="#supported-formats">Formats</a> &nbsp;·&nbsp; <a href="#how-it-works">How it works</a></p>

![Synco showing the wedding demo with a multicam viewer and waveform timeline](docs/images/hero.png)

## Why Synco

Synco is a desktop app and CLI for editors who want an open-source alternative to PluralEyes or Syncaila.

- **Sync by audio.** Match camera scratch audio to a field recording and review low-confidence or unmatched clips.
- **Preserve recorder gaps.** Use Broadcast Wave timestamps when available to place split or restarted recordings on the recorder clock.
- **Correct clock drift.** Estimate drift from confident audio matches and write speed correction in formats that can carry it.
- **Export to your editor.** Create timelines for Premiere Pro, DaVinci Resolve, Final Cut Pro, Avid Media Composer and OpenTimelineIO pipelines.

| Feature | What you can do |
| --- | --- |
| Sync | Match multiple cameras to recorder audio with parallel analysis and a reusable cache. |
| Timeline & playback | Review waveforms in single or multicam view, rename tracks, mute or solo audio, and nudge or place clips with undo. |
| Export formats | Export XML, FCPXML, EDL, AAF and OTIO in one pass. |
| Deliverables | Create synced MOV or MP4 clips, automatic rough cuts, and HTML or PDF sync reports. |
| Pipeline | Save and relink `.synco` projects, use versioned output names, and process incoming jobs in watch or batch mode. |

## Download

For Windows 10 (version 1809 or later) or 11 x64, the recommended download is **Synco-0.1.7-Setup.exe**. Setup installs Synco for your account by default and offers a desktop shortcut and plugins for detected editors. [GitHub Releases](https://github.com/Sdomit/Synco/releases)

The installer is unsigned. If SmartScreen shows **Windows protected your PC** when opening the installer from the official release, choose **More info** → **Run anyway**.

For a portable installation, download **Synco-0.1.7-win64.zip** from the same release and extract the entire folder. Both downloads include the desktop app, CLI, FFmpeg, FFprobe and offline editor plugins.

## Updating

Synco checks GitHub for a stable release on startup at most once a day. Change **Check for updates automatically** or **Include pre-releases** in **Edit > Preferences**. **Help > Check for updates now** checks immediately, including versions you previously skipped.

Choose **Release notes** to review a release, **Later** to dismiss it, or **Skip this version** to hide it on future startups. **Download and install** saves Setup in `%LOCALAPPDATA%\Synco\updates`, verifies its SHA-256 checksum and asks you to close Synco before opening the normal installer wizard.

For an existing installation, run Setup over the old version. It reuses your folder and installation scope, preserves projects, settings and cache, and refreshes installed editor plugins. Select the plugins task to add integrations for newly detected editors. Restart open editors after Setup finishes. **Plugins > Install editor plugins > Update all** retries outdated integrations. To stay portable, extract the new ZIP into a fresh folder and update installed plugins from that copy.

## Quick start

### Desktop app

1. Open **Synco** from the Start menu or run `Synco.exe` from the extracted portable folder.
2. Use **Add Folder** once per camera. Add the recorder folder the same way, or use **Add Files** for individual recordings.
3. Click **Sync** and review the status and confidence in the clip list.
4. Scrub the waveform timeline, choose **Multicam** to compare angles, and adjust any clip that needs manual placement.
5. Click **Export**, choose the formats and output folder, then export the timeline.

Click **Present** or press **F5** or **F11** for fullscreen playback. Choose a display in **View > Present on**, press **M** in the fullscreen viewer to switch camera modes, and press **Esc** to exit.

![Export dialog with all five timeline formats and a track preview](docs/images/export.png)

### Command line

Run these PowerShell examples from the extracted folder. From a source checkout, use `python synco_core.py` in place of `.\synco-cli.exe`.

```powershell
# Export multiple timeline formats and an HTML report
.\synco-cli.exe CamA CamB Recorder --out Exports --format xml,fcpxml,otio --report

# Merge recorder audio into camera clips and retain camera audio as a second track
.\synco-cli.exe CamA CamB Recorder --merge-dir Merged --keep-camera-audio

# Export at recorded speed and analyze the media without the cache
.\synco-cli.exe CamA CamB Recorder --out Review --format xml --no-drift-fix --no-cache

# Watch for new jobs, or process the folders already present in a single pass
.\synco-cli.exe --watch Incoming --out Exports --format xml,otio
.\synco-cli.exe --batch Incoming --out Exports --format fcpxml
```

Each subfolder of `Incoming` is a job. Watch mode waits for 30 seconds of file stability. Both modes archive jobs under `_done` or `_failed`. Exported timelines can reference media in the archive, so retain it with the timelines.

Use `--pdf` to add a PDF report, `--rough-cut` to also export an automatic edit, or `--help` for all options.

## Supported formats

| Format | Target apps | Track names | Drift correction | Notes |
| --- | --- | --- | --- | --- |
| FCP7 XML (`.xml`, xmeml) | Adobe Premiere Pro, DaVinci Resolve | No | Yes | Linked video and audio. Writes a Time Remap effect for speed correction. |
| FCPXML (`.fcpxml`) | Apple Final Cut Pro, DaVinci Resolve | Yes | Yes | Connected clips carry camera and audio roles. A time map carries the speed change. |
| CMX 3600 EDL (`.edl`) | DaVinci Resolve, Adobe Premiere Pro and other CMX workflows | Yes | Yes | Track names appear in list titles and filenames. Speed uses M2 entries. |
| OpenTimelineIO (`.otio`) | OpenTimelineIO pipelines | Yes | Yes | Uses external media references and linear time-warp effects. |
| AAF (`.aaf`) | Avid Media Composer, Adobe Premiere Pro and AAF workflows | Yes | No | Linked picture and sound at recorded playback speed. |

Drift correction describes what Synco writes to each format. See [Known limitations](#known-limitations) for editor verification status.

## How it works

Synco compares multiple windows of camera and recorder audio with GCC-PHAT (generalized cross-correlation with phase transform). Confident matches connect clips into components. Broadcast Wave time references can place separate recording groups on the recorder clock, preserving gaps across midnight. When confident windows span enough time, Synco fits relative clock drift and can apply the correction during export.

```mermaid
flowchart LR
    A["Probe media and decode audio"] --> B["Match audio across windows"]
    B --> C["Build connected clip groups"]
    C --> D["Place groups on the recorder clock"]
    D --> E["Fit clock drift from confident matches"]
    E --> F["Review timeline and export"]
```

[View the waveform timeline crop](docs/images/timeline.png).

## Folder layout tips

Keep one folder per camera or angle and a separate folder for the recorder.

```text
DemoWedding/
  CamA/
  CamB/
  Recorder/
```

Retain camera scratch audio and the recorder's original WAV files, including Broadcast Wave metadata. Keep the source media accessible after export so your editor can relink it.

## Known limitations

- The packaged build targets Windows 10 (version 1809 or later) and 11 x64.
- Video preview depends on Qt Multimedia codec support. ProRes and Blackmagic RAW (BRAW) preview remain unverified.
- Automated tests inspect generated timelines. Imports into Premiere Pro, DaVinci Resolve, Final Cut Pro and Avid Media Composer still need hands-on verification, including Premiere Pro's handling of XML Time Remap. The Resolve utility is tested with a mock API.
- The X-10 mono routing question remains open. Premiere Pro may pan a mono xmeml track with `outputchannelindex=1` hard left.
- In-app playback uses the recorded speed. AAF exports also use the recorded speed.

## Build from source

Use 64-bit Python 3.11 and put `ffmpeg.exe` and `ffprobe.exe` on `PATH` for source runs and tests. The Windows build uses PyInstaller and the Gyan FFmpeg 9.0.2 full build. Set `SYNCO_FFMPEG_DIR` to the folder that contains both executables if needed.

```powershell
python -m pip install -r requirements.txt
python -m pip install pyinstaller==6.20.0
$env:QT_QPA_PLATFORM = 'offscreen'
python test_synco.py
python test_formats.py
python test_tools.py
python test_distribution.py
python test_plugins.py
Remove-Item Env:QT_QPA_PLATFORM
.\packaging\build.ps1
```

The Windows build requires Inno Setup 6. It writes the portable folder, versioned ZIP, Setup wizard and `SHA256SUMS.txt` under `dist/`. Run `python synco_app.py` to launch from source. Run `python docs/make_images.py` to regenerate the documentation images. [Release instructions](RELEASING.md)

## Editor plugins

Open **Plugins → Install editor plugins** in the extracted Synco app. Click **Install** beside your editor and restart it. Keep the extracted Synco folder in place. If you move it, open the app there and click **Update** to refresh the CLI path.

| Editor | Where to open Synco | Media to select |
| --- | --- | --- |
| DaVinci Resolve Studio | Workspace → Workflow Integrations → Synco | Media Pool selection, or the current bin when the selection is empty |
| DaVinci Resolve Free or Studio | Workspace → Scripts → Synco Sync | Current timeline, selected Media Pool clips, or current bin, using the Python Utility script |
| Adobe Premiere Pro 2026 | Window → Extensions → Synco | Project panel clips, or a bin and its descendants |

In either panel, click **Read selection**, edit the detected device groups, choose a sequence name and click **Sync**. The progress bar shows analysis and export progress. **Cancel** stops the job. On success the panel imports FCP7 XML and opens the resulting timeline in the project where you selected the clips.

<img src="docs/images/resolve-panel.png" width="340" alt="Resolve Studio panel with camera and recorder clips assigned to editable device groups"> <img src="docs/images/premiere-panel.png" width="340" alt="Premiere panel showing progress for a sync job">

These are browser renders of the panel HTML using sample selections and progress. The Studio installer copies Resolve’s own native module from its installed SDK. Windows can request approval for that ProgramData operation. The Utility script and the signed Premiere panel install per user. [Resolve installation guide](resolve/README.md) · [Premiere compatibility and signing](plugins/premiere/README.md)

The panels start `synco-cli.exe serve` on demand. The service binds a random IPv4 loopback port and publishes its port and token in `%LOCALAPPDATA%/Synco/service.json`. Only local authenticated requests can submit jobs, read progress or cancel. It exits after ten idle minutes. Exported timelines remain in `%LOCALAPPDATA%/Synco/timelines` for manual import or recovery.

<details>
<summary>Local service API</summary>

Send `X-Synco-Token` from the discovery record with every request to `http://127.0.0.1:<port>`. Job submissions use `Content-Type: application/json`.

| Request | Response |
| --- | --- |
| `POST /groups` with `paths` | Job ID. The completed result maps each media path to its detected device. |
| `POST /sync` with `paths` and `format` | Job ID. Optional fields include `groups` (path to device), `fps`, `sequence` and `names` (track ID to display name). The editor panels use `xml`. |
| `GET /jobs/<id>` | Job state, `done`, `total`, `message`, estimated seconds remaining in `eta`, and the completed result. Sync results include `timeline_path`, a summary and per-clip status. |
| `POST /jobs/<id>/cancel` | Current job state. Poll until the job reaches a terminal state. |

</details>

## Contributing

See the [contribution guide](CONTRIBUTING.md) for setup, tests and what to include with a bug report or pull request.

## Author

**Sarmad Domit** · Technical Operations & Workflow Automation Specialist

Built by Sarmad Domit for real multicam productions.

[![Website](https://img.shields.io/badge/Website-2a4f9e)](https://www.sarmaddomit.com/) [![LinkedIn](https://img.shields.io/badge/LinkedIn-0a66c2)](https://linkedin.com/in/sarmad-domit) [![GitHub](https://img.shields.io/badge/GitHub-24292f)](https://github.com/Sdomit) [![ArtStation](https://img.shields.io/badge/ArtStation-166888)](https://sarmaddomit.artstation.com/) [![Instagram](https://img.shields.io/badge/Instagram-a72b68)](https://instagram.com/call.me.sarmad) [![Ko-fi](https://img.shields.io/badge/Ko--fi-93423d)](https://ko-fi.com/sarmaddomit)

[Support the project on Ko-fi](https://ko-fi.com/sarmaddomit)

## Licence & third-party

Synco - Copyright (C) 2026 Sarmad Domit

Synco is available under the GNU General Public License version 3 or later (GPL-3.0-or-later). [GPL-3.0 licence text](LICENSE).

The Windows release bundles GPLv3 FFmpeg and FFprobe 9.0.2. PySide6 and Qt are dynamically linked under LGPLv3. NumPy uses BSD 3-Clause, OpenTimelineIO uses Apache 2.0, and pyaaf2 uses MIT. [FFmpeg source](https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz) · [Third-party notices](THIRD_PARTY_NOTICES.txt).
