import asyncio
from database import files
from helpers.search import search


class FakeRef:
    def __init__(self, db, path):
        self.db, self.path = db, path
        self.start = None
        self.limit = None
    def order_by_key(self): return self
    def start_at(self, value): self.start = value; return self
    def limit_to_first(self, value): self.limit = value; return self
    def get(self):
        self.db.query_args = (self.path, self.start, self.limit)
        branch = self.db.data.get(self.path, {})
        keys = sorted(k for k in branch if self.start is None or k >= self.start)
        return {k: branch[k] for k in keys[:self.limit]}


class FakeStore:
    def __init__(self): self.data = {}; self.claimed = False; self.query_args = None
    def ref(self, path): return FakeRef(self, path)
    async def transaction(self, path, fn):
        old = self.data.get(path)
        new = fn(old)
        if self.claimed and path.startswith("file_unique_ids/"):
            return old
        self.claimed = True
        self.data[path] = new
        return new
    async def update(self, path, values):
        for key, value in values.items(): self.data[key] = value


def test_index_file_persists_lookup_and_is_idempotent(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(files, "store", fake)
    record = {"classification": "movie", "movie_title": "A Good Film", "file_id": "f"}
    assert asyncio.run(files.index_file("uid", record)) is True
    assert asyncio.run(files.index_file("uid", record)) is False
    assert fake.data["files/uid"] == record
    assert fake.data["search_index/a/a_good_film/uid"]["search_title"] == "a good film"


def test_search_reads_bounded_prefix_index(monkeypatch):
    fake = FakeStore()
    fake.data["search_index/b"] = {
        "breaking_bad": {"uid1": {"file_unique_id": "uid1", "search_title": "breaking bad"}},
        "broadchurch": {"uid2": {"file_unique_id": "uid2", "search_title": "broadchurch"}},
    }
    monkeypatch.setattr(files, "store", fake)
    got = asyncio.run(search("breaking", candidate_limit=1))
    assert got and got[0]["id"] == "uid1"
    assert fake.query_args == ("search_index/b", "breaking", 1)
