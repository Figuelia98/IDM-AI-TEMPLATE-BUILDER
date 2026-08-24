"""Natural-language edits applied as xpath patches on M3OutDocument XML."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from anthropic import Anthropic

from app.models import FieldNode, FieldPatch, TemplateOperation
from app.rules import ChatMode, get_system_prompt
from app.rules.system_prompts import get_generation_prompt
from app.services.structure_parser import flatten_leaves

logger = logging.getLogger(__name__)

# Default to Claude Sonnet 5 — a strong, cost-effective fit for the structured
# JSON editing/generation this app performs. Override with ANTHROPIC_MODEL.
DEFAULT_MODEL = "claude-sonnet-5"
MAX_OUTPUT_TOKENS = 8192
ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
MAX_FIELDS = 180


def anthropic_configured() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY", "").strip())


def get_ai_model() -> str:
    return os.getenv("ANTHROPIC_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def _client() -> Anthropic:
    return Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY", "").strip())


def get_ai_status() -> dict[str, Any]:
    key_configured = anthropic_configured()
    env_file_found = ENV_PATH.is_file()
    model = get_ai_model() if key_configured else None
    if key_configured:
        reason = "API key configured"
        enabled = True
    elif env_file_found:
        reason = "ANTHROPIC_API_KEY not set in backend/.env"
        enabled = False
    else:
        reason = "backend/.env not found; set ANTHROPIC_API_KEY environment variable"
        enabled = False
    return {
        "provider": "anthropic",
        "enabled": enabled,
        "reason": reason,
        "model": model,
        "key_configured": key_configured,
        "env_file_found": env_file_found,
    }


def _call_ai(system_prompt: str, payload: dict[str, Any]) -> str:
    """Call Claude with a system prompt + a JSON user payload; return raw text.

    The system prompts instruct the model to return JSON only; callers parse the
    result with ``_parse_json`` (which tolerates minor wrapping).
    """
    client = _client()
    response = client.messages.create(
        model=get_ai_model(),
        max_tokens=MAX_OUTPUT_TOKENS,
        system=system_prompt,
        messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
    )
    return "".join(block.text for block in response.content if block.type == "text").strip()


def propose_edits(
    tree: FieldNode,
    instruction: str,
    mode: ChatMode = "agent",
    use_rules: bool = True,
    extra_fields: list[dict[str, str | None]] | None = None,
    controls: list[dict[str, str | None]] | None = None,
) -> tuple[str, list[TemplateOperation]]:
    """Generate template edits (operations) using Claude.

    Returns a summary plus a list of :class:`TemplateOperation`:
    - ``set_value``   : change a field value in the structure XML
    - ``rebind``      : re-point a content control at a new xpath
    - ``add_field``   : add a new content control bound to an xpath
    - ``remove_field``: delete a content control

    Non-agent modes (ask/plan/debug) return notes only (no operations).
    """
    instruction = (instruction or "").strip()
    if not instruction:
        raise ValueError("Instruction is empty")
    inventory = _inventory(tree, extra_fields)
    if not anthropic_configured():
        summary, patches = _heuristic_patches(inventory, instruction)
        return summary, [_op_from_patch(p) for p in patches]

    system_prompt = get_system_prompt(mode, use_rules)
    payload = {
        "mode": mode,
        "useRules": use_rules,
        "instruction": instruction,
        "fields": inventory,
        "controls": controls or [],
    }
    content = _call_ai(system_prompt, payload)
    parsed = _parse_json(content)
    summary = str(parsed.get("summary") or "Applied AI edits.")
    notes = parsed.get("notes")
    if notes and str(notes).strip():
        summary = f"{summary}\n\n{str(notes).strip()}"

    allowed_xpaths = {item["xpath"] for item in inventory}
    allowed_control_ids = {str(c.get("control_id")) for c in (controls or []) if c.get("control_id")}
    operations = _collect_operations(parsed, allowed_xpaths, allowed_control_ids)
    return summary, operations


def generate_template_spec(tree: FieldNode, demand_text: str) -> dict[str, Any]:
    """Generate a validated template spec from a demand file + the structure tree.

    The spec is ``{title, sections: [{title, repeating, fields: [{label, xpath, type}]}]}``.
    Every field xpath is validated against the structure inventory; unknown xpaths and
    empty sections are dropped. Requires Claude to be configured.
    """
    demand_text = (demand_text or "").strip()
    if not demand_text:
        raise ValueError("Demand text is empty")
    if not anthropic_configured():
        raise RuntimeError(
            "Claude is not configured. Set ANTHROPIC_API_KEY in backend/.env to generate templates."
        )

    inventory = _inventory(tree)
    payload = {"demand": demand_text, "fields": inventory}
    content = _call_ai(get_generation_prompt(), payload)
    parsed = _parse_json(content)

    allowed = {leaf.xpath for leaf in flatten_leaves(tree)}
    sections_out: list[dict[str, Any]] = []
    for section in parsed.get("sections") or []:
        if not isinstance(section, dict):
            continue
        fields_out = []
        for field in section.get("fields") or []:
            if not isinstance(field, dict):
                continue
            xpath = str(field.get("xpath") or "").strip()
            label = str(field.get("label") or "").strip()
            if xpath in allowed and label:
                fields_out.append(
                    {"label": label, "xpath": xpath, "type": str(field.get("type") or "text")}
                )
        if fields_out:
            sections_out.append(
                {
                    "title": str(section.get("title") or "").strip(),
                    "repeating": bool(section.get("repeating")),
                    "fields": fields_out,
                }
            )

    if not sections_out:
        raise ValueError(
            "The AI did not produce any fields that match the structure XML. "
            "Check that the demand and the loaded structure XML correspond."
        )
    return {"title": str(parsed.get("title") or "Generated Template").strip(), "sections": sections_out}


def _op_from_patch(patch: FieldPatch) -> TemplateOperation:
    return TemplateOperation(op="set_value", xpath=patch.xpath, value=patch.value)


def _collect_operations(
    parsed: dict[str, Any],
    allowed_xpaths: set[str],
    allowed_control_ids: set[str],
) -> list[TemplateOperation]:
    """Normalize legacy ``patches`` + new ``operations`` into validated ops."""
    operations: list[TemplateOperation] = []

    # Legacy value patches → set_value operations.
    for item in parsed.get("patches") or []:
        if not isinstance(item, dict):
            continue
        xpath = str(item.get("xpath") or "").strip()
        if xpath in allowed_xpaths and "value" in item:
            operations.append(
                TemplateOperation(op="set_value", xpath=xpath, value=str(item.get("value") or ""))
            )

    # New operation objects.
    for item in parsed.get("operations") or []:
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or "set_value").strip()
        if op == "set_value":
            xpath = str(item.get("xpath") or "").strip()
            if xpath in allowed_xpaths and "value" in item:
                operations.append(
                    TemplateOperation(op="set_value", xpath=xpath, value=str(item.get("value") or ""))
                )
        elif op == "rebind":
            control_id = str(item.get("control_id") or "").strip()
            new_xpath = str(item.get("new_xpath") or item.get("xpath") or "").strip()
            if control_id in allowed_control_ids and new_xpath.startswith("/"):
                operations.append(
                    TemplateOperation(op="rebind", control_id=control_id, new_xpath=new_xpath)
                )
        elif op == "add_field":
            label = str(item.get("label") or "").strip()
            xpath = str(item.get("xpath") or "").strip()
            if label and xpath.startswith("/"):
                operations.append(
                    TemplateOperation(
                        op="add_field",
                        label=label,
                        xpath=xpath,
                        section=str(item.get("section") or "").strip() or None,
                        value=str(item.get("value") or "").strip() or None,
                    )
                )
        elif op == "remove_field":
            control_id = str(item.get("control_id") or "").strip()
            if control_id in allowed_control_ids:
                operations.append(TemplateOperation(op="remove_field", control_id=control_id))

    return operations


def _inventory(
    tree: FieldNode,
    extra_fields: list[dict[str, str | None]] | None = None,
) -> list[dict[str, str | None]]:
    leaves = flatten_leaves(tree)
    preferred = [leaf for leaf in leaves if _is_preferred(leaf)]
    rest = [leaf for leaf in leaves if leaf not in preferred]
    selected = (preferred + rest)[:MAX_FIELDS]
    inventory = [
        {
            "xpath": leaf.xpath,
            "name": leaf.name,
            "label": leaf.label,
            "value": leaf.value,
        }
        for leaf in selected
    ]
    seen = {item["xpath"] for item in inventory}
    for item in extra_fields or []:
        xpath = item.get("xpath")
        if not xpath or xpath in seen:
            continue
        inventory.append(
            {
                "xpath": xpath,
                "name": item.get("name"),
                "label": item.get("label"),
                "value": item.get("value"),
            }
        )
        seen.add(xpath)
        if len(inventory) >= MAX_FIELDS + 40:
            break
    return inventory


def _is_preferred(leaf: FieldNode) -> bool:
    path = leaf.xpath
    if "/Media/" in path or "/Printer" in path:
        return False
    if "/AddressFormatRules" in path:
        return False
    if "/Formatting/" in path:
        return False
    return True


def _parse_json(content: str) -> dict[str, Any]:
    try:
        data = json.loads(content)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        data = json.loads(match.group(0))
        if isinstance(data, dict):
            return data
    raise ValueError("AI response was not valid JSON")


def _heuristic_patches(inventory: list[dict[str, str | None]], instruction: str) -> tuple[str, list[FieldPatch]]:
    """Offline fallback: 'set <label or name> to <value>'."""
    match = re.search(
        r"(?:set|change|update)\s+(.+?)\s+(?:to|into|=)\s+(.+)$",
        instruction,
        re.IGNORECASE,
    )
    if not match:
        raise RuntimeError(
            "Claude is not configured. Set ANTHROPIC_API_KEY in backend/.env, "
            "or use: set <field> to <value>"
        )
    target = match.group(1).strip().strip("\"'")
    value = match.group(2).strip().strip("\"'")
    target_norm = _norm(target)
    hits = []
    for item in inventory:
        names = [_norm(item.get("name")), _norm(item.get("label"))]
        if target_norm in names or any(target_norm and n and target_norm in n for n in names):
            hits.append(item)
    if not hits:
        raise ValueError(f"No field matched '{target}'")
    if len(hits) > 3:
        hits = hits[:3]
    patches = [FieldPatch(xpath=str(item["xpath"]), value=value) for item in hits]
    labels = ", ".join((item.get("label") or item.get("name") or "") for item in hits)
    return f"Updated {labels} (Claude key not configured; used local parser).", patches


def _norm(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())
