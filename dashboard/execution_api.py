"""Owner task API. Approval endpoints are never exposed as model tools."""
import asyncio
from pathlib import Path
from fastapi import Request, HTTPException
from fastapi.responses import HTMLResponse
from core.intelligence.runtime import Runtime
from dashboard.request_validation import json_object

PLANNING_TIMEOUT_SECONDS = 35

def install(app, auth, profiles, tools=None):
    runtime = None
    worker = None
    lock = asyncio.Lock()
    async def service():
        nonlocal runtime, worker
        async with lock:
            if runtime is None:
                from core.intelligence.tools import default_tools
                registry = tools if tools is not None else await asyncio.to_thread(default_tools)
                runtime = Runtime(auth,profiles,registry)
            if worker is None or worker.done(): worker = asyncio.create_task(runtime.run())
        return runtime
    def token(req): return req.headers.get('authorization','').removeprefix('Bearer ').strip()
    async def request_body(req):
        return await json_object(req)
    def owner(req):
        from core.authorization import Authorization
        try: Authorization(auth,profiles).bind(token(req)).check(write=True,admin=True)
        except PermissionError: raise HTTPException(403,'Owner session required')
    from contextlib import asynccontextmanager
    previous_lifespan=app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(application):
        async with previous_lifespan(application):
            try: yield
            finally:
                if worker:
                    worker.cancel(); await asyncio.gather(worker,return_exceptions=True)
    app.router.lifespan_context=lifespan
    @app.get('/tasks',response_class=HTMLResponse)
    async def page():
        # Static login gate in JS; protected data always requires a bearer token.
        return HTMLResponse((Path(__file__).parent/'static'/'tasks.html').read_text())
    @app.get('/api/execution/tasks')
    async def listing(req:Request):
        owner(req); return (await service()).list(token(req))
    @app.get('/api/execution/tools')
    async def tool_status(req:Request):
        owner(req); return (await service()).tools.status()
    @app.post('/api/execution/tasks')
    async def create(req:Request):
        owner(req); body=await request_body(req)
        runtime=await service()
        try:
            plan=await asyncio.wait_for(asyncio.to_thread(runtime.prepare,token(req),body.get('goal')),PLANNING_TIMEOUT_SECONDS)
            return runtime.enqueue(token(req),plan)
        except TimeoutError: raise HTTPException(504,'Planning timed out; no task was queued')
        except PermissionError: raise HTTPException(403,'Session no longer authorized')
        except (ValueError,TypeError): raise HTTPException(422,'Plan or tool input failed validation')
        except Exception: raise HTTPException(503,'Planning provider or tools unavailable')
    @app.get('/api/execution/tasks/{identifier}')
    async def get(identifier:str,req:Request):
        owner(req)
        try: return (await service()).get(token(req),identifier)
        except PermissionError: raise HTTPException(404,'Task unavailable')
        except Exception: raise HTTPException(503,'Task data could not be read; restore its database and vault key')
    @app.post('/api/execution/tasks/{identifier}/approve')
    async def approve(identifier:str,req:Request):
        owner(req); body=await request_body(req)
        try: (await service()).approve(token(req),identifier,body.get('step'),body.get('review_digest'))
        except PermissionError: raise HTTPException(403,'Originating session is no longer authorized')
        except ValueError: raise HTTPException(409,'Approval no longer matches the pending step')
        return {'approved':True}
    @app.delete('/api/execution/tasks/{identifier}')
    async def cancel(identifier:str,req:Request):
        owner(req)
        try: (await service()).cancel(token(req),identifier)
        except ValueError: raise HTTPException(409,'Task unavailable or already terminal')
        return {'cancelled':True}
