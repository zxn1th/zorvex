"""Small real document tools restricted to Zorvex's own task-output directory."""
import hashlib
import re
from pathlib import Path


def target(authority,name):
    authority.check(write=True,admin=True)
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\.(txt|md)',name):
        raise ValueError('Use a simple .txt or .md filename')
    root=authority.policy.auth.path.parent/'task_documents'
    if root.is_symlink():raise PermissionError('Output directory must not be a symlink')
    root.mkdir(mode=0o700,exist_ok=True)
    path=root/name
    if path.is_symlink():raise PermissionError('Document must not be a symlink')
    return path


async def create(inputs,authority):
    path=target(authority,inputs['name']);data=inputs['text'].encode('utf-8')
    if len(data)>20000:raise ValueError('Document exceeds 20000 bytes')
    # Exclusive creation: no overwrites or model-controlled paths outside this directory.
    with path.open('xb') as stream:
        path.chmod(0o600);stream.write(data)
    observed=path.read_bytes();authority.check(write=True,admin=True)
    return {'name':inputs['name'],'path':str(path),'bytes':len(observed),'sha256':hashlib.sha256(observed).hexdigest()}


async def read(inputs,authority):
    path=target(authority,inputs['name'])
    if path.stat().st_size>20000:raise ValueError('Document too large')
    data=path.read_bytes();authority.check(write=True,admin=True)
    return {'name':inputs['name'],'path':str(path),'text':data.decode('utf-8'),'sha256':hashlib.sha256(data).hexdigest()}


def document_tools():
    from core.intelligence.tools import Tool
    name={'type':'string'}
    written={'type':'object','properties':{'name':name,'path':name,'bytes':{'type':'integer'},'sha256':name},'required':['name','path','bytes','sha256']}
    loaded={'type':'object','properties':{'name':name,'path':name,'text':name,'sha256':name},'required':['name','path','text','sha256']}
    return [Tool('task_document_create','Create a new UTF-8 .txt or .md document in the private task_documents directory. Never overwrites. Reopens bytes to verify the write.',
                 {'type':'object','properties':{'name':name,'text':{'type':'string'}},'required':['name','text']},create,
                 verify=lambda i,r:r['sha256']==hashlib.sha256(i['text'].encode('utf-8')).hexdigest(),output_schema=written),
            Tool('task_document_read','Read an existing .txt or .md document from the private task_documents directory; cannot read arbitrary host files.',
                 {'type':'object','properties':{'name':name},'required':['name']},read,
                 verify=lambda i,r:hashlib.sha256(r['text'].encode('utf-8')).hexdigest()==r['sha256'],output_schema=loaded)]
