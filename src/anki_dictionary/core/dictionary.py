from __future__ import annotations

import json
import os
import re
from os.path import dirname, exists, join

from anki.utils import is_mac
from aqt.qt import (
    QComboBox,
    QHBoxLayout,
    QIcon,
    QImage,
    QKeySequence,
    QLabel,
    QLineEdit,
    QPalette,
    QPushButton,
    QShortcut,
    QSize,
    Qt,
    QVBoxLayout,
    QWidget,
    pyqtSignal,
)
from aqt.utils import (
    ensureWidgetInScreenBoundaries,
)
from aqt.webview import AnkiWebView
from PyQt6.QtCore import QThreadPool, QTimer, QUrl

from ..utils.history import HistoryBrowser, HistoryModel
from ..utils.logger import get_logger
from .card_handler import CardCreationHandler
from .search.pipeline import SearchPipeline

logger = get_logger(__name__.split(".")[-1])

# Long enough for compounds and phrases, short enough to ignore pasted text.
MAX_TERM_LENGTH = 100

import codecs
import datetime

from PyQt6.QtSvgWidgets import QSvgWidget

from ..ui import theme_controller
from ..ui.settings.settings_gui import SettingsGui
from ..ui.themes import ThemeManager


class MIDict(AnkiWebView):
    def __init__(self, dictInt, db, path, terms=False):
        AnkiWebView.__init__(self)
        self.page().profile().setHttpUserAgent(  # ty:ignore[unresolved-attribute]
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_9_3) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/35.0.1916.47 Safari/537.36"
        )
        self.terms = terms
        self.dictInt = dictInt
        self.config = self.dictInt.getConfig()
        self.maxW = self.config.get("maxWidth", 1500)
        self.maxH = self.config.get("maxHeight", 400)
        self.onBridgeCmd = self.handleDictAction
        self.db = db
        self.sType = False
        self.radioCount = 0
        self.homeDir = path
        self.addonPath = path
        self.addon_root = dirname(dirname(dirname(dirname(__file__))))
        self.temp_dir = join(self.addon_root, "temp")
        os.makedirs(self.temp_dir, exist_ok=True)
        self.deinflect = True
        self.addWindow = False
        self.currentEditor = False
        self.reviewer = False
        self.threadpool = QThreadPool()
        self.customFontsLoaded = []

        page = self.page()
        if page is not None:
            page.loadFinished.connect(
                lambda ok: logger.debug(
                    "page loadFinished ok=%s url=%s", ok, page.url().toString()
                )
            )

        self.search_pipeline = SearchPipeline(self)
        self.card_handler = CardCreationHandler(self)

        self.termHeaders = self.search_pipeline.formatTermHeaders(
            self.db.getTermHeaders() or {}
        )
        self.conjugations = self.search_pipeline.loadConjugations()

    def loadHTMLURL(self, html, url):
        """Load the dictionary shell into the webview.

        This goes through ``AnkiWebView.setHtml``, which serves the page from
        Anki's local media server, rather than ``page().setHtml()``. Anki
        stopped using ``QWebEnginePage.setHtml`` itself because it loads the
        content as a ``data:`` URL, which caps the page at 2MB and is on its
        way out of QtWebEngine. Serving over ``http://127.0.0.1`` also gives
        the page a real origin, which is what lets it pull resources such as
        custom fonts from ``/_addons/`` (see ``SearchPipeline._inject_font``).

        ``url`` is unused: both shells (the built Svelte bundle and the
        legacy template) are fully self-contained after inlining, so they
        need no base URL for relative resources.
        """
        del url  # kept for call-site compatibility; see docstring
        self.setHtml(html)
        self._logBridgeDiagnostics()

    def _logBridgeDiagnostics(self) -> None:
        """Warn if the JS -> Python bridge did not come up after a page load.

        Anki injects ``window.pycmd`` through a QWebChannel handshake started
        by a profile-level user script, which reads the transport off the
        ``qt`` object QtWebEngine injects. Anything the page defines as a
        global named ``qt`` shadows it, the handshake never completes, and
        ``pycmd`` stays undefined — a silent failure in which the UI renders
        and still receives results (``eval`` does not use the channel) while
        every button, menu entry and search silently does nothing. This
        turns that into a log line.

        It deliberately uses ``page().runJavaScript`` rather than
        ``AnkiWebView.evalWithCallback``: the latter queues behind
        ``_domDone``, which the page can only report over the very bridge
        being checked, so a broken bridge would silence the check.
        """
        probe = (
            "JSON.stringify({"
            "pycmd: typeof window.pycmd,"
            "transport: typeof (window.qt && window.qt.webChannelTransport),"
            "readyState: document.readyState"
            "})"
        )

        def report(value):
            if isinstance(value, str) and '"pycmd":"function"' in value:
                logger.debug("bridge ready: %s", value)
            else:
                logger.warning(
                    "JS -> Python bridge is not available (%s); the web UI's "
                    "buttons and search box cannot reach Python",
                    value,
                )

        def run():
            page = self.page()
            if page is None:
                return
            try:
                page.runJavaScript(probe, report)
            except Exception:
                logger.exception("Could not check the JS -> Python bridge")

        QTimer.singleShot(3000, run)

    def setSType(self, sType):
        self.sType = sType

    def addNewTab(self, term, selectedGroup):
        return self.search_pipeline.addNewTab(term, selectedGroup)

    def maybeSearchTerms(self, terms: str) -> None:
        if self.terms:
            for t in self.terms:  # ty:ignore[not-iterable]
                self.dictInt.initSearch(t, source="extension")
            self.terms = False

    def handleDictAction(self, dAct):
        """Entry point for every JS -> Python bridge command.

        Handler failures are logged rather than propagated: an exception
        raised inside a Qt slot escapes into C++, where it is easy to lose,
        and one broken command should not take the rest of the header with it.
        """
        # Logging every command makes a dead bridge (nothing arriving at all)
        # distinguishable from a handler that arrives and then fails.
        logger.debug("bridge cmd: %s", dAct[:200])
        try:
            self._dispatchDictAction(dAct)
        except Exception:
            logger.exception("Bridge command failed: %s", dAct[:200])

    def _dispatchDictAction(self, dAct):
        if dAct.startswith("AnkiDictionaryLoaded"):
            self.maybeSearchTerms(dAct)
        elif dAct.startswith("updateTerm:"):
            term = dAct[11:]
            self.dictInt.search.setText(term)
        elif dAct.startswith("saveFS:"):
            f1, f2 = dAct[7:].split(":")
            self.dictInt.writeConfig("fontSizes", [int(f1), int(f2)])
        elif dAct.startswith("openSettings"):
            tab = dAct[len("openSettings") :].lstrip(":").strip() or None
            self.dictInt.openDictionarySettings(tab)
        elif dAct.startswith("saveSidebarWidth:"):
            width = max(int(dAct[17:]), 20)
            self.dictInt.writeConfig("sidebarWidth", width)
        elif dAct.startswith("fieldsSetting:"):
            fields = json.loads(dAct[14:])
            logger.debug(f"Received fieldsSetting command: {fields}")
            if fields["dictName"] == "Images":
                self.dictInt.writeConfig("ImageFields", fields["fields"])
            elif fields["dictName"] == "LLM":
                self.dictInt.writeConfig("LLMFields", fields["fields"])
            elif fields["dictName"] == "Forvo":
                self.dictInt.writeConfig("ForvoFields", fields["fields"])
            else:
                self.dictInt.updateFieldsSetting(fields["dictName"], fields["fields"])
        elif dAct.startswith("overwriteSetting:"):
            addType = json.loads(dAct[17:])
            if addType["name"] == "Images":
                self.dictInt.writeConfig("ImageAddType", addType["type"])
            elif addType["name"] == "LLM":
                self.dictInt.writeConfig("LLMAddType", addType["type"])
            elif addType["name"] == "Forvo":
                self.dictInt.writeConfig("ForvoAddType", addType["type"])
            else:
                self.dictInt.updateAddType(addType["name"], addType["type"])
        elif dAct.startswith("clipped:"):
            text = dAct[8:]
            # Do not let the clipboard monitor turn the addon's own copy
            # action into a search.
            self.dictInt.mw.__dict__["_anki_dict_suppress_clipboard"] = True
            self.dictInt.mw.app.clipboard().setText(text.replace("<br>", "\n"))
        elif dAct.startswith("clipped_images:"):
            urls_json = dAct[15:]
            self.card_handler.copyImagesToClipboard(urls_json)
        elif dAct.startswith("sendToField:"):
            name, text = dAct[12:].split("\u25f3\u25f4")
            self.card_handler.sendToField(name, text)
        elif dAct.startswith("sendAudioToField:"):
            urls = dAct[17:]
            self.card_handler.sendAudioToField(urls)
        elif dAct.startswith("sendImgToField:"):
            urls = dAct[15:]
            self.card_handler.sendImgToField(urls)
        elif dAct.startswith("playAudio:"):
            url = dAct[10:]
            self.card_handler.playAudio(url)
        elif dAct.startswith("addDef:"):
            dictName, word, text = dAct[7:].split("\u25f3\u25f4")
            self.card_handler.addDefToExportWindow(dictName, word, text)
        elif dAct.startswith("audioExport:"):
            word, urls = dAct[12:].split("\u25f3\u25f4")
            self.card_handler.addAudioToExportWindow(word, urls)
        elif dAct.startswith("imgExport:"):
            word, urls = dAct[10:].split("\u25f3\u25f4")
            self.card_handler.addImgsToExportWindow(word, json.loads(urls))
        elif dAct.startswith("load_more_images:"):
            search_term = dAct[17:]
            self.search_pipeline.loadMoreImages(search_term)
        elif dAct.startswith("getMoreImages::"):
            search_term = dAct[15:]
            self.search_pipeline.loadMoreImages(search_term)
        elif dAct.startswith("searchTerm:"):
            # In-web search box (Svelte chrome) -> same path as the Qt field.
            self.dictInt.initSearch(dAct[len("searchTerm:") :])
        elif dAct.startswith("getSearchHistory:"):
            self.dictInt.pushSearchHistory()
        elif dAct.startswith("deleteSearchHistory:"):
            # U3: the sidebar's per-entry prune button removed one history row.
            term = dAct[len("deleteSearchHistory:") :]
            self.dictInt.deleteHistoryEntry(term)
        elif dAct.startswith("getGroups:"):
            self.dictInt.pushGroups()
        elif dAct.startswith("setGroup:"):
            name = dAct[len("setGroup:") :]
            self.dictInt.setDictGroup(name)
        elif dAct.startswith("getSearchModes:"):
            self.dictInt.pushSearchModes()
        elif dAct.startswith("setSearchMode:"):
            name = dAct[len("setSearchMode:") :]
            self.dictInt.setSearchMode(name)
        elif dAct.startswith("getHeaderState:"):
            # Unified web header: one call returns groups + modes + toggles.
            self.dictInt.pushHeaderState()
        elif dAct.startswith("setDeinflect:"):
            raw = dAct[len("setDeinflect:") :].strip()
            self.dictInt.setDeinflect(raw.lower() in ("true", "1", "yes"))
        elif dAct.startswith("setTabMode:"):
            raw = dAct[len("setTabMode:") :].strip()
            # Accepts "single"/"multi"/"true"/"false"/"onetab"/"tabs".
            single = raw.lower() in ("single", "true", "1", "onetab", "yes")
            self.dictInt.setTabMode(single)
        elif dAct.startswith("openHistory"):
            self.dictInt.openHistory()
        elif dAct.startswith("openTheme"):
            self.dictInt.setTheme()
        elif dAct.startswith("setClipboardPaused:"):
            # U2: one-click pause/resume of clipboard-monitored searches.
            raw = dAct[len("setClipboardPaused:") :].strip()
            paused = raw.lower() in ("true", "1", "yes")
            self.dictInt.setClipboardPaused(paused)
        elif dAct.startswith("requestSearchStatus:"):
            # Chrome requests the current search source + pause state on mount
            # (mirrors how getSearchHistory / getGroups are fetched on demand).
            self.dictInt.pushSearchStatus()
        elif dAct.startswith("saveSession:"):
            # A5: the web shell reported its open-tab terms; persist them so the
            # session can be restored when the dictionary reopens.
            try:
                terms = json.loads(dAct[len("saveSession:") :])
                if isinstance(terms, list):
                    self.dictInt.saveSession(terms)
            except Exception:
                logger.debug("Could not parse session terms")

    def setCurrentEditor(self, editor, target=""):
        if editor != self.currentEditor:
            self.currentEditor = editor
            self.reviewer = False
            self.dictInt.currentTarget.setText(target)
            self.dictInt.pushHeaderState()

    def setReviewer(self, reviewer):
        self.reviewer = reviewer
        self.currentEditor = False
        self.dictInt.currentTarget.setText("Reviewer")
        self.dictInt.pushHeaderState()

    def checkEditorClose(self, editor):
        if self.currentEditor == editor:
            self.closeEditor()

    def closeEditor(self):
        self.reviewer = False
        self.currentEditor = False
        self.dictInt.currentTarget.setText("")
        self.dictInt.pushHeaderState()


