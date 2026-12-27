"""
Anki integration hooks for the Dictionary Addon.

This module handles all the integration points with Anki, including:
- Menu setup and context menus
- Editor hooks and functionality
- Keyboard shortcuts and hotkeys
- Window wrapping and event handling
"""

import re
from typing import Any, cast

try:
    from anki.hooks import addHook, wrap
except ImportError:
    # Fallback for testing
    addHook = lambda *args: None  # ty:ignore[invalid-assignment]
    wrap = lambda *args: lambda *a, **k: None  # ty:ignore[invalid-assignment]

mw: Any = None

try:
    import aqt
    import aqt.editor
    from aqt.addcards import AddCards
    from aqt.browser import Browser
    from aqt.editcurrent import EditCurrent
    from aqt.previewer import Previewer
    from aqt.qt import QAction, QKeySequence, QMenu, Qt
    from aqt.reviewer import Reviewer
    from aqt.tagedit import TagEdit

    mw = cast(Any, aqt.mw)
except ImportError:
    # Fallback for testing - use real PyQt if possible
    try:
        from PyQt6.QtCore import *  # noqa: F403
        from PyQt6.QtGui import *  # noqa: F403
        from PyQt6.QtWidgets import *  # noqa: F403
    except ImportError:
        # Neither Anki nor PyQt6 is importable (plain unit-test runtime).
        pass
    mw = None  # ty:ignore[invalid-assignment]
    AddCards = EditCurrent = Browser = TagEdit = Reviewer = Previewer = object  # ty:ignore[invalid-assignment]
    import sys

    aqt = sys.modules.get("aqt") or object()  # ty:ignore[invalid-assignment]

from ..utils.common import getTarget, gt

# Store the original link handler - will be set on first hook setup
_original_link_handler = None


def closeDictionary():
    """Close dictionary when profile is unloaded."""
    if hasattr(mw, "ankiDictionary") and mw.ankiDictionary:
        mw.ankiDictionary.hide()  # ty:ignore[unresolved-attribute]
    from ..ui.settings.settings_gui import SettingsGui

    # Settings windows can crash Anki on exit, even ones that were closed.
    for window in aqt.qt.QApplication.topLevelWidgets():
        if isinstance(window, SettingsGui):
            window.close()
            window.deleteLater()
    hotkeys = getattr(mw, "hkThread", None)
    if hotkeys is not None:
        try:
            hotkeys.stop()
        except Exception:
            print("Anki Dictionary: could not stop global hotkeys")
        mw.__dict__["hkThread"] = None


def dictOnStart():
    """Initialize dictionary when profile is loaded."""
    from ..ui.main_window import removeTempFiles

    removeTempFiles()

    # Show release notes popup for new versions
    try:
        from ..ui.dialogs.release_notes import check_and_show_release_notes

        check_and_show_release_notes(mw)
    except Exception as exc:
        # Non-critical: release notes popup should not block addon startup.
        print(f"Anki Dictionary: failed to show release notes: {exc}")

    # First run: make the setup path visible instead of leaving the user with
    # an empty dictionary window they have to discover the menus for.
    try:
        from aqt.qt import QTimer

        from ..ui.main_window import (
            dictionaryInit,
            initGlobalHotkeys,
            openDictionarySettings,
        )
        from ..utils.config import get_addon_config

        QTimer.singleShot(0, initGlobalHotkeys)
        config = get_addon_config()
        db = getattr(mw, "miDictDB", None)
        installed = db.getCurrentDbLangs() if db is not None else []
        if not installed:

            def _first_run() -> None:
                dictionaryInit()
                openDictionarySettings("dictionaries")

            QTimer.singleShot(700, _first_run)
        elif config.get("dictOnStart", False):
            QTimer.singleShot(700, dictionaryInit)
    except Exception as exc:
        # Startup convenience only; never block profile loading.
        print(f"Anki Dictionary: could not open dictionary on start: {exc}")


def addToContextMenu(webview, menu):
    """Add dictionary search to context menu."""
    from ..ui.main_window import searchCol, searchTerm

    action1 = menu.addAction("Search in Dictionary")
    action1.triggered.connect(lambda: searchTerm(webview))

    action2 = menu.addAction("Search in Collection")
    action2.triggered.connect(lambda: searchCol(webview))


