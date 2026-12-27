from __future__ import annotations

import json
import os
from collections.abc import Callable
from os.path import join
from typing import Any

from aqt.operations.note import update_note
from aqt.qt import QMimeData, QUrl
from aqt.utils import tooltip

from ..exporters.card_exporter import CardExporter
from ..utils import media_manager
from ..utils.logger import get_logger

logger = get_logger(__name__.split(".")[-1])


class CardCreationHandler:
    """Handles card creation/export and field operations."""

    def __init__(self, midict):
        self.midict = midict

    def _in_background(
        self,
        task: Callable[[], Any],
        on_success: Callable[[Any], None],
        what: str,
        exporter: Any = None,
    ) -> None:
        """Run a download off the main thread, then ``on_success`` on it.

        ``task`` returns something falsy when nothing could be downloaded.
        """

        def on_done(future: Any) -> None:
            if exporter is not None:
                exporter.pendingDownloads -= 1
            try:
                result = future.result()
                if result:
                    on_success(result)
                    return
            except Exception as e:
                logger.error(f"Error handling downloaded {what}: {e}")
            tooltip(f"Could not download the {what}.")

        self.midict.dictInt.mw.taskman.run_in_background(
            task, on_done, uses_collection=False
        )

    def _export_in_background(
        self, task: Callable[[], Any], on_success: Callable[[Any], None], what: str
    ) -> None:
        """Like ``_in_background``, but the card cannot be added until it ends."""
        self.initCardExporterIfNeeded()
        exporter = self.midict.addWindow
        exporter.pendingDownloads += 1
        times_cleared = exporter.timesCleared

        def add(result: Any) -> None:
            # Cleared or closed meanwhile: do not add it to the next card.
            if exporter.timesCleared == times_cleared:
                on_success(result)

        self._in_background(task, add, what, exporter)

    def _current_notes(self) -> tuple[Any, Any]:
        """The reviewer card id and editor note that "send to field" writes to."""
        reviewer, editor = self.midict.reviewer, self.midict.currentEditor
        card = reviewer.card if reviewer else None
        return (card.id if card else None, editor.note if editor else None)

    def _send_when_downloaded(
        self, task: Callable[[], Any], name: str, what: str
    ) -> None:
        card_id, note = self._current_notes()

        def send(html: str) -> None:
            card_now, note_now = self._current_notes()
            same_note = note is note_now or (
                note and note_now and note.id and note.id == note_now.id
            )
            if card_now != card_id or not same_note:
                tooltip(f"The card changed, so the {what} was not added.")
                return
            self.sendToField(name, html)

        self._in_background(task, send, what)

    def _download_images(
        self, urls: list[str], allow_local: bool = False
    ) -> Callable[[], list[tuple[str, str]]]:
        """Return a task that saves images to the media folder.

        The task returns (filename, full path) for every image it saved.
        """
        auto_convert = self.midict.config.get("imageAutoConvert", True)
        media_dir = self.midict.dictInt.mw.col.media.dir()
        max_w, max_h = self.midict.maxW, self.midict.maxH

        def task() -> list[tuple[str, str]]:
            saved: list[tuple[str, str]] = []
            for url in urls:
                try:
                    if allow_local and os.path.exists(url):
                        filename = os.path.basename(url)
                        media_manager.copy_to_media(url, filename, media_dir)
                    else:
                        ext = (
                            media_manager.preferred_image_ext()
                            if auto_convert
                            else media_manager.image_ext_from_url(url)
                        )
                        prefix = "base64" if url.startswith("data:") else ""
                        filename = media_manager.unique_filename(prefix=prefix, ext=ext)
                        if not media_manager.download_image(
                            url,
                            join(media_dir, filename),
                            max_w=max_w,
                            max_h=max_h,
                            auto_convert=auto_convert,
                        ):
                            continue
                    saved.append((filename, join(media_dir, filename)))
                except Exception as e:
                    logger.error(f"Failed to process image: {url}: {e}")
            return saved

        return task

    @staticmethod
    def _download_audio(
        url: str, folder: str, name: str = ""
    ) -> Callable[[], tuple[str, str] | None]:
        """Return a task that saves audio and returns (filename, full path)."""

        def task() -> tuple[str, str] | None:
            filename = name or media_manager.unique_filename(ext="mp3")
            fullpath = join(folder, filename)
            if media_manager.download_file(url, fullpath):
                return filename, fullpath
            return None

        return task

    def addImgsToExportWindow(self, word: str, urls: list[str]) -> None:
        def add(saved: list[tuple[str, str]]) -> None:
            tags = "".join(f'<img src="{name}">' for name, _path in saved)
            self.midict.addWindow.addImgs(word, tags, [path for _name, path in saved])

        self._export_in_background(self._download_images(urls), add, "image")

    def copyImagesToClipboard(self, urls_json: str) -> None:
        try:
            urls = json.loads(urls_json)
        except ValueError as e:
            logger.error(f"Error copying images to clipboard: {e}")
            return
        if not urls:
            return
        temp_dir = self.midict.temp_dir

        def task() -> list[tuple[Any, str]]:
            images: list[tuple[Any, str]] = []
            for idx, url in enumerate(urls):
                try:
                    image = media_manager.load_image_from_url(url)
                    if image is None:
                        continue
                    ext = media_manager.image_ext_from_url(url)
                    temp_path = join(temp_dir, f"clipboard_img_{idx}.{ext}")
                    image.save(temp_path)
                    images.append((image, temp_path))
                except Exception as e:
                    logger.error(f"Error processing image {idx} for clipboard: {e}")
            return images

        def copy(images: list[tuple[Any, str]]) -> None:
            mime_data = QMimeData()
            mime_data.setUrls([QUrl.fromLocalFile(path) for _image, path in images])
            mime_data.setImageData(images[0][0])
            self.midict.dictInt.mw.app.clipboard().setMimeData(mime_data)
            logger.debug(f"Copied {len(images)} images to clipboard.")

        self._in_background(task, copy, "image")

    def addDefToExportWindow(self, dictName: str, word: str, text: str) -> None:
        self.initCardExporterIfNeeded()
        self.midict.addWindow.addDefinition(dictName, word, text)

    def exportImage(self, pathAndName: tuple[str, str]) -> None:
        self.midict.dictInt.ensureVisible()
        path, name = pathAndName
        self.initCardExporterIfNeeded()
        self.midict.addWindow.scrollArea.show()
        self.midict.addWindow.exportImage(path, name)

    def initCardExporterIfNeeded(self) -> None:
        if not self.midict.addWindow:
            self.midict.addWindow = CardExporter(self.midict.dictInt, self.midict)

    def bulkTextExport(self, cards: list[Any]) -> None:
        self.initCardExporterIfNeeded()
        self.midict.addWindow.bulkTextExport(cards)

    def bulkMediaExport(self, card: Any) -> None:
        self.initCardExporterIfNeeded()
        self.midict.addWindow.bulkMediaExport(card)

    def cancelBulkMediaExport(self) -> None:
        if self.midict.addWindow:
            self.midict.addWindow.bulkMediaExportCancelledByBrowserRefresh()

    def exportAudio(self, audioList: tuple[str, str, str]) -> None:
        self.midict.dictInt.ensureVisible()
        temp, tag, name = audioList
        self.initCardExporterIfNeeded()
        self.midict.addWindow.scrollArea.show()
        self.midict.addWindow.exportAudio(temp, tag, name)

    def exportSentence(self, sentence: str, secondary: str = "") -> None:
        self.midict.dictInt.ensureVisible()
        self.initCardExporterIfNeeded()
        self.midict.addWindow.scrollArea.show()
        self.midict.addWindow.exportSentence(sentence)
        self.midict.addWindow.exportSecondary(secondary)

    def exportWord(self, word: str) -> None:
        self.midict.dictInt.ensureVisible()
        self.initCardExporterIfNeeded()
        self.midict.addWindow.scrollArea.show()
        self.midict.addWindow.exportWord(word)

    def getFieldContent(
        self, fContent: str, definition: str, addType: str
    ) -> str | bool:
        fieldText = False
        if addType == "overwrite":
            fieldText = definition
        elif addType == "add":
            if fContent == "":
                fieldText = definition
            else:
                fieldText = fContent + "<br><br>" + definition
        elif addType == "no":
            if fContent == "":
                fieldText = definition
        return fieldText

    def sendImgToField(self, urls: str) -> None:
        if not (self.midict.reviewer and self.midict.reviewer.card) and not (
            self.midict.currentEditor and self.midict.currentEditor.note
        ):
            logger.warning("no reviewer or editor")
            tooltip(
                "No active reviewer or editor found. Please open a card to send images to a field."
            )
            return

        download = self._download_images(json.loads(urls), allow_local=True)
        self._send_when_downloaded(
            lambda: "".join(f'<img src="{name}">' for name, _path in download()),
            "Images",
            "image",
        )

    def addAudioToExportWindow(self, word: str, url: str) -> None:
        def add(saved: tuple[str, str]) -> None:
            filename, fullpath = saved
            self.exportAudio((fullpath, f"[sound:{filename}]", filename))
            self.midict.addWindow.exportWord(word)

        self._export_in_background(
            self._download_audio(url, self.midict.temp_dir), add, "audio"
        )

    def sendAudioToField(self, url: str) -> None:
        if not (self.midict.reviewer and self.midict.reviewer.card) and not (
            self.midict.currentEditor and self.midict.currentEditor.note
        ):
            tooltip("No active reviewer or editor found.")
            return

        download = self._download_audio(url, self.midict.dictInt.mw.col.media.dir())

        def task() -> str:
            saved = download()
            return f"[sound:{saved[0]}]" if saved else ""

        self._send_when_downloaded(task, "Forvo", "audio")

    def playAudio(self, url: str) -> None:
        def start(saved: tuple[str, str]) -> None:
            from aqt.sound import play

            play(saved[1])

        self._in_background(
            self._download_audio(url, self.midict.temp_dir, "temp_forvo_play.mp3"),
            start,
            "audio",
        )

    def sendToField(self, name: str, definition: str) -> None:
        clean_name = self.midict.db.cleanDictName(name)
        display_name = clean_name.replace("_", " ")
        if not (self.midict.reviewer and self.midict.reviewer.card) and not (
            self.midict.currentEditor and self.midict.currentEditor.note
        ):
            tooltip(
                "No active reviewer or editor found. Please open a card to send definitions to a field."
            )
            return

        if clean_name == "Images":
            tFields = self.midict.config.get("ImageFields", [])
            addType = self.midict.config.get("ImageAddType", "add")
        elif clean_name == "LLM":
            tFields = self.midict.config.get("LLMFields", [])
            addType = self.midict.config.get("LLMAddType", "add")
        elif clean_name == "Forvo":
            tFields = self.midict.config.get("ForvoFields", [])
            addType = self.midict.config.get("ForvoAddType", "add")
        else:
            res = self.midict.db.getAddTypeAndFields(clean_name)
            if not res:
                tooltip(f"Configuration for '{display_name}' not found.")
                return
            tFields, addType = res

        if not tFields:
            tooltip(
                f"No fields selected for '{display_name}'. Please select at least one field in the dictionary settings."
            )
            return

        found_field = False
        if self.midict.reviewer and self.midict.reviewer.card:
            note = self.midict.reviewer.card.note()
            model = note.note_type()
            fields = model["flds"]
            changed = False
            for field in fields:
                if field["name"] in tFields:
                    found_field = True
                    newField = self.getFieldContent(
                        note[field["name"]], definition, addType
                    )
                    if newField is not False:
                        changed = True
                        note[field["name"]] = newField
            if not found_field:
                tooltip(
                    f"None of the selected fields for '{display_name}' were found in the current card."
                )
                return

            if not changed:
                if addType == "no":
                    tooltip(
                        f"Field(s) for '{display_name}' already contain content, and the current setting is to only add if empty."
                    )
                return

            update_note(parent=self.midict.dictInt.mw, note=note).run_in_background()
            if self.midict.reviewer.state == "answer":
                self.midict.reviewer._showAnswer()
            elif self.midict.reviewer.state == "question":
                self.midict.reviewer._showQuestion()
            if hasattr(self.midict.dictInt.mw, "DictReloadEditorAndBrowser"):
                self.midict.dictInt.mw.DictReloadEditorAndBrowser(note)

        if self.midict.currentEditor and self.midict.currentEditor.note:
            note = self.midict.currentEditor.note
            items = note.items()
            currentNoteId = note.id
            for idx, item in enumerate(items):
                noteField = item[0]
                if noteField in tFields:
                    found_field = True
                    args = (
                        definition,
                        idx,
                        addType,
                        currentNoteId,
                    )
                    self.midict.currentEditor.web.eval(
                        self.midict.dictInt.insertHTMLJS
                        % tuple(json.dumps(arg, ensure_ascii=False) for arg in args)
                    )
            if not found_field:
                tooltip(
                    f"None of the selected fields for '{display_name}' were found in the current card."
                )
                return
