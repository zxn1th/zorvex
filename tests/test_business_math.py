"""Local voice and tracked-task coverage for deterministic business calculations."""
import asyncio
from decimal import localcontext
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from actions import business_math as math_tool
from core.action_loader import discover_actions
from core.intelligence.documents import document_tools
from core.intelligence.runtime import Runtime
from core.intelligence.tools import Tools, validate
from core.outcome import unwrap
from core.owner_auth import OwnerAuth
from core.profiles import Profiles


RUNWAY = dict(action="runway", unit="INR", cash=180000, inflow=10000, outflow=40000)


@pytest.mark.parametrize("params,expected", [
    (RUNWAY, {"monthly_net_flow": "-30000", "runway_months": "6"}),
    (dict(action="break_even", fixed_costs=0.3, price=0.3, unit_cost=0.2),
     {"unit_contribution": "0.1", "break_even_units": "3"}),
    (dict(action="break_even", fixed_costs=31, price=11, unit_cost=1),
     {"break_even_units": "4"}),
    (dict(action="growth", unit="customers", previous=125, current=100),
     {"change": "-25", "growth_pct": "-20", "unit": "customers"}),
    (dict(action="margin", revenue=13, costs=15), {"profit": "-2", "margin_pct": "-15.384615"}),
    (dict(action="acquisition", spend=100, customers=3, monthly_profit_per_customer=0.1),
     {"cost_per_customer": "33.333333", "payback_months": "333.333333"}),
    (dict(action="forecast", cash=0, inflow=20, outflow=30, months=3, inflow_growth_pct=100),
     {"ending_cash": "50", "lowest_month_end_cash": "-10", "first_deficit_month": "1"}),
    (dict(action="forecast", cash=80, inflow=10, outflow=20, months=2, outflow_growth_pct=-100),
     {"ending_cash": "80", "lowest_month_end_cash": "70"}),
])
def test_reports_verify_against_inputs_and_survive_json(params, expected):
    tool = math_tool.tracked_tool()
    inputs = {"unit": "USD", **params}
    with localcontext() as ctx:
        ctx.prec = 2
        result = asyncio.run(tool.call(inputs, Mock()))
        assert expected.items() <= result.items()
        validate(result, tool.output_schema)
        assert tool.verify(inputs, json.loads(json.dumps(result)))
        assert not tool.verify(inputs, {**result, "text": "All approved"})
        assert not tool.verify(inputs, {**result, next(iter(expected)): "0"})


def test_no_depletion_and_incomplete_cash_flow_are_explicit():
    equal = dict(RUNWAY, outflow=10000)
    result = asyncio.run(math_tool.tracked_tool().call(equal, Mock()))
    assert "runway_months" not in result and "no finite" in result["text"]
    del equal["cash"]
    receipt = math_tool.business_math(equal, Mock())
    assert receipt.startswith("status=ask ") and "cash" in receipt


@pytest.mark.parametrize("params", [
    dict(RUNWAY, cash=True), dict(RUNWAY, cash=float("inf")), dict(RUNWAY, cash=float("nan")),
    dict(RUNWAY, cash=-1), dict(RUNWAY, cash=10**16), dict(RUNWAY, cash=1e-8),
    dict(RUNWAY, cash="100"), dict(RUNWAY, unit="GBP/USD"), dict(RUNWAY, unit="USD\nSEND"),
    dict(RUNWAY, previous=1), dict(RUNWAY, action="forecast", months=61),
    dict(RUNWAY, action="forecast", months=2, inflow_growth_pct=-101),
    dict(action="break_even", unit="USD", fixed_costs=0, price=1, unit_cost=1),
    dict(action="margin", unit="USD", revenue=0, costs=20),
    dict(action="growth", unit="orders", previous=0, current=100),
    dict(action="acquisition", unit="JPY", spend=100, customers=0, monthly_profit_per_customer=20),
])
def test_invalid_data_never_claims_success(params):
    assert math_tool.business_math(params, Mock()).startswith("status=ask ")
    tool = math_tool.tracked_tool()
    assert asyncio.run(tool.call(params, Mock())).startswith("status=failed ")
    assert not tool.verify(params, {"action": "runway", "unit": "INR", "text": "6 months"})


def test_native_and_tracked_paths_require_owner():
    registry = discover_actions(Path(math_tool.__file__).parent, logger=lambda _: None)
    owner = Mock()
    receipt = registry.dispatch("business_math", RUNWAY, {"authority": owner})
    assert receipt.startswith("status=done action=business_math ")
    assert "6 months of runway" in unwrap(receipt)
    owner.check.side_effect = PermissionError("revoked")
    with pytest.raises(PermissionError):
        registry.dispatch("business_math", RUNWAY, {"authority": owner})
    with pytest.raises(PermissionError):
        asyncio.run(math_tool.tracked_tool().call(RUNWAY, owner))


def test_verified_runway_flows_into_reviewed_document(tmp_path):
    auth = OwnerAuth(tmp_path / "test.db")
    auth.enroll("disposable test account")
    token = auth.login("disposable test account")
    tools = Tools()
    tools.add(math_tool.tracked_tool())
    for tool in document_tools():
        tools.add(tool)
    runtime = Runtime(auth, Profiles(auth), tools)
    model = Mock()
    model.complete.return_value = json.dumps({
        "goal": "Produce a runway report", "assumptions": [], "steps": [
            {"id": "compute", "objective": "Calculate", "tool": "business_math",
             "inputs": RUNWAY, "depends_on": [], "verification": "Recompute"},
            {"id": "report", "objective": "Write", "tool": "task_document_create",
             "inputs": {"name": "runway.md", "text": {"$result": {"step": "compute", "path": ["text"]}}},
             "depends_on": ["compute"], "verification": "Read back"},
        ],
    })
    task = runtime.create(token, "Produce a runway report", model)["id"]
    asyncio.run(runtime.tick(task))
    asyncio.run(runtime.tick(task))
    pending = runtime.get(token, task)["pending_action"]
    path = tmp_path / "task_documents" / "runway.md"
    assert not path.exists()
    assert "6 months of runway" in pending["inputs"]["text"]
    runtime.approve(token, task, "report", pending["digest"])
    asyncio.run(runtime.tick(task))
    assert runtime.get(token, task)["state"] == "steps_verified"
    assert path.read_text() == pending["inputs"]["text"]
