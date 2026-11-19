# Synco Sync for DaVinci Resolve

1. Extract the full Synco ZIP. Open **Synco → Plugins → Install editor plugins** and install **DaVinci Resolve Utility script**. Synco records the CLI path for the script.
2. Restart Resolve. For a manual installation, set `SYNCO_INSTALL` in `Synco Sync.py` and copy the script to `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\`.
3. Open a project. Select clips in the Media Pool, or open a bin and clear the selection to use its clips. Each source file's parent folder identifies its camera or recorder.
4. Run **Workspace > Scripts > Synco Sync**. The Resolve console shows sync progress and skipped imports. When clips sync, the script imports the FCPXML into the current project and opens the timeline on the Edit page.

Resolve needs a supported 64-bit Python installation for Python utility scripts. The packaged Synco CLI includes its own runtime and FFmpeg.

## Studio panel

Install **DaVinci Resolve Studio panel** from the same dialog. Restart Resolve Studio and open **Workspace → Workflow Integrations → Synco**. Read a Media Pool selection or the current bin, edit the device assignments and sync. The panel imports FCP7 XML and opens the Edit page. Resolve Free users can install the Utility script on its own.

The installed SDK’s `Support/Developer/Workflow Integrations/README.txt` specifies the machine-wide `%PROGRAMDATA%/Blackmagic Design/DaVinci Resolve/Support/Workflow Integration Plugins` folder. Its SamplePlugin and SamplePromisePlugin demonstrate the sandboxed Electron process model and asynchronous Resolve API. Synco copies `WorkflowIntegration.node` from the installed SamplePlugin at install time. If the folder requires administrator rights, Synco first explains the operation and asks whether to launch the Windows approval prompt.
