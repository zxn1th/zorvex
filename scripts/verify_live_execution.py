"""Local owner login -> actual configured planner -> harmless OS tool -> evidence.
No account contents, messages, files or legacy tools are exposed to the planner.
"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication
from core.owner_auth import OwnerAuth
from core.owner_dialog import authenticate_owner
from core.profiles import Profiles
from core.intelligence.runtime import Runtime
from core.intelligence.tools import Tools,Tool
import platform

app=QApplication([]);auth=OwnerAuth()
token = authenticate_owner(auth, reason="Run the Zorvex task execution verification", allow_guest=False)
if not token:raise SystemExit('AUTHENTICATION_CANCELLED_OR_FAILED')
try:
    async def observe(inputs,authority):
        authority.check(admin=True)
        return {'system':platform.system(),'machine':platform.machine()}
    tools=Tools();tools.add(Tool('runtime_system_info','Observe the actual OS and CPU architecture.',
                                 {'type':'object','properties':{}},observe,approval=False,
                                 verify=lambda i,r:r=={'system':platform.system(),'machine':platform.machine()}))
    runtime=Runtime(auth,Profiles(auth),tools)
    task=runtime.create(token,'Use runtime_system_info exactly once to report the operating system and CPU architecture. No other steps are necessary.')
    async def run():
        for _ in range(12):
            if runtime.get(token,task['id'])['state']!='queued':break
            await runtime.tick(task['id'])
    asyncio.run(run());result=runtime.get(token,task['id'])
    print('LIVE_EXECUTION_RESULT',result['state'],'observed_steps=',sum(e['event']=='verified' for e in result['history']),flush=True)
    if result['state']!='steps_verified':raise SystemExit(1)
finally:auth.revoke(token)
