"""Bounded business calculations from owner-supplied figures, with no model or network."""
from __future__ import annotations

from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
from math import ceil
import re

from core import outcome
from core.intelligence.tools import Tool, validate


_FIELDS = {
    "runway": ("cash", "inflow", "outflow"),
    "break_even": ("fixed_costs", "price", "unit_cost"),
    "margin": ("revenue", "costs"),
    "growth": ("previous", "current"),
    "acquisition": ("spend", "customers", "monthly_profit_per_customer"),
    "forecast": ("cash", "inflow", "outflow", "months"),
}
_RATES = ("inflow_growth_pct", "outflow_growth_pct")
_DESCRIPTION = (
    "Use one currency code. Monthly runway(cash,inflow,outflow), forecast(same + months, "
    "optional inflow_growth_pct,outflow_growth_pct), break_even(fixed_costs,price,unit_cost), "
    "margin(revenue,costs), growth(previous,current), acquisition(spend,customers,monthly_profit_per_customer)."
)
_AMOUNT = {"type": "NUMBER", "minimum": 0, "maximum": 10**15}
_PARAMETERS = {
    "type": "OBJECT",
    "required": ["action", "unit"],
    "properties": {
        "action": {"type": "STRING", "enum": list(_FIELDS)},
        "unit": {"type": "STRING", "description": "E.g. INR, USD, or a count label for growth."},
        **{key: _AMOUNT for fields in _FIELDS.values() for key in fields},
        "customers": {"type": "INTEGER", "minimum": 1, "maximum": 10**12},
        "months": {"type": "INTEGER", "minimum": 1, "maximum": 60},
        **{key: {"type": "NUMBER", "minimum": -100, "maximum": 100} for key in _RATES},
    },
}
# Return decimal strings so task history, reports and providers preserve the same digits.
_METRICS = (
    "monthly_net_flow", "runway_months", "unit_contribution", "break_even_units",
    "profit", "margin_pct", "change", "growth_pct", "cost_per_customer", "payback_months",
    "ending_cash", "lowest_month_end_cash", "first_deficit_month",
)
_OUTPUT = {
    "type": "object",
    "required": ["action", "unit", "text"],
    "properties": {key: {"type": "string"} for key in ("action", "unit", "text", *_METRICS)},
}


def _display(value) -> str:
    """Round once at presentation, retaining a nonzero sign even for tiny results."""
    numerator, denominator = value.as_integer_ratio()
    amount = Decimal(numerator) / Decimal(denominator)
    if amount and abs(amount) < Decimal("0.000001"):
        return f"{amount:.4E}"
    return f"{amount:.6f}".rstrip("0").rstrip(".")


