"""Playlist / media library page — scan folders, tree-browse songs, load audio."""

from __future__ import annotations

import os
from datetime import datetime
from typing import TYPE_CHECKING

from PyQt6.QtCore import (
    QSize,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QPainter, QPalette
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.lrc_parser import parse as parse_lrc

if TYPE_CHECKING:
    from .main_window import MainWindow


class _ScanWorker(QThread):
    """Scan directories recursively for .mp3 files in a background thread."""

    scan_finished = pyqtSignal(list, int, int, int)

    def __init__(
        self,
        root_dirs: list[str],
        existing_songs: list[dict] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._root_dirs = root_dirs
        self._existing_songs = existing_songs

    def run(self) -> None:
        import mutagen

        existing: dict[str, dict] = {}
        if self._existing_songs:
            existing = {
                _norm_path(s["path"]): s
                for s in self._existing_songs
                if s.get("path")
            }
        seen: set[str] = set()
        added = 0
        updated = 0

        songs: list[dict] = []

        for root_dir in self._root_dirs:
            if not os.path.isdir(root_dir):
                continue
            for dirpath, _dirnames, filenames in os.walk(root_dir):
                for fname in filenames:
                    if not fname.lower().endswith(".mp3"):
                        continue
                    full_path = os.path.join(dirpath, fname)
                    key = _norm_path(full_path)

                    try:
                        st = os.stat(full_path)
                    except OSError:
                        continue

                    cached = existing.get(key)

                    if cached is not None and (
                        cached.get("mtime_ns") == st.st_mtime_ns
                        and cached.get("size") == st.st_size
                    ):
                        song = dict(cached)
                        stem = os.path.splitext(full_path)[0]
                        song["has_lrc"] = os.path.isfile(stem + ".lrc")
                        song["unfinished"] = lrc_maybe_unfinished(stem + ".lrc")
                        songs.append(song)
                        seen.add(key)
                        continue

                    try:
                        audio = mutagen.File(full_path)
                    except Exception:
                        continue

                    title = ""
                    artist = ""
                    album = ""
                    albumartist = ""
                    lyricist = ""
                    composer = ""
                    year = ""
                    genre = ""
                    comment = ""
                    duration = 0.0

                    try:
                        tags = getattr(audio, "tags", None)
                    except Exception:
                        tags = None

                    if tags is not None:
                        try:
                            from mutagen.id3 import ID3
                            if isinstance(tags, ID3):
                                t = tags.get("TIT2")
                                if t and t.text:
                                    title = str(t.text[0])
                                a = tags.get("TPE1")
                                if a and a.text:
                                    artist = str(a.text[0])
                                album = _id3_tag_text(tags, "TALB")
                                albumartist = _id3_tag_text(tags, "TPE2")
                                lyricist = _id3_tag_text(tags, "TEXT")
                                composer = _id3_tag_text(tags, "TCOM")
                                year = _id3_tag_text(tags, "TDRC") or _id3_tag_text(tags, "TYER")
                                genre = _id3_tag_text(tags, "TCON")
                                comment = _id3_comment_text(tags)
                            else:
                                title = _first(tags.get("title"))
                                artist = _first(tags.get("artist"))
                                album = _first(tags.get("album"))
                                albumartist = _first(tags.get("albumartist"))
                                lyricist = _first(tags.get("lyricist"))
                                composer = _first(tags.get("composer"))
                                year = _first(tags.get("date")) or _first(tags.get("year"))
                                genre = _first(tags.get("genre"))
                                comment = _first(tags.get("comment")) or _first(tags.get("description"))
                        except Exception:
                            pass

                    if not title:
                        title = os.path.splitext(fname)[0]

                    try:
                        info = getattr(audio, "info", None)
                        if info is not None:
                            duration = round(info.length, 1)
                    except Exception:
                        pass

                    stem = os.path.splitext(full_path)[0]
                    has_lrc = os.path.isfile(stem + ".lrc")

                    songs.append({
                        "path": full_path,
                        "title": title,
                        "artist": artist,
                        "album": album,
                        "albumartist": albumartist,
                        "lyricist": lyricist,
                        "composer": composer,
                        "year": year,
                        "genre": genre,
                        "comment": comment,
                        "duration": duration,
                        "has_lrc": has_lrc,
                        "unfinished": lrc_maybe_unfinished(stem + ".lrc"),
                        "liked": False,
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                    })
                    seen.add(key)
                    if cached is not None:
                        updated += 1
                    else:
                        added += 1

        removed = sum(1 for k in existing if k not in seen)

        songs.sort(key=lambda s: (
            os.path.dirname(s["path"]).lower(),
            s["title"].lower(),
        ))

        self.scan_finished.emit(songs, added, updated, removed)


def _norm_path(p: str) -> str:
    """Normalize a path for use as a dict key (Windows case-insensitive)."""
    return os.path.normcase(os.path.normpath(p))


_ZERO_TIME_EPS = 0.0005
_EMPTY_HINT = "请选择一个音乐文件夹开始扫描"


def lrc_maybe_unfinished(lrc_path: str) -> bool:
    """Return True when the LRC's last lyric line is stamped at 0s or has no stamp.

    Rows and folders only insert new lines with a zero (or inherited) timestamp,
    so a tail of ``[00:00.000]`` lines — or trailing lines without any time tag —
    means the synchronization stopped somewhere in the middle.
    """
    try:
        with open(lrc_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return False

    for line in reversed(parse_lrc(text).lyric):
        if not line.text.strip():
            continue
        return line.time is None or line.time < _ZERO_TIME_EPS
    return False


def song_maybe_unfinished(song: dict) -> bool:
    """Judge a playlist entry by its same-stem ``.lrc`` file."""
    path = song.get("path") or ""
    if not path:
        return False
    return lrc_maybe_unfinished(os.path.splitext(path)[0] + ".lrc")


def _ensure_unfinished_flags(songs: list[dict]) -> None:
    """Backfill ``unfinished`` for caches written before the flag existed."""
    for song in songs:
        if "unfinished" not in song:
            song["unfinished"] = song_maybe_unfinished(song)


def _first(lst) -> str:
    """Safely extract first element from a list, or return ''."""
    try:
        return str(lst[0]) if lst else ""
    except (IndexError, TypeError):
        return ""


def _id3_tag_text(tags, frame_name: str) -> str:
    """Get the first text value from an ID3 frame by name (e.g. 'TALB')."""
    try:
        frame = tags.get(frame_name)
        if frame is not None and frame.text:
            return str(frame.text[0])
    except Exception:
        pass
    return ""


def _id3_comment_text(tags) -> str:
    """Get the first COMM frame's text, or ''."""
    try:
        for key in tags:
            if key.startswith("COMM"):
                frame = tags[key]
                if frame.text:
                    return str(frame.text[0])
    except Exception:
        pass
    return ""


def _migrate_root_dir(cache: dict) -> str:
    """Return the cached root directory, or the first entry of ``root_dirs``."""
    root_dir = cache.get("root_dir", "")
    if root_dir:
        return root_dir
    old_dirs: list[str] = cache.get("root_dirs", [])
    if old_dirs:
        return old_dirs[0]
    return ""


class _TreeNode:
    """A node in the directory tree."""
    __slots__ = ("name", "full_path", "children", "songs")

    def __init__(self, name: str, full_path: str) -> None:
        self.name = name
        self.full_path = full_path
        self.children: list[_TreeNode] = []
        self.songs: list[dict] = []

    def get_child(self, name: str) -> "_TreeNode | None":
        for c in self.children:
            if c.name == name:
                return c
        return None

    def total_song_count(self) -> int:
        """Count all songs in this subtree."""
        n = len(self.songs)
        for c in self.children:
            n += c.total_song_count()
        return n


# Shared by the table heading and each song row, regardless of folder depth.
_ARTIST_WIDTH, _LYRIC_WIDTH, _DURATION_WIDTH, _LIKE_WIDTH = 152, 60, 52, 36
_ROW_INSET, _ROW_GAP = 14, 12


class _TrackText(QLabel):
    """Single-line table cell that elides without imposing a minimum width."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumWidth(0)

    def sizeHint(self):
        # Never demand a width: the surrounding columns are fixed, and the
        # title column absorbs the remaining space. Returning the text width
        # here made QHBoxLayout over-allocate and overlap the fixed columns.
        return QSize(0, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, event) -> None:
        area = self.contentsRect().adjusted(max(0, self.indent()), 0, 0, 0)
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(
            area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width()),
        )


class _SongRow(QWidget):
    """A single song row with hover highlight."""

    song_clicked = pyqtSignal(str)
    like_toggled = pyqtSignal(str, bool)
    import_requested = pyqtSignal(str)

    def __init__(
        self,
        song: dict,
        indent: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._song = song
        self._liked = song.get("liked", False)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(_ROW_INSET, 4, _ROW_INSET, 4)
        layout.setSpacing(_ROW_GAP)
        self.setMinimumHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._title_label = _TrackText()
        self._title_label.setWordWrap(False)
        self._title_label.setIndent(min(indent, 5) * 12)
        layout.addWidget(self._title_label, 1)

        self._artist_label = _TrackText()
        self._artist_label.setWordWrap(False)
        self._artist_label.setProperty("uiRole", "pageSubtitle")
        self._artist_label.setFixedWidth(_ARTIST_WIDTH)
        layout.addWidget(self._artist_label)

        self._lyric_cell = QWidget()
        self._lyric_cell.setFixedWidth(_LYRIC_WIDTH)
        self._lyric_cell.setProperty("uiRole", "toolbar")
        lyric_layout = QHBoxLayout(self._lyric_cell)
        lyric_layout.setContentsMargins(0, 0, 0, 0)
        self._lrc_label = QLabel()
        self._lrc_label.setProperty("uiRole", "pageSubtitle")
        self._lrc_label.setObjectName("lyricStatusDot")
        self._lrc_label.setToolTip("存在同名歌词文件")
        lyric_layout.addWidget(self._lrc_label, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lyric_cell)

        self._dur_label = QLabel()
        self._dur_label.setProperty("uiRole", "pageSubtitle")
        self._dur_label.setFixedWidth(_DURATION_WIDTH)
        self._dur_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(self._dur_label)

        self._refresh_labels()

        self._like_btn = QPushButton()
        self._like_btn.setProperty("uiRole", "quiet")
        self._like_btn.setFixedSize(_LIKE_WIDTH, 30)
        self._like_btn.setFlat(True)
        self._like_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._like_btn.clicked.connect(self._on_like)
        self._refresh_like_btn()
        layout.addWidget(self._like_btn)

    def _on_like(self) -> None:
        self._liked = not self._liked
        self._refresh_like_btn()
        self.like_toggled.emit(self._song["path"], self._liked)

    def _on_context_menu(self, pos) -> None:
        menu = QMenu(self)
        act = menu.addAction("导入到播放列表")
        act.triggered.connect(
            lambda: self.import_requested.emit(self._song["path"])
        )
        menu.exec(self.mapToGlobal(pos))

    def _refresh_like_btn(self) -> None:
        """Update like button appearance based on liked state."""
        self._like_btn.setText("♥" if self._liked else "♡")
        self._like_btn.setToolTip("取消喜欢" if self._liked else "喜欢")
        self._like_btn.setAccessibleName(self._like_btn.toolTip())
        ink = "color: palette(highlight);" if self._liked else "color: palette(mid);"
        self._like_btn.setStyleSheet(
            f"QPushButton {{ font-size: 17px; padding: 0; {ink} }}"
            "QPushButton:hover { color: palette(highlight); }"
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.song_clicked.emit(self._song["path"])
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        if self.underMouse():
            hover = self.palette().color(QPalette.ColorRole.Highlight)
            hover.setAlpha(25)
            painter.fillRect(self.rect(), hover)
        painter.setPen(self.palette().color(QPalette.ColorRole.Midlight))
        painter.drawLine(_ROW_INSET, self.height() - 1, self.width() - _ROW_INSET, self.height() - 1)

    def _refresh_labels(self) -> None:
        """Update all labels from the current song data."""
        s = self._song
        self._title_label.setText(s["title"])
        self._title_label.setToolTip(s["title"])
        self._artist_label.setText(s["artist"] or "—")
        self._artist_label.setToolTip(s["artist"])

        has_lrc = bool(s.get("has_lrc"))
        if has_lrc and s.get("unfinished"):
            self._lrc_label.setText("●")
            self._lrc_label.setToolTip(
                "同名歌词最后一行时间戳为 0（或缺失），可能未完成"
            )
        else:
            self._lrc_label.setText("●" if has_lrc else "")
            self._lrc_label.setToolTip("存在同名歌词文件")
        self._lrc_label.setVisible(has_lrc)

        dur = s.get("duration", 0)
        if dur > 0:
            mins = int(dur // 60)
            secs = int(dur % 60)
            self._dur_label.setText(f"{mins}:{secs:02d}")
        else:
            self._dur_label.setText("--:--")

    def update_song(self, song: dict) -> None:
        """Replace backing data and refresh display in-place."""
        self._song = song
        self._liked = song.get("liked", False)
        self._refresh_labels()
        self._refresh_like_btn()

    def matches(self, text: str, liked_only: bool = False,
                unfinished_only: bool = False) -> bool:
        """Return True if this song matches the search text and active filters."""
        if liked_only and not self._liked:
            return False
        if unfinished_only and not self._song.get("unfinished"):
            return False
        if not text:
            return True
        lower = text.lower()
        haystack = [
            self._song.get("path", ""),
            self._song.get("title", ""),
            self._song.get("artist", ""),
            self._song.get("album", ""),
            self._song.get("albumartist", ""),
            self._song.get("lyricist", ""),
            self._song.get("composer", ""),
            self._song.get("year", ""),
            self._song.get("genre", ""),
            self._song.get("comment", ""),
        ]
        return any(lower in h.lower() for h in haystack if h)


class _TreeBranch(QWidget):
    """A collapsible directory node holding child branches and song rows."""

    import_requested = pyqtSignal(str)

    def __init__(
        self,
        node: _TreeNode,
        depth: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._node = node
        self._expanded = False
        self._branches: list[_TreeBranch] = []
        self._song_rows: list[_SongRow] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        total = node.total_song_count()
        indent_px = min(depth, 5) * 12
        self._header_btn = QPushButton(f"›  {node.name}  ·  {total} 首")
        self._header_btn.setProperty("uiRole", "quiet")
        self._header_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._header_btn.setToolTip(node.full_path)
        self._header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header_btn.setStyleSheet(
            f"QPushButton {{ padding-left: {_ROW_INSET + indent_px}px;"
            " text-align: left; font-weight: 600; }"
        )
        self._header_btn.clicked.connect(self._toggle)
        self._header_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._header_btn.customContextMenuRequested.connect(self._on_context_menu)
        outer.addWidget(self._header_btn)

        self._content = QWidget()
        self._content.setProperty("uiRole", "toolbar")
        self._content.setVisible(False)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(0)

        for child_node in sorted(node.children, key=lambda n: n.name.lower()):
            branch = _TreeBranch(child_node, depth + 1)
            self._branches.append(branch)
            self._content_layout.addWidget(branch)

        for song in node.songs:
            row = _SongRow(song, indent=depth + 1)
            self._song_rows.append(row)
            self._content_layout.addWidget(row)

        outer.addWidget(self._content)

    def _toggle(self) -> None:
        self._set_expanded(not self._expanded)

    def _on_context_menu(self, pos) -> None:
        menu = QMenu(self)
        act = menu.addAction("导入到播放列表")
        act.triggered.connect(
            lambda: self.import_requested.emit(self._node.full_path)
        )
        menu.exec(self._header_btn.mapToGlobal(pos))

    def _set_expanded(self, expanded: bool) -> None:
        """Set expansion state programmatically (no toggle side-effects)."""
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self._content.setVisible(expanded)
        arrow = "⌄" if expanded else "›"
        total = self._node.total_song_count()
        self._header_btn.setText(f"{arrow}  {self._node.name}  ·  {total} 首")

    def snapshot_expanded(self) -> dict[str, bool]:
        """Capture the current expansion state of this subtree."""
        snap = {self._node.full_path: self._expanded}
        for b in self._branches:
            snap.update(b.snapshot_expanded())
        return snap

    def restore_expanded(self, snap: dict[str, bool]) -> None:
        """Restore expansion state from a previous snapshot."""
        if self._node.full_path in snap:
            self._set_expanded(snap[self._node.full_path])
        for b in self._branches:
            b.restore_expanded(snap)

    def collect_rows(self) -> list[_SongRow]:
        """Recursively collect all song rows in this subtree."""
        rows = list(self._song_rows)
        for b in self._branches:
            rows.extend(b.collect_rows())
        return rows

    def collect_branches(self) -> list["_TreeBranch"]:
        """Recursively collect this branch and all descendants."""
        result = [self]
        for b in self._branches:
            result.extend(b.collect_branches())
        return result

    def apply_filter(self, text: str, liked_only: bool = False,
                      unfinished_only: bool = False,
                      expand_matches: bool = False) -> bool:
        """Show/hide this subtree by filter, expanding matches; True if visible."""
        any_visible = False
        for row in self._song_rows:
            v = row.matches(text, liked_only, unfinished_only)
            row.setVisible(v)
            if v:
                any_visible = True
        for b in self._branches:
            if b.apply_filter(text, liked_only, unfinished_only, expand_matches):
                any_visible = True
        if expand_matches and any_visible:
            self._set_expanded(True)
        self.setVisible(any_visible)
        return any_visible


class PlaylistPage(QScrollArea):
    """Media library page — scan folders, tree-browse songs, click to load audio."""

    def __init__(self, main_window: "MainWindow") -> None:
        super().__init__(main_window)
        self._mw = main_window

        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._all_songs: list[dict] = []
        self._branches: list[_TreeBranch] = []
        self._filter_text: str = ""
        self._show_liked_only: bool = False
        self._show_unfinished_only: bool = False
        self._saved_expanded: dict[str, bool] | None = None
        self._search_timer: QTimer | None = None
        self._root_dir: str = ""
        self._scan_incremental: bool = False

        container = QWidget()
        self.setWidget(container)
        self._layout = QVBoxLayout(container)
        self._layout.setContentsMargins(24, 20, 24, 20)
        self._layout.setSpacing(14)

        heading = QVBoxLayout()
        heading.setSpacing(4)
        title = QLabel("媒体库")
        title.setProperty("uiRole", "pageTitle")
        heading.addWidget(title)
        subtitle = QLabel("按文件夹浏览本地音乐，搜索歌曲或筛选歌词进度。")
        subtitle.setProperty("uiRole", "pageSubtitle")
        subtitle.setWordWrap(True)
        heading.addWidget(subtitle)
        self._layout.addLayout(heading)

        toolbar_frame = QFrame()
        toolbar_frame.setProperty("uiRole", "toolbar")
        toolbar = QHBoxLayout(toolbar_frame)
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self._btn_select = QPushButton("选择文件夹")
        self._btn_select.setProperty("uiRole", "primary")
        self._btn_select.clicked.connect(self._on_select_folder)
        toolbar.addWidget(self._btn_select)

        self._btn_rescan = QPushButton("重新扫描")
        self._btn_rescan.setProperty("uiRole", "quiet")
        self._btn_rescan.clicked.connect(self._on_rescan)
        toolbar.addWidget(self._btn_rescan)
        toolbar.addSpacing(8)

        self._btn_liked = QPushButton("♡ 喜欢")
        self._btn_liked.setProperty("uiRole", "quiet")
        self._btn_liked.setCheckable(True)
        self._btn_liked.setToolTip("仅显示喜欢的歌曲")
        self._btn_liked.toggled.connect(self._on_liked_filter_toggled)
        toolbar.addWidget(self._btn_liked)

        self._btn_unfinished = QPushButton("⚠ 可能未完成")
        self._btn_unfinished.setProperty("uiRole", "quiet")
        self._btn_unfinished.setCheckable(True)
        self._btn_unfinished.setToolTip(
            "仅显示最后一行歌词时间戳为 0（或没有时间戳）的歌曲，"
            "常见于只打了一部分轴的文件"
        )
        self._btn_unfinished.toggled.connect(self._on_unfinished_filter_toggled)
        toolbar.addWidget(self._btn_unfinished)

        toolbar.addStretch()

        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText("搜索歌名、歌手或专辑…")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setMinimumWidth(120)
        self._search_input.setMaximumWidth(240)
        self._search_input.textChanged.connect(self._on_search_text_changed)
        toolbar.addWidget(self._search_input)

        self._layout.addWidget(toolbar_frame)

        table = QFrame()
        table.setObjectName("libraryTable")
        table.setProperty("uiRole", "panel")
        self._content_layout = QVBoxLayout(table)
        self._content_layout.setContentsMargins(1, 1, 1, 6)
        self._content_layout.setSpacing(0)
        self._layout.addWidget(table)

        columns = QHBoxLayout()
        columns.setContentsMargins(_ROW_INSET, 10, _ROW_INSET, 10)
        columns.setSpacing(_ROW_GAP)
        for text, width, alignment in (
            ("曲目 / 文件夹", None, Qt.AlignmentFlag.AlignLeft),
            ("歌手", _ARTIST_WIDTH, Qt.AlignmentFlag.AlignLeft),
            ("歌词", _LYRIC_WIDTH, Qt.AlignmentFlag.AlignHCenter),
            ("时长", _DURATION_WIDTH, Qt.AlignmentFlag.AlignRight),
            ("喜欢", _LIKE_WIDTH, Qt.AlignmentFlag.AlignHCenter),
        ):
            label = QLabel(text)
            label.setProperty("uiRole", "pageSubtitle")
            label.setAlignment(alignment | Qt.AlignmentFlag.AlignVCenter)
            if width is not None:
                label.setFixedWidth(width)
            columns.addWidget(label, 1 if width is None else 0)
        self._content_layout.addLayout(columns)

        separator = QFrame()
        separator.setFixedHeight(1)
        separator.setStyleSheet("background: palette(midlight); border: none;")
        self._content_layout.addWidget(separator)

        self._empty_label = QLabel(_EMPTY_HINT)
        self._empty_label.setProperty("uiRole", "pageSubtitle")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setMinimumHeight(120)
        self._content_layout.addWidget(self._empty_label)

        self._layout.addStretch()

        self._load_cache()
        self._refresh_unfinished_btn()

    def _load_cache(self) -> None:
        cache = self._mw.config.get_playlist_cache()
        songs = cache.get("songs", [])
        self._root_dir = _migrate_root_dir(cache)
        if songs and self._root_dir and os.path.isdir(self._root_dir):
            _ensure_unfinished_flags(songs)
            self._all_songs = songs
            self._rebuild_ui()
        else:
            self._all_songs = []

    def _on_select_folder(self) -> None:
        default_dir = self._mw.config.get_default_browse_dir()
        folder = QFileDialog.getExistingDirectory(
            self, "选择音乐文件夹", default_dir
        )
        if not folder:
            return
        self._root_dir = folder
        self._start_scan([folder])

    def _on_rescan(self) -> None:
        if not self._root_dir:
            cache = self._mw.config.get_playlist_cache()
            self._root_dir = _migrate_root_dir(cache)
        if not self._root_dir:
            print("请先选择文件夹再进行扫描")
            return
        self._start_scan([self._root_dir], incremental=True)

    def _start_scan(
        self, root_dirs: list[str], incremental: bool = False
    ) -> None:
        print("正在扫描音乐文件...")
        self._btn_select.setEnabled(False)
        self._btn_rescan.setEnabled(False)

        self._scan_incremental = incremental
        existing = [dict(s) for s in self._all_songs] if incremental else []
        self._worker = _ScanWorker(
            root_dirs, existing_songs=existing, parent=self
        )
        self._worker.scan_finished.connect(self._on_scan_finished)
        self._worker.start()

    def _on_scan_finished(
        self, songs: list[dict], added: int, updated: int, removed: int
    ) -> None:
        old_cache = self._mw.config.get_playlist_cache()
        old_liked: set[str] = set()
        for s in old_cache.get("songs", []):
            if s.get("liked"):
                old_liked.add(s["path"])

        for s in songs:
            if s["path"] in old_liked:
                s["liked"] = True

        cache = {
            "root_dir": self._root_dir,
            "scanned_at": datetime.now().isoformat(timespec="seconds"),
            "songs": songs,
        }
        self._mw.config.set_playlist_cache(cache)

        self._all_songs = songs
        self._rebuild_ui()

        self._btn_select.setEnabled(True)
        self._btn_rescan.setEnabled(True)
        if self._scan_incremental:
            print(
                f"扫描完成，共 {len(songs)} 首"
                f"（新增 {added}，更新 {updated}，删除 {removed}）"
            )
        else:
            print(f"扫描完成，共 {len(songs)} 首")

    def _build_tree(self) -> _TreeNode:
        """Build a directory tree from the flat song list."""
        root = _TreeNode(
            os.path.basename(self._root_dir) or self._root_dir,
            self._root_dir,
        )

        for song in self._all_songs:
            try:
                rel = os.path.relpath(song["path"], self._root_dir)
            except ValueError:
                root.songs.append(song)
                continue
            parts = rel.replace("\\", "/").split("/")
            dir_parts = parts[:-1]

            node = root
            for part in dir_parts:
                if part == ".":
                    continue
                child = node.get_child(part)
                if child is None:
                    child_path = os.path.join(node.full_path, part)
                    child = _TreeNode(part, child_path)
                    node.children.append(child)
                node = child
            node.songs.append(song)

        return root

    def _rebuild_ui(self) -> None:
        self._empty_label.setVisible(False)
        for branch in self._branches:
            self._content_layout.removeWidget(branch)
            branch.deleteLater()
        self._branches.clear()

        self._refresh_unfinished_btn()

        if not self._all_songs:
            self._empty_label.setVisible(True)
            return

        self._saved_expanded = None

        tree = self._build_tree()

        root_branch = _TreeBranch(tree, depth=0)
        self._branches.append(root_branch)
        self._content_layout.addWidget(root_branch)

        for row in root_branch.collect_rows():
            row.song_clicked.connect(self._on_song_clicked)
            row.like_toggled.connect(self._on_like_toggled)
            row.import_requested.connect(self._on_import_requested)
        for branch in root_branch.collect_branches():
            branch.import_requested.connect(self._on_import_requested)

        if (self._filter_text or self._show_liked_only
                or self._show_unfinished_only):
            self._do_apply_filter()

    def _on_song_clicked(self, path: str) -> None:
        if not os.path.isfile(path):
            print("文件不存在")
            return

        current_path = self._mw.audio_manager.local_path
        if current_path and os.path.normpath(current_path) == os.path.normpath(path):
            self._mw.audio_manager.current_time = 0
            if self._mw.audio_manager.paused:
                self._mw.audio_manager.toggle()
            name = os.path.basename(path)
            print(f"重新播放：{name}")
            return

        pm = self._mw.playlist
        norm = os.path.normpath
        idx = next(
            (i for i, e in enumerate(pm.queue)
             if norm(e["path"]) == norm(path)),
            None,
        )
        if idx is None:
            song = next(
                (s for s in self._all_songs if norm(s.get("path", "")) == norm(path)),
                None,
            )
            if song is None:
                song = {
                    "path": path,
                    "title": os.path.splitext(os.path.basename(path))[0],
                    "artist": "",
                    "duration": 0,
                }
            pm.add_songs([song])
            idx = len(pm.queue) - 1
        pm.play_index(idx)

        name = os.path.basename(path)
        print(f"已加载：{name}")

    def get_all_songs(self) -> list[dict]:
        """Return all scanned songs (shallow copy) in natural order."""
        return [dict(s) for s in self._all_songs]

    def open_song(self, path: str) -> None:
        """Load *path* into the player (same behaviour as clicking its row)."""
        self._on_song_clicked(path)

    def refresh_unfinished_flags(self) -> int:
        """Re-check every song's ``.lrc`` and return the possibly-unfinished count."""
        changed = False
        for song in self._all_songs:
            flag = song_maybe_unfinished(song)
            if song.get("unfinished") != flag:
                song["unfinished"] = flag
                changed = True
        if changed:
            for branch in self._branches:
                for row in branch.collect_rows():
                    row.update_song(row._song)
        self._refresh_unfinished_btn()
        self._do_apply_filter()
        return self._unfinished_count()

    def get_unfinished_songs(self, refresh: bool = True) -> list[dict]:
        """Return songs whose lyrics look unfinished, re-checking files first."""
        if refresh:
            self.refresh_unfinished_flags()
        return [dict(s) for s in self._all_songs if s.get("unfinished")]

    def get_folder_tree(self):
        """Return the directory tree root (``_TreeNode``) or None if empty."""
        if not self._all_songs:
            return None
        return self._build_tree()

    def songs_under(self, folder_path: str) -> list[dict]:
        """Return songs whose directory is *folder_path* or below it."""
        folder = os.path.normcase(os.path.normpath(folder_path))
        result = []
        for s in self._all_songs:
            d = os.path.normcase(os.path.normpath(os.path.dirname(s["path"])))
            if d == folder or d.startswith(folder + os.sep):
                result.append(dict(s))
        return result

    def _on_import_requested(self, path: str) -> None:
        """Context menu: import a folder subtree or a single song."""
        if os.path.isdir(path):
            songs = self.songs_under(path)
        else:
            songs = [dict(s) for s in self._all_songs
                     if os.path.normpath(s["path"]) == os.path.normpath(path)]
        if not songs:
            print("该目录下没有歌曲")
            return
        self._mw.import_to_playlist(songs)
        print(f"已导入 {len(songs)} 首到播放列表")

    def _on_like_toggled(self, path: str, liked: bool) -> None:
        for s in self._all_songs:
            if s["path"] == path:
                s["liked"] = liked
                break
        self._mw.config.toggle_playlist_like(path)
        if self._show_liked_only:
            liked_count = sum(1 for s in self._all_songs if s.get("liked"))
            self._btn_liked.setText(f"❤ 喜欢 ({liked_count})")
            self._do_apply_filter()
        self._mw.liked_changed.emit(path, liked)

    def sync_liked(self, path: str, liked: bool) -> None:
        """Reflect a liked-state change from the footer into the library and rows."""
        norm = os.path.normpath
        for s in self._all_songs:
            if norm(s.get("path", "")) == norm(path):
                s["liked"] = liked
                break
        for branch in self._branches:
            for row in branch.collect_rows():
                if norm(row._song.get("path", "")) == norm(path):
                    row.update_song(row._song)
        if self._show_liked_only:
            liked_count = sum(1 for s in self._all_songs if s.get("liked"))
            self._btn_liked.setText(f"❤ 喜欢 ({liked_count})")
            self._do_apply_filter()

    def refresh_song(self, old_path: str, new_path: str = "") -> None:
        """Re-read a single file's metadata and update the playlist entry."""
        actual = new_path or old_path
        if not os.path.isfile(actual):
            return

        try:
            import mutagen
            audio = mutagen.File(actual)
        except Exception:
            return

        title = ""
        artist = ""
        album = ""
        albumartist = ""
        lyricist = ""
        composer = ""
        year = ""
        genre = ""
        comment = ""
        duration = 0.0

        tags = getattr(audio, "tags", None)
        if tags is not None:
            try:
                from mutagen.id3 import ID3
                if isinstance(tags, ID3):
                    t = tags.get("TIT2")
                    if t and t.text:
                        title = str(t.text[0])
                    a = tags.get("TPE1")
                    if a and a.text:
                        artist = str(a.text[0])
                    album = _id3_tag_text(tags, "TALB")
                    albumartist = _id3_tag_text(tags, "TPE2")
                    lyricist = _id3_tag_text(tags, "TEXT")
                    composer = _id3_tag_text(tags, "TCOM")
                    year = _id3_tag_text(tags, "TDRC") or _id3_tag_text(tags, "TYER")
                    genre = _id3_tag_text(tags, "TCON")
                    comment = _id3_comment_text(tags)
                else:
                    title = _first(tags.get("title"))
                    artist = _first(tags.get("artist"))
                    album = _first(tags.get("album"))
                    albumartist = _first(tags.get("albumartist"))
                    lyricist = _first(tags.get("lyricist"))
                    composer = _first(tags.get("composer"))
                    year = _first(tags.get("date")) or _first(tags.get("year"))
                    genre = _first(tags.get("genre"))
                    comment = _first(tags.get("comment")) or _first(tags.get("description"))
            except Exception:
                pass

        if not title:
            title = os.path.splitext(os.path.basename(actual))[0]

        try:
            info = getattr(audio, "info", None)
            if info is not None:
                duration = round(info.length, 1)
        except Exception:
            pass

        stem = os.path.splitext(actual)[0]
        has_lrc = os.path.isfile(stem + ".lrc")
        unfinished = lrc_maybe_unfinished(stem + ".lrc")

        try:
            st = os.stat(actual)
            mtime_ns = st.st_mtime_ns
            size = st.st_size
        except OSError:
            mtime_ns = 0
            size = 0

        updated_song = None
        for song in self._all_songs:
            if os.path.normpath(song["path"]) == os.path.normpath(old_path):
                song["path"] = actual
                song["title"] = title
                song["artist"] = artist
                song["album"] = album
                song["albumartist"] = albumartist
                song["lyricist"] = lyricist
                song["composer"] = composer
                song["year"] = year
                song["genre"] = genre
                song["comment"] = comment
                song["duration"] = duration
                song["has_lrc"] = has_lrc
                song["unfinished"] = unfinished
                song["mtime_ns"] = mtime_ns
                song["size"] = size
                updated_song = song
                break

        cache = self._mw.config.get_playlist_cache()
        for s in cache.get("songs", []):
            if os.path.normpath(s["path"]) == os.path.normpath(old_path):
                s["path"] = actual
                s["title"] = title
                s["artist"] = artist
                s["album"] = album
                s["albumartist"] = albumartist
                s["lyricist"] = lyricist
                s["composer"] = composer
                s["year"] = year
                s["genre"] = genre
                s["comment"] = comment
                s["duration"] = duration
                s["has_lrc"] = has_lrc
                s["unfinished"] = unfinished
                s["mtime_ns"] = mtime_ns
                s["size"] = size
                break
        self._mw.config.set_playlist_cache(cache)

        if updated_song is not None:
            for branch in self._branches:
                matched = False
                for row in branch.collect_rows():
                    if os.path.normpath(row._song["path"]) == os.path.normpath(old_path):
                        row.update_song(updated_song)
                        matched = True
                        break
                if matched:
                    break

        self._refresh_unfinished_btn()
        if self._show_unfinished_only:
            self._do_apply_filter()

    def _on_search_text_changed(self, text: str) -> None:
        if self._search_timer is not None:
            self._search_timer.stop()
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(lambda: self._apply_filter(text))
        self._search_timer.start(300)

    def _apply_filter(self, text: str) -> None:
        self._filter_text = text
        self._do_apply_filter()

    def _on_liked_filter_toggled(self, checked: bool) -> None:
        self._show_liked_only = checked
        liked_count = sum(1 for s in self._all_songs if s.get("liked"))
        if checked:
            self._btn_liked.setText(f"❤ 喜欢 ({liked_count})")
        else:
            self._btn_liked.setText("♡ 喜欢")
        self._do_apply_filter()

    def _on_unfinished_filter_toggled(self, checked: bool) -> None:
        """Toggle the「可能未完成」filter, re-checking the .lrc files first."""
        self._show_unfinished_only = checked
        self.refresh_unfinished_flags()

    def _unfinished_count(self) -> int:
        """Number of library songs flagged as possibly unfinished."""
        return sum(1 for s in self._all_songs if s.get("unfinished"))

    def _refresh_unfinished_btn(self) -> None:
        """Keep the count in the「可能未完成」button in sync with the library."""
        self._btn_unfinished.setText(f"⚠ 可能未完成 ({self._unfinished_count()})")

    def _do_apply_filter(self) -> None:
        """Apply the text search and every active filter to all branches."""
        active = (
            bool(self._filter_text)
            or self._show_liked_only
            or self._show_unfinished_only
        )

        if active and self._saved_expanded is None:
            self._saved_expanded = {}
            for branch in self._branches:
                self._saved_expanded.update(branch.snapshot_expanded())

        any_visible = False
        for branch in self._branches:
            if branch.apply_filter(
                self._filter_text,
                self._show_liked_only,
                self._show_unfinished_only,
                expand_matches=active,
            ):
                any_visible = True

        if not active and self._saved_expanded is not None:
            for branch in self._branches:
                branch.restore_expanded(self._saved_expanded)
            self._saved_expanded = None

        if not self._all_songs:
            return
        if any_visible:
            self._empty_label.setText(_EMPTY_HINT)
            self._empty_label.setVisible(False)
        else:
            self._empty_label.setText("没有符合条件的歌曲")
            self._empty_label.setVisible(True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        cache = self._mw.config.get_playlist_cache()
        songs = cache.get("songs", [])
        if songs and not self._all_songs:
            _ensure_unfinished_flags(songs)
            self._all_songs = songs
            self._root_dir = _migrate_root_dir(cache)
            self._rebuild_ui()
