"""Opening and closing Anki must not show errors, flash or crash."""

import ctypes
import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def test_warnings_do_not_open_ankis_error_dialog(capsys):
    from anki_dictionary.utils.logger import get_logger

    logger = get_logger("test_startup")
    try:
        logger.warning("Forvo unavailable")
    finally:
        logging.getLogger("AnkiDict.test_startup").handlers.clear()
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
