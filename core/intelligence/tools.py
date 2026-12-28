"""Execution contracts around existing actions. Unknown effects require review."""
import asyncio
import json
import math
import platform
from dataclasses import dataclass

from core.intelligence.dataflow import reference


_JSON_TYPES = {
    'object': (dict,), 'array': (list,), 'string': (str,),
    'integer': (int,), 'number': (int, float), 'boolean': (bool,),
}


class TransientToolError(RuntimeError):
    """Adapter asserts a transient failure suitable for its declared retry policy."""


def validate(value, schema, depth=0, allow_reference=None):
    """Fail closed on the declaration's supported JSON schema subset."""
    _validate_schema(value, schema, depth, allow_reference)
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError('Tool input is not valid JSON') from exc
    if size > 32_000:
        raise ValueError('Tool input too large')


def _validate_schema(value, schema, depth, allow_reference):
    if depth > 20:
        raise ValueError('Tool input nesting too deep')
    spec = reference(value) if allow_reference else None
    if spec is not None:
        allow_reference(spec, schema)
        return
    kind = str(schema.get('type', '')).lower()
    types = _JSON_TYPES.get(kind, ())
    valid_type = (type(value) in types if kind in ('integer', 'number', 'boolean')
                  else isinstance(value, types))
    if not valid_type:
        raise ValueError('Tool input type mismatch')
    if 'enum' in schema and value not in schema['enum']:
        raise ValueError('Tool input outside enumeration')
    if kind in ('integer', 'number'):
        if type(value) is float and not math.isfinite(value):
            raise ValueError('Non-finite tool input')
        if not schema.get('minimum', -math.inf) <= value <= schema.get('maximum', math.inf):
            raise ValueError('Tool input out of bounds')
    if kind == 'string' and not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', 32_000):
        raise ValueError('Tool string length out of bounds')
    if kind == 'object':
        props = schema.get('properties', {})
        if set(value) - set(props) or set(schema.get('required', [])) - set(value):
            raise ValueError('Unknown or missing tool input')
        for key, item in value.items():
            _validate_schema(item, props[key], depth + 1, allow_reference)
    if kind == 'array':
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 1000):
            raise ValueError('Tool array length out of bounds')
        items_schema = schema.get('items', {})
        for item in value:
            _validate_schema(item, items_schema, depth + 1, allow_reference)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    call: object
    approval: bool = True
    timeout: int = 30
    # Only trusted adapter code supplies a verifier; never model parameters.
    verify: object = None
    # A non-prompting dependency probe returns a reason when unavailable.
    unavailable: object = None
    adapter: str = 'registered'
    output_schema: object = None
    retry_safe: bool = False
    max_attempts: int = 1
    # True only for native async adapters whose coroutine cleanup actually stops
    # its work. to_thread wrappers must leave this false and finish cooperatively.
    cancellable: bool = False


class Tools:
    def __init__(self): self.items = {}
    def add(self, tool):
        if tool.name in self.items: raise ValueError('Duplicate tool')
        if type(tool.max_attempts) is not int or not 1<=tool.max_attempts<=3:
            raise ValueError('Tool attempts must be 1–3')
        if tool.max_attempts>1 and (tool.retry_safe is not True or tool.approval):
            raise ValueError('Automatic retries require an explicitly safe non-approval adapter')
        self.items[tool.name] = tool
    def catalog(self):
        return [{'name': t.name, 'description': t.description, 'parameters': t.parameters,
                 'output_schema':t.output_schema}
                for t in self.items.values() if self._reason(t) is None]
    @staticmethod
    def _reason(tool):
        try:
            reason=tool.unavailable() if tool.unavailable else None
            if reason is None: return None
            return reason if isinstance(reason,str) and reason.strip() else 'Invalid availability response'
        except Exception: return 'Availability check failed'
    def status(self):
        return [{'name':t.name,'availability':'unavailable' if (reason:=self._reason(t)) else 'registered',
                 'reason':reason,'approval_required':t.approval,'timeout_seconds':t.timeout,
                 'verifier':bool(t.verify),'adapter':t.adapter,'live_verified':False,
                 'output_schema':t.output_schema,'max_attempts':t.max_attempts,'retry_safe':t.retry_safe,
                 'cancellable':t.cancellable}
                for t in self.items.values()]
    def get(self, name, inputs):
        if name not in self.items: raise ValueError('Tool unavailable')
        tool = self.items[name]
        if self._reason(tool): raise ValueError('Tool unavailable')
        validate(inputs, tool.parameters)
        return tool

    def validate_plan(self, plan):
        previous={}
        for step in plan['plan']['steps']:
            name=step['tool']
            if name is not None:
                if name not in self.items or self._reason(self.items[name]): raise ValueError('Tool unavailable')
                tool=self.items[name]
                def check(spec, expected):
                    source=previous.get(spec['step'])
                    if spec['step'] not in step['depends_on'] or source is None or not source.verify or source.output_schema is None:
                        raise ValueError('References require a prior verified typed dependency')
                    schema=source.output_schema
                    for part in spec['path']:
                        if type(part) is str and str(schema.get('type','')).lower()=='object':
                            schema=schema.get('properties',{}).get(part,{})
                        elif type(part) is int and str(schema.get('type','')).lower()=='array': schema=schema.get('items',{})
                        else: raise ValueError('Invalid typed result path')
                    if str(schema.get('type','')).lower()!=str(expected.get('type','')).lower():
                        raise ValueError('Result and input types differ')
                validate(step['inputs'],tool.parameters,allow_reference=check)
            previous[step['id']]=self.items.get(name)


