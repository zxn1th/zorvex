"""Reproducible safe execution audit; no live model, private accounts or messages.
Uses the real discovered registry and dispatch in a temporary owner database.
The planner fixture deliberately isolates dispatch from inference availability.
"""
import asyncio
import json
import secrets
import sys
import tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.intelligence.runtime import Runtime
from core.intelligence.tools import default_tools
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.platform_support import detect


class AuditPlan:
    def __init__(self,name,inputs):self.name,self.inputs=name,inputs
    def complete(self,*args,**kwargs):
        return json.dumps({'goal':'Local dispatch audit','assumptions':[], 'steps':[
            {'id':'observe','objective':'Perform one bounded audit operation','tool':self.name,
             'inputs':self.inputs,'depends_on':[],'verification':'Check the adapter observation'}]})

class WorkflowPlan:
    """Controlled planning fixture; every effect still uses real registry adapters."""
    def complete(self,*args,**kwargs):
        def step(identifier,tool,inputs,deps):
            return {'id':identifier,'objective':'Verify result-driven document flow','tool':tool,
                    'inputs':inputs,'depends_on':deps,'verification':'Reopen and verify actual bytes'}
        return json.dumps({'goal':'Create, read and copy a test document','assumptions':[], 'steps':[
            step('create','task_document_create',{'name':'flow-source.md','text':'Verified result-driven workflow'},[]),
            step('read','task_document_read',{'name':{'$result':{'step':'create','path':['name']}}},['create']),
            step('copy','task_document_create',{'name':'flow-copy.md','text':{'$result':{'step':'read','path':['text']}}},['read'])]})

async def audit():
    tools=default_tools()
    observations=[]
    with tempfile.TemporaryDirectory(prefix='zorvex-dispatch-audit-') as directory:
        auth=OwnerAuth(Path(directory)/'audit.db');password=secrets.token_urlsafe(32)
        auth.enroll(password);token=auth.login(password);password=None
        runtime=Runtime(auth,Profiles(auth),tools)
        try:
            for name,inputs in [('runtime_system_info',{}),('current_time',{}),
                                ('task_document_create',{'name':'audit.md','text':'# Verified local dispatch\n'}),
                                ('task_document_read',{'name':'audit.md'})]:
                task=runtime.create(token,'Local dispatch audit',AuditPlan(name,inputs))
                await runtime.tick(task['id'])
                current=runtime.get(token,task['id'])
                if current['state']=='awaiting_approval':
                    # Test harness approval applies only to its own disposable account.
                    runtime.approve(token,task['id'],'observe');await runtime.tick(task['id'])
                    current=runtime.get(token,task['id'])
                observations.append({'tool':name,'state':current['state'],
                                     'verified_steps':sum(e['event']=='verified' for e in current['history'])})
            flow=runtime.create(token,'Create, read and copy a test document',WorkflowPlan())
            for _ in range(6):
                await runtime.tick(flow['id'])
                current=runtime.get(token,flow['id'])
                if current['state']=='awaiting_approval':
                    pending=current['pending_action']
                    runtime.approve(token,flow['id'],pending['step'],pending['digest'])
                elif current['state']!='queued':break
            workflow=runtime.get(token,flow['id'])
            workflow={'state':workflow['state'],'verified_steps':sum(e['event']=='verified' for e in workflow['history']),
                      'bytes_match':(Path(directory)/'task_documents'/'flow-source.md').read_bytes()==(Path(directory)/'task_documents'/'flow-copy.md').read_bytes()}
        finally:auth.revoke(token)
    support=detect()
    return {'method':'real local tools; temporary auth/storage; controlled planner; no live provider',
            'tools':tools.status(),'observations':observations,'workflow':workflow,
            'desktop_permissions':{'input':support.can_control_input,'screen':support.can_capture_screen,
                                   'focus':support.can_focus_windows,'notes':support.notes}}


if __name__=='__main__':
    report=asyncio.run(audit())
    if len(sys.argv)>1:Path(sys.argv[1]).write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'registered_tools':len(report['tools']),'observations':report['observations'],'workflow':report['workflow'],
                      'desktop_permissions':report['desktop_permissions']},indent=2))
    if any(r['state']!='steps_verified' for r in report['observations']):raise SystemExit(1)
    if report['workflow']['state']!='steps_verified' or not report['workflow']['bytes_match']:raise SystemExit(1)
