import os
import sys
from pathlib import Path

import pytest

src_path = str(Path(__file__).parent.parent.parent / "src")
if src_path not in sys.path:
    sys.path.insert(0, src_path)

# Check if a real anki is available; skip all tests if not.
_anki_available = False
try:
    import anki.collection as _anki_collection

    _anki_available = True
except ImportError:
    _anki_collection = None
    # The integration marker is skipped below when anki is unavailable.


def pytest_collection_modifyitems(items):
    conftest_dir = Path(__file__).parent.resolve()
    for item in items:
        fspath = getattr(item, "fspath", None)
        if fspath:
            try:
                item_path = Path(fspath).resolve()
                if (
                    conftest_dir in item_path.parents
                    or item_path.parent == conftest_dir
                ):
                    item.add_marker(pytest.mark.integration)
                    if not _anki_available:
                        item.add_marker(
                            pytest.mark.skip(
                                reason="anki package not available in this environment"
                            )
                        )
            except Exception:
                # Path resolution is best-effort; leave the item unmarked.
                pass


@pytest.fixture(scope="session")
def qapp():
    """Create or reuse a QApplication for widget tests that need one.

    Imports ``PyQt6.QtWebEngineWidgets`` *before* creating
    ``QApplication`` (instead of setting ``AA_ShareOpenGLContexts``)
    to satisfy aqt's import chain without triggering the ``Fatal error:
    Aborted`` crash that occurs in Qt 6.9 when the attribute is set
    under a virtual framebuffer that doesn't support OpenGL.

    Uses the ``offscreen`` Qt platform plugin so tests can run without
    a display server at all.  Session-scoped so all widget tests share
    a single instance.

    The instance is an ``AnkiApp`` that Anki sessions reuse.  Anki would
    otherwise create a second QApplication, which crashes Windows on exit.
    """
    import os

    from PyQt6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    app = QApplication.instance()
    if app is None:
        # Must happen *before* QApplication — same effect as
        # Qt.AA_ShareOpenGLContexts but avoids the Qt 6.9 abort
        # under virtual framebuffers.
        import PyQt6.QtWebEngineWidgets  # noqa: F401
        from aqt import AnkiApp

        app = AnkiApp(["anki"])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(AnkiApp, "__new__", lambda cls, *args: app)
            patch.setattr(AnkiApp, "__init__", lambda self, *args: None)
            yield app
        # Windows still open when Python exits can crash it.
        from PyQt6.QtCore import QEvent

        for widget in app.topLevelWidgets():
            widget.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return
    yield app


@pytest.fixture(scope="function")
def headless_anki_collection():
    """Create a headless real Anki collection for integration testing.

    Uses the installed ``anki`` package directly (no Qt GUI needed).
    Yields a namespace with:
      .collection -- ``anki.collection.Collection`` backed by a temp DB
      .base       -- temporary Anki base directory path
    """
    import shutil
    import tempfile

    assert _anki_collection is not None
    base_dir = tempfile.mkdtemp(prefix="anki_dict_int_")
    col_path = os.path.join(base_dir, "collection.anki2")
    col = _anki_collection.Collection(col_path)

    class Session:
        collection = col
        base = base_dir

        def cleanup(self):
            try:
                self.collection.close()
            except Exception:
                # Closing is best-effort during teardown.
                pass
            try:
                shutil.rmtree(self.base, ignore_errors=True)
            except Exception:
                # ignore_errors already covers the common case.
                pass

    session = Session()
    try:
        yield session
    finally:
        session.cleanup()
