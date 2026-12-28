import pytest

from core.turn_taking import word_silence_budget_ms


@pytest.mark.parametrize("text", [
    "Open the downloads folder, and.",
    "I want to see it, but…",
    "I think that.",
    "Can we, umm?",
    "“मेरी फ़ाइल खोलो, लेकिन।”",
    "लेकिन।",
    "उम्म?",
    "आज अगर मौसम अच्छा रहा तो।",
    "Weather check karna, kyunki!",
    "Agar time bache to?",
    "Calendar kholo, matlab.",
])
def test_unfinished_words_extend_even_with_punctuation(text):
    assert word_silence_budget_ms(text, 500, 700) == 980
    assert word_silence_budget_ms(text, 1100, 700) == 1100


@pytest.mark.parametrize("text", [
    "Where should I send it?",
    "Who did you send it to?",
    "Can you do that?",
    "When?",
    "“Please open the downloads folder.”",
    "Open notes.",
    "Stop!",
    "कल मौसम कैसा रहेगा？",
    "कृपया फ़ाइल खोलिए।",
    "आज का मौसम बताइए।",
    "Calendar kholo!",
    "Project ki file khol do.",
    "Ye kab hoga?",
])
def test_completed_questions_and_commands_use_the_short_budget(text):
    assert word_silence_budget_ms(text, 980, 700) == 500
    assert word_silence_budget_ms(text, 450, 700) == 500


@pytest.mark.parametrize("text", [
    "",
    "…",
    "Open",
    "Open settings…",
    "Fixture request.",
    "The settings are here.",
    "यह फ़ाइल कल मिली।",
    "Calendar kholo",
    "Aaj mausam achha hai",
])
def test_ambiguous_text_leaves_acoustic_budget_in_control(text):
    assert word_silence_budget_ms(text, 700, 700) == 700
    assert word_silence_budget_ms(text, 980, 700) == 980
