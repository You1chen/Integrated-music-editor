"""Song info dialog — view / edit a single song's metadata and literal lyrics."""

from __future__ import annotations

import difflib
import os
from typing import TYPE_CHECKING, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import mutagen
from mutagen.id3 import ID3

from ..core.constants import PageRoute
from ..core.cover_art import read_cover_image
from ..core.lrc_parser import (
    LyricLine,
    LrcState,
    TrimOptions,
    parse as parse_lrc,
    stringify as stringify_lrc,
)
from .metadata_suggest import MetadataSuggestionBinder, MetadataVocabulary

if TYPE_CHECKING:
    from .main_window import MainWindow

_TRAN_MARKER = "↳ "

_TEXT_FIELDS: list[tuple[str, str]] = [
    ("title", "歌名"),
    ("artist", "歌手"),
    ("album", "专辑"),
    ("albumartist", "专辑歌手"),
    ("lyricist", "词作者"),
    ("composer", "作曲者"),
    ("year", "年份"),
    ("genre", "流派"),
    ("comment", "备注"),
]


def _lrc_path(audio_path: str) -> str:
    stem = os.path.splitext(audio_path)[0]
    return stem + ".lrc"


def _first(lst) -> str:
    try:
        return str(lst[0]) if lst else ""
    except (IndexError, TypeError):
        return ""


def _read_tags(path: str) -> dict[str, str]:
    """Read the 9 editable text fields from an audio file, or empties."""
    result = {key: "" for key, _ in _TEXT_FIELDS}
    try:
        audio = mutagen.File(path)
    except Exception:
        return result
    if audio is None:
        return result
    tags = getattr(audio, "tags", None)
    if tags is None:
        return result

    try:
        if isinstance(tags, ID3):
            result["title"] = _id3_text(tags, "TIT2")
            result["artist"] = _id3_text(tags, "TPE1")
            result["album"] = _id3_text(tags, "TALB")
            result["albumartist"] = _id3_text(tags, "TPE2")
            result["lyricist"] = _id3_text(tags, "TEXT")
            result["composer"] = _id3_text(tags, "TCOM")
            result["year"] = _id3_text(tags, "TDRC") or _id3_text(tags, "TYER")
            result["genre"] = _id3_text(tags, "TCON")
            result["comment"] = _id3_comment(tags)
        else:
            result["title"] = _first(tags.get("title"))
            result["artist"] = _first(tags.get("artist"))
            result["album"] = _first(tags.get("album"))
            result["albumartist"] = _first(tags.get("albumartist"))
            result["lyricist"] = _first(tags.get("lyricist"))
            result["composer"] = _first(tags.get("composer"))
            result["year"] = _first(tags.get("date")) or _first(tags.get("year"))
            result["genre"] = _first(tags.get("genre"))
            result["comment"] = _first(tags.get("comment")) or _first(tags.get("description"))
    except Exception:
        pass
    return result


def _id3_text(tags: ID3, frame_name: str) -> str:
    try:
        frame = tags.get(frame_name)
        if frame is not None and frame.text:
            return str(frame.text[0])
    except Exception:
        pass
    return ""


def _id3_comment(tags: ID3) -> str:
    try:
        for key in tags:
            if key.startswith("COMM"):
                frame = tags[key]
                if frame.text:
                    return str(frame.text[0])
    except Exception:
        pass
    return ""


def _write_tags(path: str, values: dict[str, str]) -> bool:
    """Write the 9 text fields back into the audio file.  Returns success."""
    try:
        audio = mutagen.File(path)
    except Exception:
        return False
    if audio is None:
        return False

    tags = getattr(audio, "tags", None)
    if tags is None:
        try:
            audio.add_tags()
            tags = audio.tags
        except Exception:
            return False

    try:
        if isinstance(tags, ID3):
            from mutagen.id3 import (
                COMM, TALB, TCOM, TCON, TDRC, TEXT, TIT2, TPE1, TPE2, TYER,
            )
            _set_id3(tags, TIT2, values["title"])
            _set_id3(tags, TPE1, values["artist"])
            _set_id3(tags, TALB, values["album"])
            _set_id3(tags, TPE2, values["albumartist"])
            _set_id3(tags, TEXT, values["lyricist"])
            _set_id3(tags, TCOM, values["composer"])
            tags.delall("TDRC")
            tags.delall("TYER")
            year = values["year"].strip()
            if year:
                try:
                    tags.add(TDRC(encoding=3, text=year))
                except Exception:
                    tags.add(TYER(encoding=3, text=year))
            _set_id3(tags, TCON, values["genre"])
            tags.delall("COMM")
            comment = values["comment"].strip()
            if comment:
                tags.add(COMM(encoding=3, lang="zho", desc="", text=comment))
        else:
            _set_vc(tags, "title", values["title"])
            _set_vc(tags, "artist", values["artist"])
            _set_vc(tags, "album", values["album"])
            _set_vc(tags, "albumartist", values["albumartist"])
            _set_vc(tags, "lyricist", values["lyricist"])
            _set_vc(tags, "composer", values["composer"])
            _set_vc(tags, "date", values["year"])
            _set_vc(tags, "genre", values["genre"])
            _set_vc(tags, "comment", values["comment"])
        audio.save()
        return True
    except Exception:
        return False


