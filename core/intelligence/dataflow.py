"""Bounded result references. Data selection only; no evaluation or interpolation."""
import copy
import hashlib
import json


def reference(value):
    if not isinstance(value, dict) or '$result' not in value: return None
    if set(value) != {'$result'}: raise ValueError('A result reference cannot include other fields')
    spec = value['$result']
    if not isinstance(spec, dict) or set(spec) != {'step','path'}: raise ValueError('Invalid result reference')
    if not isinstance(spec['step'],str) or not spec['step']: raise ValueError('Result step required')
    path = spec['path']
    if not isinstance(path,list) or len(path)>10 or any(type(p) not in (str,int) or (type(p) is int and p<0) for p in path):
        raise ValueError('Invalid result path')
    return spec


def resolve(value, results, dependencies, depth=0):
    if depth>20: raise ValueError('Result nesting too deep')
    spec=reference(value)
    if spec is not None:
        if spec['step'] not in dependencies or spec['step'] not in results:
            raise ValueError('Referenced result is not a verified dependency')
        selected=results[spec['step']]
        for part in spec['path']:
            if isinstance(selected,dict) and type(part) is str and part in selected: selected=selected[part]
            elif isinstance(selected,list) and type(part) is int and part<len(selected): selected=selected[part]
            else: raise ValueError('Result path unavailable')
        return copy.deepcopy(selected)
    if isinstance(value,dict): return {k:resolve(v,results,dependencies,depth+1) for k,v in value.items()}
    if isinstance(value,list): return [resolve(v,results,dependencies,depth+1) for v in value]
    return value


def has_reference(value):
    if isinstance(value,dict):return reference(value) is not None or any(has_reference(v) for v in value.values())
    if isinstance(value,list):return any(has_reference(v) for v in value)
    return False


def digest(tool, inputs):
    data={'tool':tool.name,'inputs':inputs,'parameters':tool.parameters,'output':tool.output_schema,
          'approval':tool.approval}
    return hashlib.sha256(json.dumps(data,sort_keys=True,allow_nan=False).encode()).hexdigest()
