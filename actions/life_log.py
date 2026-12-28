"""Explicit, timestamped self-reported food and sleep records."""
import json
from memory.history import record, search


def life_log(parameters, **kwargs):
    action = parameters.get('action', 'list')
    category = parameters.get('category', '')
    if category not in ('food', 'sleep', 'activity', ''):
        raise ValueError('Category must be food, sleep, or activity')
    if action == 'list':
        rows = search(parameters.get('query', ''), 'life_' + category if category else '', 100, kind_prefix='life_')
        return json.dumps([r for r in rows if r['kind'].startswith('life_')], ensure_ascii=False)
    if action != 'log' or not category:
        raise ValueError('Use log with a category, or list')
    note = str(parameters.get('note', '')).strip()
    if not note:
        raise ValueError('Provide the actual reported food, sleep interval, or activity')
    event_id = record('life_' + category, {'note': note, 'source': 'user_report', 'occurred_at': parameters.get('occurred_at', '')})
    return f'Saved {category} record {event_id}. This is a user report, not sensor verification.'


TOOL = {'name': 'life_log', 'description': 'Log or retrieve food, sleep and activity explicitly reported by Zenith. Never infer meals or sleep from absence of computer activity.',
        'parameters': {'type': 'OBJECT', 'properties': {k: {'type': 'STRING'} for k in ('action', 'category', 'note', 'occurred_at', 'query')}, 'required': ['action']}, 'handler': life_log}