def _set_id3(tags: ID3, frame_cls, value: str) -> None:
    value = value.strip()
    tags.delall(frame_cls.__name__)
    if value:
        tags.add(frame_cls(encoding=3, text=value))


def _set_vc(tags, key: str, value: str) -> None:
    value = value.strip()
    if key in tags:
        del tags[key]
    if value:
        tags[key] = value


def _read_cover(path: str) -> Optional[QPixmap]:
    """Extract the embedded cover as a QPixmap, or None."""
    image = read_cover_image(path)
    return QPixmap.fromImage(image) if image is not None else None


def _is_trans_line(text: str) -> bool:
    return text.startswith(_TRAN_MARKER)


def _strip_trans_line(text: str) -> str:
    return text[len(_TRAN_MARKER):] if _is_trans_line(text) else text


def _build_plain(state: LrcState) -> tuple[list[str], list[tuple[Optional[float], bool]]]:
    """Flatten lyric lines into plain text + per-line (time, is_translation)."""
    lines: list[str] = []
    meta: list[tuple[Optional[float], bool]] = []
    for ln in state.lyric:
        lines.append(ln.text)
        meta.append((ln.time, False))
        if ln.translation:
            lines.append(_TRAN_MARKER + ln.translation)
            meta.append((ln.time, True))
    return lines, meta


