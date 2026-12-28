"""Lexical ranking for stored facts, independent of memory writes and deletion."""
from datetime import date


_ALIASES = {
    alias: group[0]
    for group in (
        ("birthday", "bday", "जन्मदिन", "janmadin"),
        ("city", "शहर", "shehar", "shahar"),
        ("database", "db", "dbs", "डेटाबेस"),
        ("deploy", "deployed", "deploying", "deployment"),
        ("friend", "दोस्त", "दोस्तों", "dost"),
        ("language", "भाषा", "bhasha"),
        ("meeting", "बैठक", "मीटिंग", "baithak"),
        ("plan", "planned", "planning"),
        ("project", "प्रोजेक्ट", "परियोजना", "pariyojana"),
        ("schedule", "scheduled", "scheduling", "शेड्यूल", "अनुसूची"),
        ("test", "testing", "tested"),
    )
    for alias in group
}
_QUERY_FILLER = frozenset({
    "again", "can", "could", "please", "recall", "saved", "show", "was", "were", "would",
    "आप", "क्या", "कब", "कहाँ", "का", "की", "के", "को", "बताओ", "मेरा", "मेरी", "मेरे", "में", "है", "हैं",
    "batao", "hai", "kab", "kaunsa", "kya", "mera", "mere", "meri",
})
_IMPORTANCE = {"identity": 4, "projects": 3, "relationships": 3, "preferences": 2, "wishes": 1}


def _normalize(word: str) -> str:
    # Use conservative English noun stems; non-Latin tokens keep all their marks.
    if word.isascii() and word.isalpha():
        if len(word) >= 5 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) >= 5 and word.endswith(("ches", "shes", "sses", "xes", "zzes")):
            word = word[:-2]
        elif len(word) >= 5 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
    return _ALIASES.get(word, word)


def _recency(updated: str) -> int:
    try:
        return date.fromisoformat(updated).toordinal()
    except (TypeError, ValueError):
        return 0


class RecallQuery:
    def __init__(self, query, tokenize, filler):
        self._tokenize = tokenize
        self.words = self._words(query)
        self.keywords = (self.words if len(self.words) <= 1 else
                         tuple(word for word in self.words if word not in filler and word not in _QUERY_FILLER))
        self._terms = set(self.keywords)

    def _words(self, text: str) -> tuple[str, ...]:
        return tuple(_normalize(word) for word in self._tokenize(text))

    def score(self, category, key, value, updated, *, topical=False):
        if not self._terms:
            return None
        key_words = self._words(key)
        exact = self.keywords == key_words or self.words == key_words
        category_query = (not topical and len(self._terms) == 1
                          and self._terms == set(self._words(category)))
        key_hits = self._terms.intersection(key_words)
        value_hits = self._terms.intersection(self._words(value))
        if topical and not key_hits and len(value_hits) < min(len(self._terms), 2):
            return None
        if not (exact or category_query or key_hits or value_hits):
            return None
        return (exact, category_query, len(key_hits | value_hits), len(key_hits),
                _IMPORTANCE.get(category, 0), _recency(updated))
