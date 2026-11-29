"""A minimal, deterministic PDF writer (no dependencies).

The same bytes for the same pages, every time: the evaluation corpus is pinned by the
hashes of the generated PDFs (ADR 0029), and the tests build their fixtures with it.
Text uses the standard Helvetica font with WinAnsiEncoding (Latin-1 plus umlauts and ß).
"""

from __future__ import annotations

from collections.abc import Sequence


def _pdf_string(text: str) -> bytes:
    # WinAnsiEncoding covers Latin-1, including German umlauts and ß.
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return b"(" + escaped.encode("cp1252") + b")"


def make_pdf(pages: Sequence[Sequence[str]]) -> bytes:
    """Build a valid PDF; each page is a list of text lines (empty list = no text)."""
    objects: list[bytes] = []
    page_count = len(pages)
    font_id = 3 + 2 * page_count
    page_ids = [3 + 2 * i for i in range(page_count)]

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = b" ".join(f"{pid} 0 R".encode() for pid in page_ids)
    objects.append(b"<< /Type /Pages /Kids [" + kids + f"] /Count {page_count} >>".encode())
    for index, lines in enumerate(pages):
        content_id = page_ids[index] + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        ops = [b"BT /F1 11 Tf 14 TL 56 760 Td"]
        ops.extend(_pdf_string(line) + b" Tj T*" for line in lines)
        ops.append(b"ET")
        stream = b"\n".join(ops)
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )

    output = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_offset = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(output)


def wrap(text: str, width: int = 90) -> list[str]:
    """Greedy word wrap into PDF text lines."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        if current and len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word
    return [*lines, current] if current else lines
