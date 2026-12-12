"""Editor page — LRC text editor with metadata fields and toolbar."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.constants import PageRoute
from ..core.lrc_parser import FormatOptions

if TYPE_CHECKING:
    from .main_window import MainWindow


class EditorPage(QWidget):
    """LRC text editor with metadata fields and toolbar."""

    def __init__(self, main_window: "MainWindow") -> None:
        super().__init__()
        self._mw = main_window

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(9)

        title_row = QHBoxLayout()
        title = QLabel("歌词文本")
        title.setProperty("uiRole", "pageTitle")
        title_row.addWidget(title)
        title_row.addStretch()
        layout.addLayout(title_row)
        subtitle = QLabel("直接编辑时间标签、原文和译文。离开输入框后同步到歌词制作页。")
        subtitle.setProperty("uiRole", "pageSubtitle")
        layout.addWidget(subtitle)

        meta_group = QGroupBox("元信息")
        meta_group.setProperty("uiRole", "panel")
        meta_group.setCheckable(True)
        meta_group.setChecked(True)
        meta_layout = QFormLayout(meta_group)
        meta_layout.setSpacing(4)

        self.ti_input = QLineEdit()
        self.ti_input.setPlaceholderText("歌曲名")
        self.ti_input.editingFinished.connect(
            lambda: self._on_info_changed("ti", self.ti_input.text())
        )

        self.ar_input = QLineEdit()
        self.ar_input.setPlaceholderText("艺人名")
        self.ar_input.editingFinished.connect(
            lambda: self._on_info_changed("ar", self.ar_input.text())
        )

        self.al_input = QLineEdit()
        self.al_input.setPlaceholderText("所属专辑")
        self.al_input.editingFinished.connect(
            lambda: self._on_info_changed("al", self.al_input.text())
        )

        meta_layout.addRow("[ti:", self.ti_input)
        meta_layout.addRow("[ar:", self.ar_input)
        meta_layout.addRow("[al:", self.al_input)

        layout.addWidget(meta_group)

        toolbar = QHBoxLayout()
        toolbar.setObjectName("editorToolbar")
        toolbar.setSpacing(6)
        toolbar.insertStretch(0, 1)

        btn_upload = QPushButton("加载文本")
        btn_upload.clicked.connect(self._on_upload_text)
        toolbar.addWidget(btn_upload)

        btn_copy = QPushButton("全选复制")
        btn_copy.clicked.connect(self._on_copy)
        toolbar.addWidget(btn_copy)

        btn_download = QPushButton("下载")
        btn_download.clicked.connect(self._on_download)
        toolbar.addWidget(btn_download)

        btn_upload.setProperty("uiRole", "quiet")
        btn_copy.setProperty("uiRole", "quiet")
        btn_download.setProperty("uiRole", "primary")
        layout.addLayout(toolbar)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setObjectName("editorArea")
        self.text_edit.setFont(QFont("Consolas", 13))
        self.text_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text_edit.installEventFilter(self)
        layout.addWidget(self.text_edit, stretch=1)

        self._mw.lrc_state.document_changed.connect(self._update_from_state)
        self._mw.lrc_state.format_changed.connect(self._update_from_state)
        self._suppress_update = False

        self._update_from_state()

    def _update_from_state(self) -> None:
        """Update the text edit from current LRC state."""
        if self._suppress_update:
            return
        text = self._mw.lrc_state.stringify(self._mw.format_options)
        current = self.text_edit.toPlainText()
        if text != current:
            self.text_edit.setPlainText(text)

        self.ti_input.setText(self._mw.lrc_state.info.get("ti", ""))
        self.ar_input.setText(self._mw.lrc_state.info.get("ar", ""))
        self.al_input.setText(self._mw.lrc_state.info.get("al", ""))

    def _parse_current_text(self) -> None:
        """Parse the text edit content into the state manager."""
        text = self.text_edit.toPlainText()
        self._suppress_update = True
        self._mw.lrc_state.parse(text, self._mw.trim_options)
        self._suppress_update = False

    def _on_info_changed(self, name: str, value: str) -> None:
        self._mw.lrc_state.set_info(name, value)

    def _on_upload_text(self) -> None:
        default_dir = self._mw.config.get_default_browse_dir()
        last_path = self._mw.config.get_last_lrc_path()
        if last_path and os.path.exists(os.path.dirname(last_path)):
            start_dir = os.path.dirname(last_path)
        elif default_dir and os.path.exists(default_dir):
            start_dir = default_dir
        else:
            start_dir = ""

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "打开歌词文件",
            start_dir,
            "歌词文件 (*.lrc *.txt);;所有文件 (*)",
        )
        if file_path:
            try:
                self._mw.load_lyric_file(file_path)
            except (OSError, UnicodeError) as e:
                QMessageBox.warning(self, "错误", f"加载文件失败：{e}")

    def _on_copy(self) -> None:
        self.text_edit.selectAll()
        self.text_edit.copy()
        cursor = self.text_edit.textCursor()
        cursor.clearSelection()
        self.text_edit.setTextCursor(cursor)

    def _on_download(self) -> None:
        info = self._mw.lrc_state.info
        parts = []
        for key in ("ti", "ar"):
            v = info.get(key)
            if v:
                parts.append(v)
        if not parts:
            parts.append(info.get("al", "lyrics"))
        filename = " - ".join(parts) + ".lrc"
        import re
        filename = re.sub(r'[<>:"/\\|?*]', "_", filename).strip()

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "保存歌词",
            filename,
            "LRC 文件 (*.lrc);;文本文件 (*.txt);;所有文件 (*)",
        )
        if file_path:
            text = self._mw.lrc_state.stringify(self._mw.format_options)
            try:
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(text)
            except Exception as e:
                QMessageBox.warning(self, "错误", f"保存文件失败：{e}")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_from_state()

    def eventFilter(self, obj, event):
        """Parse text when text edit loses focus."""
        from PyQt6.QtCore import QEvent
        if obj is self.text_edit and event.type() == QEvent.Type.FocusOut:
            self._parse_current_text()
        return super().eventFilter(obj, event)
