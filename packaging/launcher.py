# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path

if Path(sys.executable).stem.lower() == "synco-cli":
    from synco_tools import main
else:
    from synco_app import main

sys.exit(main())
