"""Main application window — QMainWindow with header + content stack + footer."""

from __future__ import annotations

import math
import os

from PyQt6.QtCore import QEvent, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.audio_manager import AudioManager, AudioState, AudioStateData
from ..core.config_manager import ConfigManager
from ..core.constants import InputAction, PageRoute, PlayMode
from ..core.embedded_lyrics import (
    is_audio_file,
    read_embedded_lyrics,
    write_embedded_lyrics,
)
from ..core.keybinding import KeyBindingManager
from ..core.lrc_parser import FormatOptions, Fixed, TrimOptions
from ..core.lrc_state import LrcStateManager
from ..core.playlist_manager import PlaylistManager
from .content_stack import ContentStack
from .footer_bar import FooterBar
from .header_bar import HeaderBar
from .toast_overlay import ToastOverlay


class MainWindow(QMainWindow):
    """Top-level application window that wires shared state and signals."""

    liked_changed = pyqtSignal(str, bool)
    preferences_changed = pyqtSignal(dict)
    lyric_document_replaced = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()

        self.setWindowTitle("集成歌曲编辑器")
        self.setMinimumSize(800, 500)

        self.config = ConfigManager()
        self.lrc_state = LrcStateManager(self)
        self.audio_manager = AudioManager(self)
        self.keybinding_manager = KeyBindingManager(
            user_overrides=self.config.get_keybindings()
        )
        self.playlist = PlaylistManager(self.audio_manager, self.config, self)

        self._sync_active = False
        self._saved_play_mode: PlayMode = PlayMode.SINGLE
        self._playlist_panel = None

        self._lyric_axis_visible = True

        self._closing = False
        self._restoring_draft = False
        self._lyric_source_path = ""
        self._dismissed_checkpoint_row: int | None = None
        self._saved_lyric_text = ""
        # Set while a metadata write commits pending lyric edits silently.
        self._quiet_transaction = False

        self._pending_theme: dict | None = None
        self._prefs_debounce = QTimer(self)
        self._prefs_debounce.setSingleShot(True)
        self._prefs_debounce.setInterval(150)
        self._prefs_debounce.timeout.connect(self._apply_pending_theme)

        prefs = self.config.get_preferences()

        space_start = prefs.get("spaceStart", 1)
        space_end = prefs.get("spaceEnd", 0)
        self._trim_options = TrimOptions(
            trim_start=space_start >= 0,
            trim_end=space_end >= 0,
        )

        self._format_options = FormatOptions(
            space_start=space_start,
            space_end=space_end,
            fixed=prefs.get("fixed", 3),
            end_of_line="\r\n",
        )
        self.lrc_state.update_format_options(self._format_options)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header_bar = HeaderBar()
        layout.addWidget(self.header_bar)

        self.content_stack = ContentStack(self)
        layout.addWidget(self.content_stack, stretch=1)

        self.footer_bar = FooterBar(self)
        layout.addWidget(self.footer_bar)

        self.toast_overlay = ToastOverlay(self)

        self._connect_signals()

        self._restoring_draft = True
        self._restore_lyric_session()
        self._restoring_draft = False
        self.audio_manager.before_source_change = self._prepare_audio_source

        self.content_stack.set_page(PageRoute.HOME)

        if self.config.get_show_welcome():
            QTimer.singleShot(400, self._show_welcome_dialog)

        app_instance = QApplication.instance()
        if app_instance:
            app_instance.installEventFilter(self)

    def eventFilter(self, obj, event):
        """App-wide event filter that routes keyboard events."""
        if event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(obj, event)

        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            focus = QApplication.focusWidget()
            if any(isinstance(widget, (QLineEdit, QTextEdit)) and widget.property("lyricCursorSplit")
                   for widget in (focus, obj)):
                return False

        if (
            self.keybinding_manager.get_matched_action(event)
            == InputAction.TOGGLE_PLAY
        ):
            if self.audio_manager.src:
                self.audio_manager.toggle()
                return True

        if (
            event.key() == Qt.Key.Key_Escape
            and self._playlist_panel is not None
            and self._playlist_panel.isVisible()
            and QApplication.activeModalWidget() is None
            and QApplication.activePopupWidget() is None
        ):
            self.close_playlist_panel()
            return True

        focus_widget = QApplication.focusWidget()
        text_inputs = (QLineEdit, QPlainTextEdit, QTextEdit)
        if isinstance(obj, text_inputs) or isinstance(focus_widget, text_inputs):
            return super().eventFilter(obj, event)

        sync_page = self.content_stack._pages.get(PageRoute.SYNCHRONIZER)
        has_selection = (
            self.lrc_state.select_index != -1
            or bool(
                sync_page is not None
                and getattr(sync_page, "_multi_selected", set())
            )
        )
        if (
            sync_page is not None
            and self.content_stack.currentIndex() == PageRoute.SYNCHRONIZER
            and has_selection
        ):
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            action = self.keybinding_manager.get_matched_action(event)

            if shift:
                if QApplication.activeModalWidget() is None and sync_page.select_to_boundary(event):
                    return True
                if action == InputAction.SYNC:
                    self.audio_manager.toggle()
                    return True
            else:
                if action == InputAction.SEEK_BACKWARD and event.key() == Qt.Key.Key_Left:
                    sync_page._on_jump_prev_timestamp()
                    return True
                if action == InputAction.SEEK_FORWARD and event.key() == Qt.Key.Key_Right:
                    sync_page._on_jump_next_timestamp()
                    return True

                if action in (
                    InputAction.SEEK_BACKWARD,
                    InputAction.SEEK_FORWARD,
                    InputAction.RESET_RATE,
                    InputAction.TOGGLE_PLAY,
                    InputAction.INCREASE_RATE,
                    InputAction.DECREASE_RATE,
                ):
                    return True

                if action == InputAction.SYNC:
                    sync_page._on_sync()
                    return True

        if self.handle_global_key(event):
            return True
        return super().eventFilter(obj, event)

    def closeEvent(self, event) -> None:
        """Persist current lyrics before shutting down the UI and media workers."""
        self._closing = True
        if not self.persist_lyric_before_replace():
            self._closing = False
            event.ignore()
            return
        if self._playlist_panel is not None:
            self._playlist_panel.shutdown()
        waveform = getattr(self.footer_bar.audio_controls, "_waveform", None)
        if waveform is not None:
            waveform.shutdown()
        self.audio_manager._timer.stop()
        super().closeEvent(event)

    def handle_global_key(self, event: QKeyEvent) -> bool:
        """Handle keyboard events globally; returns True if handled."""
        action = self.keybinding_manager.get_matched_action(event)

        if action is None:
            return False

        if action in (
            InputAction.SEEK_BACKWARD,
            InputAction.SEEK_FORWARD,
            InputAction.RESET_RATE,
            InputAction.INCREASE_RATE,
            InputAction.DECREASE_RATE,
            InputAction.TOGGLE_PLAY,
            InputAction.SYNC,
        ):
            if not self.audio_manager.src:
                return False

        rate = self.audio_manager.playback_rate

        if action == InputAction.SEEK_BACKWARD:
            self.audio_manager.step(event.modifiers(), -5)
            return True
        elif action == InputAction.SEEK_FORWARD:
            self.audio_manager.step(event.modifiers(), 5)
            return True
        elif action == InputAction.RESET_RATE:
            self.audio_manager.playback_rate = 1.0
            if self.config.get_remember_playback_rate():
                self.config.set_last_playback_rate(1.0)
            return True
        elif action == InputAction.INCREASE_RATE:
            log_rate = math.log(rate)
            new_rate = math.exp(min(log_rate + 0.2, 1.0))
            self.audio_manager.playback_rate = new_rate
            if self.config.get_remember_playback_rate():
                self.config.set_last_playback_rate(new_rate)
            return True
        elif action == InputAction.DECREASE_RATE:
            log_rate = math.log(rate) if rate > 0 else 0
            new_rate = math.exp(max(log_rate - 0.2, -1.0))
            self.audio_manager.playback_rate = new_rate
            if self.config.get_remember_playback_rate():
                self.config.set_last_playback_rate(new_rate)
            return True
        elif action == InputAction.TOGGLE_PLAY:
            self.audio_manager.toggle()
            return True
        elif action == InputAction.PREV_SONG:
            self.playlist.prev()
            return True
        elif action == InputAction.NEXT_SONG:
            self.playlist.next()
            return True
        elif action == InputAction.SYNC:
            self.audio_manager.toggle()
            return True
        elif action == InputAction.SHOW_HELP:
            self._show_help_dialog()
            return True
        elif action == InputAction.UNDO:
            if self.content_stack.currentIndex() == PageRoute.PREFERENCES:
                prefs_page = self.content_stack._pages.get(PageRoute.PREFERENCES)
                if prefs_page is not None and prefs_page.undo():
                    return True
            pre_count = len(self.lrc_state.lyric)
            pre_times = [line.time for line in self.lrc_state.lyric]

            self.lrc_state.undo()

            if len(self.lrc_state.lyric) == pre_count:
                seek_secs = float(
                    self.config.get_preferences().get("undoSeekBackSeconds", 3.0)
                )
                if seek_secs > 0:
                    for i in range(pre_count):
                        old_t = pre_times[i]
                        new_t = self.lrc_state.lyric[i].time
                        if old_t is not None and old_t != new_t:
                            seek_target = max(0.0, old_t - seek_secs)
                            if self.audio_manager.duration > 0:
                                self.audio_manager.current_time = seek_target
                            break

            return True
        elif action == InputAction.REDO:
            if self.content_stack.currentIndex() == PageRoute.PREFERENCES:
                prefs_page = self.content_stack._pages.get(PageRoute.PREFERENCES)
                if prefs_page is not None and prefs_page.redo():
                    return True
            self.lrc_state.redo()
            return True

        return False

    def _connect_signals(self) -> None:
        self.header_bar.page_requested.connect(self.content_stack.set_page)
        self.header_bar.help_requested.connect(self._show_help_dialog)

        self.audio_manager.state_changed.connect(self._on_audio_state_changed)
        self.audio_manager.error_occurred.connect(self._on_audio_error)

        self.lrc_state.state_changed.connect(self._save_select_index)

        self.content_stack.sync_page_active_changed.connect(self._on_sync_page_changed)

        self.playlist.mode_changed.connect(self._on_play_mode_changed)

    def _on_audio_state_changed(self, data: AudioStateData) -> None:
        self.footer_bar.update_audio_state(data)

    def _on_audio_error(self, message: str) -> None:
        print(message)

    @property
    def lyric_source_path(self) -> str:
        return self._lyric_source_path

    def _restore_lyric_session(self) -> None:
        audio = self.config.get_last_mp3_path() if self.config.get_remember_last_mp3() else ""
        url = QUrl.fromLocalFile(audio) if os.path.isfile(audio) else QUrl(self.config.get_audio_src())
        recent = self.config.get_last_lrc_path() if self.config.get_remember_last_lrc() else ""
        try:
            if not url.isEmpty():
                self._prepare_audio_source(url)
            elif recent and os.path.isfile(recent):
                with open(recent, encoding="utf-8-sig") as stream:
                    self.adopt_lyric_document(stream.read(), recent)
        except (OSError, UnicodeError) as error:
            self._warn_lyric(f"上次的歌词无法读取：{error}")

        if self.config.get_remember_draft():
            try:
                draft = self.config.get_lyric()
                if draft and draft.splitlines() != self._saved_lyric_text.splitlines():
                    if self._lyric_source_path:
                        # Legacy drafts have no source identity. Keep both documents intact.
                        path = self.config.get_unsourced_archive_path(draft)
                        self.config.write_lyric_file(path, draft)
                        self.config.delete_draft()
                        QTimer.singleShot(0, lambda: self._warn_lyric(f"旧草稿已另存为：{path}"))
                    else:
                        self.adopt_lyric_document(draft)
                        self._saved_lyric_text = ""
            except (OSError, UnicodeError) as error:
                self._warn_lyric(f"恢复草稿失败：{error}")
        if not url.isEmpty():
            self.config.set_audio_src(url.toString())
            self.audio_manager.set_source(url.toString())

    def _warn_lyric(self, message: str) -> None:
        self.toast_overlay.show_toast("warning", message)

    def _commit_lyric_inputs(self) -> None:
        focused = QApplication.focusWidget()
        if focused is not None and self.isAncestorOf(focused):
            focused.clearFocus()
        sync = self.content_stack._pages.get(PageRoute.SYNCHRONIZER)
        if sync is not None:
            sync.commit_pending_lyric_input()

    def _write_current_lyric(self, *, reload_audio: bool = True) -> tuple[bool, str]:
        text = self.lrc_state.stringify(self._format_options)
        path = self._lyric_source_path
        if path and is_audio_file(path):
            return self._write_embedded_lyric(path, text, reload_audio=reload_audio)
        if not path:
            path = self.config.get_unsourced_archive_path(text)
        try:
            self.config.write_lyric_file(path, text)
        except OSError as error:
            return False, f"歌词保存失败，已保留当前编辑\n{path}\n{error}"
        self._saved_lyric_text = text
        if self._lyric_source_path:
            return True, "歌词已保存"
        return True, f"无关联歌词文件，已保存到恢复目录：{path}"

    def _write_embedded_lyric(
        self, audio_path: str, text: str, *, reload_audio: bool = True
    ) -> tuple[bool, str]:
        """Embed lyrics in the audio file, reloading the decoder around the write."""
        audio = self.audio_manager
        current = audio.local_path
        is_current = bool(
            current
            and os.path.normcase(os.path.abspath(current))
            == os.path.normcase(os.path.abspath(audio_path))
        )
        released = audio.release_current_source() if is_current else None
        try:
            write_embedded_lyrics(audio_path, text)
        except Exception as error:
            return False, f"歌词写入音频失败，已保留当前编辑\n{audio_path}\n{error}"
        finally:
            if released is not None and reload_audio and not self._closing:
                audio.reload_after_file_change(*released)
        self._saved_lyric_text = text
        return True, "歌词已内嵌到音频文件"

    def save_lyric_document(self, *, reload_audio: bool = True) -> tuple[bool, str]:
        self._commit_lyric_inputs()
        return self._write_current_lyric(reload_audio=reload_audio)

    def audio_renamed(self, old_path: str, new_path: str) -> None:
        """Keep the current lyric document and bookmarks attached after a rename."""
        current = self._lyric_source_path
        if current and os.path.normcase(os.path.abspath(current)) == os.path.normcase(
            os.path.abspath(old_path)
        ):
            self._lyric_source_path = new_path
        marks = set(self.config.get_lyric_bookmarks(old_path))
        if marks:
            self.config.set_lyric_bookmarks(new_path, marks)
            self.config.set_lyric_bookmarks(old_path, set())
        last_lrc = self.config.get_last_lrc_path()
        if last_lrc and os.path.normcase(os.path.abspath(last_lrc)) == os.path.normcase(
            os.path.abspath(old_path)
        ):
            self.config.set_last_lrc_path(new_path)
        if self._lyric_source_path and os.path.normcase(
            os.path.abspath(self._lyric_source_path)
        ) == os.path.normcase(os.path.abspath(new_path)):
            sync = self.content_stack._pages.get(PageRoute.SYNCHRONIZER)
            if sync is not None:
                sync.refresh_bookmark_state()

    def remove_lyric_bookmarks(self, path: str) -> None:
        """Clear a file's bookmarks and sync the open document when it matches."""
        self.config.set_lyric_bookmarks(path, set())
        current = self._lyric_source_path
        if current and os.path.normcase(os.path.abspath(current)) == os.path.normcase(os.path.abspath(path)):
            self._dismissed_checkpoint_row = self.lrc_state.select_index
            self.lrc_state.set_bookmarks(set())
            sync = self.content_stack._pages.get(PageRoute.SYNCHRONIZER)
            if sync is not None:
                sync.refresh_bookmark_state()
        playlist = self.content_stack._pages.get(PageRoute.PLAYLIST)
        if playlist is not None:
            playlist.refresh_unfinished_flags()

    def _automatic_checkpoint(self) -> None:
        """Bookmark an intermediate row before leaving this lyric file."""
        state = self.lrc_state
        path = self._lyric_source_path
        index = state.select_index
        if not path or not 0 < index < len(state.lyric) - 1:
            return
        if index in state.bookmarks or index == self._dismissed_checkpoint_row:
            return
        state.set_bookmarks(state.bookmarks | {index})
        self.config.set_lyric_bookmarks(path, state.bookmarks)
        sync = self.content_stack._pages.get(PageRoute.SYNCHRONIZER)
        if sync is not None:
            sync.refresh_bookmark_state()

    def persist_lyric_before_replace(
        self, *, reload_audio: bool = True, checkpoint: bool = True
    ) -> bool:
        self._commit_lyric_inputs()
        if checkpoint:
            self._automatic_checkpoint()
        text = self.lrc_state.stringify(self._format_options)
        if text != self._saved_lyric_text:
            ok, message = self._write_current_lyric(reload_audio=reload_audio)
            if not ok:
                self._warn_lyric(message)
                return False
            if not self._lyric_source_path:
                self.toast_overlay.show_toast("info", message)
        if self._closing:
            try:
                if not self._lyric_source_path and text and self.config.get_remember_draft():
                    self.config.set_lyric(text)
                else:
                    self.config.delete_draft()
            except OSError as error:
                self._warn_lyric(f"草稿恢复文件无法更新：{error}")
                return False
        return True

    def adopt_lyric_document(self, text: str, path: str = "") -> None:
        self._lyric_source_path = path
        self._dismissed_checkpoint_row = None
        self.lrc_state.init_from_text(text, self._trim_options, new_document=True)
        self._saved_lyric_text = self.lrc_state.stringify(self._format_options)
        if not self._restoring_draft and path and not is_audio_file(path):
            try:
                self.config.remember_lrc_path(path)
            except OSError as error:
                self._warn_lyric(f"无法记住歌词路径：{error}")
        self.lyric_document_replaced.emit()

    def replace_lyric_document(self, text: str, path: str = "") -> bool:
        if not self.persist_lyric_before_replace():
            return False
        self.adopt_lyric_document(text, path)
        return True

    def load_lyric_file(self, path: str) -> bool:
        """Import an .lrc/.txt file into the current song's embedded lyrics."""
        with open(path, encoding="utf-8-sig") as stream:
            text = stream.read()
        target = self.audio_manager.local_path or path
        if target and os.path.normcase(os.path.abspath(target)) == os.path.normcase(
            os.path.abspath(path)
        ) and is_audio_file(path):
            return True
        return self.replace_lyric_document(text, target)

    def _prepare_audio_source(self, url: QUrl) -> bool:
        if not self.persist_lyric_before_replace(reload_audio=False):
            return False
        audio = url.toLocalFile()
        if not os.path.isfile(audio):
            self.adopt_lyric_document("")
            return True
        stem = os.path.splitext(audio)[0]
        lrc_path = stem + ".lrc"
        text = read_embedded_lyrics(audio)
        if text:
            self.adopt_lyric_document(text, audio)
            return True
        for path in (lrc_path, stem + ".txt"):
            if os.path.isfile(path):
                try:
                    with open(path, encoding="utf-8-sig") as stream:
                        text = stream.read()
                except (OSError, UnicodeError) as error:
                    self._warn_lyric(f"无法读取新曲目的歌词：{error}")
                    return False
                # Legacy sidecar text seeds the embedded document on next save.
                self.adopt_lyric_document(text, audio)
                return True
        self.adopt_lyric_document("", audio)
        return True

    def _on_sync_page_changed(self, active: bool) -> None:
        if active:
            self.audio_manager.current_time_changed.connect(
                self.lrc_state.refresh
            )
            self._sync_active = True
            self._saved_play_mode = self.playlist.mode
            self.playlist.set_mode(PlayMode.SINGLE)
        else:
            try:
                self.audio_manager.current_time_changed.disconnect(
                    self.lrc_state.refresh
                )
            except TypeError:
                pass
            self._sync_active = False
            self.playlist.set_mode(self._saved_play_mode)

        controls = self.footer_bar.audio_controls
        if controls is not None:
            controls.set_mode_lock(active)

    def _on_play_mode_changed(self, mode: PlayMode) -> None:
        controls = self.footer_bar.audio_controls
        if controls is not None:
            controls.update_mode_label(mode)

    def _save_select_index(self) -> None:
        """Persist the current select_index (lightweight, no draft)."""
        if self._closing or self._restoring_draft:
            return
        self.config.set_select_index(self.lrc_state.select_index)

    def set_play_mode(self, mode: PlayMode) -> None:
        """Set the playback mode and persist it."""
        self.playlist.set_mode(mode)
        self.config.set_last_play_mode(int(mode))

    def lyric_axis_visible(self) -> bool:
        """Current lyrics-axis visibility on the home page."""
        return self._lyric_axis_visible

    def toggle_lyric_axis(self) -> bool:
        """Flip lyrics-axis visibility on the home page and return the new state."""
        self._lyric_axis_visible = not self._lyric_axis_visible
        home = self.content_stack.widget(PageRoute.HOME)
        if home is not None:
            home.set_lyric_axis_visible(self._lyric_axis_visible)
        return self._lyric_axis_visible

    def toggle_playlist_panel(self) -> bool:
        """Open or close the queue drawer.  Returns the new visible state."""
        if self._playlist_panel is not None and self._playlist_panel.isVisible():
            self.close_playlist_panel()
            return False
        self.open_playlist_panel()
        return True

    def open_playlist_panel(self) -> None:
        """Create the drawer on demand and slide it in."""
        if self._playlist_panel is None:
            from .playlist_panel import PlaylistPanel
            self._playlist_panel = PlaylistPanel(self)
        self._playlist_panel.open_drawer()
        self._sync_playlist_btn()

    def close_playlist_panel(self) -> None:
        if self._playlist_panel is not None and self._playlist_panel.isVisible():
            self._playlist_panel.close_drawer()
            self._sync_playlist_btn()

    def _playlist_panel_target_geometry(self):
        """Geometry of the open drawer: right-flush, above the footer bar."""
        from PyQt6.QtCore import QRect
        panel_w = 360
        top = self.header_bar.height() + 6
        footer_h = self.footer_bar.height()
        x = self.width() - panel_w
        h = self.height() - top - footer_h
        return QRect(x, top, panel_w, h)

    def _reposition_playlist_panel(self) -> None:
        """Keep the drawer glued to the right edge while the window resizes."""
        if self._playlist_panel is not None and self._playlist_panel.isVisible():
            self._playlist_panel._stop_anim()
            self._playlist_panel.setGeometry(self._playlist_panel_target_geometry())

    def _sync_playlist_btn(self) -> None:
        """Reflect the drawer's visible state on the footer ☰ button."""
        visible = (
            self._playlist_panel is not None and self._playlist_panel.isVisible()
        )
        controls = self.footer_bar.audio_controls
        if controls is not None:
            controls._set_playlist_btn(visible)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reposition_playlist_panel()

    def import_to_playlist(self, songs: list[dict]) -> None:
        """Add songs to the queue; start playing when the queue was empty."""
        if not songs:
            return
        if not self.playlist.queue:
            self.playlist.set_queue(songs)
            self.playlist.play_index(0)
        else:
            self.playlist.add_songs(songs)

    def import_playlist_from_library(self) -> None:
        """Import the whole media library in natural order (panel button)."""
        playlist_page = self.content_stack._pages.get(PageRoute.PLAYLIST)
        if playlist_page is None or not getattr(playlist_page, "_all_songs", []):
            print("歌单为空，请先在「歌单」页扫描文件夹")
            return
        songs = playlist_page.get_all_songs()
        self.playlist.set_queue(songs)
        self.playlist.play_index(0)
        print(f"已导入 {len(songs)} 首到播放列表")

    def _show_welcome_dialog(self) -> None:
        """Show the non-modal welcome guide dialog."""
        from PyQt6.QtWidgets import (
            QCheckBox,
            QDialog,
            QDialogButtonBox,
            QLabel,
            QPushButton,
            QVBoxLayout as QVBL,
        )

        dlg = QDialog()
        dlg.setWindowTitle("欢迎使用集成歌曲编辑器")
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.setMinimumSize(480, 440)
        dlg.resize(520, 480)

        dlg.move(
            self.frameGeometry().center() - dlg.rect().center()
        )

        lay = QVBL(dlg)
        lay.setContentsMargins(28, 24, 28, 16)
        lay.setSpacing(12)

        title = QLabel("集成歌曲编辑器")
        title.setStyleSheet("font-size: 24px; font-weight: bold;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(title)

        sub = QLabel("音频播放 · 歌词制作 · 元信息编辑 · 歌单媒体库")
        sub.setStyleSheet("font-size: 13px; color: gray;")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(sub)

        lay.addSpacing(4)

        for text in [
            "1. 🗂 歌单媒体库：在「歌单」页选择文件夹，扫描成树状歌单",
            "2. 📃 播放列表：把歌单导入播放列表，点击底部右侧☰「播放列表」查看",
            "3. ▶ 播放控制：空格键播放/暂停，← → 快进快退 5 秒，底部切换播放模式",
            "4. 📝 歌词制作：在「歌词制作」页导入歌词，播放中按空格打时间戳",
            "5. 🏷 编辑元信息：改标题/歌手/封面，甚至重命名音频文件",
            "6. ⚙ 偏好与快捷键：全部可在「设置」页自定义",
        ]:
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 14px;")
            lay.addWidget(lbl)

        lay.addSpacing(8)

        btn_sync = QPushButton("→ 前往歌词制作")
        btn_sync.setStyleSheet(
            "QPushButton { font-size: 15px; padding: 8px 16px; }"
        )
        btn_sync.clicked.connect(lambda: (
            self.content_stack.set_page(PageRoute.SYNCHRONIZER),
            dlg.close(),
        ))
        lay.addWidget(btn_sync, alignment=Qt.AlignmentFlag.AlignCenter)

        lay.addStretch()

        cb = QCheckBox("启动时不再显示此引导")
        cb.setStyleSheet("font-size: 13px; color: #888888;")
        lay.addWidget(cb)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(dlg.close)
        lay.addWidget(btns)

        dlg.finished.connect(lambda _: self._on_welcome_closed(cb.isChecked()))

        dlg.show()

    def _on_welcome_closed(self, checked: bool) -> None:
        """Persist the welcome-skip preference after the dialog closes."""
        if checked:
            prefs = self.config.get_preferences()
            prefs["showWelcome"] = False
            self.config.set_preferences(prefs)

    def _show_help_dialog(self) -> None:
        """Show the help dialog with feature overview, workflow, and shortcuts."""
        from PyQt6.QtWidgets import (
            QDialog,
            QDialogButtonBox,
            QLabel,
            QTabWidget,
            QScrollArea,
            QWidget,
            QVBoxLayout as QVBL,
            QHBoxLayout as QHBL,
        )
        from ..core.keybinding import (
            ACTION_GROUPS,
            ACTION_LABELS,
            action_to_string,
        )

        dialog = QDialog(self)
        dialog.setWindowTitle("帮助")
        dialog.resize(720, 560)
        dialog.setMinimumSize(600, 420)

        layout = QVBL(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        tabs = QTabWidget()
        layout.addWidget(tabs, stretch=1)

        def _make_tab(title: str) -> tuple[QScrollArea, QVBL]:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            container = QWidget()
            lay = QVBL(container)
            lay.setContentsMargins(24, 20, 24, 20)
            lay.setSpacing(14)
            scroll.setWidget(container)
            tabs.addTab(scroll, title)
            return scroll, lay

        def _section(lay: QVBL, title: str, desc: str) -> None:
            """Add a titled section to a layout."""
            tl = QLabel(title)
            tl.setStyleSheet("font-size: 15px; font-weight: bold;")
            lay.addWidget(tl)
            dl = QLabel(desc)
            dl.setStyleSheet("font-size: 13px;")
            dl.setWordWrap(True)
            lay.addWidget(dl)

        _, lay_about = _make_tab("关于")
        for text, style in [
            ("集成歌曲编辑器", "font-size: 22px; font-weight: bold;"),
            (
                "一款为歌曲制作滚动歌词（LRC 文件）的桌面工具。\n"
                "边听歌边按空格键，逐行打上时间戳，轻松完成打轴。\n\n"
                "支持多选编辑、批量删除、相邻行合并、AI 辅助翻译、\n"
                "主题自定义、快捷键全自定义等功能。",
                "font-size: 14px; line-height: 1.6;",
            ),
            (
                "✨ 你可以用它来：\n"
                "• 给喜欢的歌曲制作精准的滚动歌词\n"
                "• 为外语歌曲添加中文翻译\n"
                "• 修正网上下载的歌词时间不准的问题\n"
                "• 用 AI 帮忙翻译歌词（支持 OpenAI 兼容接口）\n"
                "• 批量删除、合并歌词行，高效整理歌词\n"
                "• 编辑音频元数据（ID3 / VorbisComment）和封面图\n"
                "• 根据个人喜好调整主题颜色、亮暗模式和显示风格",
                "font-size: 13px; line-height: 1.8;",
            ),
            (
                "💡 提示：按 ? 键或点击顶栏的 ? 按钮可随时打开此帮助",
                "font-size: 12px; color: gray;",
            ),
        ]:
            lbl = QLabel(text)
            lbl.setStyleSheet(style)
            lbl.setWordWrap(True)
            lay_about.addWidget(lbl)
        lay_about.addStretch()

        _, lay_flow = _make_tab("使用流程")
        steps = [
            ("① 载入歌曲",
             "在「歌单」页选择文件夹并扫描，右键某个文件夹或歌曲即可"
             "「导入到播放列表」；也可以直接把文件拖到窗口底部。\n"
             "载入后主页会显示封面和滚动歌词轴，波形图会自动生成。"),
            ("② 播放列表与播放模式",
             "底部右侧☰「播放列表」按钮打开播放队列抽屉，可搜索、移除（-）、"
             "添加到下一首（+）、查看歌曲信息（…）、清空队列。\n"
             "底部「播放模式」按钮点击后弹出菜单，自由选择：单次播放、"
             "顺序播放、循环播放、单曲循环、随机播放。\n"
             "在「歌词制作」页编辑歌词时，播放模式会锁定为单次播放，"
             "防止编辑到一半自动切歌。"),
            ("③ 导入歌词",
             "歌词直接内嵌在音频文件中，选择歌曲即可载入。\n"
             "点击「歌词制作」页面的「导入」按钮可把 LRC 文本合并进当前歌曲；"
             "「导出」可另存为 .lrc 文件。\n"
             "也可以直接在歌词输入框中粘贴歌词，按 Enter 提交。"),
            ("④ 开始打轴",
             "这是最核心的步骤：\n"
             "• 播放音频，听到某句歌词开始时按 空格键 → 自动记录当前时间\n"
             "• 光标自动跳到下一行，继续听、继续按空格\n"
             "• 波形图可以帮你预判歌词出现的位置\n"
             "• 可以调慢播放速度（右下角滑块），慢速精准打轴"),
            ("⑤ 精细编辑",
             "打轴完成后进入编辑阶段：\n"
             "• 点击时间戳按钮 → 跳转到该位置复听\n"
             "• Backspace → 删除当前行的时间戳（重新打）\n"
             "• Delete → 彻底删除选中的歌词行\n"
             "• 双击歌词文字 → 内联编辑文本\n"
             "• 右键菜单 → 编辑 / 拆分 / 追加新行\n"
             "• Ctrl+H → 合并相邻选中行，保留首行的时间戳"),
            ("⑥ 保存导出",
             "• Ctrl+S 保存 → 把歌词内嵌写入当前音频文件\n"
             "• Ctrl+Shift+S 导出 → 另存为 .lrc 文件\n"
             "• 退出、切歌或导入另一份歌词前会自动保存修改\n"
             "• 「导入」可把 .lrc/.txt 的内容内嵌进当前歌曲"),
        ]
        for title, desc in steps:
            _section(lay_flow, title, desc)
        lay_flow.addStretch()

        _, lay_edit = _make_tab("歌词编辑")
        edit_sections = [
            ("🖱️ 多选操作",
             "• Ctrl+左键 点击歌词行 → 加入或移出多选（虚线边框标记）\n"
             "• Ctrl+A → 全选所有歌词行\n"
             "• Shift+↓ 或 Shift+D → 选中当前行到末行\n"
             "• Shift+↑ 或 Shift+U → 选中首行到当前行\n"
             "• 单击任意行 → 取消多选，单选该行\n"
             "• Esc → 取消所有选择\n"
             "• 双击选中行的时间戳 → 按同一差值移动选区，越界的行停在歌头或歌尾\n"
             "• 多选后按空格：首行无时间戳时首次打戳，其余行继承选区时间间隔\n"
             "• 选中过时间戳后按空格，以该行作基准平移整个选区\n"
             "• 多选后可以批量删除、合并和打轴"),
            ("🗑️ 删除歌词行",
             "• Delete 键 → 删除所有选中的行（完全删除，含时间和翻译）\n"
             "• Backspace 键 → 仅清除时间戳，保留歌词文本\n"
             "• 支持单选和多选批量删除\n"
             "• 所有删除操作均可 Ctrl+Z 撤销"),
            ("🔗 合并歌词行",
             "• Ctrl+H → 将选中的相邻行合并为一行\n"
             "• 合并保留首行的时间戳，拼接所有文本内容\n"
             "• 仅相邻行可合并（不相邻会提示错误）\n"
             "• 示例：选中第 1,2,3 行按 Ctrl+H → 合并为一行"),
            ("✂️ 拆分歌词行",
             "• Ctrl+D 或右键菜单「拆分」→ 进入拆分模式\n"
             "• 在文本中插入 // 标记拆分位置，按 Enter 确认\n"
             "• 单行编辑或拆分模式下按 Ctrl+Enter，在光标处拆分\n"
             "• 拆分后选中第二行，多处拆分时也是如此\n"
             "• // 标记会被完全移除，不会出现在最终歌词中"),
            ("📝 追加和复制",
             "• Ctrl+右键 点击歌词行 → 在该行下方追加空行（继承时间戳）\n"
             "• Ctrl+C → 复制当前行到下方（同样文本和时间戳）\n"
             "• 歌词输入框支持多行粘贴，Enter 提交"),
            ("🌐 翻译模式",
             "• Ctrl+T → 切换翻译编辑模式\n"
             "• 每行下方出现翻译输入框，可直接编辑\n"
             "• 「模式匹配」→ 粘贴带翻译的 LRC，自动按时间戳匹配\n"
             "• 「AI 辅助翻译」→ 调用 AI API 批量翻译（需配置模型）"),
        ]
        for title, desc in edit_sections:
            _section(lay_edit, title, desc)
        lay_edit.addStretch()

        _, lay_keys = _make_tab("快捷键参考")
        note = QLabel("下面列出了所有默认快捷键，你可以在「设置」页面修改它们。")
        note.setStyleSheet("font-size: 12px; color: gray;")
        note.setWordWrap(True)
        lay_keys.addWidget(note)
        for group_name, actions in ACTION_GROUPS:
            group_lbl = QLabel(group_name)
            group_lbl.setStyleSheet(
                "font-size: 14px; font-weight: bold; margin-top: 4px;"
            )
            lay_keys.addWidget(group_lbl)
            for act in actions:
                label = ACTION_LABELS.get(act, act.value)
                binding_str = action_to_string(act)
                row = QHBL()
                key_lbl = QLabel(binding_str)
                key_lbl.setStyleSheet(
                    "font-size: 12px; font-family: Consolas, monospace; "
                    "background: palette(midlight); padding: 2px 8px; "
                    "border-radius: 3px;"
                )
                key_lbl.setFixedWidth(200)
                row.addWidget(key_lbl)
                desc_lbl = QLabel(label)
                desc_lbl.setStyleSheet("font-size: 13px;")
                row.addWidget(desc_lbl, stretch=1)
                lay_keys.addLayout(row)
        lay_keys.addStretch()

        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btn_box.rejected.connect(dialog.reject)
        layout.addWidget(btn_box)

        dialog.exec()

    def update_preferences(self, prefs: dict) -> None:
        """Apply preference changes to all components."""
        self.config.set_preferences(prefs)
        self._apply_format_options(prefs)
        self.preferences_changed.emit(dict(prefs))
        self._pending_theme = prefs
        self._prefs_debounce.start()

    def _apply_format_options(self, prefs: dict) -> None:
        """Update trim/format options immediately from *prefs*."""
        space_start = prefs.get("spaceStart", 1)
        space_end = prefs.get("spaceEnd", 0)
        self._trim_options = TrimOptions(
            trim_start=space_start >= 0,
            trim_end=space_end >= 0,
        )
        self._format_options = FormatOptions(
            space_start=space_start,
            space_end=space_end,
            fixed=prefs.get("fixed", 3),
            end_of_line="\r\n",
        )
        self.lrc_state.update_format_options(self._format_options)

    def _apply_pending_theme(self) -> None:
        """Apply the latest pending theme (debounced QSS rebuild)."""
        prefs = self._pending_theme
        self._pending_theme = None
        if prefs is None:
            return
        from .content_stack import apply_theme
        apply_theme(prefs)

    @property
    def format_options(self) -> FormatOptions:
        return self._format_options

    @property
    def trim_options(self) -> TrimOptions:
        return self._trim_options
