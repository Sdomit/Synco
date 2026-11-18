# Synco Sync for DaVinci Resolve

1. Extract the full Synco ZIP. Set `SYNCO_INSTALL` near the top of `Synco Sync.py` to the folder containing `synco-cli.exe`.
2. Copy the edited script to `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\`. Create the Utility folder if needed, then restart Resolve.
3. Open a project. Select clips in the Media Pool, or open a bin and clear the selection to use its clips. Each source file's parent folder identifies its camera or recorder.
4. Run **Workspace > Scripts > Synco Sync**. The Resolve console shows sync progress and skipped imports. When clips sync, the script imports the FCPXML into the current project and opens the timeline on the Edit page.

Resolve needs a supported 64-bit Python installation for Python utility scripts. The packaged Synco CLI includes its own runtime and FFmpeg.
