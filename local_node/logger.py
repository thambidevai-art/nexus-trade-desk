"""[NEXUS] Lightweight, stdlib-only rotating runtime logger with timezone-aware timestamps.

Designed for the single-node Nexus Windows VPS (OS timezone may be PST; disk/RAM lean):
- Tags every record with [NEXUS] (zero legacy branding).
- Stamps every record with explicit UTC (and optional Asia/Dubai GST, UTC+04:00).
- Writes console logs strictly to sys.stdout (leaving stderr reserved for actual errors/tracebacks).
- Rotates per-daemon log files via logging.handlers.RotatingFileHandler (delay=True, UTF-8)
  to prevent Windows multi-process rollover locks ([WinError 32]) and bound NVMe usage.
- Never touches C:\\01-Nexus\\ or creates files at import time or during pytest runs.
"""

from __future__ import annotations

import datetime
import logging
import logging.handlers
import os
import re
import sys
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    _GST_TZ_INFO = ZoneInfo("Asia/Dubai")
except Exception:
    _GST_TZ_INFO = None

BRAND_TAG = "NEXUS"
UTC_TZ = datetime.timezone.utc
GST_OFFSET = datetime.timedelta(hours=4)
GST_TZ = _GST_TZ_INFO if _GST_TZ_INFO is not None else datetime.timezone(GST_OFFSET, name="GST")

SUCCESS_LEVEL = 25
logging.addLevelName(SUCCESS_LEVEL, "SUCCESS")

DEFAULT_VPS_LOG_ROOT = Path(r"C:\01-Nexus\08-Logs")
DEFAULT_VPS_RUNTIME_LOG_DIR = DEFAULT_VPS_LOG_ROOT / "runtime"
DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB per active file
DEFAULT_BACKUP_COUNT = 5  # bounded per daemon (~30 MiB each; ~120 MiB across 4 daemons)

