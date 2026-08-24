"""Mutate a Word template in place: re-bind, add, or remove content controls.

Bindings are stored the same way the app already reads them: an Infor IDM JSON
blob in the ``w:sdt`` control's ``w:alias`` (``{"xpath": "...", "script": ...}``),
parsed by ``template_parser.parse_idm_binding``. Editing therefore flows straight
through ``mapper`` and ``merge_docx`` with no other changes.

Control ids follow ``template_parser``'s scheme: the ``w:sdtPr/w:id@w:val`` when
present, else ``f"{part}:{index}"`` where ``index`` is the 1-based position of the
``w:sdt`` within that Word part.
"""

from __future__ import annotations

import io
import json
import zipfile

from lxml import etree

from app.services.template_parser import (
    W_NS,
    list_word_xml_parts,
    replace_part,
)

W = W_NS
_DOCUMENT_PART = "word/document.xml"


def _q(local: str) -> str:
    return f"{{{W}}}{local}"


def _binding_value(xpath: str, script: str | None) -> str:
    payload: dict[str, str] = {"xpath": xpath.strip()}
    if script and script.strip():
        payload["script"] = script.strip()
    return json.dumps(payload, ensure_ascii=False)


def _control_id_for(part: str, sdt: etree._Element, index: int) -> str:
    sdt_pr = sdt.find(_q("sdtPr"))
    ident = None
    if sdt_pr is not None:
        id_el = sdt_pr.find(_q("id"))
        if id_el is not None:
            ident = id_el.get(_q("val"))
    return str(ident) if ident else f"{part}:{index}"


def _iter_parts(docx_bytes: bytes):
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        for part in list_word_xml_parts(docx_bytes):
            yield part, zf.read(part)


def set_control_binding(
    docx_bytes: bytes,
    control_id: str,
    xpath: str,
    script: str | None = None,
) -> bytes:
    """Point the content control ``control_id`` at ``xpath`` (persisted in the docx)."""
    if not xpath or not xpath.strip():
        raise ValueError("XPath is empty")

    for part, xml_bytes in _iter_parts(docx_bytes):
        root = etree.fromstring(xml_bytes, etree.XMLParser(huge_tree=True))
        for index, sdt in enumerate(root.findall(f".//{_q('sdt')}"), start=1):
            if _control_id_for(part, sdt, index) != control_id:
                continue
            sdt_pr = sdt.find(_q("sdtPr"))
            if sdt_pr is None:
                sdt_pr = etree.Element(_q("sdtPr"))
                sdt.insert(0, sdt_pr)
            alias = sdt_pr.find(_q("alias"))
            if alias is None:
                alias = etree.Element(_q("alias"))
                sdt_pr.insert(0, alias)
            alias.set(_q("val"), _binding_value(xpath, script))
            new_xml = etree.tostring(
                root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
            return replace_part(docx_bytes, part, new_xml)

    raise ValueError(f"Content control not found: {control_id}")


def rebind_control(
    docx_bytes: bytes,
    control_id: str,
    new_xpath: str,
    script: str | None = None,
) -> bytes:
    """Alias for :func:`set_control_binding` (semantic name for AI 'rebind' ops)."""
    return set_control_binding(docx_bytes, control_id, new_xpath, script)


def remove_control(docx_bytes: bytes, control_id: str) -> bytes:
    """Delete a content control (its ``w:sdt``) from the template."""
    for part, xml_bytes in _iter_parts(docx_bytes):
        root = etree.fromstring(xml_bytes, etree.XMLParser(huge_tree=True))
        for index, sdt in enumerate(root.findall(f".//{_q('sdt')}"), start=1):
            if _control_id_for(part, sdt, index) != control_id:
                continue
            parent = sdt.getparent()
            if parent is None:
                raise ValueError(f"Cannot remove root control: {control_id}")
            parent.remove(sdt)
            new_xml = etree.tostring(
                root, xml_declaration=True, encoding="UTF-8", standalone=True
            )
            return replace_part(docx_bytes, part, new_xml)

    raise ValueError(f"Content control not found: {control_id}")


def _next_sdt_id(root: etree._Element) -> int:
    """Return a w:id one greater than the current max (kept deterministic)."""
    max_id = 0
    for id_el in root.iter(_q("id")):
        raw = id_el.get(_q("val"))
        try:
            max_id = max(max_id, int(raw))
        except (TypeError, ValueError):
            continue
    return max_id + 1


def _build_field_paragraph(root: etree._Element, label: str, xpath: str, script: str | None):
    """Build a ``w:p`` = bold label run + an inline content control bound to xpath."""
    new_id = _next_sdt_id(root)

    para = etree.Element(_q("p"))

    # Label run: "<label>: "
    label_run = etree.SubElement(para, _q("r"))
    label_rpr = etree.SubElement(label_run, _q("rPr"))
    etree.SubElement(label_rpr, _q("b"))
    label_text = etree.SubElement(label_run, _q("t"))
    label_text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    label_text.text = f"{label}: "

    # Inline content control bound to the xpath
    sdt = etree.SubElement(para, _q("sdt"))
    sdt_pr = etree.SubElement(sdt, _q("sdtPr"))
    alias = etree.SubElement(sdt_pr, _q("alias"))
    alias.set(_q("val"), _binding_value(xpath, script))
    tag = etree.SubElement(sdt_pr, _q("tag"))
    tag.set(_q("val"), label)
    id_el = etree.SubElement(sdt_pr, _q("id"))
    id_el.set(_q("val"), str(new_id))
    etree.SubElement(sdt_pr, _q("text"))

    sdt_content = etree.SubElement(sdt, _q("sdtContent"))
    content_run = etree.SubElement(sdt_content, _q("r"))
    content_text = etree.SubElement(content_run, _q("t"))
    content_text.text = label

    return para


def add_content_control(
    docx_bytes: bytes,
    label: str,
    xpath: str,
    script: str | None = None,
    anchor: str | None = None,
) -> bytes:
    """Insert a new field (label + bound content control) into the document body.

    Placement (v1): appended at the end of the body, before the final ``w:sectPr``
    (so page/section setup is preserved). ``anchor`` (a control id) is a best-effort
    hint to insert right after that control's paragraph; if not found, we append.
    """
    if not label or not label.strip():
        raise ValueError("Label is empty")
    if not xpath or not xpath.strip():
        raise ValueError("XPath is empty")

    document_xml = None
    for part, xml_bytes in _iter_parts(docx_bytes):
        if part == _DOCUMENT_PART:
            document_xml = xml_bytes
            break
    if document_xml is None:
        raise ValueError("Template has no word/document.xml part")

    root = etree.fromstring(document_xml, etree.XMLParser(huge_tree=True))
    body = root.find(_q("body"))
    if body is None:
        raise ValueError("Template document has no body")

    para = _build_field_paragraph(root, label.strip(), xpath.strip(), script)

    inserted = False
    if anchor:
        for index, sdt in enumerate(root.findall(f".//{_q('sdt')}"), start=1):
            if _control_id_for(_DOCUMENT_PART, sdt, index) != anchor:
                continue
            # Walk up to the body-level ancestor of this control, insert after it.
            node = sdt
            while node.getparent() is not None and node.getparent() is not body:
                node = node.getparent()
            if node.getparent() is body:
                node.addnext(para)
                inserted = True
            break

    if not inserted:
        sect_pr = body.find(_q("sectPr"))
        if sect_pr is not None:
            sect_pr.addprevious(para)
        else:
            body.append(para)

    new_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return replace_part(docx_bytes, _DOCUMENT_PART, new_xml)
