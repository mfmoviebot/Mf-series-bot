import asyncio

import pytest

from database import requests


class FakeStore:
    def __init__(self):
        self.records = {}
        self.updated = {}

    async def push(self, path, value):
        assert path == "requests"
        self.records["r1"] = dict(value)
        return "r1"

    async def get(self, path):
        if path == "requests":
            return self.records
        return self.records.get(path.split("/", 1)[1])

    async def update(self, path, value):
        self.updated[path] = value
        self.records[path.split("/", 1)[1]].update(value)


def test_create_validates_and_stores_pending_request(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(requests, "store", fake)
    key = asyncio.run(requests.create_request(42, "  Arrival  "))
    assert key == "r1"
    record = fake.records[key]
    assert record["text"] == "Arrival"
    assert record["user_id"] == 42 and record["status"] == "pending"
    assert record["created_at"].endswith("+00:00")
    with pytest.raises(ValueError):
        asyncio.run(requests.create_request(True, "x"))
    with pytest.raises(ValueError):
        asyncio.run(requests.create_request(42, " " * 2))


def test_list_is_bounded_and_status_filtered(monkeypatch):
    fake = FakeStore()
    fake.records = {
        "old": {"status": "pending", "created_at": "2020-01-01T00:00:00+00:00"},
        "new": {"status": "approved", "created_at": "2024-01-01T00:00:00+00:00"},
    }
    monkeypatch.setattr(requests, "store", fake)
    assert [r["request_id"] for r in asyncio.run(requests.list_requests("pending"))] == ["old"]
    with pytest.raises(ValueError):
        asyncio.run(requests.list_requests(limit=101))


def test_review_updates_audit_fields_and_prevents_second_review(monkeypatch):
    fake = FakeStore()
    fake.records["r1"] = {"status": "pending", "created_at": "2024-01-01T00:00:00+00:00"}
    monkeypatch.setattr(requests, "store", fake)
    result = asyncio.run(requests.update_request_status("r1", "approved", 99, " Ready "))
    assert result["reviewed_by"] == 99 and result["review_note"] == "Ready"
    with pytest.raises(ValueError):
        asyncio.run(requests.update_request_status("r1", "rejected", 99))
    with pytest.raises(LookupError):
        asyncio.run(requests.update_request_status("missing", "approved", 99))
