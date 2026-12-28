"""Session-bound authority shared by request and execution boundaries.

A bound identity cannot be changed by tool arguments. Checks re-read persistent
session state; cancellation is cooperative and cannot undo external effects.
"""
import asyncio
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Principal:
    profile: str
    administrator: bool
    writable: bool


@dataclass(frozen=True)
class BoundAuthority:
    policy: object = field(repr=False)
    token: str = field(repr=False)
    principal: Principal

    def check(self, *, write=False, admin=False):
        current = self.policy.resolve(self.token)
        if current != self.principal:
            raise PermissionError('Session authority changed')
        if admin and not current.administrator:
            raise PermissionError('Owner authority required')
        if write and not current.writable:
            raise PermissionError('Read-only session')
        return current

    async def run(self, operation, *, write=False, admin=False):
        """Invoke an async factory only after authorization; cancel on revocation."""
        self.check(write=write, admin=admin)
        task = asyncio.create_task(operation())
        try:
            while not task.done():
                await asyncio.wait((task,), timeout=.1)
                self.check(write=write, admin=admin)
            self.check(write=write, admin=admin)
            return await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class Authorization:
    def __init__(self, auth, profiles):
        self.auth, self.profiles = auth, profiles

    def resolve(self, token):
        if self.auth.valid(token):
            return Principal('zenith', True, True)
        profile, writable = self.profiles.principal(token)
        return Principal(profile, False, writable)

    def bind(self, token):
        return BoundAuthority(self, token, self.resolve(token))

    def permits(self, token, *, profile=False):
        try:
            principal = self.resolve(token)
            return not principal.administrator if profile else principal.administrator
        except PermissionError:
            return False