def setupMenu(browser):
    """Setup browser menu items."""
    from ..ui.main_window import dictionaryInit, openDictionarySettings

    dict_menu = browser.form.menuEdit.addMenu("Dictionary")

    action1 = dict_menu.addAction("Search Dictionary")
    action1.triggered.connect(lambda: dictionaryInit())

    action2 = dict_menu.addAction("Dictionary Settings")
    action2.triggered.connect(openDictionarySettings)

    from ..exporters.mass_export import show_export_definitions_dialog

    browser.form.menuEdit.addSeparator()
    export_action = browser.form.menuEdit.addAction("Export Definitions")
    export_action.triggered.connect(lambda: show_export_definitions_dialog(browser))


def selectedText(page):
    """Get selected text from a web page."""
    text = page.selectedText()
    return text.strip() if text else None


def searchCol(webview):
    """Search selected text in collection."""
    from ..ui.main_window import performColSearch

    text = selectedText(webview)
    performColSearch(text)


def searchTerm(webview):
    """Search selected text in dictionary."""
    from ..ui.main_window import dictionaryInit, showAfterGlobalSearch

    text = selectedText(webview)
    if text:
        text = re.sub(r"\[[^\]]+?\]", "", text)
        text = text.strip()
        if not mw.ankiDictionary or not mw.ankiDictionary.isVisible():  # ty:ignore[unresolved-attribute]
            dictionaryInit([text])
        mw.ankiDictionary.ensureVisible()  # ty:ignore[unresolved-attribute]
        mw.ankiDictionary.initSearch(text)  # ty:ignore[unresolved-attribute]

        if webview.title == "main webview":
            if mw.state == "review":  # ty:ignore[unresolved-attribute]
                mw.ankiDictionary.dict.setReviewer(mw.reviewer)  # ty:ignore[unresolved-attribute]
        elif webview.title == "editor":
            target = getTarget(type(webview.parentEditor.parentWindow).__name__)
            mw.ankiDictionary.dict.setCurrentEditor(webview.parentEditor, target)  # ty:ignore[unresolved-attribute]
        showAfterGlobalSearch()


def announceParent(self, event=False):
    """Announce parent window to dictionary."""
    if mw.ankiDictionary and mw.ankiDictionary.isVisible():  # ty:ignore[unresolved-attribute]
        # Safely traverse up to find the main window/editor container
        parent = self
        for _ in range(3):
            if parent:
                try:
                    parent = parent.parentWidget()
                except (TypeError, AttributeError):
                    parent = None

        if not parent:
            return

        pName = gt(parent)
        if gt(parent) not in ["AddCards", "EditCurrent"]:
            parent = aqt.DialogManager._dialogs["Browser"][1]
            pName = "Browser"
            if not parent:
                return
        mw.ankiDictionary.dict.setCurrentEditor(parent.editor, getTarget(pName))  # ty:ignore[unresolved-attribute]


def addEditActivated(self, event=False):
    """Handle editor activation."""
    announceParent(self, event)


def setBrowserEditor(self):
    """Set browser editor in dictionary."""
    if mw.ankiDictionary and mw.ankiDictionary.isVisible():  # ty:ignore[unresolved-attribute]
        mw.ankiDictionary.dict.setCurrentEditor(self.editor, "Browser")  # ty:ignore[unresolved-attribute]


def checkCurrentEditor(self):
    """Check current editor when closing."""
    if mw.ankiDictionary and mw.ankiDictionary.isVisible():  # ty:ignore[unresolved-attribute]
        mw.ankiDictionary.dict.checkEditorClose(self)  # ty:ignore[unresolved-attribute]


def addBodyClick(self):
    """Add body click functionality - handled by parent editor setup."""
    pass


def addHotkeys(self):
    """Hotkeys handled by setup_gui_menu() with ApplicationShortcut context."""
    pass


def addHotkeysToPreview(self):
    """Hotkeys handled by setup_gui_menu() with ApplicationShortcut context."""
    pass


def addEditorFunctionality(self):
    """Add functionality to editor."""
    self.web.parentEditor = self
    addBodyClick(self)
    addHotkeys(self)