def _apply_lyric_edit(
    old_lines: list[str],
    old_meta: list[tuple[Optional[float], bool]],
    new_text: str,
) -> list[LyricLine]:
    """Map edited plain text back onto timestamped lyrics via a diff."""
    new_lines = [ln.rstrip("\r") for ln in new_text.split("\n")]
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)

    flat: list[tuple[Optional[float], str, bool]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for i in range(i1, i2):
                time, _ = old_meta[i]
                text = new_lines[j1 + (i - i1)]
                flat.append((time, text, _is_trans_line(text)))
        elif tag == "replace":
            k = min(i2 - i1, j2 - j1)
            for t in range(k):
                time, _ = old_meta[i1 + t]
                text = new_lines[j1 + t]
                flat.append((time, text, _is_trans_line(text)))
            for t in range(k, j2 - j1):
                text = new_lines[j1 + t]
                flat.append((None, text, _is_trans_line(text)))
        elif tag == "insert":
            for t in range(j1, j2):
                text = new_lines[t]
                flat.append((None, text, _is_trans_line(text)))

    lyric: list[LyricLine] = []
    for time, text, is_trans in flat:
        if is_trans:
            if lyric:
                lyric[-1].translation = _strip_trans_line(text)
            else:
                lyric.append(LyricLine(time=None, text="", translation=_strip_trans_line(text)))
        else:
            lyric.append(LyricLine(time=time, text=text))
    return lyric


class SongInfoDialog(QDialog):
    """View / edit one song's metadata and literal lyrics."""

    def __init__(self, main_window: "MainWindow", song: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mw = main_window
        self._path = song.get("path", "")

        title = song.get("title") or os.path.splitext(os.path.basename(self._path))[0]
        self.setWindowTitle(title)
        self.resize(520, 560)
        self.setMinimumSize(440, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self._tabs = QTabWidget()
        root.addWidget(self._tabs, stretch=1)

        meta_tab = QWidget()
        meta_layout = QVBoxLayout(meta_tab)
        meta_layout.setContentsMargins(12, 12, 12, 12)
        meta_layout.setSpacing(10)

        cover_row = QHBoxLayout()
        self._cover_label = QLabel("无封面")
        self._cover_label.setFixedSize(120, 120)
        self._cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover_label.setStyleSheet(
            "border: 1px solid gray; border-radius: 6px; font-size: 12px; color: gray;"
        )
        cover_row.addWidget(self._cover_label)
        cover_row.addStretch()
        meta_layout.addLayout(cover_row)

        form = QFormLayout()
        form.setSpacing(6)
        self._inputs: dict[str, QLineEdit] = {}
        for key, label in _TEXT_FIELDS:
            inp = QLineEdit()
            form.addRow(f"{label}:", inp)
            self._inputs[key] = inp
        self._suggestions = MetadataSuggestionBinder(self._inputs, self)
        self._reload_suggestions()
        meta_layout.addLayout(form)

        meta_save = QPushButton("保存元信息")
        meta_save.clicked.connect(self._on_save_meta)
        meta_layout.addWidget(meta_save)
        meta_layout.addStretch()
        self._tabs.addTab(meta_tab, "元信息")

        lyric_tab = QWidget()
        lyric_layout = QVBoxLayout(lyric_tab)
        lyric_layout.setContentsMargins(12, 12, 12, 12)
        lyric_layout.setSpacing(8)

        hint = QLabel("无时间戳歌词 · 翻译行以「↳ 」开头")
        hint.setStyleSheet("font-size: 12px; color: gray;")
        lyric_layout.addWidget(hint)

        self._lyric_edit = QPlainTextEdit()
        self._lyric_edit.setPlaceholderText("暂无歌词")
        lyric_layout.addWidget(self._lyric_edit, stretch=1)

        lyric_save = QPushButton("保存歌词")
        lyric_save.clicked.connect(self._on_save_lyric)
        lyric_layout.addWidget(lyric_save)
        self._tabs.addTab(lyric_tab, "歌词")

        self._load()

    def _reload_suggestions(self) -> None:
        """Offer values already present in the library, album-aware for artists."""
        songs: list[dict] = []
        page = self._mw.content_stack._pages.get(PageRoute.PLAYLIST)
        if page is not None and hasattr(page, "get_all_songs"):
            songs = page.get_all_songs()
        if not songs:
            songs = self._mw.config.get_playlist_cache().get("songs", [])
        self._suggestions.set_vocabulary(MetadataVocabulary(songs))

    def _load(self) -> None:
        pix = _read_cover(self._path)
        if pix is None:
            self._cover_label.setText("无封面")
        else:
            self._cover_label.setPixmap(
                pix.scaled(
                    118, 118,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

        for key, value in _read_tags(self._path).items():
            self._inputs[key].setText(value)

        lrc_path = _lrc_path(self._path)
        if _norm(self._mw.lyric_source_path) == _norm(self._path):
            self._info = dict(self._mw.lrc_state.info)
            self._old_lines, self._old_meta = _build_plain(self._mw.lrc_state)
        else:
            from ..core.embedded_lyrics import read_embedded_lyrics

            text = read_embedded_lyrics(self._path)
            if not text and os.path.isfile(lrc_path):
                try:
                    with open(lrc_path, "r", encoding="utf-8") as f:
                        text = f.read()
                except Exception:
                    text = ""
            if text:
                try:
                    state = parse_lrc(text, TrimOptions())
                    self._info = dict(state.info)
                    self._old_lines, self._old_meta = _build_plain(state)
                except Exception:
                    self._info, self._old_lines, self._old_meta = {}, [], []
            else:
                self._info, self._old_lines, self._old_meta = {}, [], []
        self._lyric_edit.setPlainText("\n".join(self._old_lines))

    def _on_save_meta(self) -> None:
        values = {key: inp.text() for key, inp in self._inputs.items()}
        if not os.path.isfile(self._path):
            self._mw.toast_overlay.show_toast("warning", "音频文件不存在")
            return
        audio = self._mw.audio_manager
        current = audio.local_path
        released = None
        if current and os.path.normcase(os.path.abspath(current)) == os.path.normcase(
            os.path.abspath(self._path)
        ):
            released = audio.release_current_source()
        try:
            saved = _write_tags(self._path, values)
        finally:
            if released is not None:
                audio.reload_after_file_change(*released)
        if saved:
            self._mw.toast_overlay.show_toast("success", "元信息已保存")
            self._mw.audio_manager.notify_file_metadata_changed(self._path)
            self._refresh_playlist()
        else:
            self._mw.toast_overlay.show_toast("warning", "元信息保存失败")

    def _on_save_lyric(self) -> None:
        if not self._path:
            return
        lyric = _apply_lyric_edit(
            self._old_lines, self._old_meta, self._lyric_edit.toPlainText()
        )
        state = LrcState(info=dict(self._info), lyric=lyric)
        text = stringify_lrc(state, self._mw.format_options)
        is_current = _norm(self._mw.audio_manager.local_path) == _norm(self._path)
        if is_current and not self._mw.persist_lyric_before_replace():
            return
        from ..core.embedded_lyrics import write_embedded_lyrics

        audio = self._mw.audio_manager
        released = audio.release_current_source() if is_current else None
        try:
            write_embedded_lyrics(self._path, text)
        except Exception as e:
            self._mw.toast_overlay.show_toast("warning", f"歌词保存失败：{e}")
            return
        finally:
            if released is not None:
                audio.reload_after_file_change(*released)
        self._mw.toast_overlay.show_toast("success", "歌词已内嵌到音频文件")
        self._refresh_playlist()

        if is_current:
            self._mw.adopt_lyric_document(text, self._path)
        self._old_lines, self._old_meta = _build_plain(state)

    def _refresh_playlist(self) -> None:
        try:
            from ..core.constants import PageRoute
            page = self._mw.content_stack._pages.get(PageRoute.PLAYLIST)
            if page is not None and hasattr(page, "refresh_song"):
                page.refresh_song(self._path)
        except Exception:
            pass


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))
