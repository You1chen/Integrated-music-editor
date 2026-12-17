"""Metadata suggestion vocabulary shared by the tag editors.

Candidates come from two sources, merged into one flat list:
* every value already seen in the scanned library for that field;
* when editing 歌手 / 专辑歌手 and the album is non-empty, the artists that
  appear on songs of that album.

Duplicate values (case/whitespace-insensitive) are shown once.
"""

from __future__ import annotations

from collections import Counter

from PyQt6.QtCore import QEvent, QObject, QStringListModel, Qt
from PyQt6.QtWidgets import QCompleter

FIELDS = (
    "title", "artist", "album", "albumartist",
    "lyricist", "composer", "year", "genre", "comment",
)


def _norm(value: str) -> str:
    return " ".join(str(value).split()).casefold()


class MetadataVocabulary:
    """Value index built from library song dictionaries."""

    def __init__(self, songs: list[dict] | None = None) -> None:
        self._counts: dict[str, Counter] = {field: Counter() for field in FIELDS}
        self._display: dict[str, dict[str, str]] = {field: {} for field in FIELDS}
        self._album_artists: dict[str, Counter] = {}
        self._album_artist_display: dict[str, dict[str, str]] = {}
        for song in songs or []:
            self.add_song(song)

    def add_song(self, song: dict) -> None:
        if not isinstance(song, dict):
            return
        values: dict[str, tuple[str, str]] = {}
        for field in FIELDS:
            raw = str(song.get(field) or "").strip()
            key = _norm(raw)
            if not key:
                continue
            values[field] = (key, raw)
            self._counts[field][key] += 1
            self._display[field].setdefault(key, raw)
        artist = values.get("artist")
        album = values.get("album")
        if artist and album:
            bucket = self._album_artists.setdefault(album[0], Counter())
            bucket[artist[0]] += 1
            self._album_artist_display.setdefault(album[0], {}).setdefault(
                artist[0], artist[1]
            )

    def candidates(self, field: str, album: str = "") -> list[str]:
        """Flat, de-duplicated candidate list for *field* (optionally album-aware)."""
        if field not in self._counts:
            return []
        counts = dict(self._counts[field])
        display = dict(self._display[field])
        if field in ("artist", "albumartist") and album and album.strip():
            album_key = _norm(album)
            album_display = self._album_artist_display.get(album_key, {})
            for key, count in self._album_artists.get(album_key, {}).items():
                counts[key] = counts.get(key, 0) + count
                display.setdefault(key, album_display.get(key, key))
        ordered = sorted(
            counts.items(),
            key=lambda item: (-item[1], display.get(item[0], item[0]).casefold()),
        )
        return [display.get(key, key) for key, _count in ordered]

    def has_album(self, album: str) -> bool:
        return bool(album and album.strip()) and _norm(album) in self._album_artists


class MetadataSuggestionBinder(QObject):
    """Attach flat, de-duplicated completion lists to metadata line edits."""

    ALBUM_FIELDS = ("artist", "albumartist")

    def __init__(self, inputs: dict, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._inputs = inputs
        self._completers: dict[str, QCompleter] = {}
        self._vocabulary = MetadataVocabulary()
        for key, field in inputs.items():
            completer = QCompleter(field)
            completer.setModel(QStringListModel([], completer))
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            completer.setMaxVisibleItems(8)
            popup = completer.popup()
            if popup is not None:
                popup.setObjectName("suggestionPopup")
            field.setCompleter(completer)
            self._completers[key] = completer
        album = inputs.get("album")
        if album is not None:
            album.textChanged.connect(self._on_album_changed)
            for key in self.ALBUM_FIELDS:
                if key in inputs:
                    inputs[key].installEventFilter(self)
        self.refresh()

    def set_vocabulary(self, vocabulary: MetadataVocabulary) -> None:
        self._vocabulary = vocabulary
        self.refresh()

    def refresh(self, fields: tuple[str, ...] | None = None) -> None:
        album = self._inputs.get("album")
        album_text = album.text() if album is not None else ""
        for key in fields or tuple(self._completers):
            completer = self._completers.get(key)
            if completer is None:
                continue
            model = completer.model()
            if not isinstance(model, QStringListModel):
                continue
            items = self._vocabulary.candidates(key, album_text)
            if model.stringList() != items:
                model.setStringList(items)

    def _on_album_changed(self, _text: str) -> None:
        self.refresh(self.ALBUM_FIELDS)

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.FocusIn:
            album = self._inputs.get("album")
            for key in self.ALBUM_FIELDS:
                if obj is self._inputs.get(key):
                    if album is not None and album.text().strip():
                        completer = self._completers.get(key)
                        if completer is not None:
                            completer.setCompletionPrefix(obj.text())
                            if completer.completionCount() > 0:
                                completer.complete()
                    break
        return super().eventFilter(obj, event)
