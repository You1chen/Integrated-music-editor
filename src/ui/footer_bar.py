"""Footer bar — audio player container with drag-and-drop support."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QWidget,
)

from ..core.audio_manager import AudioStateData
from ..core.constants import PageRoute

if TYPE_CHECKING:
    from .main_window import MainWindow
    from .audio_controls import AudioControls


class FooterBar(QWidget):
    """Bottom bar hosting the audio player controls and file drops."""

    def __init__(self, main_window: "MainWindow") -> None:
        super().__init__(main_window)
        self.setObjectName("footerBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("uiRole", "toolbar")
        self.setFixedHeight(96)
        self.setAcceptDrops(True)

        self._main_window = main_window

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 5, 18, 5)
        layout.setSpacing(6)

        self.audio_controls: "AudioControls | None" = None

        from PyQt6.QtWidgets import QLabel
        self._placeholder = QLabel("未加载音频")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._placeholder)

    def set_audio_controls(self, controls: "AudioControls") -> None:
        """Set the audio controls widget."""
        layout = self.layout()
        if layout:
            if self._placeholder:
                layout.removeWidget(self._placeholder)
                self._placeholder.hide()
                self._placeholder.deleteLater()
                self._placeholder = None
            layout.addWidget(controls)
        self.audio_controls = controls

    def update_audio_state(self, data: AudioStateData) -> None:
        """Forward audio state changes to the audio controls."""
        if self.audio_controls:
            self.audio_controls.update_state(data)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        urls = event.mimeData().urls()
        if urls:
            file_path = urls[0].toLocalFile()
            if file_path:
                self._handle_file_drop(file_path)

    def _handle_file_drop(self, file_path: str) -> None:
        """Handle a file dropped onto the footer (audio loads, text parses as lyrics)."""
        ext = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ""
        audio_exts = {"mp3", "flac", "wav", "ogg", "m4a", "aac", "wma", "opus"}
        text_exts = {"txt", "lrc"}

        if ext in audio_exts:
            url = QUrl.fromLocalFile(file_path).toString()
            if self._main_window.audio_manager.set_source(url):
                self._main_window.config.remember_mp3_path(file_path)
                self._main_window.config.set_audio_src(url)
        elif ext in text_exts:
            try:
                if self._main_window.load_lyric_file(file_path):
                    self._main_window.content_stack.set_page(PageRoute.EDITOR)
            except (OSError, UnicodeError) as e:
                self._main_window.toast_overlay.show_toast("warning", f"加载文件失败：{e}")
