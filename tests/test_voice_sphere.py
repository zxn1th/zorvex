"""Two-channel voice animation, timing and hidden-widget resource checks."""
import os
from pathlib import Path
import subprocess
import sys


def run_qt(script):
    result = subprocess.run([sys.executable, '-c', script],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_envelope_is_time_based_bounded_and_capture_gated():
    run_qt('''
import time, threading
from PyQt6.QtWidgets import QApplication
from core.voice_sphere import VoiceMotion, VoiceSignal
app=QApplication([])
signal = VoiceSignal()
signal.set_capture(True)
signal.set_microphone(.8)
signal.set_playback(.6, 20., .02, 0)
now = time.monotonic()
assert signal.levels(now, 19.99) == (.8, 0.)
assert signal.levels(now, 20.01) == (.8, .6)
assert signal.levels(now + .18, 20.03) == (0., 0.)
a, b = VoiceMotion(), VoiceMotion()
for i in range(6): a.advance(1/60, (.8, .6))
for i in range(3): b.advance(1/30, (.8, .6))
assert abs(a.microphone-b.microphone) < 1e-8
assert abs(a.playback-b.playback) < 1e-8
assert .5 < a.microphone < .8 and .4 < a.playback < .6
for i in range(120): a.advance(1/60, (0., 0.))
assert a.microphone == a.playback == 0.
signal.set_capture(False)
signal.set_microphone(1)
assert signal.levels(time.monotonic(), 20.01) == (0., .6)
signal.reset_playback(1)
signal.set_playback(.6, 20., .02, 0)
assert signal.levels(time.monotonic(), 20.01) == (0., 0.)
signal.set_capture(True)
def feed():
    for index in range(5000):
        signal.set_microphone(.6)
        signal.set_playback(.9, float(index), .02, 1)
t=threading.Thread(target=feed);t.start();t.join()
for invalid in [float('nan'),float('inf'),'invalid',None]: signal.set_microphone(invalid)
assert signal.levels(time.monotonic(), 4999.01) == (.6, .9)
assert len(signal._output[1]) == 64
''')


def test_hidden_minimized_sphere_pauses_and_resumes_without_jump():
    run_qt('''
from PyQt6.QtWidgets import QApplication,QWidget,QVBoxLayout
from PyQt6.QtTest import QTest
from PyQt6.QtTest import QSignalSpy
from core.voice_sphere import VoiceSphere
app=QApplication([])
w=QWidget();layout=QVBoxLayout(w);s=VoiceSphere();layout.addWidget(s)
assert not s._timer.isActive()
w.show();QTest.qWait(100)
assert s._timer.isActive() and s._orb._image is not None
w.hide();QTest.qWait(50)
phase=s._motion.phase
assert not s._timer.isActive() and s._orb._image is None
QTest.qWait(100);assert s._motion.phase==phase
resume_tick = QSignalSpy(s._timer.timeout)
w.show()
assert resume_tick.wait(500)
assert s._timer.isActive() and s._motion.phase-phase<.1
w.showMinimized();QTest.qWait(100)
assert not s._timer.isActive() and s._orb._image is None
w.showNormal();QTest.qWait(100)
assert s._timer.isActive()
w.close()
''')


def test_matrix_renders_a_black_field_and_animates_the_particle_globe():
    run_qt('''
from PyQt6.QtWidgets import QApplication
from core.voice_sphere import VoiceSphere
app = QApplication([])
sphere = VoiceSphere()
sphere.resize(248, 256)
before = sphere.grab().toImage()
assert before.pixelColor(8, 8).value() == 0
assert max(before.pixelColor(x, y).value() for x in range(15, 48)
           for y in range(100, 129)) > 195
sphere._motion.advance(.04, (.1, .8))
after = sphere.grab().toImage()
assert after.copy(0, 0, 248, 226) != before.copy(0, 0, 248, 226)
''')


def test_center_orb_shows_state_and_keeps_a_still_pose_with_reduced_motion():
    run_qt('''
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication
from core.particle_orb import ParticleOrb

app = QApplication([])
orb = ParticleOrb()

def frame(state, phase=0., microphone=0., playback=0., reduced=False, muted=False):
    image = QImage(280, 280, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0xff050505)
    with QPainter(image) as painter:
        orb.paint(painter, 140, 140, 120, phase, microphone, playback,
                  state=state, muted=muted, reduced_motion=reduced)
    return image

assert frame("LISTENING").copy(105, 106, 70, 57) != frame("SLEEPING").copy(105, 106, 70, 57)
assert frame("LISTENING").copy(145, 106, 30, 30) != frame("LISTENING", 9.8 / 3).copy(145, 106, 30, 30)
assert frame("SPEAKING", playback=.1).copy(112, 140, 56, 44) != frame("SPEAKING", playback=.8).copy(112, 140, 56, 44)
assert frame("THINKING", reduced=True) == frame("THINKING", phase=2.5, microphone=.7, reduced=True)
assert frame("THINKING", reduced=True) != frame("LISTENING", reduced=True)
assert frame("THINKING", reduced=True) != frame("PROCESSING", reduced=True)
assert frame("SLEEPING", reduced=True) != frame("OFFLINE", reduced=True)
assert frame("LISTENING", microphone=.9) != frame("LISTENING")
assert frame("LISTENING", microphone=.9, muted=True) == frame("LISTENING", muted=True)
''')


def test_both_hud_views_show_speaker_audio_when_the_mic_is_muted():
    run_qt('''
import time
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget, QHBoxLayout
import ui
app = QApplication([])
window = QWidget()
layout = QHBoxLayout(window)
hud = ui.HudCanvas(parent=window)
sphere = ui.VoiceSphere(signal=hud.voice_signal)
layout.addWidget(hud)
layout.addWidget(sphere)
window.hud, window._voice_sphere = hud, sphere
window._capture_muted = window._muted = False
facade=ui.ZorvexUI.__new__(ui.ZorvexUI)
facade._win = window
window.show()
app.processEvents()
sphere.set_capture_state('active')
facade.set_microphone_level(.7)
facade.set_playback_level(.9, time.time(), .5, 0)
QTest.qWait(70)
for motion in (hud._voice_motion, sphere._motion):
    assert motion.microphone > .2 and motion.playback > .2
    assert motion.playback > motion.microphone
window._capture_muted = window._muted = True
hud.muted = True
sphere.set_capture_state('active', True)
facade.set_microphone_level(1)
QTest.qWait(45)
for motion in (hud._voice_motion, sphere._motion):
    assert motion.microphone == 0 and motion.playback > .2
assert not hud.grab().isNull() and not sphere.grab().isNull()
window.close()
''')
