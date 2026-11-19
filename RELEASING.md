# Windows releases

1. Bump `synco_core.__version__` to the semantic version being released. Update `CITATION.cff`, the Windows version resource in `packaging/version_info.txt`, the source plugin manifests, Resolve package metadata and the Utility script's source version for manual installations. Move the Unreleased notes in CHANGELOG.md into the new version section.
2. On 64-bit Windows, install Python 3.11, the repository requirements, PyInstaller and Inno Setup 6. Set `SYNCO_ISCC` to the full path of ISCC.exe if it is outside the default per-user location. Set `SYNCO_FFMPEG_DIR` to the directory containing the release FFmpeg and FFprobe binaries.
3. Run `.\packaging\build.ps1`. The build signs the Premiere package, freezes Synco, builds the ZIP and Setup wizard, and writes both artifact names and their SHA-256 hashes to `dist/SHA256SUMS.txt`.
4. Record this build's file list before tagging. Run `python packaging/installer_inventory.py dist/Synco packaging/released-files.txt build/synco/obsolete.iss --record` and include the inventory in the release revision. It accumulates shipped paths so upgrades across multiple versions can remove obsolete files. The initial inventory covers the 0.1.0 and 0.1.1 Windows ZIPs.
5. Run the five test commands below. The distribution test compiles two small installers with isolated shortcuts, a temporary installation folder and a private Windows registry hive for their HKCU uninstall entry. Each suite should print `ALL OK`.
6. Tag the tested revision with `v` followed by the same version. Pushing the tag runs the Windows release workflow, which uploads the installer, portable ZIP and checksums. For a manual release from a tested build, publish the same three files with the commands below. Add `--prerelease` for a preview.

```powershell
python test_synco.py
python test_formats.py
python test_tools.py
python test_plugins.py --bundle dist/Synco
python test_distribution.py --bundle dist/Synco
```

```powershell
$version = python -c "from synco_core import __version__; print(__version__)"
git tag "v$version"
git push origin "v$version"
# Manual publication when the tag workflow is disabled
gh release create "v$version" --verify-tag --generate-notes "dist/Synco-$version-Setup.exe" "dist/Synco-$version-win64.zip" dist/SHA256SUMS.txt
```

Stable update checks read the latest published release. Preview checks use the paginated release list. Synco downloads the matching Windows installer using the asset's browser download URL and checks the SHA-256 digest. Releases without a digest need the matching entry in SHA256SUMS.txt. [GitHub releases API](https://docs.github.com/en/rest/releases/releases#get-the-latest-release) · [Release asset fields](https://docs.github.com/en/rest/releases/assets#get-a-release-asset)

Keep the installer AppId fixed. Setup reuses the registered directory and install mode. Windows Restart Manager asks to close Synco when its files are in use. After Setup finishes, restart open editors to load their refreshed plugins. [Inno Setup install mode](https://jrsoftware.org/ishelp/topic_setup_usepreviousprivileges.htm) · [Inno Setup application closing](https://jrsoftware.org/ishelp/topic_setup_closeapplications.htm)

