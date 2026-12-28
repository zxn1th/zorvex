"""Visible local controls for the independent screen-only recording service."""
import threading


def show_screen_recording(parent=None):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import QDialog, QVBoxLayout, QLabel, QCheckBox, QSpinBox, QPushButton
    from core.screen_recording import ScreenRecording, recording_permission_guidance
    manager = ScreenRecording()
    dialog = QDialog(parent)
    dialog.setWindowTitle('Zorvex — Continuous screen history')
    layout = QVBoxLayout(dialog)
    explanation = QLabel(
        'Screen-only history while this Mac is awake and you are logged in. Starts again at login.\n'
        'Continues when Zorvex or this window closes, and after the Zorvex session expires.\n'
        'No microphone, system audio, camera, clipboard history or typed-key history.\n'
        'Local screenshots can contain private information. Window exclusions are best-effort.\n'
        'Screenpipe stores this history locally without Zorvex vault encryption; protect this Mac and its disk.\n'
        'Other software on your Mac account can access this history. Other Zorvex profiles cannot query it.\n'
        'Owner recovery/factor changes, Stop, storage limits or capture failures stop the recorder.')
    explanation.setWordWrap(True)
    layout.addWidget(explanation)
    try:
        permission_detail = recording_permission_guidance()
    except RuntimeError as exc:
        permission_detail = str(exc)
    permission_hint = QLabel(permission_detail)
    permission_hint.setWordWrap(True)
    permission_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    layout.addWidget(permission_hint)
    layout.addWidget(QLabel('Delete this recorder’s history after this many days:'))
    days = QSpinBox(); days.setRange(1, 30); days.setValue(7); layout.addWidget(days)
    layout.addWidget(QLabel('Stop at this storage limit (GiB); also stops below 2 GiB free:'))
    budget = QSpinBox(); budget.setRange(1, 100); budget.setValue(10); layout.addWidget(budget)
    consent = QCheckBox('Allow persistent screen recording and automatic deletion after the selected retention period')
    layout.addWidget(consent)
    start = QPushButton('Authenticate and enable screen recording')
    stop = QPushButton('STOP SCREEN RECORDING + DISABLE LOGIN START')
    status = QLabel(); status.setWordWrap(True)
    result = QLabel(); result.setWordWrap(True)
    for widget in (start, stop, status, result): layout.addWidget(widget)
    work = {'busy': False, 'message': ''}

    def begin():
        if work['busy'] or not consent.isChecked(): return
        from core.owner_auth import OwnerAuth
        from core.owner_dialog import authenticate_owner

        auth = OwnerAuth()
        token = authenticate_owner(auth, dialog, reason='Enable continuous screen recording', allow_guest=False)
        if not token:
            return
        retention, maximum = days.value(), budget.value()
        work.update(busy=True, message='Authenticating and starting…')

        def enable():
            try:
                manager.enable(token, retention_days=retention, max_gib=maximum)
                work['message'] = 'Service installed. Waiting for fresh screen frames; macOS may require Screen Recording permission.'
            except Exception as exc:
                work['message'] = str(exc)
            finally:
                try:
                    auth.revoke(token)
                finally:
                    work['busy'] = False
        threading.Thread(target=enable, daemon=True).start()

    def halt():
        try:
            manager.stop()
            work['message'] = 'Stop requested. Waiting for recorder shutdown; saved history is retained.'
        except Exception as exc:
            work['message'] = str(exc)

    def refresh():
        observed = manager.status()
        status.setText('Screen recorder: ' + observed['state'].replace('_', ' ') +
                       '\n' + str(observed.get('detail', '')) +
                       '\nLast frame: ' + str(observed.get('last_frame') or 'not verified') +
                       '\nStorage: ' + str(round(observed.get('storage_bytes', 0) / 1024**3, 2)) + ' GiB')
        result.setText(work['message'])
        start.setEnabled(consent.isChecked() and not work['busy'] and not observed.get('enabled'))
        stop.setEnabled(not work['busy'])
        for widget in (days, budget, consent): widget.setEnabled(not work['busy'] and not observed.get('enabled'))
    start.clicked.connect(begin); stop.clicked.connect(halt)
    timer = QTimer(dialog); timer.timeout.connect(refresh); timer.start(1000)
    dialog._recorder_timer = timer
    refresh()
    dialog.resize(650, 440)
    dialog.show()
    return dialog


def main():
    import sys
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    dialog = show_screen_recording()
    app.exec()


if __name__ == '__main__':
    main()
