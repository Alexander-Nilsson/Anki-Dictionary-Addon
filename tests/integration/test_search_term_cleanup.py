"""Brackets, long terms and LIKE wildcards in searches."""

import os
from unittest.mock import patch

import pytest

from anki_dictionary.core.database import DictDB
from scripts.create_empty_db import create_empty_database


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(to) run (fast)", "run"),
        ("[a] cat [b]", "cat"),
        ("run (to) fast", "run fast"),
        ("食べる（たべる）", "食べる"),
        ("(笑)", "笑"),
        ("a (b (c) d) e", "a b d e"),
        ("()", ""),
        ("Donaudampfschifffahrtsgesellschaft", "Donaudampfschifffahrtsgesellschaft"),
        ("x" * 500, "x" * 100),
    ],
)
def test_brackets_and_length(raw, expected):
    from anki_dictionary.core.dictionary import DictInterface

    assert DictInterface.cleanTermBrackets(None, raw) == expected


@pytest.fixture
def search(tmp_path):
    create_empty_database(os.path.join(str(tmp_path), "dictionaries.sqlite"))
    with patch("anki_dictionary.core.database.get_db_dir", return_value=str(tmp_path)):
        db = DictDB()
    db.addDict("Words", "English", "[]")
    table = db.getAllDicts()[0]
    words = ["100%", "100 percent", "a_b", "axb", "c\\d", "cd"]
    db.importToDict(table, [(w, "", w, "", f"<{w}>", "", "", "", "") for w in words])
    db.commitChanges()
    group = {"dictionaries": [{"dict": table, "lang": "English"}]}

    def run(term, mode):
        found = db.searchTerm(term, group, {}, mode, False, "50", 100)
        return {entry["term"] for entry in found.get(table, [])}

    yield run
    db.closeConnection()


@pytest.mark.parametrize(
    ("term", "mode", "expected"),
    [
        ("100%", "Forward", {"100%"}),
        ("a_b", "Forward", {"a_b"}),
        ("c\\", "Forward", {"c\\d"}),
        ("%", "Anywhere", {"100%"}),
        ("_b", "Backward", {"a_b"}),
        ("a_b", "Definition", {"a_b"}),
        ("a_b", "Exact", {"a_b"}),
        ("c\\d", "Exact", {"c\\d"}),
        ("100", "Forward", {"100%", "100 percent"}),
    ],
)
def test_wildcards_match_themselves(search, term, mode, expected):
    assert search(term, mode) == expected
