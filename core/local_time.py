"""The user's explicit India timezone, independent of the host timezone."""
from datetime import datetime
from zoneinfo import ZoneInfo
INDIA = ZoneInfo('Asia/Kolkata')
def now_india():
    return datetime.now(INDIA)
