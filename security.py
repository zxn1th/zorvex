"""Fail-closed transport and owner-only boundary around the legacy companion."""
import asyncio
import os
import secrets
import threading
import time
from urllib.parse import parse_qs
from starlette.responses import JSONResponse
from core.owner_auth import DASHBOARD_APPROVAL_TTL


def deployment():
    mode = os.environ.get('ZORVEX_DEPLOYMENT', 'production')
    host = os.environ.get('ZORVEX_BIND_HOST', '127.0.0.1')
    if mode not in ('production', 'development'):
        raise ValueError('Unknown ZORVEX_DEPLOYMENT')
    if mode == 'development' and host not in ('127.0.0.1', '::1'):
        raise ValueError('Development HTTP must bind a loopback address')
    return mode, host


class TicketStore:
    """Short-lived, one-use tickets for dashboard access and scoped resources."""
    TTL_SECONDS = 30
    SIGN_IN_TTL_SECONDS = DASHBOARD_APPROVAL_TTL

    def __init__(self, auth):
        self.auth = auth
        self._items = {}
        self._lock = threading.Lock()

    def mint(self, token: str, purpose: str, resource_id: str) -> str:
        if purpose not in ('ws', 'download', 'sign-in') or not isinstance(resource_id, str):
            raise ValueError('Invalid ticket scope')
        if len(resource_id) > 512 or not resource_id:
            raise ValueError('Invalid ticket resource')
        session_id = self.auth.token_hash(token)
        ticket = secrets.token_urlsafe(32)
        now = time.monotonic()
        ttl = self.SIGN_IN_TTL_SECONDS if purpose == 'sign-in' else self.TTL_SECONDS
        with self._lock:
            self._items = {key: item for key, item in self._items.items() if item[4] > now}
            if len(self._items) >= 4096:
                raise RuntimeError('Too many active dashboard tickets')
            self._items[ticket] = (session_id, token, purpose, resource_id, now + ttl)
        return ticket

    def consume(self, ticket: str, purpose: str, resource_id: str, validator) -> str | None:
        if not isinstance(ticket, str) or not ticket:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._items.pop(ticket, None)
        if item is None:
            return None
        session_id, token, expected_purpose, expected_resource, expires = item
        if expires <= now or expected_purpose != purpose or expected_resource != resource_id:
            return None
        try:
            if self.auth.token_hash(token) != session_id or not validator(token):
                return None
        except Exception:
            return None
        return token


class OwnerBoundary:
    def __init__(self, app, auth, profiles=None, tickets=None):
        self.app, self.auth = app, auth
        self.profiles = profiles
        self.tickets = tickets
        from core.authorization import Authorization
        self.policy = Authorization(auth, profiles)

    async def __call__(self, scope, receive, send):
        kind = scope['type']
        if kind not in ('http', 'websocket'):
            return await self.app(scope, receive, send)
        mode, _ = deployment()
        secure = scope.get('scheme') in ('https', 'wss')
        if mode == 'production' and not secure:
            if kind == 'websocket':
                return await send({'type':'websocket.close','code':4403})
            return await JSONResponse({'error':'HTTPS required'}, 403)(scope, receive, send)
        headers = dict(scope.get('headers', []))
        token = headers.get(b'authorization', b'').decode().removeprefix('Bearer ').strip()
        query = parse_qs(scope.get('query_string', b'').decode(), keep_blank_values=True)
        if 'token' in query:
            if kind == 'websocket':
                return await send({'type':'websocket.close','code':4401})
            return await JSONResponse({'error':'Bearer tokens are not accepted in URLs'}, 401)(scope, receive, send)
        profile_route = scope['path'].startswith('/api/profile/') or scope['path'] in ('/ws/profile','/ws/profile-voice')
        valid = lambda value: self.policy.permits(value, profile=profile_route)
        public = scope['path'] in ('/login', '/', '/api/owner-login')
        ticket_issue = scope['path'] == '/api/auth/ticket'
        ticket_download = kind == 'http' and scope['path'].startswith('/uploads/') and bool(query.get('ticket'))
        if kind == 'http':
            if ticket_download:
                pass  # The route consumes a filename-scoped ticket exactly once.
            elif ticket_issue:
                if not (valid(token) or self.policy.permits(token, profile=True)):
                    return await JSONResponse({'error':'Owner authentication required'}, 401)(scope, receive, send)
            elif not public and not valid(token):
                return await JSONResponse({'error':'Owner authentication required'}, 401)(scope, receive, send)
            scope = dict(scope)
            return await self._call_with_security_headers(scope, receive, send)
        if not token and query.get('ticket') and self.tickets is not None:
            resource_id = scope['path']
            token = self.tickets.consume(query['ticket'][0], 'ws', resource_id, valid)
        if not valid(token):
            return await send({'type':'websocket.close','code':4401})
        scope = dict(scope)
        scope['zorvex.owner_token'] = token
        # An independent watcher closes idle connections too, including audio.
        closed = False
        async def guarded_send(message):
            nonlocal closed
            if closed:
                return
            if message['type'] != 'websocket.close' and not valid(token):
                closed = True
                await send({'type':'websocket.close','code':4401})
                return
            await send(message)
        async def watch():
            nonlocal closed
            while valid(token):
                await asyncio.sleep(.1)
            if not closed:
                closed = True
                await send({'type':'websocket.close','code':4401})
        async def guarded_receive():
            message = await receive()
            if not valid(token):
                return {'type':'websocket.disconnect','code':4401}
            return message
        worker = asyncio.create_task(self.app(scope, guarded_receive, guarded_send))
        watcher = asyncio.create_task(watch())
        try:
            await asyncio.wait((worker, watcher), return_when=asyncio.FIRST_COMPLETED)
            if worker.done():
                await worker
        except asyncio.CancelledError:
            # ASGI servers can cancel the connection task immediately after a
            # peer disconnect. This is normal closure, not an application error.
            pass
        finally:
            worker.cancel()
            watcher.cancel()
            # Starlette's enclosing AnyIO cancellation scope would otherwise
            # cancel every cleanup await again, leaking the watcher or turning
            # a normal WebSocket disconnect into a server exception.
            import anyio
            with anyio.CancelScope(shield=True):
                await asyncio.gather(worker, watcher, return_exceptions=True)

    async def _call_with_security_headers(self, scope, receive, send):
        async def guarded_send(message):
            if message['type'] == 'http.response.start':
                current = {key.lower() for key, _ in message.get('headers', [])}
                extra = []
                if b'cache-control' not in current:
                    extra.append((b'cache-control', b'no-store'))
                if b'referrer-policy' not in current:
                    extra.append((b'referrer-policy', b'no-referrer'))
                message = {**message, 'headers': list(message.get('headers', [])) + extra}
            await send(message)
        return await self.app(scope, receive, guarded_send)