class HoverButton(QPushButton):
    mouseHover = pyqtSignal(bool)
    mouseOut = pyqtSignal(bool)

    def __init__(self, parent=None):
        QPushButton.__init__(self, parent)
        self.setMouseTracking(True)

    def enterEvent(self, event):
        self.mouseHover.emit(True)

    def leaveEvent(self, event):  # ty:ignore[invalid-method-override]
        self.mouseHover.emit(False)
        self.mouseOut.emit(True)


# Refactor imageResizer to use QImage for better portability
def imageResizer(img_path):
    """
    Resizes an image at img_path to fit within 300x300 using QImage.
    Returns True if success, False otherwise.
    Note: In this addon, resizing is usually done during download.
    """
    try:
        image = QImage(img_path)
        if image.isNull():
            return False

        max_size = 300
        if image.width() > max_size or image.height() > max_size:
            image = image.scaled(
                QSize(max_size, max_size),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            return image.save(img_path)
        return True
    except Exception as e:
        logger.error(f"Error resizing image: {e}")
        return False


class DictInterface(QWidget):
    def __init__(self, dictdb, mw, path, welcome, parent=None, terms=False):
        super().__init__()
        self.db = dictdb
        self.verticalBar = False
        self.addonPath = path
        self.welcome = welcome
        self.setAutoFillBackground(True)
        self.mw = mw
        self.parent = parent  # ty:ignore[invalid-assignment]
        self.iconpath = join(path, "assets", "icons")

        self.active_theme_file = join(
            self.addonPath, "user_files/themes", "active.json"
        )
        self.theme_manager = ThemeManager(self.addonPath)

        self.startUp(terms)
        self.setHotkeys()
        self.threadpool = QThreadPool()  # Initialize QThreadPool
        ensureWidgetInScreenBoundaries(self)

    def refresh_application_theme(self, reload_html=True):
        self.theme_manager._load_active_theme()
        self.setStyleSheet(self.theme_manager.get_qt_styles())
        theme_controller.apply_child_widget_styles(self, self.theme_manager)
        self.setAllIcons()
        icon_name = theme_controller.get_window_icon_name(self.theme_manager)
        self.setWindowIcon(QIcon(join(self.iconpath, icon_name)))
        if reload_html:
            html, url = self.getHTMLURL(False)
            self.dict.loadHTMLURL(html, url)
        if hasattr(self, "historyBrowser") and self.historyBrowser:
            self.historyBrowser.setColors()
        if getattr(getattr(self, "dict", None), "addWindow", None):
            self.dict.addWindow.setColors()  # ty:ignore[unresolved-attribute]

    def getPalette(self, color):
        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Window, color)
        return pal

    def setHotkeys(self):
        """Set up keyboard shortcuts for the dictionary window."""
        self.hotkeyEsc = QShortcut(QKeySequence("Esc"), self)
        self.hotkeyEsc.activated.connect(self.hide)

    def getFontColor(self, color):
        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Base, color)
        return pal

    def getStretchLay(self):
        stretch = QHBoxLayout()
        stretch.setContentsMargins(0, 0, 0, 0)
        stretch.addStretch()
        return stretch

    def setAlwaysOnTop(self):
        if self.alwaysOnTop:
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            self.show()
        else:
            self.setWindowFlags(
                self.windowFlags() & ~Qt.WindowType.WindowStaysOnTopHint
            )
            self.show()

    def reloadConfig(self, config):
        self.config = config
        self.dict.config = config

    def startUp(self, terms):
        terms = self.refineToValidSearchTerms(terms)
        willSearch = False
        if terms is not False:
            willSearch = True
        self.config = self.getConfig()
        self.allGroups = self.getAllGroups()
        self.defaultGroups = self._with_forvo(self.db.getDefaultGroups())
        self.userGroups = self.getUserGroups()
        self.searchOptions = [
            "Forward",
            "Backward",
            "Exact",
            "Anywhere",
            "Definition",
            "Pronunciation",
        ]
        self.setWindowTitle("Anki Dictionary")
        self.dictGroups = self.setupDictGroups()
        # self.nightModeToggler = self.setupNightModeToggle()
        self.themeSettings = self.setupThemes()
        # self.setSvg(self.nightModeToggler, 'theme')
        self.dict = MIDict(self, self.db, self.addonPath, terms)
        self.conjToggler = self.setupConjugationMode()
        self.minusB = self.setupMinus()
        self.plusB = self.setupPlus()
        self.tabB = self.setupTabMode()
        self.histB = self.setupOpenHistory()
        self.setB = self.setupOpenSettings()
        self.searchButton = self.setupSearchButton()
        self.insertHTMLJS = self.getInsertHTMLJS()
        self.search = self.setupSearch()
        self.sType = self.setupSearchType()
        self.openSB = self.setupOpenSB()
        self.openSB.opened = False
        self.currentTarget = QLabel("")
        self.targetLabel = QLabel(" Target:")
        self.stretch1 = self.getStretchLay()
        self.stretch2 = self.getStretchLay()
        self.layoutH2 = QHBoxLayout()
        self.mainHLay = QHBoxLayout()
        self.mainLayout = self.setupView()
        self.dict.setSType(self.sType)
        self.setLayout(self.mainLayout)
        self.resize(800, 600)
        self.setMinimumSize(350, 350)
        self.sbOpened = False
        self.historyModel = HistoryModel(self.getHistory(), self)
        self.historyBrowser = HistoryBrowser(self.historyModel, self)
        icon_name = theme_controller.get_window_icon_name(self.theme_manager)
        self.setWindowIcon(QIcon(join(self.iconpath, icon_name)))
        self.readyToSearch = False
        self.restoreSizePos()
        self.initTooltips()
        self.show()
        self.dict.setFocus()
        self.refresh_application_theme()
        self.search_source = "manual"
        html, url = self.getHTMLURL(willSearch)
        self.dict.loadHTMLURL(html, url)
        self.alwaysOnTop = self.config["dictAlwaysOnTop"]
        self.maybeSetToAlwaysOnTop()

    def maybeSetToAlwaysOnTop(self):
        if self.alwaysOnTop:
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            self.show()

    def initTooltips(self):
        if self.config["tooltips"]:
            self.dictGroups.setToolTip("Select the dictionary group.")
            self.sType.setToolTip(
                "Select the search type (e.g., Forward, Backward, Exact, Definition, etc.).\n"
                "Hover over individual options in the list for more details."
            )
            self.openSB.setToolTip("Open/Close the definition sidebar.")
            self.minusB.setToolTip("Decrease the dictionary's font size.")
            self.plusB.setToolTip("Increase the dictionary's font size.")
            self.tabB.setToolTip("Switch between single and multi-tab modes.")
            self.histB.setToolTip("Open the history viewer.")
            self.conjToggler.setToolTip("Turn deinflection mode on/off.")
            # self.nightModeToggler.setToolTip('Enable/Disable night-mode.')
            self.setB.setToolTip("Open the dictionary settings.")

    def restoreSizePos(self):
        sizePos = self.config["dictSizePos"]
        if sizePos:
            self.resize(sizePos[2], sizePos[3])
            self.move(sizePos[0], sizePos[1])
        #     self.resize(800, 600)
        #     self.move(100, 100)

    def refineToValidSearchTerms(self, terms):
        if terms:
            validTerms = []
            for term in terms:
                term = term.strip()
                term = self.cleanTermBrackets(term)
                if term != "":
                    validTerms.append(term)
            if len(validTerms) > 0:
                return validTerms
        return False

    def _get_font_sizes(self) -> tuple[int, int]:
        font_sizes = self.config.get("fontSizes", [12, 22])
        fefs = font_sizes[0] if len(font_sizes) > 0 else 12
        dbfs = font_sizes[1] if len(font_sizes) > 1 else 22
        return int(fefs), int(dbfs)

    def _get_sidebar_width(self) -> int:
        """Saved sidebar width in px (0 = unset, keep the CSS default)."""
        return max(int(self.config.get("sidebarWidth", 0) or 0), 0)

    def _svelte_dictionary_path(self) -> str | None:
        """Locate the built Svelte UI bundle.

        In a source checkout it lives at ``web/dist/dictionary.html``; in a
        packaged addon it is copied to ``assets/web/dictionary.html`` by
        ``build.py``. Returns ``None`` when the web UI has not been built so
        callers can fall back to the legacy static assets.
        """
        candidates = (
            join(self.addonPath, "web", "dist", "dictionary.html"),
            join(self.addonPath, "assets", "web", "dictionary.html"),
        )
        for candidate in candidates:
            if exists(candidate):
                return candidate
        return None

    def getHTMLURL(self, _willSearch):
        active_theme_dict = theme_controller.get_theme_dict(self.theme_manager)
        qss = theme_controller.generate_qt_stylesheet(active_theme_dict)
        self.setStyleSheet(qss)
        custom_theme_css = theme_controller.generate_html_css(active_theme_dict)
        fefs, dbfs = self._get_font_sizes()
        sidebar_width = self._get_sidebar_width()

        svelte_path = self._svelte_dictionary_path()
        if svelte_path:
            html, url = self._get_html_url_svelte(
                svelte_path, custom_theme_css, fefs, dbfs, sidebar_width
            )
        else:
            html, url = self._get_html_url_legacy(
                custom_theme_css, fefs, dbfs, sidebar_width
            )
        return html, url

    def _get_html_url_svelte(
        self,
        html_path: str,
        custom_theme_css: str,
        fefs: int,
        dbfs: int,
        sidebar_width: int,
    ) -> tuple[str, QUrl]:
        """Load the Svelte-built shell and apply the Python-side injections.

        The Svelte ``index.html`` keeps the same placeholder hooks as the
        legacy template (``customThemeCss``, ``welcomeBackground`` and a
        ``FONT_SIZES`` marker) so the UI is configured identically.
        """
        with open(html_path, encoding="utf-8") as fh:
            html = fh.read()

        # Font sizes + saved sidebar width: the Svelte app reads
        # window.fefs / window.dbfs / window.sidebarWidth. window.isMac is
        # the authoritative platform flag (the webview UA is spoofed to macOS,
        # so the UI must not sniff navigator.userAgent for ⌘ vs Ctrl).
        is_mac_platform = bool(is_mac() if callable(is_mac) else is_mac)
        export_html = "true" if self.config.get("exportHeaderHtml", False) else "false"
        font_size_init = (
            f"<script>window.fefs = {fefs}; window.dbfs = {dbfs};"
            f" window.sidebarWidth = {sidebar_width};"
            f" window.isMac = {'true' if is_mac_platform else 'false'};"
            f" window.exportHeaderHtml = {export_html};</script>"
        )
        html = html.replace("<!-- FONT_SIZES -->", font_size_init)

        # Theme CSS.
        html = html.replace('<style id="customThemeCss"></style>', custom_theme_css)

        # Welcome screen content.
        if self.welcome and self.welcome.strip():
            html = html.replace(
                '<div id="welcomeBackground"></div>',
                f'<div id="welcomeBackground">{self.welcome}</div>',
            )

        # Welcome visibility is fully reactive in the Svelte shell; nothing
        # else needs to be injected.
        self.svelte_shell = True
        return html, QUrl.fromLocalFile(html_path)

    def _get_html_url_legacy(
        self, custom_theme_css: str, fefs: int, dbfs: int, sidebar_width: int
    ) -> tuple[str, QUrl]:
        html_path = join(self.addonPath, "assets", "templates", "dictionary.html")
        js_path = join(self.addonPath, "assets", "scripts", "dictionary.js")

        with open(js_path, encoding="utf-8") as js_file:
            js_content = js_file.read()

        with open(html_path, encoding="utf-8") as fh:
            html = fh.read()
            is_mac_platform = bool(is_mac() if callable(is_mac) else is_mac)
            export_html = (
                "true" if self.config.get("exportHeaderHtml", False) else "false"
            )
            font_size_init = (
                f"<script>var fefs = {fefs}, dbfs = {dbfs},"
                f" sidebarWidth = {sidebar_width},"
                f" exportHeaderHtml = {export_html};"
                f" window.isMac = {'true' if is_mac_platform else 'false'};</script>"
            )
            html = html.replace(
                '<script src="../scripts/dictionary.js"></script>',
                f"{font_size_init}<script>{js_content}</script>",
            )
            html = html.replace('<style id="customThemeCss"></style>', custom_theme_css)
            if self.welcome and self.welcome.strip():
                html = html.replace(
                    '<div id="welcomeBackground"></div>',
                    f'<div id="welcomeBackground">{self.welcome}</div>',
                )
            # Don't add a Welcome tab anymore, just show the background.
            html = html.replace(
                '<script id="initialValue"></script>',
                '<script id="initialValue">updateWelcomeVisibility();</script>',
            )
            url = QUrl.fromLocalFile(html_path)
        self.svelte_shell = False
        return html, url

    def getAllGroups(self):
        allGroups = {}
        dicts = self.db.getAllDictsWithLang()
        dicts.append({"dict": "Images", "lang": ""})
        if self.config.get("llm_enabled", False):
            dicts.append({"dict": "LLM", "lang": ""})
        if self.config.get("forvo_enabled", True):
            dicts.append({"dict": "Forvo", "lang": ""})
        allGroups["dictionaries"] = dicts
        allGroups["customFont"] = False
        allGroups["font"] = False
        return allGroups

    def _with_forvo(self, groups: dict[str, dict]) -> dict[str, dict]:
        """Add Forvo to each language's default group when enabled."""
        if not self.config.get("forvo_enabled", True):
            return groups
        for lang, group in groups.items():
            dicts = group.setdefault("dictionaries", [])
            if not any(d.get("dict") == "Forvo" for d in dicts):
                dicts.append({"dict": "Forvo", "lang": lang})
        return groups

    def getInsertHTMLJS(self):
        insertHTML = join(self.addonPath, "assets", "scripts", "insertHTML.js")
        with open(insertHTML, encoding="utf-8") as insertHTMLFile:
            return insertHTMLFile.read()

    def focusWindow(self):
        self.show()
        if self.windowState() == Qt.WindowState.WindowMinimized:
            self.setWindowState(Qt.WindowState.WindowNoState)
        self.setFocus()
        self.activateWindow()

    def closeEvent(self, event):  # ty:ignore[invalid-method-override]
        self.hide()

    def hideEvent(self, event):  # ty:ignore[invalid-method-override]
        self.saveSizeAndPos()
        from ..utils.shortcuts import format_menu_shortcut

        mac = bool(is_mac() if callable(is_mac) else is_mac)
        shortcut = format_menu_shortcut("W", mac)
        self.mw.openMiDict.setText("Open Dictionary " + shortcut)
        event.accept()

    def resetConfiguration(self, terms=False):
        if not isinstance(terms, (list, tuple)):
            terms = False

        if terms:
            terms = self.refineToValidSearchTerms(terms)

        willSearch = False
        if terms is not False:
            willSearch = True
        self.search.setText("")
        self.config = self.getConfig()
        self.allGroups = self.getAllGroups()
        self.defaultGroups = self._with_forvo(self.db.getDefaultGroups())
        self.userGroups = self.getUserGroups()

        # Refresh the hidden state holders (no Qt toolbar anymore — the
        # unified web header reads these via pushHeaderState).
        if hasattr(self, "dictGroups"):
            self.dictGroups.blockSignals(True)
            newDictGroupsCombo = self.setupDictGroups()
            newDictGroupsCombo.setParent(self)
            newDictGroupsCombo.hide()
            self.dictGroups.deleteLater()
            self.dictGroups = newDictGroupsCombo
        else:
            self.dictGroups = self.setupDictGroups()
            self.dictGroups.setParent(self)
            self.dictGroups.hide()

        # Update search type combo box (to reflect any language-specific search options if they were added)
        if hasattr(self, "sType"):
            self.sType.blockSignals(True)
            newSType = self.setupSearchType()
            newSType.setParent(self)
            newSType.hide()
            self.sType.deleteLater()
            self.sType = newSType
        else:
            self.sType = self.setupSearchType()
            self.sType.setParent(self)
            self.sType.hide()

        previouslyOnTop = self.alwaysOnTop
        self.alwaysOnTop = self.config["dictAlwaysOnTop"]
        if previouslyOnTop != self.alwaysOnTop:
            self.setAlwaysOnTop()
        self.setAlwaysOnTop()

        if self.config["tooltips"]:
            self.dictGroups.setToolTip("Select the dictionary group.")

        self.resetDict(willSearch, terms)

    def resetDict(self, willSearch, terms):
        newDict = MIDict(self, self.db, self.addonPath, terms)
        newDict.setSType(self.sType)
        html, url = self.getHTMLURL(willSearch)
        newDict.loadHTMLURL(html, url)
        newDict.setSType(self.sType)
        if self.dict.addWindow and self.dict.addWindow.scrollArea.isVisible():  # ty:ignore[unresolved-attribute]
            self.dict.addWindow.saveSizeAndPos()  # ty:ignore[unresolved-attribute]
            self.dict.addWindow.scrollArea.close()  # ty:ignore[unresolved-attribute]
            self.dict.addWindow.scrollArea.deleteLater()  # ty:ignore[unresolved-attribute]
        self.currentTarget.setText("")
        self.dict.currentEditor = False
        self.dict.reviewer = False
        self.mainLayout.replaceWidget(self.dict, newDict)
        self.dict.close()
        self.dict.deleteLater()
        self.dict = newDict
        if self.config["deinflect"]:
            self.dict.deinflect = True
        else:
            self.dict.deinflect = False

    def saveSizeAndPos(self):
        pos = self.pos()
        x = pos.x()
        y = pos.y()
        size = self.size()
        width = size.width()
        height = size.height()
        posSize = [x, y, width, height]
        self.writeConfig("dictSizePos", posSize)

    def getUserGroups(self):
        groups = self.config.get("DictionaryGroups", {})
        userGroups = {}
        for name, group in groups.items():
            dicts = group.get("dictionaries", [])
            userGroups[name] = {}
            userGroups[name]["dictionaries"] = self.db.getUserGroups(dicts)
            userGroups[name]["customFont"] = group.get("customFont", False)
            userGroups[name]["font"] = group.get("font", False)
        return userGroups

    def getConfig(self):
        from anki_dictionary.utils.config import get_addon_config

        config = get_addon_config()
        # Ensure required keys exist with defaults
        if "DictionaryGroups" not in config:
            config["DictionaryGroups"] = {}
        if "currentGroup" not in config:
            config["currentGroup"] = "All"
        if "searchMode" not in config:
            config["searchMode"] = "Forward"
        return config

    def setupView(self):
        """Build the main layout.

        The header is unified in the web shell (Svelte ``Chrome``): the old
        Qt toolbar was removed because it duplicated the in-web search box
        and never showed up in the standalone web preview. The Qt combo
        boxes / line edit are kept as hidden state holders (search pipeline
        and history logic read them) so existing behaviour is unchanged.
        """
        layoutV = QVBoxLayout()

        # Keep the former toolbar widgets alive but hidden — they remain the
        # source of truth for group / search-mode / target state.
        for widget in [
            getattr(self, "dictGroups", None),
            getattr(self, "sType", None),
            getattr(self, "search", None),
            getattr(self, "searchButton", None),
            getattr(self, "openSB", None),
            getattr(self, "minusB", None),
            getattr(self, "plusB", None),
            getattr(self, "tabB", None),
            getattr(self, "histB", None),
            getattr(self, "conjToggler", None),
            getattr(self, "themeSettings", None),
            getattr(self, "setB", None),
            getattr(self, "currentTarget", None),
            getattr(self, "targetLabel", None),
        ]:
            if widget is not None:
                try:
                    widget.setParent(self)
                    widget.hide()
                except Exception:
                    # A legacy toolbar widget may already be deleted.
                    pass

        # Content Area (the unified web header lives inside the webview).
        layoutV.addWidget(self.dict)

        layoutV.setContentsMargins(0, 0, 0, 0)
        layoutV.setSpacing(0)

        return layoutV

    def resizeEvent(self, event):  # ty:ignore[invalid-method-override]
        # Simplified resize event
        event.accept()

    def setupSearchButton(self):
        searchB = SVGPushButton(36, 36)
        self.setSvg(searchB, "search")
        searchB.clicked.connect(self.initSearch)
        return searchB

    def setupOpenSB(self):
        openSB = SVGPushButton(36, 36)
        self.setSvg(openSB, "sidebaropen")
        openSB.clicked.connect(self.toggleSB)
        return openSB

    def toggleSB(self):
        if not self.openSB.opened:
            self.openSB.opened = True
            self.setSvg(self.openSB, "sidebarclose")
        else:
            self.openSB.opened = False
            self.setSvg(self.openSB, "sidebaropen")
        self.dict.eval("openSidebar()")

    def setupTabMode(self):
        TabMode = SVGPushButton(36, 36)
        if self.config["onetab"]:
            TabMode.singleTab = True  # ty:ignore[unresolved-attribute]
            icon = "onetab"
        else:
            TabMode.singleTab = False  # ty:ignore[unresolved-attribute]
            icon = "tabs"
        self.setSvg(TabMode, icon)
        TabMode.clicked.connect(self.toggleTabMode)
        return TabMode

    def toggleTabMode(self):
        try:
            if self.tabB.singleTab:
                self.tabB.singleTab = False
                self.setSvg(self.tabB, "tabs")
                self.writeConfig("onetab", False)
            else:
                self.tabB.singleTab = True
                self.setSvg(self.tabB, "onetab")
                self.writeConfig("onetab", True)
            self.pushHeaderState()

        except Exception as e:
            logger.error(f"Error in toggleTabMode: {e}")
            import traceback

            traceback.print_exc()

    def setupConjugationMode(self):
        conjugationMode = SVGPushButton(36, 36)
        if self.config["deinflect"]:
            self.dict.deinflect = True
            icon = "conjugation"
        else:
            self.dict.deinflect = False
            icon = "closedcube"
        self.setSvg(conjugationMode, icon)
        conjugationMode.clicked.connect(self.toggleConjugationMode)
        return conjugationMode

    def setupOpenHistory(self):
        history = SVGPushButton(36, 36)
        self.setSvg(history, "history")
        history.clicked.connect(self.openHistory)
        return history

    def openHistory(self):
        if not self.historyBrowser.isVisible():
            self.historyBrowser.show()

    def toggleConjugationMode(self):
        if not self.dict.deinflect:
            self.setSvg(self.conjToggler, "conjugation")
            self.dict.deinflect = True
            self.writeConfig("deinflect", True)

        else:
            self.setSvg(self.conjToggler, "closedcube")
            self.dict.deinflect = False
            self.writeConfig("deinflect", False)
        self.pushHeaderState()

    def setTheme(self):
        """Open the theme gallery (Appearance tab of the settings window).

        Themes used to be edited in a Qt colour-field dialog; the gallery in
        the Svelte settings UI previews every theme on a miniature of this
        window and repaints it live through the settings bridge, so the theme
        button opens that instead.
        """
        self.openDictionarySettings()
        settings_window = getattr(self.mw, "dictSettings", None)
        if settings_window is not None:
            settings_window.show_tab("appearance")

    def setSvg(self, widget, name):
        theme_color = theme_controller.load_color(self.theme_manager, "header_text")
        return widget.setSvg(join(self.iconpath, name + ".svg"), theme_color.name())

    def setAllIcons(self):
        self.setSvg(self.setB, "settings")
        self.setSvg(self.plusB, "plus")
        self.setSvg(self.minusB, "minus")
        self.setSvg(self.histB, "history")
        self.setSvg(self.searchButton, "search")
        self.setSvg(self.themeSettings, "themesettings")
        self.setSvg(self.tabB, self.getTabStatus())
        self.setSvg(self.openSB, self.getSBStatus())
        self.setSvg(self.conjToggler, self.getConjStatus())

    def getConjStatus(self):
        if self.dict.deinflect:
            return "conjugation"
        return "closedcube"

    def getSBStatus(self):
        if self.openSB.opened:
            return "sidebarclose"
        return "sidebaropen"

    def getTabStatus(self):
        if self.tabB.singleTab:
            return "onetab"
        return "tabs"

    def setupThemes(self):
        themeButton = SVGPushButton(36, 36)
        # nightToggle.day = self.config['day']
        # themeButton.applied.connect(self.refresh_application_theme)
        self.setSvg(themeButton, "themesettings")
        themeButton.clicked.connect(self.setTheme)
        return themeButton

    def setupOpenSettings(self):
        settings = SVGPushButton(36, 36)
        self.setSvg(settings, "settings")
        settings.clicked.connect(self.openDictionarySettings)
        return settings

    def openDictionarySettings(self, tab=None):
        # Qt's clicked signal passes a bool; only strings are tab names.
        if not isinstance(tab, str):
            tab = None
        if not self.mw.dictSettings:
            self.mw.dictSettings = SettingsGui(
                self.mw, self.addonPath, self.openDictionarySettings
            )
        self.mw.dictSettings.show()
        if tab:
            self.mw.dictSettings.show_tab(tab)
        if self.mw.dictSettings.windowState() == Qt.WindowState.WindowMinimized:
            # Window is minimised. Restore it.
            self.mw.dictSettings.setWindowState(Qt.WindowState.WindowNoState)
        self.mw.dictSettings.setFocus()
        self.mw.dictSettings.activateWindow()

    def setupPlus(self):
        plusB = SVGPushButton(36, 36)
        self.setSvg(plusB, "plus")
        plusB.clicked.connect(self.incFont)
        return plusB

    def setupMinus(self):
        minusB = SVGPushButton(36, 36)
        self.setSvg(minusB, "minus")
        minusB.clicked.connect(self.decFont)
        return minusB

    def decFont(self):
        self.dict.eval("scaleFont(false)")

    def incFont(self):
        self.dict.eval("scaleFont(true)")

    def alignCenter(self, dictGroups):
        for i in range(0, dictGroups.count()):
            dictGroups.model().item(i).setTextAlignment(Qt.AlignmentFlag.alignCenter)  # ty:ignore[unresolved-attribute]

    def setupDictGroups(self, dictGroups=False):
        if not dictGroups:
            dictGroups = QComboBox()
            dictGroups.setFixedHeight(30)
            dictGroups.setFixedWidth(80)
            dictGroups.setContentsMargins(0, 0, 0, 0)
        ug = sorted(list(self.userGroups.keys()))
        dictGroups.addItems(ug)
        dictGroups.addItem("──────")
        dictGroups.model().item(dictGroups.count() - 1).setEnabled(False)  # ty:ignore[unresolved-attribute]
        dictGroups.model().item(dictGroups.count() - 1).setTextAlignment(  # ty:ignore[unresolved-attribute]
            Qt.AlignmentFlag.AlignCenter
        )
        defaults = ["All", "Images"]
        if self.config.get("llm_enabled", False):
            defaults.append("LLM")
        if self.config.get("forvo_enabled", False):
            defaults.append("Forvo")
        dictGroups.addItems(defaults)
        dictGroups.addItem("──────")
        dictGroups.model().item(dictGroups.count() - 1).setEnabled(False)  # ty:ignore[unresolved-attribute]
        dictGroups.model().item(dictGroups.count() - 1).setTextAlignment(  # ty:ignore[unresolved-attribute]
            Qt.AlignmentFlag.AlignCenter
        )
        dg = sorted(list(self.defaultGroups.keys()))
        dictGroups.addItems(dg)
        current = self.config["currentGroup"]
        if current in dg or current in ug or current in defaults:
            dictGroups.setCurrentText(current)
        dictGroups.currentIndexChanged.connect(
            lambda: self.writeConfig("currentGroup", dictGroups.currentText())
        )
        return dictGroups

    def setupSearchType(self):
        searchTypes = QComboBox()
        searchTypes.addItems(self.searchOptions)

        # Add tooltips for each search option to help users understand how they work
        search_option_tooltips = {
            "Forward": "Find words starting with your search term.",
            "Backward": "Find words ending with your search term (matches words with at least one character before the term).",
            "Exact": "Find words that match your search term exactly.",
            "Anywhere": "Find words containing your search term anywhere in the headword.",
            "Definition": "Search for your term within the dictionary definitions.",
            "Pronunciation": "Find words with pronunciations starting with your search term.",
        }

        for i, option in enumerate(self.searchOptions):
            tooltip = search_option_tooltips.get(option, "")
            if tooltip:
                searchTypes.setItemData(i, tooltip, Qt.ItemDataRole.ToolTipRole)

        current = self.config["searchMode"]
        if current in self.searchOptions:
            searchTypes.setCurrentText(current)
        searchTypes.setFixedHeight(30)
        searchTypes.setFixedWidth(80)
        searchTypes.setContentsMargins(0, 0, 0, 0)
        searchTypes.currentIndexChanged.connect(
            lambda: self.writeConfig("searchMode", searchTypes.currentText())
        )
        return searchTypes

    def writeConfig(self, attribute, value):
        newConfig = self.getConfig()
        newConfig[attribute] = value
        # Use our safe config utility instead of direct addon manager call
        from anki_dictionary.utils.config import save_addon_config

        save_addon_config(newConfig)
        self.reloadConfig(newConfig)

    def getSelectedDictGroup(self):
        cur = self.dictGroups.currentText()
        if cur in self.userGroups:
            return self.userGroups[cur]
        if cur == "All":
            return self.allGroups
        if cur == "Images":
            return {
                "dictionaries": [{"dict": "Images", "lang": ""}],
                "customFont": False,
                "font": False,
            }
        if cur == "LLM":
            return {
                "dictionaries": [{"dict": "LLM", "lang": ""}],
                "customFont": False,
                "font": False,
            }
        if cur == "Forvo":
            return {
                "dictionaries": [{"dict": "Forvo", "lang": ""}],
                "customFont": False,
                "font": False,
            }

        if cur in self.defaultGroups:
            return self.defaultGroups[cur]
        return self.allGroups

    def ensureVisible(self):
        if not self.isVisible():
            self.show()
        if self.windowState() == Qt.WindowState.WindowMinimized:
            self.setWindowState(Qt.WindowState.WindowNoState)
        self.setFocus()
        self.activateWindow()

    def cleanTermBrackets(self, term):
        # Each pair is matched on its own, so "(to) run (fast)" keeps "run".
        cleaned = re.sub(r"\[[^\[\]]*\]|\([^()]*\)|《[^《》]*》|（[^（）]*）", "", term)
        cleaned = re.sub(r"[()\[\]《》（）]", "", cleaned)
        if not cleaned.strip():
            # The whole term was in brackets: search what is inside them.
            cleaned = re.sub(r"[()\[\]《》（）]", "", term)
        return re.sub(r"\s+", " ", cleaned).strip()[:MAX_TERM_LENGTH]

    def initSearch(self, term=False, source="manual"):
        self.ensureVisible()
        if term is False:
            term = self.search.text() if hasattr(self, "search") else ""
            term = term.strip()
        term = term.strip()
        term = self.cleanTermBrackets(term)
        if term == "":
            return

        self.setSearchSource(source)

        if self.config.get("auto_select_dict_group", True):
            from anki_dictionary.utils.script_detector import find_matching_group

            installed_langs = self.db.getCurrentDbLangs()
            language_defaults = self.config.get("language_defaults", {})
            match = find_matching_group(
                term,
                self.userGroups,
                self.defaultGroups,
                installed_langs=installed_langs,
                language_defaults=language_defaults,
            )
            if match is not None:
                idx = self.dictGroups.findText(match)
                if idx >= 0:
                    self.dictGroups.blockSignals(True)
                    self.dictGroups.setCurrentIndex(idx)
                    self.writeConfig("currentGroup", self.dictGroups.currentText())
                    self.dictGroups.blockSignals(False)

        selectedGroup = self.getSelectedDictGroup()
        if hasattr(self, "search"):
            try:
                self.search.setText(term.strip())
            except Exception:
                # The search box may be gone during teardown.
                pass
        self.addToHistory(term)
        self.dict.addNewTab(term, selectedGroup)
        self.pushHeaderState()
        self.pushSearchHistory()

    # ── search source + clipboard-monitor pause (U2) ─────────────────────

    def setSearchSource(self, source: str) -> None:
        """Record where the last search came from and reflect it in the web UI.

        ``source`` is one of ``"manual"`` (in-app field/browser text),
        ``"clipboard"`` (global hotkey / system clipboard), ``"browser"``
        (selected text in the Anki browser/editor) or ``"extension"`` (browser
        extension). Pushed to the Svelte chrome via ``setSearchSource``.
        """
        self.search_source = source
        if not getattr(self, "svelte_shell", False):
            return
        try:
            self.dict.eval(
                "setSearchSource(" + json.dumps(source, ensure_ascii=False) + ");"
            )
        except Exception:
            logger.exception("Failed to push search source to the web view")

    def setClipboardPaused(self, paused: bool) -> None:
        """Persist and apply the clipboard-monitor pause state."""
        self.writeConfig("clipboard_monitor_enabled", not paused)
        self.pushHeaderState()

    def clipboardPaused(self) -> bool:
        return not bool(self.config.get("clipboard_monitor_enabled", True))

    def pushSearchStatus(self) -> None:
        """Push the current search source + clipboard-pause state to the web UI."""
        if not getattr(self, "svelte_shell", False):
            return
        status = json.dumps(
            {
                "source": getattr(self, "search_source", "manual"),
                "clipboardPaused": self.clipboardPaused(),
            },
            ensure_ascii=False,
        )
        try:
            self.dict.eval("setSearchStatus(" + status + ");")
        except Exception:
            logger.exception("Failed to push search status to the web view")
        # The unified header reads the same payload via setHeaderState.
        self.pushHeaderState()

    # ── unified web header (single chrome, no Qt toolbar) ──────────────

    def _group_names(self) -> list[str]:
        """Selectable group names, skipping the disabled "──────" separators.

        ``QComboBox`` has no ``itemEnabled()``; enablement lives on the
        underlying model item (that is also how ``setupDictGroups`` disables
        the separator rows).
        """
        combo = self.dictGroups
        model = combo.model()
        names = []
        for i in range(combo.count()):
            item = model.item(i) if hasattr(model, "item") else None
            if item is not None and not item.isEnabled():
                continue
            names.append(combo.itemText(i))
        return names

    def getHeaderState(self) -> dict:
        """Full header state for the unified in-web chrome.

        The Qt toolbar was removed; the Svelte ``Chrome`` is the single
        header, so it needs groups + search modes + toggle states in one
        payload (also used for the standalone web preview fallback).
        """
        single_tab = bool(getattr(getattr(self, "tabB", None), "singleTab", True))
        if "onetab" in self.config:
            # Config is authoritative across restarts; the button mirrors it.
            single_tab = bool(self.config.get("onetab", single_tab))
        return {
            "groups": self._group_names(),
            "current": self.dictGroups.currentText(),
            "searchModes": list(getattr(self, "searchOptions", [])),
            "searchMode": self.sType.currentText()
            if hasattr(self, "sType")
            else self.config.get("searchMode", "Forward"),
            "deinflect": bool(getattr(getattr(self, "dict", None), "deinflect", False)),
            "singleTab": single_tab,
            "source": getattr(self, "search_source", "manual"),
            "clipboardPaused": self.clipboardPaused(),
            "target": self.currentTarget.text()
            if hasattr(self, "currentTarget")
            else "",
            "showTarget": bool(self.config.get("showTarget", False)),
            "exportHeaderHtml": bool(self.config.get("exportHeaderHtml", False)),
        }

    def pushGroups(self) -> None:
        if not getattr(self, "svelte_shell", False):
            return
        try:
            self.dict.eval(
                "setGroups("
                + json.dumps(
                    {
                        "groups": self._group_names(),
                        "current": self.dictGroups.currentText(),
                    },
                    ensure_ascii=False,
                )
                + ");"
            )
        except Exception:
            logger.exception("Failed to push groups to the web view")

    def pushSearchModes(self) -> None:
        if not getattr(self, "svelte_shell", False):
            return
        try:
            self.dict.eval(
                "setSearchModes("
                + json.dumps(
                    {
                        "modes": list(getattr(self, "searchOptions", [])),
                        "current": self.sType.currentText(),
                    },
                    ensure_ascii=False,
                )
                + ");"
            )
        except Exception:
            logger.exception("Failed to push search modes to the web view")

    def pushHeaderState(self) -> None:
        """Push the unified header state (groups, modes, toggles) to the web UI."""
        if not getattr(self, "svelte_shell", False):
            return
        try:
            self.dict.eval(
                "setHeaderState("
                + json.dumps(self.getHeaderState(), ensure_ascii=False)
                + ");"
            )
        except Exception:
            logger.exception("Failed to push header state to the web view")
        # Keep the legacy per-slice callbacks in sync for older bundles.
        try:
            self.dict.eval(
                "setGroups("
                + json.dumps(
                    {
                        "groups": self._group_names(),
                        "current": self.dictGroups.currentText(),
                    },
                    ensure_ascii=False,
                )
                + ");"
            )
        except Exception:
            # The web view may not have finished loading yet.
            pass

    def setDictGroup(self, name: str) -> None:
        combo = self.dictGroups
        idx = combo.findText(name, Qt.MatchFlag.MatchExactly)
        if idx >= 0:
            combo.setCurrentIndex(idx)
            self.pushHeaderState()

    def setSearchMode(self, name: str) -> None:
        combo = self.sType
        idx = combo.findText(name, Qt.MatchFlag.MatchExactly)
        if idx >= 0:
            combo.setCurrentIndex(idx)
            self.pushHeaderState()

    def setDeinflect(self, enabled: bool) -> None:
        self.dict.deinflect = bool(enabled)
        self.writeConfig("deinflect", bool(enabled))
        self.pushHeaderState()

    def setTabMode(self, single: bool) -> None:
        single = bool(single)
        if hasattr(self, "tabB"):
            self.tabB.singleTab = single
        self.writeConfig("onetab", single)
        self.pushHeaderState()

    def addToHistory(self, term):
        date = str(datetime.date.today())
        self.historyModel.insertRows(term=term, date=date)
        self.saveHistory()

    def pruneHistory(self, limit: int = 200) -> None:
        """Trim the in-memory history to the most recent ``limit`` entries (A4).

        Called after writing history JSON so the file never grows unbounded
        (the live web chrome already slices its dropdown to 50; this caps the
        persisted model that backs it).
        """
        if len(self.historyModel.history) > limit:
            self.historyModel.removeRows(0, len(self.historyModel.history) - limit)

    def saveHistory(self):
        # A4: keep the persisted history from growing without bound.
        self.pruneHistory()
        path = join(self.mw.col.media.dir(), "_searchHistory.json")
        with codecs.open(path, "w", "utf-8") as outfile:  # ty:ignore[deprecated]
            json.dump(self.historyModel.history, outfile, ensure_ascii=False)
        return

    def getHistory(self):
        path = join(self.mw.col.media.dir(), "_searchHistory.json")
        try:
            if exists(path):
                with open(path, encoding="utf-8") as histFile:
                    return json.loads(histFile.read())
            else:
                # Create empty search history file if it doesn't exist
                empty_history = []
                with codecs.open(path, "w", "utf-8") as outfile:  # ty:ignore[deprecated]
                    json.dump(empty_history, outfile, ensure_ascii=False)
                return empty_history
        except Exception as e:
            logger.warning(f"Could not load search history: {e}")
            return []

    def pushSearchHistory(self) -> None:
        """Push the current history to the web shell (chrome dropdown + sidebar)."""
        try:
            self.dict.eval(
                "setSearchHistory("
                + json.dumps(self.historyModel.history, ensure_ascii=False)
                + ");"
            )
        except Exception:
            logger.debug("Web view not ready to receive search history")

    def deleteHistoryEntry(self, term: str) -> None:
        """Remove one search-history entry (U3 sidebar prune; old Qt dialog).

        Mirrors the Qt history dialog's remove: the model row is dropped, the
        file is saved (``removeRows`` persists) and the web shell receives the
        refreshed list so the sidebar/chrome update immediately.
        """
        for i, item in enumerate(self.historyModel.history):
            if item and item[0] == term:
                self.historyModel.removeRows(i)
                if i < len(self.historyModel.justTerms):
                    del self.historyModel.justTerms[i]
                break
        self.pushSearchHistory()

    # ── session restore (A5) ────────────────────────

    def saveSession(self, terms: list) -> None:
        """Persist the open-tab terms so the session survives a reopen (A5)."""
        capped = [str(t).strip() for t in terms if str(t).strip()][:20]
        self.writeConfig("session_terms", capped)

    def restoreSession(self) -> list:
        """Return the saved session terms (empty when none / disabled)."""
        from anki_dictionary.utils.config import get_session_terms

        return get_session_terms(self.config)

    def updateFieldsSetting(self, dictName, fields):
        clean_name = self.db.cleanDictName(dictName)
        logger.debug(f"Updating fields for {dictName} (clean: {clean_name}): {fields}")
        self.db.setFieldsSetting(clean_name, json.dumps(fields, ensure_ascii=False))

    def updateAddType(self, dictName, addType):
        clean_name = self.db.cleanDictName(dictName)
        logger.debug(
            f"Updating addType for {dictName} (clean: {clean_name}): {addType}"
        )
        self.db.setAddType(clean_name, addType)

    def setupSearch(self):
        searchBox = QLineEdit()
        searchBox.setFixedHeight(30)
        searchBox.setFixedWidth(100)
        searchBox.returnPressed.connect(self.initSearch)
        searchBox.setContentsMargins(0, 0, 0, 0)
        return searchBox

    def getMacOtherStyles(self):
        return """
            QLabel {color: black;}
            QLineEdit {color: black; background: white;} 
            QPushButton {border: 1px solid black; border-radius: 5px; color: black; background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);} 
            QPushButton:hover{background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver); border-right: 2px solid black; border-bottom: 2px solid black;}"
            """

    def getOtherStyles(self):
        return """
            QLabel {color: white;}
            QLineEdit {color: white; background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #272828, stop: 1 black);} 
            QPushButton {border: 1px solid gray; border-radius: 5px; color: white; background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #272828, stop: 1 black);} 
            QPushButton:hover{background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #272828, stop: 1 black); border: 1px solid white;}"
            """

    def getMacComboStyle(self):
        return (
            """
QComboBox {color: black; border-radius: 3px; border: 1px solid black;}
QComboBox:hover {border: 1px solid black;}
QComboBox:editable {
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);
}

QComboBox:!editable, QComboBox::drop-down:editable {
     background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);

}

QComboBox:!editable:on, QComboBox::drop-down:editable:on {
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);
     
}

QComboBox:on { 
    padding-top: 3px;
    padding-left: 4px;

}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    max-width:20px;
    border-top-right-radius: 3px; 
    border-bottom-right-radius: 3px;

}


QComboBox QAbstractItemView 
    {
    min-width: 130px;
    }

QCombobox:selected{
    background: white;
}

QComboBox::down-arrow {
    image: url("""
            + join(self.iconpath, "down.svg").replace("\\", "/")
            + """);
}

QComboBox::down-arrow:on { 
    top: 1px;
    left: 1px;
}

QComboBox QAbstractItemView{ width: 130px !important; background: white; border: 0px;color:black; selection-background-color: silver;}

QAbstractItemView:selected {
background:white;}

QScrollBar:vertical {              
        border: 1px solid black;
        background:white;
        width:17px;    
        margin: 0px 0px 0px 0px;
    }
    QScrollBar::handle:vertical {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);
     
    }
    QScrollBar::add-line:vertical {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);
     
        height: 0px;
        subcontrol-position: bottom;
        subcontrol-origin: margin;
    }
    QScrollBar::sub-line:vertical {
        background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 white, stop: 1 silver);
     
        height: 0 px;
        subcontrol-position: top;
        subcontrol-origin: margin;
    }"""
        )

    def getTableStyle(self):
        return """
        QAbstractItemView{color:white;}

        QHeaderView {
            background: black;
            }
        QHeaderView::section
        {
            color:white;
            background-color: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #272828, stop: 1 black);
            border: 1px solid white;
        }
         QTableWidget, QTableView {
         color:white;
         background-color: #272828;
         selection-background-color: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #272828, stop: 1 black);
     }
        QTableWidget QTableCornerButton::section, QTableView QTableCornerButton::section{
         background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, stop: 0 #272828, stop: 1 black);
         border: 1px solid white;
     }

        """


