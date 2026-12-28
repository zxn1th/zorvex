"""Voice and reviewed-task entry points for the owner's operating records."""
from __future__ import annotations

import asyncio

from core import outcome
from core.intelligence import desk
from core.intelligence.tools import Tool, validate


def _run(parameters, authority, cancellation):
    if authority is None:
        raise PermissionError("An authenticated owner is required.")
    validate(parameters, TOOL["parameters"])
    return desk.execute(parameters, authority, cancellation)


def executive_desk(parameters, authority=None, cancellation=None):
    try:
        report = _run(parameters, authority, cancellation)
    except desk.InvalidRequest as exc:
        return outcome.ask("executive_desk", str(exc))
    receipt = outcome.done("executive_desk", operation=report["action"], id=report["id"] or None)
    return receipt + "\n" + outcome.untrusted("executive_desk", report["text"])


def _choice(*values):
    return {"type": "STRING", "enum": list(values)}


TOOL = {
    "name": "executive_desk",
    "description": (
        "Local owner records by workspace (company name or personal). Brief shows priorities, "
        "risks and KPI gaps, plus today's schedule and reminders for personal. Add needs kind "
        "and title. KPI needs value and direction if targeted. Get, update, complete or reopen "
        "by id. List filters by kind, owner and status (default open), with offset for more. "
        "Update value by id to track KPI change. Clear a blocker with an empty string. "
        "Only save requested facts. Owner labels do not contact anyone or schedule alerts."
    ),
    "brief": (
        "Company or personal records. Brief for priorities. Add kind + title, KPI value "
        "and target direction. List for id, then update or complete by id."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "workspace": {"type": "STRING", "maxLength": 80, "description": "Company name or personal"},
            "action": _choice("add", "list", "get", "update", "complete", "reopen", "brief"),
            "id": {"type": "STRING", "maxLength": 12},
            "kind": _choice("goal", "task", "risk", "decision", "kpi", "note", "profile"),
            "title": {"type": "STRING", "maxLength": 140},
            "details": {"type": "STRING", "maxLength": 1000},
            "owner": {"type": "STRING", "maxLength": 80},
            "priority": _choice("high", "normal", "low"),
            "due": {"type": "STRING", "description": "YYYY-MM-DD in India, or empty to clear"},
            "blocker": {"type": "STRING", "maxLength": 160},
            "value": {"type": "NUMBER", "minimum": -1e18, "maximum": 1e18},
            "unit": {"type": "STRING", "maxLength": 24},
            "target": {"type": "NUMBER", "minimum": -1e18, "maximum": 1e18},
            "direction": _choice("higher", "lower"),
            "status": _choice("open", "completed", "all"),
            "offset": {"type": "INTEGER", "minimum": 0},
        },
        "required": ["workspace", "action"],
    },
    "handler": executive_desk,
}


def tracked_tool():
    """The reviewed runtime can bind report.text to task_document_create.text."""
    async def invoke(inputs, authority, cancellation=None):
        try:
            return await asyncio.to_thread(_run, inputs, authority, cancellation)
        except desk.InvalidRequest as exc:
            return outcome.failed("executive_desk", str(exc))

    fields = ("workspace", "action", "id", "text", "sha256")
    return Tool(
        TOOL["name"], TOOL["description"], TOOL["parameters"], invoke,
        adapter="executive_desk", verify=desk.verify,
        output_schema={"type": "object", "properties": {k: {"type": "string"} for k in fields},
                       "required": list(fields)},
    )
