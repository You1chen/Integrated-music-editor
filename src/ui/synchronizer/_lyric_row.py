"""One row in the synchronizer: timestamp button + text display."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QSizePolicy,
    QTextEdit,
    QWidget,
)

from ...core.lrc_parser import Fixed, LyricLine, convert_time_to_tag, format_text
from ..content_stack import _blend, get_theme_colors
from ._helpers import _rgba


class _RowFrame(QFrame):
    """Shared columns and continuous selection treatment for a lyric pair."""

    def _columns(self, gutter: QWidget, top: int, bottom: int) -> QHBoxLayout:
        self.setFrameShape(QFrame.Shape.NoFrame)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, top, 12, bottom)
        layout.setSpacing(10)
        gutter.setFixedWidth(105)
        layout.addWidget(gutter)
        return layout

    def _row_style(self, theme: str, selected: bool, multi: bool, current: bool,
                   *, separator: bool = False) -> tuple[str, str, str]:
        bg, fg, _, dark = get_theme_colors()
        # Keep the accent saturated enough to read as an edge marker; blending it
        # almost into the ink washed it out on light surfaces.
        accent = _blend(theme, fg, 0.30 if not dark else 0.22)
        muted = _blend(fg, bg, 0.62)
        tint = 0.13 if selected else 0.09 if multi else 0.06 if current else 0
        fill = _rgba(accent, tint * (1.4 if dark else 1)) if tint else 'transparent'
        edge = accent if selected or multi else 'transparent'
        rule = _rgba(fg, 0.09) if separator else 'transparent'
        self.setStyleSheet(
            f"{type(self).__name__} {{ background: {fill}; border: none;"
            f" border-left: 3px solid {edge}; border-bottom: 1px solid {rule}; }}"
        )
        return fg, muted, accent


class _TimeButton(QPushButton):
    """Timestamp button that reports double-clicks for inline editing."""

    double_clicked = pyqtSignal()

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit()
        event.accept()


class _LyricRow(_RowFrame):
    """One row in the synchronizer: timestamp button + text display."""

    seek_requested = pyqtSignal(float)
    timestamp_clicked = pyqtSignal(int)
    edit_requested = pyqtSignal(int)
    row_clicked = pyqtSignal(int)
    multi_select_toggled = pyqtSignal(int)

    edit_lyric_requested = pyqtSignal(int)
    split_lyric_requested = pyqtSignal(int)
    append_requested = pyqtSignal(int)

    delete_requested = pyqtSignal()
    merge_requested = pyqtSignal()

    lyric_text_changed = pyqtSignal(int, str)
    lyric_split_done = pyqtSignal(int, str, list)
    bookmark_toggled = pyqtSignal(int)
    bookmark_jump = pyqtSignal(int)

    def __init__(
        self,
        index: int,
        line: LyricLine,
        fixed: Fixed,
        space_start: int,
        space_end: int,
        theme_color: str,
        is_dark: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._index = index
        self._line = line
        self._fixed = fixed
        self._space_start = space_start
        self._space_end = space_end
        self._theme_color = theme_color
        self._is_dark = is_dark
        self._selected = False
        self._multi_selected = False
        self._at_current = False
        self._bookmarked = False

        self._style_key = None
        self.setMinimumHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._time_btn = _TimeButton()
        layout = self._columns(self._time_btn, 3, 2)
        self._time_btn.setFixedHeight(26)
        self._time_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._time_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._time_btn.setToolTip("单击跳转 · 双击或 Ctrl+单击编辑时间戳")
        self._time_btn.clicked.connect(self._on_time_clicked)
        self._time_btn.double_clicked.connect(self._on_time_double_clicked)

        self._display_stack = QStackedWidget()
        self._display_stack.setStyleSheet("QStackedWidget { background: transparent; border: none; }")

        text = format_text(line.text, space_start, space_end)
        self._text_label = QLabel(text)
        self._text_label.setIndent(2)  # Match QLineEdit's internal horizontal text margin.
        self._text_label.setTextFormat(Qt.TextFormat.PlainText)
        self._text_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self._display_stack.addWidget(self._text_label)

        self._edit_input = QLineEdit()
        self._edit_input.setProperty("lyricCursorSplit", True)
        self._edit_input.setToolTip("将光标放在文字中间，按 Ctrl+Enter 拆分")
        self._edit_input.returnPressed.connect(self._on_edit_confirm)
        self._edit_input.installEventFilter(self)
        self._display_stack.addWidget(self._edit_input)

        self._split_input = QTextEdit()
        self._split_input.setProperty("lyricCursorSplit", True)
        self._split_input.setFixedHeight(44)
        self._split_input.setTabChangesFocus(True)
        self._split_input.textChanged.connect(self._on_split_text_changed)
        self._split_input.installEventFilter(self)
        self._display_stack.addWidget(self._split_input)

        layout.addWidget(self._display_stack, stretch=1)

        from PyQt6.QtCore import QTimer
        self._split_blink_timer = QTimer(self)
        self._split_blink_timer.timeout.connect(self._toggle_split_blink)
        self._split_blink_on = True

        self._restyle()

    @property
    def lyric_index(self) -> int:
        return self._index

    @property
    def line(self) -> LyricLine:
        return self._line

    def set_lyric_index(self, index: int) -> None:
        self._index = index

    @property
    def is_editing(self) -> bool:
        """True when the row is in edit or split mode."""
        return self._display_stack.currentIndex() != 0

    def update_state(
        self,
        line: LyricLine,
        selected: bool,
        at_current: bool,
        fixed: Fixed,
        space_start: int,
        space_end: int,
        theme_color: str,
        is_dark: bool,
        multi_selected: bool = False,
        paired: bool = False,
    ) -> None:
        """Update all display state at once (skips text if user is editing)."""
        self._line = line
        self._selected = selected
        self._multi_selected = multi_selected
        self._at_current = at_current
        self._bookmarked = getattr(self, "_bookmarked", False)
        self._fixed = fixed
        self._space_start = space_start
        self._space_end = space_end
        self._theme_color = theme_color
        self._is_dark = is_dark

        if line.time is not None:
            tag = convert_time_to_tag(line.time, fixed)
            self._time_btn.setText(("★ " if self._bookmarked else "") + tag)
        else:
            self._time_btn.setText(("[★ " if self._bookmarked else "") + "[--:--.---]")

        if self._display_stack.currentIndex() == 0:
            # Keep LRC tag spacing out of the bilingual text column.
            text = format_text(line.text, 0 if paired else space_start, space_end)
            self._text_label.setText(text)

        self._restyle()

    def enter_edit_mode(self) -> None:
        self._edit_input.setText(self._line.text)
        self._display_stack.setCurrentIndex(1)
        self._edit_input.setFocus()
        self._edit_input.selectAll()

    def exit_edit_mode(self) -> None:
        """Exit both edit and split modes."""
        if self._display_stack.currentIndex() == 1:
            self._exit_edit_mode(save=True)
        elif self._display_stack.currentIndex() == 2:
            text = self._split_input.toPlainText()
            if self._marker_split_result(text) is not None:
                self._do_marker_split()
            else:
                self._exit_split_mode()
                if text != self._line.text:
                    self.lyric_text_changed.emit(self._index, " ".join(text.splitlines()))

    def commit_pending_edit(self) -> bool:
        if self._display_stack.currentIndex() == 0:
            return False
        self.exit_edit_mode()
        return True

    def _exit_edit_mode(self, save: bool = True) -> None:
        """Leave edit mode, optionally saving changes."""
        in_edit = self._display_stack.currentIndex() == 1
        if save and in_edit:
            new_text = self._edit_input.text()
            if new_text != self._line.text:
                result = self._marker_split_result(new_text)
                if result is not None:
                    cleaned, positions = result
                    self.lyric_split_done.emit(self._index, cleaned, positions)
                    return
                self._display_stack.setCurrentIndex(0)
                self.lyric_text_changed.emit(self._index, new_text)
                return
        self._display_stack.setCurrentIndex(0)

    def finish_split(self) -> None:
        if self._display_stack.currentIndex() == 2:
            self._exit_split_mode()
        else:
            self._exit_edit_mode(save=False)

    def enter_split_mode(self) -> None:
        """Switch to inline split mode (expands row for QTextEdit)."""
        self.setFixedHeight(58)
        self._split_input.setPlainText(self._line.text)
        self._display_stack.setCurrentIndex(2)
        self._split_input.setFocus()
        cursor = self._split_input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        self._split_input.setTextCursor(cursor)
        self._split_blink_on = True
        self._split_blink_timer.start(500)
        self._apply_split_highlights()

    def _exit_split_mode(self) -> None:
        """Leave split mode and restore compact height."""
        self._split_blink_timer.stop()
        self._split_input.setExtraSelections([])
        self.setFixedHeight(36)
        self._display_stack.setCurrentIndex(0)

    def _on_edit_confirm(self) -> None:
        """Enter pressed in edit input."""
        self._exit_edit_mode(save=True)

    def _on_split_text_changed(self) -> None:
        self._apply_split_highlights()

    def _toggle_split_blink(self) -> None:
        self._split_blink_on = not self._split_blink_on
        self._apply_split_highlights()

    @staticmethod
    def _find_markers(text: str) -> list[int]:
        """Return start positions of all '//' in *text*."""
        positions: list[int] = []
        idx = 0
        while True:
            idx = text.find("//", idx)
            if idx == -1:
                break
            positions.append(idx)
            idx += 2
        return positions

    @staticmethod
    def _marker_split_result(text: str) -> "tuple[str, list[int]] | None":
        """Return ``(cleaned_text, split_positions)`` for interior '//' markers, else ``None``."""
        markers = _LyricRow._find_markers(text)
        if not any(0 < p < len(text) - 1 for p in markers):
            return None

        cleaned = text
        for pos in reversed(markers):
            cleaned = cleaned[:pos] + cleaned[pos + 2:]

        split_positions = [
            pos - 2 * i
            for i, pos in enumerate(markers)
            if 0 < pos - 2 * i < len(cleaned)
        ]
        if not split_positions:
            return None
        return cleaned, split_positions

    def _apply_split_highlights(self) -> None:
        """Highlight '//' markers with blinking ExtraSelections."""
        if not self._split_blink_on:
            self._split_input.setExtraSelections([])
            return

        text = self._split_input.toPlainText()
        markers = self._find_markers(text)
        if not markers:
            self._split_input.setExtraSelections([])
            return

        fmt = QTextCharFormat()
        fmt.setBackground(QColor("#ffeb3b"))
        fmt.setForeground(QColor("#f44336"))
        fmt.setFontWeight(QFont.Weight.Bold)

        extra_selections: list[QTextEdit.ExtraSelection] = []
        for pos in markers:
            sel = QTextEdit.ExtraSelection()
            sel.format = fmt
            sel.cursor = QTextCursor(self._split_input.document())
            sel.cursor.setPosition(pos)
            sel.cursor.setPosition(pos + 2, QTextCursor.MoveMode.KeepAnchor)
            extra_selections.append(sel)

        self._split_input.setExtraSelections(extra_selections)

    def _do_cursor_split(self, *, inline: bool = False) -> None:
        """Ctrl+Enter: split at the current cursor position in either editor."""
        if inline:
            text = self._edit_input.text()
            offset = self._edit_input.cursorPosition()
        else:
            text = self._split_input.toPlainText()
            offset = self._split_input.textCursor().position()
        # Qt counts UTF-16 code units, Python slices Unicode characters.
        pos = len(text.encode("utf-16-le")[:offset * 2].decode("utf-16-le", errors="ignore"))
        if not text[:pos].strip() or not text[pos:].strip():
            from PyQt6.QtWidgets import QToolTip

            editor = self._edit_input if inline else self._split_input
            QToolTip.showText(editor.mapToGlobal(editor.rect().bottomLeft()),
                              "请把光标移到两段文字之间，再按 Ctrl+Enter。", editor)
            return
        self.lyric_split_done.emit(self._index, text, [pos])

    def _do_marker_split(self) -> None:
        """Enter: split at all '//' marker positions."""
        text = self._split_input.toPlainText()
        result = self._marker_split_result(text)
        if result is None:
            self._exit_split_mode()
            return
        cleaned, split_positions = result
        self.lyric_split_done.emit(self._index, cleaned, split_positions)

    def eventFilter(self, obj, event):
        """Intercept Escape / Enter in edit and split inputs."""
        from PyQt6.QtCore import QEvent
        if event.type() == QEvent.Type.ShortcutOverride and obj in (self._edit_input, self._split_input):
            if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                    and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                event.accept()
                return True
        if event.type() == QEvent.Type.KeyPress:
            if obj == self._edit_input:
                if event.key() == Qt.Key.Key_Escape:
                    self._exit_edit_mode(save=False)
                    return True
                if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                        and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                    self._do_cursor_split(inline=True)
                    return True
            elif obj == self._split_input:
                key = event.key()
                if key == Qt.Key.Key_Escape:
                    self._exit_split_mode()
                    return True
                elif key == Qt.Key.Key_Return or key == Qt.Key.Key_Enter:
                    if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                        self._do_cursor_split()
                    else:
                        self._do_marker_split()
                    return True
        return super().eventFilter(obj, event)

    def _on_time_clicked(self) -> None:
        from PyQt6.QtWidgets import QApplication

        modifiers = QApplication.keyboardModifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            self.timestamp_clicked.emit(self._index)
            self.edit_requested.emit(self._index)
        else:
            self.timestamp_clicked.emit(self._index)
            if self._line.time is not None:
                self.seek_requested.emit(self._line.time)

    def _on_time_double_clicked(self) -> None:
        """Double-click timestamp → edit it or use it as the batch anchor."""
        self.timestamp_clicked.emit(self._index)
        self.edit_requested.emit(self._index)

    def _restyle(self) -> None:
        timed = self._line.time is not None
        self._time_btn.setToolTip(
            ("已加书签 · " if self._bookmarked else "")
            + "单击跳转 · 双击编辑时间 · 右键更多操作"
        )
        key = (self._theme_color, self._is_dark, self._selected, self._multi_selected,
               self._at_current, timed)
        if key == self._style_key:
            return
        self._style_key = key
        fg, muted, accent = self._row_style(
            self._theme_color, self._selected, self._multi_selected, self._at_current
        )
        stamp = _blend(self._theme_color, fg, 0.26) if timed else muted
        fill = _rgba(accent, 0.16) if self._at_current else 'transparent'
        weight = 600 if self._at_current else 400
        self._time_btn.setStyleSheet(
            f"QPushButton {{ color: {stamp}; background: {fill}; border: none;"
            f" border-radius: 5px; padding: 0;"
            f" font-family: Consolas, monospace; font-size: 13px; font-weight: {weight}; }}"
            f"QPushButton:hover {{ color: {fg}; background: {_rgba(accent, 0.18)}; }}"
            f"QPushButton:pressed {{ background: {_rgba(accent, 0.26)}; }}"
        )
        self._text_label.setStyleSheet(
            f"QLabel {{ color: {fg}; font-size: 15px; font-weight: {weight};"
            " background: transparent; border: none; padding: 0; }"
        )
        self._edit_input.setStyleSheet(
            f"QLineEdit {{ color: {fg}; font-size: 15px; background: transparent;"
            f" border: none; border-bottom: 2px solid {accent}; border-radius: 0; padding: 0; }}"
        )
        self._split_input.setStyleSheet(
            f"QTextEdit {{ color: {fg}; font-size: 14px; background: transparent;"
            f" border: 1px solid {accent}; border-radius: 4px; padding: 2px; }}"
        )

    def mousePressEvent(self, event) -> None:
        """Handle mouse clicks on the row's text area."""
        if self._time_btn.geometry().contains(event.pos()):
            super().mousePressEvent(event)
            return

        from PyQt6.QtWidgets import QApplication
        modifiers = QApplication.keyboardModifiers()
        ctrl_held = bool(modifiers & Qt.KeyboardModifier.ControlModifier)

        if event.button() == Qt.MouseButton.LeftButton:
            if ctrl_held:
                self.multi_select_toggled.emit(self._index)
            else:
                self.row_clicked.emit(self._index)
        elif event.button() == Qt.MouseButton.RightButton:
            if ctrl_held:
                self.append_requested.emit(self._index)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        """Double-click on the text area enters edit mode."""
        if event.button() == Qt.MouseButton.LeftButton and not self._time_btn.geometry().contains(event.pos()):
            event.accept()
            self.edit_lyric_requested.emit(self._index)
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:
        """Right-click context menu: edit / split / append / delete / merge."""
        from PyQt6.QtWidgets import QMenu

        menu = QMenu(self)

        edit_action = menu.addAction("✏️ 编辑")
        split_action = menu.addAction("✂️ 拆分")
        append_action = menu.addAction("📝 追加 (Ctrl+右键)")
        menu.addSeparator()
        bookmark_action = menu.addAction(
            "★ 移除书签" if self._bookmarked else "☆ 添加书签"
        )
        jump_action = menu.addAction("→ 跳转到书签")
        jump_action.setEnabled(self._bookmarked)
        menu.addSeparator()
        delete_action = menu.addAction("🗑️ 删除 (Delete)")
        merge_action = menu.addAction("🔗 合并 (Ctrl+H)")

        edit_action.triggered.connect(
            lambda: self.edit_lyric_requested.emit(self._index)
        )
        split_action.triggered.connect(
            lambda: self.split_lyric_requested.emit(self._index)
        )
        append_action.triggered.connect(
            lambda: self.append_requested.emit(self._index)
        )
        bookmark_action.triggered.connect(
            lambda: self.bookmark_toggled.emit(self._index)
        )
        jump_action.triggered.connect(
            lambda: self.bookmark_jump.emit(self._index)
        )
        delete_action.triggered.connect(
            lambda: self.delete_requested.emit()
        )
        merge_action.triggered.connect(
            lambda: self.merge_requested.emit()
        )

        menu.exec(event.globalPos())
