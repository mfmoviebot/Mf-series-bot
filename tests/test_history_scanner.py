import asyncio
from types import SimpleNamespace

import pytest

from plugins import history_scanner


class FakeStore:
    def __init__(self, existing=None, fail_attempts=0):
        self.data = {"database_channels": {"-1001": {"enabled": True}}}
        self.existing = existing or set()
        self.fail_attempts = fail_attempts
        self.attempts = 0
        self.updates = []
        self.logs = []

    async def get(self, path):
        if path == "database_channels":
            return self.data[path]
        if path.startswith("file_unique_ids/"):
            return path.split("/", 1)[1] if path.split("/", 1)[1] in self.existing else None
        return None

    async def update(self, path, values):
        self.updates.append((path, values))
        if path == "":
            self.attempts += 1
            if self.attempts <= self.fail_attempts:
                raise RuntimeError("transient")

    async def transaction(self, path, callback):
        uid = path.split("/", 1)[1]
        current = uid if uid in self.existing else self.data.get(path)
        updated = callback(current)
        if updated is None:
            self.data.pop(path, None)
        else:
            self.data[path] = updated
        return updated

    async def retry(self, operation, attempts=4):
        for i in range(attempts):
            try:
                return await operation()
            except Exception:
                if i == attempts - 1:
                    raise


async def fake_save(cid, values):
    fake_save.states.setdefault(str(cid), {}).update(values)


async def fake_get(cid):
    return fake_save.states.get(str(cid), {})


async def fake_log(cid, message):
    fake_save.log_entries.append((str(cid), message))

fake_save.states = {}
fake_save.log_entries = []


class FakeClient:
    def __init__(self, messages):
        self.messages = messages
        self.offsets = []

    def get_chat_history(self, chat_id, offset_id=0):
        self.offsets.append((chat_id, offset_id))
        async def iterator():
            for message in self.messages:
                if not offset_id or message.id < offset_id:
                    yield message
        return iterator()


def message(mid, uid="u", media=True):
    file = SimpleNamespace(file_unique_id=uid, file_id="fid-" + uid, file_size=10, file_name="Film 2024.mkv", mime_type="video/x-matroska") if media else None
    return SimpleNamespace(id=mid, chat=SimpleNamespace(id=-1001), document=file, video=None, audio=None)


@pytest.fixture(autouse=True)
def persistence_mocks(monkeypatch):
    fake_save.states = {}
    fake_save.log_entries = []
    monkeypatch.setattr(history_scanner, "save_scan", fake_save)
    monkeypatch.setattr(history_scanner, "get_scan", fake_get)
    monkeypatch.setattr(history_scanner, "add_log", fake_log)


def test_scan_indexes_new_media_and_skips_duplicate():
    store = FakeStore(existing={"duplicate"})
    client = FakeClient([message(30, "new"), message(29, "duplicate"), message(28, media=False)])
    scanner = history_scanner.HistoryScanner(client, store)
    chat = SimpleNamespace(id=-1001, title="Test")

    async def run():
        ok, _ = await scanner.start(chat)
        assert ok
        await scanner.tasks["-1001"]
    asyncio.run(run())

    assert store.attempts == 1
    record = store.updates[-1][1]["files/new"]
    assert record["source_message_id"] == 30
    assert record["media_type"] == "document"
    state = fake_save.states["-1001"]
    assert state["status"] == "completed"
    assert state["processed"] == 3
    assert state["indexed"] == 1


def test_resume_uses_persisted_checkpoint():
    fake_save.states["-1001"] = {"status": "failed", "checkpoint_message_id": 21, "processed": 4, "indexed": 2}
    client = FakeClient([message(30, "newer"), message(20, "older")])
    scanner = history_scanner.HistoryScanner(client, FakeStore())

    async def run():
        await scanner.start(SimpleNamespace(id=-1001, title="Test"), resume=True)
        await scanner.tasks["-1001"]
    asyncio.run(run())

    assert client.offsets == [(-1001, 21)]
    assert fake_save.states["-1001"]["processed"] == 5


def test_firebase_record_write_has_bounded_retries():
    store = FakeStore(fail_attempts=10)
    scanner = history_scanner.HistoryScanner(FakeClient([message(5)]), store)

    async def run():
        await scanner.start(SimpleNamespace(id=-1001, title="Test"))
        await scanner.tasks["-1001"]
    asyncio.run(run())

    assert store.attempts == 3
    assert fake_save.states["-1001"]["status"] == "completed"
    assert any("3 attempts" in text for _, text in fake_save.log_entries)


def test_commands_register_server_side_owner_admin_checks():
    class Filters:
        command = staticmethod(lambda _name: object())
    class FakeApp:
        def __init__(self): self.handlers = []
        def on_message(self, _filters):
            def decorator(fn): self.handlers.append(fn); return fn
            return decorator
        async def get_chat(self, ref): return SimpleNamespace(id=int(ref), title="Test")

    app = FakeApp()
    cfg = SimpleNamespace(owner_id=10, admin_ids={20})
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(history_scanner, "filters", Filters)
    async def no_registry_access(user_id, owner_id, admin_ids=None):
        return False
    monkeypatch.setattr(history_scanner, "has_admin_access", no_registry_access)
    history_scanner.register(app, cfg)
    assert len(app.handlers) == 5

    class ReplyMessage:
        from_user = SimpleNamespace(id=99)
        command = ["history"]
        def __init__(self): self.replies = []
        async def reply_text(self, text): self.replies.append(text)
    msg = ReplyMessage()

    async def run():
        await app.handlers[0](None, msg)
    try:
        asyncio.run(run())
        assert msg.replies == ["Not authorized."]
    finally:
        monkeypatch.undo()
