"""Search history keeps the newest entries and stays in sync."""


def _model(history=()):
    from PyQt6.QtCore import QObject

    from anki_dictionary.core.dictionary import DictInterface
    from anki_dictionary.utils.history import HistoryModel

    class Owner(QObject):
        pruneHistory = DictInterface.pruneHistory
        historyModel = None

        def saveHistory(self):
            if self.historyModel is not None:
                self.pruneHistory()

    owner = Owner()
    owner.historyModel = HistoryModel(list(history), owner)
    return owner.historyModel


def _terms(model):
    return [row[0] for row in model.history]


def test_new_searches_are_kept_past_the_limit():
    model = _model()
    for i in range(205):
        model.insertRows(term=f"w{i}", date="2026-01-01")

    assert len(model.history) == 200
    assert model.history[0][0] == "w204"
    assert model.history[-1][0] == "w5"
    assert model.justTerms == _terms(model)


def test_repeated_search_moves_to_the_top():
    model = _model([["a", "d"], ["b", "d"], ["c", "d"]])
    model.insertRows(term="c", date="d2")
    assert model.history == [["c", "d2"], ["a", "d"], ["b", "d"]]
    assert model.justTerms == ["c", "a", "b"]


def test_clear_then_search_again():
    model = _model([["a", "d"], ["b", "d"]])
    model.removeRows(0, 2)
    assert model.justTerms == []
    model.insertRows(term="b", date="d")
    assert _terms(model) == ["b"]
