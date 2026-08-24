"""Build a Word Flat OPC (pkg:package) XML template from a generated spec.

The spec shape (produced by ``ai_editor.generate_template_spec``)::

    {"title": str,
     "sections": [{"title": str, "repeating": bool,
                   "fields": [{"label": str, "xpath": str, "type": str}]}]}

Each field becomes a Word content control (``w:sdt``) whose IDM binding
(``{"xpath": ...}`` JSON in ``w:alias``) is exactly what the rest of the app reads
via ``template_parser.parse_idm_binding`` / ``merger.merge_docx``. The output is the
Flat OPC XML the app already ingests through ``template_parser.flat_opc_to_docx_bytes``.
"""

from __future__ import annotations

import json

from lxml import etree

from app.services.template_parser import PKG_NS, W_NS

W = W_NS
RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
DOC_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
RELS_CONTENT_TYPE = "application/vnd.openxmlformats-package.relationships+xml"


def _w(local: str) -> str:
    return f"{{{W}}}{local}"


class _IdGen:
    def __init__(self) -> None:
        self._n = 1000

    def next(self) -> int:
        self._n += 1
        return self._n


def _binding(xpath: str) -> str:
    return json.dumps({"xpath": xpath.strip()}, ensure_ascii=False)


def _run(parent: etree._Element, text: str, *, bold: bool = False) -> etree._Element:
    run = etree.SubElement(parent, _w("r"))
    if bold:
        rpr = etree.SubElement(run, _w("rPr"))
        etree.SubElement(rpr, _w("b"))
    t = etree.SubElement(run, _w("t"))
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    return run


def _sdt(parent: etree._Element, label: str, xpath: str, ids: _IdGen) -> etree._Element:
    sdt = etree.SubElement(parent, _w("sdt"))
    pr = etree.SubElement(sdt, _w("sdtPr"))
    etree.SubElement(pr, _w("alias")).set(_w("val"), _binding(xpath))
    etree.SubElement(pr, _w("tag")).set(_w("val"), label)
    etree.SubElement(pr, _w("id")).set(_w("val"), str(ids.next()))
    etree.SubElement(pr, _w("text"))
    content = etree.SubElement(sdt, _w("sdtContent"))
    _run(content, label)
    return sdt


def _field_paragraph(body: etree._Element, label: str, xpath: str, ids: _IdGen) -> None:
    para = etree.SubElement(body, _w("p"))
    _run(para, f"{label}: ", bold=True)
    _sdt(para, label, xpath, ids)


def _heading(body: etree._Element, text: str, *, size: int) -> None:
    para = etree.SubElement(body, _w("p"))
    ppr = etree.SubElement(para, _w("pPr"))
    rpr = etree.SubElement(ppr, _w("rPr"))
    etree.SubElement(rpr, _w("b"))
    etree.SubElement(rpr, _w("sz")).set(_w("val"), str(size))
    run = etree.SubElement(para, _w("r"))
    rpr2 = etree.SubElement(run, _w("rPr"))
    etree.SubElement(rpr2, _w("b"))
    etree.SubElement(rpr2, _w("sz")).set(_w("val"), str(size))
    t = etree.SubElement(run, _w("t"))
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text


def _repeating_table(body: etree._Element, fields: list[dict], ids: _IdGen) -> None:
    tbl = etree.SubElement(body, _w("tbl"))
    tbl_pr = etree.SubElement(tbl, _w("tblPr"))
    borders = etree.SubElement(tbl_pr, _w("tblBorders"))
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = etree.SubElement(borders, _w(edge))
        el.set(_w("val"), "single")
        el.set(_w("sz"), "4")
        el.set(_w("space"), "0")
        el.set(_w("color"), "999999")

    grid = etree.SubElement(tbl, _w("tblGrid"))
    for _ in fields:
        etree.SubElement(grid, _w("gridCol"))

    # Header row (labels)
    header = etree.SubElement(tbl, _w("tr"))
    for field in fields:
        tc = etree.SubElement(header, _w("tc"))
        etree.SubElement(tc, _w("tcPr"))
        para = etree.SubElement(tc, _w("p"))
        _run(para, field["label"], bold=True)

    # One data row of bound content controls
    data = etree.SubElement(tbl, _w("tr"))
    for field in fields:
        tc = etree.SubElement(data, _w("tc"))
        etree.SubElement(tc, _w("tcPr"))
        para = etree.SubElement(tc, _w("p"))
        _sdt(para, field["label"], field["xpath"], ids)


def _build_document_xml(spec: dict) -> bytes:
    root = etree.Element(_w("document"), nsmap={"w": W})
    body = etree.SubElement(root, _w("body"))
    ids = _IdGen()

    _heading(body, spec.get("title") or "Generated Template", size=32)

    for section in spec.get("sections") or []:
        title = section.get("title")
        if title:
            _heading(body, title, size=26)
        fields = section.get("fields") or []
        if section.get("repeating") and fields:
            _repeating_table(body, fields, ids)
        else:
            for field in fields:
                _field_paragraph(body, field["label"], field["xpath"], ids)

    # Final section properties (page setup) — keep minimal but present.
    etree.SubElement(body, _w("sectPr"))

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _rels_xml(relationships: list[tuple[str, str, str]]) -> bytes:
    root = etree.Element(f"{{{RELS_NS}}}Relationships", nsmap={None: RELS_NS})
    for rid, rtype, target in relationships:
        el = etree.SubElement(root, f"{{{RELS_NS}}}Relationship")
        el.set("Id", rid)
        el.set("Type", rtype)
        el.set("Target", target)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _add_part(package: etree._Element, name: str, content_type: str, payload_root: etree._Element) -> None:
    part = etree.SubElement(package, f"{{{PKG_NS}}}part")
    part.set(f"{{{PKG_NS}}}name", name)
    part.set(f"{{{PKG_NS}}}contentType", content_type)
    xml_data = etree.SubElement(part, f"{{{PKG_NS}}}xmlData")
    xml_data.append(payload_root)


def build_flat_opc(spec: dict, structure_name: str | None = None) -> bytes:
    """Assemble the Flat OPC (pkg:package) XML bytes for the template spec."""
    package = etree.Element(f"{{{PKG_NS}}}package", nsmap={"pkg": PKG_NS})

    # Package relationships → main document
    root_rels = etree.fromstring(
        _rels_xml([("rId1", DOC_REL_TYPE, "word/document.xml")])
    )
    _add_part(package, "/_rels/.rels", RELS_CONTENT_TYPE, root_rels)

    # Main document
    document_root = etree.fromstring(_build_document_xml(spec))
    _add_part(package, "/word/document.xml", DOC_CONTENT_TYPE, document_root)

    # Document relationships (empty but present)
    doc_rels = etree.fromstring(_rels_xml([]))
    _add_part(package, "/word/_rels/document.xml.rels", RELS_CONTENT_TYPE, doc_rels)

    return etree.tostring(package, xml_declaration=True, encoding="UTF-8", standalone=True)