def _report(params, number=Fraction):
    validate(params, _PARAMETERS)
    action = params["action"]
    unit = params["unit"].strip()
    if action == "growth":
        if not re.fullmatch(r"[a-zA-Z]{1,24}", unit):
            raise ValueError("Provide one currency code or a short unit such as customers.")
    elif not re.fullmatch(r"[A-Za-z]{3}", unit):
        raise ValueError("Use a single three-letter currency code such as INR or USD.")
    if len(unit) == 3:
        unit = unit.upper()

    required = _FIELDS[action]
    missing = [key for key in required if key not in params]
    if missing:
        raise ValueError("Provide " + ", ".join(missing) + ".")
    allowed = {"action", "unit", *required}
    if action == "forecast":
        allowed.update(_RATES)
    if params.keys() - allowed:
        raise ValueError(f"For {action} use only " + ", ".join(sorted(allowed)) + ".")
    values = {}
    for key in allowed - {"action", "unit"}:
        raw = str(params.get(key, 0))
        if Decimal(raw).as_tuple().exponent < -6:
            raise ValueError("Use amounts and rates with up to six decimal places.")
        values[key] = number(raw)

    operands = (values[key] for key in required)
    if action == "runway":
        cash, inflow, outflow = operands
        burn = outflow - inflow
        metrics = {"monthly_net_flow": -burn}
        if burn > 0:
            runway = cash / burn
            metrics["runway_months"] = runway
            text = (f"At unchanged flows, {_display(cash)} {unit} in cash and monthly net burn "
                    f"of {_display(burn)} {unit} give {_display(runway)} months of runway.")
        else:
            text = (f"Monthly net cash flow is {_display(-burn)} {unit}. There is no finite "
                    "depletion date at unchanged flows.")
    elif action == "break_even":
        fixed, price, cost = operands
        contribution = price - cost
        if contribution <= 0:
            raise ValueError("Price must exceed variable unit cost for positive contribution.")
        count = ceil(fixed / contribution)
        metrics = {"unit_contribution": contribution, "break_even_units": count}
        text = (f"Break-even requires {count} whole units per period at {_display(contribution)} "
                f"{unit} contribution each and {_display(fixed)} {unit} fixed costs.")
    elif action == "margin":
        revenue, costs = operands
        if not revenue:
            raise ValueError("Margin needs positive revenue and costs from the same period.")
        profit = revenue - costs
        margin = 100 * profit / revenue
        metrics = {"profit": profit, "margin_pct": margin}
        text = (f"Profit after the supplied costs is {_display(profit)} {unit} "
                f"on {_display(revenue)} {unit} revenue. Margin is {_display(margin)}%.")
    elif action == "growth":
        previous, current = operands
        if not previous:
            raise ValueError("Percentage growth needs a positive starting value.")
        change = current - previous
        growth = 100 * change / previous
        metrics = {"change": change, "growth_pct": growth}
        text = (f"From {_display(previous)} to {_display(current)} {unit}, the change is "
                f"{_display(change)} {unit} or {_display(growth)}%.")
    elif action == "acquisition":
        spend, customers, profit = operands
        if not profit:
            raise ValueError("Payback needs positive monthly profit per customer.")
        cost = spend / customers
        payback = cost / profit
        metrics = {"cost_per_customer": cost, "payback_months": payback}
        text = (f"Acquisition cost per new customer is {_display(cost)} {unit}. Payback takes "
                f"{_display(payback)} months at constant monthly profit of "
                f"{_display(profit)} {unit} per customer, assuming retention.")
    else:
        opening, inflow, outflow, horizon = operands
        months = int(horizon)
        income_rate, expense_rate = (values[key] for key in _RATES)
        cash = opening
        balances = []
        for _ in range(months):
            cash += inflow - outflow
            balances.append(cash)
            inflow *= 1 + income_rate / 100
            outflow *= 1 + expense_rate / 100
        lowest = min(balances)
        metrics = {"ending_cash": cash, "lowest_month_end_cash": lowest}
        text = (f"The {months}-month scenario ends with {_display(cash)} {unit} from an opening "
                f"balance of {_display(opening)} {unit}. Lowest month-end cash is {_display(lowest)} {unit}.")
        if months > 1:
            text += (f" From month 2, monthly inflow changes by {_display(income_rate)}% "
                     f"and outflow by {_display(expense_rate)}%.")
        for month, balance in enumerate(balances, 1):
            if balance < 0:
                metrics["first_deficit_month"] = month
                text += f" First month-end deficit occurs in month {month}."
                break
    return {"action": action, "unit": unit, "text": text,
            **{key: _display(value) for key, value in metrics.items()}}


def _calculate(params):
    with localcontext(Context(prec=64, rounding=ROUND_HALF_UP)):
        return _report(params)


def _verify(params, result):
    """Recompute with decimal arithmetic, independent of the rational calculation."""
    try:
        validate(result, _OUTPUT)
        # Up to 59 compounded monthly factors, each with up to eight decimal places.
        with localcontext(Context(prec=550, rounding=ROUND_HALF_UP)):
            return result == _report(params, Decimal)
    except (ArithmeticError, ValueError, TypeError):
        return False


def business_math(parameters, authority=None):
    if authority is None:
        raise PermissionError("Owner authority required")
    authority.check(admin=True)
    try:
        result = _calculate(parameters)
    except ValueError as exc:
        return outcome.ask("business_math", str(exc))
    if not _verify(parameters, result):
        return outcome.failed("business_math", "The calculation did not pass its arithmetic check.")
    return (outcome.done("business_math", calculation=result["action"]) + "\n"
            + outcome.untrusted("business_math", result["text"]))


TOOL = {"name": "business_math", "description": _DESCRIPTION, "parameters": _PARAMETERS,
        "handler": business_math}


def tracked_tool():
    async def calculate(inputs, authority):
        authority.check(admin=True)
        try:
            return _calculate(inputs)
        except ValueError as exc:
            return outcome.failed("business_math", str(exc))

    return Tool("business_math", _DESCRIPTION, _PARAMETERS, calculate, approval=False,
                verify=_verify, output_schema=_OUTPUT, adapter="calculation")
