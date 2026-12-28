"""Read-only workspace overview; expensive reads stay off Qt's UI thread."""
import json
import shutil
import sqlite3
import threading
from pathlib import Path
from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QScrollArea, QFrame
from core.interface_motion import MotionPanel, MotionButton, visible


def snapshot():
    from memory.history import DB_PATH
    from memory.memory_manager import latest_session_summary, load_memory
    from core.editor_bridge import executable, jobs
    state = {'projects': [], 'jobs': [], 'last_chat': '', 'vscode': bool(executable())}
    if DB_PATH.exists():
        with sqlite3.connect(f'file:{DB_PATH}?mode=ro', uri=True, timeout=.3) as db:
            db.row_factory = sqlite3.Row
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'projects' in tables:
                state['projects'] = [dict(row) for row in db.execute("SELECT name,status,plan FROM projects WHERE status NOT IN ('archived','completed') ORDER BY name LIMIT 5")]
            if 'project_jobs' in tables:
                from actions.project_runner import _PROCESSES, _LOCK
                rows = [dict(row) for row in db.execute('SELECT * FROM project_jobs ORDER BY rowid DESC LIMIT 5')]
                with _LOCK:
                    for row in rows:
                        if row['status'] in ('queued','running') and row['id'] not in _PROCESSES:
                            row['status'] = 'interrupted'
                        row['target'] = 'background'
                state['jobs'] = rows
    try:
        state['jobs'] = jobs()[:3] + state['jobs']
    except Exception:
        pass
    latest = latest_session_summary(load_memory())
    if latest is not None:
        state['last_chat'] = latest[1]
    disk = shutil.disk_usage(Path.home())
    state['disk_free_gb'] = round(disk.free / 1024**3)
    return state


class WorkspaceOverview(QScrollArea):
    updated = pyqtSignal(object)
    detail_requested = pyqtSignal(str, str)
    draft_requested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        available = {family.casefold(): family for family in QFontDatabase.families()}
        self._mono_font = next((available[name.casefold()] for name in (
            'Menlo', 'SF Mono', 'Monaco', 'Fira Code', 'JetBrains Mono',
            'Cascadia Code', 'Consolas', 'DejaVu Sans Mono',
            'Liberation Mono', 'Courier New') if name.casefold() in available), 'Courier New')
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet('QScrollArea { background: transparent; border: none; } QScrollBar:vertical { width: 4px; background: #000000; } QScrollBar::handle:vertical { background: #5a5a5a; }')
        self.body = QWidget()
        self.layout = QVBoxLayout(self.body)
        self.layout.setContentsMargins(6, 14, 6, 10)
        self.layout.setSpacing(14)
        self.setWidget(self.body)
        self.updated.connect(self.render)
        self._busy = False
        self._previous = None
        self._workspace_window = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.setInterval(5000)

    def _sync_refresh_timer(self):
        if not visible(self):
            self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._workspace_window:
            if self._workspace_window is not None and self._workspace_window is not self:
                self._workspace_window.removeEventFilter(self)
            self._workspace_window = window
            if window is not self:
                window.installEventFilter(self)
        self._sync_refresh_timer()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isWindow():
            self._sync_refresh_timer()

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.WindowStateChange
                and watched is getattr(self, "_workspace_window", None)):
            self._sync_refresh_timer()
        return super().eventFilter(watched, event)

    def refresh(self):
        if self._busy or not visible(self):
            return
        self._busy = True
        def read():
            try:
                data = snapshot()
            except Exception:
                data = {'error': 'Workspace information is temporarily unavailable.'}
            try:
                self.updated.emit(data)
            except RuntimeError:
                pass
        threading.Thread(target=read, daemon=True, name='workspace-overview').start()

    def label(self, text, size=10, color='#b4b4b4', bold=False):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setFont(QFont(self._mono_font, size, QFont.Weight.DemiBold if bold else QFont.Weight.Normal))
        label.setStyleSheet(f'color: {color}; background: transparent; border: none;')
        return label

    def card(self, title, body, eyebrow='', callback=None):
        card = MotionPanel(animate=False)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        if eyebrow:
            layout.addWidget(self.label(eyebrow.upper(), 8, '#888888', True))
        layout.addWidget(self.label(title, 12, '#ffffff', True))
        layout.addWidget(self.label(body, 9, '#aaaaaa'))
        if callback:
            button = MotionButton('Open')
            button.setAccessibleName(f'Open {title}')
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet("""
                QPushButton { color: #ededed; text-align: left; border: 1px solid #414141;
                    padding: 7px 9px; background: #171717; border-radius: 6px; }
                QPushButton:hover { background: #242424; border-color: #747474; }
                QPushButton:focus { border-color: #c6c6c6; }
            """)
            button.clicked.connect(callback)
            layout.addWidget(button)
        self.layout.addWidget(card)

    def render(self, state):
        self._busy = False
        if state == self._previous:
            return
        self._previous = state
        scroll = self.verticalScrollBar()
        position = scroll.value()
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if 'error' in state:
            self.card('Unable to refresh', state['error'])
            self.layout.addStretch()
            return
        projects, jobs = state['projects'], state['jobs']
        running = sum(job['status'] in ('running', 'queued') for job in jobs)
        self.card('Workspace', f"{len(projects)} active projects  ·  {running} recent live jobs\n{state['disk_free_gb']} GB storage available")
        self.card('Last conversation', state['last_chat'] or 'Your next saved conversation will appear here.', callback=lambda: self.draft_requested.emit('Use our saved conversation to help me continue our last task.'))
        self.layout.addWidget(self.label('Active projects', 9, '#bebebe', True))
        if not projects:
            self.card('No active projects', 'Create a project with Zorvex to keep its plan and progress here.')
        for project in projects:
            self.card(project['name'], project['plan'][:110], project['status'].upper(),
                      lambda checked=False, item=project: self.detail_requested.emit('PROJECT · '+item['name'], item['plan']))
        self.layout.addWidget(self.label('Recent jobs', 9, '#bebebe', True))
        if not jobs:
            self.card('No recent jobs', 'Builds, tests and terminal jobs appear here.')
        for job in jobs[:4]:
            argv = job.get('argv', [])
            if isinstance(argv, str):
                try: argv = json.loads(argv)
                except Exception: argv = [argv]
            command = ' '.join(argv or [])
            label = command[:70] or 'Command job'
            self.card(label, job.get('target', 'background')+' · '+str(job.get('exit_code', 'pending')),
                      job['status'].upper(), lambda checked=False, item=job: self.detail_requested.emit('EXECUTION · '+item['status'], json.dumps(item, indent=2, ensure_ascii=False)))
        self.card('Developer tools', 'VS Code detected' if state['vscode'] else 'VS Code launcher not found', 'LOCAL INTEGRATIONS',
                  lambda: self.draft_requested.emit('Check developer_workspace capabilities and show me which editor and terminal tools are available.'))
        self.layout.addStretch()
        self.layout.activate()
        scroll.setValue(position)
