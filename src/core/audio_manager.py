"""Audio manager — wraps QMediaPlayer to provide the app's audio playback."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum, auto
from typing import Any, Optional

from PyQt6.QtCore import (
    QObject,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer

from .lrc_parser import guard


class AudioState(IntEnum):
    """Types of audio state change notifications."""
    PAUSE_CHANGED = 0
    DURATION_LOADED = 1
    RATE_CHANGED = 2


@dataclass
class AudioStateData:
    """Payload for audio state change signals."""
    type: AudioState
    payload: Any


def extract_embedded_cover_image(path: str):
    """Read embedded cover art from *path* and return a QImage, or None."""
    if not path:
        return None
    try:
        from PyQt6.QtGui import QImage
        import mutagen
        from mutagen.id3 import APIC, ID3

        audio = mutagen.File(path)
        if audio is None:
            return None
        tags = getattr(audio, "tags", None)
        if isinstance(tags, ID3):
            apic = tags.getall("APIC")
            if apic:
                img = QImage.fromData(apic[0].data)
                if not img.isNull():
                    return img
        pics = getattr(audio, "pictures", None)
        if pics:
            img = QImage.fromData(pics[0].data)
            if not img.isNull():
                return img
    except Exception:
        pass
    return None


class AudioManager(QObject):
    """QMediaPlayer wrapper providing the app's audio API."""

    current_time_changed = pyqtSignal(float)
    state_changed = pyqtSignal(AudioStateData)
    error_occurred = pyqtSignal(str)
    duration_changed = pyqtSignal(float)
    # Emitted once the current source has reached LoadedMedia.  Unlike
    # durationChanged, this is a readiness notification and is not emitted
    # for the transient zero-duration reset some backends produce while a
    # source is being replaced.
    media_loaded = pyqtSignal()
    # Lets queue owners cancel a pending operation when another component
    # replaces the source directly (drag/drop, startup restore, etc.).
    source_changed = pyqtSignal(str)
    # UI consumers can now read the new source, including when it is cleared.
    current_source_changed = pyqtSignal(QUrl)
    file_metadata_changed = pyqtSignal()
    meta_data_changed = pyqtSignal()
    media_ended = pyqtSignal()

    _MS_TO_SEC = 0.001
    _TIMER_INTERVAL = 16

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)

        self.before_source_change: Callable[[QUrl], bool] | None = None
        self._player = QMediaPlayer()
        self._output = QAudioOutput()
        self._player.setAudioOutput(self._output)
        # A Bluetooth/HDMI endpoint can disappear and leave QAudioOutput bound to
        # a dead device: the player clock keeps running while nothing is audible.
        # Rebinding to the live default output recovers without a restart.
        self._devices = QMediaDevices(self)
        self._devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)
        # Switching the Windows default between two present devices does not
        # always change the device list, so also poll the default at a low rate.
        self._device_poll = QTimer(self)
        self._device_poll.setInterval(2000)
        self._device_poll.timeout.connect(self._follow_default_output)
        self._device_poll.start()
        # Position/playback state to restore after a deliberate decoder reload.
        self._pending_resume: tuple[str, float, bool] | None = None
        # A seek requested before the current media finished loading.
        self._pending_seek: tuple[str, float] | None = None
        self._ready_notified = False
        self._timestamp_target: float | None = None
        self._timestamp_timer = QTimer(self)
        self._timestamp_timer.setSingleShot(True)
        self._timestamp_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timestamp_timer.setInterval(90)
        self._timestamp_timer.timeout.connect(self._flush_timestamp)

        self._timer = QTimer()
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._emit_current_time)

        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.playbackStateChanged.connect(self._on_playback_state_changed)
        self._player.errorOccurred.connect(self._on_error)
        self._player.metaDataChanged.connect(self.meta_data_changed.emit)
        self._player.sourceChanged.connect(self.current_source_changed.emit)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)

    @property
    def src(self) -> str:
        """Get the current audio source URL."""
        return self._player.source().toString()

    @property
    def local_path(self) -> str:
        """Get the current audio source as a local file path, or an empty string."""
        src = self.src
        if not src:
            return ""
        path = QUrl(src).toLocalFile()
        return path if path and os.path.isfile(path) else ""

    @property
    def duration(self) -> float:
        """Get audio duration in seconds."""
        return self._player.duration() * self._MS_TO_SEC

    @property
    def paused(self) -> bool:
        """Check if audio is paused or stopped."""
        return self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState

    @property
    def playback_rate(self) -> float:
        """Get playback rate (linear scale)."""
        return self._player.playbackRate()

    @playback_rate.setter
    def playback_rate(self, rate: float) -> None:
        """Set playback rate (linear scale)."""
        self._player.setPlaybackRate(rate)
        self.state_changed.emit(AudioStateData(
            type=AudioState.RATE_CHANGED,
            payload=rate,
        ))

    @property
    def current_time(self) -> float:
        """Get current playback position in seconds."""
        return self._player.position() * self._MS_TO_SEC

    @current_time.setter
    def current_time(self, time: float) -> None:
        """Seek to position in seconds; defer until the media is loaded."""
        self._cancel_timestamp_seek()
        if self._player.duration() > 0:
            self._player.setPosition(int(time * 1000))
        elif self.src:
            self._pending_seek = (self.src, time)

    def seek_to_timestamp(self, time: float) -> None:
        """Apply the first click immediately, then keep only the latest rapid click."""
        if not self.src:
            return
        if self._timestamp_timer.isActive():
            self._timestamp_target = time
        else:
            self.current_time = time
            self._timestamp_timer.start()

    def _flush_timestamp(self) -> None:
        target = self._timestamp_target
        self._timestamp_target = None
        if target is not None:
            self.seek_to_timestamp(target)

    def _cancel_timestamp_seek(self) -> None:
        self._timestamp_timer.stop()
        self._timestamp_target = None

    @property
    def volume(self) -> float:
        """Get output volume in [0, 1]."""
        return self._output.volume()

    @volume.setter
    def volume(self, value: float) -> None:
        """Set output volume in [0, 1]."""
        self._output.setVolume(guard(value, 0.0, 1.0))

    @property
    def muted(self) -> bool:
        """Whether the output is muted."""
        return self._output.isMuted()

    @muted.setter
    def muted(self, value: bool) -> None:
        """Mute / unmute the output."""
        self._output.setMuted(bool(value))

    def toggle(self) -> None:
        """Toggle between play and pause."""
        if self._player.duration() > 0:
            if self.paused:
                self._player.play()
            else:
                self._player.pause()

    def play(self) -> None:
        """Start playback without toggling."""
        if self._player.duration() > 0:
            self._player.play()

    def restart(self) -> None:
        """Rewind to the start and play."""
        if self._player.duration() > 0:
            self.current_time = 0
            self._player.play()

    def step(self, modifiers: Any, offset: float, target: Optional[float] = None) -> float:
        """Adjust playback position with Alt (×0.2) and Shift (×0.5) modifiers."""
        if target is None:
            target = self.current_time

        alt = False
        shift = False
        if isinstance(modifiers, dict):
            alt = bool(modifiers.get('altKey', False))
            shift = bool(modifiers.get('shiftKey', False))
        else:
            alt = bool(modifiers & Qt.KeyboardModifier.AltModifier)
            shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        if alt:
            offset *= 0.2
        if shift:
            offset *= 0.5

        new_time = guard(offset + target, 0, self.duration)
        self.current_time = new_time
        return new_time

    def set_source(self, url: str) -> bool:
        """Load or replay a source after the application's change guard accepts it."""
        source = QUrl(url)
        if source != self._player.source() and self.before_source_change is not None:
            if not self.before_source_change(source):
                return False
        # Notify queue owners before QMediaPlayer starts emitting asynchronous
        # status/duration signals.  This lets them cancel a pending autoplay
        # for the source that has just been replaced.
        self._cancel_timestamp_seek()
        self.source_changed.emit(url)
        # Reloading the same URL is only needed after metadata changes. Keep the
        # output pipeline alive for ordinary seek/play calls.
        if source == self._player.source():
            position = self.current_time
            playing = not self.paused
            self._pending_resume = (source.toString(), position, playing)
            self._player.setSource(QUrl())
        else:
            # A pending seek/resume belongs to the previous track; applying it
            # to the newly loaded song would shift its whole timeline.
            self._pending_resume = None
            self._pending_seek = None
        self._ready_notified = False
        self._player.setSource(source)
        return True

    def release_current_source(self) -> tuple[str, float, bool]:
        """Detach the player from its file so the file can be rewritten safely."""
        url = self.src
        position = self.current_time
        playing = not self.paused
        self._player.stop()
        self._player.setSource(QUrl())
        return url, position, playing

    def rebind_audio_output(self) -> str:
        """Re-attach the player to the current default output device.

        Returns the device description. Playback position and state survive the
        swap, so a headset that reconnected mid-song resumes where it was.
        """
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            return ""
        position = self.current_time
        playing = not self.paused
        volume = self._output.volume()
        muted = self._output.isMuted()
        output = QAudioOutput(self)
        output.setDevice(device)
        output.setVolume(volume)
        output.setMuted(muted)
        old = self._output
        self._output = output
        self._player.setAudioOutput(output)
        old.deleteLater()
        if position > 0:
            self._player.setPosition(int(position * 1000))
        if playing:
            self._player.play()
        return device.description()

    def _on_audio_outputs_changed(self) -> None:
        """Follow the system default device so audio never stays on a dead one."""
        self._follow_default_output()

    def _follow_default_output(self) -> None:
        if self._player.source().isEmpty():
            return
        current = self._output.device()
        default = QMediaDevices.defaultAudioOutput()
        if default.isNull() or current.id() == default.id():
            return
        self.rebind_audio_output()

    def reload_after_file_change(self, url: str, position: float, playing: bool) -> bool:
        """Reopen a file that was rewritten on disk, restoring its position.

        Rewriting tags or artwork changes the file layout under the open handle,
        so the decoder must re-read it; otherwise every seek lands at a fixed
        offset until the source is reloaded by hand.
        """
        if not url:
            return False
        self._cancel_timestamp_seek()
        self._pending_resume = (url, position, playing)
        self._ready_notified = False
        self._player.setSource(QUrl())
        self._player.setSource(QUrl(url))
        return True

    def notify_file_metadata_changed(self, path: str) -> None:
        """Refresh current-track consumers after a successful tag write."""
        current = self.local_path
        try:
            is_current = bool(current and os.path.samefile(current, path))
        except OSError:
            return
        if is_current:
            self.file_metadata_changed.emit()

    @property
    def cover_image(self):
        """Return a QPixmap of the embedded cover art, or None when absent."""
        from PyQt6.QtGui import QImage, QPixmap
        from PyQt6.QtMultimedia import QMediaMetaData

        # Qt caches its metadata until the decoder reloads. For local files,
        # the disk is authoritative, including when a cover has been removed.
        source = self._player.source()
        if source.isLocalFile():
            img = extract_embedded_cover_image(self.local_path)
            return QPixmap.fromImage(img) if img is not None else None
        if not source.isEmpty():
            meta = self._player.metaData()
            for key in (QMediaMetaData.Key.CoverArtImage,
                        QMediaMetaData.Key.ThumbnailImage):
                img = meta.value(key)
                if isinstance(img, QImage) and not img.isNull():
                    return QPixmap.fromImage(img)
        return None

    def _emit_current_time(self) -> None:
        self.current_time_changed.emit(self.current_time)

    def _on_position_changed(self, _position: int) -> None:
        if self.paused:
            self.current_time_changed.emit(self.current_time)

    def _on_duration_changed(self, duration_ms: int) -> None:
        duration = duration_ms * self._MS_TO_SEC
        self.duration_changed.emit(duration)
        self.state_changed.emit(AudioStateData(
            type=AudioState.DURATION_LOADED,
            payload=duration,
        ))

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        """Forward source readiness and natural end-of-media notifications."""
        if status == QMediaPlayer.MediaStatus.LoadedMedia:
            # Qt's FFmpeg backend also enters LoadedMedia on pause. Do not
            # treat a pause/resume as a fresh load or restart pending autoplay.
            if not self._ready_notified:
                self._ready_notified = True
                self.media_loaded.emit()
                if self._pending_seek is not None:
                    url, seconds = self._pending_seek
                    self._pending_seek = None
                    if url == self.src:
                        self._player.setPosition(int(seconds * 1000))
                if self._pending_resume is not None:
                    url, position, playing = self._pending_resume
                    self._pending_resume = None
                    if url == self.src:
                        self._player.setPosition(int(position * 1000))
                        if playing:
                            self._player.play()
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._cancel_timestamp_seek()
            self.media_ended.emit()

    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._timer.start(self._TIMER_INTERVAL)
            self.state_changed.emit(AudioStateData(
                type=AudioState.PAUSE_CHANGED,
                payload=False,
            ))
        else:
            self._timer.stop()
            self.state_changed.emit(AudioStateData(
                type=AudioState.PAUSE_CHANGED,
                payload=True,
            ))

    def _on_error(self, error: QMediaPlayer.Error, error_string: str) -> None:
        error_messages = {
            QMediaPlayer.Error.ResourceError: "音频资源错误",
            QMediaPlayer.Error.FormatError: "不支持的音频格式",
            QMediaPlayer.Error.NetworkError: "音频网络错误",
            QMediaPlayer.Error.AccessDeniedError: "音频访问被拒绝",
        }
        msg = error_messages.get(error, error_string or "未知音频错误")
        self._cancel_timestamp_seek()
        self._pending_resume = None
        self._pending_seek = None
        self.error_occurred.emit(msg)
