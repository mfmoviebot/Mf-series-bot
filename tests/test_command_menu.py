import asyncio

from helpers.command_menu import build_commands, install_command_menu


def test_command_menu_contains_every_implemented_command_in_both_languages():
    expected = {
        "start", "menu", "help", "admin", "addchannel", "channels", "listchannels",
        "request", "myrequests", "request_queue", "history", "history_status",
        "history_cancel", "history_resume", "history_logs", "searchhistory",
        "clearhistory", "recent", "plans", "premium", "pay", "setplan",
        "payment_instructions", "payments", "review_payment", "referral", "referrals",
    }
    english = build_commands("en")
    malayalam = build_commands("ml")
    assert {command.command for command in english} == expected
    assert {command.command for command in malayalam} == expected
    assert len(english) == len(malayalam) == len(expected)
    assert all(command.description and len(command.description) <= 256 for command in english + malayalam)
    assert all(len(command.command) <= 32 for command in english + malayalam)


def test_installer_sets_default_and_malayalam_menus():
    class FakeClient:
        def __init__(self):
            self.calls = []

        async def set_bot_commands(self, commands, **kwargs):
            self.calls.append((commands, kwargs))
            return True

    client = FakeClient()
    asyncio.run(install_command_menu(client))
    assert len(client.calls) == 2
    assert client.calls[0][1] == {}
    assert client.calls[1][1] == {"language_code": "ml"}
    assert client.calls[0][0][0].command == "start"
