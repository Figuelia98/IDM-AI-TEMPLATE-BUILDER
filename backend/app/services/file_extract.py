"""Extract plain text from an uploaded demand/example file (docx, xlsx, pdf)."""

from __future__ import annotations

import io
from pathlib import Path

MAX_CHARS = 40_000


def extract_text(filename: str, data: bytes) -> str:
    """Return readable text from a .docx, .xlsx/.xlsm, or .pdf upload.

    Raises ValueError for empty input or an unsupported extension.
    """
    if not data:
        raise ValueError("Uploaded file is empty")
    ext = Path(filename or "").suffix.lower()
    if ext == ".docx":
        text = _from_docx(data)
    elif ext in (".xlsx", ".xlsm"):
        text = _from_xlsx(data)
    elif ext == ".pdf":
        text = _from_pdf(data)
    elif ext in (".txt", ".md"):
        text = data.decode("utf-8", errors="replace")
    else:
        raise ValueError(
            f"Unsupported demand file type '{ext or '(none)'}'. Use .docx, .xlsx, or .pdf."
        )
    text = text.strip()
    if not text:
        raise ValueError("Could not extract any text from the uploaded file")
    return text[:MAX_CHARS]


def _from_docx(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    lines: list[str] = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _from_xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines: list[str] = []
    for sheet in wb.worksheets:
        lines.append(f"# Sheet: {sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
            if cells:
                lines.append(" | ".join(cells))
    wb.close()
    return "\n".join(lines)


def _from_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    lines: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        if text.strip():
            lines.append(text.strip())
    return "\n".join(lines)
