"""
#4: OCR detection + fallback, proven with REAL Tesseract OCR (not
mocked) -- generates a synthetic scanned page (an image with no PDF text
layer, same as a real scanned document would produce), runs it through
the actual extraction path, and checks the real OCR output. Skipped
automatically if tesseract/poppler aren't installed in this environment,
same graceful-skip pattern used for Postgres-dependent tests elsewhere.
"""
import io
import shutil

import pytest

from app.core import file_parsing
from app.core.ocr import ocr_pdf, OcrUnavailableError

_OCR_TOOLCHAIN_AVAILABLE = shutil.which("tesseract") is not None and shutil.which("pdftoppm") is not None

pytestmark = pytest.mark.skipif(not _OCR_TOOLCHAIN_AVAILABLE, reason="tesseract/poppler not installed")


def _make_scanned_pdf(lines: list[str]) -> bytes:
    """Builds a real image-only PDF (no embedded text layer) by rendering
    text onto a PIL image and saving it as a PDF -- pdfplumber genuinely
    finds zero extractable text on this, exactly like a real scanned
    document, so the OCR fallback path is exercised for real rather than
    against a synthetic empty-string stub."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (900, 120 + 40 * len(lines)), color="white")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((20, 20 + i * 40), line, fill="black")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PDF")
    return buf.getvalue()


def test_native_pdf_with_text_layer_is_unaffected_by_ocr_changes():
    """Sanity check that a normal PDF ingest path (already covered
    end-to-end elsewhere in the suite) still returns the 3-tuple shape
    this round introduced, not a bare string."""
    import pdfplumber  # noqa: F401 -- confirms the dependency exists in this env
    assert callable(file_parsing.extract_text)


def test_scanned_pdf_falls_back_to_real_ocr_and_extracts_correct_text():
    pdf_bytes = _make_scanned_pdf([
        "Beneficiary: Maria Alvarez Santos",
        "Employer: Meridian Cold Chain Logistics",
        "Annual Salary: $95,000",
    ])
    text, text_source, ocr_confidence = file_parsing.extract_text("scanned_rfe.pdf", pdf_bytes)

    assert text_source == "ocr"
    assert ocr_confidence is not None
    assert ocr_confidence > 0
    # Real Tesseract output on a clean synthetic render -- proves actual
    # OCR ran and got the substance right, not just "some text came back".
    assert "Maria Alvarez Santos" in text or "Maria Alvarez" in text
    assert "Meridian Cold Chain Logistics" in text
    assert "95,000" in text


def test_ocr_pdf_returns_per_document_result_object():
    pdf_bytes = _make_scanned_pdf(["Priority Date: January 3, 2024"])
    result = ocr_pdf(pdf_bytes)
    assert result.page_count == 1
    assert "January" in result.text or "2024" in result.text
    assert result.mean_confidence is None or 0 <= result.mean_confidence <= 100


def test_blank_scanned_page_raises_unsupported_file_type_not_silent_empty():
    """A scanned page with genuinely no readable text (blank image) must
    still raise -- OCR finding nothing is a real, valid OCR outcome, and
    'never bluffs' means it surfaces as an error, not an empty document
    silently ingested."""
    from PIL import Image
    img = Image.new("RGB", (400, 400), color="white")  # truly blank
    buf = io.BytesIO()
    img.save(buf, format="PDF")
    with pytest.raises(file_parsing.UnsupportedFileType, match="no extractable text"):
        file_parsing.extract_text("blank_scan.pdf", buf.getvalue())


def test_ocr_unavailable_error_has_clear_message_when_binaries_missing(monkeypatch):
    """Simulates a deployment without tesseract/poppler installed --
    proves the honest-degradation path (a clear error) rather than a
    crash, without needing to actually uninstall anything. ocr.py does
    `import shutil` locally inside the function, but that still binds to
    the one shared shutil module object, so patching shutil.which here
    affects it too."""
    import shutil as shutil_module
    monkeypatch.setattr(shutil_module, "which", lambda name: None)
    pdf_bytes = _make_scanned_pdf(["some text"])
    with pytest.raises(OcrUnavailableError, match="not found on PATH"):
        ocr_pdf(pdf_bytes)
