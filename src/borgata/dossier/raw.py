"""Don's raw sources as text (§7.4). Read-only: nothing here writes or modifies raw/.

Conversion is deterministic code: text formats as-is, HTML via the stdlib parser, PDF via
pypdf, docx by reading its XML straight from the zip. Converted text is cached under
`<dossier>/.text/`, keyed by file name, mtime and size. `read_raw` pages through the text
by line; every path is resolved (symlinks included) and must stay inside raw/.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from borgata.dossier.namespace import DossierError
from borgata.dossier.skeleton import RAW_README

RAW_MAX_BYTES = 50_000_000
READ_MAX_LINES = 200
READ_HARD_MAX_LINES = 500
READ_MAX_CHARS = 20_000
CACHE_DIR = ".text"

TEXT_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml"})
HTML_SUFFIXES = frozenset({".html", ".htm"})


@dataclass(frozen=True)
class RawFile:
    name: str  # path relative to raw/, posix
    size: int
    modified: str  # ISO-8601 UTC
    format: str  # text | html | pdf | docx | unsupported
    placeholder: bool  # the seed README.md, unchanged: nothing to ingest


@dataclass(frozen=True)
class RawText:
    file: str
    start_line: int
    end_line: int  # inclusive; start_line - 1 when the range is empty
    total_lines: int
    text: str
    more: bool  # lines remain after end_line


def raw_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in HTML_SUFFIXES:
        return "html"
    if suffix in (".pdf", ".docx"):
        return suffix[1:]
    return "unsupported"


def list_raw(dossier_dir: Path) -> list[RawFile]:
    """Every raw file (subfolders included), skipping hidden ones and anything that
    resolves outside raw/."""
    raw_dir = dossier_dir / "raw"
    if not raw_dir.is_dir():
        return []
    root = raw_dir.resolve()
    out: list[RawFile] = []
    for path in sorted(raw_dir.rglob("*")):
        rel = path.relative_to(raw_dir)
        if any(part.startswith(".") for part in rel.parts) or not path.is_file():
            continue
        if not path.resolve().is_relative_to(root):
            continue
        stat = path.stat()
        out.append(
            RawFile(
                name=rel.as_posix(),
                size=stat.st_size,
                modified=_iso(stat.st_mtime),
                format=raw_format(path),
                placeholder=rel.as_posix() == "README.md" and _is_seed(path),
            )
        )
    return out


def resolve_raw(dossier_dir: Path, file: str) -> Path:
    """The real path of raw/<file>, refusing anything that escapes raw/."""
    rel = file.strip().removeprefix("raw/")
    parts = Path(rel).parts
    if (
        not rel
        or Path(rel).is_absolute()
        or "\\" in rel
        or any(p == ".." or p.startswith(".") for p in parts)
    ):
        raise DossierError(f"bad raw file {file!r}: give a name from list_raw")
    root = (dossier_dir / "raw").resolve()
    try:
        path = (root / rel).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise DossierError(f"no raw file {file!r}; see list_raw") from exc
    if not path.is_relative_to(root):
        raise DossierError(f"raw file {file!r} resolves outside raw/")
    if not path.is_file():
        raise DossierError(f"no raw file {file!r}; see list_raw")
    return path


def raw_text(dossier_dir: Path, file: str) -> str:
    """The file converted to text, from the cache when mtime and size match."""
    path = resolve_raw(dossier_dir, file)
    stat = path.stat()
    if stat.st_size > RAW_MAX_BYTES:
        return f"[{path.name} is too large to convert ({stat.st_size} bytes)]\n"
    fmt = raw_format(path)
    if fmt == "text":
        return _normalize(path.read_bytes().decode("utf-8", errors="replace"))
    if fmt == "unsupported":
        return (
            f"[unsupported format {path.suffix or '(none)'}: Borgata can't convert {path.name} "
            "to text. Ask Don for a .md, .txt, .html, .pdf or .docx version.]\n"
        )
    rel = path.relative_to((dossier_dir / "raw").resolve()).as_posix()
    return _cached(dossier_dir / CACHE_DIR, rel, stat.st_mtime_ns, stat.st_size, path, fmt)


def read_raw(
    dossier_dir: Path, file: str, start_line: int = 1, max_lines: int = READ_MAX_LINES
) -> RawText:
    """Lines [start_line, start_line + max_lines) of the converted text, char-capped."""
    lines = raw_text(dossier_dir, file).splitlines()
    start = max(1, start_line)
    count = max(1, min(max_lines, READ_HARD_MAX_LINES))
    chosen: list[str] = []
    size = 0
    for line in lines[start - 1 : start - 1 + count]:
        size += len(line) + 1
        if chosen and size > READ_MAX_CHARS:
            break
        chosen.append(line[:READ_MAX_CHARS])
    end = start - 1 + len(chosen)
    return RawText(file, start, end, len(lines), "\n".join(chosen), end < len(lines))


def _cached(cache: Path, rel: str, mtime_ns: int, size: int, path: Path, fmt: str) -> str:
    stem = (
        f"{re.sub(r'[^A-Za-z0-9._-]', '_', rel)[:80]}-{hashlib.sha1(rel.encode()).hexdigest()[:10]}"
    )
    target = cache / f"{stem}-{mtime_ns}-{size}.txt"
    if target.is_file():
        return target.read_text()
    text = _convert(path, fmt)
    cache.mkdir(exist_ok=True)
    for old in cache.glob(f"{stem}-*.txt"):
        old.unlink(missing_ok=True)
    target.write_text(text)
    return text


def _convert(path: Path, fmt: str) -> str:
    converters: dict[str, Callable[[Path], str]] = {
        "html": _html_text,
        "pdf": _pdf_text,
        "docx": _docx_text,
    }
    try:
        return _normalize(converters[fmt](path))
    except Exception as exc:  # corrupt or odd files must not break the tick
        return f"[could not convert {path.name}: {type(exc).__name__}]\n"


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip("\n") + "\n"


class _HTMLText(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg"})
    BLOCK = frozenset(
        {"p", "div", "br", "tr", "table", "section", "article", "header", "footer", "pre"}
        | {"blockquote", "ul", "ol", "hr", "title", "li", "h1", "h2", "h3", "h4", "h5", "h6"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
            if tag == "li":
                self.parts.append("- ")
            elif tag[0] == "h" and tag[1:].isdigit():
                self.parts.append("#" * int(tag[1:]) + " ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def _html_text(path: Path) -> str:
    parser = _HTMLText()
    parser.feed(path.read_bytes().decode("utf-8", errors="replace"))
    parser.close()
    lines = (line.strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader  # lazy: only when a PDF is actually read

    reader = PdfReader(str(path))
    if reader.is_encrypted and not reader.decrypt(""):
        return f"[{path.name} is encrypted]"
    pages = [
        f"--- page {n} ---\n{(page.extract_text() or '').strip()}"
        for n, page in enumerate(reader.pages, start=1)
    ]
    return "\n\n".join(pages)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_text(path: Path) -> str:
    """Paragraph text from word/document.xml; Heading styles become markdown headings."""
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > RAW_MAX_BYTES:
            return f"[{path.name} is too large to convert]"
        root = ElementTree.fromstring(z.read(info))
    paragraphs: list[str] = []
    for p in root.iter(f"{_W}p"):
        text = "".join(_run_text(el) for el in p.iter())
        paragraphs.append(_heading_prefix(p) + text if text.strip() else "")
    return "\n".join(paragraphs)


def _run_text(el: ElementTree.Element) -> str:
    if el.tag == f"{_W}t":
        return el.text or ""
    if el.tag == f"{_W}tab":
        return "\t"
    if el.tag in (f"{_W}br", f"{_W}cr"):
        return "\n"
    return ""


def _heading_prefix(p: ElementTree.Element) -> str:
    style = p.find(f"{_W}pPr/{_W}pStyle")
    value = style.get(f"{_W}val", "") if style is not None else ""
    match = re.match(r"^Heading(\d)$", value)
    return "#" * int(match.group(1)) + " " if match else ""


def _is_seed(path: Path) -> bool:
    try:
        return path.read_text() == RAW_README
    except (OSError, UnicodeDecodeError):
        return False


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
