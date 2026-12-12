"""Header navigation bar with page tabs and help button."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QVBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ..core.constants import PageRoute


class HeaderBar(QWidget):
    """Top navigation bar with app title, tab buttons, and help button."""

    page_requested = pyqtSignal(int)
    help_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("headerBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("uiRole", "toolbar")
        self.setAccessibleName("主导航")
        self.setFixedHeight(60)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(20, 0, 16, 0)
        layout.setSpacing(5)

        mark = QLabel("♪")
        mark.setObjectName("appMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(36, 36)
        layout.addWidget(mark)
        identity = QVBoxLayout()
        identity.setContentsMargins(5, 0, 0, 0)
        identity.setSpacing(0)
        identity.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.title_label = QLabel("集成歌曲编辑器")
        self.title_label.setObjectName("appTitle")
        caption = QLabel("MUSIC WORKSPACE")
        caption.setObjectName("appCaption")
        identity.addWidget(self.title_label)
        identity.addWidget(caption)
        layout.addLayout(identity)

        layout.addStretch()

        self._buttons: dict[int, QPushButton] = {}

        tabs = [
            (PageRoute.HOME, "主页"),
            (PageRoute.PLAYLIST, "歌单"),
            (PageRoute.SYNCHRONIZER, "歌词制作"),
            (PageRoute.META_EDITOR, "编辑元信息"),
            (PageRoute.PREFERENCES, "设置"),
        ]

        for route, label in tabs:
            btn = QPushButton(label)
            btn.setObjectName("navTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFlat(True)
            btn.clicked.connect(lambda checked, r=route: self._on_tab_clicked(r))
            layout.addWidget(btn)
            self._buttons[route] = btn

        self._help_btn = QPushButton("?")
        self._help_btn.setObjectName("navTab")
        self._help_btn.setFlat(True)
        self._help_btn.setToolTip("打开帮助（快捷键 ?）")
        self._help_btn.clicked.connect(self.help_requested.emit)
        layout.addWidget(self._help_btn)

        self._buttons[PageRoute.HOME].setChecked(True)
        self._active_route = PageRoute.HOME

    def _on_tab_clicked(self, route: int) -> None:
        for r, btn in self._buttons.items():
            btn.setChecked(r == route)
        self._active_route = route
        self.page_requested.emit(route)

    def set_active(self, route: int) -> None:
        """Programmatically set the active tab."""
        for r, btn in self._buttons.items():
            btn.setChecked(r == route)
        self._active_route = route
