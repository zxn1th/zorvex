"""Actual profile storage API; never forwards profile requests to owner tools."""
from fastapi import Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
import base64
from dashboard.request_validation import json_object


def install(app, profiles):
    from core.profile_integrations import ProfileIntegrations
    integrations = ProfileIntegrations(profiles)
    from core.recurring import Recurring
    recurring = Recurring(profiles)
    def token(req):
        return req.headers.get('authorization','').removeprefix('Bearer ').strip()

    def resource_payload(body):
        payload = body.get('payload')
        if payload is None:
            raise ValueError('Resource payload required')
        return payload

    @app.post('/api/profile/integrations/gemini')
    async def configure_gemini(req: Request):
        body=await json_object(req)
        integrations.configure(token(req),body.get('api_key'),body.get('model'),body.get('voice_model'))
        return {'configured':True}

    @app.post('/api/profile/integrations/gemini/generate')
    async def generate_gemini(req: Request):
        body=await json_object(req)
        try:
            return {'text':await integrations.generate(token(req),body.get('prompt'))}
        except (PermissionError,ValueError):
            raise
        except Exception:
            return JSONResponse({'error':'Provider request failed'},status_code=502)

    @app.websocket('/ws/profile-voice')
    async def profile_voice(ws: WebSocket):
        token = ws.scope.get('zorvex.owner_token', '')
        await ws.accept()
        try:
            await integrations.voice(token,ws)
        except Exception:
            # Never return provider exceptions that may include credential URLs.
            try: await ws.close(code=4403)
            except RuntimeError: pass

    @app.post('/api/profile/jobs')
    async def create_job(req: Request):
        body=await json_object(req)
        return {'id':recurring.create(token(req),body.get('prompt'),body.get('interval'))}

    @app.get('/api/profile/jobs')
    async def list_jobs(req: Request):
        return recurring.list(token(req))

    @app.get('/api/profile/jobs/{identifier}')
    async def job_result(identifier: str,req: Request):
        return recurring.result(token(req),identifier)

    @app.delete('/api/profile/jobs/{identifier}')
    async def cancel_job(identifier: str,req: Request):
        recurring.cancel(token(req),identifier)
        return {'cancelled':True}

    @app.post('/api/profiles')
    async def create(req: Request):
        body=await json_object(req)
        return {'id':profiles.create(token(req),body.get('name'))}

    @app.post('/api/profiles/{identifier}/sessions')
    async def delegate(identifier: str, req: Request):
        body=await json_object(req)
        return JSONResponse({'token':profiles.delegate(token(req),identifier,body.get('writable',False))},headers={'Cache-Control':'no-store'})

    @app.delete('/api/profiles/{identifier}')
    async def disable(identifier: str, req: Request):
        profiles.disable(token(req),identifier)
        return {'disabled':True}

    @app.post('/api/profile/files')
    async def upload(req: Request):
        data = bytearray()
        async for chunk in req.stream():
            data.extend(chunk)
            if len(data) > 700_000:
                return JSONResponse({'error':'File exceeds 700000 bytes'},status_code=413)
        return profiles.resource(token(req),'file',payload={'base64':base64.b64encode(data).decode()})

    @app.get('/api/profile/files/{identifier}')
    async def download(identifier: str, req: Request):
        resource=profiles.resource(token(req),'file',identifier)
        payload=resource['payload']
        if not isinstance(payload,dict) or not isinstance(payload.get('base64'),str):
            raise ValueError('Resource is not a binary upload')
        return Response(base64.b64decode(payload['base64'],validate=True),media_type='application/octet-stream',
                        headers={'Content-Disposition':'attachment', 'Cache-Control':'no-store'})

    @app.post('/api/profile/logout')
    async def logout(req: Request):
        profiles.revoke(token(req))
        return {'ok':True}

    async def resource_body(req):
        # A 1 MiB decoded payload can occupy more space with JSON Unicode escapes.
        return await json_object(req, max_bytes=6*1024*1024+65536)

    @app.get('/api/profile/resources/{kind}')
    async def list_resources(kind: str, req: Request):
        return profiles.resource(token(req), kind)

    @app.post('/api/profile/resources/{kind}')
    async def create_resource(kind: str, req: Request):
        body = await resource_body(req)
        return profiles.resource(token(req), kind, payload=resource_payload(body))

    @app.get('/api/profile/resources/{kind}/{identifier}')
    async def get_resource(kind: str, identifier: str, req: Request):
        return profiles.resource(token(req), kind, identifier)

    @app.put('/api/profile/resources/{kind}/{identifier}')
    async def update_resource(kind: str, identifier: str, req: Request):
        body = await resource_body(req)
        return profiles.resource(token(req), kind, identifier,
                                 payload=resource_payload(body), revision=body.get('revision'))

    @app.delete('/api/profile/resources/{kind}/{identifier}')
    async def delete_resource(kind: str, identifier: str, req: Request):
        body = await resource_body(req)
        return profiles.resource(token(req), kind, identifier, revision=body.get('revision'), delete=True)

    @app.websocket('/ws/profile')
    async def socket(ws: WebSocket):
        token = ws.scope.get('zorvex.owner_token', '')
        await ws.accept()
        try:
            while True:
                message=await ws.receive_json()
                if not isinstance(message,dict) or set(message)-{'kind','id'}:
                    await ws.close(code=4403)
                    return
                await ws.send_json(profiles.resource(token,message.get('kind'),message.get('id')))
        except WebSocketDisconnect:
            pass
        except (PermissionError, ValueError, KeyError, TypeError):
            await ws.close(code=4403)

    @app.exception_handler(PermissionError)
    async def denied(req, exc):
        return JSONResponse({'error':'Forbidden'},status_code=403)

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        return JSONResponse({'error':str(exc)},status_code=400)
