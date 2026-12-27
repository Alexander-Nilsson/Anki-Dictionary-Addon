"""Forvo buttons must work for words with quotes in them."""

import json
import re
from html.parser import HTMLParser
from unittest.mock import MagicMock

import pytest

from anki_dictionary.core.search.pipeline import SearchPipeline


class _Clicks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.clicks = []
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.clicks += [value for name, value in attrs if name == "onclick"]


def _render(term, user="someone"):
    pipeline = MagicMock()
    pipeline.midict.config = {}
    pipeline.renderer.get_tooltips.return_value = ("", "", "")
    pipeline._base64_icon.return_value = ""
    item = {"user": user, "audio_url": "https://x/a.mp3?a=1&b=2"}
    SearchPipeline.onForvoResult(pipeline, {"term": term, "items": [item]})
    script = pipeline.midict.eval.call_args[0][0]
    raw = re.search(r"insertAdjacentHTML\('afterend', (\".*\")\)", script).group(1)
    parser = _Clicks()
    parser.feed(json.loads(raw))
    return parser


@pytest.mark.parametrize("term", ["l'eau", 'say "hi"', "house", "\u98df\u3079\u308b"])
def test_export_click_carries_the_exact_word(term):
    call = next(c for c in _render(term).clicks if "ankiAudioExport" in c)
    args = json.loads("[" + re.search(r"ankiAudioExport\((.*)\)", call).group(1) + "]")
    assert args == [term, "https://x/a.mp3?a=1&b=2"]


def test_user_name_is_escaped():
    assert "script" not in _render("house", user="<script>").tags
