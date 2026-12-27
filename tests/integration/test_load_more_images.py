"""The image "Load more" tile, run in a real web page."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent.parent
PAGES = {
    "svelte": ROOT / "web" / "dist" / "dictionary.html",
    "legacy": ROOT / "assets" / "scripts" / "dictionary.js",
}


def _gallery(name):
    return (
        f'<div id="{name}"><div class="imageCont horizontal-layout">'
        f'<div class="imgBox old">{name}</div>'
        '<div class="imgBox imageLoader" onclick="loadMoreImages(this, \'cat\')">'
        '<div class="loadMoreIcon">+</div><div class="loadMoreText">Load More</div>'
        "</div></div></div>"
    )


SLOT = '<div class="imgBox imgPending" id="new" data-img-token="t"></div>'


# Runs in its own process: opens the page, runs each script, prints the results.
RUN_PAGE = """
import json, sys
from PyQt6.QtCore import QTimer
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtWidgets import QApplication

html, scripts = json.load(sys.stdin)
app = QApplication(["test"])
page = QWebEnginePage()
results = []

def step(*result):
    results.extend(result)
    if len(results) == len(scripts):
        print(json.dumps(results), flush=True)
        app.quit()
    else:
        page.runJavaScript(scripts[len(results)], step)

page.loadFinished.connect(lambda ok: step())
page.setHtml(html)
QTimer.singleShot(30000, app.quit)
app.exec()
del page
"""


class Page:
    """Two image tabs; "Load more" was clicked in the second one."""

    def __init__(self, html):
        self.html = html
        both = json.dumps(_gallery("first") + _gallery("second"))
        self.scripts = [
            f"document.body.insertAdjacentHTML('beforeend', {both});",
            "document.querySelector('#second .imageLoader').click();",
        ]
        self.coordinator = SimpleNamespace(
            _eval=self.scripts.append, _safe_eval=self.scripts.append
        )

    def call(self, name, *args):
        """Let the real coordinator method send its script to the page."""
        from anki_dictionary.core.search.coordinator import ExternalServiceCoordinator

        getattr(ExternalServiceCoordinator, name)(self.coordinator, *args)

    def finish(self):
        """Run everything and describe both tabs."""
        self.scripts.append(
            """["first", "second"].map((id) => {
                const tab = document.getElementById(id);
                const tile = tab.querySelector(".imageLoader");
                return {
                    old: tab.querySelectorAll(".old").length,
                    new: tab.querySelectorAll("#new").length,
                    empty: tab.querySelectorAll(".image-empty").length,
                    tile: tile && tile.textContent,
                    loading: !!tab.querySelector(".loading"),
                };
            })"""
        )
        done = subprocess.run(
            [sys.executable, "-c", RUN_PAGE],
            input=json.dumps([self.html, self.scripts]),
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        )
        assert done.stdout, done.stderr
        return json.loads(done.stdout.splitlines()[-1])[-1]


@pytest.fixture(params=PAGES)
def page(request, monkeypatch):
    import aqt.utils

    monkeypatch.setattr(aqt.utils, "tooltip", lambda *a, **k: None)
    source = PAGES[request.param]
    if not source.exists():
        pytest.skip("web/dist is not built")
    html = source.read_text(encoding="utf-8")
    if source.suffix == ".js":
        html = f"<head></head><body><script>{html}</script></body>"
    # Stands in for Anki's bridge, which must exist before the page's scripts.
    bridge = "<script>window.pycmd = () => {};</script>"
    return Page(html.replace("<head>", "<head>" + bridge, 1))


def _tab(old=1, new=0, empty=0, tile="+Load More", loading=False):
    return {"old": old, "new": new, "empty": empty, "tile": tile, "loading": loading}


def test_new_images_go_to_the_tab_that_asked(page):
    page.call("_on_image_results", (SLOT, "load_more"))
    assert page.finish() == [_tab(), _tab(new=1)]


def test_running_out_of_images_keeps_the_gallery(page):
    page.call("_on_image_results", ("", "load_more"))
    page.call("_on_images_finished", ["t", 0])
    assert page.finish() == [_tab(), _tab(tile="No more images")]


def test_failed_downloads_keep_the_images_already_shown(page):
    page.call("_on_image_results", (SLOT, "load_more"))
    page.call("_on_images_finished", ["t", 0])
    assert page.finish() == [_tab(), _tab()]


def test_failed_search_makes_the_tile_clickable_again(page):
    page.call("_show_no_images")
    assert page.finish() == [_tab(), _tab()]


def test_first_search_with_no_downloads_shows_the_empty_state(page):
    page.scripts.append(
        f"document.querySelector('#second .old').outerHTML = {json.dumps(SLOT)};"
    )
    page.call("_on_images_finished", ["t", 0])
    assert page.finish() == [_tab(), _tab(old=0, empty=1, tile=None)]


@pytest.mark.parametrize("error", ["", "timed out"])
def test_a_failed_request_is_not_the_end_of_the_results(monkeypatch, error):
    from anki_dictionary.integrations import image_search

    monkeypatch.setattr(image_search, "_make_session", lambda: None)
    search = image_search.DuckDuckGo()
    search.setTermIdName("cat", "load_more")
    search.last_error = error
    monkeypatch.setattr(search, "search", lambda *a, **k: [])
    ended, failed = [], []
    search.signals.resultsFound.connect(ended.append)
    search.signals.noResults.connect(failed.append)
    search.run()
    assert (bool(ended), bool(failed)) == (not error, bool(error))
