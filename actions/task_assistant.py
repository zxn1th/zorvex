"""Native conversation entry point for durable reviewed tool plans."""
import asyncio
import json
import time
from core import confirm
from core.intelligence.runtime import Runtime
from core.intelligence.tools import default_tools


def task_assistant(parameters, authority=None, **kwargs):
    if authority is None: raise PermissionError('Authenticated owner required')
    authority.check(write=True,admin=True)
    runtime=Runtime(authority.policy.auth,authority.policy.profiles,default_tools(kwargs))
    operation=parameters.get('operation','create')
    if operation=='create':
        task=runtime.create(authority.token,parameters.get('goal'))
    elif operation=='status':
        return json.dumps(runtime.get(authority.token,parameters.get('id')))
    elif operation=='resume':
        task=runtime.get(authority.token,parameters.get('id'))
    elif operation=='cancel':
        runtime.cancel(authority.token,parameters.get('id')); return 'Task cancellation requested; external effects cannot be undone.'
    else: raise ValueError('Unknown task operation')
    identifier=task['id']
    def advance():
        authority.check(write=True,admin=True)
        async def progress():
            # Another dashboard/native worker may have claimed this same task.
            # Observe its durable result instead of losing the completion callback.
            deadline=time.monotonic()+120
            advances=0
            while time.monotonic()<deadline and advances<72:
                current=runtime.get(authority.token,identifier)
                if current['state']=='running':
                    await asyncio.sleep(.1)
                    continue
                if current['state']!='queued': break
                delay=max(0,min(2,current.get('retry_at',0)-time.time()))
                if delay: await asyncio.sleep(delay)
                if await runtime.tick(identifier): advances+=1
                else: await asyncio.sleep(.1)
            return runtime.get(authority.token,identifier)
        current=asyncio.run(progress())
        if current['state']=='awaiting_approval':
            step=current['plan']['plan']['steps'][current['cursor']]
            pending=current['pending_action']
            def approved():
                authority.check(write=True,admin=True)
                runtime.approve(authority.token,identifier,step['id'],pending['digest'])
                result=advance()
                # The original tool call already returned "pending". Send the later
                # result back through the existing thread-safe conversation callback.
                authority.check(write=True,admin=True)
                notify=kwargs.get('speak')
                event = kwargs.get('proactive_event')
                status = None
                if callable(event):
                    try:
                        status = json.loads(result).get('state')
                    except (ValueError, TypeError, AttributeError):
                        pass
                if status in {'steps_verified', 'cancelled', 'blocked', 'failed', 'unverified', 'interrupted'}:
                    event('task:' + identifier, f'Task {identifier[:8]} reached {status.replace("_", " ")}. '
                          'The overall goal was not verified.')
                elif callable(notify):
                    from core import outcome
                    notify('Task execution update. Report the recorded state without claiming goal completion. '+
                           outcome.untrusted('task_execution',result))
                return result
            return confirm.request('task-'+identifier,'Approve Zorvex task action',
                                   json.dumps({'tool':pending['tool'],'inputs':pending['inputs']},ensure_ascii=False),approved)
        return json.dumps({'task':identifier,'state':current['state'],'goal_verified':False,'history':current['history']})
    return advance()


TOOL={'name':'task_assistant','description':'Plan and carry out a multi-step task using existing tools. Every consequential action pauses for a real HUD approval; unknown or unverified effects stop progress. Use status with the returned task id to inspect evidence, resume to reopen pending review, or cancel to stop. Never claim completion from a plan.',
      'parameters':{'type':'OBJECT','properties':{'operation':{'type':'STRING','enum':['create','status','resume','cancel']},
                    'goal':{'type':'STRING'},'id':{'type':'STRING'}},'required':['operation']},
      'handler':task_assistant,'behavior':'NON_BLOCKING','scheduling':'WHEN_IDLE'}
