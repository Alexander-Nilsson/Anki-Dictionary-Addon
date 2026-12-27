"""Images and audio must download without freezing Anki."""

import json
import threading
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


class FakeTaskman:
    """Holds tasks so a test can change things before they finish."""

    def __init__(self):
        self.jobs = []

    def run_in_background(self, task, on_done, uses_collection=True):
        assert not uses_collection  # would block reviews while downloading
        self.jobs.append((task, on_done))

    def finish(self):
        for task, on_done in self.jobs:
            future = Future()

            def run(task=task, future=future):
                try:
                    future.set_result(task())
                except Exception as e:
                    future.set_exception(e)

            thread = threading.Thread(target=run)
            thread.start()
            thread.join()
            on_done(future)
        self.jobs = []


@pytest.fixture
def handler(tmp_path):
    import anki_dictionary.core.card_handler as module

    midict = MagicMock()
    midict.config = {"imageAutoConvert": False}
    midict.temp_dir = str(tmp_path)
    midict.addWindow.pendingDownloads = 0
    midict.dictInt.mw.col.media.dir.return_value = str(tmp_path)
    midict.dictInt.mw.taskman = FakeTaskman()
    midict.reviewer.card = SimpleNamespace(id=1)
    midict.currentEditor.note = SimpleNamespace(id=0)
    handler = module.CardCreationHandler(midict)
    handler.sendToField = MagicMock()
    with (
        patch.object(module, "tooltip") as tooltip,
        patch.object(module, "media_manager") as media,
    ):
        media.unique_filename.return_value = "file.mp3"
        media.download_file.return_value = True
        media.download_image.return_value = True
        handler.tooltip, handler.media = tooltip, media
        yield handler


def _finish(handler):
    handler.midict.dictInt.mw.taskman.finish()


def test_nothing_downloads_on_the_main_thread(handler):
    main, seen = threading.get_ident(), []

    def record(*args, **kwargs):
        seen.append(threading.get_ident())
        return True

    handler.media.download_file.side_effect = record
    handler.media.download_image.side_effect = record
    handler.media.load_image_from_url.side_effect = record
    with patch("aqt.sound.play"):
        handler.playAudio("u")
        handler.addAudioToExportWindow("w", "u")
        handler.sendAudioToField("u")
        handler.addImgsToExportWindow("w", ["u"])
        handler.sendImgToField(json.dumps(["u"]))
        handler.copyImagesToClipboard(json.dumps(["u"]))
        assert seen == []
        _finish(handler)
    assert len(seen) == 6
    assert main not in seen


def test_send_to_field_writes_when_nothing_changed(handler):
    handler.sendAudioToField("u")
    _finish(handler)
    handler.sendToField.assert_called_once_with("Forvo", "[sound:file.mp3]")


def test_send_to_field_skips_a_different_card(handler):
    handler.sendAudioToField("u")
    handler.midict.reviewer.card = SimpleNamespace(id=2)
    _finish(handler)
    handler.sendToField.assert_not_called()
    assert "card changed" in handler.tooltip.call_args[0][0]


def test_send_to_field_skips_a_different_new_note(handler):
    handler.sendImgToField(json.dumps(["u"]))
    handler.midict.currentEditor.note = SimpleNamespace(id=0)
    _finish(handler)
    handler.sendToField.assert_not_called()


@pytest.mark.parametrize("works", [True, False])
def test_export_is_pending_until_the_download_ends(handler, works):
    handler.media.download_image.return_value = works
    window = handler.midict.addWindow
    handler.addImgsToExportWindow("word", ["u"])
    assert window.pendingDownloads == 1
    _finish(handler)
    assert window.pendingDownloads == 0
    assert window.addImgs.called == works
    assert handler.tooltip.called != works


def test_failed_download_is_reported(handler):
    handler.media.download_file.return_value = False
    handler.sendAudioToField("u")
    _finish(handler)
    handler.sendToField.assert_not_called()
    assert "Could not download" in handler.tooltip.call_args[0][0]


def test_download_is_dropped_when_the_form_was_cleared(handler):
    window = handler.midict.addWindow
    window.timesCleared = 0
    handler.addImgsToExportWindow("old word", ["u"])
    window.timesCleared += 1
    _finish(handler)
    window.addImgs.assert_not_called()
    handler.tooltip.assert_not_called()
    assert window.pendingDownloads == 0


def test_clearing_the_form_is_counted():
    from anki_dictionary.exporters.card_exporter import CardExporter

    exporter = CardExporter.__new__(CardExporter)
    exporter.timesCleared = 0
    exporter.pushState = MagicMock()
    exporter.clearCurrent()
    assert exporter.timesCleared == 1


@pytest.mark.parametrize("pending", [0, 1])
def test_card_is_not_added_while_media_is_downloading(pending):
    import anki_dictionary.exporters.exporter_bridge as module

    exporter = MagicMock(pendingDownloads=pending)
    bridge = SimpleNamespace(exporter=exporter)
    with patch.object(module, "tooltip") as tooltip:
        module.ExporterBridge._handle(bridge, 'exporter:add:{"word": "cat"}')
    # What the user typed is kept either way.
    exporter.apply_web_state.assert_called_once_with({"word": "cat"})
    assert exporter.addCard.called == (not pending)
    assert tooltip.called == bool(pending)
