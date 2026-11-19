# Contributing to Synco

Synco is maintained by [Sarmad Domit](https://www.sarmaddomit.com/).

## Setup

Use 64-bit Python 3.11 on Windows. Install FFmpeg and FFprobe and make both available on `PATH`.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Launch the GUI with `python synco_app.py` or inspect the CLI with `python synco_core.py --help`.

## Tests

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
python test_synco.py
python test_formats.py
python test_tools.py
python test_distribution.py
```

Each script should finish with `ALL OK`. For an export change, include the format, editor version and the import result if you tested it. Regenerate the documentation images with `python docs/make_images.py` when their UI changes.

## Code style

Keep functions compact and follow the surrounding code style. Use descriptive names and brief comments where the reason for a decision needs context. Omit docstrings. Keep the GPL SPDX header at the top of new Python files.

## Issues and pull requests

Use the relevant [issue template](https://github.com/Sdomit/Synco/issues/new/choose). Include reproducible steps and a redacted sync report if available. For a pull request, summarize the change, link any related issue, and list the tests you ran.