def miLinks(self, cmd):
    """Handle reviewer links."""
    if mw.ankiDictionary and mw.ankiDictionary.isVisible():  # ty:ignore[unresolved-attribute]
        mw.ankiDictionary.dict.setReviewer(self)  # ty:ignore[unresolved-attribute]
    return _original_link_handler(self, cmd)  # ty:ignore[call-non-callable]


def setup_hooks():
    """Setup all Anki hooks and wrapping."""
    global _original_link_handler

    # Prevent double-wrapping without a module-global flag.
    if getattr(setup_hooks, "_done", False):
        return
    setup_hooks._done = True  # ty:ignore[unresolved-attribute]

    # Profile hooks
    addHook("unloadProfile", closeDictionary)
    addHook("profileLoaded", dictOnStart)

    # Context menu hooks
    addHook("EditorWebView.contextMenuEvent", addToContextMenu)
    addHook("AnkiWebView.contextMenuEvent", addToContextMenu)

    # Browser menu hook
    addHook("browser.setupMenus", setupMenu)

    # Wrap browser methods
    Browser.on_current_row_changed = wrap(  # ty:ignore[invalid-assignment]
        Browser.on_current_row_changed, setBrowserEditor
    )
    Browser._closeWindow = wrap(Browser._closeWindow, checkCurrentEditor)  # ty:ignore[invalid-assignment]

    # Wrap add cards methods
    AddCards._close = wrap(AddCards._close, checkCurrentEditor)  # ty:ignore[invalid-assignment]
    AddCards.addCards = wrap(AddCards.addCards, addEditActivated)  # ty:ignore[invalid-assignment]
    AddCards.onHistory = wrap(AddCards.onHistory, addEditActivated)  # ty:ignore[invalid-assignment]
    AddCards.mousePressEvent = addEditActivated  # ty:ignore[invalid-assignment]

    # Wrap edit current methods
    EditCurrent._saveAndClose = wrap(EditCurrent._saveAndClose, checkCurrentEditor)  # ty:ignore[invalid-assignment]
    EditCurrent.mousePressEvent = addEditActivated  # ty:ignore[invalid-assignment]

    # Wrap editor setup
    aqt.editor.Editor.setupWeb = wrap(  # ty:ignore[invalid-assignment]
        aqt.editor.Editor.setupWeb, addEditorFunctionality
    )

    # Wrap tag edit
    TagEdit.focusInEvent = wrap(TagEdit.focusInEvent, announceParent)  # ty:ignore[invalid-assignment]

    # Wrap preview
    Previewer.open = wrap(Previewer.open, addHotkeysToPreview)  # ty:ignore[invalid-assignment, unresolved-attribute]

    # Wrap reviewer - store original BEFORE wrapping
    _original_link_handler = Reviewer._linkHandler
    Reviewer._linkHandler = miLinks  # ty:ignore[invalid-assignment]
    Reviewer.show = wrap(Reviewer.show, addBodyClick)  # ty:ignore[invalid-assignment]


from ..utils.logger import get_logger

logger = get_logger("Hooks")

# ... (middle of file)


