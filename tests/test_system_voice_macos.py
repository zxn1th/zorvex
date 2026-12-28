"""Exercise macOS voice routing and bounded synthesis without playing audio."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from core.spoken_text import spoken_language
from providers import tts_system
from providers.engine_pipeline import _take_sentences


def test_devanagari_routes_to_hindi_without_overriding_explicit_related_locale():
    assert spoken_language("कृपया फिर कहें।", "en_US") == "hi-IN"
    assert spoken_language("कृपया पुन्हा सांगा.", "mr_IN") == "mr-IN"
    assert spoken_language("The room is ready.", "en_US") == "en-US"
    assert spoken_language("123, १२३") == ""


def test_mac_voice_catalog_caches_locale_and_preserves_names(monkeypatch):
    monkeypatch.setattr(tts_system, "_mac_voice_cache", None)
    voices = ("Bad News   en_US    # Sample\n" "Lekha   hi_IN    # नमस्ते\n").encode()
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=voices))
    monkeypatch.setattr(tts_system, "_run", run)
    assert tts_system._mac_voice_languages() == {"Bad News": "en-us", "Lekha": "hi-in"}
    assert tts_system._mac_voice_languages()["Lekha"] == "hi-in"
    run.assert_called_once_with(["say", "-v", "?"], timeout=5)


def test_streaming_hindi_currency_abbreviation_keeps_the_amount_in_the_same_phrase():
    ready, pending = _take_sentences("कुल रु. ", first_phrase=True)
    assert ready == []
    ready, pending = _take_sentences(pending + "२५० हैं। फिर चलें।")
    assert ready == ["कुल रु. २५० हैं।", "फिर चलें।"]
    assert pending == ""


def test_mac_voice_keeps_a_batched_hindi_phrase_together_and_preserves_saved_english_voice(monkeypatch):
    monkeypatch.setattr(tts_system, "_SYS", "Darwin")
    monkeypatch.setattr(tts_system, "_mac_voice_cache", {"Samantha": "en-us", "Lekha": "hi-in"})
    voice = tts_system.SystemTTS({"voice": "Samantha"})
    voice._native = True
    calls = []

    async def speak(text, selected):
        calls.append((text, selected))
        yield b"\0\0"

    monkeypatch.setattr(voice, "_mac_stream", speak)

    async def exercise():
        assert voice.batch_sentences
        async for _ in voice.speak("कुल रु. २५० हैं। फिर 5 km चलें।", language="en"):
            pass
        async for _ in voice.speak("The room is ready.", language="en"):
            pass

    asyncio.run(exercise())
    assert calls == [("कुल दो सौ पचास रुपये हैं। फिर पाँच किलोमीटर चलें।", "Lekha"),
                     ("The room is ready.", "Samantha")]
    assert voice.voice == "Samantha"


def test_mac_file_fallback_uses_the_same_hindi_voice_and_expanded_text(monkeypatch):
    monkeypatch.setattr(tts_system, "_SYS", "Darwin")
    monkeypatch.setattr(tts_system, "_mac_voice_cache", {"Samantha": "en-us", "Lekha": "hi-in"})
    voice = tts_system.SystemTTS({"voice": "Samantha"})
    voice._native = True

    async def unavailable(_text, _selected):
        raise OSError("fixture worker failed")
        yield b""

    synth = Mock(return_value=b"fixture WAV")
    monkeypatch.setattr(voice, "_mac_stream", unavailable)
    monkeypatch.setattr(voice, "_synth_blocking", synth)
    monkeypatch.setattr(tts_system.audio, "wav_to_pcm", lambda *_: b"\x01\x00")

    async def render():
        return b"".join([data async for data in voice.speak("₹250", language="hi-Latn-IN")])

    assert asyncio.run(render()) == b"\x01\x00"
    synth.assert_called_once_with("दो सौ पचास रुपये", voice="Lekha")
