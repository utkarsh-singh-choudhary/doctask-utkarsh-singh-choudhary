"""
Extracts plain text from uploaded files -- closes the "raw text only"
cut documented in the README. Deliberately narrow: PDF, DOCX, and
plain text/markdown. Anything else raises ValueError with a clear
message rather than silently returning garbage or an empty string
("it never bluffs" applies to ingestion, not just extraction).

#4: a PDF with no native text layer now falls back to real OCR
(app/core/ocr.py) instead of unconditionally raising -- see extract_text's
return signature below.
"""
from __future__ import annotations

import io

import pdfplumber
from docx import Document as DocxDocument

from app.core.ocr import ocr_pdf, OcrUnavailableError, OcrResult


class UnsupportedFileType(ValueError):
    pass


def extract_text(filename: str, content: bytes) -> tuple[str, str, float | None]:
    """Returns (text, text_source, ocr_confidence).

    text_source is one of:
      'native_text'  -- normal PDF/DOCX/TXT extraction
      'ocr'           -- no native text layer; real Tesseract OCR ran and found text
      (ocr_confidence is Tesseract's own mean word confidence, 0-100, when text_source == 'ocr')

    Raises UnsupportedFileType (a ValueError subclass) for an unrecognized
    extension, or when a PDF yields no text via EITHER the native text
    layer OR the OCR fallback (including when the OCR toolchain itself
    isn't installed in this environment) -- silent empty-string ingestion
    would violate 'never bluffs' just as much as a fabricated fact would.
    """
    lower = filename.lower()

    if lower.endswith(".pdf"):
        text = _extract_pdf(content)
        if text.strip():
            return text, "native_text", None
        # No native text layer -- this is the real OCR fallback, not just
        # detection of the scanned-PDF case.
        try:
            result: OcrResult = ocr_pdf(content)
        except OcrUnavailableError as e:
            raise UnsupportedFileType(
                f"'{filename}' has no extractable text layer and OCR could not run "
                f"in this environment ({e})"
            ) from e
        if not result.text.strip():
            raise UnsupportedFileType(
                f"'{filename}' produced no extractable text even after OCR -- "
                "likely a blank page or an image too degraded to read"
            )
        return result.text, "ocr", result.mean_confidence

    if lower.endswith(".docx"):
        text = _extract_docx(content)
    elif lower.endswith((".txt", ".md")):
        text = content.decode("utf-8", errors="replace")
    else:
        raise UnsupportedFileType(
            f"unsupported file type for '{filename}' -- accepted: .pdf, .docx, .txt, .md"
        )

    if not text.strip():
        raise UnsupportedFileType(f"'{filename}' produced no extractable text")
    return text, "native_text", None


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