def default_tools(context=None):
    from pathlib import Path
    from core.action_loader import discover_actions
    registry = discover_actions(Path(__file__).resolve().parents[2] / 'actions', logger=lambda _: None)
    tools = Tools()
    # A small set of bundled actions also supply typed, verifiable reports.
    # Bind only successfully discovered handlers, never model-provided names.
    from actions import business_math, executive_desk, stock_market
    reports = {module.TOOL["name"]: module for module in
               (business_math, executive_desk, stock_market)}
    # Legacy actions are owner-only, individually reviewed and unverified by default.
    # Their success strings are not independent completion evidence.
    for declaration in registry.get_tool_declarations():
        name = declaration['name']
        if name in {'task_assistant', 'skill_guide'}: continue  # Voice helpers, not plan steps
        if name in reports:
            tools.add(reports[name].tracked_tool())
            continue
        async def invoke(inputs, authority, cancellation=None, name=name):
            authority.check(write=True, admin=True)
            if cancellation is not None: cancellation.check()
            call_context = {**(context or {}), 'authority': authority, 'cancellation': cancellation}
            result = await asyncio.to_thread(registry.dispatch, name, inputs, call_context)
            if cancellation is not None: cancellation.check()
            return result
        tools.add(Tool(name, declaration['description'], declaration['parameters'], invoke, adapter='legacy_action'))
    # This existing handler has a narrow independently checkable read-only result.
    if 'current_time' in tools.items:
        from datetime import datetime
        from core.local_time import now_india
        def verify_time(inputs,result):
            try:
                observed=datetime.strptime(result,'%A, %d %B %Y, %I:%M:%S %p IST (Asia/Kolkata, UTC+05:30)')
                return abs((now_india().replace(tzinfo=None)-observed).total_seconds()) < 120
            except (TypeError,ValueError): return False
        tools.items['current_time'].verify=verify_time
        tools.items['current_time'].approval=False
        tools.items['current_time'].output_schema={'type':'string'}
        tools.items['current_time'].retry_safe=True
        tools.items['current_time'].max_attempts=2
    async def info(inputs, authority):
        authority.check(admin=True)
        return {'system': platform.system(), 'machine': platform.machine(), 'release': platform.release()}
    tools.add(Tool('runtime_system_info', 'Read operating system name, release and CPU architecture.',
                   {'type':'object','properties':{}}, info, approval=False,
                   verify=lambda inputs, result: isinstance(result, dict) and bool(result.get('system')),
                   output_schema={'type':'object','properties':{k:{'type':'string'} for k in ('system','machine','release')},'required':['system','machine','release']},
                   retry_safe=True,max_attempts=2))
    from core.intelligence.communications import mail_tool, whatsapp_tool
    tools.add(mail_tool())
    tools.add(whatsapp_tool())
    from core.intelligence.documents import document_tools
    for tool in document_tools(): tools.add(tool)
    return tools
