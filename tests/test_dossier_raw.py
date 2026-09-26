from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from borgata.dossier.namespace import DossierError
from borgata.dossier.raw import list_raw, raw_text, read_raw
from tests.dossier_helpers import make_dossier


@pytest.fixture
def dossier(tmp_path: Path) -> Path:
    return make_dossier(tmp_path / "dossiers")


def _pdf(text: str) -> bytes:
    """A minimal one-page PDF with Helvetica text, xref offsets computed."""
    stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _docx(path: Path) -> None:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{w}"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Business goals</w:t></w:r></w:p>'
        "<w:p><w:r><w:t>Ship the </w:t></w:r><w:r><w:t>export</w:t><w:tab/><w:t>by Friday.</w:t>"
        "</w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", xml)


def test_list_raw_marks_the_seed_readme_and_skips_hidden(dossier: Path) -> None:
    raw = dossier / "raw"
    (raw / "notes.md").write_text("# Notes\n")
    (raw / "specs").mkdir()
    (raw / "specs" / "api.html").write_text("<p>hi</p>")
    (raw / ".DS_Store").write_text("x")
    (raw / "blob.bin").write_bytes(b"\x00\x01")
    files = {f.name: f for f in list_raw(dossier)}
    assert sorted(files) == ["README.md", "blob.bin", "notes.md", "specs/api.html"]
    assert files["README.md"].placeholder and not files["notes.md"].placeholder
    assert (files["specs/api.html"].format, files["blob.bin"].format) == ("html", "unsupported")
    assert files["notes.md"].modified.endswith("Z")
    (raw / "README.md").write_text("# Real content from Don\n")
    assert not {f.name: f for f in list_raw(dossier)}["README.md"].placeholder


def test_text_formats_pass_through(dossier: Path) -> None:
    (dossier / "raw" / "data.csv").write_text("a,b\r\n1,2\r\n")
    assert raw_text(dossier, "data.csv") == "a,b\n1,2\n"
    assert raw_text(dossier, "raw/data.csv") == "a,b\n1,2\n"  # a raw/ prefix is accepted


def test_html_becomes_text(dossier: Path) -> None:
    (dossier / "raw" / "page.html").write_text(
        "<html><head><style>p{}</style><script>alert(1)</script></head><body>"
        "<h2>Title</h2><p>Hello &amp; welcome</p><ul><li>one</li><li>two</li></ul></body></html>"
    )
    assert raw_text(dossier, "page.html") == "## Title\nHello & welcome\n- one\n- two\n"


def test_pdf_becomes_text(dossier: Path) -> None:
    (dossier / "raw" / "spec.pdf").write_bytes(_pdf("Hello Borgata"))
    text = raw_text(dossier, "spec.pdf")
    assert text.startswith("--- page 1 ---") and "Hello Borgata" in text


def test_docx_becomes_text(dossier: Path) -> None:
    _docx(dossier / "raw" / "brief.docx")
    assert raw_text(dossier, "brief.docx") == "# Business goals\nShip the export\tby Friday.\n"


def test_corrupt_and_unsupported_files_give_a_note(dossier: Path) -> None:
    (dossier / "raw" / "broken.pdf").write_bytes(b"not a pdf")
    (dossier / "raw" / "image.png").write_bytes(b"\x89PNG")
    assert raw_text(dossier, "broken.pdf").startswith("[could not convert broken.pdf")
    assert raw_text(dossier, "image.png").startswith("[unsupported format .png")


def test_conversions_are_cached_by_mtime_and_raw_is_untouched(dossier: Path) -> None:
    path = dossier / "raw" / "page.html"
    path.write_text("<p>first</p>")
    before = path.stat().st_mtime_ns
    assert raw_text(dossier, "page.html") == "first\n"
    cached = list((dossier / ".text").iterdir())
    assert len(cached) == 1
    cached[0].write_text("from cache\n")
    assert raw_text(dossier, "page.html") == "from cache\n"
    path.write_text("<p>second</p>")
    os.utime(path, ns=(before + 10**9, before + 10**9))
    assert raw_text(dossier, "page.html") == "second\n"
    assert len(list((dossier / ".text").iterdir())) == 1  # old cache entry replaced
    assert path.read_text() == "<p>second</p>"


def test_read_raw_windows_lines(dossier: Path) -> None:
    (dossier / "raw" / "long.txt").write_text("".join(f"line {n}\n" for n in range(1, 11)))
    chunk = read_raw(dossier, "long.txt", start_line=3, max_lines=4)
    assert chunk.text == "line 3\nline 4\nline 5\nline 6"
    assert (chunk.start_line, chunk.end_line, chunk.total_lines, chunk.more) == (3, 6, 10, True)
    tail = read_raw(dossier, "long.txt", start_line=9, max_lines=50)
    assert (tail.end_line, tail.more) == (10, False)
    assert read_raw(dossier, "long.txt", start_line=99).text == ""


@pytest.mark.parametrize(
    "file",
    ["../wiki/index.md", "/etc/passwd", "sub/../../wiki/log.md", ".hidden", "", "missing.md"],
)
def test_read_raw_is_confined_to_raw(dossier: Path, file: str) -> None:
    with pytest.raises(DossierError):
        read_raw(dossier, file)


def test_symlink_escape_is_refused(dossier: Path, tmp_path: Path) -> None:
    secret = tmp_path / "other" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("other racket's business\n")
    (dossier / "raw" / "sneaky.txt").symlink_to(secret)
    (dossier / "raw" / "dir").symlink_to(secret.parent, target_is_directory=True)
    for file in ("sneaky.txt", "dir/secret.txt"):
        with pytest.raises(DossierError, match="outside raw"):
            read_raw(dossier, file)
    assert "sneaky.txt" not in {f.name for f in list_raw(dossier)}
    (dossier / "raw" / "inside.txt").write_text("ok\n")
    (dossier / "raw" / "alias.txt").symlink_to(dossier / "raw" / "inside.txt")
    assert read_raw(dossier, "alias.txt").text == "ok"  # symlinks within raw/ are fine
