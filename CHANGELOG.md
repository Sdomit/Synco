# Changelog

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.7] - 2026-12-29

### Added

- Fullscreen presentation mode. Press **F5** or **F11**, or click **Present** in the Viewer. With two or more screens the video fills another screen while the timeline and controls stay on yours. With one screen it covers the screen and the playback keys keep working.
- **View > Present on** picks the screen. **M** switches between single and multicam while presenting, and **Esc** exits.

## [0.1.6] - 2026-12-29

### Added

- Light and dark themes. A sun/moon button next to Sync switches between them, **View > Theme** and Preferences > Appearance offer System, Light and Dark, and System (the default) follows the Windows setting live.

### Changed

- The update banner, its **Download and install** button and the installer download progress are green, so updates stand apart from sync progress and warnings.

### Fixed

- The installer download percentage no longer overlaps the progress bar. It now shows next to the download message above a thin bar.

## [0.1.5] - 2026-12-29

### Added

- Windows notification from the system tray when a new Synco version is available, shown once per version. Clicking it brings Synco to the front.
- Synco re-checks for updates while it stays open (GitHub is contacted at most once a day).

### Fixed

- The Single viewer follows the playhead: it shows the picked camera while it has footage there, and otherwise the topmost camera that does, instead of going blank.
- Pressing Sync now opens a progress window with a bar, ETA, the list of steps and Cancel. The status bar progress is wider, and the cache step no longer shows internal file names.

## [0.1.4] - 2026-12-29

### Added

- Every sync writes a detailed log to `%LOCALAPPDATA%\Synco\logs` (newest 20 kept) with the files, their audio tracks, failed ffmpeg commands, match scores and tracebacks.
- Failed clips show a short plain-language reason and a hint. The app opens a details window with the full log, **Open log folder** and **Copy details**, and adds **Help > Open logs folder**. The command line, HTML report and editor panels show the reason and the log path.
- Quick match for camera clips longer than 6 minutes: Synco matches three 45-second pieces first and keeps the result only when at least two pieces agree with full confidence. Otherwise it falls back to the whole clip. Turn it off in Preferences or with `--no-quick-match`.

### Fixed

- Clips from iPhone 16 and 17 Pro models failed with "Error opening output files: Invalid argument". Synco now skips the spatial audio (APAC) track that ffmpeg cannot decode and uses the stereo track.

## [0.1.3] - 2026-12-23

### Changed

- Refreshed the interface with Segoe UI Variable text (Segoe UI on Windows 10), a deeper dark palette, clearer button hierarchy, a joined Single/Multicam switch and grouped export options.
- Timeline clips show the name above the waveform. The selection outline and playhead are white so they stay visible on every clip colour.
- The media pool shows Status and Confidence beside the clip name, with a different shape for each status. Remove and Clear moved to the media pool header.
- The status bar counts weak matches and clips that need attention.

### Fixed

- The status bar no longer changes height while progress text updates, which made the window jump and stutter during a sync.
- `synco-cli` no longer exits with an error after a successful export when the output folder has characters outside the Windows code page.
- Setup now stops with a clear message on Windows versions older than Windows 10 1809, where Synco cannot start.

## [0.1.2] - 2026-11-19

- Added author information, About dialog links and Ko-fi support link
- Added daily GitHub release checks, prerelease preferences, manual checks and verified installer downloads with progress and cancellation.
- Windows Setup now removes obsolete packaged files during upgrades and refreshes installed editor plugins. Releases include SHA-256 checksums for Setup and the portable ZIP.
- Added **Update all** to the Plugins dialog and version mismatch notices in Resolve and Premiere.

## [0.1.1] - 2026-11-19

### Fixed

- The Resolve Studio panel now prompts for clips when the Media Pool selection is empty.

### Added

- The Resolve Studio panel, Resolve Utility script and Premiere Pro panel can sync the current timeline or sequence into a new ` - Synced` copy. All three display the Synco logo.
- The Resolve Utility window shows sync progress and supports cancellation.

- Added a Windows installer with optional desktop and editor integrations. Uninstall can remove the integrations and clear local cache and settings. The portable ZIP remains available.
- Added `synco-cli plugins --install-detected` and `--uninstall-all` for unattended editor plugin management.
- Added offline editor installation, updates and removal from Synco’s Plugins menu.
- Added a Resolve Studio Workflow Integration and a signed Premiere Pro 2026 CEP panel with editable device groups, cancellable sync jobs and automatic FCP7 XML import.
- Added the authenticated local `serve` CLI mode. The Resolve Utility script can now find the CLI through the install record.

## [0.1.0] - 2026-11-18

### Added

- **Audio sync** matches waveforms across cameras and preserves real-time gaps between recorder files. Analysis estimates clock drift, runs in parallel and caches results.
- **Desktop editing** includes a dark PySide6 interface, a waveform timeline, single and multicam playback, mute and solo, track renaming, clip nudging, manual placement and undo.
- **Project files** use the `.synco` format with autosave, recovery and media relinking.
- **Timeline interchange** supports FCP7 XML, FCPXML, CMX 3600 EDL, OpenTimelineIO and AAF in one export. XML, FCPXML, EDL and OTIO carry drift correction.
- **Deliverables** include stream-copied camera video with synced recorder audio, automatic rough cuts, HTML or PDF sync reports, and versioned output names.
- **Automation** includes CLI watch and batch jobs, job logs and archiving, and a Resolve Media Pool utility.
- **Windows distribution** includes a portable x64 ZIP with desktop and console executables, bundled FFmpeg tools and an opt-in update check.

[Unreleased]: https://github.com/Sdomit/Synco/compare/v0.1.3...HEAD
[0.1.3]: https://github.com/Sdomit/Synco/releases/tag/v0.1.3
[0.1.2]: https://github.com/Sdomit/Synco/releases/tag/v0.1.2
[0.1.1]: https://github.com/Sdomit/Synco/releases/tag/v0.1.1
[0.1.0]: https://github.com/Sdomit/Synco/releases/tag/v0.1.0
