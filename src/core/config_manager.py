"""Configuration manager — JSON-based persistence for app settings."""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, Optional

from PyQt6.QtCore import QIODevice, QSaveFile, QStandardPaths

from .crypto_utils import encrypt, decrypt


class ConfigManager:
    """Manages persistent and session-scoped application configuration."""

    APP_NAME = "lrc-maker"

    def __init__(self) -> None:
        base = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppDataLocation
        )
        self._data_dir = os.path.join(base, self.APP_NAME)
        os.makedirs(self._data_dir, exist_ok=True)

        self._config_path = os.path.join(self._data_dir, "config.json")
        self._draft_path = os.path.join(self._data_dir, "draft.lrc")
        self._playlist_cache_path = os.path.join(
            self._data_dir, "playlist_cache.json"
        )

        self._config: Optional[Dict[str, Any]] = None

        self._session: Dict[str, Any] = {}

    def _load_config(self) -> Dict[str, Any]:
        if self._config is not None:
            return self._config
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                self._config = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            self._config = {}
        return self._config

    def _save_config(self) -> None:
        if self._config is not None:
            with open(self._config_path, "w", encoding="utf-8") as f:
                json.dump(self._config, f, ensure_ascii=False, indent=2)

    def get_preferences(self) -> Dict[str, Any]:
        return self._load_config().get("preferences", {})

    def set_preferences(self, data: Dict[str, Any]) -> None:
        cfg = self._load_config()
        cfg["preferences"] = data
        self._save_config()

    def get_home_card_options(self) -> Dict[str, Any]:
        options = self._load_config().get("homeLyricCard", {})
        return dict(options) if isinstance(options, dict) else {}

    def set_home_card_options(self, options: Dict[str, Any]) -> None:
        self._load_config()["homeLyricCard"] = dict(options)
        self._save_config()

    def get_lyric_share_options(self) -> Dict[str, Any]:
        options = self._load_config().get("lyricShare", {})
        return dict(options) if isinstance(options, dict) else {}

    def set_lyric_share_options(self, options: Dict[str, Any]) -> None:
        self._load_config()["lyricShare"] = dict(options)
        self._save_config()

    def get_lyric(self) -> str:
        """Read the draft file from AppData, or an empty string when absent."""
        try:
            with open(self._draft_path, "r", encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def set_lyric(self, text: str) -> None:
        """Write the draft file to AppData."""
        self.write_lyric_file(self._draft_path, text)

    def get_unsourced_archive_path(self, text: str) -> str:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        return os.path.join(self._data_dir, "lyric-recovery", f"{digest}.lrc")

    @staticmethod
    def write_lyric_file(path: str, text: str) -> None:
        """Replace a lyric file atomically after the entire UTF-8 write succeeds."""
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        output = QSaveFile(path)
        data = text.encode("utf-8")
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        if output.write(data) != len(data):
            output.cancelWriting()
            raise OSError(output.errorString())
        if not output.commit():
            raise OSError(output.errorString())

    def delete_draft(self) -> None:
        """Delete the draft file if it exists."""
        try:
            os.remove(self._draft_path)
        except FileNotFoundError:
            pass

    def get_session(self, key: str, default: Any = None) -> Any:
        return self._session.get(key, default)

    def set_session(self, key: str, value: Any) -> None:
        self._session[key] = value

    def get_audio_src(self) -> str:
        return self.get_session("audioSrc", "")

    def set_audio_src(self, src: str) -> None:
        self.set_session("audioSrc", src)

    def get_sync_mode(self) -> int:
        return self.get_session("syncMode", 0)

    def set_sync_mode(self, mode: int) -> None:
        self.set_session("syncMode", mode)

    def get_lyric_bookmarks(self, path: str) -> list[int]:
        """Return saved bookmark indices for a lyric source."""
        all_bookmarks = self._load_config().get("lyricBookmarks", {})
        values = all_bookmarks.get(os.path.normcase(os.path.abspath(path)), [])
        result = []
        for value in values:
            try:
                result.append(int(value))
            except (TypeError, ValueError):
                continue
        return result

    def set_lyric_bookmarks(self, path: str, indices: set[int]) -> None:
        if not path:
            return
        all_bookmarks = self._load_config().setdefault("lyricBookmarks", {})
        key = os.path.normcase(os.path.abspath(path))
        if indices:
            all_bookmarks[key] = sorted(indices)
        else:
            all_bookmarks.pop(key, None)
        self._save_config()

    def has_lyric_bookmarks(self, path: str) -> bool:
        """Whether this lyric file carries any bookmark or saved checkpoint."""
        return bool(path and self.get_lyric_bookmarks(path))

    def get_select_index(self) -> int:
        return self.get_session("selectIndex", 0)

    def set_select_index(self, index: int) -> None:
        self.set_session("selectIndex", index)

    def get_remember_last_lrc(self) -> bool:
        return self.get_preferences().get("rememberLastLrc", True)

    def get_remember_last_mp3(self) -> bool:
        return self.get_preferences().get("rememberLastMp3", True)

    def remember_lrc_path(self, path: str) -> None:
        """Set *lastLrcPath* if the remember-Last-LRC preference is on."""
        if self.get_remember_last_lrc():
            self.set_last_lrc_path(path)

    def remember_mp3_path(self, path: str) -> None:
        """Set *lastMp3Path* if the remember-last-MP3 preference is on."""
        if self.get_remember_last_mp3():
            self.set_last_mp3_path(path)

    def get_remember_playback_rate(self) -> bool:
        return self.get_preferences().get("rememberPlaybackRate", True)

    def get_show_save_warning(self) -> bool:
        return self.get_preferences().get("showSaveWarning", True)

    def get_show_welcome(self) -> bool:
        """Whether to show the welcome/guide dialog on startup."""
        return self.get_preferences().get("showWelcome", True)

    def get_enable_smart_import(self) -> bool:
        return self.get_preferences().get("enableSmartImport", True)

    def get_reaction_time_ms(self) -> int:
        """Reaction time offset in milliseconds (default 100)."""
        return self.get_preferences().get("reactionTimeMs", 100)

    def get_undo_seek_back_seconds(self) -> float:
        """Seconds to seek back after undoing a timestamp (default 3.0)."""
        return float(self.get_preferences().get("undoSeekBackSeconds", 3.0))

    def get_remember_draft(self) -> bool:
        return self.get_preferences().get("rememberDraft", True)

    def get_default_browse_dir(self) -> str:
        return self.get_preferences().get("defaultBrowseDir", "D:/歌手")

    def get_default_cover_browse_dir(self) -> str:
        """Default directory for browsing cover art images."""
        return self.get_preferences().get(
            "defaultCoverBrowseDir",
            self.get_default_browse_dir(),
        )

    def get_last_lrc_path(self) -> str:
        return self._load_config().get("lastLrcPath", "")

    def set_last_lrc_path(self, path: str) -> None:
        cfg = self._load_config()
        cfg["lastLrcPath"] = path
        self._save_config()

    def get_last_mp3_path(self) -> str:
        return self._load_config().get("lastMp3Path", "")

    def set_last_mp3_path(self, path: str) -> None:
        cfg = self._load_config()
        cfg["lastMp3Path"] = path
        self._save_config()

    def get_draft_path(self) -> str:
        """Return the draft file path (AppData/draft.lrc)."""
        return self._draft_path

    def get_last_playback_rate(self) -> float:
        return self._load_config().get("lastPlaybackRate", 1.0)

    def set_last_playback_rate(self, rate: float) -> None:
        cfg = self._load_config()
        cfg["lastPlaybackRate"] = rate
        self._save_config()

    def get_last_volume(self) -> Dict[str, Any]:
        """Restore the last-session output volume and mute state."""
        return {
            "volume": float(self._load_config().get("lastVolume", 1.0)),
            "muted": bool(self._load_config().get("lastMuted", False)),
        }

    def set_last_volume(self, volume: float, muted: bool) -> None:
        """Persist the output volume and mute state."""
        cfg = self._load_config()
        cfg["lastVolume"] = float(volume)
        cfg["lastMuted"] = bool(muted)
        self._save_config()

    def get_last_play_mode(self) -> int:
        """Restore the last-session playback mode."""
        return int(self._load_config().get("lastPlayMode", 0))

    def set_last_play_mode(self, mode: int) -> None:
        """Persist the playback mode."""
        cfg = self._load_config()
        cfg["lastPlayMode"] = int(mode)
        self._save_config()

    def get_keybindings(self) -> Dict[str, Any]:
        """Get user-defined keybinding overrides."""
        return self._load_config().get("keybindings", {})

    def set_keybindings(self, data: Dict[str, Any]) -> None:
        """Save user-defined keybinding overrides."""
        cfg = self._load_config()
        cfg["keybindings"] = data
        self._save_config()

    def get_api_configs(self) -> "list[dict[str, str]]":
        """Return the decrypted API configs that have url, api_key and model."""
        raw_cfg = self._load_config()

        if "apiConfig" in raw_cfg and "apiConfigs" not in raw_cfg:
            old = raw_cfg.pop("apiConfig")
            migrated = {
                "name": encrypt("默认") if old.get("url") else "",
                "url": old.get("url", ""),
                "api_key": old.get("api_key", ""),
                "model": old.get("model", ""),
            }
            raw_cfg["apiConfigs"] = [migrated]
            self._save_config()

        raw_list: list[dict[str, str]] = raw_cfg.get("apiConfigs", [])
        result: list[dict[str, str]] = []
        for entry in raw_list:
            cfg: dict[str, str] = {}
            for field in ("name", "url", "api_key", "model"):
                ciphertext = entry.get(field, "")
                try:
                    cfg[field] = decrypt(ciphertext) if ciphertext else ""
                except Exception:
                    cfg[field] = ""
            if cfg.get("url") and cfg.get("api_key") and cfg.get("model"):
                result.append(cfg)
        return result

    def add_api_config(
        self, name: str, url: str, api_key: str, model: str
    ) -> None:
        """Encrypt and append a new API configuration."""
        cfg = self._load_config()
        if "apiConfig" in cfg and "apiConfigs" not in cfg:
            self.get_api_configs()
            cfg = self._load_config()
        configs: list[dict[str, str]] = cfg.get("apiConfigs", [])
        configs.append({
            "name": encrypt(name) if name else "",
            "url": encrypt(url) if url else "",
            "api_key": encrypt(api_key) if api_key else "",
            "model": encrypt(model) if model else "",
        })
        cfg["apiConfigs"] = configs
        self._save_config()

    def remove_api_config(self, index: int) -> None:
        """Remove an API configuration by its index in the list."""
        cfg = self._load_config()
        configs: list[dict[str, str]] = cfg.get("apiConfigs", [])
        if 0 <= index < len(configs):
            configs.pop(index)
            cfg["apiConfigs"] = configs
            self._save_config()

    def has_api_configs(self) -> bool:
        """Return True when at least one API config is saved."""
        return len(self.get_api_configs()) > 0

    MAX_MODEL_CACHE_ENTRIES = 20

    def get_model_cache(self, key: str) -> "list[str]":
        """Return the remembered model ids fetched for *key* (empty when unknown)."""
        cache = self._load_config().get("apiModelCache")
        if not isinstance(cache, dict):
            return []
        entry = cache.get(key)
        if not isinstance(entry, list):
            return []
        return [m for m in entry if isinstance(m, str)]

    def set_model_cache(self, key: str, models: "list[str]") -> None:
        """Remember fetched model ids for *key*, keeping only the newest entries."""
        cfg = self._load_config()
        cache = cfg.get("apiModelCache")
        if not isinstance(cache, dict):
            cache = {}
        cache.pop(key, None)
        cache[key] = [m for m in models if isinstance(m, str)]
        while len(cache) > self.MAX_MODEL_CACHE_ENTRIES:
            cache.pop(next(iter(cache)))
        cfg["apiModelCache"] = cache
        self._save_config()

    def get_playlist_cache(self) -> "dict[str, Any]":
        """Read the playlist cache JSON (scan results + likes)."""
        try:
            with open(self._playlist_cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def set_playlist_cache(self, data: "dict[str, Any]") -> None:
        """Write the playlist cache JSON."""
        with open(self._playlist_cache_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def get_playlist_root_dirs(self) -> "list[str]":
        """Return the cached root directories for playlist scanning."""
        return self.get_playlist_cache().get("root_dirs", [])

    def toggle_playlist_like(self, path: str) -> bool:
        """Toggle the liked state of a song; returns the new state."""
        cache = self.get_playlist_cache()
        songs: list[dict] = cache.get("songs", [])
        for song in songs:
            if song.get("path") == path:
                song["liked"] = not song.get("liked", False)
                result = song["liked"]
                break
        else:
            return False
        cache["songs"] = songs
        self.set_playlist_cache(cache)
        return result

    def get_play_queue(self) -> "dict[str, Any]":
        """Return the saved play queue: {"songs": [...], "index": int}."""
        data = self._load_config().get("playQueue", {})
        return data if isinstance(data, dict) else {}

    def set_play_queue(self, songs: "list[dict[str, Any]]", index: int) -> None:
        """Persist the play queue and current index."""
        cfg = self._load_config()
        cfg["playQueue"] = {"songs": songs, "index": index}
        self._save_config()
