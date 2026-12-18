"""Small synchronous Firebase adapter; callers offload blocking SDK calls to threads."""
import asyncio, random, time
from typing import Any
from firebase_admin import db

class FirebaseStore:
    def ref(self, path: str): return db.reference("/" + path.strip("/"))
    async def get(self, path: str) -> Any: return await asyncio.to_thread(self.ref(path).get)
    async def set(self, path: str, value: Any) -> None: await asyncio.to_thread(self.ref(path).set, value)
    async def update(self, path: str, values: dict) -> None: await asyncio.to_thread(self.ref(path).update, values)
    async def delete(self, path: str) -> None: await asyncio.to_thread(self.ref(path).delete)
    async def push(self, path: str, value: Any) -> str:
        r = self.ref(path).push()
        await asyncio.to_thread(r.set, value)
        return r.key
    async def transaction(self, path: str, fn): return await asyncio.to_thread(self.ref(path).transaction, fn)
    async def retry(self, operation, attempts=4):
        for i in range(attempts):
            try: return await operation()
            except Exception:
                if i == attempts - 1: raise
                await asyncio.sleep(min(8, .4 * 2**i) + random.random()*.2)
