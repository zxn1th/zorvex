"""Interactive REAL microphone/provider/speaker profile test. No simulated audio.
Owner signs in locally; explicitly provisions a temporary verification profile
with configured Gemini credential. Cleans up its credential and revokes sessions.
"""
import asyncio
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication,QLabel
from core.owner_auth import OwnerAuth
from core.owner_dialog import authenticate_owner
from core.profiles import Profiles
from core.profile_integrations import ProfileIntegrations
from core import gemini
import sounddevice as sd

app=QApplication([])
auth=OwnerAuth()
owner = authenticate_owner(auth, reason="Run the profile voice verification", allow_guest=False)
if not owner: raise SystemExit('Authentication failed or cancelled')
profiles=Profiles(auth)
profile=profiles.create(owner,'Checkpoint 05 voice verification')
token=profiles.delegate(owner,profile,True)
integrations=ProfileIntegrations(profiles)
from memory.config_manager import load_api_keys
config=load_api_keys()
key=config.get('gemini_api_key')
if not key: raise SystemExit('Configured Gemini key missing')
integrations.configure(token,key,'gemini-2.5-flash',gemini.live_model())
key=config=None
window=QLabel('PROFILE VOICE TEST — microphone active for up to 45 seconds.\nSay: Repeat exactly: silver mango.\nClose this window to stop.')
window.setWindowTitle('Zorvex — isolated profile voice verification')
window.resize(600,100); window.show(); app.processEvents()

async def run():
    loop=asyncio.get_running_loop(); queue=asyncio.Queue(maxsize=50)
    counts={'input_bytes':0,'output_bytes':0}
    def enqueue(data):
        if not queue.full(): queue.put_nowait(data)
    def capture(indata,frames,timing,status):
        loop.call_soon_threadsafe(enqueue,bytes(indata))
    with sd.RawInputStream(samplerate=16000,channels=1,dtype='int16',blocksize=1024,callback=capture), sd.RawOutputStream(samplerate=24000,channels=1,dtype='int16') as output:
        class NativeAudio:
            async def receive_bytes(self):
                data=await queue.get(); counts['input_bytes']+=len(data); return data
            async def send_bytes(self,data):
                await asyncio.to_thread(output.write,data); counts['output_bytes']+=len(data)
        task=asyncio.create_task(integrations.voice(token,NativeAudio()))
        print('REAL_MICROPHONE_ACTIVE',flush=True)
        try:
            for _ in range(450):
                app.processEvents()
                if not window.isVisible() or task.done(): break
                await asyncio.sleep(.1)
            if task.done(): await task
        finally:
            task.cancel(); await asyncio.gather(task,return_exceptions=True)
            print('AUDIO_COUNTS',counts,flush=True)
try:
    asyncio.run(run())
finally:
    profiles.disable(owner,profile)
    with auth.connect() as db: db.execute('DELETE FROM profile_gemini_v1 WHERE profile=?',(profile,))
    auth.revoke(owner)
    window.close()
    print('VERIFICATION_PROFILE_DISABLED_CREDENTIAL_REMOVED_SESSIONS_REVOKED',flush=True)
