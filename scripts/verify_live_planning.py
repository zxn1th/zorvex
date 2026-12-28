"""Actual configured-provider planning; local authentication, no tool execution."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication
from core.owner_auth import OwnerAuth
from core.owner_dialog import authenticate_owner
from core.profiles import Profiles
from core.authorization import Authorization
from core.intelligence import Intelligence
app=QApplication([]); auth=OwnerAuth()
token = authenticate_owner(auth, reason="Run the live planning verification", allow_guest=False)
if not token: raise SystemExit('AUTHENTICATION_CANCELLED_OR_FAILED')
try:
    result=Intelligence().plan(Authorization(auth,Profiles(auth)).bind(token),
        'Plan how to compare two supplied text documents for differences. Do not execute anything.',timeout=30)
    print('LIVE_PLAN_VALIDATED', 'steps=',len(result['plan']['steps']), 'completed=',result['completed'],flush=True)
finally: auth.revoke(token)
