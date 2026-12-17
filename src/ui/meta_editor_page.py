"""Meta information editor page — edit audio file metadata (ID3 / Vorbis tags)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from PyQt6.QtCore import QRect, Qt, QTimer, QUrl
from PyQt6.QtGui import (
    QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import mutagen
from mutagen.id3 import (
    APIC, COMM, ID3, TALB, TCOM, TCON, TDRC, TEXT, TIT2, TPE1, TPE2, TYER,
)

from ..core.constants import PageRoute
from .metadata_suggest import MetadataSuggestionBinder, MetadataVocabulary

if TYPE_CHECKING:
    from .main_window import MainWindow


_TEXT_FIELDS: list[tuple[str, str, str]] = [
    ("title",       "歌名",       "歌曲名称"),
    ("artist",      "歌手",       "演唱者"),
    ("album",       "专辑",       "所属专辑"),
    ("albumartist", "专辑歌手",   "专辑的表演者"),
    ("lyricist",    "词作者",     "作词人"),
    ("composer",    "作曲者",     "作曲人"),
    ("year",        "年份",       "发行年份，如 2024"),
    ("genre",       "流派",       "音乐风格"),
    ("comment",     "备注",       "附加说明"),
]


CROP_RECT = "rect"
CROP_SQUARE = "square"
CROP_CIRCLE = "circle"


class CoverCropDialog(QDialog):
    """Dialog for cropping a cover image before embedding."""

    def __init__(
        self, image_path: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("裁剪封面图片")
        self.setMinimumSize(520, 440)
        self.resize(600, 520)

        from ..core.cover_art import read_cover_image
        self._image = read_cover_image(image_path)
        if self._image is None:
            QMessageBox.warning(self, "封面图片", "无法读取图片，或图片文件超过 128 MB。")
            self.reject()
            return

        self._crop_mode = CROP_RECT
        self._result_data: bytes | None = None
        self._result_mime = "image/png"
        self._was_cropped = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self._preview = _CropPreview(self._image)
        self._preview.setMinimumHeight(260)
        layout.addWidget(self._preview, stretch=1)

        mode_layout = QHBoxLayout()
        mode_layout.setSpacing(16)

        self._mode_group = QButtonGroup(self)

        self._rect_radio = QRadioButton("矩形")
        self._square_radio = QRadioButton("方形")
        self._circle_radio = QRadioButton("圆形")

        self._mode_group.addButton(self._rect_radio, 0)
        self._mode_group.addButton(self._square_radio, 1)
        self._mode_group.addButton(self._circle_radio, 2)

        self._rect_radio.setChecked(True)
        self._mode_group.idClicked.connect(self._on_mode_changed)

        mode_layout.addWidget(QLabel("裁剪模式："))
        mode_layout.addWidget(self._rect_radio)
        mode_layout.addWidget(self._square_radio)
        mode_layout.addWidget(self._circle_radio)
        mode_layout.addStretch()

        layout.addLayout(mode_layout)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok
        )
        btn_box.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        btn_box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btn_box.accepted.connect(self._on_accept)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _on_mode_changed(self, idx: int) -> None:
        modes = {0: CROP_RECT, 1: CROP_SQUARE, 2: CROP_CIRCLE}
        self._crop_mode = modes.get(idx, CROP_RECT)
        self._preview.set_crop_mode(self._crop_mode)

    def _on_accept(self) -> None:
        """Crop the image according to the current selection and mode."""
        was_cropped = False
        cropped = self._image
        crop = self._preview.get_image_crop_rect()
        if crop is not None:
            x, y, w, h = crop
            if w > 0 and h > 0:
                if self._crop_mode in (CROP_SQUARE, CROP_CIRCLE):
                    size = min(w, h)
                    cx = x + (w - size) // 2
                    cy = y + (h - size) // 2
                    cropped = self._image.copy(cx, cy, size, size)
                else:
                    cropped = self._image.copy(x, y, w, h)

                was_cropped = True

                if self._crop_mode == CROP_CIRCLE:
                    s = cropped.width()
                    result = QImage(s, s, QImage.Format.Format_ARGB32)
                    result.fill(Qt.GlobalColor.transparent)

                    painter = QPainter(result)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    path = QPainterPath()
                    path.addEllipse(0, 0, s, s)
                    painter.setClipPath(path)
                    painter.drawImage(0, 0, cropped)
                    painter.end()

                    cropped = result

        try:
            from ..core.cover_art import encode_cover_image
            self._result_data, self._result_mime = encode_cover_image(cropped)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "封面图片", str(error))
            return
        self._was_cropped = was_cropped
        self.accept()

    def get_result(self) -> tuple[bytes, str]:
        """Return (image_bytes, mime_type) after the dialog is accepted."""
        return self._result_data or b"", self._result_mime

    @property
    def was_cropped(self) -> bool:
        """True when the user drew a real crop box before confirming."""
        return self._was_cropped


class _CropPreview(QWidget):
    """Interactive image crop preview widget."""

    _OVERLAY = QColor(0, 0, 0, 140)
    _BORDER = QColor(255, 255, 255, 220)
    _HANDLE_COLOR = QColor(255, 255, 255)

    def __init__(self, image: QImage, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image = image
        self._crop_mode = CROP_RECT
        self._crop_rect: QRect | None = None
        self._dragging = False
        self._drag_mode = ""
        self._drag_corner = ""
        self._drag_anchor: QRect | None = None
        self._drag_origin: None = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_crop_mode(self, mode: str) -> None:
        self._crop_mode = mode
        self.update()

    def get_image_crop_rect(self) -> tuple[int, int, int, int] | None:
        """Convert widget-space crop rect to image-space (x, y, w, h)."""
        if self._crop_rect is None:
            return None
        img_rect = self._image_display_rect()
        if img_rect.width() <= 0 or img_rect.height() <= 0:
            return None
        sx = self._image.width() / img_rect.width()
        sy = self._image.height() / img_rect.height()
        r = self._crop_rect
        return (
            int((r.x() - img_rect.x()) * sx),
            int((r.y() - img_rect.y()) * sy),
            int(r.width() * sx),
            int(r.height() * sy),
        )

    def _image_display_rect(self) -> QRect:
        """Return the rectangle where the image is drawn (centered, keeping AR)."""
        if self._image.isNull():
            return QRect()
        iw, ih = self._image.width(), self._image.height()
        ww, wh = self.width(), self.height()
        if ww <= 0 or wh <= 0:
            return QRect()
        scale = min(ww / iw, wh / ih)
        dw, dh = int(iw * scale), int(ih * scale)
        dx = (ww - dw) // 2
        dy = (wh - dh) // 2
        return QRect(dx, dy, dw, dh)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        img_rect = self._image_display_rect()
        if img_rect.isValid():
            painter.drawImage(img_rect, self._image)

        if self._crop_rect is not None and self._crop_rect.isValid():
            r = self._crop_rect.normalized()

            painter.setBrush(self._OVERLAY)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(0, 0, self.width(), r.top())
            painter.drawRect(
                0, r.bottom() + 1, self.width(),
                self.height() - r.bottom() - 1,
            )
            painter.drawRect(0, r.top(), r.left(), r.height())
            painter.drawRect(
                r.right() + 1, r.top(),
                self.width() - r.right() - 1, r.height(),
            )

            pen = QPen(self._BORDER, 1.5, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            if self._crop_mode == CROP_CIRCLE:
                painter.drawEllipse(r)
            else:
                painter.drawRect(r)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._HANDLE_COLOR)
            hs = 7
            corners = [
                (r.left(), r.top()), (r.right(), r.top()),
                (r.left(), r.bottom()), (r.right(), r.bottom()),
            ]
            for cx, cy in corners:
                painter.drawRect(cx - hs // 2, cy - hs // 2, hs, hs)

    _HANDLE_HIT = 10

    def _hit_corner(self, pos, r: QRect) -> str:
        """Return corner name ('tl','tr','bl','br') if *pos* is near one."""
        rn = r.normalized()
        for name, (cx, cy) in [
            ("tl", (rn.left(), rn.top())),
            ("tr", (rn.right(), rn.top())),
            ("bl", (rn.left(), rn.bottom())),
            ("br", (rn.right(), rn.bottom())),
        ]:
            if abs(pos.x() - cx) <= self._HANDLE_HIT and abs(pos.y() - cy) <= self._HANDLE_HIT:
                return name
        return ""

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return

        pos = event.position().toPoint()

        if self._crop_rect is not None and self._crop_rect.isValid():
            corner = self._hit_corner(pos, self._crop_rect)
            if corner:
                self._drag_mode = "resize"
                self._drag_corner = corner
                self._drag_anchor = QRect(self._crop_rect)
                self._drag_origin = pos
                self._dragging = True
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                return
            if self._crop_rect.normalized().contains(pos):
                self._drag_mode = "move"
                self._drag_anchor = QRect(self._crop_rect)
                self._drag_origin = pos
                self._dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                return

        self._drag_mode = "draw"
        self._crop_rect = QRect(pos, pos)
        self._dragging = True
        self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseMoveEvent(self, event) -> None:
        pos = event.position().toPoint()

        if not self._dragging:
            if self._crop_rect is not None and self._crop_rect.isValid():
                if self._hit_corner(pos, self._crop_rect):
                    self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                elif self._crop_rect.normalized().contains(pos):
                    self.setCursor(Qt.CursorShape.OpenHandCursor)
                else:
                    self.setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
            return

        img_rect = self._image_display_rect()

        if self._drag_mode == "draw":
            start = self._crop_rect.topLeft()
            end = pos
            end.setX(max(img_rect.left(), min(img_rect.right(), end.x())))
            end.setY(max(img_rect.top(), min(img_rect.bottom(), end.y())))
            dx = end.x() - start.x()
            dy = end.y() - start.y()
            if self._crop_mode in (CROP_SQUARE, CROP_CIRCLE):
                size = min(abs(dx), abs(dy))
                dx = size if dx >= 0 else -size
                dy = size if dy >= 0 else -size
            self._crop_rect = QRect(start.x(), start.y(), dx, dy)

        elif self._drag_mode == "move":
            delta = pos - self._drag_origin
            r = self._drag_anchor.normalized()
            new_x = r.x() + delta.x()
            new_y = r.y() + delta.y()
            new_x = max(img_rect.left(), min(img_rect.right() - r.width(), new_x))
            new_y = max(img_rect.top(), min(img_rect.bottom() - r.height(), new_y))
            self._crop_rect = QRect(new_x, new_y, r.width(), r.height())

        elif self._drag_mode == "resize":
            r = self._drag_anchor.normalized()
            delta = pos - self._drag_origin
            corner = self._drag_corner

            new_rect = QRect(r)

            if "l" in corner:
                new_rect.setLeft(
                    max(img_rect.left(),
                        min(r.right() - 10, r.left() + delta.x()))
                )
            else:
                new_rect.setRight(
                    min(img_rect.right(),
                        max(r.left() + 10, r.right() + delta.x()))
                )

            if "t" in corner:
                new_rect.setTop(
                    max(img_rect.top(),
                        min(r.bottom() - 10, r.top() + delta.y()))
                )
            else:
                new_rect.setBottom(
                    min(img_rect.bottom(),
                        max(r.top() + 10, r.bottom() + delta.y()))
                )

            if self._crop_mode in (CROP_SQUARE, CROP_CIRCLE):
                rn = new_rect.normalized()
                size = min(rn.width(), rn.height())
                if "l" in corner:
                    new_rect.setLeft(new_rect.right() - size)
                else:
                    new_rect.setRight(new_rect.left() + size)
                if "t" in corner:
                    new_rect.setTop(new_rect.bottom() - size)
                else:
                    new_rect.setBottom(new_rect.top() + size)

            self._crop_rect = new_rect

        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._dragging = False
        self._drag_mode = ""
        pos = event.position().toPoint()
        if self._crop_rect is not None:
            r = self._crop_rect.normalized()
            if r.width() < 10 or r.height() < 10:
                self._crop_rect = None
                self.setCursor(Qt.CursorShape.CrossCursor)
            elif self._hit_corner(pos, self._crop_rect):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif r.contains(pos):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()


class MetaEditorPage(QScrollArea):
    """Scrollable audio-metadata editor page."""

    def __init__(self, main_window: "MainWindow") -> None:
        super().__init__()
        self._mw = main_window

        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        self.setWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        heading = QVBoxLayout()
        heading.setSpacing(4)
        title = QLabel("元信息")
        title.setProperty("uiRole", "pageTitle")
        heading.addWidget(title)
        subtitle = QLabel("编辑当前音频的文件名、标签与封面。")
        subtitle.setProperty("uiRole", "pageSubtitle")
        heading.addWidget(subtitle)
        layout.addLayout(heading)

        self._no_audio_label = QFrame()
        self._no_audio_label.setProperty("uiRole", "panel")
        empty_layout = QVBoxLayout(self._no_audio_label)
        empty_layout.setContentsMargins(18, 30, 18, 30)
        empty_layout.setSpacing(6)
        empty_title = QLabel("尚未载入音频")
        empty_title.setProperty("uiRole", "sectionTitle")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_title)
        empty_detail = QLabel("从媒体库打开一首歌曲，或把音频文件拖到窗口底部。")
        empty_detail.setProperty("uiRole", "pageSubtitle")
        empty_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_detail.setWordWrap(True)
        empty_layout.addWidget(empty_detail)
        layout.addWidget(self._no_audio_label)

        self._editor = QWidget()
        self._editor.setObjectName("metaEditorSurface")
        editor_layout = QVBoxLayout(self._editor)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(0)

        main_split = QHBoxLayout()
        main_split.setSpacing(30)

        # Cover column: no card chrome, just artwork and quiet actions.
        cover_column = QWidget()
        cover_column.setObjectName("metaCoverColumn")
        self._cover_column = cover_column
        cover_vlayout = QVBoxLayout(cover_column)
        cover_vlayout.setContentsMargins(0, 2, 0, 0)
        cover_vlayout.setSpacing(12)
        cover_title = QLabel("封面图片")
        cover_title.setProperty("uiRole", "sectionTitle")
        cover_vlayout.addWidget(cover_title)

        picsize = 240

        self._cover_thumbnail = QPushButton("无封面")
        self._cover_thumbnail.setObjectName("metaCoverWell")
        self._cover_thumbnail.setFixedSize(picsize, picsize)
        self._cover_thumbnail.setIconSize(self._cover_thumbnail.size())
        self._cover_thumbnail.setFlat(True)
        self._cover_thumbnail.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cover_thumbnail.setAccessibleName("更换封面图片")
        self._cover_thumbnail.setToolTip("点击更换封面图片")
        self._cover_thumbnail.clicked.connect(self._on_browse_cover)
        cover_vlayout.addWidget(self._cover_thumbnail)

        self._cover_info = QLabel("")
        self._cover_info.setProperty("uiRole", "pageSubtitle")
        self._cover_info.setWordWrap(True)
        self._cover_info.setMaximumWidth(picsize)
        cover_vlayout.addWidget(self._cover_info)

        cover_actions = QHBoxLayout()
        cover_actions.setSpacing(2)
        browse_cover_btn = QPushButton("选择图片…")
        browse_cover_btn.setProperty("uiRole", "quiet")
        browse_cover_btn.clicked.connect(self._on_browse_cover)
        cover_actions.addWidget(browse_cover_btn)

        clear_cover_btn = QPushButton("清除")
        clear_cover_btn.setProperty("uiRole", "quiet")
        clear_cover_btn.clicked.connect(self._on_clear_cover)
        cover_actions.addWidget(clear_cover_btn)
        cover_actions.addStretch()
        cover_vlayout.addLayout(cover_actions)
        cover_vlayout.addStretch()
        cover_column.setFixedWidth(picsize + 4)
        main_split.addWidget(cover_column, 0, Qt.AlignmentFlag.AlignTop)

        divider = QFrame()
        divider.setObjectName("metaDivider")
        divider.setFixedWidth(1)
        main_split.addWidget(divider)

        # Tag column: flat section with two-column fields.
        form_column = QWidget()
        form_column.setObjectName("metaFormColumn")
        form_layout = QVBoxLayout(form_column)
        form_layout.setContentsMargins(0, 2, 0, 2)
        form_layout.setSpacing(18)

        form_heading = QHBoxLayout()
        text_title = QLabel("基本信息")
        text_title.setProperty("uiRole", "sectionTitle")
        form_heading.addWidget(text_title)
        form_heading.addStretch()
        self._save_btn = QPushButton("保存到音频文件")
        self._save_btn.setProperty("uiRole", "primary")
        self._save_btn.clicked.connect(self._on_save)
        form_heading.addWidget(self._save_btn)
        form_layout.addLayout(form_heading)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(13)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self._filename_input = QLineEdit()
        self._filename_input.setPlaceholderText("重命名音频文件（不含扩展名）")
        grid.addWidget(self._field_label("文件名"), 0, 0)
        grid.addWidget(self._filename_input, 0, 1, 1, 3)

        self._inputs: dict[str, QLineEdit] = {}
        for key, _label, placeholder in _TEXT_FIELDS:
            field = QLineEdit()
            field.setPlaceholderText(placeholder)
            self._inputs[key] = field

        pairs = (("title", "artist"), ("album", "albumartist"),
                 ("lyricist", "composer"), ("year", "genre"))
        labels = {key: label for key, label, _hint in _TEXT_FIELDS}
        for row, (left, right) in enumerate(pairs, start=1):
            grid.addWidget(self._field_label(labels[left]), row, 0)
            grid.addWidget(self._inputs[left], row, 1)
            grid.addWidget(self._field_label(labels[right]), row, 2)
            grid.addWidget(self._inputs[right], row, 3)
        note_row = len(pairs) + 1
        grid.addWidget(self._field_label(labels["comment"]), note_row, 0)
        grid.addWidget(self._inputs["comment"], note_row, 1, 1, 3)
        form_layout.addLayout(grid)
        form_layout.addStretch()

        main_split.addWidget(form_column, 1)
        editor_layout.addLayout(main_split)

        layout.addWidget(self._editor)
        layout.addStretch()

        self._suggestions = MetadataSuggestionBinder(self._inputs, self)
        self._last_audio_path: str = ""
        # While a metadata write is in flight the source is deliberately
        # released and reloaded; ignore those transient source-change signals.
        self._saving = False
        self._mw.audio_manager.current_source_changed.connect(self._on_source_changed)
        self._mw.audio_manager.file_metadata_changed.connect(self._invalidate_metadata)
        self._refresh()

    def _field_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setProperty("uiRole", "pageSubtitle")
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        label.setMinimumWidth(64)
        return label

    def _labelled_row(self, text: str, widget: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        row.addWidget(self._field_label(text))
        row.addWidget(widget, 1)
        return row

    # ── Metadata suggestions ───────────────────────────────────────────────
    def _reload_metadata_vocabulary(self) -> None:
        """Rebuild candidates from the scanned library (playlist page is freshest)."""
        songs: list[dict] = []
        page = self._mw.content_stack._pages.get(PageRoute.PLAYLIST)
        if page is not None and hasattr(page, "get_all_songs"):
            songs = page.get_all_songs()
        if not songs:
            songs = self._mw.config.get_playlist_cache().get("songs", [])
        self._suggestions.set_vocabulary(MetadataVocabulary(songs))

    def showEvent(self, event) -> None:
        """Refresh form when the page becomes visible."""
        super().showEvent(event)
        self._refresh()
        self._reload_metadata_vocabulary()

    def _refresh(self) -> None:
        """Re-read audio tags and populate the form."""
        path = self._mw.audio_manager.local_path
        if not path or not os.path.isfile(path):
            self._editor.hide()
            self._no_audio_label.show()
            self._last_audio_path = ""
            return

        self._editor.show()
        self._no_audio_label.hide()

        if path == self._last_audio_path:
            return
        self._last_audio_path = path

        stem, _ = os.path.splitext(os.path.basename(path))
        self._filename_input.setText(stem)
        self._clear_form()
        self._load_from_audio(path)

    def _load_from_audio(self, path: str) -> None:
        """Read metadata from *path* using mutagen and fill the form."""
        try:
            audio = mutagen.File(path)
        except Exception:
            self._mw.toast_overlay.show_toast("warning", "无法读取音频文件元信息")
            return

        if audio is None:
            self._clear_form()
            return

        tags = getattr(audio, "tags", None)

        if isinstance(tags, ID3):
            self._inputs["title"].setText(
                _id3_text(tags, TIT2)
            )
            self._inputs["artist"].setText(
                _id3_text(tags, TPE1)
            )
            self._inputs["album"].setText(
                _id3_text(tags, TALB)
            )
            self._inputs["albumartist"].setText(
                _id3_text(tags, TPE2)
            )
            self._inputs["lyricist"].setText(
                _id3_text(tags, TEXT)
            )
            self._inputs["composer"].setText(
                _id3_text(tags, TCOM)
            )
            self._inputs["year"].setText(
                _id3_text(tags, TDRC) or _id3_text(tags, TYER)
            )
            self._inputs["genre"].setText(
                _id3_text(tags, TCON)
            )
            self._inputs["comment"].setText(
                _id3_comment(tags)
            )

            apic = tags.getall("APIC")
            if apic:
                self._cover_data = apic[0].data
                self._cover_mime = apic[0].mime
                self._show_cover_from_data(self._cover_data)
                desc = apic[0].desc or ""
                info = f"{apic[0].mime}"
                if desc:
                    info += f"\n{desc}"
                self._cover_info.setText(info)
            else:
                self._cover_data = None
                self._cover_mime = ""
                self._cover_thumbnail.setIcon(QIcon())
                self._cover_thumbnail.setText("无封面")
                self._cover_info.setText("")

        elif tags is not None:
            self._inputs["title"].setText(
                _vc_text(tags, "title")
            )
            self._inputs["artist"].setText(
                _vc_text(tags, "artist")
            )
            self._inputs["album"].setText(
                _vc_text(tags, "album")
            )
            self._inputs["albumartist"].setText(
                _vc_text(tags, "albumartist")
            )
            self._inputs["lyricist"].setText(
                _vc_text(tags, "lyricist")
            )
            self._inputs["composer"].setText(
                _vc_text(tags, "composer")
            )
            self._inputs["year"].setText(
                _vc_text(tags, "date")
            )
            self._inputs["genre"].setText(
                _vc_text(tags, "genre")
            )
            self._inputs["comment"].setText(
                _vc_text(tags, "comment") or _vc_text(tags, "description")
            )

            pics = getattr(audio, "pictures", None)
            if pics:
                self._cover_data = pics[0].data
                self._cover_mime = pics[0].mime
                self._show_cover_from_data(self._cover_data)
                desc = pics[0].desc or ""
                info = f"{pics[0].mime}  {pics[0].type}"
                if desc:
                    info += f"\n{desc}"
                self._cover_info.setText(info)
            else:
                self._cover_data = None
                self._cover_mime = ""
                self._cover_thumbnail.setIcon(QIcon())
                self._cover_thumbnail.setText("无封面")
                self._cover_info.setText("")

        else:
            self._clear_form()

    def _save_to_audio(self, path: str) -> bool:
        """Write metadata back to *path* while preserving the original on failure."""
        from ..core.cover_art import MAX_EMBEDDED_BYTES

        if self._cover_data and len(self._cover_data) > MAX_EMBEDDED_BYTES:
            raise ValueError("封面超过 8 MB，已取消写入以免音频文件异常膨胀")
        import tempfile
        import shutil

        audio = mutagen.File(path)
        if audio is None:
            QMessageBox.warning(self, "错误", "不支持的音频格式，无法写入元信息")
            return False

        tags = getattr(audio, "tags", None)
        if tags is None:
            try:
                audio.add_tags()
                tags = audio.tags
            except Exception:
                QMessageBox.warning(self, "错误", "无法为此文件创建标签")
                return False

        if isinstance(tags, ID3):
            _set_id3_text(tags, TIT2, self._inputs["title"].text())
            _set_id3_text(tags, TPE1, self._inputs["artist"].text())
            _set_id3_text(tags, TALB, self._inputs["album"].text())
            _set_id3_text(tags, TPE2, self._inputs["albumartist"].text())
            _set_id3_text(tags, TEXT, self._inputs["lyricist"].text())
            _set_id3_text(tags, TCOM, self._inputs["composer"].text())

            year = self._inputs["year"].text().strip()
            tags.delall("TDRC")
            tags.delall("TYER")
            if year:
                try:
                    tags.add(TDRC(encoding=3, text=year))
                except Exception:
                    tags.add(TYER(encoding=3, text=year))

            _set_id3_text(tags, TCON, self._inputs["genre"].text())

            comment = self._inputs["comment"].text().strip()
            tags.delall("COMM")
            if comment:
                tags.add(
                    COMM(encoding=3, lang="zho", desc="", text=comment)
                )

            tags.delall("APIC")
            if self._cover_data:
                tags.add(
                    APIC(
                        encoding=3,
                        mime=self._cover_mime,
                        type=3,
                        desc="cover",
                        data=self._cover_data,
                    )
                )

            return self._save_audio_atomically(audio, path)

        if hasattr(tags, "get"):
            _set_vc_text(tags, "title", self._inputs["title"].text())
            _set_vc_text(tags, "artist", self._inputs["artist"].text())
            _set_vc_text(tags, "album", self._inputs["album"].text())
            _set_vc_text(tags, "albumartist", self._inputs["albumartist"].text())
            _set_vc_text(tags, "lyricist", self._inputs["lyricist"].text())
            _set_vc_text(tags, "composer", self._inputs["composer"].text())
            _set_vc_text(tags, "date", self._inputs["year"].text())
            _set_vc_text(tags, "genre", self._inputs["genre"].text())
            _set_vc_text(tags, "comment", self._inputs["comment"].text())

            if hasattr(audio, "clear_pictures") and hasattr(audio, "add_picture"):
                audio.clear_pictures()
                if self._cover_data:
                    from mutagen.flac import Picture
                    pic = Picture()
                    pic.type = 3
                    pic.mime = self._cover_mime
                    pic.desc = "cover"
                    pic.data = self._cover_data
                    audio.add_picture(pic)

            return self._save_audio_atomically(audio, path)

        QMessageBox.warning(self, "错误", "不支持的音频格式，无法写入元信息")
        return False

    @staticmethod
    def _save_audio_atomically(audio, path: str) -> bool:
        """Write through a same-volume temporary file and replace on success."""
        import tempfile
        import shutil
        from pathlib import Path

        source = Path(path)
        fd, temporary = tempfile.mkstemp(prefix=f".{source.stem}-", suffix=source.suffix, dir=source.parent)
        os.close(fd)
        try:
            shutil.copy2(path, temporary)
            staged = mutagen.File(temporary)
            if staged is None:
                raise OSError("无法打开临时音频文件")
            staged.tags = audio.tags
            if hasattr(audio, "pictures") and hasattr(staged, "clear_pictures"):
                staged.clear_pictures()
                for picture in audio.pictures:
                    staged.add_picture(picture)
            staged.save()
            try:
                os.replace(temporary, path)
            except PermissionError:
                # Windows may deny renaming a file currently held open by QMediaPlayer.
                # Mutagen's format-specific writer can update ID3/Vorbis tags in place.
                audio.save()
            return True
        finally:
            try:
                if os.path.exists(temporary):
                    os.remove(temporary)
            except OSError:
                pass

    def _clear_form(self) -> None:
        """Reset all inputs to empty."""
        for inp in self._inputs.values():
            inp.clear()
        self._cover_thumbnail.setIcon(QIcon())
        self._cover_thumbnail.setText("无封面")
        self._cover_info.setText("")
        self._cover_data = None
        self._cover_mime = ""

    def _set_cover_button_icon(self, data: bytes | None) -> None:
        """Update the cover thumbnail button with the given image data."""
        if data:
            from ..core.cover_art import read_cover_image
            image = read_cover_image(data)
            pixmap = QPixmap.fromImage(image) if image is not None else QPixmap()
            if not pixmap.isNull():
                side = max(64, self._cover_thumbnail.width() - 12)
                mode = (
                    Qt.AspectRatioMode.IgnoreAspectRatio
                    if pixmap.width() == pixmap.height()
                    else Qt.AspectRatioMode.KeepAspectRatio
                )
                pixmap = pixmap.scaled(
                    side, side,
                    mode,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._cover_thumbnail.setIcon(QIcon(pixmap))
                self._cover_thumbnail.setIconSize(pixmap.size())
                self._cover_thumbnail.setText("")
                return
        self._cover_thumbnail.setIcon(QIcon())
        self._cover_thumbnail.setText("无封面")

    def _resize_cover(self) -> None:
        """Scale the artwork with the available page height."""
        if not hasattr(self, "_cover_thumbnail"):
            return
        available = self.viewport().height() - 260
        side = max(220, min(380, available))
        if self._cover_thumbnail.width() != side:
            self._cover_thumbnail.setFixedSize(side, side)
            self._cover_info.setMaximumWidth(side)
            self._cover_column.setFixedWidth(side + 4)
            if getattr(self, "_cover_data", None):
                self._set_cover_button_icon(self._cover_data)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_cover()

    def _show_cover_from_data(self, data: bytes) -> None:
        """Display cover art from raw image bytes."""
        self._set_cover_button_icon(data)

    def _on_browse_cover(self) -> None:
        """Browse for a cover art image file, then open crop dialog."""
        default_dir = self._mw.config.get_default_cover_browse_dir()
        if not default_dir or not os.path.exists(default_dir):
            default_dir = self._mw.config.get_default_browse_dir()

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择封面图片",
            default_dir,
            "图片文件 (*.jpg *.jpeg *.png *.bmp *.gif *.webp);;所有文件 (*)",
        )
        if not file_path:
            return

        crop_dialog = CoverCropDialog(file_path, self)
        if crop_dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._cover_data, self._cover_mime = crop_dialog.get_result()
        if not self._cover_data:
            QMessageBox.warning(self, "错误", "裁剪图片失败")
            return

        self._show_cover_from_data(self._cover_data)
        size_kb = len(self._cover_data) // 1024
        mark = "已裁剪" if crop_dialog.was_cropped else "原图"
        self._cover_info.setText(
            f"{os.path.basename(file_path)}\n{size_kb} KB\n({mark})"
        )

    def _on_clear_cover(self) -> None:
        """Remove the cover art."""
        self._cover_data = None
        self._cover_mime = ""
        self._cover_thumbnail.setIcon(QIcon())
        self._cover_thumbnail.setText("无封面")
        self._cover_info.setText("")

    def _on_source_changed(self) -> None:
        if self._saving:
            return
        path = self._mw.audio_manager.local_path
        if path and path == self._last_audio_path:
            # Same file reloaded (lyric/tag write): the form already matches it.
            return
        self._invalidate_metadata()
        self._refresh()

    def _invalidate_metadata(self) -> None:
        self._last_audio_path = ""

    def _notify_playlist(self, old_path: str, new_path: str) -> None:
        """Tell the playlist page to refresh a song's metadata."""
        try:
            from ..core.constants import PageRoute
            playlist_page = self._mw.content_stack._pages.get(PageRoute.PLAYLIST)
            if playlist_page is not None and hasattr(playlist_page, "refresh_song"):
                playlist_page.refresh_song(old_path, new_path)
        except Exception:
            pass

    def _on_save(self) -> None:
        """Write the form values to the audio file, renaming the file if the name changed."""
        audio = self._mw.audio_manager
        path = audio.local_path
        if not path:
            self._mw.toast_overlay.show_toast("warning", "请先载入音频文件")
            return

        new_stem = self._filename_input.text().strip()
        if not new_stem:
            self._mw.toast_overlay.show_toast(
                "warning", "文件名不能为空"
            )
            return

        if path != self._last_audio_path:
            # A lyric write may have reloaded the same file; re-read it and go on
            # silently instead of refusing the first click.
            self._refresh()
            if path != self._last_audio_path:
                return

        old_dir = os.path.dirname(path)
        _stem, ext = os.path.splitext(os.path.basename(path))
        new_path = ""
        if new_stem != _stem:
            candidate = os.path.join(old_dir, new_stem + ext)
            if os.path.normpath(candidate) != os.path.normpath(path):
                new_path = candidate
                if os.path.exists(new_path):
                    self._mw.toast_overlay.show_toast(
                        "warning", f"目标文件已存在：{new_stem}{ext}"
                    )
                    return

        was_playing = not audio.paused
        position = audio.current_time
        url = audio.src or QUrl.fromLocalFile(path).toString()
        selected_row = self._mw.lrc_state.select_index
        bookmarks_before = set(self._mw.lrc_state.bookmarks)

        self._saving = True
        self._mw._quiet_transaction = True
        saved = False
        final_path = path
        rename_error = ""
        try:
            # Commit any inline lyric edit and quietly embed pending lyric changes
            # before releasing the audio file. No transient checkpoint bookmark is
            # added: the user is not leaving the song.
            source = self._mw.lyric_source_path
            if source and os.path.normcase(os.path.abspath(source)) == os.path.normcase(
                os.path.abspath(path)
            ):
                if not self._mw.persist_lyric_before_replace(
                    reload_audio=False, checkpoint=False
                ):
                    return
            if audio.src:
                audio.release_current_source()
            saved = self._save_to_audio_with_retry(path)
            if saved and new_path:
                # Rename inside the released window, before the decoder reopens
                # the old path (otherwise Windows refuses with WinError 32).
                try:
                    self._rename_with_retry(path, new_path)
                except OSError as error:
                    rename_error = str(error)
                else:
                    final_path = new_path
                    self._mw.audio_renamed(path, new_path)
                    self._mw.config.remember_mp3_path(new_path)
        except Exception as error:
            self._mw.toast_overlay.show_toast("warning", f"元信息保存失败：{error}")
            saved = False
        finally:
            self._mw._quiet_transaction = False
            reload_url = QUrl.fromLocalFile(final_path).toString()
            audio.reload_after_file_change(reload_url, position, was_playing)
            self._saving = False
        if not saved:
            return

        self._mw.audio_manager.notify_file_metadata_changed(final_path)
        self._last_audio_path = final_path  # This form already contains the saved values.
        self._notify_playlist(path, final_path if final_path != path else "")
        self._restore_lyric_position(selected_row)
        self._drop_transient_bookmarks(final_path, bookmarks_before)
        if final_path != path:
            self._mw.toast_overlay.show_toast(
                "success", f"元信息已保存，并重命名为：{os.path.basename(final_path)}"
            )
        elif rename_error:
            self._mw.toast_overlay.show_toast(
                "warning", f"元信息已保存，但重命名失败：{rename_error}"
            )
        else:
            self._mw.toast_overlay.show_toast("success", "元信息已保存到音频文件")

    def _rename_with_retry(self, old_path: str, new_path: str) -> None:
        """Rename once the OS has dropped the decoder's handle on the old file."""
        import time

        for attempt in range(15):
            try:
                os.rename(old_path, new_path)
                return
            except OSError:
                if attempt == 14:
                    raise
                time.sleep(min(0.05 * (attempt + 1), 0.25))

    def _save_to_audio_with_retry(self, path: str) -> bool:
        """Write tags, letting a just-released decoder handle close first."""
        import time

        last_error: Exception | None = None
        for attempt in range(4):
            try:
                if self._save_to_audio(path):
                    return True
                return False
            except OSError as error:
                last_error = error
                if attempt < 3:
                    time.sleep(0.06 * (attempt + 1))
        if last_error is not None:
            raise last_error
        return False

    def _restore_lyric_position(self, row: int) -> None:
        """Bring the lyric list back to the row being edited after the reload."""
        state = self._mw.lrc_state

        def apply() -> None:
            from ..core.constants import PageRoute

            sync = self._mw.content_stack._pages.get(PageRoute.SYNCHRONIZER)
            if sync is None:
                return
            index = row if 0 <= row < len(state.lyric) else state.select_index
            sync._pending_row_scroll = index
            sync._scroll_to_row(index)

        QTimer.singleShot(0, apply)

    def _drop_transient_bookmarks(self, path: str, bookmarks_before: set[int]) -> None:
        """Remove any bookmark auto-added while saving; the user is still on this row."""
        state = self._mw.lrc_state
        if state.bookmarks == bookmarks_before:
            return
        state.set_bookmarks(bookmarks_before)
        self._mw.config.set_lyric_bookmarks(path, bookmarks_before)
        from ..core.constants import PageRoute

        sync = self._mw.content_stack._pages.get(PageRoute.SYNCHRONIZER)
        if sync is not None:
            sync.refresh_bookmark_state()


def _id3_text(tags: ID3, frame_cls) -> str:
    """Get the first text value from an ID3 text frame, or ''."""
    frame = tags.get(frame_cls.__name__)
    if frame is None:
        return ""
    return str(frame.text[0]) if frame.text else ""


def _id3_comment(tags: ID3) -> str:
    """Get the first comment text, or ''."""
    for key in tags:
        if key.startswith("COMM"):
            frame = tags[key]
            return str(frame.text[0]) if frame.text else ""
    return ""


def _set_id3_text(tags: ID3, frame_cls, value: str) -> None:
    """Set or delete an ID3 text frame."""
    value = value.strip()
    tags.delall(frame_cls.__name__)
    if value:
        tags.add(frame_cls(encoding=3, text=value))


def _vc_text(tags, key: str) -> str:
    """Get the first VorbisComment value for *key*, or ''."""
    try:
        vals = tags.get(key)
        return vals[0] if vals else ""
    except Exception:
        return ""


def _set_vc_text(tags, key: str, value: str) -> None:
    """Set or delete a VorbisComment field."""
    value = value.strip()
    if key in tags:
        del tags[key]
    if value:
        tags[key] = value
