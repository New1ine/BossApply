"""Optional rotating file logger for desktop diagnostics (off by default)."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .core import BASE_DIR

_LOGGER_NAME = "bossapply.desktop"
_enabled = False
_handler = None


def log_file_path() -> Path:
    return BASE_DIR / "logs" / "bossapply.log"


def is_logging_enabled() -> bool:
    return _enabled


def _ensure_handler() -> logging.Logger:
    global _handler
    logger = logging.getLogger(_LOGGER_NAME)
    if _handler is None:
        target = log_file_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        _handler = RotatingFileHandler(
            target, maxBytes=1_048_576, backupCount=3, encoding="utf-8",
        )
        _handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        logger.addHandler(_handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def set_logging_enabled(enabled: bool) -> None:
    global _enabled
    _enabled = bool(enabled)
    if _enabled:
        _ensure_handler()


def log_info(message: str, *args) -> None:
    if _enabled:
        _ensure_handler().info(message, *args)


def log_warning(message: str, *args) -> None:
    if _enabled:
        _ensure_handler().warning(message, *args)


def log_error(message: str, *args, exc_info=False) -> None:
    if _enabled:
        _ensure_handler().error(message, *args, exc_info=exc_info)
