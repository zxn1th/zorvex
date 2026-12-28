"""Real display -> realtime video -> configured model, with local owner login.

Two changing phrases are rendered full-screen and captured using the production
MSS adapter. They are never sent in text prompts. No microphone, private memory,
tools or camera are opened. The full selected display goes to the provider:
do not switch away from the verification window while it is running.
"""
import asyncio
import json
from pathlib import Path
import re
import secrets
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMessageBox, QLabel
from core.authorization import Authorization
from core.owner_auth import OwnerAuth
from core.owner_dialog import authenticate_owner
from core.profiles import Profiles
from core.live_screen import LiveScreen, send_video


def normalized(value):
    return re.sub(r'[^A-Z0-9]', '', value.upper())


class Display(QObject):
    phrase = pyqtSignal(str)
    finished = pyqtSignal()


async def verify(authority, display, auth, token):
    from google import genai
    from core import gemini
    from memory.config_manager import get_provider_mode
    if get_provider_mode() != 'gemini':
        raise RuntimeError('Select Gemini Live before testing continuous screen sharing')
    model = gemini.live_model()
    client = genai.Client(api_key=gemini.api_key(), http_options={'api_version': 'v1beta'})
    evidence = {'model': model, 'phases': [], 'transport': 'realtime video',
                'source': 'actual full-screen native test display via MSS', 'microphone_opened': False,
                'completed': False}
    config = {'response_modalities': ['AUDIO'], 'output_audio_transcription': {},
              'system_instruction': 'Read the latest incoming screen video. Reply only with the exact verification phrase displayed. Never guess missing text.'}
    try:
        async with client.aio.live.connect(model=model, config=config) as session:
            stream = LiveScreen(authority, lambda frame: send_video(session, frame), supported=True)
            task = asyncio.create_task(stream.run())
            try:
                for index, words in enumerate(('ORANGE RIVER', 'BLUE HARBOR'), 1):
                    phrase = words + ' ' + str(secrets.randbelow(900) + 100)
                    display.phrase.emit(phrase)
                    await asyncio.sleep(2)
                    if index == 1: stream.start(1)
                    before = stream.frames
                    async with asyncio.timeout(12):
                        while stream.frames < before + 3:
                            if not stream.enabled: raise RuntimeError(stream.state)
                            await asyncio.sleep(.1)
                    await session.send_client_content(turns={'role':'user', 'parts':[{'text':
                        'What exact verification phrase is on the screen right now? Reply only with the phrase.'}]}, turn_complete=True)
                    transcript = ''
                    async with asyncio.timeout(35):
                        async for response in session.receive():
                            content = response.server_content
                            if content and content.output_transcription:
                                transcript += content.output_transcription.text or ''
                            if content and content.turn_complete: break
                    matched = normalized(phrase) in normalized(transcript)
                    evidence['phases'].append({'phase':index,'displayed':phrase,'observed':transcript,
                                               'matched':matched,'frames_sent':stream.frames})
                    Path('/tmp/zorvex-live-screen-provider-evidence.json').write_text(json.dumps(evidence, indent=2))
                    print('LIVE_VISUAL_PHASE', index, 'matched=', matched, 'frames_sent=', stream.frames, flush=True)
                    if not matched: raise RuntimeError('Live model did not match the displayed phrase')
                stream.stop()
                count = stream.frames
                await asyncio.sleep(1.5)
                evidence['stop_prevented_further_frames'] = stream.frames == count
                stream.start()
                auth.revoke(token)
                async with asyncio.timeout(3):
                    while stream.enabled: await asyncio.sleep(.1)
                evidence['revocation_stopped_sharing'] = not stream.enabled
                assert evidence['stop_prevented_further_frames']
                assert evidence['revocation_stopped_sharing']
                evidence['verified_at'] = time.time()
                evidence['completed'] = True
                Path('/tmp/zorvex-live-screen-provider-evidence.json').write_text(json.dumps(evidence, indent=2))
                print('LIVE_SCREEN_VERIFIED changing_screen=True stop=True revocation=True', flush=True)
            finally:
                stream.close()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        client.close()


def main():
    app = QApplication([])
    if app.platformName() != 'cocoa': raise RuntimeError('Native macOS display required')
    answer = QMessageBox.question(None, 'Live screen verification',
        'This check shares the first display with your configured Gemini model for about a minute. '
        'A full-screen test window will cover it with two changing phrases. Do not switch to private apps during the test. '
        'No microphone, memory or tools are used. Your existing provider quota applies. Continue?',
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
    if answer != QMessageBox.StandardButton.Yes: return
    auth=OwnerAuth()
    token = authenticate_owner(auth, reason="Run the live screen verification", allow_guest=False)
    if not token: raise SystemExit('AUTHENTICATION_CANCELLED_OR_FAILED')
    authority=Authorization(auth,Profiles(auth)).bind(token)
    signals=Display()
    canvas=QLabel('Preparing live screen verification…')
    canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
    canvas.setStyleSheet('background: #102036; color: white; font-size: 64px; font-weight: bold;')
    canvas.setWindowTitle('Zorvex live screen verification')
    screen=app.screens()[0]
    canvas.setGeometry(screen.geometry())
    canvas.showFullScreen();canvas.raise_();canvas.activateWindow()
    signals.phrase.connect(canvas.setText)
    signals.finished.connect(app.quit)
    result={'success':False}
    def worker():
        try:
            asyncio.run(verify(authority,signals,auth,token))
            result['success']=True
        except Exception as exc:
            print('LIVE_SCREEN_FAILED', type(exc).__name__, flush=True)
        finally:
            auth.revoke(token)
            signals.finished.emit()
    thread=threading.Thread(target=worker,daemon=True)
    thread.start()
    try: app.exec()
    finally: auth.revoke(token)
    thread.join(timeout=5)
    if not result['success']: raise SystemExit(1)


if __name__=='__main__': main()
