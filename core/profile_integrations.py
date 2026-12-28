"""Profile-owned Gemini credentials and provider calls, never owner-config fallback."""
import asyncio
from memory.vault import seal, unseal
from core.authorization import Authorization


class ProfileIntegrations:
    def __init__(self, profiles):
        self.profiles=profiles
        self.auth=profiles.auth
        self.policy=Authorization(self.auth,profiles)
        with self.auth.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS profile_gemini_v1 (
                profile TEXT PRIMARY KEY REFERENCES profiles_v1(id), secret TEXT NOT NULL,
                model TEXT NOT NULL, voice_model TEXT NOT NULL)''')

    def configure(self,token,key,model,voice_model):
        bound=self.policy.bind(token)
        principal=bound.check(write=True)
        if principal.administrator: raise PermissionError('Use a delegated profile session')
        if not isinstance(key,str) or not 1<=len(key)<=4096: raise ValueError('Invalid credential')
        if not all(isinstance(m,str) and 1<=len(m)<=200 for m in (model,voice_model)):
            raise ValueError('Explicit provider model names required')
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            bound.check(write=True)
            if not (self.auth.path.parent/'.vault.key').exists() and db.execute('SELECT 1 FROM profile_gemini_v1 LIMIT 1').fetchone():
                raise RuntimeError('Vault key missing')
            db.execute('INSERT OR REPLACE INTO profile_gemini_v1 VALUES(?,?,?,?)',
                       (principal.profile,seal(key,self.auth.path.parent),model,voice_model))

    def _credential(self,bound):
        principal=bound.check(write=True)
        if principal.administrator: raise PermissionError('Profile authority required')
        with self.auth.connect() as db:
            row=db.execute('SELECT secret,model,voice_model FROM profile_gemini_v1 WHERE profile=?',(principal.profile,)).fetchone()
        if row is None: raise ValueError('Profile Gemini integration is not configured')
        return unseal(row[0],self.auth.path.parent),row[1],row[2]

    async def generate(self,token,prompt):
        if not isinstance(prompt,str) or not 1<=len(prompt)<=16000: raise ValueError('Prompt must be 1–16000 characters')
        bound=self.policy.bind(token)
        async def operation():
            from google import genai
            key,model,_=self._credential(bound)
            async with genai.Client(api_key=key).aio as client:
                response=await client.models.generate_content(model=model,contents=prompt)
                bound.check(write=True)
                return response.text
        return await bound.run(operation,write=True)

    async def voice(self,token,websocket):
        bound=self.policy.bind(token)
        async def operation():
            from google import genai
            from google.genai import types
            key,_,model=self._credential(bound)
            principal = bound.check(write=True)
            from core.persona import PersonaContext, build_system_instruction
            delegated_mode = ("delegated_writable" if principal.writable
                              else "delegated_readonly")
            profile_instruction = build_system_instruction(
                PersonaContext(
                    is_owner_zenith=False,
                    profile_name=principal.profile,
                    authority_mode=delegated_mode,
                    delegated_writable=principal.writable,
                    authenticated=True,
                ),
                "",
                "Conversation only. No host tools are available to this profile.",
            )
            async with genai.Client(api_key=key).aio as client:
                # A fresh remote context per socket. No owner history, resume token,
                # owner tools, cached clients or global configuration are consulted.
                async with client.live.connect(model=model,config={
                    'response_modalities':['AUDIO'],
                    'system_instruction':profile_instruction
                }) as session:
                    async def ingress():
                        while True:
                            data=await websocket.receive_bytes()
                            bound.check(write=True)
                            if not data or len(data)>65536: raise ValueError('Invalid PCM frame')
                            await session.send_realtime_input(audio=types.Blob(data=data,mime_type='audio/pcm;rate=16000'))
                    async def output():
                        while True:
                            async for message in session.receive():
                                bound.check(write=True)
                                if message.data: await websocket.send_bytes(message.data)
                    async with asyncio.TaskGroup() as group:
                        group.create_task(ingress())
                        group.create_task(output())
        await bound.run(operation,write=True)
