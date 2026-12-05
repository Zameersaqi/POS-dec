"""Rotating file logger with correlation-ID support and PII/secret redaction."""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config.paths import AppPaths

_REDACT_PATTERNS = [
    re.compile(r"(password_hash|pin_hash|password|pin)\s*[=:]\s*([^\s,;]+)", re.IGNORECASE),
    re.compile(r"(\$argon2id\$[^\s,;]+)", re.IGNORECASE),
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
    """Initialize rotating logger in %LOCALAPPDATA%\\BedsheetPOS\\logs\\."""
    if isinstance(paths, Path):
        logs_dir = paths
        logs_dir.mkdir(parents=True, exist_ok=True)
    else:
        paths.ensure_directories()
        logs_dir = paths.logs_dir
    log_file: Path = logs_dir / "bedsheet_pos.log"

    logger = logging.getLogger("bedsheet_pos")
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = SanitizingFormatter(
        fmt="%(asctime)s [%(levelname)s] [corr=%(correlation_id)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=max_bytes,
        backupCount=max(1, retention_files),
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.propagate = False
    return logger


def get_logger(name: str = "bedsheet_pos") -> logging.Logger:
    return logging.getLogger(name)
