"""Opening and closing Anki must not show errors, flash or crash."""

import ctypes
import logging
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def log_handlers(monkeypatch):
    """Start without log handlers, and close the ones the test creates."""
    root = logging.getLogger("AnkiDict")
    monkeypatch.setattr(root, "handlers", [])
    yield root.handlers
    for handler in root.handlers:
        handler.close()


def test_warnings_do_not_open_ankis_error_dialog(capsys, log_handlers):
    from anki_dictionary.utils.logger import get_logger

    get_logger("test_startup").warning("Forvo unavailable")
    printed = capsys.readouterr()
    assert "Forvo unavailable" in printed.out
    assert printed.err == ""  # Anki shows anything written here in a dialog


def test_window_is_shown_once_after_its_page_is_loaded():
    import anki_dictionary.core.dictionary as module

    window = MagicMock(iconpath="icons")
    window.getHTMLURL.return_value = ("html", "url")
    names = ("QLabel", "QHBoxLayout", "QIcon", "HistoryModel", "HistoryBrowser")
    with (
        patch.multiple(module, **{name: MagicMock() for name in names}),
        patch.object(module, "MIDict", return_value=window.dict),
    ):
        module.DictInterface.startUp(window, False)

    window.refresh_application_theme.assert_called_once_with(reload_html=False)
    calls = [call[0] for call in window.mock_calls]
    assert calls.count("dict.loadHTMLURL") == calls.count("show") == 1
    assert calls.index("show") > calls.index("dict.loadHTMLURL")
    assert calls.index("show") > calls.index("maybeSetToAlwaysOnTop")


@pytest.mark.parametrize("on_top", [True, False])
def test_raising_the_window_keeps_always_on_top(monkeypatch, on_top):
    import aqt

    monkeypatch.setattr(aqt, "mw", MagicMock())
    # The module keeps the mw it was imported with, so forget this import.
    with patch.dict(sys.modules):
        sys.modules.pop("anki_dictionary.ui.main_window", None)
        from anki_dictionary.ui.main_window import _raise_on_windows

    user32 = MagicMock()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    window = MagicMock(alwaysOnTop=on_top)
    window.winId.return_value = 1
    _raise_on_windows(window)
    order = [
        ctypes.c_ssize_t(call.args[1].value).value
        for call in user32.SetWindowPos.call_args_list
    ]
    assert order == ([-1] if on_top else [-1, -2])  # topmost, not topmost
    window.setWindowFlags.assert_not_called()


@pytest.mark.parametrize("already_closed", [True, False])
def test_settings_are_deleted_with_the_profile(qapp, monkeypatch, already_closed):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QWidget

    import anki_dictionary.core.hooks as hooks
    from anki_dictionary.ui.settings.settings_gui import SettingsGui

    monkeypatch.setattr(hooks, "mw", SimpleNamespace())
    with patch.object(SettingsGui, "__init__", QWidget.__init__):
        settings = SettingsGui()
    settings.mw = SimpleNamespace(dictSettings=settings)
    settings.show()
    if already_closed:
        settings.close()
    other = QWidget()
    deleted = []
    settings.destroyed.connect(lambda: deleted.append("settings"))
    other.destroyed.connect(lambda: deleted.append("other"))

    hooks.closeDictionary()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert deleted == ["settings"]


@pytest.fixture
def old_log(tmp_path, monkeypatch, log_handlers):
    """A log file from an earlier day, which the next message rotates."""
    import aqt

    import anki_dictionary.utils.logger as module

    monkeypatch.setattr(aqt, "mw", MagicMock())
    monkeypatch.setattr(module, "get_addon_root", lambda: str(tmp_path))
    log = tmp_path / "logs" / "addon.log"
    log.parent.mkdir()
    log.write_text("yesterday\n")
    two_days_ago = time.time() - 2 * 86400
    os.utime(log, (two_days_ago, two_days_ago))
    return log


def test_log_file_is_rotated_with_several_loggers(old_log, capsys):
    from anki_dictionary.utils.logger import get_logger

    loggers = [get_logger("test_a"), get_logger("test_b")]
    for number, logger in enumerate(loggers):
        logger.debug(f"message {number}")
    assert capsys.readouterr().err == ""
    text = old_log.read_text(encoding="utf-8")
    assert "yesterday" not in text
    assert text.count("message 0") == text.count("message 1") == 1


def test_locked_log_file_does_not_open_an_error_dialog(old_log, monkeypatch, capsys):
    from anki_dictionary.utils.logger import get_logger

    monkeypatch.setattr(os, "rename", MagicMock(side_effect=PermissionError))
    get_logger("test_a").debug("message")
    os.rename.assert_called()
    assert capsys.readouterr().err == ""
