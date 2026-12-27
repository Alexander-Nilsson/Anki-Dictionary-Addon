"""Saving settings must not reopen a dictionary window the user closed."""

from unittest.mock import MagicMock

import pytest


def _save_settings(visible, on_top):
    from anki_dictionary.core.dictionary import DictInterface

    window = MagicMock()
    window.alwaysOnTop = False
    window.isVisible.return_value = visible
    window.getConfig.return_value = {"dictAlwaysOnTop": on_top, "tooltips": False}
    window.setAlwaysOnTop = lambda: DictInterface.setAlwaysOnTop(window)
    DictInterface.resetConfiguration(window)
    return window


@pytest.mark.parametrize("on_top", [True, False])
def test_closed_window_stays_closed(on_top):
    window = _save_settings(visible=False, on_top=on_top)
    window.show.assert_not_called()


def test_open_window_is_shown_again_after_flag_change():
    window = _save_settings(visible=True, on_top=True)
    window.show.assert_called_once()


def test_open_window_is_left_alone_when_nothing_changed():
    window = _save_settings(visible=True, on_top=False)
    window.setWindowFlags.assert_not_called()
