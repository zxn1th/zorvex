"""Conservative endpoint timing from recent acoustic speech levels."""
from itertools import islice
from math import isfinite
from statistics import median
from typing import Sequence
from unicodedata import category, normalize


_BLOCK_FRAMES = 4
HISTORY_FRAMES = 3 * _BLOCK_FRAMES
_MIN_STRONG_RMS = 0.025
_STRONG_FLOOR_MARGIN = 6.0
_PLATEAU_EXTENSION_MS = 280.0
_TAPER_REDUCTION_MS = 200.0

_UNFINISHED_WORDS = frozenset((
    "and or but because although though if when while unless since so "
    "whereas until whether the a an um umm uhm uh uhh erm er hmm hm "
    "और या लेकिन मगर क्योंकि क्यूंकि अगर यदि तो जब जबकि यानी मतलब कि इसलिए "
    "उम उम्म हम्म अं ah aur lekin magar kyunki kyonki kyoonki agar jab jabki "
    "toh ya yani matlab isliye"
).split())
_UNFINISHED_PHRASES = {
    ("i", "mean"), ("and", "then"), ("but", "then"), ("think", "that"),
    ("believe", "that"), ("said", "that"), ("ya", "phir"), ("या", "फिर"),
}
_ENGLISH_COMMANDS = frozenset((
    "add bring calculate check close continue explain find give go help list look make mute "
    "open pause play read remind repeat report resume run save search send set show start "
    "stop summarize switch tell turn unmute wait write"
).split())
_ONE_WORD_COMMANDS = {
    "continue", "help", "mute", "pause", "repeat", "resume", "stop", "unmute", "wait",
}
_HINDI_COMMAND_ENDINGS = frozenset((
    "करो करिए करें कीजिए बताओ बताइए बताएं बताना बता दिखाओ दिखाइए दिखाएँ दिखा "
    "सुनाओ सुनाइए समझाओ समझाइए खोलो खोलिए खोल भेजो भेजिए भेज पढ़ो पढ़िए "
    "ढूँढो ढूंढो रुको रुकिए चलाओ चलाइए बजाओ बजाइए लगाओ लगाइए दीजिए "
    "karo kariye kijiye keejiye bata batao bataiye bataye batayen dikhao dikhaiye "
    "sunao sunaao sunaiye samjhao samjhaiye kholo kholiye bhejo bhejiye padho "
    "ruko rukiye chalao chalaiye bajao bajaiye lagao dijiye"
).split())


def word_silence_budget_ms(text: str, acoustic_ms: float, default_ms: float) -> float:
    """Use clear English, Hindi or Hinglish endings when partial text is available."""
    normalized = normalize("NFKC", text).casefold().strip()
    normalized = normalized.replace("\u200c", "").replace("\u200d", "")
    words = "".join(
        char if char.isalnum() or category(char).startswith("M") else " "
        for char in normalized
    ).split()
    if not words:
        return acoustic_ms

    ending = normalized.rstrip(" \"'’”»›)]}")
    is_question = ending.endswith(("?", "؟"))
    last_word = words[-1]
    unfinished_word = last_word in _UNFINISHED_WORDS
    if is_question and words == ["when"]:
        unfinished_word = False
    # Recognizers can punctuate a fragment, so an unfinished ending takes priority.
    hinglish_to = last_word == "to" and any(word in {"agar", "jab"} for word in words[:-1])
    if unfinished_word or tuple(words[-2:]) in _UNFINISHED_PHRASES or hinglish_to:
        return max(acoustic_ms, default_ms + _PLATEAU_EXTENSION_MS)

    command = words[1:] if words[0] in {"please", "kindly"} else words
    english_command = bool(command and (
        command[0] in _ONE_WORD_COMMANDS
        or (len(command) > 1 and command[0] in _ENGLISH_COMMANDS)
    ))
    hindi_command = last_word in _HINDI_COMMAND_ENDINGS or tuple(words[-2:]) in {
        ("kar", "do"), ("khol", "do"), ("bhej", "do"),
        ("कर", "दो"), ("खोल", "दो"), ("भेज", "दो"),
    }
    if is_question or (
        ending.endswith((".", "!", "।", "॥"))
        and not ending.endswith("...")
        and (english_command or hindi_command)
    ):
        return max(default_ms / 2, default_ms - _TAPER_REDUCTION_MS)
    return acoustic_ms


def silence_budget_ms(levels: Sequence[float], floor: float, default_ms: float) -> float:
    """Adjust the silence budget using trailing 20 ms speech-frame RMS levels.

    A strong, level ending can be a thinking pause. A strong ending with a
    sustained decay can be complete. Otherwise retain the normal budget.
    """
    recent = list(islice(reversed(levels), HISTORY_FRAMES))
    if len(recent) < HISTORY_FRAMES or not all(isfinite(level) and level > 0 for level in recent):
        return default_ms

    recent.reverse()
    start = median(recent[:_BLOCK_FRAMES])
    if start < max(_MIN_STRONG_RMS, floor * _STRONG_FLOOR_MARGIN):
        return default_ms

    if min(recent) >= max(recent) * 0.80:
        return default_ms + _PLATEAU_EXTENSION_MS

    middle = median(recent[_BLOCK_FRAMES:-_BLOCK_FRAMES])
    end = median(recent[-_BLOCK_FRAMES:])
    # Require decay across both blocks, so a single drop does not count.
    if middle <= start * 0.88 and end <= middle * 0.80 and end <= start * 0.55:
        return max(default_ms / 2, default_ms - _TAPER_REDUCTION_MS)
    return default_ms
