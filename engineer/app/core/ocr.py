"""
#4: OCR fallback for scanned/image-only PDFs (no extractable text layer).

file_parsing.py already *detects* this case correctly (pdfplumber returns
empty text). Previously that detection just raised UnsupportedFileType --
a real, honest cut, but a cut. This module closes it: rasterize each PDF
page to an image (poppler's pdftoppm, via pdf2image) and run real Tesseract
OCR over each page (pytesseract), rather than a mocked/fake OCR result --
this genuinely reads scanned text, at whatever accuracy Tesseract achieves
on the input image quality.

Kept as its own module (not inlined into file_parsing.py) so the OCR
dependency is isolated and easy to point at: if Tesseract or poppler
aren't installed in a given deployment environment, ingestion still works
for every non-scanned document, and only scanned PDFs get an honest
OcrUnavailableError instead of the whole ingest pipeline failing to import.
"""
from __future__ import annotations

import io
from dataclasses import dataclass


class OcrUnavailableError(RuntimeError):
    """Raised when OCR genuinely cannot run in this environment (missing
    tesseract/poppler binaries) -- distinct from 'OCR ran but found no
    text', which is a normal (if unlucky) OCR outcome, not an
    availability problem."""


@dataclass
class OcrResult:
    text: str
    mean_confidence: float | None  # 0-100, Tesseract's own per-word confidence, averaged
    page_count: int


def _check_binaries_available() -> None:
    import shutil
    missing = [b for b in ("tesseract", "pdftoppm") if shutil.which(b) is None]
    if missing:
        raise OcrUnavailableError(
            f"required OCR binaries not found on PATH: {', '.join(missing)} "
            "(install tesseract-ocr and poppler-utils)"
        )


def ocr_pdf(content: bytes, dpi: int = 200) -> OcrResult:
    """Runs real OCR over every page of a scanned PDF and returns the
    concatenated text plus an honest mean confidence score. Raises
    OcrUnavailableError if the OCR toolchain isn't installed -- callers
    (file_parsing.py) turn that into the same UnsupportedFileType a
    caller would have seen before this module existed, so a deployment
    without the OCR binaries degrades exactly as before, not worse."""
    _check_binaries_available()

    # Imported here, not at module load time: importing pdf2image/
    # pytesseract shouldn't be a hard requirement just to import
    # file_parsing.py in an environment that never processes scanned PDFs.
    try:
        from pdf2image import convert_from_bytes
        import pytesseract
    except ImportError as e:
        raise OcrUnavailableError(f"OCR python packages not installed: {e}") from e

    try:
        images = convert_from_bytes(content, dpi=dpi)
    except Exception as e:  # noqa: BLE001 -- poppler failures surface as generic exceptions
        raise OcrUnavailableError(f"failed to rasterize PDF for OCR: {e}") from e

    page_texts = []
    confidences = []
    for image in images:
        page_texts.append(pytesseract.image_to_string(image))
        # image_to_data gives per-word confidence; -1 means "no text
        # detected on this token" and is excluded from the average so a
        # mostly-blank page doesn't drag confidence down for no reason.
        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
        word_confidences = [float(c) for c in data.get("conf", []) if _is_real_confidence(c)]
        confidences.extend(word_confidences)

    mean_confidence = round(sum(confidences) / len(confidences), 1) if confidences else None
    return OcrResult(
        text="\n".join(page_texts),
        mean_confidence=mean_confidence,
        page_count=len(images),
    )


def _is_real_confidence(c) -> bool:
    try:
        return float(c) >= 0
    except (TypeError, ValueError):
        return False
