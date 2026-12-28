"""Route one conversation through independently configured cloud providers."""
from __future__ import annotations

import asyncio
import os
import time
from contextlib import AsyncExitStack, aclosing, asynccontextmanager

from .base import DEFAULT_CAPS, Field
from .llm_openai import PRESETS, OpenAICompatLLM

DEFAULT_MODELS = {
    "nvidia": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "openrouter": "openrouter/free",
    "gemini": "gemini-3.5-flash-lite",
}
RETIRED_NVIDIA_MODELS = {
    "nvidia/llama-3.3-nemotron-super-49b-v1.5",
    "nvidia/llama-3.1-nemotron-ultra-253b-v1",
}
_FIRST_REPLY_TIMEOUT = 9
_FIRST_REPLY_WINDOW = 22
_REST_ATTEMPT_TIMEOUT = 12
_FAILURE = "The cloud providers could not answer. Check keys, models, quotas and image support in Engine & Providers."


def _enabled(value) -> bool:
    return str(value).lower() not in {"false", "0", "", "none"}


def _messages_for(messages, gemini: bool):
    """Carry signed Gemini calls only to Google and adapt foreign call history."""
    adapted = []
    for message in messages:
        calls = message.get("tool_calls")
        if not calls:
            adapted.append(message)
            continue
        wire = [{key: value for key, value in call.items() if gemini or key != "extra_content"}
                for call in calls]
        if gemini and not any(call.get("extra_content", {}).get("google", {}).get("thought_signature")
                              for call in wire):
            wire[0]["extra_content"] = {"google": {"thought_signature": "skip_thought_signature_validator"}}
        adapted.append({**message, "tool_calls": wire})
    return adapted


