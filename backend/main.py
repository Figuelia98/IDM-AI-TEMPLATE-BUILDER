"""IDM AI Template Builder – FastAPI application entry point."""

from __future__ import annotations

import io
import logging
import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.models import (
    AiEditRequest,
    AiEditResponse,
    ControlBindingRequest,
    DocumentState,
    FieldPatch,
    FieldUpdateRequest,
    HealthResponse,
    TemplateOperation,
)
from app.services.ai_editor import generate_template_spec, get_ai_status, propose_edits
from app.services.file_extract import extract_text
from app.services.merger import merge_docx
from app.services.session_store import session_store
from app.services.template_builder import build_flat_opc
from app.services.structure_parser import apply_value, resolve_xpath_value
from app.services.template_editor import (
    add_content_control,
    rebind_control,
    remove_control,
    set_control_binding,
)

load_dotenv(Path(__file__).resolve().parent / ".env")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"

app = FastAPI(
    title="IDM AI Template Builder",
    description="Upload M3 IDM structure XML and a Word template, edit with AI, export XML and DOCX.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("FRONTEND_URL", "http://localhost:5173").strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
async def root() -> dict:
    frontend = os.getenv("FRONTEND_URL", "http://localhost:5173").strip()
    return {
        "name": "IDM AI Template Builder",
        "message": "This is the API. Open the UI URL in your browser.",
        "ui": frontend,
        "health": "/api/health",
        "docs": "/docs",
    }


@app.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        document_loaded=session_store.loaded(),
        ai=get_ai_status(),
    )


