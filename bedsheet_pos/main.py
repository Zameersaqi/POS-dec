"""Bedsheet POS v3.3 Main Executable Entrypoint."""
from __future__ import annotations

import sys
from pathlib import Path

# Ensure bedsheet_pos is at the top of sys.path
_project_root = Path(__file__).resolve().parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

from app.main import main

if __name__ == "__main__":
    raise SystemExit(main())
