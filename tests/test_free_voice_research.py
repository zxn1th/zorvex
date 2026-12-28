"""The free preset must keep its price boundary on every request and after a restart."""
import asyncio
from unittest.mock import Mock

import pytest

from core.intelligence import source_pages
from memory import config_manager as settings
from providers import registry
from providers.llm_free import TEXT_MODEL, VISION_MODEL, VOICE_MODEL
from providers.stt_whispercpp import WhisperCppSTT


def test_free_voice_setup_and_model_fallbacks(tmp_path, monkeypatch):
    keychain = {}
    monkeypatch.setattr(settings, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings.credential_store, "set_secret", keychain.__setitem__)
    monkeypatch.setattr(settings.credential_store, "get_secret", keychain.get)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OpenRouter"):
        settings.save_cloud_setup({}, use_free_voice=True)
    settings.save_cloud_setup({"openrouter_key": "fixture-router"}, use_free_voice=True)
    assert settings.get_provider_mode() == "pipeline"
    assert settings.get_pipeline() == {"stt": "whisper_cpp", "llm": "openrouter_free", "tts": "system_tts"}
    client = registry.build("openrouter_free", settings.get_provider_config("openrouter_free"))
    for content, streaming, expected in (("hello", True, VOICE_MODEL), ("research", False, TEXT_MODEL),
                              ([{"type": "image_url", "image_url": {"url": "data:fixture"}}], True, VISION_MODEL)):
        body = client._body([{"role": "user", "content": content}], [{"type": "function"}], streaming, None)
        assert body["models"][0] == expected
        assert all(m.endswith(":free") or m == "openrouter/free" for m in body["models"])
        assert body["provider"]["max_price"] == {"prompt": 0, "completion": 0}
        assert body["tools"] and body["stream"] == streaming
    assert "fixture-router" not in settings.CONFIG_FILE.read_text()


def test_silent_local_audio_does_not_load_weights(monkeypatch):
    stt = WhisperCppSTT({})
    monkeypatch.setattr(stt, "_load", Mock(side_effect=AssertionError("silent audio")))
    assert asyncio.run(stt.transcribe(bytes(24000))) == ""
    with pytest.raises(ValueError):
        WhisperCppSTT({"model": "/arbitrary/path"})


def test_source_passage_reads_body_in_document_order(monkeypatch):
    p = "Structured concurrency groups related tasks and waits for them together."
    q = "When a child raises an error the remaining tasks receive cancellation."
    monkeypatch.setattr(source_pages, "_document", lambda url: (
        "text/html", f"<nav>{'ignored navigation ' * 9}</nav><p>{p}</p><p>{q}</p>"))
    assert source_pages.source_passage("https://example.org/docs", "tasks cancellation") == p + "\n" + q


def test_private_or_mixed_dns_source_has_no_network_connection(monkeypatch):
    monkeypatch.setattr(source_pages.socket, "getaddrinfo", lambda *_a, **_kw: [
        (0, 0, 0, "", ("8.8.8.8", 443)), (0, 0, 0, "", ("127.0.0.1", 443))])
    monkeypatch.setattr(source_pages.urllib3, "HTTPSConnectionPool", Mock(side_effect=AssertionError))
    assert source_pages.source_passage("https://example.org/paper", "test") == ""


def test_keyless_search_preserves_each_source_and_tolerates_empty_highlights(monkeypatch):
    from actions.web_search import _exa_results
    from unittest.mock import MagicMock
    import json
    import requests

    block = ("Title: Primary\nURL: https://example.org/paper\nPublished: N/A\nHighlights:\n"
             "Evidence one.\n\nTitle: Second\nURL: https://example.edu/\nPublished: N/A\n")
    payload = {"id": 1, "result": {"content": [{"type": "text", "text": block}]}}
    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [b"event: message\ndata: ", json.dumps(payload).encode(), b"\n"]
    monkeypatch.setattr(requests, "post", Mock(return_value=response))
    assert _exa_results("a public query") == [
        {"title": "Primary", "url": "https://example.org/paper", "snippet": "Evidence one."},
        {"title": "Second", "url": "https://example.edu/", "snippet": ""},
    ]
    response.status_code = 429
    assert _exa_results("a public query") == []
