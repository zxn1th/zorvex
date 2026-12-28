"""Additive owner planning API. No plan execution and no implicit memory writes."""
import asyncio
from fastapi import Request
from fastapi.responses import JSONResponse
from core.authorization import Authorization
from core.intelligence import Intelligence, ProviderFailure
from core.intelligence.learning import Learning
from core.intelligence.retrieval import retrieve
from dashboard.request_validation import json_object


def install(app,auth,profiles):
    learning=Learning(auth)
    @app.post('/api/intelligence/plan')
    async def plan(req: Request):
        token=req.headers.get('authorization','').removeprefix('Bearer ').strip()
        authority=Authorization(auth,profiles).bind(token)
        authority.check(admin=True)
        body=await json_object(req)
        goal=body.get('goal')
        if not isinstance(goal,str) or not 1<=len(goal)<=4000:
            return JSONResponse({'error':'Goal must be 1–4000 characters'},status_code=400)
        def prepare():
            authority.check(admin=True)
            from core.intelligence.tools import default_tools
            catalog=default_tools().catalog()
            memories=[str(r) for r in retrieve(authority,profiles,goal,learning)]
            return Intelligence().plan(authority,goal,tools=catalog,memories=memories,
                                       context=body.get('context',''),complexity=body.get('complexity','standard'))
        try:
            return await asyncio.wait_for(authority.run(lambda:asyncio.to_thread(prepare),admin=True),timeout=35)
        except (TimeoutError,asyncio.TimeoutError):
            return JSONResponse({"error":"Planning provider deadline exceeded"},status_code=504)
        except ProviderFailure:
            return JSONResponse({"error":"Configured planning provider unavailable"},status_code=503)
        except (ValueError,TypeError):
            return JSONResponse({'error':'Request or provider plan failed validation'},status_code=422)

    @app.post('/api/profile/intelligence/plan')
    async def profile_plan(req: Request):
        token=req.headers.get('authorization','').removeprefix('Bearer ').strip()
        authority=Authorization(auth,profiles).bind(token)
        authority.check(write=True)
        body=await json_object(req)
        from core.profile_integrations import ProfileIntegrations
        integration=ProfileIntegrations(profiles)
        class ProfileModel:
            def complete(self,prompt,*,timeout,complexity):
                return asyncio.run(asyncio.wait_for(integration.generate(token,prompt),timeout))
        def prepare():
            memories=[str(r) for r in retrieve(authority,profiles,body.get('goal',''),learning)]
            return Intelligence(ProfileModel()).plan(authority,body.get('goal'),memories=memories)
        try:
            return await asyncio.wait_for(authority.run(lambda:asyncio.to_thread(prepare),write=True),35)
        except TimeoutError:
            return JSONResponse({'error':'Planning deadline exceeded'},status_code=504)
        except (ValueError,TypeError):
            return JSONResponse({'error':'Invalid request or generated plan'},status_code=422)
        except PermissionError: raise
        except Exception:
            return JSONResponse({'error':'Profile provider unavailable'},status_code=503)

    @app.post('/api/profile/intelligence/outcomes')
    async def record_outcome(req: Request):
        token=req.headers.get('authorization','').removeprefix('Bearer ').strip()
        authority=Authorization(auth,profiles).bind(token)
        body=await json_object(req)
        return learning.record_attempt(authority,body.get('status'),body.get('observation'))

    @app.post('/api/profile/intelligence/verify-artifact')
    async def verify_artifact(req: Request):
        token=req.headers.get('authorization','').removeprefix('Bearer ').strip()
        authority=Authorization(auth,profiles).bind(token)
        body=await json_object(req)
        return learning.verify_profile_artifact(authority,profiles,body.get('id'),body.get('sha256'))
