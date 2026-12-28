"""Queue latency and lease behavior using harmless real task execution."""
import asyncio
from contextlib import contextmanager
import json

import pytest

from core.intelligence.runtime import Runtime
from core.intelligence.tools import Tool, Tools
from core.owner_auth import OwnerAuth
from core.profiles import Profiles


class PlanModel:
    def __init__(self, count=1):
        self.count = count

    def complete(self, *args, **kwargs):
        return json.dumps({
            'goal': 'Read the local fixture', 'assumptions': [],
            'steps': [
                {'id': str(index), 'objective': 'Read fixture', 'tool': 'probe',
                 'inputs': {}, 'depends_on': [str(index-1)] if index else [],
                 'verification': 'Observe the fixture contents'}
                for index in range(self.count)
            ],
        })


@pytest.fixture
def owner_runtime(tmp_path):
    auth = OwnerAuth(tmp_path/'owner.db')
    auth.enroll('offline runtime performance password')
    token = auth.login('offline runtime performance password')
    profiles = Profiles(auth)
    fixture = tmp_path/'observation.txt'
    fixture.write_text('observed')

    async def probe(inputs, authority):
        authority.check(admin=True)
        return fixture.read_text()

    tools = Tools()
    tools.add(Tool('probe', 'Read a harmless fixture',
                   {'type': 'object', 'properties': {}}, probe, approval=False,
                   verify=lambda inputs, result: result == 'observed'))
    return Runtime(auth, profiles, tools), token


def test_ready_steps_run_without_idle_polling_delays(owner_runtime, monkeypatch):
    runtime, token = owner_runtime
    task = runtime.create(token, 'Read the local fixture', PlanModel(8))['id']
    sleep = asyncio.sleep
    delays = []
    completed = asyncio.Event()

    async def measured_sleep(delay):
        # The real queue and tool run; record only waits while work is ready.
        if runtime.get(token, task)['state'] == 'steps_verified':
            completed.set()
        else:
            delays.append(delay)
        await sleep(0)

    monkeypatch.setattr('core.intelligence.runtime.asyncio.sleep', measured_sleep)

    async def scenario():
        worker = asyncio.create_task(runtime.run())
        try:
            await asyncio.wait_for(completed.wait(), 5)
            assert runtime.get(token, task)['cursor'] == 8
            assert delays and all(delay == 0 for delay in delays)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(scenario())


def test_short_tool_does_not_rewrite_lease_on_every_control_poll(owner_runtime, monkeypatch):
    runtime, token = owner_runtime
    original = runtime.tools.items['probe'].call

    async def slow_probe(inputs, authority):
        await asyncio.sleep(.35)
        return await original(inputs, authority)

    runtime.tools.items['probe'].call = slow_probe
    task = runtime.create(token, 'Read the local fixture', PlanModel())['id']
    updates = []
    connect = runtime.auth.connect

    @contextmanager
    def traced_connection():
        with connect() as db:
            db.set_trace_callback(lambda sql: updates.append(sql)
                if sql.startswith('UPDATE intelligence_tasks_v1 SET lease_until=') else None)
            yield db

    monkeypatch.setattr(runtime.auth, 'connect', traced_connection)
    asyncio.run(runtime.tick(task))
    assert runtime.get(token, task)['state'] == 'steps_verified'
    assert not updates


def test_renewed_lease_excludes_other_workers_and_external_cancel_still_stops(owner_runtime, monkeypatch):
    runtime, token = owner_runtime
    other = Runtime(runtime.auth, runtime.profiles, runtime.tools)
    monkeypatch.setattr('core.intelligence.runtime.LEASE_SECONDS', .25)
    monkeypatch.setattr('core.intelligence.runtime.LEASE_RENEW_SECONDS', .05)
    monkeypatch.setattr('core.intelligence.runtime.CONTROL_POLL_SECONDS', .02)
    entered, stopped = asyncio.Event(), asyncio.Event()
    calls = []

    async def slow_probe(inputs, authority):
        calls.append(True)
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    runtime.tools.items['probe'].call = slow_probe
    runtime.tools.items['probe'].cancellable = True
    task = runtime.create(token, 'Read the local fixture', PlanModel())['id']

    async def scenario():
        worker = asyncio.create_task(runtime.tick(task))
        try:
            await entered.wait()
            # Beyond the original lease duration, an independent runner still
            # cannot recover or reclaim a tool that is actively heartbeating.
            await asyncio.sleep(.32)
            assert await other.tick(task) is False
            assert other.get(token, task)['state'] == 'running'
            other.cancel(token, task)
            await asyncio.wait_for(worker, 1)
            assert stopped.is_set()
            assert calls == [True]
            assert runtime.get(token, task)['state'] == 'cancelled'
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(scenario())


def test_lost_heartbeat_claim_signals_cooperative_worker_before_return(owner_runtime, monkeypatch):
    runtime, token = owner_runtime
    monkeypatch.setattr('core.intelligence.runtime.LEASE_RENEW_SECONDS', .01)
    monkeypatch.setattr('core.intelligence.runtime.CONTROL_POLL_SECONDS', .01)
    stopped = asyncio.Event()
    observed = []

    async def cooperative_probe(inputs, authority, cancellation):
        # An adapter with a real worker thread cannot be safely stopped by
        # cancelling its asyncio wrapper. It relies on the shared token.
        while not cancellation.cancelled:
            await asyncio.sleep(.002)
        observed.append(cancellation.reason)
        stopped.set()
        cancellation.check()

    runtime.tools.items['probe'].call = cooperative_probe
    runtime.tools.items['probe'].cancellable = False
    task = runtime.create(token, 'Read the local fixture', PlanModel())['id']
    connect = runtime.auth.connect
    raced = []

    class RaceConnection:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, parameters=()):
            if sql.startswith('UPDATE intelligence_tasks_v1 SET lease_until=') and not raced:
                # Reproduce an external recovery racing just after the control
                # SELECT. The attempted lease renewal now affects zero rows.
                self.db.execute("UPDATE intelligence_tasks_v1 SET claim=NULL, state='interrupted' WHERE id=?", (task,))
                raced.append(True)
            return self.db.execute(sql, parameters)

        def __getattr__(self, name):
            return getattr(self.db, name)

    @contextmanager
    def raced_connection():
        with connect() as db:
            yield RaceConnection(db)

    monkeypatch.setattr(runtime.auth, 'connect', raced_connection)

    async def scenario():
        await asyncio.wait_for(runtime.tick(task), 1)
        assert stopped.is_set()
        assert observed == ['task claim was lost']
        assert task not in runtime._active_tokens
        assert runtime.get(token, task)['state'] == 'interrupted'

    asyncio.run(scenario())