_DISABLE_FILE_VALUES = frozenset({"", "none", "off", "stdout", "disabled"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_LOGGER_NAME = "nexus.runtime"
_SAFE_NAME_RE = re.compile(r"[^a-z0-9_-]+")

_configured_logger: logging.Logger | None = None


def get_now_utc_str() -> str:
    """Return the current timestamp explicitly formatted in UTC."""
    return datetime.datetime.now(UTC_TZ).strftime("%Y-%m-%d %H:%M:%S UTC")


def get_now_gst_str() -> str:
    """Return the current timestamp explicitly formatted in GST (UTC+04:00 / Asia/Dubai)."""
    return datetime.datetime.now(UTC_TZ).astimezone(GST_TZ).strftime("%Y-%m-%d %H:%M:%S GST")


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    cleaned = raw.strip().lower()
    if cleaned in _FALSY_VALUES:
        return False
    if cleaned in _TRUTHY_VALUES:
        return True
    return default


def _parse_int_env(name: str, default: int, min_value: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return parsed if parsed >= min_value else default


def sanitize_log_name(log_name: str | None = None) -> str:
    """Resolve and sanitize a per-daemon log filename (`nexus_<component>.log`)."""
    candidate = log_name
    if candidate is None:
        env_name = os.getenv("NEXUS_LOG_NAME")
        if env_name is not None and env_name.strip():
            candidate = env_name
    if candidate is None:
        argv0 = sys.argv[0] if sys.argv else ""
        if argv0 and argv0 not in {"-c", "-m"}:
            candidate = Path(argv0).stem
        else:
            candidate = "runtime"

    cleaned = candidate.strip().lower()
    while cleaned.endswith(".py") or cleaned.endswith(".log"):
        if cleaned.endswith(".py"):
            cleaned = cleaned[:-3]
        elif cleaned.endswith(".log"):
            cleaned = cleaned[:-4]

    cleaned = _SAFE_NAME_RE.sub("_", cleaned).strip("._-")
    if cleaned.startswith("nexus_"):
        cleaned = cleaned[len("nexus_") :].strip("._-")
    if not cleaned:
        cleaned = "runtime"

    return f"nexus_{cleaned}.log"


def resolve_log_dir(log_dir: str | Path | None = None, enable_file: bool = True) -> Path | None:
    """Determine runtime log directory safely across VPS, local PC, and pytest."""
    if not enable_file:
        return None
    if log_dir is not None:
        return Path(log_dir)

    env_dir = os.getenv("NEXUS_LOG_DIR")
    if env_dir is not None:
        cleaned = env_dir.strip()
        if cleaned.lower() in _DISABLE_FILE_VALUES:
            return None
        return Path(cleaned)

    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        return None

    if DEFAULT_VPS_LOG_ROOT.is_dir():
        return DEFAULT_VPS_RUNTIME_LOG_DIR

    return Path.cwd() / "logs" / "runtime"


class _NexusFormatter(logging.Formatter):
    """Format log records with explicit UTC (and optional GST) timestamps and [NEXUS] tag."""

    def __init__(self, include_gst: bool = True) -> None:
        super().__init__()
        self.include_gst = include_gst

    def format(self, record: logging.LogRecord) -> str:
        dt_utc = datetime.datetime.fromtimestamp(record.created, tz=UTC_TZ)
        utc_str = dt_utc.strftime("%Y-%m-%d %H:%M:%S UTC")
        if self.include_gst:
            gst_str = dt_utc.astimezone(GST_TZ).strftime("%Y-%m-%d %H:%M:%S GST")
            ts_block = f"{utc_str} | {gst_str}"
        else:
            ts_block = utc_str

        message = record.getMessage()
        line = f"[{ts_block}] [{BRAND_TAG}] [{record.levelname}] {message}"
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            line = f"{line}\n{record.exc_text}"
        if record.stack_info:
            line = f"{line}\n{self.formatStack(record.stack_info)}"
        return line


class _SafeStdoutHandler(logging.StreamHandler):
    """Console handler locked explicitly to sys.stdout with UnicodeEncodeError fallback."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            stream = self.stream
            try:
                stream.write(msg + self.terminator)
            except UnicodeEncodeError:
                encoding = getattr(stream, "encoding", None) or "utf-8"
                safe_msg = msg.encode(encoding, errors="replace").decode(encoding, errors="replace")
                stream.write(safe_msg + self.terminator)
            self.flush()
        except Exception:
            self.handleError(record)


def reset_logger() -> None:
    """Close and detach all handlers (used by tests to release Windows file handles)."""
    global _configured_logger
    target = _configured_logger or logging.getLogger(_LOGGER_NAME)
    for handler in list(target.handlers):
        target.removeHandler(handler)
        try:
            handler.flush()
        except Exception:
            pass
        try:
            handler.close()
        except Exception:
            pass
    _configured_logger = None


def configure_logger(
    log_dir: str | Path | None = None,
    log_name: str | None = None,
    max_bytes: int | None = None,
    backup_count: int | None = None,
    include_gst: bool | None = None,
    enable_file: bool = True,
) -> logging.Logger:
    """Configure and return the singleton [NEXUS] logger."""
    global _configured_logger
    reset_logger()

    use_gst = _parse_bool_env("NEXUS_LOG_INCLUDE_GST", True) if include_gst is None else bool(include_gst)
    eff_max_bytes = (
        _parse_int_env("NEXUS_LOG_MAX_BYTES", DEFAULT_MAX_BYTES, min_value=1)
        if max_bytes is None
        else max(1, int(max_bytes))
    )
    eff_backup_count = (
        _parse_int_env("NEXUS_LOG_BACKUP_COUNT", DEFAULT_BACKUP_COUNT, min_value=0)
        if backup_count is None
        else max(0, int(backup_count))
    )

    formatter = _NexusFormatter(include_gst=use_gst)
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    stdout_handler = _SafeStdoutHandler()
    stdout_handler.setLevel(logging.INFO)
    stdout_handler.setFormatter(formatter)
    logger.addHandler(stdout_handler)

    target_dir = resolve_log_dir(log_dir=log_dir, enable_file=enable_file)
    if target_dir is not None:
        filename = sanitize_log_name(log_name)
        file_path = target_dir / filename
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                file_path,
                maxBytes=eff_max_bytes,
                backupCount=eff_backup_count,
                encoding="utf-8",
                delay=True,
            )
            file_handler.setLevel(logging.INFO)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError as exc:
            logger.warning(f"File logging disabled ({file_path} unwritable: {exc}); falling back to stdout.")

    _configured_logger = logger
    return logger


def get_logger() -> logging.Logger:
    """Return the configured [NEXUS] logger, initializing lazily on first use."""
    if _configured_logger is None:
        return configure_logger()
    return _configured_logger


def log_info(msg: str) -> None:
    get_logger().log(logging.INFO, "%s", msg)


def log_success(msg: str) -> None:
    get_logger().log(SUCCESS_LEVEL, "%s", msg)


def log_warning(msg: str) -> None:
    get_logger().log(logging.WARNING, "%s", msg)


def log_error(msg: str) -> None:
    get_logger().log(logging.ERROR, "%s", msg)
