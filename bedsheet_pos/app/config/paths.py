"""Strict filesystem isolation for Bedsheet POS (Section 15.1).

Never stores mutable databases, logs, backups, or exports inside the
installation folder (Program Files) or PyInstaller temporary unpack directory.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

APP_DIR_NAME = "BedsheetPOS"
DB_FILENAME = "bedsheet_pos.db"
WORKSTATION_FILENAME = "workstation.json"


@dataclass(frozen=True)
class AppPaths:
    root_dir: Path
    data_dir: Path
    backups_dir: Path
    logs_dir: Path
    exports_dir: Path
    assets_dir: Path
    fonts_dir: Path
    db_path: Path
    workstation_file: Path

    def ensure_directories(self) -> None:
        """Create mutable user-data subdirectories if missing."""
        for directory in (
            self.root_dir,
            self.data_dir,
            self.backups_dir,
            self.logs_dir,
            self.exports_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def get_bundle_base_dir() -> Path:
    """Return read-only application bundle directory (PyInstaller or source root)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    # Source layout: bedsheet_pos/app/config/paths.py -> bedsheet_pos/
    return Path(__file__).resolve().parents[2]


def get_local_app_data_root(override_root: Path | str | None = None) -> Path:
    """Resolve %LOCALAPPDATA%\\BedsheetPOS on Windows or XDG fallback on POSIX."""
    if override_root is not None:
        return Path(override_root).expanduser().resolve()
    env_override = os.environ.get("BEDSHEET_POS_DATA_ROOT")
    if env_override:
        return Path(env_override).expanduser().resolve()
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / APP_DIR_NAME
        return Path.home() / "AppData" / "Local" / APP_DIR_NAME
    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        return Path(xdg_data) / APP_DIR_NAME
    return Path.home() / ".local" / "share" / APP_DIR_NAME


def resolve_app_paths(
    override_root: Path | str | None = None,
    *,
    ensure: bool = True,
) -> AppPaths:
    """Build and optionally initialize all isolated application paths."""
    root = get_local_app_data_root(override_root)
    bundle_dir = get_bundle_base_dir()
    assets_dir = bundle_dir / "assets"
    paths = AppPaths(
        root_dir=root,
        data_dir=root / "data",
        backups_dir=root / "backups",
        logs_dir=root / "logs",
        exports_dir=root / "exports",
        assets_dir=assets_dir,
        fonts_dir=assets_dir / "fonts",
        db_path=root / "data" / DB_FILENAME,
        workstation_file=root / "data" / WORKSTATION_FILENAME,
    )
    if ensure:
        paths.ensure_directories()
    return paths
