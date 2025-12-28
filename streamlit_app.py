from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.mode import render_mode_switcher
from app.telemetry import render_opt_in_toggle
from app.router import run_router

render_mode_switcher()
render_opt_in_toggle()
run_router()
