"""Validated Twelve Data snapshots and offline, long-only position arithmetic."""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext


class MarketError(ValueError):
    """A recovery message safe to return without the provider's raw response."""


def _identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,19}", value):
        raise MarketError(f"Provide one valid {label}. Use separate symbol and exchange fields.")
    return value.upper()


def _currency(value):
    # Case matters. Converting GBp (pence) to GBP (pounds) would corrupt a total.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise MarketError("Use a three-letter uppercase currency and prices in major units.")
    return value


def _decimal(value, label, minimum=0, maximum=10**12):
    if isinstance(value, str) and not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,8})?", value):
        raise MarketError(f"Invalid {label}.")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise MarketError(f"Invalid {label}.") from None
    if not number.is_finite() or not minimum <= number <= maximum or number.as_tuple().exponent < -8:
        raise MarketError(f"Use {label} from {minimum} to {maximum} with at most eight decimal places.")
    return number


def _amount(value):
    return format(value.normalize(), 'f') if value else '0'


def _pnl(value, cost):
    change = value - cost
    percent = f"{change * 100 / cost:+.2f}%" if cost else "zero cost basis"
    return f"{_amount(change)} ({percent})"


def portfolio_text(inputs):
    """Never fetch or infer a missing price. Return a complete calculation or no totals."""
    if set(inputs) - {"action", "positions", "scenario_pct"} or not inputs.get("positions"):
        raise MarketError("Supply positions with symbol, currency, quantity, cost_per_share and price.")
    with localcontext() as ctx:
        ctx.prec = 60
        shock = (_decimal(inputs["scenario_pct"], "scenario_pct", -100, 1000)
                 if "scenario_pct" in inputs else None)
        lines = ["Offline portfolio · supplied prices · excludes fees, taxes, dividends and FX"]
        totals = {}
        for item in inputs["positions"]:
            symbol = _identifier(item["symbol"], "symbol")
            currency = _currency(item["currency"])
            qty = _decimal(item["quantity"], "quantity")
            if not qty:
                raise MarketError("Long positions require a positive quantity.")
            price = _decimal(item["price"], "price")
            cost = qty * _decimal(item["cost_per_share"], "cost_per_share")
            value = qty * price
            lines.append(f"{symbol} {currency} · {_amount(qty)} × {_amount(price)} = {_amount(value)}"
                         f" · basis {_amount(cost)} · unrealized P&L {_pnl(value, cost)}")
            basis, total = totals.get(currency, (0, 0))
            totals[currency] = (basis + cost, total + value)
        for currency, (cost, value) in sorted(totals.items()):
            lines.append(f"{currency} total · basis {_amount(cost)} · value {_amount(value)}"
                         f" · unrealized P&L {_pnl(value, cost)}")
            if shock is not None:
                scenario = value * (1 + shock / 100)
                lines.append(f"{currency} hypothetical {_amount(shock)}% price move"
                             f" · value {_amount(scenario)} · change {_amount(scenario - value)}"
                             f" · P&L vs basis {_pnl(scenario, cost)}")
        return "\n".join(lines)


def _instrument(inputs):
    if set(inputs) - {"action", "symbol", "exchange"}:
        raise MarketError("A quote takes one symbol and an optional exchange only.")
    params = {"symbol": _identifier(inputs.get("symbol"), "symbol")}
    if "exchange" in inputs:
        params["exchange"] = _identifier(inputs["exchange"], "exchange")
    return params


def _provider_error(code):
    if code in (401, 403):
        return MarketError("Check TWELVE_DATA_API_KEY and exchange access for the configured plan.")
    if code == 429:
        return MarketError("Twelve Data quota reached. Wait before requesting another quote.")
    if code in (400, 404, 422):
        return MarketError("Twelve Data could not find this listing. Check the symbol and exchange.")
    return MarketError("Twelve Data could not supply a valid quote. Try again later.")


async def fetch_quote(inputs, cancellation=None):
    import httpx

    params = _instrument(inputs)
    key = os.getenv("TWELVE_DATA_API_KEY", "").strip()
    if not re.fullmatch(r"[!-~]{1,256}", key):
        raise MarketError("Set TWELVE_DATA_API_KEY in the app environment or use supplied portfolio prices.")
    raw = bytearray()
    try:
        async with asyncio.timeout(8), httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            async with client.stream("GET", "https://api.twelvedata.com/quote", params=params,
                                     headers={"Authorization": f"apikey {key}"}) as response:
                if response.status_code != 200:
                    raise _provider_error(response.status_code)
                async for chunk in response.aiter_bytes():
                    if cancellation is not None:
                        cancellation.check()
                    if len(raw) + len(chunk) > 32_768:
                        raise MarketError("Twelve Data returned an oversized quote.")
                    raw.extend(chunk)
    except (TimeoutError, httpx.TimeoutException):
        raise MarketError("Twelve Data timed out. Retry or supply portfolio prices.") from None
    except httpx.HTTPError:
        raise _provider_error(None) from None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise _provider_error(None) from None
    if not isinstance(data, dict) or data.get("status") == "error":
        raise _provider_error(data.get("code") if isinstance(data, dict) else None)
    # Only preserve the fields we validate. In particular, timestamp is the bar
    # open, whereas last_quote_at identifies the most recent minute candle.
    fields = ("symbol", "exchange", "currency", "close", "previous_close", "last_quote_at", "is_market_open")
    quote = {field: data[field] for field in fields if data.get(field) is not None}
    quote.update(retrieved_at=int(time.time()), demo=key.casefold() == "demo")
    return quote


def quote_text(inputs, quote):
    params = _instrument(inputs)
    symbol = _identifier(quote.get("symbol"), "symbol")
    exchange = _identifier(quote.get("exchange"), "exchange")
    if symbol != params["symbol"] or exchange != params.get("exchange", exchange):
        raise MarketError("Twelve Data returned a different listing. Check the symbol and exchange.")
    currency = _currency(quote.get("currency"))
    if not isinstance(quote.get("close"), str) or not isinstance(quote.get("previous_close", ""), str):
        raise _provider_error(None)
    price = _decimal(quote.get("close"), "quote price")
    if not price:
        raise MarketError("Twelve Data returned a zero quote. Check the listing.")
    stamp, fetched = quote.get("last_quote_at"), quote["retrieved_at"]
    if type(stamp) is not int or not 0 < stamp <= fetched:
        raise MarketError("Twelve Data did not supply a valid quote time. No current price available.")
    is_open = quote.get("is_market_open")
    if is_open is not None and type(is_open) is not bool:
        raise _provider_error(None)
    state = {True: "market open", False: "market closed", None: "session unknown"}[is_open]
    as_of = datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    age = (f"stale ({(fetched - stamp) // 60} min old)" if fetched - stamp >= 900
           else "delay possible")
    label = "DEMO · " if quote["demo"] else ""
    text = (f"{label}Twelve Data /quote · {symbol} on {exchange} · {currency} {_amount(price)}"
            f"\nLast minute candle {as_of} · {state} · {age}")
    if "previous_close" in quote:
        previous = _decimal(quote["previous_close"], "previous close")
        if previous:
            text += f"\nChange vs previous close {_amount(previous)} · {_pnl(price, previous)}"
    return text
