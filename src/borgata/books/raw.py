"""Don's uploads into a dossier's raw/ folder (§7.4). File handling only; no DB.

A name must be a plain file name: no folders, no `..`, nothing hidden, no control
characters. An existing file is never overwritten: the upload lands as `name-1.ext`,
`name-2.ext`, ... instead. Uploads past the size cap are refused and leave nothing behind.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from borgata.vetting.omerta import is_clean

NAME_MAX = 200


class UploadError(Exception):
    pass


@dataclass(frozen=True)
class RawFile:
    name: str
    size: int
    modified: float


def raw_dir(dossier_path: Path) -> Path:
    return dossier_path / "raw"


def list_raw(dossier_path: Path) -> list[RawFile]:
    folder = raw_dir(dossier_path)
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")]
    return [
        RawFile(p.name, p.stat().st_size, p.stat().st_mtime) for p in sorted(files, key=_by_name)
    ]


def _by_name(p: Path) -> str:
    return p.name.lower()


def check_name(name: str) -> str:
    """The name as given if it is a safe plain file name, else UploadError."""
    if not name or len(name) > NAME_MAX:
        raise UploadError("a file needs a name of at most 200 characters")
    if "/" in name or "\\" in name or name in (".", ".."):
        raise UploadError(f"not a plain file name: {name!r}")
    if name.startswith("."):
        raise UploadError(f"hidden file names are not allowed: {name!r}")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise UploadError("file names may not contain control characters")
    return name


def free_name(folder: Path, name: str) -> str:
    """`name`, or the first `stem-N.suffix` that doesn't exist yet."""
    if not (folder / name).exists():
        return name
    path = Path(name)
    stem, suffix = (path.stem, path.suffix) if path.stem else (name, "")
    n = 1
    while (folder / f"{stem}-{n}{suffix}").exists():
        n += 1
    return f"{stem}-{n}{suffix}"


def save_upload(dossier_path: Path, name: str, chunks: Iterable[bytes], max_bytes: int) -> RawFile:
    """Write an upload into raw/. Returns the stored file (its name may have a suffix)."""
    folder = raw_dir(dossier_path)
    folder.mkdir(parents=True, exist_ok=True)
    check_name(name)
    while True:
        stored = free_name(folder, name)
        target = folder / stored
        if target.resolve().parent != folder.resolve():
            raise UploadError(f"not a plain file name: {name!r}")
        try:
            # O_EXCL: if someone else took the name in between, pick the next one.
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue
        break
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in chunks:
                size += len(chunk)
                if size > max_bytes:
                    raise UploadError(f"file is larger than {max_bytes // (1024 * 1024)} MB")
                out.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    if not _text_is_clean(target):
        target.unlink(missing_ok=True)
        raise UploadError(
            "this document looks like it contains a secret (Omertà); remove it and upload again"
        )
    return RawFile(stored, size, target.stat().st_mtime)


_TEXT_SUFFIXES = {
    ".md",
    ".txt",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".env",
    ".sql",
    ".html",
    ".xml",
    ".log",
    ".cfg",
    ".conf",
    ".py",
    ".js",
    ".ts",
    ".sh",
}


def _text_is_clean(path: Path) -> bool:
    """Text uploads are scanned; binaries (pdf, docx) are scanned when converted for agents."""
    if path.suffix.lower() not in _TEXT_SUFFIXES:
        try:
            path.read_bytes()[:8192].decode("utf-8")
        except UnicodeDecodeError:
            return True
    return is_clean(path.read_text(errors="replace"))
