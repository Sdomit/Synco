# Synco for Premiere Pro 2026

## Host and installation

The release contains a signed CEP 12 panel. The inspected Premiere Pro 26.2.2 installation includes both `CEP/extensions` and `UXP/plugins`. Its shipped Film Impact Dashboard declares host `PPRO`, runtime `CSXS` 12.0 and a dockable panel in `CEP/extensions/Film Impact Dashboard/CSXS/manifest.xml`. The sibling `META-INF/signatures.xml` contains the package signature.

Synco needs to launch a specific executable with the `serve` argument. CEP exposes Node's module loader through `window.cep_node.require` when the extension declares `--enable-nodejs`. Synco uses that loader to start the recorded CLI directly and send authenticated loopback requests. Adobe documents UXP's shell operations as opening a path or URI with user consent. [CEP 12 cookbook](https://github.com/Adobe-CEP/CEP-Resources/blob/master/CEP_12.x/Documentation/CEP%2012%20HTML%20Extension%20Cookbook.md) · [Premiere UXP process APIs](https://developer.adobe.com/premiere-pro/uxp/resources/recipes/external-process/)

1. Open **Synco → Plugins → Install editor plugins** and click **Install** beside **Adobe Premiere Pro panel**. Synco extracts the build-verified ZXP, including its signature, into `%APPDATA%/Adobe/CEP/extensions/com.synco.premiere`. This per-user copy requires neither a debug setting nor an Adobe installer dialog. The Synco dialog shows completion and asks you to restart the editor.
2. Restart Premiere, open **Window → Extensions → Synco** and dock the panel. Select clips or a bin in the Project panel and click **Read selection**. A selected bin includes its descendants.
3. Edit the device assignments, sequence name or frame rate and click **Sync**. Synco imports the FCP7 XML into the active project's insertion bin, finds the newly created sequence by ID, and opens it. If the active project changes, the panel displays the exported XML path.

The host calls follow Adobe’s PProPanel sample for project-view selection, reading media paths, the insertion bin and file import. Adobe’s project reference documents sequence activation by ID. [PProPanel ExtendScript](https://github.com/Adobe-CEP/Samples/blob/master/PProPanel/jsx/PPRO/Premiere.jsx) · [Adobe project API reference](https://github.com/Adobe-CEP/Samples/blob/master/TypeScript/PProPanel-vscode/payloads/api_doc.html)

## Release signing

`packaging/build.ps1` assembles the extension in a temporary directory, generates a self-signed certificate, signs it with Adobe ZXPSignCmd and verifies the ZXP before freezing the release. The private key is temporary. The build downloads the pinned Windows x64 Adobe signer and checks its SHA-256, or accepts a local signer via `SYNCO_ZXPSIGNCMD`. The release includes everything required for offline panel installation. [Adobe signing and distribution guide](https://github.com/Adobe-CEP/Getting-Started-guides/blob/master/Package%20Distribute%20Install/readme.md) · [Adobe signing tools](https://github.com/Adobe-CEP/CEP-Resources/tree/master/ZXPSignCMD)

The automated checks cover packaging, installer operations and the service. Loading the extension in a shipping host and opening a real imported sequence require a Premiere session.
