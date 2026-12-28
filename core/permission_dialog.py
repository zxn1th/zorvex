"""Native, nonblocking permission controls for the desktop assistant."""
from __future__ import annotations

import threading
import platform
from queue import Empty, SimpleQueue

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core import macos_permissions as permissions


class PermissionDialog(QDialog):
    ROWS = (
        ('accessibility', 'Accessibility', 'Click, type and control other applications.'),
        ('screen_recording', 'Screen recording', 'Read the screen when you request screen tools.'),
        ('microphone', 'Microphone', 'Listen to your voice commands.'),
        ('camera', 'Camera', 'Use the camera when you request sharing.'),
        ('automation_music', 'Music automation', 'Allow Zorvex to control Apple Music.'),
        ('automation_messages', 'Messages automation', 'Allow Zorvex to send through Messages when you confirm a text.'),
        ('files', 'Files & folders', 'macOS asks when a command first accesses a protected folder.'),
    )
    LABELS = {
        'authorized': 'ALLOWED', 'not_granted': 'NOT ALLOWED',
        'not_determined': 'NOT REQUESTED', 'denied': 'DENIED',
        'restricted': 'RESTRICTED', 'pending': 'PROMPT OPEN',
        'unknown': 'UNAVAILABLE', 'per_app': 'PER APP',
        'on_request': 'OS CONTROLLED', 'unsupported': 'UNSUPPORTED',
        'app_closed': 'APP CLOSED', 'launcher_required': 'FINDER ONLY',
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._is_windows = platform.system() == 'Windows'
        self.setWindowTitle('Zorvex · Windows access' if self._is_windows else 'Zorvex · macOS permissions')
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(650, 610)
        self.setMinimumWidth(540)
        self.setFont(QFont('Menlo', 9))
        self.setStyleSheet('''
            QDialog { background: #050505; color: #dedede; }
            QLabel { color: #b4b4b4; background: transparent; }
            QPushButton { background: #101010; color: #e8e8e8; border: 1px solid #454545; padding: 7px 10px; }
            QPushButton:hover, QPushButton:focus { background: #202020; border-color: #eeeeee; }
            QPushButton:disabled { color: #656565; border-color: #272727; }
        ''')
        self._busy = False
        self._results = SimpleQueue()
        self._requested = set()
        self._states = {}
        self._statuses, self._buttons = {}, {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel('WINDOWS / ACCESS' if self._is_windows else 'MACOS / PERMISSIONS')
        title.setStyleSheet('color: #ffffff; font-size: 16px; font-weight: 600;')
        layout.addWidget(title)
        intro = QLabel(
            'Review native desktop dependencies and Windows privacy settings.' if self._is_windows
            else 'Choose the access your commands need in macOS System Settings.'
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        rows = (
            ('accessibility', 'UI Automation', 'Inspect and operate controls exposed by Windows accessibility APIs.'),
            ('screen_recording', 'Screen capture', 'Capture displays through the installed Windows capture adapter.'),
            ('microphone', 'Microphone', 'Windows privacy controls apply when an audio device is opened.'),
        ) if self._is_windows else self.ROWS
        for key, caption, detail in rows:
            row = QWidget()
            row.setStyleSheet('QWidget { background: #080808; }')
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 9, 10, 9)
            copy = QVBoxLayout()
            copy.setSpacing(4)
            heading = QLabel(caption)
            heading.setStyleSheet('color: #eeeeee; font-weight: 600;')
            description = QLabel(detail)
            description.setWordWrap(True)
            description.setStyleSheet('color: #858585; font-size: 10px;')
            copy.addWidget(heading)
            copy.addWidget(description)
            line.addLayout(copy, 1)
            status = QLabel('CHECKING')
            status.setFixedWidth(94)
            status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            status.setStyleSheet('font-size: 9px;')
            button = QPushButton('Open settings' if self._is_windows and key == 'microphone' else 'Refresh status'
                                 if self._is_windows else 'Request access')
            button.setFixedWidth(145)
            button.setEnabled(False)
            button.clicked.connect(lambda _checked=False, permission=key: self._act(permission))
            line.addWidget(status)
            line.addWidget(button)
            layout.addWidget(row)
            self._statuses[key] = status
            self._buttons[key] = button
        self._bundle = None if self._is_windows else permissions.native_host_bundle()
        if self._is_windows:
            notice = ('Windows does not use macOS-style Accessibility or Screen Recording grants. '
                      'Desktop automation requires an unlocked interactive session; secure desktops '
                      'and elevated apps remain protected by Windows.')
        elif self._bundle:
            notice = f'Allow {self._bundle} in Privacy & Security. Quit and reopen Zorvex after changing access.'
        else:
            notice = 'Open Zorvex.app from Finder to grant Accessibility and Screen Recording to Zorvex.'
        self._notice = QLabel(notice)
        self._notice.setWordWrap(True)
        self._notice.setStyleSheet('color: #999999; font-size: 10px;')
        layout.addWidget(self._notice)
        footer = QHBoxLayout()
        self._refresh = QPushButton('Refresh status')
        self._refresh.clicked.connect(self.refresh)
        footer.addWidget(self._refresh)
        footer.addStretch()
        close = QPushButton('Done')
        close.clicked.connect(self.close)
        footer.addWidget(close)
        layout.addLayout(footer)
        self._result_timer = QTimer(self)
        self._result_timer.setInterval(30)
        self._result_timer.timeout.connect(self._take_result)
        self._poll = QTimer(self)
        self._poll.setInterval(2000)
        self._poll.timeout.connect(self.refresh)
        self._poll.start()
        self.refresh()

    def _work(self, action, key=None):
        if self._busy:
            return
        self._busy = True
        self._refresh.setEnabled(False)
        for button in self._buttons.values():
            button.setEnabled(False)
        # The worker owns only a Python queue. Closing the dialog can destroy
        # every Qt object while macOS is still answering a request.
        results = self._results
        def run():
            try:
                if self._is_windows:
                    if action == 'status':
                        from core.native_desktop import permissions as read_permissions
                        observed = read_permissions()
                        result = {'states': {
                            'accessibility': 'authorized' if observed.get('accessibility') else 'unknown',
                            'screen_recording': 'authorized' if observed.get('screen_recording') else 'unknown',
                            'microphone': 'on_request',
                        }}
                    else:
                        result = {'request': {
                            'state': 'on_request' if key == 'microphone' else 'unsupported',
                            'message': ('Windows opens its microphone privacy settings. The OS still controls access.'
                                        if key == 'microphone' else
                                        'This capability is provided by the installed Windows adapter; no OS grant is available.'),
                            'open_settings': key == 'microphone',
                            'url': 'ms-settings:privacy-microphone' if key == 'microphone' else '',
                        }, 'key': key}
                else:
                    result = {'states': permissions.permission_status()} if action == 'status' else {
                        'request': permissions.request_permission(key), 'key': key}
            except Exception:
                result = {'error': 'Could not check Windows access.' if self._is_windows else
                          'Could not check access. Open System Settings → Privacy & Security.'}
            results.put(result)
        threading.Thread(target=run, daemon=True, name='macos-permissions').start()
        self._result_timer.start()

    def _take_result(self):
        try:
            result = self._results.get_nowait()
        except Empty:
            return
        self._result_timer.stop()
        self._apply_result(result)

    def refresh(self):
        self._work('status')

    def _act(self, key):
        if self._is_windows:
            if key == 'microphone':
                self._open_settings('ms-settings:privacy-microphone')
            else:
                self.refresh()
            return
        state = self._states.get(key, 'unknown')
        if key in permissions.DESKTOP_PANES and self._bundle is None and state != 'authorized':
            self._notice.setText(permissions.desktop_permission_guidance(key))
        elif key in permissions.AUTOMATION_TARGETS and state not in ('authorized', 'denied'):
            self._work('request', key)
        elif key in self._requested or state in ('authorized', 'denied', 'restricted', 'unknown', 'per_app', 'on_request'):
            if key in permissions.DESKTOP_PANES and state != 'authorized':
                self._notice.setText(permissions.desktop_permission_guidance(key))
            self._open_settings(permissions.settings_url(key))
        else:
            self._requested.add(key)
            self._work('request', key)

    def _open_settings(self, url):
        if not QDesktopServices.openUrl(QUrl(url)):
            self._notice.setText(
                'Open Windows Settings → Privacy → Microphone to review this permission.'
                if self._is_windows else
                'Open System Settings → Privacy & Security to review this permission.'
            )

    def _apply_result(self, result):
        self._busy = False
        self._refresh.setEnabled(True)
        if 'states' in result:
            self._states.update(result['states'])
        if 'request' in result:
            reply = result['request']
            self._states[result['key']] = reply['state']
            self._notice.setText(reply['message'])
            if reply['open_settings']:
                self._open_settings(reply['url'])
        if 'error' in result:
            self._notice.setText(result['error'])
        for key, status in self._statuses.items():
            state = self._states.get(key, 'unknown')
            status.setText(self.LABELS.get(state, 'UNAVAILABLE'))
            button = self._buttons[key]
            button.setEnabled(state not in ('pending', 'unsupported'))
            settings = key in self._requested or state in ('authorized', 'denied', 'restricted', 'unknown', 'per_app', 'on_request')
            if key in permissions.DESKTOP_PANES and self._bundle is None and state != 'authorized':
                button.setText('Show instructions')
            elif key in permissions.AUTOMATION_TARGETS and state not in ('authorized', 'denied'):
                button.setText('Show instructions' if state == 'launcher_required' else 'Request access')
            else:
                button.setText('Open settings' if settings else 'Request access')

    def closeEvent(self, event):
        self._poll.stop()
        self._result_timer.stop()
        super().closeEvent(event)
