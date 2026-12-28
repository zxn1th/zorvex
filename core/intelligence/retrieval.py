"""Small, transparent concept-expanded TF-IDF retrieval; no model download.

Semantic coverage is bounded by the concept vocabulary; this is not a general
embedding model. Scores are similarity ranks, not factual confidence.
"""
import collections
import json
import math
from itertools import islice

from memory.memory_manager import _recall_words

CONCEPTS = (
    ('car', 'cars', 'automobile', 'vehicle', 'गाड़ी', 'वाहन'),
    ('meeting', 'meetings', 'appointment', 'calendar', 'मीटिंग', 'बैठक', 'कैलेंडर'),
    ('failure', 'failed', 'error', 'broken', 'fault', 'त्रुटि', 'खराबी'),
    ('repair', 'fix', 'resolve', 'recovery', 'मरम्मत'),
    ('document', 'documents', 'report', 'file', 'दस्तावेज़', 'रिपोर्ट', 'फ़ाइल', 'फाइल'),
    ('deadline', 'due', 'schedule', 'समयसीमा', 'शेड्यूल'),
    ('privacy', 'private', 'confidential', 'secret', 'गोपनीयता', 'गोपनीय'),
    ('memory', 'remember', 'recall', 'स्मृति', 'याद'),
    ('task', 'job', 'work', 'assignment', 'कार्य', 'टास्क'),
    ('purchase', 'buy', 'shopping', 'खरीदारी'),
    ('backup', 'restore', 'restoration', 'बैकअप'),
    ('fast', 'quick', 'speed', 'latency', 'गति'),
)
MAP = {word: f'concept_{index}' for index, group in enumerate(CONCEPTS) for word in group}
STOP = {
    'the', 'a', 'an', 'to', 'of', 'in', 'and', 'is', 'for', 'my', 'i', 'how', 'what', 'with',
    'का', 'की', 'के', 'को', 'से', 'में', 'और', 'है', 'क्या', 'कौन', 'मुझे', 'मेरा', 'मेरी', 'बताओ',
}
_MAX_RECORD_TEXT = 8000


def terms(text):
    counts = collections.Counter(word for word in _recall_words(text) if word not in STOP)
    for word, count in tuple(counts.items()):
        if word in MAP:
            counts[MAP[word]] += count
    return counts


def rank(query, records, limit=6, *, candidate_limit=256):
    query_terms = terms(query)
    if not query_terms:
        return []
    records = list(islice(records, candidate_limit))
    documents = [terms(record['text'][:_MAX_RECORD_TEXT]) for record in records]
    frequencies = collections.Counter(term for document in documents for term in document)

    def vector(counts):
        return {
            term: (1 + math.log(count)) * (1 + math.log((len(documents) + 1) / (frequencies[term] + 1)))
            for term, count in counts.items()
        }

    query_vector = vector(query_terms)
    query_norm = math.sqrt(sum(weight ** 2 for weight in query_vector.values()))
    matches = []
    for record, counts in zip(records, documents):
        if not counts.keys() & query_terms.keys():
            continue
        weights = vector(counts)
        norm = math.sqrt(sum(weight ** 2 for weight in weights.values()))
        score = sum(weight * weights.get(term, 0) for term, weight in query_vector.items()) / (query_norm * norm)
        matches.append({**record, 'score': round(score, 6)})
    return sorted(matches, key=lambda record: (-record['score'], record['id']))[:max(0, min(limit, 20))]


def retrieve(authority, profiles, query, learning=None):
    principal = authority.check()
    records = []
    if principal.administrator:
        from memory.memory_manager import MEMORY_CATEGORIES, _entry_value, load_memory

        for category, items in load_memory().items():
            if category not in MEMORY_CATEGORIES:
                continue
            for key, entry in items.items():
                value = _entry_value(entry)
                if value:
                    records.append({'id': f'{category}/{key}', 'text': f'{key}: {value}'[:_MAX_RECORD_TEXT],
                                    'source': 'owner_memory', 'trusted': False})
    else:
        for category, identifier, payload in profiles.iter_context_resources(authority.token):
            records.append({'id': identifier, 'text': json.dumps(payload, ensure_ascii=False)[:_MAX_RECORD_TEXT],
                            'source': f'profile_{category}', 'trusted': False})
    lessons = learning.lessons(authority) if learning else []
    # The local fact store already has a size cap. Rank its entire contents
    # so a fact can still be found regardless of when or where it was inserted.
    candidates = None if principal.administrator else 256
    result = rank(query, lessons[:64] + records, candidate_limit=candidates)
    authority.check()
    return result