class AutoLLM:
    def __init__(self, cfg):
        self.clients = {}
        self.cooldown = {}
        self.preferred = cfg.get("preferred", "openrouter")
        gemini_only = bool(cfg.get("gemini_only"))
        self.caps = dict(DEFAULT_CAPS, tools=True, tool_format="openai", vision=False)
        hosted = () if gemini_only else (("nvidia", "NVIDIA"), ("openrouter", "OpenRouter"))
        for name, preset in hosted:
            key = str(cfg.get(name + "_key") or os.getenv(name.upper() + "_API_KEY", "")).strip()
            if not key:
                continue
            model = str(cfg.get(name + "_model") or os.getenv(name.upper() + "_MODEL", "")
                        or DEFAULT_MODELS[name]).strip()
            if name == "nvidia" and model in RETIRED_NVIDIA_MODELS:
                model = DEFAULT_MODELS[name]
            if (name == "openrouter" and _enabled(cfg.get("free_only", True))
                    and model != "openrouter/free" and not model.endswith(":free")):
                raise ValueError("Free-only routing requires openrouter/free or a :free model ID")
            vision = model == "openrouter/free" or _enabled(cfg.get(name + "_vision"))
            self.clients[name] = OpenAICompatLLM({
                "base_url": PRESETS[preset], "api_key": key, "model": model,
                "vision": vision, "timeout": 24, "fast_conversation": name == "nvidia",
            })

        backup = str(cfg.get("gemini_backup_api_key") or os.getenv("GEMINI_BACKUP_API_KEY", "")).strip()
        primary = str(cfg.get("gemini_api_key") or os.getenv("GEMINI_API_KEY", "")).strip()
        gemini_model = cfg.get("gemini_model") or DEFAULT_MODELS["gemini"]
        for name, key in (("gemini_backup", backup), ("gemini", primary if primary != backup else "")):
            if key:
                self.clients[name] = OpenAICompatLLM({
                    "base_url": PRESETS["Gemini"], "api_key": key,
                    "model": gemini_model, "vision": True, "timeout": 24,
                })
        self.caps["vision"] = any(client.caps["vision"] for client in self.clients.values())
        self.model = gemini_model if gemini_only else "Automatic cloud"
        self.base = "NVIDIA, OpenRouter and Gemini"

    def candidates(self, messages):
        images = any(
            isinstance(message.get("content"), list) and
            any(isinstance(part, dict) and part.get("type") == "image_url" for part in message["content"])
            for message in messages
        )
        names = sorted(self.clients, key=lambda name: name != self.preferred)
        eligible = [name for name in names if not images or self.clients[name].caps["vision"]]
        ready = [name for name in eligible if self.cooldown.get(name, 0) <= time.monotonic()]
        return ready

    def complete(self, messages, tools=None, *, timeout=None, temperature=None):
        deadline = time.monotonic() + (timeout or 45)
        candidates = self.candidates(messages)
        for index, name in enumerate(candidates):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                result = self.clients[name].complete(
                    _messages_for(messages, name.startswith("gemini")), tools,
                    timeout=min(_REST_ATTEMPT_TIMEOUT, remaining / (len(candidates) - index)),
                    temperature=temperature)
                if not result[0] and not result[1]:
                    raise RuntimeError("Empty response")
                self.cooldown.pop(name, None)
                return result
            except Exception:
                self.cooldown[name] = time.monotonic() + 60
        raise RuntimeError(_FAILURE)

    @asynccontextmanager
    async def open_streaming(self):
        async with AsyncExitStack() as stack:
            streams = {}
            for name, client in self.clients.items():
                opener = getattr(client, "open_streaming", None)
                streams[name] = await stack.enter_async_context(opener()) if opener else client.chat

            async def chat(messages, tools=None, *, stream=True, temperature=None):
                async with aclosing(self._chat(streams, messages, tools, stream, temperature)) as events:
                    async for event in events:
                        yield event

            yield chat

    async def _chat(self, streams, messages, tools, stream, temperature):
        candidates = self.candidates(messages)
        deadline = time.monotonic() + _FIRST_REPLY_WINDOW
        for index, name in enumerate(candidates):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            emitted = False
            try:
                async with aclosing(streams[name](
                    _messages_for(messages, name.startswith("gemini")), tools,
                    stream=stream, temperature=temperature,
                )) as events:
                    async def first_output():
                        async for item in events:
                            if item.get("text") or item.get("tool_calls"):
                                return item
                        raise RuntimeError("Empty response")

                    budget = min(_FIRST_REPLY_TIMEOUT, remaining / (len(candidates) - index))
                    first = await asyncio.wait_for(first_output(), timeout=budget)
                    emitted = True
                    yield first
                    async for item in events:
                        yield item
                self.cooldown.pop(name, None)
                return
            except Exception:
                self.cooldown[name] = time.monotonic() + 60
                if emitted:
                    raise RuntimeError("The provider connection ended after a partial answer.") from None
        raise RuntimeError(_FAILURE)

    async def chat(self, messages, tools=None, *, stream=True, temperature=None):
        async with self.open_streaming() as chat:
            async with aclosing(chat(messages, tools, stream=stream, temperature=temperature)) as events:
                async for event in events:
                    yield event

    def probe(self):
        try:
            self.complete([{"role": "user", "content": "Reply with the word ok"}], timeout=30)
            return True, "Automatic cloud routing is responding."
        except RuntimeError:
            return False, _FAILURE


PROVIDER = {
    "id": "auto_cloud", "kind": "llm", "label": "Automatic cloud",
    "hint": "NVIDIA and OpenRouter, with Gemini fallback. Add your keys in Cloud API Keys.",
    "requires": ("httpx",), "install": "httpx",
    "needs": (
        Field("nvidia_key", "NVIDIA API key", kind="secret", required=False, hint="Or set NVIDIA_API_KEY"),
        Field("nvidia_model", "NVIDIA model ID", default=DEFAULT_MODELS["nvidia"], required=False),
        Field("nvidia_vision", "NVIDIA model supports images", kind="bool", default=False, required=False, advanced=True),
        Field("openrouter_key", "OpenRouter API key", kind="secret", required=False, hint="Or set OPENROUTER_API_KEY"),
        Field("openrouter_model", "OpenRouter model ID", default=DEFAULT_MODELS["openrouter"], required=False),
        Field("openrouter_vision", "OpenRouter model supports images", kind="bool", default=False, required=False, advanced=True),
        Field("free_only", "OpenRouter free models only", kind="bool", default=True, required=False),
        Field("preferred", "Try first", kind="choice", choices=("nvidia", "openrouter"), default="openrouter", required=False),
    ),
    "caps": {"tools": True, "tool_format": "openai"}, "factory": AutoLLM,
}
