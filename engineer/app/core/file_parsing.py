"""
Extracts plain text from uploaded files -- closes the "raw text only"
cut documented in the README. Deliberately narrow: PDF, DOCX, and
plain text/markdown. Anything else raises ValueError with a clear
message rather than silently returning garbage or an empty string
("it never bluffs" applies to ingestion, not just extraction).
"""
from __future__ import annotations

import io

import pdfplumber
from docx import Document as DocxDocument


class UnsupportedFileType(ValueError):
    pass


def extract_text(filename: str, content: bytes) -> str:
    """Returns plain text for a supported file type. Raises
    UnsupportedFileType (a ValueError subclass) for anything else,
    including empty extraction from a scanned/image-only PDF -- silent
    empty-string ingestion would violate 'never bluffs' just as much
    as a fabricated fact would."""
    lower = filename.lower()

    if lower.endswith(".pdf"):
        text = _extract_pdf(content)
    elif lower.endswith(".docx"):
        text = _extract_docx(content)
    elif lower.endswith((".txt", ".md")):
        text = content.decode("utf-8", errors="replace")
    else:
        raise UnsupportedFileType(
            f"unsupported file type for '{filename}' -- accepted: .pdf, .docx, .txt, .md "
            "(no OCR for scanned/image-only PDFs; a .pdf that yields no extractable text "
            "text layer raises the same error rather than silently ingesting nothing)"
        )

    if not text.strip():
        raise UnsupportedFileType(
            f"'{filename}' produced no extractable text -- likely a scanned/image-only "
            "PDF with no text layer (no OCR in this build; documented cut, see README)"
        )
    return text


def _extract_pdf(content: bytes) -> str:
    pages = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text() or ""
            pages.append(page_text)
    return "\n".join(pages)


def _extract_docx(content: bytes) -> str:
    doc = DocxDocument(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(parts)
