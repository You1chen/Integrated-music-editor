"""Embed every sidecar .lrc into its sibling audio file.

Usage:
    uv run python scripts/embed_lrc.py --root "D:/歌手" [--dry-run]
                                [--backup-dir "D:/歌手_lrc_backup"] [--keep-lrc]

After embedding, each .lrc is moved (not deleted) into ``backup-dir`` so the
operation can be rolled back. Config bookmarks keyed by the old .lrc path are
re-keyed to the audio path.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core.embedded_lyrics import (
    read_embedded_lyrics,
    write_embedded_lyrics,
)


def find_pairs(root: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    for lrc in sorted(root.rglob("*.lrc")):
        stem = lrc.with_suffix("")
        for ext in (".mp3", ".flac", ".m4a"):
            audio = stem.with_suffix(ext)
            if audio.is_file():
                pairs.append((lrc, audio))
                break
    return pairs


def read_text(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            return path.read_text(encoding=enc)
        except (UnicodeError, OSError):
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def migrate_config(lrc_to_audio: dict[str, str], dry_run: bool) -> int:
    try:
        from src.core.config_manager import ConfigManager

        config = ConfigManager()
        data = config._load_config()
    except Exception as error:  # pragma: no cover - depends on local config
        print(f"[config] skip: {error}")
        return 0
    changed = 0
    bookmarks = data.get("lyricBookmarks")
    if isinstance(bookmarks, dict):
        for old in list(bookmarks.keys()):
            audio = lrc_to_audio.get(os.path.normcase(os.path.abspath(old)))
            if audio:
                bookmarks[os.path.normcase(os.path.abspath(audio))] = bookmarks.pop(old)
                changed += 1
    last_lrc = data.get("lastLrcPath")
    if last_lrc:
        audio = lrc_to_audio.get(os.path.normcase(os.path.abspath(last_lrc)))
        if audio:
            data["lastLrcPath"] = audio
            changed += 1
    if changed and not dry_run:
        config._save_config()
    return changed


def migrate_playlist_cache(audio_paths: set[str], dry_run: bool) -> int:
    try:
        from src.core.config_manager import ConfigManager

        config = ConfigManager()
        cache = config.get_playlist_cache()
    except Exception as error:
        print(f"[cache] skip: {error}")
        return 0
    changed = 0
    for song in cache.get("songs", []):
        song_path = os.path.normcase(os.path.abspath(song.get("path", "")))
        if song_path in audio_paths:
            has = bool(read_embedded_lyrics(song["path"]).strip())
            if song.get("has_lrc") != has:
                song["has_lrc"] = has
                changed += 1
    if changed and not dry_run:
        config.set_playlist_cache(cache)
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="D:/歌手")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep-lrc", action="store_true", help="leave .lrc files in place")
    parser.add_argument("--backup-dir", default="")
    parser.add_argument("--force", action="store_true", help="overwrite existing embedded lyrics")
    args = parser.parse_args()

    root = Path(args.root)
    if not root.is_dir():
        print(f"root not found: {root}")
        return 2
    backup_dir = Path(args.backup_dir) if args.backup_dir else root.parent / (
        "lrc_backup_" + time.strftime("%Y%m%d_%H%M%S")
    )

    pairs = find_pairs(root)
    print(f"found {len(pairs)} .lrc + audio pairs under {root}")
    ok = skipped = failed = 0
    migrated: dict[str, str] = {}
    for lrc, audio in pairs:
        text = read_text(lrc)
        try:
            existing = read_embedded_lyrics(str(audio))
            if existing.strip() and not args.force and existing.strip() != text.strip():
                print(f"[skip] already has different embedded lyrics: {audio}")
                skipped += 1
                continue
            if not args.dry_run:
                write_embedded_lyrics(str(audio), text)
                check = read_embedded_lyrics(str(audio))
                if check.strip() != text.strip():
                    print(f"[fail] read-back mismatch: {audio}")
                    failed += 1
                    continue
                if not args.keep_lrc:
                    target = backup_dir / lrc.relative_to(root)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(lrc), str(target))
            migrated[os.path.normcase(os.path.abspath(str(lrc)))] = str(audio)
            ok += 1
            print(f"[ok] {lrc.relative_to(root)} -> embedded in {audio.name}")
        except Exception as error:
            failed += 1
            print(f"[fail] {lrc}: {error}")

    if not args.dry_run:
        moved_last = migrate_config(migrated, args.dry_run)
        cache_changed = migrate_playlist_cache(
            {os.path.normcase(os.path.abspath(v)) for v in migrated.values()}, args.dry_run
        )
        print(f"config entries re-keyed: {moved_last}; playlist cache updated: {cache_changed}")
    print(f"done: ok={ok} skipped={skipped} failed={failed}")
    if ok and not args.keep_lrc and not args.dry_run:
        print(f"original .lrc files moved to: {backup_dir}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
