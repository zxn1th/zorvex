"""Exercise the memory card with an isolated file and an offscreen HUD."""
import os
from pathlib import Path
import subprocess
import sys


def test_recent_conversation_card_shows_plain_text_only_for_current_owner(tmp_path):
    script = r'''
import sys
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QWidget
from memory import history, memory_manager as memory
from ui import MemoryOverlay

store = Path(sys.argv[1])
memory.MEMORY_PATH = store / "long_term.json"
history.DB_PATH = store / "history.sqlite3"
summary = "Discussed the winter release. <a href='https://example.invalid'>literal</a>"
memory.save_memory({
    "notes": {"ship_day": "Tuesday"},
    "sessions": [
        {"date": "2026-11-20", "summary": "Older discussion"},
        {"date": "2026-11-21", "summary": summary},
    ],
})
app = QApplication([])
window = QWidget()
window.resize(760, 660)
window.show()
owner = MemoryOverlay(window, owner_check=lambda: True)
owner.show()
app.processEvents()

card = owner.findChild(QFrame, "RecentConversationCard")
text = card.findChild(QLabel, "RecentConversationText")
assert text.text() == summary and text.textFormat() is Qt.TextFormat.PlainText
assert "2026-11-21" in [label.text() for label in card.findChildren(QLabel)]
assert "Older discussion" not in [label.text() for label in owner.findChildren(QLabel)]
forget = next(button for button in owner.findChildren(QPushButton) if button.toolTip() == "Forget this")
assert any("Tuesday" in label.text() for label in owner.findChildren(QLabel))

def unavailable():
    raise OSError("session database unavailable")

with patch.object(memory, "load_memory", side_effect=AssertionError("unauthorized read")):
    for check in [None, lambda: False, unavailable]:
        overlay = MemoryOverlay(window, owner_check=check)
        assert overlay.findChild(QFrame, "RecentConversationCard") is None
        assert not any("Tuesday" in label.text() for label in overlay.findChildren(QLabel))
        overlay.close()

assert memory.latest_session_summary(memory.load_memory()) == ("2026-11-21", summary)
changed = QSignalSpy(owner.changed)
forget.click()
assert changed.wait(5000)
QTest.qWait(20)
assert owner.findChild(QFrame, "RecentConversationCard") is None
assert memory.latest_session_summary(memory.load_memory()) is None
window.close()
'''
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
