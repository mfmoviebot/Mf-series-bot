import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from services import backup_service as backup
from helpers import scheduler


class MemoryStore:
    def __init__(self):
        self.data = {}
    async def get(self, path):
        if path in self.data:
            return self.data[path]
        prefix = path.rstrip("/") + "/"
        children = {key[len(prefix):]: value for key, value in self.data.items() if key.startswith(prefix)}
        return children or None
    async def set(self, path, value):
        self.data[path] = value
    async def update(self, path, values):
        self.data[path] = {**self.data.get(path, {}), **values}
    async def transaction(self, path, fn):
        value = fn(self.data.get(path))
        self.data[path] = value
        return value


def test_backup_roundtrip_authenticated_and_restore_confirmation(monkeypatch):
    fake = MemoryStore()
    monkeypatch.setattr(backup, "store", fake)
    fake.data["users"] = {"7": {"name": "A"}}
    fake.data["settings"] = {"lang": "en"}
    key = Fernet.generate_key()
    encrypted = asyncio.run(backup.create_backup(["/users/", "settings"], key))
    preview = backup.preview_backup(encrypted, key)
    assert preview["paths"] == ["users", "settings"]
    assert preview["data"]["users"]["7"]["name"] == "A"
    with pytest.raises(backup.BackupOverwriteError):
        asyncio.run(backup.restore_backup(encrypted, key))
    fake.data["users"] = None
    fake.data["settings"] = None
    result = asyncio.run(backup.restore_backup(encrypted, key))
    assert result["restored_paths"] == ["users", "settings"]
    assert fake.data["users"]["7"]["name"] == "A"
    job_metadata = await_value(fake.get("backup_jobs"))
    assert job_metadata and all("key" not in str(v).lower() for v in job_metadata.values())


def await_value(coro):
    return asyncio.run(coro)


def test_backup_rejects_bad_key_and_unsafe_paths():
    key = Fernet.generate_key()
    with pytest.raises(backup.BackupError):
        asyncio.run(backup.create_backup(["/"], key))
    with pytest.raises(backup.BackupFormatError):
        backup.decrypt_backup(b"not-a-backup", key)


def test_scheduler_transactional_claim_and_lifecycle(monkeypatch):
    fake = MemoryStore()
    monkeypatch.setattr(scheduler, "store", fake)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    task_id = asyncio.run(scheduler.create_task({"kind": "test"}, run_at=now))
    assert asyncio.run(scheduler.claim_task(task_id, now=now - timedelta(seconds=1))) is None
    claimed = asyncio.run(scheduler.claim_task(task_id, now=now))
    assert claimed["status"] == "running" and claimed["attempts"] == 1
    assert asyncio.run(scheduler.claim_task(task_id, now=now)) is None
    assert asyncio.run(scheduler.complete_task(task_id, result={"ok": True}, now=now))
    assert asyncio.run(scheduler.list_tasks(status="completed"))[0]["result"] == {"ok": True}


def test_scheduler_retry_failure_returns_to_pending(monkeypatch):
    fake = MemoryStore()
    monkeypatch.setattr(scheduler, "store", fake)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    task_id = asyncio.run(scheduler.create_task({}, run_at=now))
    asyncio.run(scheduler.claim_task(task_id, now=now))
    retry = now + timedelta(minutes=2)
    assert asyncio.run(scheduler.fail_task(task_id, error="temporary", retry_at=retry, now=now))
    records = asyncio.run(scheduler.list_tasks(status="pending", due_before=retry))
    assert records[0]["run_at"] == retry.isoformat().replace("+00:00", "Z")
