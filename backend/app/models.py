from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class FieldNode(BaseModel):
    xpath: str
    name: str
    label: str | None = None
    value: str | None = None
    is_leaf: bool = False
    attributes: dict[str, str] = Field(default_factory=dict)
    mapped: bool = False
    children: list[FieldNode] = Field(default_factory=list)


class ContentControlInfo(BaseModel):
    control_id: str
    alias: str | None = None
    tag: str | None = None
    text: str = ""
    part: str
    xpath: str | None = None
    script: str | None = None
    mapped_xpath: str | None = None
    mapped_name: str | None = None
    resolved: bool = False


class DocumentState(BaseModel):
    structure_name: str
    template_name: str
    tree: FieldNode
    controls: list[ContentControlInfo]
    mapped_count: int
    unmapped_control_count: int
    unmapped_field_count: int
    leaf_count: int
    can_undo: bool = False


class HealthResponse(BaseModel):
    status: str
    document_loaded: bool
    ai: dict


class FieldPatch(BaseModel):
    xpath: str
    value: str


class FieldUpdateRequest(BaseModel):
    xpath: str
    value: str


class ControlBindingRequest(BaseModel):
    """Manually re-point a Word content control at a new structure XPath."""

    control_id: str
    xpath: str
    script: str | None = None


class TemplateOperation(BaseModel):
    """A single AI-proposed edit against the structure XML and/or Word template.

    - ``set_value``   : set a field's value in the structure XML (xpath, value)
    - ``rebind``      : re-point a content control at a new xpath (control_id, new_xpath)
    - ``add_field``   : insert a new content control bound to xpath (label, xpath, [section])
    - ``remove_field``: delete a content control (control_id)
    """

    op: Literal["set_value", "rebind", "add_field", "remove_field"] = "set_value"
    xpath: str | None = None
    value: str | None = None
    control_id: str | None = None
    new_xpath: str | None = None
    label: str | None = None
    section: str | None = None
    script: str | None = None


class AiEditRequest(BaseModel):
    instruction: str
    mode: Literal["ask", "agent", "plan", "debug"] = "agent"
    useRules: bool = True


class AiEditResponse(BaseModel):
    summary: str
    patches: list[FieldPatch] = Field(default_factory=list)
    operations: list[TemplateOperation] = Field(default_factory=list)
    document: DocumentState
