"""Real Qt hidden-HUD checks in a process isolated from the user's settings."""
import os
from pathlib import Path
import subprocess
import sys


def test_center_particle_orb_moves_and_pauses_when_hidden_or_minimized():
    script = r'''
from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout
from PyQt6.QtTest import QSignalSpy, QTest
import ui
app=QApplication([])
ui.reduce_motion = lambda: False
window=QWidget(); layout=QVBoxLayout(window)
hud=ui.HudCanvas(parent=window);layout.addWidget(hud)
window.resize(520, 520)
def orb_frame():
    return hud.grab().toImage().copy(40, 40, 410, 380)
assert not hud._tmr.isActive()
window.show();QTest.qWait(100)
assert hud._tmr.isActive()
assert hud._tmr.interval() == 33
before = orb_frame()
QTest.qWait(340)
assert orb_frame() != before
assert before.pixelColor(0, 0).lightness() < 20
hud.speaking = True
hud._step()
assert hud._tmr.interval() == 22
hud._minimal_mode = False
hud._step()
assert hud._tmr.interval() == 25
hud.speaking = False
hud._step()
assert hud._tmr.interval() == 33
window.hide();QTest.qWait(100)
phase = hud._voice_motion.phase
assert not hud._tmr.isActive()
QTest.qWait(100);assert hud._voice_motion.phase == phase
ticks = QSignalSpy(hud._tmr.timeout)
window.show()
assert len(ticks) or ticks.wait(1000)
assert hud._tmr.isActive() and hud._voice_motion.phase > phase
window.showMinimized();QTest.qWait(100)
assert not hud._tmr.isActive()
ticks = QSignalSpy(hud._tmr.timeout)
window.showNormal()
assert len(ticks) or ticks.wait(1000)
assert hud._tmr.isActive()
window.close()
print('hidden/minimized HUD paused and animation restored')
'''
    result = subprocess.run([sys.executable, "-c", script],
                            cwd=Path(__file__).resolve().parents[1],
                            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "animation restored" in result.stdout


def test_system_projection_uses_live_samples_and_stops_when_hidden():
    script = r'''
from time import monotonic
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QTabWidget, QVBoxLayout, QWidget
import core.telemetry_view as telemetry

app = QApplication([])
telemetry._reduce_motion = lambda: False
tabs = QTabWidget()
tabs.resize(240, 330)
bank = telemetry.TelemetryBank()
layout = QVBoxLayout(bank)
chart = telemetry.TelemetryChart("Processor", 1, "%", 100)
dial = telemetry.ResourceDial()
layout.addWidget(chart)
layout.addWidget(dial)
bank.watch(dial)
stamp = monotonic()
chart.set_samples([(stamp - 121, 18, 61, .1), (stamp - 2, 52, 65, .4), (stamp, 0, 66, .2)])
assert chart.accessibleDescription() == "0%"
assert [value for _, value in chart._reading_at(stamp)[0]] == [52, 0]
assert chart._reading_at(stamp + 8)[2] is None

tabs.addTab(bank, "System")
tabs.addTab(QWidget(), "Workspace")
tabs.show()
QTest.qWait(750)
assert dial.phase > 0
before = dial.grab().toImage()
QTest.qWait(260)
assert dial.grab().toImage() != before
tabs.setCurrentIndex(1)
QTest.qWait(100)
assert not bank._clock.isActive()
paused = dial.phase
tabs.setCurrentIndex(0)
QTest.qWait(260)
assert bank._clock.isActive() and dial.phase > paused
tabs.showMinimized()
QTest.qWait(100)
assert not bank._clock.isActive()
tabs.showNormal()
QTest.qWait(100)
assert bank._clock.isActive()

tabs.hide()
telemetry._reduce_motion = lambda: True
tabs.show()
QTest.qWait(100)
assert not bank._clock.isActive()
tabs.close()
'''
    result = subprocess.run([sys.executable, "-c", script],
                            cwd=Path(__file__).resolve().parents[1],
                            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_dashboard_loads_video_on_demand_and_only_samples_visible_system_tab():
    script = r'''
import sys
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
import ui
from memory import config_manager

app = QApplication([])
ui.reduce_motion = lambda: False
config_manager.load_api_keys = lambda: {"providers": {"mode": "pipeline", "pipeline": {"llm": "offline"}}}
ui.MainWindow._warm_wake_state = lambda self: None
ui.MainWindow._check_autostart = lambda self: False
window = ui.MainWindow()
assert "PyQt6.QtMultimedia" not in sys.modules
assert window._video_player is None and window._video_sound is None
assert window._metrics._worker is None
window.show()
app.processEvents()
assert not window._clock_tmr.isActive() and not window._metric_tmr.isActive()
assert window._left_reveal.isHidden() and window._right_reveal.isHidden()
assert window._panels_button.isVisible() and window._panels_button.text() == "Show panels"
QTest.mouseClick(window.hud, Qt.MouseButton.LeftButton, pos=QPoint(18, 18))
assert not window._chrome_visible
window._request_state("SPEAKING")
window._request_state("PROCESSING")
assert window._right_reveal.isHidden()
stops = []
window.on_live_screen = lambda *args, **kw: stops.append((args, kw))
window._update_live_screen({"enabled": True, "supported": True, "recording": True,
                            "connection_id": "work", "state": "sharing"})
assert window._right_reveal.isHidden() and window._screen_stop_button.isVisible()
window._screen_stop_button.click()
assert stops == [((False,), {"connection_id": "work"})]
QTest.mouseClick(window._panels_button, Qt.MouseButton.LeftButton)
assert window._panels_button.text() == "Hide panels"
assert window._screen_stop_button.isHidden()
window._chrome_animation.pause()
window._chrome_animation.setCurrentTime(window._chrome_animation.duration() // 4)
assert 0 < window._chrome_progress < 1
assert window._right_panel.width() > window._right_reveal.width()
QTest.keyClick(window._panels_button, Qt.Key.Key_F2)
window._chrome_animation.setCurrentTime(window._chrome_animation.duration())
assert window._chrome_progress == 0 and window._right_reveal.isHidden()
assert window._panels_button.text() == "Show panels"
assert window._screen_stop_button.isVisible()

ui.reduce_motion = lambda: True
QTest.mouseClick(window._panels_button, Qt.MouseButton.LeftButton)
assert window._chrome_progress == 1 and window._right_panel.isVisible()
QTest.mouseClick(window.hud, Qt.MouseButton.LeftButton, pos=QPoint(18, 18))
assert window._right_panel.isVisible()
window._update_live_screen({"enabled": False, "supported": True, "state": "off"})
window._request_state("LISTENING")
assert window._right_panel.isVisible()
assert window._right_reveal.geometry().right() < window.width()
assert window._header_reveal.geometry().bottom() < window.hud.mapTo(window, window.hud.rect().topLeft()).y()
assert window._clock_tmr.isActive() and window._metric_tmr.isActive()
assert window._metrics._worker is not None
window._left_tabs.setCurrentIndex(0)
assert not window._metric_tmr.isActive()
window._left_tabs.setCurrentWidget(window._telemetry_scroll)
assert window._metric_tmr.isActive()
window.showMinimized()
assert not window._clock_tmr.isActive() and not window._metric_tmr.isActive()
window.showNormal()
assert window._clock_tmr.isActive() and window._metric_tmr.isActive()
window.hide()
assert not window._clock_tmr.isActive() and not window._metric_tmr.isActive()

window._prepare_video(False)
assert window._video_player is not None and window._video_sound is None
window._video_on = True
window._set_video_muted(False)
assert window._muted and window._video_auto_muted
window._on_video_close()
assert not window._muted and not window._video_on
window._prepare_video(True)
assert window._video_sound is not None
window._video_split = True
window._video_on = True
window._set_video_muted(False)
assert window._muted and window._video_audio.isMuted() and not window._video_sound_out.isMuted()
window._on_video_close()
assert not window._muted
window.close()
'''
    result = subprocess.run([sys.executable, "-c", script],
                            cwd=Path(__file__).resolve().parents[1],
                            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
