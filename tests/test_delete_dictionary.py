"""Deleting a dictionary must not touch any other dictionary."""

import os
from unittest.mock import patch

from anki_dictionary.core.database import DictDB
from scripts.create_empty_db import create_empty_database


def _tables(db):
    rows = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'l1name%'"
    )
    return {row[0] for row in rows}


def test_underscore_is_not_a_wildcard(tmp_path):
    create_empty_database(os.path.join(str(tmp_path), "dictionaries.sqlite"))
    with patch("anki_dictionary.core.database.get_db_dir", return_value=str(tmp_path)):
        db = DictDB()
    try:
        db.addDict("Dict A", "English", "[]")
        db.addDict("DictXA", "English", "[]")
        assert _tables(db) == {"l1nameDict_A", "l1nameDictXA"}

        db.deleteDict("Dict_A")

        assert _tables(db) == {"l1nameDictXA"}
        assert db.getAllDicts() == ["l1nameDictXA"]
    finally:
        db.closeConnection()
