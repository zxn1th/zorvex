"""A tool-capable OpenRouter route restricted to zero-priced inference."""
import os

from .llm_openai import PRESETS, OpenAICompatLLM

TEXT_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
VOICE_MODEL = "nvidia/nemotron-3.5-lightning:free"
VISION_MODEL = "google/gemma-4-31b-it:free"


class FreeModels(OpenAICompatLLM):
    # Each request may land on a different free model.
    timing_name = "OpenRouter free models"

    def __init__(self, cfg):
        key = str(cfg.get("openrouter_key") or os.getenv("OPENROUTER_API_KEY", "")).strip()
        if not key:
            raise ValueError("Add an OpenRouter key under Cloud API Keys to use Free Voice.")
        super().__init__({"base_url": PRESETS["OpenRouter"], "model": TEXT_MODEL,
                          "api_key": key, "vision": True, "vision_model": TEXT_MODEL,
                          "timeout": 55, "max_tools": 10, "max_tool_chars": 9000})

    def _body(self, messages, tools, stream, temperature):
        body = super()._body(messages, tools, stream, temperature)
        images = any(isinstance(part, dict) and part.get("type") == "image_url"
                     for message in messages if isinstance(message.get("content"), list)
                     for part in message["content"])
        body.pop("model")
        if images:
            models = [VISION_MODEL]
        elif stream:
            models = [VOICE_MODEL, TEXT_MODEL]
        else:
            models = [TEXT_MODEL, VISION_MODEL]
        body["models"] = [*models, "openrouter/free"]
        body["provider"] = {"max_price": {"prompt": 0, "completion": 0}, "data_collection": "deny",
                            "sort": "latency"}
        if stream:
            body["reasoning"] = {"effort": "low"}
        return body


PROVIDER = {
    "id": "openrouter_free", "kind": "llm", "label": "OpenRouter free models",
    "hint": "Uses the OpenRouter key saved under Cloud API Keys.",
    "requires": ("httpx",), "needs": (), "caps": {"tools": True, "vision": True},
    "factory": FreeModels,
}
