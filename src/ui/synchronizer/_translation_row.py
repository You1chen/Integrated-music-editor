"""A translation editing row below a lyric row."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QLabel,
    QLineEdit,
    QSizePolicy,
    QWidget,
)

from ...core.lrc_parser import LyricLine
from ._helpers import _rgba
from ._lyric_row import _RowFrame


class _TranslationRow(_RowFrame):
    """A translation editing row below a lyric row."""

    translation_changed = pyqtSignal(int, str)
    translation_finished = pyqtSignal(int)
    row_clicked = pyqtSignal(int)

    def __init__(
        self,
        index: int,
        line: LyricLine,
        theme_color: str,
        is_dark: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._index = index
        self._line = line
        self._theme_color = theme_color
        self._is_dark = is_dark
        self._style_key = None
        self.setMinimumHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._empty_placeholder = QLabel()
        layout = self._columns(self._empty_placeholder, 0, 6)

        self._pending_edit = False
        self._trans_edit = QLineEdit()
        self._trans_edit.setAccessibleName("译文")
        self._trans_edit.setPlaceholderText("输入翻译…")
        self._trans_edit.setText(line.translation)
        self._trans_edit.setCursorPosition(0)
        self._trans_edit.textEdited.connect(self._on_text_changed)
        self._trans_edit.editingFinished.connect(self._on_editing_finished)
        layout.addWidget(self._trans_edit, stretch=1)

        self._restyle()

    @property
    def translation_text(self) -> str:
        return self._trans_edit.text()

    @property
    def lyric_index(self) -> int:
        return self._index

    def set_lyric_index(self, index: int) -> None:
        self._index = index

    def update_state(
        self, line: LyricLine, theme_color: str, is_dark: bool,
        multi_selected: bool = False, selected: bool = False, at_current: bool = False,
    ) -> None:
        """Update translation text from state (skips if user is editing)."""
        self._line = line
        self._theme_color = theme_color
        self._is_dark = is_dark
        if not self._pending_edit and self._trans_edit.text() != line.translation:
            self._trans_edit.setText(line.translation)
            self._trans_edit.setCursorPosition(0)
        self._restyle(selected, multi_selected, at_current)

    def _on_text_changed(self, text: str) -> None:
        self._pending_edit = True
        self.translation_changed.emit(self._index, text)

    def _on_editing_finished(self) -> None:
        self.commit_pending_edit()

    def commit_pending_edit(self) -> None:
        if self._pending_edit:
            self._pending_edit = False
            self.translation_finished.emit(self._index)

    def _restyle(self, selected=False, multi=False, current=False) -> None:
        key = (self._theme_color, self._is_dark, selected, multi, current)
        if key == self._style_key:
            return
        self._style_key = key
        fg, muted, accent = self._row_style(
            self._theme_color, selected, multi, current, separator=True
        )
        self._trans_edit.setStyleSheet(
            f"QLineEdit {{ color: {muted}; background: transparent; font-size: 14px;"
            " padding: 0; border: none; border-radius: 0; border-bottom: 1px solid transparent; }"
            f"QLineEdit:hover {{ border-bottom-color: {_rgba(fg, 0.24)}; }}"
            f"QLineEdit:focus {{ color: {fg}; border-bottom-color: {accent}; }}"
        )

    def mousePressEvent(self, event) -> None:
        """Clicking empty area selects the parent lyric row."""
        if not self._trans_edit.geometry().contains(event.pos()):
            self.row_clicked.emit(self._index)
        super().mousePressEvent(event)
