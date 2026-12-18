import time
class TTLCache:
    def __init__(self, ttl=30, maxsize=512): self.ttl=ttl; self.maxsize=maxsize; self.data={}
    def get(self,key):
        item=self.data.get(key)
        if not item: return None
        if item[0] < time.monotonic(): self.data.pop(key,None); return None
        return item[1]
    def set(self,key,value):
        if len(self.data)>=self.maxsize: self.data.pop(next(iter(self.data)))
        self.data[key]=(time.monotonic()+self.ttl,value)
    def invalidate(self,key=None): self.data.pop(key,None) if key else self.data.clear()
