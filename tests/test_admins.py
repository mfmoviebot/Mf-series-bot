import asyncio

from database import admins


def test_list_admins_supports_records_and_skips_inactive(monkeypatch):
    async def fake_get(path):
        assert path == "admins"
        return {
            "123": {"user_id": 123, "active": True},
            "456": {"user_id": 456, "active": False},
            "789": {"role": "admin"},
            "bad": {"user_id": "invalid"},
        }

    monkeypatch.setattr(admins.store, "get", fake_get)
    assert asyncio.run(admins.list_admins()) == {123, 789}