def setup_gui_menu():
    """Setup GUI menu items."""
    logger.debug("--- Anki Dictionary: Setting up GUI menu ---")

    # Defer imports of main_window functions to avoid circularity during initialization
    def trigger_dictionary_init(terms=False):
        logger.debug("Action triggered: Opening Dictionary")
        from ..ui.main_window import dictionaryInit

        dictionaryInit(terms)

    def trigger_open_settings():
        logger.debug("Action triggered: Opening Settings")
        from ..ui.main_window import openDictionarySettings

        openDictionarySettings()

    def trigger_search_term():
        logger.debug("Action triggered: Search Term")
        from ..ui.main_window import searchTerm

        focused_widget = mw.app.focusWidget()  # ty:ignore[unresolved-attribute]

        # Check if dictionary window is focused and visible
        if mw.ankiDictionary and mw.ankiDictionary.isVisible():  # ty:ignore[unresolved-attribute]
            if focused_widget and (
                focused_widget == mw.ankiDictionary.dict  # ty:ignore[unresolved-attribute]
                or mw.ankiDictionary.isAncestorOf(focused_widget)  # ty:ignore[unresolved-attribute]
            ):
                # Search within the dictionary
                searchTerm(mw.ankiDictionary.dict)  # ty:ignore[unresolved-attribute]
                return

        # Check if an Editor is focused
        if focused_widget:
            # Check for Editor (AddCards, EditCurrent, Browser editor)
            parent = focused_widget
            while parent:
                if hasattr(parent, "editor") and parent.editor:
                    searchTerm(parent.editor.web)  # ty:ignore[unresolved-attribute]
                    return
                if hasattr(parent, "web") and parent.web:
                    # Generic web view (Reviewer, Browser card list if it's a webview, etc)
                    searchTerm(parent.web)
                    return
                try:
                    parent = parent.parent()
                except (TypeError, AttributeError):
                    parent = None

        # Fallback to main webview (Reviewer)
        searchTerm(mw.web)  # ty:ignore[unresolved-attribute]

    def trigger_search_col():
        logger.debug("Action triggered: Search Collection")
        from ..ui.main_window import searchCol

        focused_widget = mw.app.focusWidget()  # ty:ignore[unresolved-attribute]

        if focused_widget:
            parent = focused_widget
            while parent:
                if hasattr(parent, "editor") and parent.editor:
                    searchCol(parent.editor.web)  # ty:ignore[unresolved-attribute]
                    return
                if hasattr(parent, "web") and parent.web:
                    searchCol(parent.web)
                    return
                try:
                    parent = parent.parent()
                except (TypeError, AttributeError):
                    parent = None

        searchCol(mw.web)  # ty:ignore[unresolved-attribute]

    # Use a more stable location for the menu to avoid issues with standard shortcuts
    if not hasattr(mw, "DictMainMenu"):
        logger.debug("Creating new DictMainMenu")
        mw.DictMainMenu = QMenu("Anki Dictionary", mw)  # ty:ignore[invalid-assignment]
        # Insert before Help menu
        mw.form.menubar.insertMenu(mw.form.menuHelp.menuAction(), mw.DictMainMenu)  # ty:ignore[unresolved-attribute]
    else:
        logger.debug("Updating existing DictMainMenu")
        mw.DictMainMenu.clear()  # ty:ignore[unresolved-attribute]

    # Dictionary Settings Action
    setting_action = QAction("Settings...", mw)
    setting_action.triggered.connect(trigger_open_settings)
    mw.DictMainMenu.addAction(setting_action)  # ty:ignore[unresolved-attribute]

    mw.DictMainMenu.addSeparator()  # ty:ignore[unresolved-attribute]

    # Open Dictionary Action with Shortcut
    open_action = QAction("Open Dictionary", mw)
    open_action.setShortcut(QKeySequence("Ctrl+W"))
    # Ensure the shortcut works throughout the application
    open_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
    open_action.triggered.connect(lambda: trigger_dictionary_init())
    mw.DictMainMenu.addAction(open_action)  # ty:ignore[unresolved-attribute]

    # Store actions on mw to prevent garbage collection
    # Also set legacy openMiDict attribute for toggle functionality in main_window.py
    mw.openMiDict = open_action  # ty:ignore[invalid-assignment]
    mw.dict_actions = {"settings": setting_action, "open": open_action}  # ty:ignore[invalid-assignment]

    # Search Actions
    search_term_action = QAction("Search Selected Term", mw)
    search_term_action.setShortcut(QKeySequence("Ctrl+S"))
    search_term_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
    search_term_action.triggered.connect(trigger_search_term)
    mw.DictMainMenu.addAction(search_term_action)  # ty:ignore[unresolved-attribute]
    mw.dict_actions["search_term"] = search_term_action  # ty:ignore[unresolved-attribute]

    search_col_action = QAction("Search in Browser", mw)
    search_col_action.setShortcut(QKeySequence("Ctrl+Shift+B"))
    search_col_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
    search_col_action.triggered.connect(trigger_search_col)
    mw.DictMainMenu.addAction(search_col_action)  # ty:ignore[unresolved-attribute]
    mw.dict_actions["search_col"] = search_col_action  # ty:ignore[unresolved-attribute]

    logger.debug("Menu setup completed with shortcuts: Ctrl+W, Ctrl+S, Ctrl+Shift+B")
