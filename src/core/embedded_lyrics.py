"""Read and write lyrics embedded inside audio files (ID3 USLT / Vorbis / MP4)."""

from __future__ import annotations

import os

import mutagen

AUDIO_EXTENSIONS = (".mp3", ".flac", ".m4a", ".mp4", ".ogg", ".opus", ".oga", ".wav")


def is_audio_file(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in AUDIO_EXTENSIONS


def read_embedded_lyrics(path: str) -> str:
    """Return the embedded lyric text of *path*, or "" when absent."""
    try:
        audio = mutagen.File(path)
    except Exception:
        return ""
    if audio is None:
        return ""
    tags = getattr(audio, "tags", None)
    if tags is None:
        return ""
    try:
        from mutagen.id3 import ID3

        if isinstance(tags, ID3):
            frames = tags.getall("USLT")
            if frames:
                return str(frames[0].text or "")
            return ""
        for key in ("LYRICS", "lyrics", "UNSYNCEDLYRICS", "unsyncedlyrics", "\xa9lyr"):
            value = tags.get(key)
            if value:
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else ""
                return str(value)
        # MP4 stores the unmapped key through __getitem__ on the tag list.
        try:
            value = tags["\xa9lyr"]
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            return str(value)
        except Exception:
            pass
    except Exception:
        return ""
    return ""


def has_embedded_lyrics(path: str) -> bool:
    return bool(read_embedded_lyrics(path).strip())


def write_embedded_lyrics(path: str, text: str) -> None:
    """Embed *text* into the audio file's tags, raising on failure."""
    audio = mutagen.File(path)
    if audio is None:
        raise OSError(f"无法打开音频文件：{path}")
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        from mutagen.id3 import ID3, USLT

        if audio.tags is None:
            try:
                audio.add_tags()
            except Exception:
                pass
        tags = audio.tags
        tags.delall("USLT")
        tags.add(USLT(encoding=3, lang="xxx", desc="", text=text))
        audio.save()
        return

    tags = audio.tags
    if tags is None:
        try:
            audio.add_tags()
            tags = audio.tags
        except Exception as error:
            raise OSError(f"无法创建标签：{error}") from error
    if ext in (".m4a", ".mp4"):
        tags["\xa9lyr"] = text
    else:
        tags["LYRICS"] = text
    audio.save()


def clear_embedded_lyrics(path: str) -> None:
    """Remove embedded lyrics while keeping every other tag."""
    audio = mutagen.File(path)
    if audio is None:
        return
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        tags = audio.tags
        if tags is not None:
            tags.delall("USLT")
            audio.save()
        return
    tags = audio.tags
    if tags is None:
        return
    if ext in (".m4a", ".mp4"):
        tags.pop("\xa9lyr", None)
    else:
        for key in ("LYRICS", "lyrics"):
            tags.pop(key, None)
    audio.save()