class DictSVG(QSvgWidget):
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        QSvgWidget.__init__(self, parent)

    def mousePressEvent(self, ev):  # ty:ignore[invalid-method-override]
        self.clicked.emit()


class SVGPushButton(QPushButton):
    def __init__(self, width, height):
        super().__init__()
        self.setFixedSize(width, height)
        self.layout = QHBoxLayout(self)  # ty:ignore[invalid-assignment]
        self.layout.setContentsMargins(6, 6, 6, 6)
        self.layout.setSpacing(0)
        self.svgWidget = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def setSvg(self, svgPath, color="#ffffff"):
        if self.svgWidget:
            self.layout.removeWidget(self.svgWidget)  # ty:ignore[unresolved-attribute]
            self.svgWidget.deleteLater()

        # Read SVG file and replace color placeholders with the theme color
        try:
            with open(svgPath, encoding="utf-8") as f:
                svg_data = f.read()
                svg_data = svg_data.replace('fill="currentColor"', f'fill="{color}"')
                svg_data = svg_data.replace(
                    'stroke="currentColor"', f'stroke="{color}"'
                )
                svg_data = svg_data.replace('fill="{header_text}"', f'fill="{color}"')

                # If neither is found, try to force a fill on paths
                if 'fill="' not in svg_data:
                    svg_data = svg_data.replace("<path ", f'<path fill="{color}" ')

            self.svgWidget = QSvgWidget()
            self.svgWidget.load(svg_data.encode("utf-8"))
            self.svgWidget.setFixedSize(self.width() - 12, self.height() - 12)
            self.layout.addWidget(self.svgWidget, 0, Qt.AlignmentFlag.AlignCenter)  # ty:ignore[unresolved-attribute]
        except Exception as e:
            logger.error(f"Error loading SVG {svgPath}: {e}")
