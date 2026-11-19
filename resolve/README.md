# Synco Sync for DaVinci Resolve

1. Extract the full Synco ZIP. Open **Plugins → Install editor plugins** and install **DaVinci Resolve Utility script**, or run `synco-cli plugins install utility`. To remove it, use the same dialog or `synco-cli plugins uninstall utility`.
2. Restart Resolve, open a project, and choose **Workspace > Scripts > Synco Sync**. Choose **Current timeline**, **Selected clips**, or **Current bin**. Leave the sequence name blank to use the current timeline or project name.
3. Click **Sync**. Synco reads the source, groups devices, and shows progress from its local service. **Cancel** stops the job. Resolve imports a new FCP7 XML timeline, reuses pool media when available, names the tracks, and opens the Edit page. **Duplicate original first** also saves a copy. **Back to original timeline** reopens the source.

When Resolve does not provide UIManager, the Utility runs the same job in console mode. Progress appears in **Workspace → Console**. Console mode defaults to the current timeline. The `CONSOLE_SOURCE`, `CONSOLE_SEQUENCE`, and `CONSOLE_DUPLICATE` settings at the top of the installed script control these choices.

For manual installation under `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion`, place `Synco Sync.py` in `Scripts\Utility` and place `synco_utility.py` and the Studio panel’s `Synco.png` in `Synco`. Set `SYNCO_INSTALL` in the script to the folder containing `synco-cli.exe`.

Resolve needs a supported 64-bit Python installation for Python utility scripts. The packaged Synco CLI includes its own runtime and FFmpeg.

## Studio panel

Install **DaVinci Resolve Studio panel** from the same dialog. Restart Resolve Studio and open **Workspace → Workflow Integrations → Synco**. Read a Media Pool selection or the current bin, edit the device assignments and sync. The panel imports FCP7 XML and opens the Edit page. Resolve Free users can install the Utility script on its own.

The installed SDK’s `Support/Developer/Workflow Integrations/README.txt` specifies the machine-wide `%PROGRAMDATA%/Blackmagic Design/DaVinci Resolve/Support/Workflow Integration Plugins` folder. Its SamplePlugin and SamplePromisePlugin demonstrate the sandboxed Electron process model and asynchronous Resolve API. Synco copies `WorkflowIntegration.node` from the installed SamplePlugin at install time. If the folder requires administrator rights, Synco first explains the operation and asks whether to launch the Windows approval prompt.
