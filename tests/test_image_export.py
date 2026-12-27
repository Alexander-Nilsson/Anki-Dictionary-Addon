"""Image export size and "Load more" paging."""

import base64
import types
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QBuffer
from PyQt6.QtGui import QImage

from anki_dictionary.core.search.pipeline import SearchPipeline
from anki_dictionary.utils import media_manager


def _data_uri(width, height):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(0)
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    encoded = base64.b64encode(bytes(buffer.data())).decode()
    return "data:image/png;base64," + encoded


@pytest.mark.parametrize(
    ("size", "expected"),
    [((60, 40), (60, 40)), ((1500, 400), (1500, 400)), ((3000, 400), (1500, 200))],
)
def test_images_are_only_ever_shrunk(tmp_path, monkeypatch, size, expected):
    # Other test modules stub aqt.qt, so pin the real Qt classes here.
    from PyQt6.QtCore import QSize, Qt

    for name, value in (("QImage", QImage), ("QSize", QSize), ("Qt", Qt)):
        monkeypatch.setattr(media_manager, name, value)
    dest = str(tmp_path / "out.png")
    assert media_manager.download_image(_data_uri(*size), dest, 1500, 400)
    result = QImage(dest)
    assert (result.width(), result.height()) == expected


def test_searching_again_restarts_load_more():
    pipeline = MagicMock()
    pipeline.midict = types.SimpleNamespace(config={})
    search = pipeline.coordinator.trigger_image_search

    SearchPipeline.loadMoreImages(pipeline, "cat")
    SearchPipeline.loadMoreImages(pipeline, "cat")
    assert search.call_args[0][-1] == 30

    SearchPipeline._trigger_image_search(pipeline, "cat", "slot")
    SearchPipeline.loadMoreImages(pipeline, "cat")
    assert search.call_args[0][-1] == 15
