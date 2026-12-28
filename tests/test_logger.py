"""Offline unit tests for local_node/logger.py (timezone-aware [NEXUS] rotating logger)."""

from __future__ import annotations

import datetime
import logging
import logging.handlers
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_NODE_DIR = REPO_ROOT / "local_node"
if str(LOCAL_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(LOCAL_NODE_DIR))

import logger as nexus_logger  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_logger():
    nexus_logger.reset_logger()
    yield
    nexus_logger.reset_logger()


def _get_file_handlers(log_obj: logging.Logger) -> list[logging.handlers.RotatingFileHandler]:
    return [h for h in log_obj.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]


def _get_console_handlers(log_obj: logging.Logger) -> list[logging.StreamHandler]:
    return [h for h in log_obj.handlers if not isinstance(h, logging.handlers.RotatingFileHandler)]


def test_branding_and_levels(capsys):
    nexus_logger.configure_logger(enable_file=False)
    nexus_logger.log_info("info message")
    nexus_logger.log_success("success message")
    nexus_logger.log_warning("warning message")
    nexus_logger.log_error("error message")

    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 4

    for line, expected_level in zip(lines, ("INFO", "SUCCESS", "WARNING", "ERROR")):
        assert "[NEXUS]" in line
        assert f"[{expected_level}]" in line
        assert "UTC" in line
        for legacy in ("v10.0", "v10", "v11", "Sniper", "[NX]"):
            assert legacy not in line


def test_console_handler_targets_stdout_not_stderr(capsys):
    log_obj = nexus_logger.configure_logger(enable_file=False)
    console_handlers = _get_console_handlers(log_obj)
    assert len(console_handlers) == 1
    assert console_handlers[0].stream is sys.stdout
    assert console_handlers[0].stream is not sys.stderr

    nexus_logger.log_info("stdout check")
    captured = capsys.readouterr()
    assert "stdout check" in captured.out
    assert captured.err == ""


def test_utc_and_gst_formatting_date_rollover():
    # 2026-12-27 22:30:00 UTC == 2026-12-28 02:30:00 GST (UTC+04:00)
    dt_utc = datetime.datetime(2026, 12, 27, 22, 30, 0, tzinfo=datetime.timezone.utc)
    record = logging.LogRecord(
        name="nexus.runtime",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="rollover test",
        args=(),
        exc_info=None,
    )
    record.created = dt_utc.timestamp()

    fmt_both = nexus_logger._NexusFormatter(include_gst=True)
    rendered_both = fmt_both.format(record)
    assert "[2026-12-27 22:30:00 UTC | 2026-12-28 02:30:00 GST]" in rendered_both
    assert "[NEXUS] [INFO] rollover test" in rendered_both

    fmt_utc_only = nexus_logger._NexusFormatter(include_gst=False)
    rendered_utc_only = fmt_utc_only.format(record)
    assert "[2026-12-27 22:30:00 UTC]" in rendered_utc_only
    assert "GST" not in rendered_utc_only


def test_include_gst_env_override(monkeypatch, capsys):
    monkeypatch.setenv("NEXUS_LOG_INCLUDE_GST", "0")
    nexus_logger.configure_logger(enable_file=False)
    nexus_logger.log_info("utc only via env")
    out = capsys.readouterr().out
    assert "UTC" in out
    assert "GST" not in out


def test_filename_sanitization_and_trimming(monkeypatch):
    monkeypatch.setenv("NEXUS_LOG_NAME", "  watcher  ")
    assert nexus_logger.sanitize_log_name() == "nexus_watcher.log"

    assert nexus_logger.sanitize_log_name("  ../Bad Name!@#  ") == "nexus_bad_name.log"
    assert nexus_logger.sanitize_log_name("...") == "nexus_runtime.log"
    assert nexus_logger.sanitize_log_name("server.py") == "nexus_server.log"
    assert nexus_logger.sanitize_log_name("nexus_telegram_bridge.log") == "nexus_telegram_bridge.log"


def test_rotating_file_handler_rollover_and_utf8_emoji(tmp_path):
    log_obj = nexus_logger.configure_logger(
        log_dir=tmp_path,
        log_name="  watcher  ",
        max_bytes=256,
        backup_count=2,
        include_gst=True,
    )
    file_handlers = _get_file_handlers(log_obj)
    assert len(file_handlers) == 1
    assert Path(file_handlers[0].baseFilename) == tmp_path / "nexus_watcher.log"

    for idx in range(12):
        nexus_logger.log_info(f"🚀🛡️ [cycle {idx:02d}] " + ("x" * 60))

    nexus_logger.reset_logger()

    primary = tmp_path / "nexus_watcher.log"
    rot1 = tmp_path / "nexus_watcher.log.1"
    rot2 = tmp_path / "nexus_watcher.log.2"
    rot3 = tmp_path / "nexus_watcher.log.3"

    assert primary.is_file()
    assert rot1.is_file()
    assert rot2.is_file()
    assert not rot3.exists()

    for path in (primary, rot1, rot2):
        content = path.read_text(encoding="utf-8")
        assert "[NEXUS]" in content
        assert "UTC" in content
        assert "🚀" in content


def test_pytest_collection_and_runtime_never_touch_vps_path(monkeypatch):
    monkeypatch.delenv("NEXUS_LOG_DIR", raising=False)
    assert nexus_logger.resolve_log_dir() is None

    log_obj = nexus_logger.configure_logger()
    assert _get_file_handlers(log_obj) == []
    assert len(_get_console_handlers(log_obj)) == 1


@pytest.mark.parametrize("disabled_val", ["", "stdout", "off", "none", "disabled", "  OFF  "])
def test_env_dir_disables_file_logging(monkeypatch, disabled_val):
    monkeypatch.setenv("NEXUS_LOG_DIR", disabled_val)
    assert nexus_logger.resolve_log_dir() is None


def test_unwritable_dir_degrades_gracefully_to_stdout(monkeypatch, tmp_path, capsys):
    target = tmp_path / "blocked"

    def _deny_mkdir(self, *args, **kwargs):
        raise PermissionError("simulated access denied")

    monkeypatch.setattr(Path, "mkdir", _deny_mkdir)
    log_obj = nexus_logger.configure_logger(log_dir=target, log_name="watcher")
    assert _get_file_handlers(log_obj) == []
    assert len(_get_console_handlers(log_obj)) == 1

    out = capsys.readouterr().out
    assert "File logging disabled" in out
    assert "[NEXUS] [WARNING]" in out


def test_time_helpers_are_timezone_aware():
    utc_str = nexus_logger.get_now_utc_str()
    gst_str = nexus_logger.get_now_gst_str()
    assert utc_str.endswith(" UTC")
    assert gst_str.endswith(" GST")