@app.post("/api/upload", response_model=DocumentState)
async def upload(
    structure_xml: UploadFile = File(...),
    template: UploadFile = File(...),
) -> DocumentState:
    structure_bytes = await structure_xml.read()
    template_bytes = await template.read()
    if not structure_bytes:
        raise HTTPException(status_code=400, detail="Structure XML file is empty")
    if not template_bytes:
        raise HTTPException(status_code=400, detail="Template file is empty")
    try:
        return session_store.load(
            structure_xml.filename or "structure.xml",
            structure_bytes,
            template.filename or "template.xml",
            template_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Upload failed")
        raise HTTPException(status_code=400, detail=f"Could not parse files: {exc}") from exc


@app.post("/api/load-samples", response_model=DocumentState)
async def load_samples() -> DocumentState:
    structure_path = _find_sample("*Structure*.xml")
    template_path = _find_sample("*Template*.xml")
    if structure_path is None or template_path is None:
        raise HTTPException(
            status_code=404,
            detail="Sample files not found in samples/. Expected *Structure*.xml and *Template*.xml",
        )
    try:
        return session_store.load(
            structure_path.name,
            structure_path.read_bytes(),
            template_path.name,
            template_path.read_bytes(),
        )
    except Exception as exc:
        logger.exception("Failed to load samples")
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/document", response_model=DocumentState)
async def get_document() -> DocumentState:
    return _require_document()


@app.patch("/api/fields", response_model=DocumentState)
async def update_field(body: FieldUpdateRequest) -> DocumentState:
    _require_document()
    try:
        root = session_store.structure_root()
        apply_value(root, body.xpath, body.value)
        session_store.save_root(root, keep_undo=True)
        return session_store.document_state()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/controls/binding", response_model=DocumentState)
async def update_control_binding(body: ControlBindingRequest) -> DocumentState:
    """Manually re-point a Word content control at a new structure XPath."""
    _require_document()
    try:
        docx = session_store.template_docx_bytes()
        edited = set_control_binding(docx, body.control_id, body.xpath, body.script)
        session_store.save_template_docx(edited, keep_undo=True)
        return session_store.document_state()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai-edit", response_model=AiEditResponse)
async def ai_edit(body: AiEditRequest) -> AiEditResponse:
    state = _require_document()
    extra_fields = _binding_fields(state)
    controls_inventory = _control_inventory(state)
    try:
        summary, operations = propose_edits(
            state.tree, body.instruction, body.mode, body.useRules, extra_fields, controls_inventory
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("AI edit failed")
        raise HTTPException(status_code=502, detail=f"AI edit failed: {exc}") from exc

    applied, skipped = _apply_operations(operations)
    if operations:
        summary = summary or f"Applied {len(applied)} change(s)."
        if skipped:
            summary = f"{summary}\n\nSkipped {len(skipped)}: " + "; ".join(skipped)

    patches = [
        FieldPatch(xpath=op.xpath or "", value=op.value or "")
        for op in applied
        if op.op == "set_value"
    ]
    return AiEditResponse(
        summary=summary,
        patches=patches,
        operations=applied,
        document=session_store.document_state(),
    )


def _apply_operations(
    operations: list[TemplateOperation],
) -> tuple[list[TemplateOperation], list[str]]:
    """Apply a mix of structure-value and template-layout operations.

    Structure edits are applied first (single save), then template edits (single
    save), so ``undo`` reverts the template change first, then the structure change.
    """
    applied: list[TemplateOperation] = []
    skipped: list[str] = []

    value_ops = [op for op in operations if op.op == "set_value"]
    template_ops = [op for op in operations if op.op != "set_value"]

    # 1. Structure-value edits.
    if value_ops:
        root = session_store.structure_root()
        changed = False
        for op in value_ops:
            try:
                apply_value(root, op.xpath or "", op.value or "")
                applied.append(op)
                changed = True
            except ValueError:
                skipped.append(f"set_value {op.xpath}")
        if changed:
            session_store.save_root(root, keep_undo=True)

    # 2. Template-layout edits (rebind / add / remove).
    if template_ops:
        docx = session_store.template_docx_bytes()
        changed = False
        for op in template_ops:
            try:
                if op.op == "rebind":
                    docx = rebind_control(docx, op.control_id or "", op.new_xpath or "")
                elif op.op == "add_field":
                    docx = add_content_control(docx, op.label or "", op.xpath or "", op.script)
                elif op.op == "remove_field":
                    docx = remove_control(docx, op.control_id or "")
                else:
                    skipped.append(f"unknown op {op.op}")
                    continue
                applied.append(op)
                changed = True
            except ValueError as exc:
                skipped.append(f"{op.op}: {exc}")
        if changed:
            session_store.save_template_docx(docx, keep_undo=True)

    return applied, skipped


@app.post("/api/ai-generate", response_model=DocumentState)
async def ai_generate(demand: UploadFile = File(...)) -> DocumentState:
    """Generate a new Word template (Flat OPC XML) from a demand/example file.

    Requires a structure XML to be loaded first (upload or load-samples) — the
    generated template binds to that structure's fields.
    """
    state = _require_document()
    demand_bytes = await demand.read()
    try:
        demand_text = extract_text(demand.filename or "demand", demand_bytes)
        spec = generate_template_spec(state.tree, demand_text)
        flat_opc = build_flat_opc(spec, state.structure_name)
        name = f"{spec.get('title') or 'Generated Template'}.xml"
        return session_store.set_generated_template(name, flat_opc)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Template generation failed")
        raise HTTPException(status_code=502, detail=f"Template generation failed: {exc}") from exc


@app.post("/api/undo", response_model=DocumentState)
async def undo() -> DocumentState:
    try:
        return session_store.undo()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/export/xml")
async def export_xml() -> StreamingResponse:
    data = session_store.require() if session_store.loaded() else None
    if data is None:
        raise HTTPException(status_code=400, detail="Upload a structure XML and template first")
    filename = _xml_filename(data.structure_name)
    return StreamingResponse(
        io.BytesIO(data.structure_xml),
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/template-xml")
async def export_template_xml() -> StreamingResponse:
    """Download the AI-generated template as Word Flat OPC XML."""
    _require_document()
    flat_opc = session_store.generated_template_xml()
    if flat_opc is None:
        raise HTTPException(
            status_code=400,
            detail="No generated template to export. Use 'Generate template' first.",
        )
    return StreamingResponse(
        io.BytesIO(flat_opc),
        media_type="application/xml",
        headers={"Content-Disposition": 'attachment; filename="generated_template.xml"'},
    )


@app.get("/api/export/docx")
async def export_docx() -> StreamingResponse:
    merged, filename = _merged_docx()
    return StreamingResponse(
        io.BytesIO(merged),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/preview/docx")
async def preview_docx() -> StreamingResponse:
    merged, _filename = _merged_docx()
    return StreamingResponse(
        io.BytesIO(merged),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@app.get("/api/template/docx")
async def template_docx() -> StreamingResponse:
    _require_document()
    data = session_store.require()
    return StreamingResponse(
        io.BytesIO(data.template_docx),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


def _docx_bytes_to_pdf(docx_bytes: bytes) -> bytes:
    from docx2pdf import convert
    
    with tempfile.NamedTemporaryFile(delete=False, suffix=".docx") as temp_in:
        temp_in.write(docx_bytes)
        temp_in_path = temp_in.name
    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as temp_out:
        temp_out_path = temp_out.name
    
    try:
        convert(temp_in_path, temp_out_path)
        with open(temp_out_path, "rb") as f:
            pdf_bytes = f.read()
        return pdf_bytes
    except Exception as e:
        logger.exception("PDF conversion failed")
        raise HTTPException(status_code=500, detail=f"PDF conversion failed: {e}")
    finally:
        try:
            os.remove(temp_in_path)
            os.remove(temp_out_path)
        except OSError:
            pass


@app.get("/api/preview/pdf")
async def preview_pdf() -> StreamingResponse:
    merged, _filename = _merged_docx()
    pdf_bytes = _docx_bytes_to_pdf(merged)
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
    )


@app.get("/api/template/pdf")
async def template_pdf() -> StreamingResponse:
    _require_document()
    data = session_store.require()
    pdf_bytes = _docx_bytes_to_pdf(data.template_docx)
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
    )


def _merged_docx() -> tuple[bytes, str]:
    state = _require_document()
    data = session_store.require()
    merged = merge_docx(data.template_docx, data.structure_xml, state.controls)
    return merged, _docx_filename(data.template_name, data.structure_name)


def _require_document() -> DocumentState:
    if not session_store.loaded():
        raise HTTPException(status_code=400, detail="Upload a structure XML and template first")
    return session_store.document_state()


def _find_sample(pattern: str) -> Path | None:
    roots = [SAMPLES_DIR, Path(__file__).resolve().parent.parent]
    for root in roots:
        if not root.is_dir():
            continue
        matches = sorted(root.glob(pattern))
        matches = [path for path in matches if path.is_file()]
        if matches:
            return matches[0]
    return None


def _xml_filename(name: str) -> str:
    stem = Path(name).stem or "document"
    return f"{stem}.xml"


def _docx_filename(template_name: str, structure_name: str) -> str:
    stem = Path(template_name).stem or Path(structure_name).stem or "document"
    stem = stem.replace("_Template", "").replace(" Template", "").strip() or "document"
    return f"{stem}.docx"


def _control_inventory(state: DocumentState) -> list[dict]:
    """Content controls the AI can rebind/remove: id, label, current xpath."""
    return [
        {
            "control_id": control.control_id,
            "label": control.mapped_name or control.alias or control.text or control.control_id,
            "xpath": control.xpath or control.mapped_xpath,
        }
        for control in state.controls
    ]


def _binding_fields(state: DocumentState) -> list[dict]:
    if not session_store.loaded():
        return []
    root = session_store.structure_root()
    fields = []
    for control in state.controls:
        if not control.xpath:
            continue
        fields.append(
            {
                "xpath": control.xpath,
                "name": control.mapped_name,
                "label": control.mapped_name,
                "value": resolve_xpath_value(root, control.xpath),
            }
        )
    return fields
