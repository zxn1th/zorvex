"""Bounded JSON request bodies shared by the companion's command APIs."""
import json

from fastapi import HTTPException


async def json_object(request, *, max_bytes=64_000):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise HTTPException(413, "Request body is too large")
        body.extend(chunk)
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(422, "Valid JSON object required") from None
    if not isinstance(value, dict):
        raise HTTPException(422, "JSON object required")
    return value


def command_text(value):
    if not isinstance(value, str):
        raise ValueError("Command text must be a string")
    value = value.strip()
    if not value or len(value) > 16_000 or "\x00" in value:
        raise ValueError("Command text must contain 1–16000 characters and no NUL")
    return value
