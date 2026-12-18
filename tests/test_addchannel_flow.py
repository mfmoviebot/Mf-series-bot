import asyncio
from types import SimpleNamespace

import pytest
from pyrogram import StopPropagation

from plugins import admin


class FakeApp:
    def __init__(self):
        self.message_handlers = []
        self.callback_handlers = []

    def on_message(self, _filters, group=0):
        def decorate(fn):
            self.message_handlers.append((group, fn))
            return fn
        return decorate

    def on_callback_query(self, _filters):
        def decorate(fn):
            self.callback_handlers.append(fn)
            return fn
        return decorate

    async def get_chat(self, reference):
        return SimpleNamespace(id=-1001234567890, title="Movies", username="movies")

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status="administrator")


class FakeMessage:
    def __init__(self, command, text):
        self.from_user = SimpleNamespace(id=55)
        self.command = command
        self.text = text
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)


def test_addchannel_accepts_id_directly_and_as_followup(monkeypatch):
    saved = []
    updated = []

    async def fake_save_channel(chat_id, title, username, enabled):
        saved.append((chat_id, title, username, enabled))

    async def fake_update(path, values):
        updated.append((path, values))

    monkeypatch.setattr(admin, "save_channel", fake_save_channel)
    monkeypatch.setattr(admin.store, "update", fake_update)
    app = FakeApp()
    admin.register(app, SimpleNamespace(owner_id=100, admin_ids={55}))
    handlers = dict((fn.__name__, fn) for _, fn in app.message_handlers)

    async def run():
        prompt = FakeMessage(["addchannel"], "/addchannel")
        await handlers["add_channel"](None, prompt)
        assert "Send the channel ID" in prompt.replies[0]

        followup = FakeMessage([], "-1001234567890")
        with pytest.raises(StopPropagation):
            await handlers["add_channel_reply"](None, followup)
        assert "Channel verified and enabled" in followup.replies[0]

        direct = FakeMessage(["addchannel", "@movies"], "/addchannel @movies")
        await handlers["add_channel"](None, direct)
        assert "Channel verified and enabled" in direct.replies[0]

    asyncio.run(run())
    assert len(saved) == 2
    assert all(row[0] == -1001234567890 and row[3] is True for row in saved)
    assert len(updated) == 2
