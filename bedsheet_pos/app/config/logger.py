"""Rotating file logger with correlation-ID support and PII/secret redaction."""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config.paths import AppPaths

_REDACT_PATTERNS = [
    re.compile(r"(password_hash|pin_hash|password|pin)\s*[=:]\s*([^\s,;]+)", re.IGNORECASE),
    re.compile(r"(\$argon2(?:id|i|d)?\$[^\s,;]+)", re.IGNORECASE),
    re.compile(r"(\$pbkdf2-sha256\$[^\s,;]+)", re.IGNORECASE),
]


class SanitizingFormatter(logging.Formatter):
    """Formatter ensuring credentials/hashes never leak to diagnostic logs."""

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "correlation_id"):
            record.correlation_id = "-"
        rendered = super().format(record)
        for pattern in _REDACT_PATTERNS:
            rendered = pattern.sub(r"[REDACTED]", rendered)
        return rendered


def configure_logging(
    paths: "AppPaths | Path",
    *,
    level: str = "INFO",
    retention_files: int = 5,
    max_bytes: int = 2 * 1024 * 1024,
) -> logging.Logger:
    """Initialize rotating logger in %LOCALAPPDATA%\\BedsheetPOS\\logs\\ for both 'bedsheet_pos' and 'app.*'."""
    if isinstance(paths, Path):
        logs_dir = paths
        logs_dir.mkdir(parents=True, exist_ok=True)
    else:
        paths.ensure_directories()
        logs_dir = paths.logs_dir
    log_file: Path = logs_dir / "bedsheet_pos.log"

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    formatter = SanitizingFormatter(
        fmt="%(asctime)s [%(levelname)s] [corr=%(correlation_id)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )

    root_app_logger = logging.getLogger("app")
    main_logger = logging.getLogger("bedsheet_pos")

    # Close and remove old handlers across both logger hierarchies cleanly
    for target in (main_logger, root_app_logger):
        for handler in list(target.handlers):
            target.removeHandler(handler)
            handler.close()

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=max_bytes,
        backupCount=max(1, retention_files),
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)

    for target in (main_logger, root_app_logger):
        target.setLevel(numeric_level)
        target.addHandler(file_handler)
        target.propagate = False

    return main_logger


def get_logger(name: str = "bedsheet_pos") -> logging.Logger:
    return logging.getLogger(name)
