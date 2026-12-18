import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from database import payments, premium, referrals


class MemoryStore:
    """Small async FirebaseStore stand-in that serializes transactions."""
    def __init__(self):
        self.data = {}

    def _get(self, path):
        node = self.data
        for part in path.split("/"):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def _put(self, path, value):
        node = self.data
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        if value is None:
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = value

    async def get(self, path):
        return self._get(path)

    async def transaction(self, path, callback):
        new_value = callback(self._get(path))
        self._put(path, new_value)
        return new_value


@pytest.fixture
def memory_store(monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(payments, "store", store)
    monkeypatch.setattr(premium, "store", store)
    monkeypatch.setattr(referrals, "store", store)
    return store


def test_payment_duplicate_transaction_rejected_and_review_is_atomic(memory_store):
    async def run():
        await payments.submit_payment("txn_1", 42, amount=10, currency="usd")
        with pytest.raises(ValueError, match="already"):
            await payments.submit_payment("txn_1", 99, amount=30, currency="USD")
        approved = await payments.review_payment("txn_1", approved=True, reviewed_by=7)
        assert approved["status"] == "approved"
        assert approved["currency"] == "USD"
        with pytest.raises(ValueError, match="no longer pending"):
            await payments.review_payment("txn_1", approved=False, reviewed_by=8)
    asyncio.run(run())


def test_payment_path_ids_are_safe(memory_store):
    async def run():
        with pytest.raises(ValueError, match="ID"):
            await payments.submit_payment("../x", 1, amount=1, currency="USD")
    asyncio.run(run())


def test_payment_approval_does_not_activate_subscription(memory_store):
    async def run():
        await payments.submit_payment("pay1", "user1", amount=5, currency="USD")
        await payments.review_payment("pay1", approved=True, reviewed_by="admin1")
        assert await premium.get_subscription("user1") is None
    asyncio.run(run())


def test_only_explicit_activation_creates_active_subscription(memory_store):
    async def run():
        expiry = datetime.now(timezone.utc) + timedelta(days=30)
        result = await premium.activate_subscription("user1", expires_at=expiry, approved_by="admin1")
        assert result["status"] == "active"
        assert result["approved_by"] == "admin1"
        assert await premium.is_premium("user1")
        with pytest.raises(ValueError, match="timezone-aware"):
            await premium.activate_subscription("user2", expires_at=datetime.now(), approved_by="admin1")
        with pytest.raises(ValueError, match="ID"):
            await premium.get_subscription("../user")
    asyncio.run(run())


def test_referrals_reject_self_and_prevent_duplicate_attribution(memory_store):
    async def run():
        with pytest.raises(ValueError, match="self-referrals"):
            await referrals.attribute_referral("u1", "u1")
        record = await referrals.attribute_referral("u1", "u2")
        assert record["referrer_id"] == "u1"
        assert await referrals.get_referral_count("u1") == 1
        with pytest.raises(ValueError, match="already"):
            await referrals.attribute_referral("u3", "u2")
        assert await referrals.get_referral_count("u3") == 0
    asyncio.run(run())


def test_referral_concurrent_claim_has_single_winner(memory_store):
    async def run():
        outcomes = await asyncio.gather(
            referrals.attribute_referral("u1", "u2"),
            referrals.attribute_referral("u3", "u2"),
            return_exceptions=True,
        )
        assert sum(not isinstance(value, Exception) for value in outcomes) == 1
        assert await referrals.get_referral_count("u1") + await referrals.get_referral_count("u3") == 1
    asyncio.run(run())
