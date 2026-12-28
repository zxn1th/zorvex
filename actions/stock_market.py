"""Owner-only stock snapshots and offline scenarios. No brokerage or order interface."""
from __future__ import annotations

import asyncio
import time

from core import outcome
from core.intelligence.markets import MarketError, fetch_quote, portfolio_text, quote_text
from core.intelligence.tools import Tool, validate


def _check(authority, cancellation):
    if authority is None:
        raise PermissionError("Owner sign-in required.")
    authority.check(write=True, admin=True)
    if cancellation is not None:
        cancellation.check()


async def _run(inputs, authority, cancellation=None):
    _check(authority, cancellation)
    try:
        validate(inputs, TOOL["parameters"])
        if inputs["action"] == "quote":
            quote = await fetch_quote(inputs, cancellation)
            result = {"text": quote_text(inputs, quote), "quote": quote}
        else:
            result = {"text": portfolio_text(inputs)}
    except MarketError as exc:
        result = outcome.failed("stock_market", str(exc))
    _check(authority, cancellation)
    return result


def stock_market(parameters, authority=None, cancellation=None):
    """ActionRegistry runs synchronous handlers in its worker thread."""
    result = asyncio.run(_run(parameters, authority, cancellation))
    if isinstance(result, str):
        return result
    return (outcome.done("stock_market", operation=parameters["action"]) + "\n"
            + outcome.untrusted("stock_market", result["text"]))


_POSITION = {
    "symbol": {"type": "STRING"}, "currency": {"type": "STRING"},
    "quantity": {"type": "NUMBER"}, "cost_per_share": {"type": "NUMBER"},
    "price": {"type": "NUMBER"},
}

TOOL = {
    "name": "stock_market",
    "description": (
        "Read a Twelve Data stock quote by symbol and optional exchange. State source, UTC time, "
        "currency and delay. Or compute offline long portfolio P&L from supplied prices and "
        "optional scenario_pct (-10 means a 10% drop). Never place orders or invent inputs."
    ),
    "brief": "Quote one ticker or calculate offline portfolio P&L and scenario_pct using supplied prices. No trades.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["quote", "portfolio"]},
            "symbol": {"type": "STRING"}, "exchange": {"type": "STRING"},
            "positions": {"type": "ARRAY", "minItems": 1, "maxItems": 20, "items": {
                "type": "OBJECT", "properties": _POSITION, "required": list(_POSITION)}},
            "scenario_pct": {"type": "NUMBER", "minimum": -100, "maximum": 1000},
        },
        "required": ["action"],
    },
    "handler": stock_market,
}

_QUOTE = {
    "type": "object",
    "properties": {
        **{key: {"type": "string"} for key in ("symbol", "exchange", "currency", "close", "previous_close")},
        "last_quote_at": {"type": "integer"}, "retrieved_at": {"type": "integer"},
        "is_market_open": {"type": "boolean"}, "demo": {"type": "boolean"},
    },
    "required": ["symbol", "exchange", "currency", "close", "last_quote_at", "retrieved_at", "demo"],
}
_OUTPUT = {"type": "object", "properties": {"text": {"type": "string"}, "quote": _QUOTE},
           "required": ["text"]}


def _verify(inputs, result):
    """Verify arithmetic or the exact listing and displayed observation, never feed latency."""
    try:
        validate(inputs, TOOL["parameters"])
        validate(result, _OUTPUT)
        if inputs["action"] == "portfolio":
            return result == {"text": portfolio_text(inputs)}
        quote = result["quote"]
        return (0 <= time.time() - quote["retrieved_at"] < 60
                and result["text"] == quote_text(inputs, quote))
    except (KeyError, ValueError, TypeError):
        return False


def tracked_tool():
    return Tool(TOOL["name"], TOOL["description"], TOOL["parameters"], _run,
                approval=True, timeout=12, verify=_verify, output_schema=_OUTPUT,
                adapter="stock_market", cancellable=True)
