from core.local_time import now_india

def current_time(parameters, response=None, player=None, session_memory=None):
    return now_india().strftime('%A, %d %B %Y, %I:%M:%S %p IST (Asia/Kolkata, UTC+05:30)')

TOOL = {
    'name': 'current_time',
    'description': 'Get the real current date and time in India. Always call before answering time/date questions or calculating relative reminder dates; session timestamps can become stale.',
    'parameters': {'type': 'OBJECT', 'properties': {}, 'required': []},
    'handler': current_time,
}
